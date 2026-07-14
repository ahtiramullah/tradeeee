"""Phase N5: stock alert kinds — news_pressure, upcoming_event, second_order."""
from __future__ import annotations

from common.alerts import AlertStore
from quant_engine.news.alerts import (
    check_news_pressure_alert, check_second_order_alert, check_upcoming_event_alert,
    run_stock_alert_checks,
)
from quant_engine.news.store import NewsAnalysis, NewsStore, ScheduledEvent

NOW_MS = 1_800_000_000_000
DAY_MS = 86_400_000


def _config(cooldown_seconds=0):
    return {
        "news": {"news_half_life_hours": 12, "event_horizon_days": 5,
                 "magnitude_weight": {"LOW": 0.3, "MEDIUM": 0.6, "HIGH": 1.0}},
        "alerts": {"stocks": {
            "sinks": ["console"], "cooldown_seconds": cooldown_seconds,
            "news_pressure_threshold": 0.6, "min_distinct_sources": 2,
            "event_lead_hours": 24,
        }},
    }


def _stores(tmp_path):
    return NewsStore(tmp_path / "news.sqlite"), AlertStore(tmp_path / "alerts.sqlite")


def _freeze_analysis_clock(monkeypatch):
    """insert_analysis() timestamps rows with real wall-clock time; freeze it
    at NOW_MS so decay-sensitive assertions aren't at the mercy of the gap
    between real "now" and this file's fixed NOW_MS constant."""
    monkeypatch.setattr("quant_engine.news.store._now", lambda: ("2026-01-01T00:00:00Z", NOW_MS))


def test_news_pressure_alert_fires_above_threshold_with_enough_sources(tmp_path, monkeypatch):
    _freeze_analysis_clock(monkeypatch)
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_analysis([
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
                     horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1]),
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
                     horizon="days", is_second_order=False, reasoning="y", source_item_ids=[2]),
    ], prompt_version="v1")
    fired = check_news_pressure_alert("TSLA", _config(), news_store, alert_store, now_ms=NOW_MS)
    assert fired is True
    assert alert_store.recent(channel="STOCKS")[0]["kind"] == "news_pressure"


def test_news_pressure_alert_suppressed_below_threshold(tmp_path):
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_analysis([
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="LOW", confidence=0.3,
                     horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1, 2]),
    ], prompt_version="v1")
    assert check_news_pressure_alert("TSLA", _config(), news_store, alert_store, now_ms=NOW_MS) is False
    assert alert_store.recent() == []


def test_news_pressure_alert_suppressed_with_too_few_sources(tmp_path):
    news_store, alert_store = _stores(tmp_path)
    # Strong pressure but only 1 distinct source_item_id -> min_distinct_sources=2 blocks it.
    news_store.insert_analysis([
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
                     horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1]),
    ], prompt_version="v1")
    assert check_news_pressure_alert("TSLA", _config(), news_store, alert_store, now_ms=NOW_MS) is False


def test_upcoming_event_alert_fires_within_lead_window(tmp_path):
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_events([
        ScheduledEvent(symbol="TSLA", event_type="earnings", event_time=NOW_MS + 12 * 3_600_000, meta={}),
    ])
    fired = check_upcoming_event_alert("TSLA", _config(), news_store, alert_store, now_ms=NOW_MS)
    assert fired is True
    assert alert_store.recent(channel="STOCKS")[0]["kind"] == "upcoming_event"


def test_upcoming_event_alert_not_fired_outside_lead_window(tmp_path):
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_events([
        ScheduledEvent(symbol="TSLA", event_type="earnings", event_time=NOW_MS + 10 * DAY_MS, meta={}),
    ])
    assert check_upcoming_event_alert("TSLA", _config(), news_store, alert_store, now_ms=NOW_MS) is False


def test_second_order_alert_fires_when_flagged(tmp_path):
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_analysis([
        NewsAnalysis(symbol="XOM", impact="BULLISH", magnitude="MEDIUM", confidence=0.8,
                     horizon="days", is_second_order=True, reasoning="OPEC cut", source_item_ids=[1]),
    ], prompt_version="v1")
    fired = check_second_order_alert("XOM", _config(), news_store, alert_store, now_ms=NOW_MS)
    assert fired is True
    assert alert_store.recent(channel="STOCKS")[0]["kind"] == "second_order"


def test_second_order_alert_not_fired_when_flag_is_false(tmp_path):
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_analysis([
        NewsAnalysis(symbol="XOM", impact="BULLISH", magnitude="MEDIUM", confidence=0.8,
                     horizon="days", is_second_order=False, reasoning="direct news", source_item_ids=[1]),
    ], prompt_version="v1")
    assert check_second_order_alert("XOM", _config(), news_store, alert_store, now_ms=NOW_MS) is False


def test_second_order_alert_not_fired_below_confidence(tmp_path):
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_analysis([
        NewsAnalysis(symbol="XOM", impact="BULLISH", magnitude="MEDIUM", confidence=0.3,
                     horizon="days", is_second_order=True, reasoning="weak signal", source_item_ids=[1]),
    ], prompt_version="v1")
    assert check_second_order_alert("XOM", _config(), news_store, alert_store, now_ms=NOW_MS) is False


def test_run_stock_alert_checks_aggregates_across_symbols(tmp_path, monkeypatch):
    _freeze_analysis_clock(monkeypatch)
    news_store, alert_store = _stores(tmp_path)
    news_store.insert_analysis([
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
                     horizon="days", is_second_order=False, reasoning="a", source_item_ids=[1]),
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
                     horizon="days", is_second_order=False, reasoning="b", source_item_ids=[2]),
        NewsAnalysis(symbol="XOM", impact="BEARISH", magnitude="HIGH", confidence=0.9,
                     horizon="days", is_second_order=True, reasoning="c", source_item_ids=[3]),
    ], prompt_version="v1")
    fired = run_stock_alert_checks(["TSLA", "XOM"], _config(), news_store, alert_store, now_ms=NOW_MS)
    assert fired["news_pressure"] == 1
    assert fired["second_order"] == 1
    assert fired["upcoming_event"] == 0
    all_alerts = alert_store.recent(channel="STOCKS")
    assert all(a["channel"] == "STOCKS" for a in all_alerts)
    assert len(all_alerts) == 2
