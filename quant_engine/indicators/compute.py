"""Indicator computation (CLAUDE.md 5.2).

All parameters come from config. Functions append columns to the input frame and
return it. Every indicator here is *non-repainting*: the value at candle T never
changes when candles after T arrive (CLAUDE.md section 7, rule 5).
"""
from __future__ import annotations

from typing import Any

import pandas as pd
import pandas_ta as ta

from ..health.logger import get_logger

log = get_logger("indicators")

# Canonical output column names produced by this module.
COL_RSI = "rsi"
COL_MACD = "macd"
COL_MACD_SIGNAL = "macd_signal"
COL_MACD_HIST = "macd_hist"
COL_ATR = "atr"
COL_ATR_PCT = "atr_pct"
COL_BB_LOWER = "bb_lower"
COL_BB_MID = "bb_mid"
COL_BB_UPPER = "bb_upper"
COL_BB_POS = "bb_pos"
COL_VOL_MA = "volume_ma"
COL_VOL_RATIO = "volume_vs_ma"
COL_ADX = "adx"


def compute_indicators(df: pd.DataFrame, config: dict[str, Any]) -> pd.DataFrame:
    """Return a copy of ``df`` with indicator columns appended.

    Input df must have open/high/low/close/volume and a DatetimeIndex.
    """
    ic = config["indicators"]
    out = df.copy()

    close, high, low, vol = out["close"], out["high"], out["low"], out["volume"]

    # RSI
    out[COL_RSI] = ta.rsi(close, length=ic["rsi_length"])

    # MACD
    macd = ta.macd(
        close, fast=ic["macd_fast"], slow=ic["macd_slow"], signal=ic["macd_signal"]
    )
    f, s, sig = ic["macd_fast"], ic["macd_slow"], ic["macd_signal"]
    out[COL_MACD] = macd[f"MACD_{f}_{s}_{sig}"]
    out[COL_MACD_HIST] = macd[f"MACDh_{f}_{s}_{sig}"]
    out[COL_MACD_SIGNAL] = macd[f"MACDs_{f}_{s}_{sig}"]

    # EMAs (one column per configured period, e.g. ema_20)
    for period in ic["ema_periods"]:
        out[f"ema_{period}"] = ta.ema(close, length=period)

    # Bollinger Bands
    length, std = ic["bbands_length"], float(ic["bbands_std"])
    bb = ta.bbands(close, length=length, std=std)
    out[COL_BB_LOWER] = bb[f"BBL_{length}_{std}_{std}"]
    out[COL_BB_MID] = bb[f"BBM_{length}_{std}_{std}"]
    out[COL_BB_UPPER] = bb[f"BBU_{length}_{std}_{std}"]
    out[COL_BB_POS] = bb[f"BBP_{length}_{std}_{std}"]  # %B in 0..1 range

    # ATR + ATR%
    out[COL_ATR] = ta.atr(high, low, close, length=ic["atr_length"])
    out[COL_ATR_PCT] = out[COL_ATR] / close * 100.0

    # ADX (used by the regime layer). Wilder-smoothed and causal, so computing
    # it once here is non-repainting and lets the backtester avoid O(n^2) work.
    adx_len = config["regime"]["adx_length"]
    adx = ta.adx(high, low, close, length=adx_len)
    out[COL_ADX] = adx[f"ADX_{adx_len}"]

    # Volume MA + ratio
    out[COL_VOL_MA] = ta.sma(vol, length=ic["volume_ma_length"])
    out[COL_VOL_RATIO] = vol / out[COL_VOL_MA]

    return out


def macd_state(df: pd.DataFrame, config: dict[str, Any], at: int = -1) -> str:
    """Classify MACD at position ``at`` (CLAUDE.md 5.2).

    Returns one of: bullish_cross, bearish_cross, bullish, bearish. A "cross"
    means the MACD/signal lines crossed within the last ``macd_cross_lookback``
    candles (inclusive of the current one).
    """
    lookback = config["indicators"]["macd_cross_lookback"]
    macd = df[COL_MACD]
    signal = df[COL_MACD_SIGNAL]
    n = len(df)
    idx = at if at >= 0 else n + at

    diff = (macd - signal)
    cur_above = bool(diff.iloc[idx] > 0)

    # Look back up to `lookback` candles for a sign change in (macd - signal).
    start = max(1, idx - lookback + 1)
    crossed = False
    for j in range(start, idx + 1):
        prev, now = diff.iloc[j - 1], diff.iloc[j]
        if pd.isna(prev) or pd.isna(now):
            continue
        if (prev <= 0 < now) or (prev >= 0 > now):
            crossed = True
            break

    if crossed:
        return "bullish_cross" if cur_above else "bearish_cross"
    return "bullish" if cur_above else "bearish"


def ema_alignment(df: pd.DataFrame, config: dict[str, Any], at: int = -1) -> str:
    """Return an ordering string like ``20>50>200`` for the configured EMAs."""
    periods = sorted(config["indicators"]["ema_periods"])
    idx = at if at >= 0 else len(df) + at
    vals = [(p, df[f"ema_{p}"].iloc[idx]) for p in periods]
    if any(pd.isna(v) for _, v in vals):
        return "undefined"
    ordered = sorted(vals, key=lambda kv: kv[1], reverse=True)
    return ">".join(str(p) for p, _ in ordered)
