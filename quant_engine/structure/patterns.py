"""Candlestick patterns tagged by location (CLAUDE.md 5.3, section 4 rules).

We detect engulfing, pin bar, and doji on the *last closed* candle. A pattern
contributes to scoring ONLY if it occurs within ``level_proximity_atr * ATR`` of
a support/resistance zone (section 4). We compute the pattern and its location
here; the scoring layer applies the "mid-range contributes zero" rule.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

from .levels import Zone


@dataclass(frozen=True)
class PatternHit:
    name: str                 # e.g. "bullish_engulfing", "pin_bar", "doji"
    direction: str            # "bullish" | "bearish" | "neutral"
    location: str             # "support" | "resistance" | "mid_range"
    label: str                # e.g. "bullish_engulfing_at_support"


def detect_pattern(
    df: pd.DataFrame,
    atr: float,
    support: Optional[Zone],
    resistance: Optional[Zone],
    config: dict[str, Any],
    at: int = -1,
) -> Optional[PatternHit]:
    """Detect the most salient pattern on candle ``at`` and tag its location."""
    sc = config["structure"]
    idx = at if at >= 0 else len(df) + at
    if idx < 1:
        return None

    o = df["open"].iloc[idx]
    h = df["high"].iloc[idx]
    l = df["low"].iloc[idx]
    c = df["close"].iloc[idx]
    po = df["open"].iloc[idx - 1]
    pc = df["close"].iloc[idx - 1]

    body = abs(c - o)
    rng = h - l
    if rng <= 0:
        return None
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l

    name: Optional[str] = None
    direction = "neutral"

    # Doji: tiny body relative to ATR.
    if atr > 0 and body <= sc["doji_body_atr_ratio"] * atr:
        name, direction = "doji", "neutral"

    # Pin bar: one wick >= ratio * body and dominant.
    ratio = sc["pin_bar_wick_body_ratio"]
    if name is None and body > 0:
        if lower_wick >= ratio * body and lower_wick > upper_wick:
            name, direction = "pin_bar", "bullish"
        elif upper_wick >= ratio * body and upper_wick > lower_wick:
            name, direction = "pin_bar", "bearish"

    # Engulfing: current body fully engulfs the previous body, opposite colors.
    if name is None:
        bull_engulf = (c > o) and (pc < po) and (c >= po) and (o <= pc)
        bear_engulf = (c < o) and (pc > po) and (c <= po) and (o >= pc)
        if bull_engulf:
            name, direction = "bullish_engulfing", "bullish"
        elif bear_engulf:
            name, direction = "bearish_engulfing", "bearish"

    if name is None:
        return None

    location = _classify_location(c, atr, support, resistance, config)
    label = f"{name}_at_{location}" if location != "mid_range" else f"{name}_mid_range"
    return PatternHit(name=name, direction=direction, location=location, label=label)


def _classify_location(
    price: float,
    atr: float,
    support: Optional[Zone],
    resistance: Optional[Zone],
    config: dict[str, Any],
) -> str:
    """Return 'support' / 'resistance' / 'mid_range' for the candle's price."""
    prox = config["structure"]["level_proximity_atr"] * atr
    if atr <= 0:
        return "mid_range"
    if support is not None and abs(price - support.center) <= prox:
        return "support"
    if resistance is not None and abs(price - resistance.center) <= prox:
        return "resistance"
    return "mid_range"
