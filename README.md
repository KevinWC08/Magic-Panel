# Magic Panel

一个面向个人服务器的 Trojan-Go 管理面板：交互式安装脚本完成 Trojan-Go、Certbot、证书与服务配置；部署完成后，Panel 用于管理用户、限速、在线 IP、流量和日志。

> 适合个人自用服务器。请确认你的服务器、域名和网络环境符合当地法律与服务商规则。

## 你会得到什么

- 中文 Dashboard：在线 IP、实时带宽、周期流量、服务状态和日志。
- Trojan 用户管理：密码、IP 数限制与上传/下载限速。
- 交互式安装：自动准备 Trojan-Go、Certbot、TLS 证书和 systemd 服务。
- 日常运维：查看状态、日志、流量并管理用户。
- 本周期流量统计；默认自然月，可在 Dashboard 修改结算日。

## 开始前

准备一台可 root 登录的 Debian/Ubuntu 服务器、一个已指向服务器公网 IP 的域名（例如 `proxy.example.com`），以及本机 Git。

服务器安装基础依赖：

```bash
apt-get update
apt-get install -y python3 git
```

首次申请证书时，Certbot 会临时使用 80 端口。请在云安全组和防火墙中放行 80、443。

## 一次安装

最简单的方式是在服务器以 root 执行：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/KevinWC08/Magic-Panel/main/install.sh)
```

脚本会询问 Panel 用户名和密码，并完成所有首次命令行安装。之后直接用浏览器访问 `http://服务器IP:8000`。

首次安装只维护这一条脚本路径；它会在同一次执行中创建 `/var/lib/trojan-go`、写入配置并启用 `magic-panel-trojan`，不会出现只启动 Panel、漏掉 Trojan-Go 的半安装状态。

如需检查脚本实际安装的文件，可阅读 `install.sh`；不要把下面的更新命令当作首次安装流程。

## 手动更新 Panel（已完成一次安装后）

```bash
cd /opt/trojan-panel
git pull
cp app/app.py app/stats_store.py /opt/trojan-panel/
cp -r static /opt/trojan-panel/
install -m 0700 agent/deploy-agent.py /usr/local/libexec/trojan-panel/deploy-agent.py
systemctl restart trojan-panel-deploy trojan-panel
systemctl is-active --quiet magic-panel-trojan || systemctl start magic-panel-trojan
```

`magic-panel-trojan` 已由首次安装设置为开机自启；上面的最后一行仅在它意外停止时恢复服务，不会改写 Trojan 配置。

## 第一次打开 Panel

安装脚本会把 Panel 直接暴露到公网 8000 端口。浏览器打开：

```text
http://你的服务器IP:8000
```

再用刚才设置的用户名和密码登录。请同时在云安全组和防火墙中放行 8000 端口。

## 一键部署 Trojan-Go

安装脚本会交互式询问域名和证书通知邮箱，并自动完成 Certbot、Trojan-Go、证书、配置、API 与开机自启。首次生成的 Trojan 密码会在终端显示，请立即保存。

成功后，也可以通过 `https://你的域名/` 访问 Panel。

## 创建第一个 Trojan 用户

在 Dashboard 的「用户实时统计与管理」中点击「添加用户」。

填写用户名称和 Trojan 密码；IP 数、上传限速、下载限速填 `0` 表示不限。保存后立即生效。客户端使用域名、443 端口和该 Trojan 密码连接。

## 日常使用

- 看状态：Dashboard 每两秒更新在线 IP、带宽、流量和日志。
- 改结算周期：点击「编辑计费周期」。
- 管理用户：添加、停用、限速或删除。
- 换域名或重新部署：重新运行安装脚本。

## 证书续期

手动续期后重启 Trojan-Go，让它加载新证书：

```bash
certbot renew
# 续期成功后会由安装脚本创建的 deploy hook 自动重启 magic-panel-trojan。
```

## 常见问题

### Panel 页面打不开

```bash
systemctl status trojan-panel magic-panel-trojan
ss -lntp | grep -E ':443|:8000|:10000'
```

部署前使用 `http://你的服务器IP:8000`；部署成功后也可以使用 `https://你的域名/`。

### 证书申请失败

检查域名 A/AAAA 是否指向服务器、80 端口是否空闲、云安全组和防火墙是否放行 80/443。

### Trojan-Go 启动失败

```bash
journalctl -u magic-panel-trojan -n 100 --no-pager
```

检查 `/etc/trojan-go/config.json` 与证书路径；首次部署可重新运行安装脚本。

## 不要提交到 Git

`.gitignore` 已覆盖常见运行数据；提交前仍应确认没有密码、`.env`、`users.json`、`config.json`、证书私钥、数据库、日志、部署记录、备份和真实域名/IP/邮箱。

## 目录结构

- `app/`：Panel 后端和流量统计。
- `static/`：Dashboard 与用户页。
- `agent/`：日志与服务器重启的受管执行器。
- `systemd/`：服务模板。
- `.env.example`：运行配置示例。

第三方样式依赖见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
