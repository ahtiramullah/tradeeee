"""End-to-end snapshot pipeline (load -> indicators -> quality -> snapshot).

A thin orchestrator reused by the snapshot CLI, the dashboard, and health checks
so the "how do we build a snapshot" logic lives in exactly one place.
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from .data.quality import DataQuality, assess
from .data.store import Store
from .indicators.compute import compute_indicators
from .scoring.confluence import compute_snapshot
from .snapshot import MarketSnapshot


def latest_snapshot(
    store: Store,
    symbol: str,
    timeframe: str,
    config: dict[str, Any],
    lookback_rows: Optional[int] = None,
) -> tuple[MarketSnapshot, DataQuality]:
    """Compute the latest snapshot for a symbol/timeframe from stored data.

    Returns (snapshot, data_quality). Raises ValueError if there is not enough
    data to compute the required indicators.
    """
    df = store.load_df(symbol, timeframe)
    if lookback_rows is not None and len(df) > lookback_rows:
        df = df.iloc[-lookback_rows:]

    min_rows = max(config["indicators"]["ema_periods"]) + 5
    if len(df) < min_rows:
        raise ValueError(
            f"not enough data for {symbol}/{timeframe}: have {len(df)}, "
            f"need >= {min_rows}"
        )

    dq = assess(df, timeframe, config)
    ind = compute_indicators(df, config)
    snap = compute_snapshot(
        ind, symbol, timeframe, config, at=-1, data_quality=dq.quality
    )
    return snap, dq
