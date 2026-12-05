"""SQLite persistence: settings, seen donations, alert queue/history and poller state.

All access goes through a single connection guarded by a lock; the volume is tiny so
calling it from the event loop is fine and keeps the code simple.
"""

import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import Settings
from .mh_client import Donation

log = logging.getLogger("db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS donations (
    key TEXT PRIMARY KEY,
    fundraiser_id TEXT NOT NULL,
    name TEXT,
    amount INTEGER,
    paid_utc TEXT,
    seen_at REAL NOT NULL,
    alerted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    status TEXT NOT NULL,            -- queued | playing | done | skipped
    name TEXT,
    amount INTEGER,
    total INTEGER,
    donation_key TEXT,
    is_test INTEGER NOT NULL DEFAULT 0,
    played_at REAL
);
CREATE INDEX IF NOT EXISTS alerts_status ON alerts(status, id);
"""


@dataclass
class AlertRow:
    id: int
    created_at: float
    status: str
    name: str | None
    amount: int | None
    total: int | None
    donation_key: str | None
    is_test: bool
    played_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class Database:
    def __init__(self, path: Path | str):
        self._path = Path(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        # Alerts that were on screen when the app stopped get replayed.
        self._conn.execute("UPDATE alerts SET status='queued' WHERE status='playing'")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- settings -------------------------------------------------------
    def load_settings(self) -> Settings:
        with self._lock:
            row = self._conn.execute("SELECT json FROM settings WHERE id=1").fetchone()
        if row is not None:
            try:
                return Settings.model_validate_json(row["json"])
            except ValueError as exc:
                backup = self._path.with_name(f"settings-invalid-{int(time.time())}.json")
                backup.write_text(row["json"], encoding="utf-8")
                log.error("Stored settings are invalid (%s); saved them to %s and using defaults", exc, backup)
        settings = Settings()
        self.save_settings(settings)
        return settings

    def save_settings(self, settings: Settings) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (id, json) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET json=excluded.json",
                (settings.model_dump_json(),),
            )

    # --- key/value ------------------------------------------------------
    def kv_get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def kv_set(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )

    # --- donations ------------------------------------------------------
    def record_poll(
        self, fundraiser_id: str, donations: list[Donation], state: dict[str, Any],
        total: int, alert_donations: bool = False, fallback_amount: int | None = None,
    ) -> list[Donation]:
        """Commit seen donations, their alerts and poll progress as one durable unit."""
        inserted: list[Donation] = []
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for d in donations:
                    if self.add_donation(d.key, fundraiser_id, d.name, d.amount, d.paid_utc, alert_donations):
                        inserted.append(d)
                        if alert_donations:
                            self.enqueue_alert(d.name, d.amount, total, d.key)
                if fallback_amount is not None:
                    self.enqueue_alert(None, fallback_amount, total)
                self.kv_set(f"poller:{fundraiser_id}", state)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return inserted

    def forget_fundraiser(self, fundraiser_id: str) -> int:
        """Deletes seen donations and poll progress so the next poll stores a fresh baseline."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                deleted = self._conn.execute("DELETE FROM donations WHERE fundraiser_id=?", (fundraiser_id,)).rowcount
                self._conn.execute("DELETE FROM kv WHERE key=?", (f"poller:{fundraiser_id}",))
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return deleted

    def seen_keys(self, keys: list[str]) -> set[str]:
        if not keys:
            return set()
        placeholders = ",".join("?" * len(keys))
        with self._lock:
            rows = self._conn.execute(f"SELECT key FROM donations WHERE key IN ({placeholders})", keys).fetchall()
        return {r["key"] for r in rows}

    def add_donation(self, key: str, fundraiser_id: str, name: str | None, amount: int | None,
                     paid_utc: str | None, alerted: bool) -> bool:
        """Returns False if the donation was already stored."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO donations (key, fundraiser_id, name, amount, paid_utc, seen_at, alerted)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, fundraiser_id, name, amount, paid_utc, time.time(), int(alerted)),
            )
            return cur.rowcount == 1

    # --- alerts ---------------------------------------------------------
    def enqueue_alert(self, name: str | None, amount: int | None, total: int | None,
                      donation_key: str | None = None, is_test: bool = False) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO alerts (created_at, status, name, amount, total, donation_key, is_test)"
                " VALUES (?, 'queued', ?, ?, ?, ?, ?)",
                (time.time(), name, amount, total, donation_key, int(is_test)),
            )
            return int(cur.lastrowid or 0)

    def next_queued_alert(self) -> AlertRow | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM alerts WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        return self._row(row) if row else None

    def set_alert_status(self, alert_id: int, status: str) -> None:
        with self._lock:
            if status == "playing":
                self._conn.execute("UPDATE alerts SET status=?, played_at=? WHERE id=?", (status, time.time(), alert_id))
            else:
                self._conn.execute("UPDATE alerts SET status=? WHERE id=?", (status, alert_id))

    def clear_queue(self) -> int:
        with self._lock:
            return self._conn.execute("UPDATE alerts SET status='skipped' WHERE status='queued'").rowcount

    def alerts(self, statuses: tuple[str, ...], limit: int = 50, newest_first: bool = False) -> list[AlertRow]:
        placeholders = ",".join("?" * len(statuses))
        order = "DESC" if newest_first else "ASC"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM alerts WHERE status IN ({placeholders}) ORDER BY id {order} LIMIT ?",
                (*statuses, limit),
            ).fetchall()
        return [self._row(r) for r in rows]

    def get_alert(self, alert_id: int) -> AlertRow | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
        return self._row(row) if row else None

    @staticmethod
    def _row(row: sqlite3.Row) -> AlertRow:
        return AlertRow(
            id=row["id"], created_at=row["created_at"], status=row["status"], name=row["name"],
            amount=row["amount"], total=row["total"], donation_key=row["donation_key"],
            is_test=bool(row["is_test"]), played_at=row["played_at"],
        )
