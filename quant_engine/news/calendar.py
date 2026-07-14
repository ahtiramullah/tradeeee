"""Scheduled events calendar (Master Plan §22.2, §22.4).

The only legitimate "advance knowledge" in the news track — everything else
here is reactive (news happened, then we saw it). Optional enrichment: needs
a free Finnhub API key (env var named by ``news.finnhub_api_key_env``, default
``FINNHUB_API_KEY``). Degrades gracefully to "unavailable" everywhere if
unset or the request fails — same pattern as
``quant_engine/market/derivatives.py``'s optional funding-rate lookup.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from ..health.logger import get_logger
from .store import NewsStore, ScheduledEvent
from .universe import EntityMap

log = get_logger("news")

_BASE_URL = "https://finnhub.io/api/v1"


def api_key(config: dict[str, Any]) -> Optional[str]:
    env_name = config["news"].get("finnhub_api_key_env", "FINNHUB_API_KEY")
    return os.environ.get(env_name) or None


def fetch_calendar(
    entity_map: EntityMap, config: dict[str, Any],
    client: Optional[httpx.Client] = None, days_ahead: int = 30,
) -> list[ScheduledEvent]:
    """Earnings dates for every tracked symbol over the next ``days_ahead``
    days. Returns [] (not an error) if no API key is configured — callers
    must not treat an empty list as a failure."""
    key = api_key(config)
    if not key:
        log.info("news calendar skipped: no Finnhub API key configured")
        return []

    today = datetime.now(timezone.utc).date()
    frm, to = today.isoformat(), (today + timedelta(days=days_ahead)).isoformat()

    owns = client is None
    client = client or httpx.Client(timeout=10)
    events: list[ScheduledEvent] = []
    try:
        for symbol in entity_map.symbols:
            try:
                resp = client.get(
                    f"{_BASE_URL}/calendar/earnings",
                    params={"from": frm, "to": to, "symbol": symbol, "token": key},
                )
                resp.raise_for_status()
                rows = resp.json().get("earningsCalendar") or []
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("news calendar fetch failed for {}: {}", symbol, exc)
                continue
            for row in rows:
                date_str = row.get("date")
                if not date_str:
                    continue
                try:
                    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                # Finnhub gives a date only, no exact time; `hour` (bmo/amc/dmh)
                # is kept as metadata context, not folded into event_time.
                events.append(ScheduledEvent(
                    symbol=symbol, event_type="earnings",
                    event_time=int(dt.timestamp() * 1000),
                    meta={"quarter": row.get("quarter"), "year": row.get("year"),
                          "eps_estimate": row.get("epsEstimate"), "hour": row.get("hour")},
                ))
    finally:
        if owns:
            client.close()
    return events


def upcoming_event(
    symbol: str, config: dict[str, Any], store: NewsStore, now_ms: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """Nearest scheduled event within ``news.event_horizon_days`` — powers
    the "know in advance" upcoming_event alert kind (Master Plan §23). None
    if no key is configured or nothing falls in the window (both normal)."""
    import time as _time

    now_ms = now_ms if now_ms is not None else int(_time.time() * 1000)
    horizon_ms = config["news"]["event_horizon_days"] * 86_400_000
    events = store.upcoming_events(symbol, after_ms=now_ms, before_ms=now_ms + horizon_ms)
    return events[0] if events else None
