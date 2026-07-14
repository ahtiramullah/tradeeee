"""Deterministic "levels story" — the graph knowledge in plain language (Phase C).

Turns the structure context (S/R zones, touches) + recent closes into short,
factual lines: which levels exist, how strong they are, and whether each is
HOLDING / BROKEN / RETESTING right now. Pure function of the data — no LLM —
so the research page's technical card always renders, even fully offline.
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from ..scoring.confluence import StructureContext
from ..snapshot import MarketSnapshot
from .levels import Zone

# Zone-interaction states derived from recent closes.
HOLDING = "HOLDING"
TESTING = "TESTING now"
RETESTED_HELD = "retested & HELD"
BROKEN_UP = "BROKEN ↑ (breakout)"
BROKEN_DOWN = "BROKEN ↓ (breakdown)"


def zone_status(closes: list[float], zone: Zone) -> str:
    """Classify a zone by how recent closes interacted with it."""
    sides = [
        "above" if c > zone.high else ("below" if c < zone.low else "inside")
        for c in closes
    ]
    if "above" in sides and "below" in sides:
        last_above = max(i for i, s in enumerate(sides) if s == "above")
        last_below = max(i for i, s in enumerate(sides) if s == "below")
        return BROKEN_UP if last_above > last_below else BROKEN_DOWN
    if sides[-1] == "inside":
        return TESTING
    if "inside" in sides:
        return RETESTED_HELD
    return HOLDING


def _fmt(x: float) -> str:
    return f"{x:,.2f}" if x < 1000 else f"{x:,.0f}"


def levels_story(
    df: pd.DataFrame,
    ctx: StructureContext,
    snap: MarketSnapshot,
    config: dict[str, Any],
) -> list[str]:
    """Plain-language read of the chart. Deterministic, ordered by importance."""
    lookback = config["research"].get("story_lookback", 30)
    closes = [float(c) for c in df["close"].iloc[-lookback:]]
    price = snap.price
    lines: list[str] = []

    # 1. Each top zone: level, strength, live status, distance from price.
    for zone in sorted(ctx.zones, key=lambda z: abs(z.center - price)):
        side = "support" if zone.center <= price else "resistance"
        dist_pct = abs(price - zone.center) / price * 100
        status = zone_status(closes, zone)
        lines.append(
            f"{side} {_fmt(zone.center)} ({zone.touches} touches) — {status}, "
            f"{dist_pct:.1f}% {'below' if zone.center <= price else 'above'} price"
        )

    # 2. Position in the active range.
    if ctx.position_in_range is not None and ctx.support and ctx.resistance:
        lines.append(
            f"price at {ctx.position_in_range:.0%} of the range "
            f"{_fmt(ctx.support.center)} → {_fmt(ctx.resistance.center)}"
        )

    # 3. Regime + indicator read (from the deterministic snapshot).
    ind = snap.indicators
    lines.append(f"regime {snap.regime} — EMA {ind.ema_alignment}")
    rsi_zone = (
        "overbought" if (ind.rsi_14 or 50) >= 70
        else "oversold" if (ind.rsi_14 or 50) <= 30 else "neutral zone"
    )
    rsi_str = f"{ind.rsi_14:.1f}" if ind.rsi_14 is not None else "n/a"
    lines.append(f"RSI {rsi_str} ({rsi_zone}), MACD {ind.macd_state}, "
                 f"ATR {ind.atr_pct:.1f}% of price" if ind.atr_pct is not None
                 else f"RSI {rsi_str} ({rsi_zone}), MACD {ind.macd_state}")

    # 4. Candlestick pattern, only if one fired at a level (engine rule).
    if ctx.pattern is not None:
        lines.append(f"pattern: {ctx.pattern.name} at {ctx.pattern.location}")

    return lines


# ---------------------------------------------------------------------------
# Chart lines guide — one entry per line drawn on the chart, in plain language
# so the user knows exactly what each line is saying right now. Deterministic;
# no LLM.
# ---------------------------------------------------------------------------
_SUPPORT_STATUS_TEXT = {
    HOLDING: "HOLDING — a floor beneath price; a dip down to here is expected to bounce",
    TESTING: "TESTING — price is IN this zone right now, still deciding (bounce or break)",
    RETESTED_HELD: "HELD — recently retested and held, proving the level's strength",
    BROKEN_DOWN: "BROKEN ↓ — this support has BROKEN; a sign of weakness, may now flip into resistance",
    BROKEN_UP: "RECLAIMED ↑ — price has moved back above it; the level is becoming support again",
}
_RESISTANCE_STATUS_TEXT = {
    HOLDING: "HOLDING — a ceiling above price; reaching it may trigger selling (rejection)",
    TESTING: "TESTING — price is IN this zone right now; waiting for a breakout or rejection",
    RETESTED_HELD: "HELD — recently retested and held, sellers are still in control here",
    BROKEN_UP: "BROKEN ↑ — breakout! buyers in control; this level may now flip into support",
    BROKEN_DOWN: "REJECTED ↓ — price fell back from here; resistance holding strong",
}
_EMA_META = {
    "ema_20": ("EMA 20", "orange", "short-term trend (a few days' mood)"),
    "ema_50": ("EMA 50", "blue", "medium-term trend (weeks' mood)"),
    "ema_200": ("EMA 200", "purple", "long-term trend (the big picture)"),
}
_TRENDLINE_META = {
    "uptrend": ("Upward trendline", "connects rising lows — as long as price closes ABOVE "
                "this line, buyers are in control. A close BELOW it signals the "
                "uptrend may be breaking."),
    "downtrend": ("Downward trendline", "connects falling highs — as long as price closes "
                  "BELOW this line, sellers are in control. A close ABOVE it signals the "
                  "downtrend may be breaking."),
    "channel_upper": ("Channel — upper edge", "the upper parallel line of an uptrend — price "
                      "often reverses (rejects) here; a close above it is a "
                      "strong breakout."),
    "channel_lower": ("Channel — lower edge", "the lower parallel line of a downtrend — price "
                      "often bounces here; a close below it is a "
                      "strong breakdown."),
}

# One clause per status — the compact-row headline (Phase G4). The full `text`
# above stays available for a hover tooltip; the repeated-paragraph problem
# was showing that full sentence on every single row.
_SUPPORT_SHORT = {
    HOLDING: "Bounce likely",
    TESTING: "Decision point now",
    RETESTED_HELD: "Held — bullish",
    BROKEN_DOWN: "Broken — bearish",
    BROKEN_UP: "Reclaimed — bullish",
}
_RESISTANCE_SHORT = {
    HOLDING: "Rejection likely",
    TESTING: "Decision point now",
    RETESTED_HELD: "Held — bearish",
    BROKEN_UP: "Broken — bullish",
    BROKEN_DOWN: "Rejected — bearish",
}
_TRENDLINE_SHORT = {
    "uptrend": "Uptrend intact",
    "downtrend": "Downtrend intact",
    "channel_upper": "Upper bound",
    "channel_lower": "Lower bound",
}

# Printed once above the compact list instead of re-explained on every row.
GUIDE_LEGEND = (
    "HOLDING = level intact · TESTING = price is here right now · "
    "retested & HELD = dipped in and bounced back out · "
    "BROKEN = price has closed through the level"
)


def _zone_guide_entry(zone: Zone, price: float, closes: list[float], scope: str) -> dict[str, Any]:
    is_support = zone.center <= price
    status = zone_status(closes, zone)
    table = _SUPPORT_STATUS_TEXT if is_support else _RESISTANCE_STATUS_TEXT
    short_table = _SUPPORT_SHORT if is_support else _RESISTANCE_SHORT
    dist = abs(price - zone.center) / price * 100
    kind = "support" if is_support else "resistance"
    label = "Major support" if scope == "macro" and is_support else \
             "Major resistance" if scope == "macro" else \
             "Support" if is_support else "Resistance"
    return {
        "kind": kind,
        "scope": scope,
        "color": "#3fb950" if is_support else "#f85149",
        "title": f"{label} {_fmt(zone.center)}",
        "short": short_table[status],
        "text": f"{table[status]}. {dist:.1f}% "
                f"{'below' if is_support else 'above'} price. More touches "
                f"means a more significant level."
                + (" Derived from the full history (as far back as exchange data exists)."
                   if scope == "macro" else ""),
        "status": status,
    }


def chart_guide(
    df: pd.DataFrame,
    ctx: StructureContext,
    config: dict[str, Any],
    trendlines: Optional[list[dict[str, Any]]] = None,
    macro_zones: Optional[list[Zone]] = None,
) -> list[dict[str, str]]:
    """One guide entry per chart line: what it is + what it's doing right now.

    Every entry carries both a ``short`` clause (for a compact one-line row)
    and the original full ``text`` (kept for a hover tooltip) — the repeated-
    paragraph problem was rendering the long form on every single row.
    ``macro_zones`` (Phase G2, all-time levels) get their own entries labelled
    distinctly from the current timeframe's local zones.

    Support/resistance levels are capped to the top 3 most relevant to the
    current price — closest first, ties broken by more touches then a
    HOLDING status — and BROKEN levels are dropped outright (a level price
    has already closed through isn't "current" support/resistance anymore).
    Trend/momentum entries (EMA, trendlines, volume) are unaffected.
    """
    lookback = config["research"].get("story_lookback", 30)
    closes = [float(c) for c in df["close"].iloc[-lookback:]]
    price = closes[-1]
    guide: list[dict[str, str]] = []

    candidates: list[tuple[float, int, int, Zone, str]] = []
    for zone, scope in [(z, "local") for z in ctx.zones] + [(z, "macro") for z in (macro_zones or [])]:
        status = zone_status(closes, zone)
        if status.startswith("BROKEN"):
            continue
        status_rank = 0 if status == HOLDING else 1
        candidates.append((abs(price - zone.center), -zone.touches, status_rank, zone, scope))

    candidates.sort(key=lambda c: (c[0], c[1], c[2]))
    for _, _, _, zone, scope in candidates[:3]:
        guide.append(_zone_guide_entry(zone, price, closes, scope))

    for col, (name, color_name, meaning) in _EMA_META.items():
        if col not in df.columns or pd.isna(df[col].iloc[-1]):
            continue
        val = float(df[col].iloc[-1])
        above = price > val
        guide.append({
            "kind": "ema",
            "scope": "local",
            "color": {"orange": "#e3b341", "blue": "#58a6ff", "purple": "#bc8cff"}[color_name],
            "title": f"{name} ({color_name}) {_fmt(val)}",
            "short": "Bullish bias" if above else "Bearish bias",
            "text": f"{meaning}. Price is {'ABOVE it — bullish tilt' if above else 'BELOW it — bearish tilt'}.",
            "status": "above" if above else "below",
        })

    for t in (trendlines or []):
        name, text = _TRENDLINE_META.get(t["kind"], (t["kind"], ""))
        slope_dir = "sloping up" if t["points"][1]["value"] >= t["points"][0]["value"] else "sloping down"
        guide.append({
            "kind": t["kind"],
            "scope": "local",
            "color": t["color"],
            "title": f"{name} ({slope_dir})",
            "short": _TRENDLINE_SHORT.get(t["kind"], t["kind"]),
            "text": text,
            "status": "channel" if "channel" in t["kind"] else "trend",
        })

    guide.append({
        "kind": "volume",
        "scope": "local",
        "color": "#8b949e",
        "title": "Volume bars (below)",
        "short": "Activity gauge",
        "text": "How much was traded on each candle. A tall bar = high activity — "
                "more conviction behind the move. A move on thin bars is weaker.",
        "status": "",
    })
    return guide
