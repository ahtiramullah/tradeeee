"""SQLite storage for raw klines and component health (CLAUDE.md 5.1, 8.2).

Raw klines are immutable: we ``INSERT ... ON CONFLICT DO NOTHING`` on the
primary key (symbol, timeframe, open_time). We never overwrite a stored candle.
A separate ``component_health`` table holds the latest status per component.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

import pandas as pd

# Binance kline tuple layout (12 fields). We persist the OHLCV-relevant subset.
KLINE_COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "trades",
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS klines (
    symbol       TEXT    NOT NULL,
    timeframe    TEXT    NOT NULL,
    open_time    INTEGER NOT NULL,   -- ms since epoch, UTC, candle OPEN
    open         REAL    NOT NULL,
    high         REAL    NOT NULL,
    low          REAL    NOT NULL,
    close        REAL    NOT NULL,
    volume       REAL    NOT NULL,
    close_time   INTEGER NOT NULL,
    quote_volume REAL,
    trades       INTEGER,
    PRIMARY KEY (symbol, timeframe, open_time)
);
CREATE INDEX IF NOT EXISTS idx_klines_lookup
    ON klines (symbol, timeframe, open_time);

CREATE TABLE IF NOT EXISTS component_health (
    component       TEXT PRIMARY KEY,
    status          TEXT NOT NULL,
    last_success_at TEXT,
    last_error_at   TEXT,
    last_error_msg  TEXT,
    metrics_json    TEXT,
    updated_at      TEXT NOT NULL
);
"""


class Store:
    """Thin, explicit wrapper over a SQLite database file."""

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
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    # -- klines ------------------------------------------------------------
    def upsert_klines(
        self, symbol: str, timeframe: str, rows: Iterable[Iterable[Any]]
    ) -> int:
        """Insert raw klines, ignoring rows that already exist (immutable).

        ``rows`` are raw Binance kline arrays. Returns count of new rows written.
        """
        payload = []
        for r in rows:
            payload.append((
                symbol, timeframe,
                int(r[0]),              # open_time
                float(r[1]), float(r[2]), float(r[3]), float(r[4]),  # OHLC
                float(r[5]),            # volume
                int(r[6]),              # close_time
                float(r[7]),            # quote_volume
                int(r[8]),              # trades
            ))
        if not payload:
            return 0
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT INTO klines
                    (symbol, timeframe, open_time, open, high, low, close,
                     volume, close_time, quote_volume, trades)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (symbol, timeframe, open_time) DO NOTHING
                """,
                payload,
            )
            return conn.total_changes - before

    def load_df(
        self,
        symbol: str,
        timeframe: str,
        start: Optional[int | str | pd.Timestamp] = None,
        end: Optional[int | str | pd.Timestamp] = None,
    ) -> pd.DataFrame:
        """Return OHLCV as a DataFrame with a UTC DatetimeIndex (CLAUDE.md 5.1).

        Columns: open, high, low, close, volume. Bounds are inclusive and may be
        ms-epoch ints or anything ``pd.Timestamp`` accepts (interpreted as UTC).
        """
        clauses = ["symbol = ?", "timeframe = ?"]
        params: list[Any] = [symbol, timeframe]
        if start is not None:
            clauses.append("open_time >= ?")
            params.append(_to_ms(start))
        if end is not None:
            clauses.append("open_time <= ?")
            params.append(_to_ms(end))
        sql = (
            "SELECT open_time, open, high, low, close, volume "
            "FROM klines WHERE " + " AND ".join(clauses) + " ORDER BY open_time ASC"
        )
        with self._connect() as conn:
            df = pd.read_sql_query(sql, conn, params=params)
        if df.empty:
            idx = pd.DatetimeIndex([], tz="UTC", name="open_time")
            return pd.DataFrame(
                columns=["open", "high", "low", "close", "volume"], index=idx
            )
        df["open_time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
        df = df.set_index("open_time").sort_index()
        return df[["open", "high", "low", "close", "volume"]].astype(float)

    def latest_open_time(self, symbol: str, timeframe: str) -> Optional[int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(open_time) AS m FROM klines "
                "WHERE symbol = ? AND timeframe = ?",
                (symbol, timeframe),
            ).fetchone()
        return int(row["m"]) if row and row["m"] is not None else None

    def earliest_open_time(self, symbol: str, timeframe: str) -> Optional[int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MIN(open_time) AS m FROM klines "
                "WHERE symbol = ? AND timeframe = ?",
                (symbol, timeframe),
            ).fetchone()
        return int(row["m"]) if row and row["m"] is not None else None

    def row_count(self, symbol: str, timeframe: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM klines "
                "WHERE symbol = ? AND timeframe = ?",
                (symbol, timeframe),
            ).fetchone()
        return int(row["c"])

    # -- component health --------------------------------------------------
    def upsert_health(self, record: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO component_health
                    (component, status, last_success_at, last_error_at,
                     last_error_msg, metrics_json, updated_at)
                VALUES (:component, :status, :last_success_at, :last_error_at,
                        :last_error_msg, :metrics_json, :updated_at)
                ON CONFLICT (component) DO UPDATE SET
                    status          = excluded.status,
                    last_success_at = COALESCE(excluded.last_success_at,
                                               component_health.last_success_at),
                    last_error_at   = COALESCE(excluded.last_error_at,
                                               component_health.last_error_at),
                    last_error_msg  = excluded.last_error_msg,
                    metrics_json    = excluded.metrics_json,
                    updated_at      = excluded.updated_at
                """,
                record,
            )

    def read_health(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM component_health ORDER BY component"
            ).fetchall()
        return [dict(r) for r in rows]


def _to_ms(value: int | str | pd.Timestamp) -> int:
    if isinstance(value, int):
        return value
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return int(ts.timestamp() * 1000)
