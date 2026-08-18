"use strict";

const $ = (id) => document.getElementById(id);
const userId = document.body.dataset.userId;
let csrf = "";
let currentUser = null;
let activeAlertIds = [];
let formInitialized = false;
let loading = false;

function fmtBytes(value) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let number = Number(value || 0), index = 0;
  while (number >= 1024 && index < units.length - 1) { number /= 1024; index++; }
  const digits = number >= 100 || index === 0 ? 0 : number >= 10 ? 1 : 2;
  return `${number.toFixed(digits)} ${units[index]}`;
}
function fmtRate(value) { return `${fmtBytes(value)}/s`; }
function text(id, value) { $(id).textContent = value; }

function drawChart(history) {
  const width = 1000, height = 280;
  const speedMax = Math.max(1024, ...history.flatMap(point => [point.upload_speed, point.download_speed])) * 1.1;
  const ipMax = Math.max(1, ...history.map(point => point.ip_current));
  const denominator = Math.max(1, history.length - 1);
  const points = (field, max) => history.map((point, index) => {
    const x = index / denominator * width;
    const y = height - Number(point[field] || 0) / max * (height - 18) - 8;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  $("detail-upload-line").setAttribute("points", points("upload_speed", speedMax));
  $("detail-download-line").setAttribute("points", points("download_speed", speedMax));
  $("detail-ip-line").setAttribute("points", points("ip_current", ipMax));
  text("detail-chart-max", `${fmtRate(speedMax)} · IP ${ipMax}`);
  text("axis-start", history.length ? new Date(history[0].timestamp * 1000).toLocaleString("zh-CN", {hour12: false, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "暂无缓存");
}

function renderAlerts(alerts) {
  activeAlertIds = alerts.map(alert => alert.id);
  const list = $("alert-list"); list.replaceChildren();
  alerts.forEach((alert) => {
    const row = document.createElement("div"); row.textContent = `${alert.message}（当前 ${Number(alert.value).toFixed(1)}）`; list.appendChild(row);
  });
  $("alert-banner").classList.toggle("hidden", !alerts.length);
}

function renderAlertHistory(alerts) {
  const body = $("alert-history"); body.replaceChildren();
  if (!alerts.length) {
    const row = document.createElement("tr"), cell = document.createElement("td");
    cell.colSpan = 4; cell.className = "empty-row"; cell.textContent = "暂无报警记录"; row.appendChild(cell); body.appendChild(row); return;
  }
  alerts.forEach((alert) => {
    const row = document.createElement("tr");
    const values = [
      new Date(alert.created_at * 1000).toLocaleString("zh-CN", {hour12: false}),
      alert.message,
      `${Number(alert.value).toFixed(1)} / ${Number(alert.threshold).toFixed(1)}`,
      alert.active ? (alert.dismissed ? "已关闭提醒" : "报警中") : "已恢复",
    ];
    values.forEach((value, index) => { const cell = document.createElement("td"); cell.textContent = value; if (index === 3) cell.className = alert.active && !alert.dismissed ? "alert-active-text" : ""; row.appendChild(cell); });
    body.appendChild(row);
  });
}

function fillForm(user) {
  text("detail-form-name", "");
  $("detail-form-name").value = user.name; $("detail-form-password").value = "";
  $("detail-form-ip").value = user.ip_limit;
  $("detail-form-up").value = user.upload_limit / 1048576;
  $("detail-form-down").value = user.download_limit / 1048576;
  formInitialized = true;
}

function render(data) {
  csrf = data.csrf; currentUser = data.user;
  const user = data.user, summary = data.summary;
  text("detail-name", user.name); text("detail-hash", user.hash_short);
  $("detail-state").className = `state-pill ${user.enabled ? "enabled" : "disabled"}`;
  text("detail-state", user.enabled ? "已启用" : "已停用");
  text("detail-updated", new Date(data.timestamp * 1000).toLocaleTimeString("zh-CN", {hour12: false}));
  text("detail-online", user.ip_current); text("detail-max-ip", summary.max_ip_24h);
  text("detail-speed", fmtRate(user.upload_speed + user.download_speed));
  text("detail-up-speed", fmtRate(user.upload_speed)); text("detail-down-speed", fmtRate(user.download_speed));
  text("detail-day-total", fmtBytes(summary.upload_24h + summary.download_24h));
  text("detail-day-up", fmtBytes(summary.upload_24h)); text("detail-day-down", fmtBytes(summary.download_24h));
  text("detail-life-total", fmtBytes(user.cycle_upload + user.cycle_download));
  text("detail-life-up", fmtBytes(user.cycle_upload)); text("detail-life-down", fmtBytes(user.cycle_download));
  text("detail-session-up", fmtBytes(user.upload_total)); text("detail-session-down", fmtBytes(user.download_total));
  text("detail-ip-limit", user.ip_limit ? `${user.ip_limit} 个 IP` : "不限制");
  text("detail-up-limit", user.upload_limit ? fmtRate(user.upload_limit) : "不限制");
  text("detail-down-limit", user.download_limit ? fmtRate(user.download_limit) : "不限制");
  text("detail-samples", Number(summary.samples).toLocaleString("zh-CN"));
  $("detail-toggle").textContent = user.enabled ? "停用用户" : "启用用户";
  $("detail-toggle").className = `ui ${user.enabled ? "orange" : "green"} basic button`;
  if (!formInitialized) fillForm(user);
  drawChart(data.history); renderAlerts(data.active_alerts || []); renderAlertHistory(data.alerts || []);
}

async function loadDetail() {
  if (loading) return; loading = true;
  try {
    const response = await fetch(`/api/users/${encodeURIComponent(userId)}/detail`, {cache: "no-store"});
    if (response.status === 401) { location.href = "/login"; return; }
    const data = await response.json(); if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    render(data); $("detail-error").classList.add("hidden");
  } catch (error) { $("detail-error").textContent = error.message; $("detail-error").classList.remove("hidden"); }
  finally { loading = false; }
}

function payload(enabled = currentUser.enabled) {
  return {id: userId, name: $("detail-form-name").value, password: $("detail-form-password").value, enabled,
    ip_limit: $("detail-form-ip").value, upload_limit_mib: $("detail-form-up").value, download_limit_mib: $("detail-form-down").value};
}

async function manage(action, body) {
  const response = await fetch(`/api/manage/users/${action}`, {method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({})); if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`); return data;
}

function message(value, error = false) { const box = $("detail-message"); box.textContent = value; box.className = `ui ${error ? "negative" : "positive"} message`; }

$("detail-form").addEventListener("submit", async (event) => {
  event.preventDefault(); const button = $("detail-save"); button.disabled = true; button.classList.add("loading");
  try { await manage("update", payload()); formInitialized = false; await loadDetail(); message("设置已保存并立即生效"); }
  catch (error) { message(error.message, true); } finally { button.disabled = false; button.classList.remove("loading"); }
});
$("detail-toggle").addEventListener("click", async () => {
  const button = $("detail-toggle"); button.disabled = true;
  try { await manage("update", payload(!currentUser.enabled)); formInitialized = false; await loadDetail(); message(currentUser.enabled ? "用户已启用" : "用户已停用"); }
  catch (error) { message(error.message, true); } finally { button.disabled = false; }
});
$("detail-delete").addEventListener("click", async () => {
  if (!confirm(`确定删除“${currentUser.name}”吗？长期统计记录仍会保留在服务器数据库中。`)) return;
  try { await manage("delete", {id: userId}); location.href = "/"; } catch (error) { message(error.message, true); }
});
$("dismiss-alerts").addEventListener("click", async () => {
  const response = await fetch("/api/alerts/dismiss", {method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf}, body: JSON.stringify({ids: activeAlertIds})});
  if (response.ok) { $("alert-banner").classList.add("hidden"); activeAlertIds = []; }
});

loadDetail(); setInterval(loadDetail, 10000);
