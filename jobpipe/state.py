"""Local state: a disposable SQLite cache (kept between CI runs with actions/cache).

The Google Sheet is the source of truth for which jobs were seen; durable keys (adapter health, baselines,
JSearch usage) are mirrored to the Sheet's hidden `_state` tab so losing this file costs nothing important.
Dry runs open an in-memory copy, so nothing is written.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seen (job_id TEXT PRIMARY KEY, tab TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS http_cache (key TEXT PRIMARY KEY, body TEXT NOT NULL, fetched_at REAL NOT NULL);
"""
DURABLE_PREFIXES = ("health:", "baseline:", "jsearch:", "drive:", "disabled:", "gmail:")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    def __init__(self, path: Path | None, read_only: bool = False) -> None:
        self.read_only = read_only
        self._lock = threading.RLock()  # one connection, shared by the screening threads
        if path is None:
            self.db = sqlite3.connect(":memory:", check_same_thread=False)
        elif read_only:
            self.db = sqlite3.connect(":memory:", check_same_thread=False)
            if path.exists():
                src = sqlite3.connect(path)
                src.backup(self.db)
                src.close()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)

    def _q(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            rows = self.db.execute(sql, params).fetchall()
            if not sql.lstrip().upper().startswith("SELECT"):
                self.db.commit()
            return rows

    # -- key/value ----------------------------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        rows = self._q("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(rows[0][0]) if rows else default

    def set(self, key: str, value: Any) -> None:
        self._q("INSERT OR REPLACE INTO kv VALUES (?,?,?)", (key, json.dumps(value, default=str), _now()))

    def items(self, prefix: str = "") -> dict[str, Any]:
        rows = self._q("SELECT key, value FROM kv WHERE key LIKE ?", (prefix + "%",))
        return {k: json.loads(v) for k, v in rows}

    def durable_items(self) -> dict[str, Any]:
        return {k: v for k, v in self.items().items() if k.startswith(DURABLE_PREFIXES)}

    def merge_durable(self, items: dict[str, Any]) -> None:
        for k, v in items.items():
            if k.startswith(DURABLE_PREFIXES):
                self.set(k, v)

    # -- seen jobs ----------------------------------------------------------------------------
    def mark_seen(self, job_id: str, tab: str) -> None:
        self._q("INSERT OR REPLACE INTO seen VALUES (?,?,?)", (job_id, tab, _now()))

    def seen_ids(self) -> dict[str, str]:
        return dict(self._q("SELECT job_id, tab FROM seen"))

    # -- HTTP response cache (JSearch) -------------------------------------------------------
    def cache_get(self, key: str, max_age_hours: float) -> Any | None:
        rows = self._q("SELECT body, fetched_at FROM http_cache WHERE key=?", (key,))
        row = rows[0] if rows else None
        if row and time.time() - row[1] <= max_age_hours * 3600:
            return json.loads(row[0])
        return None

    def cache_put(self, key: str, body: Any) -> None:
        self._q("INSERT OR REPLACE INTO http_cache VALUES (?,?,?)", (key, json.dumps(body), time.time()))

    # -- adapter health -----------------------------------------------------------------------
    def record_health(self, source: str, ok: bool, n_jobs: int, error: str | None = None) -> int:
        """Track consecutive empty-or-failed runs. Returns the new failure streak."""
        with self._lock:
            return self._record_health(source, ok, n_jobs, error)

    def _record_health(self, source: str, ok: bool, n_jobs: int, error: str | None) -> int:
        h = self.get(f"health:{source}", {"streak": 0})
        if ok and n_jobs > 0:
            h = {"streak": 0, "last_ok": _now(), "last_count": n_jobs}
        else:
            h["streak"] = int(h.get("streak", 0)) + 1
            h["last_error"] = (error or "0 jobs")[:300]
        self.set(f"health:{source}", h)
        return h["streak"]

    def disable(self, source: str, reason: str) -> None:
        self.set(f"disabled:{source}", {"reason": reason[:300], "at": _now()})

    def is_disabled(self, source: str) -> str | None:
        d = self.get(f"disabled:{source}")
        return d["reason"] if d else None

    def close(self) -> None:
        self.db.close()
