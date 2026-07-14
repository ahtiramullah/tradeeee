"""Stock alert kinds (Master Plan §22.5, §23): news_pressure, upcoming_event,
second_order — each evaluated per-symbol against already-stored data and
routed through ``common/alerts`` (cooldown/persistence/sinks all handled
there, same as the crypto channel). Wording is always "conditions/context,"
matching the existing advisor's no-signal-service framing; every payload
carries a ``market_closed`` flag so a downstream reader never mistakes
closed-hours bStock price action for confirmation.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from common.alerts import Alert, AlertStore, route

from .calendar import upcoming_event
from .market_hours import is_market_open
from .pressure import compute_news_pressure, distinct_source_count
from .store import NewsStore


def check_news_pressure_alert(
    symbol: str, config: dict[str, Any], news_store: NewsStore, alert_store: AlertStore,
    now_ms: Optional[int] = None,
) -> bool:
    ac = config["alerts"]["stocks"]
    pressure = compute_news_pressure(symbol, config, news_store, now_ms=now_ms)
    if abs(pressure) < ac["news_pressure_threshold"]:
        return False
    if distinct_source_count(symbol, news_store) < ac["min_distinct_sources"]:
        return False
    direction = "bullish" if pressure > 0 else "bearish"
    market_open = is_market_open()
    closed_note = "" if market_open else " (market closed — expect confirmation at open)"
    return route(Alert(
        channel="STOCKS", symbol=symbol, kind="news_pressure",
        title=f"{symbol} news pressure {direction} ({pressure:+.2f})",
        message=f"Sustained {direction} news pressure across {distinct_source_count(symbol, news_store)} "
                f"source(s) — context only, not a trade signal.{closed_note}",
        payload={"pressure": pressure, "market_closed": not market_open},
    ), config, alert_store)


def check_upcoming_event_alert(
    symbol: str, config: dict[str, Any], news_store: NewsStore, alert_store: AlertStore,
    now_ms: Optional[int] = None,
) -> bool:
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    ac = config["alerts"]["stocks"]
    ev = upcoming_event(symbol, config, news_store, now_ms=now_ms)
    if ev is None:
        return False
    hours_until = (ev["event_time"] - now_ms) / 3_600_000.0
    if hours_until > ac["event_lead_hours"] or hours_until < 0:
        return False
    market_open = is_market_open()
    return route(Alert(
        channel="STOCKS", symbol=symbol, kind="upcoming_event",
        title=f"{symbol} {ev['event_type']} in {hours_until:.0f}h",
        message=f"Scheduled {ev['event_type']} coming up — context only, not a trade signal.",
        payload={**ev, "market_closed": not market_open},
    ), config, alert_store)


def check_second_order_alert(
    symbol: str, config: dict[str, Any], news_store: NewsStore, alert_store: AlertStore,
    now_ms: Optional[int] = None,
) -> bool:
    """Fires on the most recent analysis row when it's flagged
    is_second_order (driver-propagated, e.g. an oil headline hitting XOM)
    with confidence >= 0.6."""
    rows = news_store.analysis_for_symbol(symbol, limit=1)
    if not rows or not rows[0]["is_second_order"] or rows[0]["confidence"] < 0.6:
        return False
    row = rows[0]
    market_open = is_market_open()
    return route(Alert(
        channel="STOCKS", symbol=symbol, kind="second_order",
        title=f"{symbol} second-order {row['impact'].lower()} ({row['confidence']:.0%} confidence)",
        message=row["reasoning"] + " — context only, not a trade signal.",
        payload={**row, "market_closed": not market_open},
    ), config, alert_store)


def run_stock_alert_checks(
    symbols: list[str], config: dict[str, Any], news_store: NewsStore,
    alert_store: AlertStore, now_ms: Optional[int] = None,
) -> dict[str, int]:
    fired = {"news_pressure": 0, "upcoming_event": 0, "second_order": 0}
    for symbol in symbols:
        if check_news_pressure_alert(symbol, config, news_store, alert_store, now_ms=now_ms):
            fired["news_pressure"] += 1
        if check_upcoming_event_alert(symbol, config, news_store, alert_store, now_ms=now_ms):
            fired["upcoming_event"] += 1
        if check_second_order_alert(symbol, config, news_store, alert_store, now_ms=now_ms):
            fired["second_order"] += 1
    return fired
