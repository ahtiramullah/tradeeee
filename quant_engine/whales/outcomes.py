"""Forward-return calibration backfill (Phase F, requirement 8).

For every ``whale_outcomes`` row still missing a return, and whose horizon has
already passed, looks up the close price at ``anomaly_time + horizon`` from
the **existing** candle store and computes the forward return. Reuses
``Store.load_df`` — no new price-data mechanism, this is the project's first
real calibration-tracking table, not an extension of an existing one.
"""
from __future__ import annotations

import time
from typing import Any, Optional

import pandas as pd

from ..data.store import Store
from ..health.logger import get_logger
from .store import WhaleStore

log = get_logger("whales")

_HORIZON_COL = {15: "return_15m", 60: "return_1h", 240: "return_4h"}
_LOOKUP_TIMEFRAME = "15m"   # finest granularity we store; needed to resolve a 15m horizon


def _close_at_or_after(df: pd.DataFrame, target_ms: int) -> Optional[float]:
    """First candle close at/after ``target_ms``, or None if not covered yet."""
    if df.empty:
        return None
    target_ts = pd.Timestamp(target_ms, unit="ms", tz="UTC")
    after = df[df.index >= target_ts]
    if after.empty:
        return None
    return float(after["close"].iloc[0])


def backfill_outcomes(
    store: Store, whale_store: WhaleStore, config: dict[str, Any],
    now_ms: Optional[int] = None,
) -> dict[str, int]:
    """Fill in NULL return_* columns wherever candle data now covers the
    horizon. Returns ``{"checked": n, "updated": n}``."""
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    if _LOOKUP_TIMEFRAME not in config["timeframes"]:
        log.warning(
            "whale outcome backfill needs a {!r} series in config.timeframes; skipping",
            _LOOKUP_TIMEFRAME,
        )
        return {"checked": 0, "updated": 0}

    horizons = config["whales"]["outcomes"]["return_horizons_minutes"]
    pending = whale_store.pending_outcomes()

    by_symbol: dict[str, list[dict[str, Any]]] = {}
    for row in pending:
        by_symbol.setdefault(row["symbol"], []).append(row)

    checked = 0
    updated = 0
    for symbol, rows in by_symbol.items():
        df = store.load_df(symbol, _LOOKUP_TIMEFRAME)
        for row in rows:
            checked += 1
            if df.empty:
                continue  # no candle data for this symbol yet — still "checked"
            updates: dict[str, float] = {}
            for minutes in horizons:
                col = _HORIZON_COL.get(minutes)
                if col is None or row.get(col) is not None:
                    continue  # unknown horizon, or already filled
                target_ms = row["anomaly_time"] + minutes * 60_000
                if target_ms > now_ms:
                    continue  # horizon hasn't passed yet
                close = _close_at_or_after(df, target_ms)
                base_price = row.get("price_at_anomaly")
                if close is None or not base_price:
                    continue  # candle for that time isn't stored/fetched yet
                updates[col] = (close - base_price) / base_price
            if updates:
                whale_store.update_outcome_returns(row["id"], **updates)
                updated += 1
    return {"checked": checked, "updated": updated}
