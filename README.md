# Port Forward Web v1.5.0

Linux / systemd / Python 3.9+。部署不需要 pip。按目标分组管理 IPv4 / IPv6 TCP、UDP 规则，支持双协议单行编辑。
解压完整发行包后运行 `sudo bash pfw-install.sh`。默认面板 127.0.0.1:8080，新装以 pfw 服务账号运行。
首次安装会提示设置 Web 用户名（回车默认 admin）和密码（12–256 字符，隐藏输入并确认）。Web 账号与 Linux 服务用户无关。
使用 `ssh -L 18080:127.0.0.1:8080 用户@转发机` 后打开 http://127.0.0.1:18080 。避免公网明文 HTTP，建议使用 SSH、VPN 或独立域名的 HTTPS 反代。

## 一键安装或升级

```bash
(d=$(mktemp -d) && cd "$d" && curl -fsSL https://github.com/Jk-z-Box/port-forward-web/releases/download/v1.5.0/port-forward-web-v1.5.0.tar.gz -o pfw.tgz && echo "f874e77b2e0c18ca9e90fc4c388006023ff0bb6a27d8d040362bf5923ab6fa6d  pfw.tgz" | sha256sum -c - && tar -xzf pfw.tgz && sudo bash port-forward-web/pfw-install.sh)
```

## 账号与登录
面板右上角“账号设置”可改用户名或密码，需验证当前密码。忘记密码时用 `sudo pfw-menu` 选择 12 重置。新密码留空可仅改名。
升级自动沿用已有账号，将 web.username（缺省 admin）和 web.password 迁移为 web.account 中的加盐 PBKDF2 哈希，成功后移除旧明文。不能反查密码。
自动化安装可传 `sudo bash pfw-install.sh --web-username operator --web-password-stdin < /安全目录/密码文件`，只读取第一行，请限制输入文件权限。
登录使用 HttpOnly、SameSite=Strict Cookie，8 小时到期，退出立即注销本次会话；改账号、重置密码或重启面板会注销全部会话。
HTTPS 页面登录时自动设置 Secure；仅提供 HTTPS 的反向代理可在 service.env 设置 PFW_SECURE_COOKIE=1 后重启 Web 服务强制开启。不同端口会共享同一主机的 Cookie，管理页面请使用独立主机名。
API 不接受 Basic。POST /api/login 发送 JSON 格式的 username 和 password，并保存响应 Cookie；后续请求携带 Cookie。所有写请求需 Content-Type: application/json 和 X-PFW: 1。POST /api/logout 结束会话。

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

Linux 回归工作流模板位于 tests/linux-ci.yml，未自动启用。
