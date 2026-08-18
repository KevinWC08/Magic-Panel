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

echo "安装基础依赖…"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y python3 git openssl curl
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

install -m 0644 "${INSTALL_DIR}/systemd/trojan-panel.service.example" /etc/systemd/system/trojan-panel.service
install -m 0644 "${INSTALL_DIR}/systemd/trojan-panel-deploy.service.example" /etc/systemd/system/trojan-panel-deploy.service
install -m 0644 "${INSTALL_DIR}/systemd/trojan-go.service.example" /etc/systemd/system/magic-panel-trojan.service

systemctl daemon-reload
systemctl enable --now trojan-panel-deploy trojan-panel
sleep 1

if ! curl -fsS http://127.0.0.1:8000/healthz >/dev/null; then
  echo "Panel 未能启动，请运行：journalctl -u trojan-panel -n 100 --no-pager"
  exit 1
fi

SERVER_IP="$(hostname -I | awk '{print $1}')"
echo
echo "安装完成。"
echo "浏览器打开：http://${SERVER_IP}:8000"
echo "登录后进入“部署向导”，填写域名和邮箱，再点击“开始配置服务器”。"
