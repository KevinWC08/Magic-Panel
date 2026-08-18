#!/usr/bin/env bash
set -Eeuo pipefail

REPOSITORY_URL="${REPOSITORY_URL:-https://github.com/KevinWC08/Magic-Panel.git}"
BRANCH="${BRANCH:-main}"
INSTALL_DIR="${INSTALL_DIR:-/opt/trojan-panel}"
CONFIG_DIR="/etc/trojan-panel"
STATE_DIR="/var/lib/trojan-panel"
LIBEXEC_DIR="/usr/local/libexec/trojan-panel"

if [[ ${EUID} -ne 0 ]]; then
  echo "请使用 root 运行：sudo bash install.sh"
  exit 1
fi
if ! command -v apt-get >/dev/null 2>&1; then
  echo "当前安装脚本仅支持 Debian/Ubuntu（需要 apt-get）。"
  exit 1
fi

read -r -p "Panel 登录用户名 [admin]: " PANEL_USER
PANEL_USER="${PANEL_USER:-admin}"

while true; do
  read -r -s -p "设置 Panel 登录密码: " PANEL_PASSWORD
  echo
  [[ -n "${PANEL_PASSWORD}" ]] || { echo "密码不能为空。"; continue; }
  read -r -s -p "再次输入密码: " PANEL_PASSWORD_CONFIRM
  echo
  [[ "${PANEL_PASSWORD}" == "${PANEL_PASSWORD_CONFIRM}" ]] || { echo "两次密码不一致，请重试。"; continue; }
  break
done
unset PANEL_PASSWORD_CONFIRM

while true; do
  read -r -p "配置 Trojan-Go 的域名: " TROJAN_DOMAIN
  [[ "${TROJAN_DOMAIN}" == *.* ]] && break
  echo "请输入完整域名，例如 proxy.example.com。"
done
while true; do
  read -r -p "Certbot 通知邮箱: " CERTBOT_EMAIL
  [[ "${CERTBOT_EMAIL}" == *@*.* ]] && break
  echo "请输入有效邮箱。"
done

echo "安装基础依赖…"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y python3 git openssl curl certbot unzip
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow 8000/tcp
  ufw allow 80/tcp
  ufw allow 443/tcp
fi

if [[ -d "${INSTALL_DIR}/.git" ]]; then
  echo "检测到已有代码，更新到 ${BRANCH}…"
  git -C "${INSTALL_DIR}" fetch origin "${BRANCH}"
  git -C "${INSTALL_DIR}" checkout "${BRANCH}"
  git -C "${INSTALL_DIR}" pull --ff-only origin "${BRANCH}"
else
  echo "下载 Magic Panel…"
  rm -rf "${INSTALL_DIR}"
  git clone --branch "${BRANCH}" --depth 1 "${REPOSITORY_URL}" "${INSTALL_DIR}"
fi

id trojan-panel >/dev/null 2>&1 || useradd --system --home "${INSTALL_DIR}" --shell /usr/sbin/nologin trojan-panel
install -d -m 0750 "${CONFIG_DIR}"
install -d -o trojan-panel -g trojan-panel -m 0700 "${STATE_DIR}"
install -d -o root -g root -m 0750 "${LIBEXEC_DIR}"
install -d -o root -g root -m 0750 /var/lib/trojan-go

install -m 0644 "${INSTALL_DIR}/app/app.py" "${INSTALL_DIR}/app.py"
install -m 0644 "${INSTALL_DIR}/app/stats_store.py" "${INSTALL_DIR}/stats_store.py"
install -m 0700 "${INSTALL_DIR}/agent/deploy-agent.py" "${LIBEXEC_DIR}/deploy-agent.py"
install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
printf '#!/bin/sh\nsystemctl restart magic-panel-trojan\n' > /etc/letsencrypt/renewal-hooks/deploy/50-magic-panel-trojan-restart
chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/50-magic-panel-trojan-restart

SESSION_SECRET="$(openssl rand -hex 32)"
umask 077
printf 'PANEL_USER=%s\nPANEL_PASSWORD=%s\nSESSION_SECRET=%s\nPANEL_HOST=0.0.0.0\nPANEL_PORT=8000\nPANEL_TLS=0\nPANEL_COOKIE_SECURE=0\nPANEL_TIMEZONE=Asia/Shanghai\nSTATIC_DIR=%s/static\nTROJAN_CLI=/usr/local/bin/trojan-go\nTROJAN_SERVICE=magic-panel-trojan\nTROJAN_API=127.0.0.1:10000\nTROJAN_USERS=%s/users.json\nSTATS_DB=%s/stats.db\nDEPLOYMENT_CONFIG=%s/deployment.json\nDEPLOYMENT_JOBS=%s/deployment-jobs.json\nDEPLOY_SOCKET=/run/trojan-panel-deploy.sock\n' "${PANEL_USER}" "${PANEL_PASSWORD}" "${SESSION_SECRET}" "${INSTALL_DIR}" "${STATE_DIR}" "${STATE_DIR}" "${STATE_DIR}" "${STATE_DIR}" > "${CONFIG_DIR}/panel.env"
chown root:trojan-panel "${CONFIG_DIR}/panel.env"
chmod 0640 "${CONFIG_DIR}/panel.env"
unset PANEL_PASSWORD SESSION_SECRET

install -d -o root -g root -m 0750 /etc/trojan-go /var/lib/trojan-go
if [[ ! -x /usr/local/bin/trojan-go ]]; then
  echo "下载 Trojan-Go…"
  TROJAN_ARCH="$(uname -m)"; [[ "${TROJAN_ARCH}" == "x86_64" ]] && TROJAN_ARCH="amd64"; [[ "${TROJAN_ARCH}" == "aarch64" ]] && TROJAN_ARCH="arm64"
  TROJAN_URL="$(python3 - "${TROJAN_ARCH}" <<'PY'
import json, sys, urllib.request
arch = sys.argv[1]
release = json.load(urllib.request.urlopen('https://api.github.com/repos/p4gefau1t/trojan-go/releases/latest'))
print(next(asset['browser_download_url'] for asset in release['assets'] if asset['name'] == f'trojan-go-linux-{arch}.zip'))
PY
)"
  curl -fsSL "${TROJAN_URL}" -o /tmp/trojan-go.zip
  unzip -p /tmp/trojan-go.zip trojan-go > /usr/local/bin/trojan-go
  chmod 0755 /usr/local/bin/trojan-go
fi
if [[ ! -f /etc/letsencrypt/live/${TROJAN_DOMAIN}/fullchain.pem ]]; then
  echo "申请证书…"
  certbot certonly --standalone --non-interactive --agree-tos --email "${CERTBOT_EMAIL}" -d "${TROJAN_DOMAIN}"
fi
if [[ ! -f /etc/trojan-go/config.json ]]; then
  TROJAN_PASSWORD="$(openssl rand -hex 24)"
  python3 - "${TROJAN_DOMAIN}" "${TROJAN_PASSWORD}" <<'PY'
import json, sys
from pathlib import Path
domain, password = sys.argv[1:]
config = {"run_type": "server", "local_addr": "0.0.0.0", "local_port": 443, "remote_addr": "127.0.0.1", "remote_port": 8000, "password": [password], "ssl": {"cert": f"/etc/letsencrypt/live/{domain}/fullchain.pem", "key": f"/etc/letsencrypt/live/{domain}/privkey.pem", "sni": domain, "fallback_addr": "127.0.0.1", "fallback_port": 8000}, "api": {"enabled": True, "api_addr": "127.0.0.1", "api_port": 10000}}
Path('/etc/trojan-go/config.json').write_text(json.dumps(config, indent=2) + '\n')
PY
  chmod 0600 /etc/trojan-go/config.json
  echo "Trojan-Go 初始密码：${TROJAN_PASSWORD}"
fi

install -m 0644 "${INSTALL_DIR}/systemd/trojan-panel.service.example" /etc/systemd/system/trojan-panel.service
install -m 0644 "${INSTALL_DIR}/systemd/trojan-panel-deploy.service.example" /etc/systemd/system/trojan-panel-deploy.service
install -m 0644 "${INSTALL_DIR}/systemd/trojan-go.service.example" /etc/systemd/system/magic-panel-trojan.service

systemctl daemon-reload
systemctl enable --now trojan-panel-deploy trojan-panel magic-panel-trojan
sleep 1

if ! curl -fsS http://127.0.0.1:8000/healthz >/dev/null; then
  echo "Panel 未能启动，请运行：journalctl -u trojan-panel -n 100 --no-pager"
  exit 1
fi

SERVER_IP="$(hostname -I | awk '{print $1}')"
echo
echo "安装完成。"
echo "浏览器打开：http://${SERVER_IP}:8000"
echo "Trojan-Go、证书和开机自启均已由本脚本完成。"
