# Port Forward Web v1.4.0

Linux / systemd / Python 3.9+。部署不需要 pip。按目标分组管理 IPv4 / IPv6 TCP、UDP 规则，支持双协议单行编辑。
解压完整发行包后运行 `sudo bash pfw-install.sh`。默认面板 127.0.0.1:8080，新装以 pfw 服务账号运行。
使用 `ssh -L 18080:127.0.0.1:8080 用户@转发机` 后打开 http://127.0.0.1:18080 ，登录名 admin，初始密码见配置目录 web.password（sudo 查看）。
远程访问使用 SSH / VPN 或 HTTPS 反代，不要直接暴露 HTTP Basic 密码。

## 升级与运维
升级前备份程序、两个 unit（若存在）和配置目录；维护窗口执行安装脚本，升级程序会重启引擎，中断现有连接。
旧版 service.env、config.json、自定义目录、端口、监听地址和运行身份沿用；显式 --host / --port / --user / --group 才覆盖对应参数。
旧版独立创建的同名同端点 TCP、UDP 在文件中与旧双协议规则不可区分；只对恰有一条 TCP 和一条 UDP 的旧记录做兼容分组。新规则按 bundle_id 区分。
不自动改写旧的外部监听地址或降权旧 root 服务；管理员应安排加固。全接口监听规则请分别选 0.0.0.0（IPv4）或 ::（双栈，需内核支持）。
管理：sudo pfw-menu。修改管理端口只重启 Web，失败恢复原设置。日志：journalctl -u port-forward-web -u port-forward-web-web。
卸载：sudo bash uninstall.sh，默认保留配置。--remove-config 仅删除默认命名的配置文件和密码，不递归删除目录。
规则监听冲突不会覆盖原配置；TCP 连接按原目标持续到结束（删除或停用监听会关闭其会话）。每规则 TCP/UDP 上限 128，全局 512。
每次客户端映射可暂存最多四个等待建连的 UDP 报文；空闲 120 秒释放。

## 验证
运行 `PYTHONPATH=. python3 -m unittest discover -s tests -v`。测试需要 Paramiko，发行服务本身不需要。
SSH 协议测试真实等待 65 秒且不开保活；本地 socketpair 无须开放网络监听。部署回归使用临时目录和模拟 systemd。
发行前建议另在 Linux VM 上完成低端口、双栈、systemd 重启和外部 SSH 连接的冒烟测试。


## 一键安装或升级

```bash
(d=$(mktemp -d) && cd "$d" && curl -fsSL https://github.com/Jk-z-Box/port-forward-web/releases/download/v1.4.0/port-forward-web-v1.4.0.tar.gz -o pfw.tgz && echo '414ef66ffd86a0e3426b07b5f3898e5a3203a0c0f23c38d5bafb3a09bce17194  pfw.tgz' | sha256sum -c - && tar -xzf pfw.tgz && sudo bash port-forward-web/pfw-install.sh)
```

Linux 回归工作流模板位于 tests/linux-ci.yml，未自动启用。
