"""Trendlines & channel lines for the chart (Phase D7) — chart-only overlays.

Not part of the scoring engine (no effect on confluence/bias) — purely a
visual read, exactly the concepts a trader draws by hand:

  * **Uptrend line** — least-squares fit through recent confirmed swing LOWS.
    Drawn only if the fitted slope is positive (rising floor).
  * **Downtrend line** — least-squares fit through recent confirmed swing
    HIGHS. Drawn only if the fitted slope is negative (falling ceiling).
  * **Channel line** — a line parallel to whichever trendline matches the
    active regime, shifted to just touch the most extreme point on the
    opposite side (highest high for an ascending channel's upper edge,
    lowest low for a descending channel's lower edge).

Every line is anchored to real swing timestamps (never invented levels) and
extended to the current bar, so it reads like a trader's projected trendline.
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from .swings import Swing, detect_swings, swings_confirmed_by


def _fit(points: list[tuple[int, float]]) -> tuple[float, float]:
    """Least-squares slope + intercept through (x, y) points."""
    n = len(points)
    sx = sum(p[0] for p in points)
    sy = sum(p[1] for p in points)
    sxx = sum(p[0] * p[0] for p in points)
    sxy = sum(p[0] * p[1] for p in points)
    denom = n * sxx - sx * sx
    if denom == 0:
        return 0.0, sy / n
    slope = (n * sxy - sx * sy) / denom
    intercept = (sy - slope * sx) / n
    return slope, intercept


def _line_value(slope: float, intercept: float, x: int) -> float:
    return slope * x + intercept


def _fit_trend(points: list[Swing], want_positive: bool) -> Optional[tuple[float, float, int]]:
    """Fit a line through swing points; return (slope, intercept, first_x) or None."""
    slope, intercept = _fit([(s.index, s.price) for s in points])
    if want_positive and slope <= 0:
        return None
    if not want_positive and slope >= 0:
        return None
    return slope, intercept, min(s.index for s in points)


def _segment(
    kind: str, color: str, slope: float, intercept: float,
    x0: int, x1: int, df: pd.DataFrame, dashed: bool = False,
) -> dict[str, Any]:
    def point(x: int) -> dict[str, Any]:
        return {"time": int(df.index[x].timestamp()),
                "value": round(_line_value(slope, intercept, x), 8)}
    return {"kind": kind, "color": color, "dashed": dashed,
            "points": [point(x0), point(x1)]}


def detect_trendlines(
    df: pd.DataFrame, config: dict[str, Any], regime: Optional[str] = None
) -> list[dict[str, Any]]:
    """Chart-ready trendline/channel segments — each a 2-point diagonal.

    ``df`` must be indicator-augmented (for swing detection) and already
    trimmed to the window shown on the chart. ``regime`` (from
    ``regime.classify``) picks which side gets a channel line, if any.
    """
    rc = config.get("research", {})
    lookback = rc.get("trendline_lookback", 80)
    last_idx = len(df) - 1
    if last_idx < 1:
        return []

    swings = swings_confirmed_by(detect_swings(df, config), as_of_index=last_idx)
    window_start = max(0, last_idx - lookback)
    lows = [s for s in swings if s.kind == "low" and s.index >= window_start]
    highs = [s for s in swings if s.kind == "high" and s.index >= window_start]

    lines: list[dict[str, Any]] = []
    up = _fit_trend(lows, want_positive=True) if len(lows) >= 2 else None
    down = _fit_trend(highs, want_positive=False) if len(highs) >= 2 else None

    if up:
        slope, intercept, x0 = up
        lines.append(_segment("uptrend", "#3fb950", slope, intercept, x0, last_idx, df))
    if down:
        slope, intercept, x0 = down
        lines.append(_segment("downtrend", "#f85149", slope, intercept, x0, last_idx, df))

    # Channel: parallel to the trendline matching the active regime, offset to
    # just touch the most extreme point on the opposite side.
    if regime == "TRENDING_UP" and up and highs:
        slope, intercept, x0 = up
        offset = max(h.price - _line_value(slope, intercept, h.index) for h in highs)
        if offset > 0:
            lines.append(_segment("channel_upper", "#3fb950", slope, intercept + offset,
                                  x0, last_idx, df, dashed=True))
    elif regime == "TRENDING_DOWN" and down and lows:
        slope, intercept, x0 = down
        offset = min(l.price - _line_value(slope, intercept, l.index) for l in lows)
        if offset < 0:
            lines.append(_segment("channel_lower", "#f85149", slope, intercept + offset,
                                  x0, last_idx, df, dashed=True))
    return lines
