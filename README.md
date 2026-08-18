# Magic Panel

一个面向个人服务器的 Trojan-Go 管理面板：先打开 Panel，填入域名和邮箱，然后由 Panel 完成 Trojan-Go、Certbot、证书与服务配置。部署完成后，同一个页面还可以管理用户、限速、在线 IP 和流量。

> 适合个人自用服务器。请确认你的服务器、域名和网络环境符合当地法律与服务商规则。

## 你会得到什么

- 中文 Dashboard：在线 IP、实时带宽、周期流量、服务状态和日志。
- Trojan 用户管理：密码、IP 数限制与上传/下载限速。
- 一键部署：自动准备 Trojan-Go、Certbot、TLS 证书和 systemd 服务。
- 部署进度、域名证书和日常重新配置入口。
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

如果你希望手动检查每一步，也可以按下面的命令执行；将 `YOUR_REPOSITORY_URL` 换成你的仓库地址。

### 1. 下载代码

```bash
git clone YOUR_REPOSITORY_URL /opt/trojan-panel
cd /opt/trojan-panel
```

### 2. 创建运行账户与目录

```bash
useradd --system --home /opt/trojan-panel --shell /usr/sbin/nologin trojan-panel || true
install -d -m 0750 /etc/trojan-panel
install -d -o trojan-panel -g trojan-panel -m 0700 /var/lib/trojan-panel
install -d -m 0750 /usr/local/libexec/trojan-panel
```

### 3. 设置 Panel 登录信息

```bash
cp .env.example /etc/trojan-panel/panel.env
nano /etc/trojan-panel/panel.env
```

至少修改：

```ini
PANEL_USER=admin
PANEL_PASSWORD=换成自己的强密码
SESSION_SECRET=替换为随机值
```

生成随机 `SESSION_SECRET`：

```bash
openssl rand -hex 32
```

保护配置：

```bash
chown root:trojan-panel /etc/trojan-panel/panel.env
chmod 0640 /etc/trojan-panel/panel.env
```

### 4. 安装程序与服务

```bash
cp app/app.py app/stats_store.py /opt/trojan-panel/
cp -r static /opt/trojan-panel/
install -m 0700 agent/deploy-agent.py /usr/local/libexec/trojan-panel/deploy-agent.py
install -m 0644 systemd/trojan-panel.service.example /etc/systemd/system/trojan-panel.service
install -m 0644 systemd/trojan-panel-deploy.service.example /etc/systemd/system/trojan-panel-deploy.service
install -m 0644 systemd/trojan-go.service.example /etc/systemd/system/magic-panel-trojan.service
systemctl daemon-reload
systemctl enable --now trojan-panel-deploy trojan-panel
```

验证：

```bash
systemctl status trojan-panel trojan-panel-deploy
curl http://127.0.0.1:8000/healthz
```

返回 `{"ok": true}` 即表示 Panel 已启动。

## 第一次打开 Panel

安装脚本会把 Panel 直接暴露到公网 8000 端口。浏览器打开：

```text
http://你的服务器IP:8000
```

再用刚才设置的用户名和密码登录。请同时在云安全组和防火墙中放行 8000 端口。

## 一键部署 Trojan-Go

1. 打开「部署向导」。
2. 填写域名，例如 `proxy.example.com`。
3. 填写证书通知邮箱。
4. 点击「开始配置服务器」。
5. 在「配置进度」等待完成。

Panel 会自动检查或安装 Certbot 和 Trojan-Go、申请或复用证书、生成 Trojan-Go 配置、备份旧配置，并启动服务。

成功后，也可以通过 `https://你的域名/` 访问 Panel。

## 创建第一个 Trojan 用户

在 Dashboard 的「用户实时统计与管理」中点击「添加用户」。

填写用户名称和 Trojan 密码；IP 数、上传限速、下载限速填 `0` 表示不限。保存后立即生效。客户端使用域名、443 端口和该 Trojan 密码连接。

## 日常使用

- 看状态：Dashboard 每两秒更新在线 IP、带宽、流量和日志。
- 改结算周期：点击「编辑计费周期」。
- 管理用户：添加、停用、限速或删除。
- 换域名、修复配置：进入「日常管理」→「重新配置服务器」。
- 看部署结果：进入「配置进度」。

## 更新代码

```bash
cd /opt/trojan-panel
git pull
cp app/app.py app/stats_store.py /opt/trojan-panel/
cp -r static /opt/trojan-panel/
install -m 0700 agent/deploy-agent.py /usr/local/libexec/trojan-panel/deploy-agent.py
systemctl restart trojan-panel-deploy trojan-panel
```

不要覆盖这些运行时数据：

- `/etc/trojan-panel/panel.env`
- `/var/lib/trojan-panel/`
- `/etc/trojan-go/config.json`
- `/etc/letsencrypt/`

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

然后回到 Panel 运行一次「重新配置服务器」。配置备份位于 `/var/lib/trojan-panel/trojan-go-backups/`。

## 不要提交到 Git

`.gitignore` 已覆盖常见运行数据；提交前仍应确认没有密码、`.env`、`users.json`、`config.json`、证书私钥、数据库、日志、部署记录、备份和真实域名/IP/邮箱。

## 目录结构

- `app/`：Panel 后端和流量统计。
- `static/`：Dashboard、用户页、部署页。
- `agent/`：一键部署执行器。
- `systemd/`：服务模板。
- `.env.example`：运行配置示例。

第三方样式依赖见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
