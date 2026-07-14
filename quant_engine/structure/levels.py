"""Support/resistance zones from clustered swings (CLAUDE.md 5.3).

Swing points within ``zone_width_atr * ATR`` of each other are merged into a
zone. A zone's strength is its touch count. We keep the top-K zones by strength.
Nearest support = strongest/closest zone below price; nearest resistance = above.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

from .swings import Swing


@dataclass(frozen=True)
class Zone:
    center: float
    low: float
    high: float
    touches: int
    kind: str  # "support" | "resistance" (relative to the reference price)


def build_zones(
    swings: list[Swing], atr: float, config: dict[str, Any]
) -> list[Zone]:
    """Cluster swing prices into zones and keep the strongest K.

    ``atr`` is the ATR at the reference candle; it sets the clustering width so
    zone tolerance scales with volatility.
    """
    sc = config["structure"]
    if not swings or atr <= 0 or pd.isna(atr):
        return []

    width = sc["zone_width_atr"] * atr
    # Sort swing prices; greedily merge those within `width` of the cluster mean.
    prices = sorted(s.price for s in swings)
    clusters: list[list[float]] = []
    for p in prices:
        if clusters and abs(p - _mean(clusters[-1])) <= width:
            clusters[-1].append(p)
        else:
            clusters.append([p])

    zones = [
        Zone(
            center=_mean(c),
            low=min(c),
            high=max(c),
            touches=len(c),
            kind="",  # assigned relative to a price in nearest_zones()
        )
        for c in clusters
    ]
    # Keep top-K by strength (touch count), tie-break by tighter zones.
    zones.sort(key=lambda z: (z.touches, -(z.high - z.low)), reverse=True)
    return zones[: sc["max_zones"]]


def nearest_zones(
    zones: list[Zone], price: float
) -> tuple[Optional[Zone], Optional[Zone]]:
    """Return (nearest_support, nearest_resistance) relative to ``price``.

    Support = closest zone whose center is <= price; resistance = closest zone
    whose center is > price. Kinds are tagged on the returned copies.
    """
    below = [z for z in zones if z.center <= price]
    above = [z for z in zones if z.center > price]
    support = max(below, key=lambda z: z.center) if below else None
    resistance = min(above, key=lambda z: z.center) if above else None
    if support is not None:
        support = Zone(support.center, support.low, support.high, support.touches, "support")
    if resistance is not None:
        resistance = Zone(
            resistance.center, resistance.low, resistance.high, resistance.touches,
            "resistance",
        )
    return support, resistance


def position_in_range(
    price: float, support: Optional[Zone], resistance: Optional[Zone]
) -> Optional[float]:
    """(price - support) / (resistance - support), clamped to [0, 1] (5.3)."""
    if support is None or resistance is None:
        return None
    denom = resistance.center - support.center
    if denom <= 0:
        return None
    pos = (price - support.center) / denom
    return float(min(1.0, max(0.0, pos)))


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)
