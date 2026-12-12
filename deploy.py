#!/usr/bin/env python3
import argparse
import grp
import json
import os
import pwd
import re
import getpass
import web_auth
import subprocess
import sys
import time
from pathlib import Path
from state import atomic, host, port

SRC = Path(__file__).resolve().parent
ENGINE = "port-forward-web"
WEB = ENGINE + "-web"
FILES = ("portforwarder.py","relay.py","state.py","web_auth.py","login.html","index.html","deploy.py","VERSION",
         "README.md","pfw-menu.sh","pfw-install.sh","uninstall.sh")
UNITDIR = Path("/etc/systemd/system")
MENU = Path("/usr/local/bin/pfw-menu")
DEFAULT_APP = "/opt/port-forward-web"
DEFAULT_ETC = "/etc/port-forward-web"

def ctl(*args):
    subprocess.run(["systemctl",*args],check=True)

def locations(unit, app=None, etc=None):
    text = unit.read_text() if unit.exists() else ""
    def field(name, fallback):
        m = re.search("^"+name+r"=(/[^\n]+)$",text,re.M)
        return m.group(1) if m else fallback
    return (Path(app or field("WorkingDirectory",DEFAULT_APP)),
            Path(etc or Path(field("EnvironmentFile",DEFAULT_ETC+"/service.env")).parent))

def env_values(path):
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                k, sep, v = line.partition("=")
                if not sep:
                    raise ValueError("无法安全解析原 service.env，未覆盖文件")
                values[k] = v
    return values

def write_settings(path, updates):
    old = path.read_text().splitlines(True) if path.exists() else []
    changes = dict(updates)
    lines = []
    for line in old:
        k, sep, v = line.partition("=")
        if sep and k in changes:
            line = k+"="+str(changes.pop(k))+"\n"
        lines.append(line)
    content = "".join(lines)
    if changes and content and not content.endswith("\n"):
        content += "\n"
    content += "".join(k+"="+str(v)+"\n" for k,v in changes.items())
    atomic(path,content.encode())

def settings(etc, args):
    path = etc/"service.env"
    v = env_values(path)
    defaults = dict(WEB_HOST="127.0.0.1", WEB_PORT="8080",CONFIG_FILE=str(etc/"config.json"),
                    SERVICE_USER="pfw", SERVICE_GROUP="pfw")
    opts = dict(WEB_HOST=args.host, WEB_PORT=args.port, SERVICE_USER=args.user, SERVICE_GROUP=args.group)
    new = {k:val for k,val in defaults.items() if k not in v}
    new.update({k:str(val) for k,val in opts.items() if val is not None})
    v.update(new)
    host(v["WEB_HOST"])
    port(v["WEB_PORT"])
    for k in ("SERVICE_USER","SERVICE_GROUP"):
        if not re.fullmatch("[a-zA-Z_][a-zA-Z0-9_.-]*",v[k]):
            raise ValueError("invalid user or group")
    checked_path(v["CONFIG_FILE"])
    return v,new

def checked_path(p):
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]+",str(p)) or Path(p).resolve() != Path(p) or str(p) == "/":
        raise ValueError("不支持该路径，未继续: "+str(p))

def unit_text(app,etc,v,web):
    cmd = str(Path(sys.executable).resolve())+" -B "+str(app/"portforwarder.py")
    return "[Unit]\nAfter=network.target"+(" "+ENGINE+".service" if web else "")+"\n[Service]\nType=simple\nWorkingDirectory="+str(app)+"\nEnvironmentFile="+str(etc/"service.env")+"\nUser="+v["SERVICE_USER"]+"\nGroup="+v["SERVICE_GROUP"]+"\n"+("" if web else "RuntimeDirectory=port-forward-web\nRuntimeDirectoryMode=0700\n")+"AmbientCapabilities=CAP_NET_BIND_SERVICE\nCapabilityBoundingSet=CAP_NET_BIND_SERVICE\nNoNewPrivileges=yes\nPrivateTmp=yes\nExecStart="+cmd+(" --web --host ${WEB_HOST} --port ${WEB_PORT} --account-file "+str(etc/"web.account") if web else " --config ${CONFIG_FILE}")+"\nRestart=on-failure\nRestartSec=3\n[Install]\nWantedBy=multi-user.target\n"

def ready(service, probe=None):
    ctl("restart",service)
    for _ in range(25):
        if subprocess.run(["systemctl","is-active","--quiet",service]).returncode == 0:
            if probe is None or probe():
                return
        time.sleep(.15)
    raise RuntimeError(service+" did not become ready")

def probe_web(v, etc):
    import http.client
    h = {"0.0.0.0":"127.0.0.1","::":"::1"}.get(v["WEB_HOST"],v["WEB_HOST"])
    conn = http.client.HTTPConnection(h,int(v["WEB_PORT"]),timeout=.5)
    try:
        conn.request("GET","/health")
        response = conn.getresponse()
        return response.status == 200 and response.read(64) == b'{"service":"pfw"}'
    except (OSError,http.client.HTTPException):
        return False
    finally:
        conn.close()

def prompt_account(previous=None, username=None, password_stdin=False):
    default = previous["username"] if previous else "admin"
    if password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            raise ValueError("未收到 Web 密码")
    else:
        if not sys.stdin.isatty():
            raise ValueError("非交互安装请使用 --web-username 用户名 --web-password-stdin")
        if username is None:
            username = input(f"Web 用户名 [{default}]: ").strip() or default
        prompt = "新密码（留空保留原密码）: " if previous else "Web 密码（至少 12 位）: "
        password = getpass.getpass(prompt)
        if password and password != getpass.getpass("确认密码: "):
            raise ValueError("两次密码输入不一致")
    return web_auth.account(username if username is not None else default, password or None, previous)


def setup_account(etc, args):
    saved = etc/"web.account"
    legacy = etc/"web.password"
    name = etc/"web.username"
    previous = None
    if saved.exists():
        previous = json.loads(saved.read_bytes())
    elif legacy.exists():
        user = name.read_text().strip() if name.exists() else "admin"
        previous = web_auth.account(user, legacy.read_text().strip())
    username = getattr(args, "web_username", None)
    from_stdin = getattr(args, "web_password_stdin", False)
    if from_stdin or not previous:
        return prompt_account(previous, username, from_stdin)
    if username is not None:
        return web_auth.account(username, None, previous)
    return previous


def write_account(path, record, uid, gid):
    web_auth.save(path, record)
    os.chown(path, uid, gid, follow_symlinks=False)


def change_account(etc):
    path = etc/"web.account"
    st = path.stat()
    previous = json.loads(path.read_bytes())
    updated = prompt_account(previous)
    write_account(path, updated, st.st_uid, st.st_gid)
    print("Web 账号已更新，请重新登录")


def copy_program(app):
    for name in FILES:
        dest = app/name
        if dest.is_symlink():
            raise ValueError("拒绝写入符号链接 "+str(dest))
        if (SRC/name).resolve() != dest.resolve():
            atomic(dest,(SRC/name).read_bytes())
        os.chmod(dest,0o755 if name.endswith(".sh") else 0o644)

def install(args):
    oldunit = UNITDIR/(ENGINE+".service")
    app,etc = locations(oldunit,args.install_dir,args.config_dir)
    for p in (app,etc):
        checked_path(p)
    if app == etc or app in etc.parents or etc in app.parents:
        raise ValueError("程序和配置需要独立目录")
    # Never adopt arbitrary files for later uninstall.
    legacy = oldunit.exists() and locations(oldunit) == (app,etc)
    if app.exists() and any(app.iterdir()) and not ((app/".pfw-owned").exists() or legacy):
        raise ValueError("程序目录非空且不是已有安装")
    etc.mkdir(parents=True,exist_ok=True)
    v,new = settings(etc,args)
    if v["SERVICE_USER"] == "pfw":
        try:
            pwd.getpwnam("pfw")
        except KeyError:
            subprocess.run(["useradd","--system","--user-group","--no-create-home","--shell","/usr/sbin/nologin","pfw"],check=True)
    user = pwd.getpwnam(v["SERVICE_USER"]).pw_uid
    group = grp.getgrnam(v["SERVICE_GROUP"]).gr_gid
    cfg = Path(v["CONFIG_FILE"])
    for path in (cfg,etc/"web.password",etc/"web.username",etc/"web.account",etc/"service.env"):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("拒绝使用符号链接或非普通配置文件: "+str(path))
    if cfg.exists():
        from state import load
        load(cfg)
    # The service writes only in a dedicated state folder. For legacy paths keep
    # the original config in place; do not silently grant access to shared dirs.
    if user != 0 and cfg.parent != etc:
        import stat
        st = cfg.parent.stat()
        if not (st.st_uid == user and st.st_mode & stat.S_IWUSR):
            raise ValueError("自定义配置目录须可由原服务用户写入")
    account = setup_account(etc, args)
    app.mkdir(parents=True,exist_ok=True)
    copy_program(app)
    atomic(app/".pfw-owned",json.dumps({"app":str(app),"etc":str(etc)}).encode())
    if not (etc/"service.env").exists() or new:
        write_settings(etc/"service.env",new)
    write_account(etc/"web.account", account, user, group)
    os.chown(etc/"service.env",0,group)
    os.chmod(etc/"service.env",0o640)
    if user != 0:
        # Sticky directory: service can replace its config but not root-owned credentials.
        os.chown(etc,0,group)
        os.chmod(etc,0o1770)
        if cfg.exists() and cfg.parent == etc:
            os.chown(cfg,user,group,follow_symlinks=False)
    for name in (ENGINE,WEB):
        p = UNITDIR/(name+".service")
        atomic(p,unit_text(app,etc,v,name==WEB).encode())
        os.chmod(p,0o644)
    if MENU.is_symlink():
        MENU.unlink()
    MENU.symlink_to(app/"pfw-menu.sh")
    ctl("daemon-reload")
    ctl("enable",ENGINE,WEB)
    if not args.no_start:
        ready(ENGINE)
        ready(WEB,lambda:probe_web(v,etc))
    for legacy in ("web.password","web.username"):
        (etc/legacy).unlink(missing_ok=True)
    print("安装完成。Web 用户："+account["username"]+"；管理：sudo pfw-menu")
    if v["WEB_HOST"] not in ("127.0.0.1","::1","localhost"):
        print("保留原面板监听地址；请通过 VPN 或 HTTPS 反代访问，勿在公网明文传输管理密码。")

def menu_change(etc, updates, restart=ready, probe=probe_web):
    path = etc/"service.env"
    data = path.read_bytes()
    st = path.stat()
    def permissions():
        os.chown(path,st.st_uid,st.st_gid)
        os.chmod(path,st.st_mode & 0o777)
    try:
        write_settings(path,updates)
        permissions()
        restart(WEB,lambda:probe(env_values(path),etc))
    except BaseException:
        atomic(path,data)
        permissions()
        restart(WEB,lambda:probe(env_values(path),etc))
        raise

def uninstall(app,etc,remove):
    marker = app/".pfw-owned"
    if not marker.exists() or json.loads(marker.read_text()) != {"app":str(app),"etc":str(etc)}:
        raise ValueError("缺少安装标记，拒绝卸载")
    ctl("disable","--now",WEB,ENGINE)
    for s in (ENGINE,WEB):
        (UNITDIR/(s+".service")).unlink()
    if MENU.is_symlink() and MENU.resolve() == (app/"pfw-menu.sh").resolve():
        MENU.unlink()
    for n in FILES+(".pfw-owned",):
        (app/n).unlink(missing_ok=True)
    if remove:
        for n in ("config.json","web.password","web.username","web.account","service.env"):
            (etc/n).unlink(missing_ok=True)
    for p in (app,etc):
        if p.exists() and not any(p.iterdir()):
            p.rmdir()
    ctl("daemon-reload")

def main():
    if sys.version_info < (3,9):
        raise SystemExit("需要 Python 3.9 或更高版本")
    p = argparse.ArgumentParser()
    p.add_argument("action",choices=["install","menu","uninstall"])
    for o in ("host","port","user","group","install-dir","config-dir"):
        p.add_argument("--"+o)
    p.add_argument("--no-start",action="store_true")
    p.add_argument("--web-username", help="Web 登录用户名（与 Linux 服务用户无关）")
    p.add_argument("--web-password-stdin", action="store_true", help="从标准输入读取一行 Web 密码")
    p.add_argument("--remove-config",action="store_true")
    a = p.parse_args()
    if sys.platform != "linux" or os.geteuid() != 0:
        p.error("请在 Linux 上使用 sudo")
    if a.action == "install":
        try:
            return install(a)
        except (ValueError, EOFError) as exc:
            p.error(str(exc))
    app,etc = locations(UNITDIR/(ENGINE+".service"),a.install_dir,a.config_dir)
    if a.action == "uninstall":
        return uninstall(app,etc,a.remove_config)
    while True:
        print("1 状态  2 启动  3 停止  4 重启  5 Web端口  6 Web地址  7 日志  8 实时日志  9 配置  10 路径  11 卸载  12 修改 Web 用户名或密码  0 退出")
        q=input("> ").strip()
        if q=="0": break
        try:
            if q=="1": subprocess.run(["systemctl","status",ENGINE,WEB,"--no-pager"])
            elif q in ("2","3","4"): ctl({"2":"start","3":"stop","4":"restart"}[q],ENGINE,WEB)
            elif q=="5": menu_change(etc,{"WEB_PORT":port(input("端口: "))})
            elif q=="6": menu_change(etc,{"WEB_HOST":host(input("地址: "))})
            elif q in ("7","8"): subprocess.run(["journalctl","-u",ENGINE,"-u",WEB]+(["-f"] if q=="8" else ["-n","100","--no-pager"]))
            elif q=="9": print(Path(env_values(etc/"service.env")["CONFIG_FILE"]).read_text())
            elif q=="10": print(app,etc)
            elif q=="12": change_account(etc)
            elif q=="11" and input("输入 YES 卸载: ")=="YES":
                return uninstall(app,etc,input("同时删除默认配置和密码？输入 yes: ")=="yes")
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
            print(exc,file=sys.stderr)

if __name__=="__main__":
    main()
