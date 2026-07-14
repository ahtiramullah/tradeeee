"""Phase N4: calendar — graceful no-key degradation, parsing, upcoming_event."""
from __future__ import annotations

import httpx
import pytest

from quant_engine.news.calendar import api_key, fetch_calendar, upcoming_event
from quant_engine.news.store import NewsStore, ScheduledEvent
from quant_engine.news.universe import Entity, EntityMap

NOW_MS = 1_800_000_000_000
DAY_MS = 86_400_000


def _entity_map():
    return EntityMap(
        entities={"TSLA": Entity(symbol="TSLA", names=["Tesla"], sector="auto_ev", drivers=[])},
        drivers={},
    )


def _config(finnhub_key_present=False, event_horizon_days=5):
    return {"news": {
        "finnhub_api_key_env": "TEST_FINNHUB_KEY_UNSET" if not finnhub_key_present else "TEST_FINNHUB_KEY_SET",
        "event_horizon_days": event_horizon_days,
    }}


def test_api_key_returns_none_when_env_unset(monkeypatch):
    monkeypatch.delenv("TEST_FINNHUB_KEY_UNSET", raising=False)
    assert api_key(_config()) is None


def test_fetch_calendar_returns_empty_without_a_key():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not make any HTTP call without a key")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_calendar(_entity_map(), _config(finnhub_key_present=False), client=client) == []


def test_fetch_calendar_parses_earnings_rows(monkeypatch):
    monkeypatch.setenv("TEST_FINNHUB_KEY_SET", "dummy-key")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"earningsCalendar": [
            {"date": "2026-08-01", "symbol": "TSLA", "quarter": 2, "year": 2026,
             "epsEstimate": 1.23, "hour": "amc"},
            {"date": "not-a-date", "symbol": "TSLA"},  # malformed -> skipped
        ]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    events = fetch_calendar(_entity_map(), _config(finnhub_key_present=True), client=client)
    assert len(events) == 1
    e = events[0]
    assert e.symbol == "TSLA" and e.event_type == "earnings"
    assert e.meta["quarter"] == 2 and e.meta["hour"] == "amc"


def test_insert_events_dedups_and_updates_meta_on_conflict(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    e1 = ScheduledEvent(symbol="TSLA", event_type="earnings", event_time=NOW_MS,
                        meta={"eps_estimate": 1.0})
    e2 = ScheduledEvent(symbol="TSLA", event_type="earnings", event_time=NOW_MS,
                        meta={"eps_estimate": 1.5})  # refreshed estimate, same event
    store.insert_events([e1])
    store.insert_events([e2])
    got = store.upcoming_events("TSLA", after_ms=NOW_MS, before_ms=NOW_MS)
    assert len(got) == 1
    assert got[0]["meta"]["eps_estimate"] == 1.5  # updated, not duplicated


def test_upcoming_event_within_horizon(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    store.insert_events([
        ScheduledEvent(symbol="TSLA", event_type="earnings", event_time=NOW_MS + 3 * DAY_MS, meta={}),
        ScheduledEvent(symbol="TSLA", event_type="earnings", event_time=NOW_MS + 40 * DAY_MS, meta={}),
    ])
    ev = upcoming_event("TSLA", _config(event_horizon_days=5), store, now_ms=NOW_MS)
    assert ev is not None
    assert ev["event_time"] == NOW_MS + 3 * DAY_MS  # the nearer one, not the 40-day-out one


def test_upcoming_event_none_when_nothing_in_horizon(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    store.insert_events([
        ScheduledEvent(symbol="TSLA", event_type="earnings", event_time=NOW_MS + 40 * DAY_MS, meta={}),
    ])
    assert upcoming_event("TSLA", _config(event_horizon_days=5), store, now_ms=NOW_MS) is None
