"""Market-regime classification (CLAUDE.md 5.4).

Labels: TRENDING_UP, TRENDING_DOWN, RANGING, HIGH_VOL. Inputs are ADX(14), the
ATR percentile over a lookback window, and EMA 20/50/200 alignment. HIGH_VOL
overrides trend/range when the ATR percentile exceeds the configured threshold.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd
import pandas_ta as ta


@dataclass(frozen=True)
class RegimeResult:
    label: str
    adx: float
    atr_percentile: float
    ema_alignment: str


def compute_adx(df: pd.DataFrame, config: dict[str, Any]) -> pd.Series:
    length = config["regime"]["adx_length"]
    adx = ta.adx(df["high"], df["low"], df["close"], length=length)
    return adx[f"ADX_{length}"]


def atr_percentile(atr_series: pd.Series, at: int, lookback: int) -> float:
    """Percentile rank (0-100) of ATR at ``at`` within the trailing lookback.

    Uses only candles <= ``at`` (no lookahead): the window is [at-lookback+1, at].
    """
    lo = max(0, at - lookback + 1)
    window = atr_series.iloc[lo : at + 1].dropna()
    if len(window) < 2:
        return float("nan")
    current = atr_series.iloc[at]
    if pd.isna(current):
        return float("nan")
    rank = (window <= current).sum() / len(window)
    return float(rank * 100.0)


def classify(
    df: pd.DataFrame,
    config: dict[str, Any],
    at: int = -1,
) -> RegimeResult:
    """Classify the regime at position ``at``.

    ``df`` must already contain indicator columns ema_20/50/200 and atr
    (from indicators.compute). ADX is computed here from OHLC.
    """
    rc = config["regime"]
    idx = at if at >= 0 else len(df) + at

    # Prefer a precomputed 'adx' column (indicators.compute) to avoid recomputing
    # ADX over the whole series on every call (O(n^2) in the backtest loop).
    adx_series = df["adx"] if "adx" in df.columns else compute_adx(df, config)
    adx = float(adx_series.iloc[idx]) if not pd.isna(adx_series.iloc[idx]) else float("nan")

    atr_pct = atr_percentile(df["atr"], idx, rc["atr_percentile_lookback"])

    e20 = df["ema_20"].iloc[idx]
    e50 = df["ema_50"].iloc[idx]
    e200 = df["ema_200"].iloc[idx]
    if pd.isna([e20, e50, e200]).any():
        alignment = "undefined"
    elif e20 > e50 > e200:
        alignment = "20>50>200"
    elif e20 < e50 < e200:
        alignment = "20<50<200"
    else:
        alignment = "mixed"

    # HIGH_VOL overrides everything else.
    if not pd.isna(atr_pct) and atr_pct > rc["high_vol_percentile"]:
        label = "HIGH_VOL"
    elif not pd.isna(adx) and adx > rc["adx_trend_threshold"] and alignment == "20>50>200":
        label = "TRENDING_UP"
    elif not pd.isna(adx) and adx > rc["adx_trend_threshold"] and alignment == "20<50<200":
        label = "TRENDING_DOWN"
    else:
        label = "RANGING"

    return RegimeResult(
        label=label,
        adx=adx,
        atr_percentile=atr_pct,
        ema_alignment=alignment,
    )
