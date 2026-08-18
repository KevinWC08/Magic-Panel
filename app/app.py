#!/usr/bin/env python3
"""Small, dependency-free dashboard and user manager for Trojan-Go."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from stats_store import StatsStore


HOST = os.environ.get("PANEL_HOST", "0.0.0.0")
PORT = int(os.environ.get("PANEL_PORT", "8000"))
COOKIE_SECURE = os.environ.get("PANEL_COOKIE_SECURE", os.environ.get("PANEL_TLS", "1")).strip().lower() not in {"0", "false", "no"}
PANEL_USER = os.environ.get("PANEL_USER", "admin")
PANEL_PASSWORD = os.environ["PANEL_PASSWORD"]
SESSION_SECRET = bytes.fromhex(os.environ["SESSION_SECRET"])
SESSION_TTL = 12 * 60 * 60
STATIC_DIR = Path(os.environ.get("STATIC_DIR", "/opt/trojan-panel/static"))
CLI = os.environ.get("TROJAN_CLI", "/usr/local/libexec/trojan-panel/trojan-go")
API_ADDR = os.environ.get("TROJAN_API", "127.0.0.1:10000")
TROJAN_SERVICE = os.environ.get("TROJAN_SERVICE", "magic-panel-trojan")
USERS_FILE = Path(os.environ.get("TROJAN_USERS", "/var/lib/trojan-panel/users.json"))
STATS_DB = Path(os.environ.get("STATS_DB", "/var/lib/trojan-panel/stats.db"))
MANAGE_LOCK = threading.RLock()
MANAGED_SERVICES = (TROJAN_SERVICE, "trojan-panel")
DEPLOYMENT_JOBS = Path(os.environ.get("DEPLOYMENT_JOBS", "/var/lib/trojan-panel/deployment-jobs.json"))
DEPLOY_SOCKET = "/run/trojan-panel-deploy.sock"
def agent(payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(4); c.connect(DEPLOY_SOCKET); c.sendall(json.dumps(payload).encode()); return json.loads(c.recv(65536).decode())


def deployment_jobs() -> list[dict]:
    try:
        data = json.loads(DEPLOYMENT_JOBS.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []

def record_deployment_job(kind: str, status: str, details: list[dict]) -> dict:
    job = {"id": secrets.token_hex(8), "kind": kind, "status": status, "created_at": int(time.time()), "details": details}
    jobs = deployment_jobs()
    jobs.insert(0, job)
    DEPLOYMENT_JOBS.parent.mkdir(parents=True, exist_ok=True)
    temp = DEPLOYMENT_JOBS.with_suffix(".tmp")
    temp.write_text(json.dumps(jobs[:50], ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(DEPLOYMENT_JOBS)
    return job

def _check(name: str, ok: bool, message: str, hint: str = "") -> dict:
    return {"name": name, "ok": ok, "message": message, "hint": hint}

def deployment_preflight() -> dict:
    config = load_deployment_config()
    checks: list[dict] = []
    domain = config.get("domain", "")
    try:
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(domain, None)})
        checks.append(_check("域名解析", bool(addresses), ", ".join(addresses) or "未解析", "域名 A/AAAA 记录应指向本机公网地址"))
    except OSError as exc:
        checks.append(_check("域名解析", False, f"无法解析：{exc}", "先完成 DNS 解析再申请证书"))
    certbot = shutil.which("certbot")
    checks.append(_check("Certbot", bool(certbot), certbot or "未安装", "可在安装组件步骤安装"))
    binary = Path(CLI)
    checks.append(_check("Trojan-Go", binary.exists() and os.access(binary, os.X_OK), str(binary) if binary.exists() else "未安装", "可在安装组件步骤下载官方发行版"))
    for service in MANAGED_SERVICES:
        try:
            status = managed_service_status(service)
            checks.append(_check(f"{service} 服务", status["active"] == "active", f'{status["active"]}，开机自启：{status["enabled"]}', "服务应用后会自动复检"))
        except (OSError, subprocess.SubprocessError):
            checks.append(_check(f"{service} 服务", False, "无法读取 systemd 状态", "检查 systemd 与服务单元"))
    cert = Path(f"/etc/letsencrypt/live/{domain}/fullchain.pem")
    key = Path(f"/etc/letsencrypt/live/{domain}/privkey.pem")
    try:
        tls = agent({"action": "status"}).get("tls", {})
    except (OSError, ValueError, TypeError):
        tls = {}
    cert_available = bool(tls.get("cert_exists")) and bool(tls.get("key_exists"))
    checks.append(_check("TLS 证书", cert_available, "已找到证书文件" if cert_available else "尚未找到证书", "申请证书前必须确保 80 端口可从公网访问"))
    configured_cert = str(tls.get("cert", ""))
    configured_key = str(tls.get("key", ""))
    configured_sni = str(tls.get("sni", ""))
    tls_ok = cert_available and configured_cert == str(cert) and configured_key == str(key) and configured_sni == domain
    if tls:
        message = f"SNI={configured_sni or '未设置'}；证书路径={'一致' if configured_cert == str(cert) else '不一致'}；私钥路径={'一致' if configured_key == str(key) else '不一致'}"
        checks.append(_check("Trojan-Go TLS 配置", tls_ok, message, "保存全局域名后，应用配置以同步 SNI 和证书路径"))
    else:
        checks.append(_check("Trojan-Go TLS 配置", False, "无法读取 TLS 配置状态", "检查 Trojan-Go 配置文件"))
    try:
        listener = subprocess.run(["ss", "-lntH"], capture_output=True, text=True, timeout=3).stdout
        checks.append(_check("HTTPS 443 端口", ":443" in listener, "正在监听" if ":443" in listener else "未监听", "应用 Trojan-Go 配置后应监听 443"))
    except (OSError, subprocess.SubprocessError):
        checks.append(_check("HTTPS 443 端口", False, "无法检查监听状态", "检查 ss 工具与系统权限"))
    return {"config": config, "checks": checks, "passed": all(item["ok"] for item in checks)}


DEPLOYMENT_CONFIG = Path(os.environ.get("DEPLOYMENT_CONFIG", "/var/lib/trojan-panel/deployment.json"))

def load_deployment_config() -> dict:
    try:
        value = json.loads(DEPLOYMENT_CONFIG.read_text("utf-8"))
        if isinstance(value, dict):
            return value
    except (OSError, ValueError):
        pass
    return {"domain": "proxy.example.com", "certbot_email": "admin@example.com"}

def save_deployment_config(payload: dict) -> dict:
    domain = str(payload.get("domain", "")).strip().lower()
    email = str(payload.get("certbot_email", "")).strip()
    if not re.fullmatch(r"(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", domain):
        raise ValueError("域名格式不正确")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("Certbot 邮箱格式不正确")
    value = {"domain": domain, "certbot_email": email}
    DEPLOYMENT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    temporary = DEPLOYMENT_CONFIG.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(DEPLOYMENT_CONFIG)
    return value



def managed_service_status(name: str) -> dict:
    if name not in MANAGED_SERVICES:
        raise ValueError("不支持的服务")
    active = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=4)
    enabled = subprocess.run(["systemctl", "is-enabled", name], capture_output=True, text=True, timeout=4)
    return {"name": name, "active": active.stdout.strip() or "unknown", "enabled": enabled.stdout.strip() or "unknown"}

def managed_status() -> dict:
    services = []
    for name in MANAGED_SERVICES:
        try:
            services.append(managed_service_status(name))
        except (OSError, subprocess.SubprocessError):
            services.append({"name": name, "active": "unknown", "enabled": "unknown"})
    return {"services": services, "global_config": load_deployment_config(), "deployment": {
        "panel_dir": str(Path(__file__).resolve().parent),
        "users_file": str(USERS_FILE),
        "stats_db": str(STATS_DB),
        "panel_bind": f"{HOST}:{PORT}",
        "trojan_api": API_ADDR,
        "timezone": os.environ.get("PANEL_TIMEZONE", "Asia/Shanghai"),
    }}




def b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_session() -> str:
    payload = f"{int(time.time())}:{secrets.token_hex(12)}".encode()
    signature = hmac.new(SESSION_SECRET, payload, hashlib.sha256).digest()
    return b64encode(payload + b"." + signature)


def valid_session(value: str | None) -> bool:
    if not value:
        return False
    try:
        raw = b64decode(value)
        payload, signature = raw.rsplit(b".", 1)
        expected = hmac.new(SESSION_SECRET, payload, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            return False
        issued = int(payload.split(b":", 1)[0])
        return 0 <= time.time() - issued <= SESSION_TTL
    except (ValueError, TypeError, base64.binascii.Error):
        return False


def csrf_token(session: str) -> str:
    return hmac.new(SESSION_SECRET, f"csrf:{session}".encode(), hashlib.sha256).hexdigest()


def tail_lines(path: Path, limit: int) -> list[str]:
    """Read the last N lines without loading the whole log file."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            block = 8192
            data = b""
            while position > 0 and data.count(b"\n") <= limit:
                take = min(block, position)
                position -= take
                handle.seek(position)
                data = handle.read(take) + data
            return [line.decode("utf-8", "replace") for line in data.splitlines()[-limit:]]
    except OSError as exc:
        return [f"[面板] 无法读取日志：{exc}"]


def password_hash(password: str) -> str:
    return hashlib.sha224(password.encode("utf-8")).hexdigest()


def load_user_store() -> dict:
    try:
        data = json.loads(USERS_FILE.read_text("utf-8"))
    except FileNotFoundError:
        return {"version": 1, "users": []}
    if not isinstance(data, dict) or not isinstance(data.get("users"), list):
        raise ValueError("用户配置文件格式不正确")
    data.setdefault("retired_hashes", [])
    return data


def save_user_store(data: dict) -> None:
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = USERS_FILE.with_suffix(".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, USERS_FILE)


def api_list() -> list[dict]:
    result = subprocess.run(
        [CLI, "-api-addr", API_ADDR, "-api", "list"],
        text=True,
        capture_output=True,
        timeout=4,
        check=True,
    )
    output = result.stdout.strip()
    start, end = output.find("["), output.rfind("]")
    if start < 0 or end < start:
        raise ValueError("Trojan API 未返回 JSON")
    return json.loads(output[start : end + 1])


def api_set(action: str, password: str, user: dict | None = None) -> None:
    command = [
        CLI,
        "-api-addr",
        API_ADDR,
        "-api",
        "set",
        f"-{action}-profile",
        "-target-password",
        password,
    ]
    if action == "modify" and user is not None:
        command.extend(
            [
                "-ip-limit",
                str(user["ip_limit"]),
                "-upload-speed-limit",
                str(user["upload_limit"]),
                "-download-speed-limit",
                str(user["download_limit"]),
            ]
        )
    result = subprocess.run(command, text=True, capture_output=True, timeout=5)
    if result.returncode:
        message = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(message[-1] if message else f"Trojan API 操作失败（{result.returncode}）")


def api_delete_hash(digest: str) -> None:
    result = subprocess.run(
        [CLI, "-api-addr", API_ADDR, "-api", "set", "-delete-profile", "-target-hash", digest],
        text=True,
        capture_output=True,
        timeout=5,
    )
    if result.returncode:
        message = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(message[-1] if message else f"Trojan API 操作失败（{result.returncode}）")


def raw_user_hash(item: dict) -> str:
    status = item.get("status", item)
    user = status.get("user", item.get("user", {}))
    return str(user.get("hash", ""))


def reconcile_users() -> None:
    """Restore managed users and limits after Trojan-Go restarts."""
    with MANAGE_LOCK:
        state = load_user_store()
        existing = {raw_user_hash(item) for item in api_list()}
        for user in state["users"]:
            digest = password_hash(user["password"])
            if user.get("enabled", True):
                if digest not in existing:
                    api_set("add", user["password"])
                api_set("modify", user["password"], user)
            elif digest in existing:
                api_set("delete", user["password"])
        for digest in state.get("retired_hashes", []):
            if digest in existing:
                api_delete_hash(digest)


def reconciliation_worker() -> None:
    last_pid = 0
    while True:
        try:
            result = subprocess.run(
                ["systemctl", "show", TROJAN_SERVICE, "--property=MainPID", "--value"],
                text=True,
                capture_output=True,
                timeout=2,
                check=True,
            )
            pid = int(result.stdout.strip() or "0")
            if pid > 0 and pid != last_pid:
                reconcile_users()
                last_pid = pid
        except Exception as exc:
            print(f"User reconciliation pending: {exc}", flush=True)
        time.sleep(2)


def parse_limit(value: object, label: str) -> int:
    try:
        number = float(value or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是数字") from exc
    if number < 0 or number > 10240:
        raise ValueError(f"{label}必须在 0–10240 MiB/s 之间")
    return round(number * 1024 * 1024)


def validated_user(payload: dict, previous: dict | None = None) -> dict:
    name = str(payload.get("name", previous["name"] if previous else "")).strip()
    password = str(payload.get("password") or (previous["password"] if previous else ""))
    if not 1 <= len(name) <= 40:
        raise ValueError("用户名称长度必须为 1–40 个字符")
    if not 8 <= len(password) <= 128:
        raise ValueError("密码长度必须为 8–128 个字符")
    try:
        ip_limit = int(payload.get("ip_limit", previous["ip_limit"] if previous else 0) or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("IP 数限制必须是整数") from exc
    if not 0 <= ip_limit <= 1000:
        raise ValueError("IP 数限制必须在 0–1000 之间")
    upload_default = (previous["upload_limit"] / 1048576) if previous else 0
    download_default = (previous["download_limit"] / 1048576) if previous else 0
    return {
        "id": previous["id"] if previous else secrets.token_hex(8),
        "name": name,
        "password": password,
        "enabled": bool(payload.get("enabled", previous.get("enabled", True) if previous else True)),
        "ip_limit": ip_limit,
        "upload_limit": parse_limit(payload.get("upload_limit_mib", upload_default), "上传限速"),
        "download_limit": parse_limit(payload.get("download_limit_mib", download_default), "下载限速"),
        "created_at": previous.get("created_at", int(time.time())) if previous else int(time.time()),
    }


def manage_user(action: str, payload: dict) -> dict:
    with MANAGE_LOCK:
        state = load_user_store()
        users = state["users"]
        retired = state.setdefault("retired_hashes", [])
        if action == "add":
            new_user = validated_user(payload)
            if any(password_hash(user["password"]) == password_hash(new_user["password"]) for user in users):
                raise ValueError("该密码对应的用户已经存在")
            if any(user["name"] == new_user["name"] for user in users):
                raise ValueError("该用户名称已经存在")
            if new_user["enabled"]:
                api_set("add", new_user["password"])
                try:
                    api_set("modify", new_user["password"], new_user)
                except Exception:
                    api_set("delete", new_user["password"])
                    raise
            digest = password_hash(new_user["password"])
            state["retired_hashes"] = [item for item in retired if item != digest]
            users.append(new_user)
        else:
            user_id = str(payload.get("id", ""))
            index = next((i for i, user in enumerate(users) if user.get("id") == user_id), -1)
            if index < 0:
                raise ValueError("找不到该用户")
            old_user = users[index]
            if action == "delete":
                if old_user.get("enabled", True):
                    api_set("delete", old_user["password"])
                digest = password_hash(old_user["password"])
                if digest not in retired:
                    retired.append(digest)
                users.pop(index)
            elif action == "update":
                new_user = validated_user(payload, old_user)
                if any(
                    i != index and password_hash(user["password"]) == password_hash(new_user["password"])
                    for i, user in enumerate(users)
                ):
                    raise ValueError("该密码对应的用户已经存在")
                if any(i != index and user["name"] == new_user["name"] for i, user in enumerate(users)):
                    raise ValueError("该用户名称已经存在")
                password_changed = old_user["password"] != new_user["password"]
                old_enabled = old_user.get("enabled", True)
                new_enabled = new_user["enabled"]
                if password_changed:
                    if new_enabled:
                        api_set("add", new_user["password"])
                        try:
                            api_set("modify", new_user["password"], new_user)
                        except Exception:
                            api_set("delete", new_user["password"])
                            raise
                    if old_enabled:
                        api_set("delete", old_user["password"])
                    old_digest = password_hash(old_user["password"])
                    if old_digest not in retired:
                        retired.append(old_digest)
                    new_digest = password_hash(new_user["password"])
                    state["retired_hashes"] = [item for item in retired if item != new_digest]
                elif old_enabled and not new_enabled:
                    api_set("delete", old_user["password"])
                elif not old_enabled and new_enabled:
                    api_set("add", new_user["password"])
                    api_set("modify", new_user["password"], new_user)
                elif new_enabled:
                    api_set("modify", new_user["password"], new_user)
                users[index] = new_user
            else:
                raise ValueError("不支持的管理操作")
        save_user_store(state)
    COLLECTOR.invalidate()
    return {"ok": True}


class StatsCollector:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cached_at = 0.0
        self.cached: dict = {}
        self.previous_proc: tuple[float, int] | None = None

    def invalidate(self) -> None:
        with self.lock:
            self.cached_at = 0.0
            self.cached = {}

    def get(self) -> dict:
        now = time.monotonic()
        if now - self.cached_at < 1.0 and self.cached:
            return self.cached
        with self.lock:
            now = time.monotonic()
            if now - self.cached_at < 1.0 and self.cached:
                return self.cached
            self.cached = self._collect()
            self.cached_at = now
            return self.cached

    def _api_users(self) -> list[dict]:
        payload = api_list()
        runtime: dict[str, dict] = {}
        for item in payload:
            status = item.get("status", item)
            user = status.get("user", item.get("user", {}))
            traffic = status.get("traffic_total", {})
            speed = status.get("speed_current", {})
            limits = status.get("speed_limit", {})
            user_hash = user.get("hash", "")
            runtime[user_hash] = {
                "hash_short": user_hash[:10] + ("…" if len(user_hash) > 10 else ""),
                "ip_current": int(status.get("ip_current", 0)),
                "ip_limit": int(status.get("ip_limit", 0)),
                "upload_speed": int(speed.get("upload_speed", 0)),
                "download_speed": int(speed.get("download_speed", 0)),
                "upload_total": int(traffic.get("upload_traffic", 0)),
                "download_total": int(traffic.get("download_traffic", 0)),
                "upload_limit": int(limits.get("upload_speed", 0)),
                "download_limit": int(limits.get("download_speed", 0)),
            }
        users = []
        managed_hashes = set()
        with MANAGE_LOCK:
            managed = copy.deepcopy(load_user_store()["users"])
        for configured in managed:
            digest = password_hash(configured["password"])
            managed_hashes.add(digest)
            stats = runtime.get(digest, {})
            users.append(
                {
                    "id": configured["id"],
                    "name": configured["name"],
                    "enabled": configured.get("enabled", True),
                    "runtime_present": digest in runtime,
                    "hash_short": digest[:10] + "…",
                    "ip_current": stats.get("ip_current", 0),
                    "ip_limit": configured.get("ip_limit", 0),
                    "upload_speed": stats.get("upload_speed", 0),
                    "download_speed": stats.get("download_speed", 0),
                    "upload_total": stats.get("upload_total", 0),
                    "download_total": stats.get("download_total", 0),
                    "upload_limit": configured.get("upload_limit", 0),
                    "download_limit": configured.get("download_limit", 0),
                    "managed": True,
                }
            )
        for digest, stats in runtime.items():
            if digest not in managed_hashes:
                users.append(
                    {
                        "id": "",
                        "name": "外部 API 用户",
                        "enabled": True,
                        "runtime_present": True,
                        "managed": False,
                        **stats,
                    }
                )
        return users

    def _process(self) -> dict:
        result = subprocess.run(
            ["systemctl", "show", TROJAN_SERVICE, "--property=MainPID", "--value"],
            text=True,
            capture_output=True,
            timeout=2,
            check=True,
        )
        pid = int(result.stdout.strip() or "0")
        if pid <= 0:
            raise ValueError("Trojan-Go 主进程不存在")
        stat = Path(f"/proc/{pid}/stat").read_text().split()
        ticks = int(stat[13]) + int(stat[14])
        rss = int(stat[23]) * os.sysconf("SC_PAGE_SIZE")
        hz = os.sysconf("SC_CLK_TCK")
        system_uptime = float(Path("/proc/uptime").read_text().split()[0])
        process_uptime = max(0.0, system_uptime - int(stat[21]) / hz)
        now = time.monotonic()
        cpu_percent = 0.0
        if self.previous_proc:
            old_time, old_ticks = self.previous_proc
            elapsed = now - old_time
            if elapsed > 0:
                cpu_percent = max(0.0, (ticks - old_ticks) / hz / elapsed * 100)
        self.previous_proc = (now, ticks)
        return {
            "pid": pid,
            "uptime": round(process_uptime),
            "rss": rss,
            "cpu_percent": round(cpu_percent, 1),
        }

    @staticmethod
    def _connections() -> int:
        result = subprocess.run(
            ["ss", "-Htn", "state", "established"],
            text=True,
            capture_output=True,
            timeout=2,
            check=True,
        )
        count = 0
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) >= 3 and fields[2].endswith(":443"):
                count += 1
        return count

    @staticmethod
    def _host() -> dict:
        mem = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            mem[key] = int(value.strip().split()[0]) * 1024
        total = mem.get("MemTotal", 0)
        available = mem.get("MemAvailable", 0)
        load = Path("/proc/loadavg").read_text().split()[:3]
        disk = os.statvfs("/")
        disk_total = disk.f_blocks * disk.f_frsize
        disk_available = disk.f_bavail * disk.f_frsize
        return {
            "memory_total": total,
            "memory_used": max(0, total - available),
            "load": [float(value) for value in load],
            "disk_total": disk_total,
            "disk_used": max(0, disk_total - disk_available),
        }

    def _collect(self) -> dict:
        error = ""
        users: list[dict] = []
        process: dict = {"pid": 0, "uptime": 0, "rss": 0, "cpu_percent": 0}
        connections = 0
        try:
            users = self._api_users()
        except Exception as exc:  # Keep the dashboard available when the API is restarting.
            error = str(exc)
        try:
            process = self._process()
            connections = self._connections()
        except Exception as exc:
            error = error or str(exc)
        totals = {
            "online_ips": sum(user["ip_current"] for user in users),
            "configured_users": sum(1 for user in users if user.get("enabled", True)),
            "upload_speed": sum(user["upload_speed"] for user in users),
            "download_speed": sum(user["download_speed"] for user in users),
            "upload_total": sum(user["upload_total"] for user in users),
            "download_total": sum(user["download_total"] for user in users),
            "connections": connections,
        }
        return {
            "timestamp": int(time.time()),
            "api_ok": not error,
            "error": error,
            "users": users,
            "totals": totals,
            "process": process,
            "host": self._host(),
        }


COLLECTOR = StatsCollector()
STATS = StatsStore(STATS_DB)
LOGIN_ATTEMPTS: dict[str, list[float]] = {}
LOGIN_LOCK = threading.Lock()


def login_allowed(address: str) -> bool:
    cutoff = time.time() - 600
    with LOGIN_LOCK:
        attempts = [stamp for stamp in LOGIN_ATTEMPTS.get(address, []) if stamp >= cutoff]
        LOGIN_ATTEMPTS[address] = attempts
        return len(attempts) < 8


def record_login_failure(address: str) -> None:
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS.setdefault(address, []).append(time.time())


def statistics_worker() -> None:
    while True:
        started = time.monotonic()
        try:
            STATS.record(COLLECTOR.get())
        except Exception as exc:
            print(f"Statistics sampling failed: {exc}", flush=True)
        time.sleep(max(1, 10 - (time.monotonic() - started)))


LOGIN_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 · Trojan-Go Insight</title><link rel="stylesheet" href="/static/semantic.min.css"><link rel="stylesheet" href="/static/panel.css"></head>
<body class="login-body"><main class="login-shell"><section class="ui raised segment login-card">
<div class="brand-mark">TG</div><h1 class="ui header">Trojan-Go Insight<div class="sub header">安全运行面板</div></h1>
<form class="ui large form" method="post" action="/login"><div class="field"><label>用户名</label><input name="username" autocomplete="username" required autofocus></div>
<div class="field"><label>密码</label><input type="password" name="password" autocomplete="current-password" required></div>
<div class="ui negative message login-error" id="login-error">用户名或密码不正确</div>
<button class="ui fluid large primary button" type="submit">进入面板</button></form>
<p class="login-note">连接由 HTTPS 加密 · 会话有效期 12 小时</p></section></main>
<script>if(new URLSearchParams(location.search).has('error'))document.getElementById('login-error').style.display='block'</script></body></html>"""


INDEX_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trojan-Go Insight</title><link rel="stylesheet" href="/static/semantic.min.css"><link rel="stylesheet" href="/static/panel.css"></head>
<body><header class="topbar"><div class="ui container topbar-inner"><div><div class="eyebrow">SECURE PROXY OBSERVABILITY</div><h1>Trojan-Go <span>Insight</span></h1></div>
<div class="top-actions"><div id="live-state" class="live-state"><i></i><span>正在连接</span></div><button id="refresh" class="ui compact button">立即刷新</button><a href="/setup" class="ui compact button">部署中心</a><button id="reboot-server" class="ui compact red button" type="button">重启服务器</button><form method="post" action="/logout"><button class="ui compact basic inverted button" type="submit">退出</button></form></div></div></header>
<main class="ui container dashboard"><section id="alert-banner" class="alert-banner hidden"><div class="alert-icon">!</div><div class="alert-content"><strong>检测到需要关注的异常</strong><div id="alert-list"></div></div><button id="dismiss-alerts" class="ui small inverted basic button" type="button">忽略提醒</button></section><div id="error-banner" class="ui negative message hidden"><div class="header">数据源暂时不可用</div><p id="error-text"></p></div>
<section class="hero"><div><div class="section-label">实时总览</div><h2>节点运行状态</h2><p>实时数据每 2 秒刷新，趋势从服务端最近 2 分钟采样恢复；本周期按计费日累计。</p><div class="billing-summary">计费周期：<span id="billing-period-label">加载中…</span><button id="edit-billing-cycle" class="ui mini basic button" type="button">编辑计费周期</button></div></div><div class="updated">最后更新 <strong id="updated-at">--</strong></div></section>
<section class="metric-grid">
<article class="metric-card accent"><div class="metric-name">当前在线 IP</div><div class="metric-value" id="online-ips">--</div><div class="metric-foot"><span id="configured-users">--</span> 个逻辑用户</div></article>
<article class="metric-card"><div class="metric-name">实时总带宽</div><div class="metric-value metric-rate" id="total-speed">--</div><div class="metric-foot"><span class="up">↑ <b id="up-speed">--</b></span><span class="down">↓ <b id="down-speed">--</b></span></div></article>
<article class="metric-card"><div class="metric-name">本周期累计总流量</div><div class="metric-value metric-rate" id="total-traffic">--</div><div class="metric-foot"><span>上传 <b id="up-total">--</b></span><span>下载 <b id="down-total">--</b></span></div></article>
<article class="metric-card"><div class="metric-name">Trojan 连接</div><div class="metric-value" id="connections">--</div><div class="metric-foot"><span>运行 <b id="uptime">--</b></span></div></article>
</section>
<section class="content-grid"><article class="panel chart-panel"><div class="panel-title"><div><div class="section-label">过去两分钟</div><h3>实时带宽趋势</h3></div><div class="legend"><span class="legend-up">上传</span><span class="legend-down">下载</span></div></div><div class="chart-wrap"><svg id="speed-chart" viewBox="0 0 800 220" preserveAspectRatio="none"><g class="grid-lines"></g><polyline id="upload-line" class="upload-line" points=""></polyline><polyline id="download-line" class="download-line" points=""></polyline></svg><div id="chart-max" class="chart-max">--</div><div class="chart-zero">0</div></div></article>
<article class="panel service-panel"><div class="panel-title"><div><div class="section-label">进程健康</div><h3>服务资源</h3></div><span id="service-badge" class="ui tiny label">检查中</span></div><div class="service-list"><div><span>进程 ID</span><strong id="pid">--</strong></div><div><span>CPU</span><strong id="cpu">--</strong></div><div><span>进程内存</span><strong id="rss">--</strong></div><div><span>系统内存</span><strong id="system-memory">--</strong></div><div><span>系统负载</span><strong id="load">--</strong></div></div></article></section>
<section class="panel users-panel"><div class="panel-title"><div><div class="section-label">Trojan API · MANAGEMENT</div><h3>用户实时统计与管理</h3></div><div class="user-title-actions"><span class="hint">0 表示不限 · 在线数按独立客户端 IP 统计</span><button id="add-user" class="ui small primary button">添加用户</button></div></div><div id="manage-message" class="ui message hidden"></div><div class="table-scroll"><table class="ui very basic unstackable table"><thead><tr><th>用户</th><th>状态</th><th>在线 IP</th><th>实时上传</th><th>实时下载</th><th>累计流量</th><th>限制</th><th>操作</th></tr></thead><tbody id="users-body"><tr><td colspan="8" class="empty-row">正在读取 API…</td></tr></tbody></table></div></section>
<section class="panel logs-panel"><div class="panel-title"><div><div class="section-label">LIVE TAIL</div><h3>实时日志</h3></div><div class="log-actions"><label><input id="auto-scroll" type="checkbox" checked> 自动滚动</label><button id="clear-log" class="ui mini basic button">清空视图</button></div></div><pre id="log-view">正在读取日志…</pre></section>
</main><footer><div class="ui container">Trojan-Go Insight · API 仅限本机访问</div></footer>
<dialog id="billing-dialog" class="user-dialog"><form id="billing-form" class="ui form" method="dialog"><div class="dialog-head"><div><div class="section-label">BILLING CYCLE</div><h3>编辑计费周期</h3></div><button id="close-billing-dialog" type="button" class="ui icon basic button" aria-label="关闭">×</button></div><div class="field"><label>每月结算日</label><select id="billing-cycle-day"></select><small>在当天 00:00（Asia/Shanghai）开始新周期；31 日在短月份自动按当月最后一天计算。</small></div><div class="dialog-actions"><button id="cancel-billing-cycle" type="button" class="ui basic button">取消</button><button id="save-billing-cycle" type="submit" class="ui primary button">保存并立即生效</button></div><div id="billing-form-error" class="ui negative message hidden"></div></form></dialog><dialog id="user-dialog" class="user-dialog"><form id="user-form" class="ui form" method="dialog"><div class="dialog-head"><div><div class="section-label">USER PROFILE</div><h3 id="dialog-title">添加用户</h3></div><button id="close-dialog" type="button" class="ui icon basic button" aria-label="关闭">×</button></div>
<input id="user-id" type="hidden"><div class="two fields"><div class="field"><label>用户名称</label><input id="user-name" maxlength="40" required placeholder="例如：小王"></div><div class="field"><label>Trojan 密码</label><div class="password-row"><input id="user-password" type="password" minlength="8" maxlength="128" autocomplete="new-password" placeholder="编辑时留空表示不修改"><button id="generate-password" type="button" class="ui basic button">生成</button></div></div></div>
<div class="three fields"><div class="field"><label>同时在线 IP 数</label><input id="user-ip-limit" type="number" min="0" max="1000" step="1" value="0"><small>0 表示不限</small></div><div class="field"><label>上传限速（MiB/s）</label><input id="user-upload-limit" type="number" min="0" max="10240" step="0.1" value="0"><small>0 表示不限</small></div><div class="field"><label>下载限速（MiB/s）</label><input id="user-download-limit" type="number" min="0" max="10240" step="0.1" value="0"><small>0 表示不限</small></div></div>
<div class="field"><div class="ui toggle checkbox"><input id="user-enabled" type="checkbox" checked><label>允许该用户连接</label></div></div><div id="form-error" class="ui negative message hidden"></div><div class="dialog-actions"><button id="cancel-user" type="button" class="ui basic button">取消</button><button id="save-user" type="submit" class="ui primary button">保存并立即生效</button></div></form></dialog>
<div id="reboot-overlay" class="reboot-overlay hidden"><div class="reboot-card"><div class="ui active large inline loader"></div><h2>服务器正在重启</h2><p id="reboot-status">正在等待连接中断…</p><small>服务器恢复后页面会自动重新加载</small></div></div>
<script src="/static/panel.js" defer></script></body></html>"""


MANAGE_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>部署与管理 · Trojan-Go Insight</title><link rel="stylesheet" href="/static/semantic.min.css"><link rel="stylesheet" href="/static/panel.css"></head>
<body><header class="topbar"><div class="ui container topbar-inner"><div><div class="eyebrow">DEPLOYMENT · OPERATIONS</div><h1>部署与<span>管理</span></h1></div><div class="top-actions"><a href="/" class="ui compact button">← 返回总览</a><form method="post" action="/logout"><button class="ui compact basic inverted button" type="submit">退出</button></form></div></div></header>
<main class="ui container dashboard"><section class="hero"><div><div class="section-label">运维中心</div><h2>服务与部署状态</h2><p>这里集中查看服务是否在线、是否开机自启，以及应用配置后的安全操作。</p></div><div class="updated">最后检查 <strong id="checked-at">--</strong></div></section>
<div id="manage-message" class="ui message hidden"></div>
<section class="metric-grid" id="service-cards"></section>
<section class="panel"><div class="panel-title"><div><div class="section-label">GLOBAL CONFIGURATION</div><h3>全局部署配置</h3></div></div><form id="deployment-form" class="ui form"><div class="two fields"><div class="field"><label>统一域名</label><input id="deployment-domain" required placeholder="proxy.example.com"></div><div class="field"><label>Certbot 邮箱</label><input id="deployment-email" type="email" required placeholder="admin@example.com"></div></div><button class="ui primary button" type="submit">保存全局配置</button></form></section>
<section class="content-grid"><article class="panel"><div class="panel-title"><div><div class="section-label">DEPLOYMENT</div><h3>当前部署</h3></div><button id="refresh-status" class="ui mini basic button">刷新状态</button></div><div id="deployment-info" class="service-list"><div><span>读取中</span><strong>--</strong></div></div></article>
<article class="panel"><div class="panel-title"><div><div class="section-label">ACTIONS</div><h3>管理操作</h3></div></div><div class="service-list"><div><span>Trojan-Go</span><button class="ui small button service-action" disabled data-service="magic-panel-trojan" data-action="restart">应用配置（需确认）</button></div><div><span>Panel</span><button class="ui small button service-action" disabled data-service="trojan-panel" data-action="restart">重启面板（需确认）</button></div><div><span>服务器</span><button id="reboot-from-manage" class="ui small red button" disabled>重启服务器（需确认）</button></div></div><p class="hint">重启服务会短暂中断对应连接；服务器重启会中断所有连接。</p></article></section>
<section class="panel logs-panel"><div class="panel-title"><div><div class="section-label">AUDIT</div><h3>最近操作说明</h3></div></div><div class="hint">“应用配置（需确认）”会重新加载 Trojan-Go 服务；配置文件由当前部署自动读取。</div></section></main>
<script>
const $=id=>document.getElementById(id), csrf=()=>window.__csrf||"";
function esc(v){const m={"&":"&amp;","<":"&lt;",">":"&gt;"};return String(v).replace(/[&<>]/g,c=>m[c]);}
function show(msg,bad=false){const el=$("manage-message");el.textContent=msg;el.className="ui message "+(bad?"negative":"positive");}
async function load(){try{const r=await fetch("/api/manage/status",{cache:"no-store"});const d=await r.json();if(!r.ok)throw Error(d.error||"无法读取状态");$("checked-at").textContent=new Date().toLocaleTimeString();$("service-cards").innerHTML=d.services.map(x=>'<article class="metric-card '+(x.active==="active"?"accent":"")+'"><div class="metric-name">'+esc(x.name==="magic-panel-trojan"?"Trojan-Go":"Panel")+'</div><div class="metric-value">'+esc(x.active)+'</div><div class="metric-foot">开机自启 <b>'+esc(x.enabled)+'</b></div></article>').join("");$("deployment-info").innerHTML=Object.entries(d.deployment).map(([k,v])=>'<div><span>'+esc(k)+'</span><strong>'+esc(v)+'</strong></div>').join("");window.__csrf=d.csrf||window.__csrf||"";$("deployment-domain").value=d.global_config.domain||"";$("deployment-email").value=d.global_config.certbot_email||"";}catch(e){show(e.message,true);}}
async function action(service,action){try{const r=await fetch("/api/manage/service",{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf()},body:JSON.stringify({service,action})});const d=await r.json();if(!r.ok)throw Error(d.error||"操作失败");show("操作已发送，正在重新检查状态…");setTimeout(load,1200);}catch(e){show(e.message,true);}}
document.querySelectorAll(".service-action").forEach(b=>b.addEventListener("click",()=>action(b.dataset.service,b.dataset.action)));
$("deployment-form").addEventListener("submit",async e=>{e.preventDefault();try{const r=await fetch("/api/manage/deployment",{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf()},body:JSON.stringify({domain:$("deployment-domain").value,certbot_email:$("deployment-email").value})});const d=await r.json();if(!r.ok)throw Error(d.error||"保存失败");show("全局部署配置已保存");await load();}catch(e){show(e.message,true);}});$("refresh-status").addEventListener("click",load);$("reboot-from-manage").addEventListener("click",async()=>{if(!confirm("确定重启服务器（需确认）吗？"))return;try{const r=await fetch("/api/manage/server/reboot",{method:"POST",headers:{"X-CSRF-Token":csrf()}});const d=await r.json();if(!r.ok)throw Error(d.error||"重启失败");show("服务器重启命令已发送");}catch(e){show(e.message,true);}});
load();setInterval(load,10000);
</script></body></html>"""


DEPLOYMENT_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>部署中心 · Trojan-Go Insight</title><link rel="stylesheet" href="/static/semantic.min.css"><link rel="stylesheet" href="/static/panel.css"></head>
<body data-deploy-page="__PAGE__"><header class="topbar"><div class="ui container topbar-inner"><div><div class="eyebrow">SERVER SETUP · OPERATIONS</div><h1>部署<span>中心</span></h1></div><div class="top-actions"><a href="/" class="ui compact button">返回总览</a><form method="post" action="/logout"><button class="ui compact basic inverted button" type="submit">退出</button></form></div></div></header>
<main class="ui container dashboard"><nav class="ui four item menu deploy-nav"><a class="item" data-page="setup" href="/setup">1. 部署向导</a><a class="item" data-page="deployments" href="/deployments">2. 部署任务</a><a class="item" data-page="certificates" href="/certificates">3. 域名与证书</a><a class="item" data-page="operations" href="/operations">4. 日常运维</a></nav><div id="deploy-message" class="ui message hidden"></div><section id="deploy-content" class="panel"><div class="ui active inline loader"></div> 正在读取部署状态…</section></main><script src="/static/deployment.js" defer></script></body></html>"""


USER_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>用户详情 · Trojan-Go Insight</title><link rel="stylesheet" href="/static/semantic.min.css"><link rel="stylesheet" href="/static/panel.css"></head>
<body data-user-id="__USER_ID__"><header class="topbar"><div class="ui container topbar-inner"><div><div class="eyebrow">USER TELEMETRY · 24 HOURS</div><h1>Trojan-Go <span>Insight</span></h1></div><div class="top-actions"><a href="/" class="ui compact basic inverted button">← 返回总览</a><form method="post" action="/logout"><button class="ui compact basic inverted button" type="submit">退出</button></form></div></div></header>
<main class="ui container dashboard user-detail"><section id="alert-banner" class="alert-banner hidden"><div class="alert-icon">!</div><div class="alert-content"><strong>检测到需要关注的异常</strong><div id="alert-list"></div></div><button id="dismiss-alerts" class="ui small inverted basic button" type="button">忽略提醒</button></section>
<div id="detail-error" class="ui negative message hidden"></div><section class="hero"><div><div class="section-label">用户详情</div><h2 id="detail-name">正在加载…</h2><p><span id="detail-state" class="state-pill disabled">读取中</span> <code id="detail-hash"></code></p></div><div class="updated">最后更新 <strong id="detail-updated">--</strong></div></section>
<section class="metric-grid"><article class="metric-card accent"><div class="metric-name">当前在线 IP</div><div class="metric-value" id="detail-online">--</div><div class="metric-foot">24 小时峰值 <b id="detail-max-ip">--</b></div></article><article class="metric-card"><div class="metric-name">当前实时带宽</div><div class="metric-value metric-rate" id="detail-speed">--</div><div class="metric-foot"><span class="up">↑ <b id="detail-up-speed">--</b></span><span class="down">↓ <b id="detail-down-speed">--</b></span></div></article><article class="metric-card"><div class="metric-name">过去 24 小时流量</div><div class="metric-value metric-rate" id="detail-day-total">--</div><div class="metric-foot"><span>上传 <b id="detail-day-up">--</b></span><span>下载 <b id="detail-day-down">--</b></span></div></article><article class="metric-card"><div class="metric-name">本周期累计流量</div><div class="metric-value metric-rate" id="detail-life-total">--</div><div class="metric-foot"><span>上传 <b id="detail-life-up">--</b></span><span>下载 <b id="detail-life-down">--</b></span></div></article></section>
<section class="panel detail-chart-panel"><div class="panel-title"><div><div class="section-label">SERVER-SIDE CACHE</div><h3>24 小时带宽与在线 IP</h3></div><div class="legend"><span class="legend-up">上传</span><span class="legend-down">下载</span><span class="legend-ip">在线 IP</span></div></div><div class="detail-chart-wrap"><svg id="detail-chart" viewBox="0 0 1000 280" preserveAspectRatio="none"><polyline id="detail-upload-line" class="upload-line" points=""></polyline><polyline id="detail-download-line" class="download-line" points=""></polyline><polyline id="detail-ip-line" class="ip-line" points=""></polyline></svg><div id="detail-chart-max" class="chart-max">--</div><div class="chart-zero">0</div></div><div class="chart-axis"><span id="axis-start">--</span><span>现在</span></div></section>
<section class="detail-grid"><article class="panel"><div class="panel-title"><div><div class="section-label">CURRENT PROFILE</div><h3>当前统计与限制</h3></div></div><div class="service-list"><div><span>本次 API 累计上传</span><strong id="detail-session-up">--</strong></div><div><span>本次 API 累计下载</span><strong id="detail-session-down">--</strong></div><div><span>同时在线 IP 限制</span><strong id="detail-ip-limit">--</strong></div><div><span>上传限速</span><strong id="detail-up-limit">--</strong></div><div><span>下载限速</span><strong id="detail-down-limit">--</strong></div><div><span>24 小时采样数</span><strong id="detail-samples">--</strong></div></div></article>
<article class="panel"><div class="panel-title"><div><div class="section-label">MANAGEMENT</div><h3>用户设置</h3></div></div><form id="detail-form" class="ui form"><div class="field"><label>用户名称</label><input id="detail-form-name" maxlength="40" required></div><div class="field"><label>新密码</label><input id="detail-form-password" type="password" minlength="8" maxlength="128" autocomplete="new-password" placeholder="留空表示不修改"></div><div class="three fields"><div class="field"><label>IP 数</label><input id="detail-form-ip" type="number" min="0" max="1000" step="1"></div><div class="field"><label>上传 MiB/s</label><input id="detail-form-up" type="number" min="0" max="10240" step="0.1"></div><div class="field"><label>下载 MiB/s</label><input id="detail-form-down" type="number" min="0" max="10240" step="0.1"></div></div><div class="detail-actions"><button id="detail-save" class="ui primary button" type="submit">保存设置</button><button id="detail-toggle" class="ui orange basic button" type="button">停用用户</button><button id="detail-delete" class="ui red basic button" type="button">删除用户</button></div><div id="detail-message" class="ui message hidden"></div></form></article></section>
<section class="panel"><div class="panel-title"><div><div class="section-label">ALERT HISTORY</div><h3>用户报警记录</h3></div><div class="hint">保留已恢复和已关闭的历史记录</div></div><div class="table-scroll"><table class="ui very basic table alert-history-table"><thead><tr><th>时间</th><th>事件</th><th>触发值</th><th>状态</th></tr></thead><tbody id="alert-history"><tr><td colspan="4" class="empty-row">暂无报警</td></tr></tbody></table></div></section></main><footer><div class="ui container">Trojan-Go Insight · 24 小时服务端遥测缓存</div></footer><script src="/static/user.js" defer></script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "TrojanPanel/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"{self.client_address[0]} - {fmt % args}", flush=True)

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
        )

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, body: str, status: int = 200) -> None:
        self._send(status, body.encode(), "text/html; charset=utf-8")

    def _json(self, payload: dict, status: int = 200) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _redirect(self, location: str, cookie: str | None = None) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self._security_headers()
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _session_value(self) -> str | None:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        token = cookie.get("panel_session")
        value = token.value if token else None
        return value if valid_session(value) else None

    def _session(self) -> bool:
        return self._session_value() is not None

    def _require_api_auth(self) -> bool:
        if self._session():
            return True
        self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
        return False

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/login":
            if self._session():
                self._redirect("/")
            else:
                self._html(LOGIN_HTML)
            return
        if path.startswith("/static/"):
            name = path.removeprefix("/static/")
            if "/" in name or name.startswith("."):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            target = STATIC_DIR / name
            try:
                data = target.read_bytes()
            except OSError:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self._send(200, data, content_type)
            return
        if path == "/":
            if not self._session():
                self._redirect("/login")
            else:
                self._html(INDEX_HTML)
            return
        if path == "/manage":
            self._redirect("/setup")
            return
        if path in ("/setup", "/deployments", "/certificates", "/operations"):
            if not self._session():
                self._redirect("/login")
            else:
                self._html(DEPLOYMENT_HTML.replace("__PAGE__", path.removeprefix("/")))
            return
        if path.startswith("/users/"):
            if not self._session():
                self._redirect("/login")
                return
            user_id = path.removeprefix("/users/")
            if not user_id or len(user_id) > 64 or not all(char.isalnum() or char in "-_" for char in user_id):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self._html(USER_HTML.replace("__USER_ID__", user_id))
            return
        if path == "/api/snapshot":
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
            else:
                snapshot = STATS.decorate_snapshot(COLLECTOR.get())
                snapshot["csrf"] = csrf_token(session)
                self._json(snapshot)
            return
        if path.startswith("/api/users/") and path.endswith("/detail"):
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
                return
            user_id = path.removeprefix("/api/users/").removesuffix("/detail").strip("/")
            detail = STATS.user_detail(user_id, COLLECTOR.get())
            if detail is None:
                self._json({"error": "找不到该用户"}, HTTPStatus.NOT_FOUND)
                return
            detail["csrf"] = csrf_token(session)
            self._json(detail)
            return
        if path == "/api/settings":
            if self._require_api_auth():
                settings = STATS.billing_settings()
                settings["csrf"] = csrf_token(self._session_value() or "")
                self._json(settings)
            return
        if path == "/api/deployment/preflight":
            if self._require_api_auth():
                result = deployment_preflight()
                result["csrf"] = csrf_token(self._session_value() or "")
                self._json(result)
            return
        if path in ("/api/deployment/status", "/api/deployment/jobs"):
            if self._require_api_auth():
                try:
                    result=agent({"action": "jobs" if path.endswith("/jobs") else "status"}); result["csrf"]=csrf_token(self._session_value() or ""); self._json(result)
                except Exception as exc: self._json({"error": str(exc)}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if path == "/api/manage/status":
            if self._require_api_auth():
                status = managed_status()
                status["csrf"] = csrf_token(self._session_value() or "")
                self._json(status)
            return
        if path == "/api/history/system":
            if self._require_api_auth():
                self._json({"history": STATS.system_history(), "retention_hours": 24})
            return
        if path == "/api/logs":
            if not self._require_api_auth():
                return
            params = parse_qs(parsed.query)
            try:
                limit = min(300, max(20, int(params.get("limit", ["160"])[0])))
            except ValueError:
                limit = 160
            try:
                result = agent({"action": "logs", "limit": limit})
                self._json({"timestamp": int(time.time()), "lines": result.get("lines", [])})
            except Exception as exc:
                self._json({"error": str(exc)}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if path == "/healthz":
            self._json({"ok": True})
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/logout":
            secure = "; Secure" if COOKIE_SECURE else ""
            self._redirect("/login", f"panel_session=; Path=/; Max-Age=0{secure}; HttpOnly; SameSite=Strict")
            return
        if path == "/api/deployment/preflight":
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
                return
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), csrf_token(session)):
                self._json({"error": "invalid CSRF token"}, HTTPStatus.FORBIDDEN)
                return
            result = deployment_preflight()
            job = record_deployment_job("环境预检", "passed" if result["passed"] else "warning", result["checks"])
            self._json({"ok": True, "job": job, **result})
            return
        if path == "/api/manage/deployment":
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
                return
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), csrf_token(session)):
                self._json({"error": "invalid CSRF token"}, HTTPStatus.FORBIDDEN)
                return
            try:
                length = min(4096, int(self.headers.get("Content-Length", "0")))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                self._json({"ok": True, **save_deployment_config(payload)})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except OSError as exc:
                self._json({"error": f"无法保存部署配置：{exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if path == "/api/deployment/run":
            session=self._session_value()
            if not session: self._json({"error":"authentication required"},HTTPStatus.UNAUTHORIZED); return
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token",""),csrf_token(session)): self._json({"error":"invalid CSRF token"},HTTPStatus.FORBIDDEN); return
            try: self._json(agent({"action":"deploy"}),HTTPStatus.ACCEPTED)
            except Exception as exc: self._json({"error":str(exc)},HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if path == "/api/deployment/restart":
            session=self._session_value()
            if not session: self._json({"error":"authentication required"},HTTPStatus.UNAUTHORIZED); return
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token",""),csrf_token(session)): self._json({"error":"invalid CSRF token"},HTTPStatus.FORBIDDEN); return
            try: self._json(agent({"action":"restart"}))
            except Exception as exc: self._json({"error":str(exc)},HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if path == "/api/manage/server/reboot":
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
                return
            supplied_csrf = self.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(supplied_csrf, csrf_token(session)):
                self._json({"error": "invalid CSRF token"}, HTTPStatus.FORBIDDEN)
                return
            try:
                self._json(agent({"action": "reboot"}), HTTPStatus.ACCEPTED)
            except Exception as exc:
                self._json({"error": str(exc)}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if path == "/api/alerts/dismiss":
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
                return
            supplied_csrf = self.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(supplied_csrf, csrf_token(session)):
                self._json({"error": "invalid CSRF token"}, HTTPStatus.FORBIDDEN)
                return
            try:
                length = min(8192, int(self.headers.get("Content-Length", "0")))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                alert_ids = [int(value) for value in payload.get("ids", [])][:100]
                STATS.dismiss_alerts(alert_ids)
                self._json({"ok": True})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/settings/billing-cycle":
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
                return
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), csrf_token(session)):
                self._json({"error": "invalid CSRF token"}, HTTPStatus.FORBIDDEN)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 1024:
                    raise ValueError("请求内容过大")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                STATS.set_billing_cycle_day(int(payload.get("cycle_day")))
                self._json(STATS.billing_settings())
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if path.startswith("/api/manage/users/"):
            session = self._session_value()
            if not session:
                self._json({"error": "authentication required"}, HTTPStatus.UNAUTHORIZED)
                return
            supplied_csrf = self.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(supplied_csrf, csrf_token(session)):
                self._json({"error": "invalid CSRF token"}, HTTPStatus.FORBIDDEN)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 16384:
                    raise ValueError("请求内容过大")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("请求格式不正确")
                action = path.rsplit("/", 1)[-1]
                self._json(manage_user(action, payload))
            except ValueError as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_GATEWAY)
            return
        if path != "/login":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if not login_allowed(self.client_address[0]):
            self._html("登录尝试过多，请十分钟后再试。", HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            length = min(4096, int(self.headers.get("Content-Length", "0")))
        except ValueError:
            length = 0
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        username = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        user_ok = hmac.compare_digest(username.encode(), PANEL_USER.encode())
        password_ok = hmac.compare_digest(password.encode(), PANEL_PASSWORD.encode())
        if not (user_ok and password_ok):
            record_login_failure(self.client_address[0])
            self._redirect("/login?error=1")
            return
        with LOGIN_LOCK:
            LOGIN_ATTEMPTS.pop(self.client_address[0], None)
        secure = "; Secure" if COOKIE_SECURE else ""
        cookie = f"panel_session={new_session()}; Path=/; Max-Age={SESSION_TTL}{secure}; HttpOnly; SameSite=Strict"
        self._redirect("/", cookie)


class PanelServer(ThreadingHTTPServer):
    request_queue_size = 64
    allow_reuse_address = True

    def __init__(self, server_address, handler_class, ssl_context=None):
        self.ssl_context = ssl_context
        super().__init__(server_address, handler_class)

    def get_request(self):
        request, client_address = super().get_request()
        request.settimeout(10)
        if self.ssl_context is not None:
            try:
                request = self.ssl_context.wrap_socket(
                    request, server_side=True
                )
            except Exception:
                request.close()
                raise
            request.settimeout(10)
        return request, client_address


def main() -> None:
    tls_enabled = os.environ.get("PANEL_TLS", "1").strip().lower() not in {"0", "false", "no"}
    context = None
    if tls_enabled:
        credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
        cert = credentials / "cert.pem"
        key = credentials / "key.pem"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
    threading.Thread(target=reconciliation_worker, name="user-reconciler", daemon=True).start()
    threading.Thread(target=statistics_worker, name="statistics-sampler", daemon=True).start()
    server = PanelServer((HOST, PORT), Handler, context)
    server.daemon_threads = True
    scheme = "https" if tls_enabled else "http"
    print(f"Trojan-Go panel listening on {scheme}://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
