"""Whale-activity context for the advisor prompt + research bundle (Phase F3).

Mirrors ``research.py``'s ``gather_market_context``/``format_market_context``
pattern exactly: everything here is enrichment, degrades to an empty-but-valid
structure when there's no whale data yet, and never blocks or touches the
deterministic snapshot/scoring core.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from .anomaly import AnomalyResult, detect_anomaly
from .pressure import PressureResult, compute_pressure, window_seconds
from .store import WhaleStore


def gather_whale_context(
    symbol: str, config: dict[str, Any],
    whale_store: Optional[WhaleStore] = None,
    now_ms: Optional[int] = None,
) -> dict[str, Any]:
    """Recent events + pressure per window + anomaly flags + a summary line.

    Always returns a valid structure, even for a symbol with zero whale
    history (a new coin, or the daemon hasn't been running long) — the page
    and the LLM prompt never see a crash, just "no whale activity detected."
    """
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    store = whale_store or WhaleStore(config["data"]["db_path"])
    wc = config["whales"]

    pressures: dict[str, PressureResult] = {}
    anomalies: dict[str, AnomalyResult] = {}
    for window in wc["windows"]:
        events = store.events_since(symbol, now_ms - window_seconds(window) * 1000, now_ms)
        pressures[window] = compute_pressure(events, now_ms, window)
        anomalies[window] = detect_anomaly(store, symbol, window, config, now_ms=now_ms)

    recent = store.recent_events(symbol, limit=wc["recent_events_limit"])

    return {
        "recent_events": [e.to_dict() for e in recent],
        "pressure": {w: p.to_dict() for w, p in pressures.items()},
        "anomalies": {w: a.to_dict() for w, a in anomalies.items()},
        "summary": format_whale_summary(symbol, pressures, anomalies),
    }


def format_whale_summary(
    symbol: str,
    pressures: dict[str, PressureResult],
    anomalies: dict[str, AnomalyResult],
) -> str:
    """One plain-English line the LLM (and the UI) can read directly."""
    active = {w: p for w, p in pressures.items() if p.trade_count > 0}
    if not active:
        return f"No whale-sized trades detected for {symbol} in the tracked windows."

    parts: list[str] = []
    for window, p in active.items():
        direction = (
            "buy" if (p.pressure or 0) > 0.05 else
            "sell" if (p.pressure or 0) < -0.05 else "neutral"
        )
        note = ""
        a = anomalies.get(window)
        if a and a.is_anomaly and a.baseline_mean:
            ratio = a.current_notional / a.baseline_mean
            note = f" — ANOMALY: {ratio:.1f}x the trailing baseline"
        parts.append(
            f"{window} {p.trade_count} trades, {direction} pressure "
            f"{(p.pressure or 0):+.2f}{note}"
        )
    return f"{symbol} whale activity — " + "; ".join(parts) + "."
