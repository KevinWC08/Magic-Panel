"use strict";

const $ = (id) => document.getElementById(id);
const series = [];
let refreshing = false;
let csrf = "";
let currentUsers = [];
let activeAlertIds = [];

function fmtBytes(value) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let n = Number(value || 0), index = 0;
  while (n >= 1024 && index < units.length - 1) { n /= 1024; index++; }
  const digits = n >= 100 || index === 0 ? 0 : n >= 10 ? 1 : 2;
  return `${n.toFixed(digits)} ${units[index]}`;
}

function fmtRate(value) { return `${fmtBytes(value)}/s`; }

function fmtDuration(seconds) {
  seconds = Math.max(0, Number(seconds || 0));
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days) return `${days}天 ${hours}小时`;
  if (hours) return `${hours}小时 ${minutes}分`;
  return `${minutes}分 ${Math.floor(seconds % 60)}秒`;
}

function text(id, value) { $(id).textContent = value; }

function renderChart(upload, download, timestamp) {
  const point = {upload: Number(upload || 0), download: Number(download || 0), timestamp: Number(timestamp || Date.now() / 1000)};
  const last = series[series.length - 1];
  if (!last || point.timestamp > last.timestamp) series.push(point);
  const cutoff = point.timestamp - 120;
  while (series.length && series[0].timestamp < cutoff) series.shift();
  const max = Math.max(1024, ...series.flatMap(item => [item.upload, item.download])) * 1.12;
  const width = 800, height = 220, denominator = Math.max(1, series.length - 1);
  const points = (field) => series.map((item, index) => {
    const x = index / denominator * width;
    const y = height - item[field] / max * (height - 18) - 8;
    return x.toFixed(1) + "," + y.toFixed(1);
  }).join(" ");
  $("upload-line").setAttribute("points", points("upload"));
  $("download-line").setAttribute("points", points("download"));
  text("chart-max", fmtRate(max));
}

function seedChart(history) {
  history.forEach(point => renderChart(point.upload_speed, point.download_speed, point.timestamp));
}

function cell(row, value, className = "") {
  const td = document.createElement("td");
  td.textContent = value;
  if (className) td.className = className;
  row.appendChild(td);
}

function renderUsers(users) {
  const body = $("users-body"); body.replaceChildren();
  if (!users.length) {
    const row = document.createElement("tr");
    const td = document.createElement("td"); td.colSpan = 8; td.className = "empty-row";
    td.textContent = "API 中暂无配置用户"; row.appendChild(td); body.appendChild(row); return;
  }
  users.forEach((user) => {
    const row = document.createElement("tr");
    if (!user.enabled) row.className = "disabled-user";
    const identity = document.createElement("td");
    const title = document.createElement(user.id ? "a" : "strong"); title.textContent = user.name;
    if (user.id) { title.href = `/users/${encodeURIComponent(user.id)}`; title.className = "user-link"; }
    const hash = document.createElement("code"); hash.textContent = user.hash_short;
    identity.append(title, hash); row.appendChild(identity);
    const status = document.createElement("td");
    const state = document.createElement("span"); state.className = `state-pill ${user.enabled ? "enabled" : "disabled"}`;
    state.textContent = user.enabled ? "已启用" : "已停用"; status.appendChild(state); row.appendChild(status);
    const online = document.createElement("td");
    const badge = document.createElement("span"); badge.className = `online-pill ${user.ip_current ? "online" : "offline"}`;
    badge.textContent = user.ip_current ? `${user.ip_current} 在线` : "离线"; online.appendChild(badge); row.appendChild(online);
    cell(row, fmtRate(user.upload_speed), "numeric up-text");
    cell(row, fmtRate(user.download_speed), "numeric down-text");
    cell(row, fmtBytes((user.lifetime_upload || 0) + (user.lifetime_download || 0)), "numeric strong-cell");
    const limits = document.createElement("td"); limits.className = "limits-cell";
    const ip = user.ip_limit ? `${user.ip_limit} IP` : "IP 不限";
    const up = user.upload_limit ? `↑ ${fmtRate(user.upload_limit)}` : "↑ 不限";
    const down = user.download_limit ? `↓ ${fmtRate(user.download_limit)}` : "↓ 不限";
    limits.textContent = `${ip} · ${up} · ${down}`; row.appendChild(limits);
    const actions = document.createElement("td"); actions.className = "row-actions";
    if (user.managed) {
      const edit = document.createElement("button"); edit.className = "ui mini basic button"; edit.textContent = "设置"; edit.dataset.action = "edit"; edit.dataset.id = user.id;
      const toggle = document.createElement("button"); toggle.className = `ui mini basic ${user.enabled ? "orange" : "green"} button`; toggle.textContent = user.enabled ? "停用" : "启用"; toggle.dataset.action = "toggle"; toggle.dataset.id = user.id;
      const remove = document.createElement("button"); remove.className = "ui mini basic red button"; remove.textContent = "删除"; remove.dataset.action = "delete"; remove.dataset.id = user.id;
      actions.append(edit, toggle, remove);
    } else {
      actions.textContent = "外部管理";
    }
    row.appendChild(actions);
    body.appendChild(row);
  });
}

function updateSnapshot(data) {
  const totals = data.totals, process = data.process, host = data.host;
  csrf = data.csrf || csrf; currentUsers = data.users;
  text("online-ips", totals.online_ips);
  text("configured-users", totals.configured_users);
  text("total-speed", fmtRate(totals.upload_speed + totals.download_speed));
  text("up-speed", fmtRate(totals.upload_speed)); text("down-speed", fmtRate(totals.download_speed));
  text("total-traffic", fmtBytes(totals.cycle_upload + totals.cycle_download));
  text("up-total", fmtBytes(totals.cycle_upload)); text("down-total", fmtBytes(totals.cycle_download));
  text("connections", totals.connections); text("uptime", fmtDuration(process.uptime));
  text("pid", process.pid || "--"); text("cpu", `${process.cpu_percent.toFixed(1)}%`);
  text("rss", fmtBytes(process.rss));
  const memoryPercent = host.memory_total ? host.memory_used / host.memory_total * 100 : 0;
  text("system-memory", `${memoryPercent.toFixed(1)}%`); text("load", host.load.map(n => n.toFixed(2)).join(" / "));
  text("updated-at", new Date(data.timestamp * 1000).toLocaleTimeString("zh-CN", {hour12: false}));
  renderUsers(data.users); if (data.bandwidth_history) seedChart(data.bandwidth_history); renderChart(totals.upload_speed, totals.download_speed, data.timestamp);
  const ok = data.api_ok;
  $("live-state").classList.toggle("offline", !ok);
  $("live-state").querySelector("span").textContent = ok ? "实时数据正常" : "数据源异常";
  $("service-badge").className = `ui tiny ${ok ? "green" : "red"} label`;
  $("service-badge").textContent = ok ? "运行中" : "异常";
  $("error-banner").classList.toggle("hidden", ok);
  text("error-text", data.error || "");
  renderAlerts(data.alerts || []);
}

function renderAlerts(alerts) {
  activeAlertIds = alerts.map(alert => alert.id);
  const banner = $("alert-banner"), list = $("alert-list"); list.replaceChildren();
  alerts.forEach((alert) => {
    const line = document.createElement("div");
    const when = new Date(alert.created_at * 1000).toLocaleTimeString("zh-CN", {hour12: false});
    line.textContent = `${alert.message}（当前 ${Number(alert.value).toFixed(1)}，${when}）`;
    list.appendChild(line);
  });
  banner.classList.toggle("hidden", !alerts.length);
}

async function loadBillingSettings() {
  const response = await fetch("/api/settings", {cache: "no-store"});
  if (!response.ok) return;
  const data = await response.json();
  const select = $("billing-cycle-day");
  if (!select.options.length) for (let day = 1; day <= 31; day++) select.add(new Option("每月 " + day + " 日", day));
  select.value = String(data.cycle_day);
  text("billing-period-label", data.period_label || "");
}

async function saveBillingSettings() {
  const response = await fetch("/api/settings/billing-cycle", {
    method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
    body: JSON.stringify({cycle_day: Number($("billing-cycle-day").value)}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
  text("billing-period-label", data.period_label || "");
  $("billing-dialog").close();
  await refreshSnapshot();
}

async function refreshSnapshot() {
  if (refreshing) return; refreshing = true;
  try {
    const response = await fetch("/api/snapshot", {cache: "no-store"});
    if (response.status === 401) { location.href = "/login"; return; }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    updateSnapshot(await response.json());
  } catch (error) {
    $("live-state").classList.add("offline");
    $("live-state").querySelector("span").textContent = "面板连接中断";
    $("error-banner").classList.remove("hidden"); text("error-text", error.message);
  } finally { refreshing = false; }
}

function logLineClass(line) {
  if (line.includes("[ERROR]") || line.includes("[FATAL]")) return "error";
  if (line.includes("[WARN]")) return "warn";
  if (line.includes("[INFO]")) return "info";
  return "";
}

async function refreshLogs() {
  try {
    const response = await fetch("/api/logs?limit=180", {cache: "no-store"});
    if (response.status === 401) { location.href = "/login"; return; }
    const data = await response.json();
    const view = $("log-view"); const shouldScroll = $("auto-scroll").checked;
    const fragment = document.createDocumentFragment();
    data.lines.forEach((line) => { const span = document.createElement("span"); span.className = logLineClass(line); span.textContent = line + "\n"; fragment.appendChild(span); });
    view.replaceChildren(fragment); if (shouldScroll) view.scrollTop = view.scrollHeight;
  } catch (_) { /* The status banner already reports connectivity. */ }
}

function showManageMessage(message, isError = false) {
  const box = $("manage-message"); box.textContent = message;
  box.className = `ui ${isError ? "negative" : "positive"} message`;
  setTimeout(() => box.classList.add("hidden"), 5000);
}

function userPayload(user, enabled = user.enabled) {
  return {
    id: user.id,
    name: user.name,
    enabled,
    ip_limit: user.ip_limit,
    upload_limit_mib: user.upload_limit / 1048576,
    download_limit_mib: user.download_limit / 1048576,
  };
}

async function manageUser(action, payload) {
  const response = await fetch(`/api/manage/users/${action}`, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
    body: JSON.stringify(payload),
  });
  if (response.status === 401) { location.href = "/login"; return; }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  await refreshSnapshot();
}

function openUserDialog(user = null) {
  $("user-form").reset(); $("form-error").classList.add("hidden");
  $("user-id").value = user ? user.id : "";
  $("dialog-title").textContent = user ? `设置 ${user.name}` : "添加用户";
  $("user-name").value = user ? user.name : "";
  $("user-password").value = ""; $("user-password").type = "password"; $("user-password").required = !user;
  $("user-ip-limit").value = user ? user.ip_limit : 0;
  $("user-upload-limit").value = user ? user.upload_limit / 1048576 : 0;
  $("user-download-limit").value = user ? user.download_limit / 1048576 : 0;
  $("user-enabled").checked = user ? user.enabled : true;
  $("user-dialog").showModal();
}

$("add-user").addEventListener("click", () => openUserDialog());
$("close-dialog").addEventListener("click", () => $("user-dialog").close());
$("cancel-user").addEventListener("click", () => $("user-dialog").close());
$("generate-password").addEventListener("click", () => {
  const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  $("user-password").value = Array.from(bytes, value => alphabet[value % alphabet.length]).join("");
  $("user-password").type = "text";
});

$("users-body").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]"); if (!button) return;
  const user = currentUsers.find(item => item.id === button.dataset.id); if (!user) return;
  if (button.dataset.action === "edit") { openUserDialog(user); return; }
  if (button.dataset.action === "delete" && !confirm(`确定删除“${user.name}”吗？该密码会立即失效。`)) return;
  button.disabled = true;
  try {
    if (button.dataset.action === "toggle") {
      await manageUser("update", userPayload(user, !user.enabled));
      showManageMessage(`${user.name} 已${user.enabled ? "停用" : "启用"}`);
    } else if (button.dataset.action === "delete") {
      await manageUser("delete", {id: user.id}); showManageMessage(`${user.name} 已删除`);
    }
  } catch (error) { showManageMessage(error.message, true); }
  finally { button.disabled = false; }
});

$("user-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const id = $("user-id").value;
  const payload = {
    id,
    name: $("user-name").value,
    password: $("user-password").value,
    enabled: $("user-enabled").checked,
    ip_limit: $("user-ip-limit").value,
    upload_limit_mib: $("user-upload-limit").value,
    download_limit_mib: $("user-download-limit").value,
  };
  const save = $("save-user"); save.disabled = true; save.classList.add("loading");
  try {
    await manageUser(id ? "update" : "add", payload);
    $("user-dialog").close(); showManageMessage(id ? "用户设置已更新并立即生效" : "用户已添加并立即生效");
  } catch (error) {
    $("form-error").textContent = error.message; $("form-error").classList.remove("hidden");
  } finally { save.disabled = false; save.classList.remove("loading"); }
});

$("reboot-server").addEventListener("click", async () => {
  if (!confirm("确定要立即重启整台服务器吗？所有 VPN 连接会暂时中断，通常会在 1–3 分钟内恢复。")) return;
  const button = $("reboot-server"); button.disabled = true; button.classList.add("loading");
  try {
    const response = await fetch("/api/manage/server/reboot", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
      body: "{}",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    $("reboot-overlay").classList.remove("hidden");
    let wentOffline = false;
    const poll = setInterval(async () => {
      try {
        const health = await fetch(`/healthz?t=${Date.now()}`, {cache: "no-store"});
        if (!health.ok) throw new Error("offline");
        if (wentOffline) {
          clearInterval(poll); text("reboot-status", "服务器已恢复，正在重新载入面板…");
          setTimeout(() => location.reload(), 800);
        } else {
          text("reboot-status", "重启命令已发送，等待服务器离线…");
        }
      } catch (_) {
        wentOffline = true; text("reboot-status", "服务器已离线，等待重新启动…");
      }
    }, 2500);
  } catch (error) {
    button.disabled = false; button.classList.remove("loading"); showManageMessage(error.message, true);
  }
});

$("dismiss-alerts").addEventListener("click", async () => {
  if (!activeAlertIds.length) return;
  try {
    const response = await fetch("/api/alerts/dismiss", {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
      body: JSON.stringify({ids: activeAlertIds}),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    $("alert-banner").classList.add("hidden"); activeAlertIds = [];
  } catch (error) { showManageMessage(`无法关闭提醒：${error.message}`, true); }
});

$("refresh").addEventListener("click", () => { refreshSnapshot(); refreshLogs(); });
$("edit-billing-cycle").addEventListener("click", () => {
  $("billing-form-error").classList.add("hidden");
  $("billing-dialog").showModal();
});
$("close-billing-dialog").addEventListener("click", () => $("billing-dialog").close());
$("cancel-billing-cycle").addEventListener("click", () => $("billing-dialog").close());
$("billing-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("save-billing-cycle");
  button.disabled = true; button.classList.add("loading");
  try { await saveBillingSettings(); showManageMessage("计费周期已更新"); }
  catch (error) { $("billing-form-error").textContent = error.message; $("billing-form-error").classList.remove("hidden"); }
  finally { button.disabled = false; button.classList.remove("loading"); }
});
$("clear-log").addEventListener("click", () => { $("log-view").textContent = "日志视图已清空；下次刷新后恢复。"; });
async function bootstrap() {
  await refreshSnapshot();
  await loadBillingSettings();
  await refreshLogs();
  setInterval(refreshSnapshot, 2000);
  setInterval(refreshLogs, 2000);
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => bootstrap().catch(() => {}), {once: true});
} else {
  bootstrap().catch(() => {});
}
