"""SQLite storage for the alerts log (Master Plan Phase 11).

Same connection idiom as ``quant_engine/whales/store.py::WhaleStore`` (WAL,
per-call connections, busy timeout) — lives in the same database file, its
own bounded context. Every alert that fires is inserted here FIRST, then
sinks are called — so a crashing sink never loses the record that something
fired.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    channel      TEXT    NOT NULL,   -- 'CRYPTO' | 'STOCKS'
    symbol       TEXT    NOT NULL,
    kind         TEXT    NOT NULL,
    title        TEXT    NOT NULL,
    message      TEXT    NOT NULL,
    payload_json TEXT    NOT NULL,
    fired_at     TEXT    NOT NULL,   -- ISO8601 UTC, human-readable
    fired_at_ms  INTEGER NOT NULL    -- epoch ms, for cooldown comparisons
);
CREATE INDEX IF NOT EXISTS idx_alerts_cooldown
    ON alerts (channel, symbol, kind, fired_at_ms);
CREATE INDEX IF NOT EXISTS idx_alerts_channel
    ON alerts (channel, fired_at_ms);
"""


@dataclass(frozen=True)
class AlertRecord:
    channel: str
    symbol: str
    kind: str
    title: str
    message: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel, "symbol": self.symbol, "kind": self.kind,
            "title": self.title, "message": self.message, "payload": self.payload,
        }


def _now() -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%SZ"), int(now.timestamp() * 1000)


class AlertStore:
    """Thin, explicit wrapper over the ``alerts`` table."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def insert(self, record: AlertRecord) -> int:
        fired_at, fired_at_ms = _now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO alerts
                    (channel, symbol, kind, title, message, payload_json,
                     fired_at, fired_at_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (record.channel, record.symbol, record.kind, record.title,
                 record.message, json.dumps(record.payload, default=str),
                 fired_at, fired_at_ms),
            )
            return int(cur.lastrowid)

    def last_fired_at_ms(self, channel: str, symbol: str, kind: str) -> Optional[int]:
        """Most recent firing of this exact (channel, symbol, kind) — the
        cooldown/dedup key. None if it has never fired."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT fired_at_ms FROM alerts WHERE channel = ? AND symbol = ? "
                "AND kind = ? ORDER BY fired_at_ms DESC LIMIT 1",
                (channel, symbol, kind),
            ).fetchone()
        return int(row["fired_at_ms"]) if row else None

    def recent(self, channel: Optional[str] = None, limit: int = 20) -> list[dict[str, Any]]:
        """Last ``limit`` alerts, newest first — optionally scoped to one
        channel (dashboard panels must never mix CRYPTO and STOCKS rows)."""
        clauses, params = [], []
        if channel is not None:
            clauses.append("channel = ?")
            params.append(channel)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT channel, symbol, kind, title, message, payload_json, "
                f"fired_at, fired_at_ms FROM alerts {where} "
                f"ORDER BY fired_at_ms DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["payload"] = json.loads(d.pop("payload_json"))
            except (TypeError, ValueError):
                d["payload"] = {}
                d.pop("payload_json", None)
            out.append(d)
        return out

    def count_since(self, channel: str, since_ms: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM alerts WHERE channel = ? AND fired_at_ms >= ?",
                (channel, since_ms),
            ).fetchone()
        return int(row["n"]) if row else 0
