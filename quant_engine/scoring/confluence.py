"""Confluence scoring and snapshot assembly (CLAUDE.md 5.5, section 4).

This module ties everything together: it builds market structure *as of* a given
candle (using only confirmed swings — no lookahead), computes four normalized
components, applies regime gates, and assembles a MarketSnapshot.

Design notes (kept transparent per CLAUDE.md 10 — nothing here is claimed
profitable):
  * A single *candidate direction* is chosen from trend (EMA alignment / regime),
    falling back to mean-reversion at range extremes when RANGING.
  * confluence_score measures how strongly the four components confirm that
    direction. bias is that direction if the score clears the config threshold
    AND a structural invalidation level exists; otherwise NEUTRAL.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

from ..indicators.compute import ema_alignment, macd_state
from ..regime.classify import RegimeResult, classify
from ..snapshot import Indicators, MarketSnapshot, Structure
from ..structure.levels import (
    Zone,
    build_zones,
    nearest_zones,
    position_in_range,
)
from ..structure.patterns import PatternHit, detect_pattern
from ..structure.swings import detect_swings, swings_confirmed_by


@dataclass
class StructureContext:
    support: Optional[Zone]
    resistance: Optional[Zone]
    position_in_range: Optional[float]
    pattern: Optional[PatternHit]
    zones: list[Zone]


def build_structure_context(
    df: pd.DataFrame,
    config: dict[str, Any],
    at: int = -1,
    swings: Optional[list] = None,
) -> StructureContext:
    """Assemble S/R zones and the current pattern as of candle ``at``.

    Only swings confirmed at or before ``at`` are used (CLAUDE.md 7.2/7.3).

    ``swings`` may be precomputed on the *full* series and passed in: fractal
    detection is a local, non-repainting property, so filtering full-series
    swings by ``confirmed_index <= at`` yields exactly the same usable set as
    re-detecting on ``df[:at+1]`` — but O(1) instead of O(n) per call. This lets
    the backtester avoid O(n^2) work without introducing lookahead.
    """
    idx = at if at >= 0 else len(df) + at
    price = float(df["close"].iloc[idx])
    atr = float(df["atr"].iloc[idx]) if not pd.isna(df["atr"].iloc[idx]) else 0.0

    if swings is None:
        swings = detect_swings(df.iloc[: idx + 1], config)
    usable = swings_confirmed_by(swings, as_of_index=idx)
    zones = build_zones(usable, atr, config)
    support, resistance = nearest_zones(zones, price)
    pos = position_in_range(price, support, resistance)
    pattern = detect_pattern(df, atr, support, resistance, config, at=idx)
    return StructureContext(support, resistance, pos, pattern, zones)


def _clamp01(x: float) -> float:
    return float(min(1.0, max(0.0, x)))


def _candidate_direction(
    regime: RegimeResult, ctx: StructureContext, config: dict[str, Any]
) -> int:
    """+1 long, -1 short, 0 none. Trend-first, mean-reversion fallback."""
    cp = config["scoring"]["component_params"]
    if regime.ema_alignment == "20>50>200":
        return +1
    if regime.ema_alignment == "20<50<200":
        return -1
    # No clear trend: fade range extremes if we have a position estimate.
    if ctx.position_in_range is not None:
        if ctx.position_in_range <= cp["ranging_long_pos"]:
            return +1
        if ctx.position_in_range >= cp["ranging_short_pos"]:
            return -1
    return 0


def _structure_score(
    price: float, atr: float, direction: int, ctx: StructureContext,
    config: dict[str, Any],
) -> float:
    cp = config["scoring"]["component_params"]
    favorable = ctx.support if direction > 0 else ctx.resistance
    if favorable is None or atr <= 0:
        proximity = 0.0
    else:
        dist = abs(price - favorable.center)
        scale = cp["structure_proximity_atr"] * atr
        proximity = _clamp01(1.0 - dist / scale) if scale > 0 else 0.0

    fav_loc = "support" if direction > 0 else "resistance"
    want_dir = "bullish" if direction > 0 else "bearish"
    pattern = 0.0
    if ctx.pattern is not None and ctx.pattern.location == fav_loc:
        if ctx.pattern.direction == want_dir:
            pattern = cp["pattern_full"]
        elif ctx.pattern.direction == "neutral":
            pattern = cp["pattern_neutral"]
    # Pattern mid-range contributes zero (section 4) — handled by location check.

    return _clamp01(
        cp["structure_prox_weight"] * proximity
        + cp["structure_pattern_weight"] * pattern
    )


def _trend_score(
    direction: int, regime: RegimeResult, config: dict[str, Any]
) -> float:
    """Regime + EMA-alignment agreement, with the RANGING gate (5.6)."""
    if regime.label == "RANGING":
        return 0.0  # regime gate: cap trend component at 0 when ranging
    want = "20>50>200" if direction > 0 else "20<50<200"
    align = 0.5 if regime.ema_alignment == want else 0.0
    trending = (
        (direction > 0 and regime.label == "TRENDING_UP")
        or (direction < 0 and regime.label == "TRENDING_DOWN")
    )
    return _clamp01(align + (0.5 if trending else 0.0))


def _momentum_score(
    df: pd.DataFrame, idx: int, direction: int, config: dict[str, Any]
) -> float:
    ic = config["indicators"]
    cp = config["scoring"]["component_params"]
    rsi = df["rsi"].iloc[idx]
    if pd.isna(rsi):
        rsi_component = 0.0
    else:
        lo, hi = (ic["rsi_bull_zone"] if direction > 0 else ic["rsi_bear_zone"])
        if lo <= rsi <= hi:
            rsi_component = 1.0
        else:
            # Linear falloff outside the zone over a 15-point band.
            dist = (lo - rsi) if rsi < lo else (rsi - hi)
            rsi_component = _clamp01(1.0 - dist / 15.0)

    state = macd_state(df, config, at=idx)
    if direction > 0:
        macd_component = 1.0 if state in {"bullish_cross", "bullish"} else 0.0
        if state == "bullish_cross":
            macd_component = 1.0
    else:
        macd_component = 1.0 if state in {"bearish_cross", "bearish"} else 0.0

    return _clamp01(
        cp["momentum_rsi_weight"] * rsi_component
        + cp["momentum_macd_weight"] * macd_component
    )


def _volume_score(df: pd.DataFrame, idx: int, config: dict[str, Any]) -> float:
    cp = config["scoring"]["component_params"]
    ratio = df["volume_vs_ma"].iloc[idx]
    if pd.isna(ratio):
        return 0.0
    lo, hi = cp["volume_min_ratio"], cp["volume_full_ratio"]
    if hi <= lo:
        return 1.0 if ratio >= hi else 0.0
    return _clamp01((ratio - lo) / (hi - lo))


def compute_snapshot(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    config: dict[str, Any],
    at: int = -1,
    data_quality: str = "ok",
    swings: Optional[list] = None,
) -> MarketSnapshot:
    """Assemble a full MarketSnapshot from an indicator-augmented frame.

    ``df`` must already contain indicator columns (indicators.compute). ``at`` is
    the positional index of the candle to snapshot (default: latest). ``swings``
    may be precomputed on the full series (see build_structure_context).
    """
    sc = config["scoring"]
    idx = at if at >= 0 else len(df) + at
    row = df.iloc[idx]
    price = float(row["close"])
    atr = float(row["atr"]) if not pd.isna(row["atr"]) else 0.0

    regime = classify(df, config, at=idx)
    ctx = build_structure_context(df, config, at=idx, swings=swings)
    direction = _candidate_direction(regime, ctx, config)

    # Component scores (each 0..1).
    s_structure = _structure_score(price, atr, direction, ctx, config) if direction else 0.0
    s_trend = _trend_score(direction, regime, config) if direction else 0.0
    s_momentum = _momentum_score(df, idx, direction, config) if direction else 0.0
    s_volume = _volume_score(df, idx, config) if direction else 0.0

    w = sc["weights"]
    breakdown = {
        "structure": round(w["structure"] * s_structure, 6),
        "trend": round(w["trend"] * s_trend, 6),
        "momentum": round(w["momentum"] * s_momentum, 6),
        "volume": round(w["volume"] * s_volume, 6),
    }
    score = sum(breakdown.values())

    # HIGH_VOL penalty scales the final score (5.6).
    if regime.label == "HIGH_VOL":
        score *= sc["high_vol_penalty"]
    score = _clamp01(score)

    # Determine bias + invalidation. bias requires a structural invalidation
    # level to exist (section 4: never null when bias != NEUTRAL).
    bias = "NEUTRAL"
    invalidation: Optional[float] = None
    if direction > 0 and score >= sc["bias_long_threshold"] and ctx.support is not None:
        bias, invalidation = "LONG", ctx.support.low
    elif direction < 0 and score >= sc["bias_short_threshold"] and ctx.resistance is not None:
        bias, invalidation = "SHORT", ctx.resistance.high

    structure = Structure(
        nearest_support=ctx.support.center if ctx.support else None,
        nearest_resistance=ctx.resistance.center if ctx.resistance else None,
        position_in_range=ctx.position_in_range,
        recent_pattern=ctx.pattern.label if ctx.pattern else None,
        pattern_location=ctx.pattern.location if ctx.pattern else None,
    )
    indicators = Indicators(
        rsi_14=_f(row["rsi"]),
        macd_state=macd_state(df, config, at=idx),
        ema_alignment=ema_alignment(df, config, at=idx),
        atr_pct=_f(row["atr_pct"]),
        bb_position=_f(row["bb_pos"]),
        volume_vs_ma20=_f(row["volume_vs_ma"]),
    )

    ts = df.index[idx]
    snapshot = MarketSnapshot(
        symbol=symbol,
        timeframe=timeframe,
        timestamp=pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ"),
        price=price,
        regime=regime.label,
        structure=structure,
        indicators=indicators,
        confluence_score=round(score, 6),
        score_breakdown=breakdown,
        invalidation_level=invalidation,
        bias=bias,
        data_quality=data_quality,
    )
    snapshot.validate()
    return snapshot


def _f(x) -> Optional[float]:
    return None if pd.isna(x) else float(x)
