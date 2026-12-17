import math
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional


def compute_percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(float(ordered[idx]), 2)


class MonitorDatabase:
    """SQLite persistence layer for monitored targets, probe history, and incidents."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or os.getenv("NETPULSE_DB_PATH", "netpulse.db")
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS targets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    protocol TEXT NOT NULL CHECK(protocol IN ('http', 'tcp')),
                    address TEXT NOT NULL,
                    port INTEGER,
                    timeout_sec REAL NOT NULL DEFAULT 3.0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_target ON targets(protocol, address, COALESCE(port, 0))"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS probe_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_id INTEGER NOT NULL,
                    checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    is_up INTEGER NOT NULL,
                    status_code INTEGER,
                    latency_ms REAL NOT NULL,
                    error_message TEXT,
                    FOREIGN KEY(target_id) REFERENCES targets(id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_id INTEGER NOT NULL,
                    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    resolved_at TEXT,
                    status TEXT NOT NULL CHECK(status IN ('open', 'resolved')),
                    reason TEXT NOT NULL,
                    FOREIGN KEY(target_id) REFERENCES targets(id) ON DELETE CASCADE
                )
                """
            )
            conn.commit()

    def create_target(
        self, name: str, protocol: str, address: str, port: Optional[int], timeout_sec: float = 3.0
    ) -> Dict[str, Any]:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO targets (name, protocol, address, port, timeout_sec) VALUES (?, ?, ?, ?, ?)",
                (name.strip(), protocol, address.strip(), port, timeout_sec),
            )
            conn.commit()
            return self.get_target(int(cur.lastrowid))  # type: ignore[return-value]

    def get_target(self, target_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone()
            return dict(row) if row else None

    def list_targets(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM targets ORDER BY id ASC").fetchall()
            targets = []
            for row in rows:
                t = dict(row)
                t["stats"] = self.get_target_stats(t["id"])
                targets.append(t)
            return targets

    def delete_target(self, target_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
            conn.commit()
            return cur.rowcount > 0

    def record_probe(
        self,
        target_id: int,
        is_up: bool,
        latency_ms: float,
        status_code: Optional[int] = None,
        error_message: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO probe_results (target_id, is_up, status_code, latency_ms, error_message)
                VALUES (?, ?, ?, ?, ?)
                """,
                (target_id, 1 if is_up else 0, status_code, round(latency_ms, 2), error_message),
            )
            open_incident = conn.execute(
                "SELECT id FROM incidents WHERE target_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
                (target_id,),
            ).fetchone()

            if not is_up and open_incident is None:
                reason = error_message or (f"HTTP {status_code}" if status_code else "Probe failed")
                conn.execute(
                    "INSERT INTO incidents (target_id, status, reason) VALUES (?, 'open', ?)",
                    (target_id, reason),
                )
            elif is_up and open_incident is not None:
                conn.execute(
                    "UPDATE incidents SET status = 'resolved', resolved_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (open_incident["id"],),
                )

            conn.commit()
            row = conn.execute("SELECT * FROM probe_results WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_probe_history(self, target_id: int, limit: int = 30) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, target_id, checked_at, is_up, status_code, latency_ms, error_message
                FROM probe_results
                WHERE target_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (target_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_target_stats(self, target_id: int) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT is_up, latency_ms, status_code, checked_at, error_message FROM probe_results WHERE target_id = ? ORDER BY id DESC LIMIT 100",
                (target_id,),
            ).fetchall()
            if not rows:
                return {
                    "total_checks": 0,
                    "uptime_pct": None,
                    "avg_latency_ms": None,
                    "p95_latency_ms": None,
                    "last_status": "pending",
                    "last_checked_at": None,
                    "last_error": None,
                }
            up_count = sum(1 for r in rows if r["is_up"] == 1)
            latencies = [float(r["latency_ms"]) for r in rows]
            latest = rows[0]
            return {
                "total_checks": len(rows),
                "uptime_pct": round((up_count / len(rows)) * 100.0, 2),
                "avg_latency_ms": round(sum(latencies) / len(latencies), 2),
                "p95_latency_ms": compute_percentile(latencies, 95),
                "last_status": "up" if latest["is_up"] == 1 else "down",
                "last_checked_at": latest["checked_at"],
                "last_error": latest["error_message"],
            }

    def list_incidents(self, status_filter: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if status_filter in ("open", "resolved"):
                rows = conn.execute(
                    """
                    SELECT i.id, i.target_id, t.name AS target_name, t.protocol, t.address,
                           i.started_at, i.resolved_at, i.status, i.reason
                    FROM incidents i
                    JOIN targets t ON t.id = i.target_id
                    WHERE i.status = ?
                    ORDER BY i.id DESC
                    LIMIT ?
                    """,
                    (status_filter, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT i.id, i.target_id, t.name AS target_name, t.protocol, t.address,
                           i.started_at, i.resolved_at, i.status, i.reason
                    FROM incidents i
                    JOIN targets t ON t.id = i.target_id
                    ORDER BY i.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_summary(self) -> Dict[str, Any]:
        targets = self.list_targets()
        up = sum(1 for t in targets if t["stats"]["last_status"] == "up")
        down = sum(1 for t in targets if t["stats"]["last_status"] == "down")
        pending = sum(1 for t in targets if t["stats"]["last_status"] == "pending")
        open_incidents = len(self.list_incidents(status_filter="open"))
        return {
            "total_targets": len(targets),
            "targets_up": up,
            "targets_down": down,
            "targets_pending": pending,
            "open_incidents": open_incidents,
        }
