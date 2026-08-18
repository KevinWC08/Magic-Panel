"""SQLite-backed 24-hour telemetry cache, lifetime traffic, and alert engine."""

from __future__ import annotations

import calendar
import copy
import os
import sqlite3
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


DAY = 24 * 60 * 60
BILLING_TZ = ZoneInfo(os.environ.get("PANEL_TIMEZONE", "Asia/Shanghai"))


class StatsStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.breach_counts: dict[str, int] = {}
        self.last_prune = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a short-lived transaction and always release its file descriptors."""
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS system_samples (
                    timestamp INTEGER PRIMARY KEY,
                    cpu_percent REAL NOT NULL,
                    process_rss INTEGER NOT NULL,
                    memory_used INTEGER NOT NULL,
                    memory_total INTEGER NOT NULL,
                    load1 REAL NOT NULL,
                    load5 REAL NOT NULL,
                    load15 REAL NOT NULL,
                    connections INTEGER NOT NULL,
                    disk_used INTEGER NOT NULL,
                    disk_total INTEGER NOT NULL,
                    api_ok INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS user_samples (
                    timestamp INTEGER NOT NULL,
                    user_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL,
                    runtime_present INTEGER NOT NULL,
                    ip_current INTEGER NOT NULL,
                    upload_speed INTEGER NOT NULL,
                    download_speed INTEGER NOT NULL,
                    api_upload_total INTEGER NOT NULL,
                    api_download_total INTEGER NOT NULL,
                    upload_delta INTEGER NOT NULL,
                    download_delta INTEGER NOT NULL,
                    PRIMARY KEY (timestamp, user_id)
                );
                CREATE INDEX IF NOT EXISTS user_samples_lookup
                    ON user_samples(user_id, timestamp);
                CREATE TABLE IF NOT EXISTS lifetime_totals (
                    user_id TEXT PRIMARY KEY,
                    upload_total INTEGER NOT NULL,
                    download_total INTEGER NOT NULL,
                    last_api_upload INTEGER NOT NULL,
                    last_api_download INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_key TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    user_id TEXT,
                    metric TEXT NOT NULL,
                    value REAL NOT NULL,
                    threshold REAL NOT NULL,
                    message TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    last_seen_at INTEGER NOT NULL,
                    resolved_at INTEGER,
                    active INTEGER NOT NULL DEFAULT 1,
                    dismissed INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS alerts_active ON alerts(active, dismissed, created_at);
                CREATE INDEX IF NOT EXISTS alerts_user ON alerts(user_id, created_at);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                """
            )
        os.chmod(self.path, 0o600)

    def _billing_day(self) -> int:
        with self._connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", ("billing_cycle_day",)).fetchone()
        try:
            day = int(row["value"]) if row else 1
        except (TypeError, ValueError):
            day = 1
        return min(31, max(1, day))

    def set_billing_cycle_day(self, day: int) -> None:
        day = int(day)
        if not 1 <= day <= 31:
            raise ValueError("计费日必须在 1–31 之间")
        with self.lock, self._connect() as db:
            db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("billing_cycle_day", str(day)))

    @staticmethod
    def _boundary(year: int, month: int, day: int) -> datetime:
        actual = min(day, calendar.monthrange(year, month)[1])
        return datetime(year, month, actual, tzinfo=BILLING_TZ)

    def billing_period(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        local = datetime.fromtimestamp(now, BILLING_TZ)
        day = self._billing_day()
        current = self._boundary(local.year, local.month, day)
        if local < current:
            year, month = (local.year - 1, 12) if local.month == 1 else (local.year, local.month - 1)
            current = self._boundary(year, month, day)
        next_start = self._boundary(current.year + 1, 1, day) if current.month == 12 else self._boundary(current.year, current.month + 1, day)
        return {"cycle_day": day, "timezone": str(BILLING_TZ), "start": int(current.timestamp()), "end": int(next_start.timestamp()), "label": f"每月 {day} 日 00:00（{BILLING_TZ}）"}

    def billing_settings(self) -> dict:
        period = self.billing_period()
        start = datetime.fromtimestamp(period["start"], BILLING_TZ)
        end = datetime.fromtimestamp(period["end"], BILLING_TZ)
        period["period_label"] = f"{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}"
        return period

    def bandwidth_history(self, seconds: int = 120) -> list[dict]:
        cutoff = int(time.time()) - seconds
        with self._connect() as db:
            rows = db.execute("SELECT timestamp, SUM(upload_speed) AS upload_speed, SUM(download_speed) AS download_speed FROM user_samples WHERE timestamp>=? GROUP BY timestamp ORDER BY timestamp", (cutoff,)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def policy() -> dict:
        cpu_count = max(1, os.cpu_count() or 1)
        return {
            "sample_interval_seconds": 10,
            "raw_retention_hours": 24,
            "cpu_percent": 85,
            "memory_percent": 90,
            "disk_percent": 90,
            "load1": max(2.0, round(cpu_count * 1.5, 1)),
            "default_user_ip_count": 4,
            "sustained_samples": 3,
        }

    def record(self, snapshot: dict) -> None:
        now = int(snapshot.get("timestamp") or time.time())
        process = snapshot.get("process", {})
        host = snapshot.get("host", {})
        totals = snapshot.get("totals", {})
        load = list(host.get("load", [0, 0, 0])) + [0, 0, 0]
        with self.lock, self._connect() as db:
            db.execute(
                """INSERT OR REPLACE INTO system_samples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    now,
                    float(process.get("cpu_percent", 0)),
                    int(process.get("rss", 0)),
                    int(host.get("memory_used", 0)),
                    int(host.get("memory_total", 0)),
                    float(load[0]),
                    float(load[1]),
                    float(load[2]),
                    int(totals.get("connections", 0)),
                    int(host.get("disk_used", 0)),
                    int(host.get("disk_total", 0)),
                    int(bool(snapshot.get("api_ok"))),
                ),
            )
            for user in snapshot.get("users", []):
                user_id = user.get("id")
                if not user_id:
                    continue
                runtime_present = bool(user.get("runtime_present"))
                api_upload = int(user.get("upload_total", 0))
                api_download = int(user.get("download_total", 0))
                upload_delta = download_delta = 0
                lifetime = db.execute(
                    "SELECT * FROM lifetime_totals WHERE user_id=?", (user_id,)
                ).fetchone()
                if runtime_present:
                    if lifetime:
                        upload_delta = api_upload - lifetime["last_api_upload"] if api_upload >= lifetime["last_api_upload"] else api_upload
                        download_delta = api_download - lifetime["last_api_download"] if api_download >= lifetime["last_api_download"] else api_download
                        db.execute(
                            """UPDATE lifetime_totals SET upload_total=upload_total+?, download_total=download_total+?,
                               last_api_upload=?, last_api_download=?, updated_at=? WHERE user_id=?""",
                            (upload_delta, download_delta, api_upload, api_download, now, user_id),
                        )
                    else:
                        upload_delta, download_delta = api_upload, api_download
                        db.execute(
                            "INSERT INTO lifetime_totals VALUES (?, ?, ?, ?, ?, ?)",
                            (user_id, api_upload, api_download, api_upload, api_download, now),
                        )
                elif not lifetime:
                    db.execute(
                        "INSERT INTO lifetime_totals VALUES (?, 0, 0, 0, 0, ?)", (user_id, now)
                    )
                db.execute(
                    """INSERT OR REPLACE INTO user_samples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        now,
                        user_id,
                        int(bool(user.get("enabled", True))),
                        int(runtime_present),
                        int(user.get("ip_current", 0)),
                        int(user.get("upload_speed", 0)),
                        int(user.get("download_speed", 0)),
                        api_upload,
                        api_download,
                        max(0, upload_delta),
                        max(0, download_delta),
                    ),
                )
            self._evaluate_alerts(db, snapshot, now)
            if now - self.last_prune >= 3600:
                cutoff = now - DAY
                db.execute("DELETE FROM system_samples WHERE timestamp < ?", (cutoff,))
                db.execute("DELETE FROM user_samples WHERE timestamp < ?", (cutoff,))
                self.last_prune = now

    def _evaluate_alerts(self, db: sqlite3.Connection, snapshot: dict, now: int) -> None:
        policy = self.policy()
        process = snapshot.get("process", {})
        host = snapshot.get("host", {})
        load = list(host.get("load", [0])) + [0]
        memory_percent = host.get("memory_used", 0) / max(1, host.get("memory_total", 0)) * 100
        disk_percent = host.get("disk_used", 0) / max(1, host.get("disk_total", 0)) * 100
        checks = [
            ("system:cpu", "resource", None, "cpu_percent", float(process.get("cpu_percent", 0)), policy["cpu_percent"], f"Trojan-Go CPU 持续达到 {policy['cpu_percent']}%", 3),
            ("system:memory", "resource", None, "memory_percent", memory_percent, policy["memory_percent"], f"系统内存占用持续达到 {policy['memory_percent']}%", 3),
            ("system:disk", "resource", None, "disk_percent", disk_percent, policy["disk_percent"], f"根分区磁盘占用达到 {policy['disk_percent']}%", 1),
            ("system:load", "resource", None, "load1", float(load[0]), policy["load1"], f"系统 1 分钟负载持续达到 {policy['load1']}", 3),
            ("system:api", "service", None, "api_available", 0 if snapshot.get("api_ok") else 1, 1, "Trojan-Go API 连续不可用", 3),
        ]
        for user in snapshot.get("users", []):
            if not user.get("id") or not user.get("enabled", True):
                continue
            threshold = int(user.get("ip_limit") or policy["default_user_ip_count"])
            checks.append(
                (
                    f"user:{user['id']}:ip",
                    "user_ip",
                    user["id"],
                    "ip_current",
                    float(user.get("ip_current", 0)),
                    float(threshold),
                    f"用户“{user['name']}”同时在线 IP 达到 {threshold} 个",
                    2,
                )
            )
        evaluated = set()
        for key, kind, user_id, metric, value, threshold, message, required in checks:
            evaluated.add(key)
            breached = value >= threshold
            self.breach_counts[key] = self.breach_counts.get(key, 0) + 1 if breached else 0
            if breached and self.breach_counts[key] >= required:
                self._activate_alert(db, key, kind, user_id, metric, value, threshold, message, now)
            elif not breached:
                self._resolve_alert(db, key, now)
        active_keys = [row[0] for row in db.execute("SELECT DISTINCT alert_key FROM alerts WHERE active=1")]
        for key in active_keys:
            if key not in evaluated:
                self._resolve_alert(db, key, now)

    @staticmethod
    def _activate_alert(db, key, kind, user_id, metric, value, threshold, message, now):
        current = db.execute(
            "SELECT id FROM alerts WHERE alert_key=? AND active=1 ORDER BY id DESC LIMIT 1", (key,)
        ).fetchone()
        if current:
            db.execute(
                "UPDATE alerts SET value=?, message=?, last_seen_at=? WHERE id=?",
                (value, message, now, current["id"]),
            )
        else:
            db.execute(
                """INSERT INTO alerts(alert_key,kind,user_id,metric,value,threshold,message,created_at,last_seen_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (key, kind, user_id, metric, value, threshold, message, now, now),
            )

    @staticmethod
    def _resolve_alert(db, key, now):
        db.execute(
            "UPDATE alerts SET active=0, resolved_at=? WHERE alert_key=? AND active=1", (now, key)
        )

    def active_alerts(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM alerts WHERE active=1 AND dismissed=0 ORDER BY created_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def dismiss_alerts(self, alert_ids: list[int]) -> None:
        if not alert_ids:
            return
        placeholders = ",".join("?" for _ in alert_ids)
        with self.lock, self._connect() as db:
            db.execute(f"UPDATE alerts SET dismissed=1 WHERE id IN ({placeholders})", alert_ids)

    def decorate_snapshot(self, snapshot: dict) -> dict:
        result = copy.deepcopy(snapshot)
        with self._connect() as db:
            lifetime = {row["user_id"]: (row["upload_total"], row["download_total"]) for row in db.execute("SELECT user_id,upload_total,download_total FROM lifetime_totals")}
            period = self.billing_period()
            rows = db.execute("SELECT user_id, COALESCE(SUM(upload_delta),0) AS upload_total, COALESCE(SUM(download_delta),0) AS download_total FROM user_samples WHERE timestamp>=? GROUP BY user_id", (period["start"],)).fetchall()
            cycle = {row["user_id"]: (row["upload_total"], row["download_total"]) for row in rows}
        result["totals"]["lifetime_upload"] = sum(v[0] for v in lifetime.values())
        result["totals"]["lifetime_download"] = sum(v[1] for v in lifetime.values())
        result["totals"]["cycle_upload"] = sum(v[0] for v in cycle.values())
        result["totals"]["cycle_download"] = sum(v[1] for v in cycle.values())
        for user in result.get("users", []):
            uid = user.get("id")
            user["lifetime_upload"], user["lifetime_download"] = lifetime.get(uid, (0, 0))
            user["cycle_upload"], user["cycle_download"] = cycle.get(uid, (0, 0))
        result["billing_period"] = self.billing_settings()
        result["bandwidth_history"] = self.bandwidth_history()
        result["alerts"] = self.active_alerts()
        result["alert_policy"] = self.policy()
        return result

    def user_detail(self, user_id: str, snapshot: dict) -> dict | None:
        decorated = self.decorate_snapshot(snapshot)
        user = next((item for item in decorated.get("users", []) if item.get("id") == user_id), None)
        if not user:
            return None
        cutoff = int(time.time()) - DAY
        with self._connect() as db:
            history = [
                dict(row)
                for row in db.execute(
                    """SELECT (timestamp/60)*60 AS timestamp,
                              CAST(AVG(upload_speed) AS INTEGER) AS upload_speed,
                              CAST(AVG(download_speed) AS INTEGER) AS download_speed,
                              MAX(ip_current) AS ip_current,
                              SUM(upload_delta) AS upload_delta,
                              SUM(download_delta) AS download_delta
                       FROM user_samples WHERE user_id=? AND timestamp>=?
                       GROUP BY timestamp/60 ORDER BY timestamp""",
                    (user_id, cutoff),
                )
            ]
            summary = db.execute(
                """SELECT COUNT(*) AS samples, MIN(timestamp) AS first_sample,
                          COALESCE(SUM(upload_delta),0) AS upload_24h,
                          COALESCE(SUM(download_delta),0) AS download_24h,
                          COALESCE(MAX(ip_current),0) AS max_ip_24h
                   FROM user_samples WHERE user_id=? AND timestamp>=?""",
                (user_id, cutoff),
            ).fetchone()
            cycle = self.billing_period()
            cycle_summary = db.execute(
                """SELECT COALESCE(SUM(upload_delta),0) AS upload_cycle,
                          COALESCE(SUM(download_delta),0) AS download_cycle
                   FROM user_samples WHERE user_id=? AND timestamp>=?""",
                (user_id, cycle["start"]),
            ).fetchone()
            alert_rows = db.execute(
                "SELECT * FROM alerts WHERE user_id=? ORDER BY created_at DESC LIMIT 50", (user_id,)
            ).fetchall()
        return {
            "timestamp": int(time.time()),
            "user": user,
            "summary": {**dict(summary), **dict(cycle_summary)},
            "billing_period": cycle,
            "history": history,
            "alerts": [dict(row) for row in alert_rows],
            "active_alerts": decorated["alerts"],
            "alert_policy": self.policy(),
        }

    def system_history(self) -> list[dict]:
        cutoff = int(time.time()) - DAY
        with self._connect() as db:
            rows = db.execute(
                """SELECT (timestamp/60)*60 AS timestamp,
                          AVG(cpu_percent) AS cpu_percent, AVG(process_rss) AS process_rss,
                          AVG(memory_used) AS memory_used, MAX(memory_total) AS memory_total,
                          AVG(load1) AS load1, AVG(load5) AS load5, AVG(load15) AS load15,
                          AVG(connections) AS connections, AVG(disk_used) AS disk_used,
                          MAX(disk_total) AS disk_total, MIN(api_ok) AS api_ok
                   FROM system_samples WHERE timestamp>=? GROUP BY timestamp/60 ORDER BY timestamp""",
                (cutoff,),
            ).fetchall()
        return [dict(row) for row in rows]
