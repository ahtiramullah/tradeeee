"""MarketSnapshot — the core data contract (CLAUDE.md section 4).

A snapshot is a deterministic, JSON-serializable summary of one symbol on one
timeframe at one instant. Every other module exists to help populate it.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Structure:
    nearest_support: Optional[float]
    nearest_resistance: Optional[float]
    position_in_range: Optional[float]
    recent_pattern: Optional[str]
    pattern_location: Optional[str]  # "support" | "resistance" | "mid_range" | None


@dataclass(frozen=True)
class Indicators:
    rsi_14: Optional[float]
    macd_state: Optional[str]        # bullish_cross|bearish_cross|bullish|bearish
    ema_alignment: Optional[str]     # e.g. "20>50>200"
    atr_pct: Optional[float]
    bb_position: Optional[float]     # %B, 0..1 (can exceed on breakouts)
    volume_vs_ma20: Optional[float]


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    timeframe: str
    timestamp: str                   # ISO-8601 UTC, e.g. 2026-07-02T10:00:00Z
    price: float
    regime: str                      # TRENDING_UP|TRENDING_DOWN|RANGING|HIGH_VOL
    structure: Structure
    indicators: Indicators
    confluence_score: float          # 0..1
    score_breakdown: dict[str, float]
    invalidation_level: Optional[float]
    bias: str                        # LONG|SHORT|NEUTRAL
    # Extension beyond section 4: data-quality flag (CLAUDE.md 8.5).
    data_quality: str = "ok"         # "ok" | "degraded"

    def to_dict(self) -> dict:
        d = asdict(self)
        # Round floats for stable, readable JSON without hiding real precision.
        return _round_floats(d, ndigits=6)

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=False)

    def validate(self) -> None:
        """Enforce the invariants from CLAUDE.md section 4. Raises ValueError."""
        if not 0.0 <= self.confluence_score <= 1.0:
            raise ValueError(f"confluence_score out of [0,1]: {self.confluence_score}")
        if self.bias not in {"LONG", "SHORT", "NEUTRAL"}:
            raise ValueError(f"invalid bias: {self.bias}")
        if self.regime not in {
            "TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOL",
        }:
            raise ValueError(f"invalid regime: {self.regime}")
        if self.bias != "NEUTRAL" and self.invalidation_level is None:
            raise ValueError("invalidation_level must be set when bias != NEUTRAL")
        bd = self.score_breakdown
        if bd:
            s = sum(bd.values())
            # breakdown components sum to the (pre-penalty) weighted score; allow
            # for the HIGH_VOL penalty scaling the final score down.
            if s < -1e-9 or s > 1.0 + 1e-6:
                raise ValueError(f"score_breakdown out of range: sum={s}")
        if self.data_quality not in {"ok", "degraded"}:
            raise ValueError(f"invalid data_quality: {self.data_quality}")


def _round_floats(obj, ndigits: int):
    if isinstance(obj, float):
        return round(obj, ndigits)
    if isinstance(obj, dict):
        return {k: _round_floats(v, ndigits) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_floats(v, ndigits) for v in obj]
    return obj
