"""SQLite storage for the news track (Master Plan §22).

Same connection idiom as ``quant_engine/whales/store.py::WhaleStore`` — lives
in the same database file, its own bounded context. ``news_items`` is
immutable/append-only, deduped on canonical URL (a title can be reworded by
an aggregator; the URL is the stable identity).
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import urlsplit, urlunsplit

_SCHEMA = """
CREATE TABLE IF NOT EXISTS news_items (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    published_at          TEXT,
    source                TEXT    NOT NULL,
    title                 TEXT    NOT NULL,
    url                   TEXT    NOT NULL,
    canonical_url         TEXT    NOT NULL UNIQUE,
    matched_entities_json TEXT    NOT NULL,
    fetched_at            TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_items_fetched ON news_items (fetched_at);

CREATE TABLE IF NOT EXISTS news_analysis (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol                TEXT    NOT NULL,
    impact                TEXT    NOT NULL,
    magnitude             TEXT    NOT NULL,
    confidence            REAL    NOT NULL,
    horizon               TEXT    NOT NULL,
    is_second_order        INTEGER NOT NULL,
    reasoning             TEXT    NOT NULL,
    source_item_ids_json  TEXT    NOT NULL,
    prompt_version        TEXT    NOT NULL,
    analyzed_at           TEXT    NOT NULL,
    analyzed_at_ms        INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_analysis_symbol ON news_analysis (symbol, analyzed_at_ms);

CREATE TABLE IF NOT EXISTS scheduled_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol       TEXT    NOT NULL,
    event_type   TEXT    NOT NULL,
    event_time   INTEGER NOT NULL,
    meta_json    TEXT    NOT NULL,
    fetched_at   TEXT    NOT NULL,
    UNIQUE (symbol, event_type, event_time)
);
CREATE INDEX IF NOT EXISTS idx_scheduled_events_lookup ON scheduled_events (symbol, event_time);
"""

# `analysis_done` was added after news_items shipped (N3) — migrate existing
# tables idempotently rather than requiring a fresh database.
_MIGRATIONS = [
    "ALTER TABLE news_items ADD COLUMN analysis_done INTEGER NOT NULL DEFAULT 0",
]


def canonicalize_url(url: str) -> str:
    """Strip query params/fragment so tracking params don't defeat dedup."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


@dataclass(frozen=True)
class NewsItem:
    source: str
    title: str
    url: str
    matched_entities: list[str] = field(default_factory=list)
    published_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source, "title": self.title, "url": self.url,
            "matched_entities": self.matched_entities, "published_at": self.published_at,
        }


@dataclass(frozen=True)
class NewsAnalysis:
    symbol: str
    impact: str              # BULLISH | BEARISH | NEUTRAL
    magnitude: str            # LOW | MEDIUM | HIGH
    confidence: float         # 0-1, evidence strength — not a probability
    horizon: str              # hours | days | weeks
    is_second_order: bool     # true if propagated via a driver, not direct company news
    reasoning: str
    source_item_ids: list[int] = field(default_factory=list)

    def validate(self) -> None:
        if self.impact not in {"BULLISH", "BEARISH", "NEUTRAL"}:
            raise ValueError(f"invalid impact: {self.impact!r}")
        if self.magnitude not in {"LOW", "MEDIUM", "HIGH"}:
            raise ValueError(f"invalid magnitude: {self.magnitude!r}")
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError(f"confidence out of range [0,1]: {self.confidence!r}")


@dataclass(frozen=True)
class ScheduledEvent:
    symbol: str
    event_type: str           # "earnings" (only kind implemented so far)
    event_time: int            # ms epoch UTC
    meta: dict[str, Any] = field(default_factory=dict)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%SZ"), int(now.timestamp() * 1000)


class NewsStore:
    """Thin, explicit wrapper over the news track's SQLite tables."""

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
            for stmt in _MIGRATIONS:
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise

    # -- news_items -----------------------------------------------------------
    def insert_items(self, items: list[NewsItem]) -> int:
        """Insert news items, deduping on canonical URL. Returns rows written."""
        if not items:
            return 0
        fetched_at = _now_iso()
        payload = [
            (i.published_at, i.source, i.title, i.url, canonicalize_url(i.url),
             json.dumps(i.matched_entities), fetched_at)
            for i in items
        ]
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT INTO news_items
                    (published_at, source, title, url, canonical_url,
                     matched_entities_json, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (canonical_url) DO NOTHING
                """,
                payload,
            )
            return conn.total_changes - before

    def items_for_symbol(self, symbol: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, published_at, source, title, url, matched_entities_json, "
                "fetched_at FROM news_items WHERE matched_entities_json LIKE ? "
                "ORDER BY fetched_at DESC LIMIT ?",
                (f'%"{symbol}"%', limit),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["matched_entities"] = json.loads(d.pop("matched_entities_json"))
            out.append(d)
        return out

    def recent_items(self, since: Optional[str] = None, limit: int = 200) -> list[dict[str, Any]]:
        clauses, params = [], []
        if since is not None:
            clauses.append("fetched_at >= ?")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT id, published_at, source, title, url, matched_entities_json, "
                f"fetched_at FROM news_items {where} ORDER BY fetched_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["matched_entities"] = json.loads(d.pop("matched_entities_json"))
            out.append(d)
        return out

    def count_since(self, since: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM news_items WHERE fetched_at >= ?", (since,)
            ).fetchone()
        return int(row["n"]) if row else 0

    def unanalyzed_items(self, limit: int = 200) -> list[dict[str, Any]]:
        """Stage-2's worklist — items Stage 1 (triage) hasn't run on yet."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, published_at, source, title, url, matched_entities_json, "
                "fetched_at FROM news_items WHERE analysis_done = 0 "
                "ORDER BY fetched_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["matched_entities"] = json.loads(d.pop("matched_entities_json"))
            out.append(d)
        return out

    def mark_analyzed(self, item_ids: list[int]) -> None:
        if not item_ids:
            return
        with self._connect() as conn:
            conn.executemany(
                "UPDATE news_items SET analysis_done = 1 WHERE id = ?",
                [(i,) for i in item_ids],
            )

    # -- news_analysis ----------------------------------------------------------
    def insert_analysis(self, rows: list[NewsAnalysis], prompt_version: str) -> int:
        if not rows:
            return 0
        analyzed_at, analyzed_at_ms = _now()
        payload = [
            (r.symbol, r.impact, r.magnitude, r.confidence, r.horizon,
             int(r.is_second_order), r.reasoning, json.dumps(r.source_item_ids),
             prompt_version, analyzed_at, analyzed_at_ms)
            for r in rows
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO news_analysis
                    (symbol, impact, magnitude, confidence, horizon, is_second_order,
                     reasoning, source_item_ids_json, prompt_version,
                     analyzed_at, analyzed_at_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
        return len(rows)

    def analysis_for_symbol(self, symbol: str, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT symbol, impact, magnitude, confidence, horizon, is_second_order, "
                "reasoning, source_item_ids_json, prompt_version, analyzed_at, "
                "analyzed_at_ms FROM news_analysis WHERE symbol = ? "
                "ORDER BY analyzed_at_ms DESC LIMIT ?",
                (symbol, limit),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["source_item_ids"] = json.loads(d.pop("source_item_ids_json"))
            d["is_second_order"] = bool(d["is_second_order"])
            out.append(d)
        return out

    # -- scheduled_events -------------------------------------------------------
    def insert_events(self, events: list[ScheduledEvent]) -> int:
        """Upsert calendar events, deduped on (symbol, event_type, event_time) —
        a daily refresh naturally re-fetches the same upcoming events."""
        if not events:
            return 0
        fetched_at = _now_iso()
        payload = [
            (e.symbol, e.event_type, e.event_time, json.dumps(e.meta, default=str), fetched_at)
            for e in events
        ]
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT INTO scheduled_events (symbol, event_type, event_time, meta_json, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (symbol, event_type, event_time) DO UPDATE SET
                    meta_json = excluded.meta_json, fetched_at = excluded.fetched_at
                """,
                payload,
            )
            return conn.total_changes - before

    def upcoming_events(self, symbol: str, after_ms: int, before_ms: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT symbol, event_type, event_time, meta_json FROM scheduled_events "
                "WHERE symbol = ? AND event_time >= ? AND event_time <= ? "
                "ORDER BY event_time ASC",
                (symbol, after_ms, before_ms),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["meta"] = json.loads(d.pop("meta_json"))
            out.append(d)
        return out
