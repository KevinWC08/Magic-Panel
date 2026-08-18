#!/usr/bin/env python3
import json
import socket
import subprocess
import threading
from pathlib import Path

SOCKET_PATH = Path("/run/trojan-panel-deploy.sock")
TROJAN_CONFIG = Path("/etc/trojan-go/config.json")
TROJAN_SERVICE = "magic-panel-trojan"


def command(args, timeout=30):
    return subprocess.run(args, text=True, capture_output=True, timeout=timeout)


def tls_state():
    try:
        ssl = json.loads(TROJAN_CONFIG.read_text()).get("ssl", {})
        cert, key = Path(ssl.get("cert", "")), Path(ssl.get("key", ""))
        return {"cert": str(cert), "key": str(key), "sni": ssl.get("sni", ""), "cert_exists": cert.is_file(), "key_exists": key.is_file()}
    except (OSError, ValueError, TypeError):
        return {}


def handle(payload):
    action = payload.get("action")
    if action == "status":
        return {"ok": True, "trojan_go": command(["systemctl", "is-active", TROJAN_SERVICE]).stdout.strip(), "tls": tls_state()}
    if action == "logs":
        limit = max(20, min(300, int(payload.get("limit", 160))))
        result = command(["journalctl", "-u", TROJAN_SERVICE, "-n", str(limit), "--no-pager", "-o", "short-iso"])
        return {"ok": result.returncode == 0, "error": result.stderr[-500:] if result.returncode else "", "lines": result.stdout.splitlines()}
    if action == "reboot":
        threading.Timer(0.8, lambda: command(["systemctl", "reboot"], 15)).start()
        return {"ok": True, "message": "服务器即将重启"}
    return {"ok": False, "error": "不支持的操作"}


SOCKET_PATH.unlink(missing_ok=True)
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(str(SOCKET_PATH))
SOCKET_PATH.chmod(0o666)
server.listen()
while True:
    client, _ = server.accept()
    with client:
        try:
            client.sendall(json.dumps(handle(json.loads(client.recv(16384).decode())), ensure_ascii=False).encode())
        except Exception as exc:
            client.sendall(json.dumps({"ok": False, "error": str(exc)}).encode())
