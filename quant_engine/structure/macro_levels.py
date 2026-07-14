"""All-time (macro) support/resistance — Phase G2.

The live chart's zones (``scoring/confluence.py::build_structure_context``)
only see whatever candles are stored for the *currently viewed* timeframe —
usually a few weeks/months. A major level from years ago is invisible there
simply because that old data was never loaded for that timeframe. This module
computes a *separate* set of zones from the full available daily history
(cheap: ~3,000 rows even for BTC) and overlays them on every chart timeframe,
since a major level doesn't depend on which timeframe you're looking at.

Reuses the exact same swing/zone functions the live view already uses
(``structure.swings.detect_swings`` / ``structure.levels.build_zones``) — just
fed the full daily series and a larger zone budget. Nothing here touches the
deterministic scoring core; this is chart enrichment, same boundary as the
Phase E/F context modules.
"""
from __future__ import annotations

import time
from typing import Any

import pandas as pd

from ..data.exchanges import build_chain, fetch_klines_chain
from ..data.binance_client import interval_ms
from ..data.store import Store
from ..health.logger import get_logger
from ..indicators.compute import compute_indicators
from .levels import Zone, build_zones
from .swings import detect_swings

log = get_logger("research")

_macro_cache: dict[str, tuple[float, list[Zone]]] = {}


def ensure_full_history(store: Store, symbol: str, config: dict[str, Any]) -> tuple[int, str]:
    """Backfill the macro timeframe as far back as the exchange has data.

    Checks *both* ends: freshness (latest candle recent) and depth (earliest
    candle actually reaches back to ``research.full_history_start``). This
    matters because other pipelines (e.g. the indicator-driven
    ``research.py::ensure_klines``) may have already populated a few hundred
    days of the same timeframe — fresh, but nowhere near "all-time." Checking
    freshness alone would wrongly treat that as "already backfilled" and this
    symbol's macro zones would silently stay recency-biased forever. Once a
    real deep backfill has happened, ``earliest`` never gets shallower again,
    so subsequent calls cheaply no-op via ``Store.upsert_klines``'s dedup.
    """
    tf = config["structure"]["macro_timeframe"]
    now_ms = int(time.time() * 1000)
    latest = store.latest_open_time(symbol, tf)
    earliest = store.earliest_open_time(symbol, tf)
    stale_after = 2 * interval_ms(tf)
    target_start_ms = int(
        pd.Timestamp(config["research"]["full_history_start"]).timestamp() * 1000
    )

    is_fresh = latest is not None and (now_ms - latest) < stale_after
    has_depth = earliest is not None and earliest <= target_start_ms
    if is_fresh and has_depth:
        return 0, "cached"

    # No depth yet -> pull from the configured start (exchange clips to its
    # own true earliest listing date if that's later — dedup makes the
    # overlapping tail a cheap no-op). Already deep, just stale -> gap-fill.
    start_ms = target_start_ms if not has_depth else latest
    chain = build_chain(config)
    rows, source = fetch_klines_chain(symbol, tf, start_ms, now_ms, chain, config)
    written = store.upsert_klines(symbol, tf, rows)
    return written, source


def compute_macro_zones(
    symbol: str, config: dict[str, Any], store: Store,
) -> list[Zone]:
    """All-time support/resistance zones from the full daily history.

    Cached per symbol for ``research.macro_cache_hours`` — recomputing swings
    over a few thousand daily rows is fast (well under a second), the cache
    just avoids doing it on every chart request. Returns ``[]`` gracefully for
    a brand-new coin with too little daily history for a valid ATR reading.
    """
    ttl_s = config["research"]["macro_cache_hours"] * 3600
    hit = _macro_cache.get(symbol)
    if hit and (time.time() - hit[0]) < ttl_s:
        return hit[1]

    tf = config["structure"]["macro_timeframe"]
    try:
        ensure_full_history(store, symbol, config)
    except Exception as exc:  # noqa: BLE001 — macro lines are enrichment, not core
        log.warning("macro history fetch skipped for {}: {}", symbol, exc)

    df = store.load_df(symbol, tf)
    if df.empty:
        _macro_cache[symbol] = (time.time(), [])
        return []

    ind = compute_indicators(df, config)
    atr = float(ind["atr"].iloc[-1]) if not pd.isna(ind["atr"].iloc[-1]) else 0.0
    swings = detect_swings(ind, config)

    # Same build_zones() every live view uses, just with a bigger zone budget
    # for a multi-year history (macro_max_zones, not the live max_zones).
    macro_config = {
        **config,
        "structure": {**config["structure"], "max_zones": config["structure"]["macro_max_zones"]},
    }
    zones = build_zones(swings, atr, macro_config)
    _macro_cache[symbol] = (time.time(), zones)
    log.info("macro zones computed symbol={} tf={} zones={} daily_rows={}",
             symbol, tf, len(zones), len(df))
    return zones
