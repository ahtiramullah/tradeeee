"""Data-quality gates (CLAUDE.md 8.5).

Detect missing candles (gaps) over a loaded window and derive a coarse quality
label. A gap ratio above the configured threshold marks data DEGRADED; snapshots
built from DEGRADED or STALE data must carry data_quality="degraded" so
downstream consumers never silently trust bad input.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import pandas as pd

from .binance_client import interval_ms


@dataclass(frozen=True)
class DataQuality:
    quality: str          # "ok" | "degraded"
    is_stale: bool
    gap_count: int
    missing_candles: int
    gap_ratio: float
    newest_age_s: float
    gaps: list[tuple[pd.Timestamp, pd.Timestamp]]


def assess(
    df: pd.DataFrame, timeframe: str, config: dict[str, Any]
) -> DataQuality:
    """Assess gaps and staleness for a loaded OHLCV frame."""
    step_ms = interval_ms(timeframe)
    step = pd.Timedelta(milliseconds=step_ms)

    gaps: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    missing = 0
    if len(df) >= 2:
        deltas = df.index.to_series().diff().dropna()
        for ts, delta in deltas.items():
            n_missing = int(round(delta / step)) - 1
            if n_missing > 0:
                missing += n_missing
                prev = ts - delta
                gaps.append((prev, ts))

    expected = len(df) + missing
    gap_ratio = (missing / expected) if expected > 0 else 0.0

    # Staleness: newest candle should be younger than stale_multiplier * timeframe.
    stale_mult = config["observability"]["stale_multiplier"]
    if len(df) == 0:
        newest_age_s = float("inf")
        is_stale = True
    else:
        newest_close = df.index[-1] + step  # candle closes one step after its open
        newest_age_s = time.time() - newest_close.timestamp()
        is_stale = newest_age_s > stale_mult * (step_ms / 1000.0)

    degraded = gap_ratio > config["data"]["gap_warn_ratio"] or is_stale
    return DataQuality(
        quality="degraded" if degraded else "ok",
        is_stale=is_stale,
        gap_count=len(gaps),
        missing_candles=missing,
        gap_ratio=gap_ratio,
        newest_age_s=newest_age_s,
        gaps=gaps,
    )
