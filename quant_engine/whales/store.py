"""SQLite storage for whale events + outcome calibration (Phase F).

Lives in the same SQLite file as ``data/store.py::Store`` (one database, one
source of truth) but is its own class — a new bounded context, same precedent
as ``KnowledgeStore`` and ``UserStore``. Uses the identical connection pattern
(WAL, per-call connections, busy timeout) so it's safe to write from the
whale WS daemon process while the rest of the app reads concurrently.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS whale_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol       TEXT    NOT NULL,
    event_time   INTEGER NOT NULL,   -- ms epoch, UTC (aggTrade 'T', trade time)
    side         TEXT    NOT NULL,   -- 'buy' | 'sell' (derived from isBuyerMaker)
    price        REAL    NOT NULL,
    quantity     REAL    NOT NULL,
    notional_usd REAL    NOT NULL,
    agg_trade_id INTEGER,
    created_at   TEXT    NOT NULL,
    UNIQUE (symbol, agg_trade_id)
);
CREATE INDEX IF NOT EXISTS idx_whale_events_lookup
    ON whale_events (symbol, event_time);

CREATE TABLE IF NOT EXISTS whale_outcomes (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol            TEXT    NOT NULL,
    anomaly_time      INTEGER NOT NULL,  -- ms epoch, when the anomaly was flagged
    window            TEXT    NOT NULL,  -- '15m' | '1h' | '4h'
    whale_pressure    REAL,
    price_at_anomaly  REAL,
    return_15m        REAL,
    return_1h         REAL,
    return_4h         REAL,
    backfilled_at     TEXT,
    created_at        TEXT    NOT NULL,
    UNIQUE (symbol, anomaly_time, window)
);
CREATE INDEX IF NOT EXISTS idx_whale_outcomes_pending
    ON whale_outcomes (symbol, anomaly_time);
"""


@dataclass(frozen=True)
class WhaleEvent:
    symbol: str
    event_time: int          # ms epoch
    side: str                # "buy" | "sell"
    price: float
    quantity: float
    notional_usd: float
    agg_trade_id: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "event_time": self.event_time,
            "side": self.side, "price": self.price, "quantity": self.quantity,
            "notional_usd": self.notional_usd, "agg_trade_id": self.agg_trade_id,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class WhaleStore:
    """Thin, explicit wrapper over the whale_events/whale_outcomes tables."""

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

    # -- whale_events --------------------------------------------------------
    def insert_events(self, events: list[WhaleEvent]) -> int:
        """Insert whale trades, ignoring ones already seen (dedup on agg_trade_id).

        Reconnects can redeliver trades near the reconnect boundary; the same
        immutable, no-duplicate philosophy as ``data/store.py``'s klines table.
        """
        if not events:
            return 0
        payload = [
            (e.symbol, e.event_time, e.side, e.price, e.quantity,
             e.notional_usd, e.agg_trade_id, _now_iso())
            for e in events
        ]
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT INTO whale_events
                    (symbol, event_time, side, price, quantity, notional_usd,
                     agg_trade_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (symbol, agg_trade_id) DO NOTHING
                """,
                payload,
            )
            return conn.total_changes - before

    def events_since(
        self, symbol: str, since_ms: int, until_ms: Optional[int] = None
    ) -> list[WhaleEvent]:
        clauses = ["symbol = ?", "event_time >= ?"]
        params: list[Any] = [symbol, since_ms]
        if until_ms is not None:
            clauses.append("event_time <= ?")
            params.append(until_ms)
        sql = (
            "SELECT symbol, event_time, side, price, quantity, notional_usd, "
            "agg_trade_id FROM whale_events WHERE " + " AND ".join(clauses)
            + " ORDER BY event_time ASC"
        )
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [WhaleEvent(**dict(r)) for r in rows]

    def recent_events(self, symbol: str, limit: int) -> list[WhaleEvent]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT symbol, event_time, side, price, quantity, notional_usd, "
                "agg_trade_id FROM whale_events WHERE symbol = ? "
                "ORDER BY event_time DESC LIMIT ?",
                (symbol, limit),
            ).fetchall()
        return [WhaleEvent(**dict(r)) for r in rows]

    # -- whale_outcomes --------------------------------------------------------
    def insert_outcome(
        self, symbol: str, anomaly_time: int, window: str,
        whale_pressure: Optional[float], price_at_anomaly: float,
    ) -> None:
        """Record an anomaly the moment it's detected; returns fill in later."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO whale_outcomes
                    (symbol, anomaly_time, window, whale_pressure,
                     price_at_anomaly, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (symbol, anomaly_time, window) DO NOTHING
                """,
                (symbol, anomaly_time, window, whale_pressure, price_at_anomaly, _now_iso()),
            )

    def pending_outcomes(self) -> list[dict[str, Any]]:
        """Rows with at least one NULL return — the backfill job's worklist."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, symbol, anomaly_time, window, price_at_anomaly, "
                "return_15m, return_1h, return_4h FROM whale_outcomes "
                "WHERE return_15m IS NULL OR return_1h IS NULL OR return_4h IS NULL"
            ).fetchall()
        return [dict(r) for r in rows]

    def update_outcome_returns(self, outcome_id: int, **returns: Optional[float]) -> None:
        """``returns`` keys are any of return_15m/return_1h/return_4h."""
        if not returns:
            return
        cols = ", ".join(f"{k} = COALESCE(?, {k})" for k in returns)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE whale_outcomes SET {cols}, backfilled_at = ? WHERE id = ?",
                (*returns.values(), _now_iso(), outcome_id),
            )

    def outcome_stats(self, symbol: str) -> dict[str, Any]:
        """Aggregate calibration stats for the API/dashboard — mean forward
        return per horizon across all backfilled anomalies for this symbol."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n, "
                "AVG(return_15m) AS avg_15m, AVG(return_1h) AS avg_1h, "
                "AVG(return_4h) AS avg_4h "
                "FROM whale_outcomes WHERE symbol = ?",
                (symbol,),
            ).fetchone()
        return dict(row) if row else {"n": 0, "avg_15m": None, "avg_1h": None, "avg_4h": None}
