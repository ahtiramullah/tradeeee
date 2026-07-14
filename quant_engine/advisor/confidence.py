"""Conviction scoring — the "percentage", done honestly (CLAUDE.md Phase B).

conviction_pct blends the *deterministic* confluence score (from the engine) with
the *analyst's* own conviction, weighted per config. It is anchored to the engine
so the number can't be an LLM fabrication.

This is evidence strength, NOT a calibrated probability that the trade wins.
Phase B4 will log advisories vs realized outcomes and compute a Brier score to
either earn trust in this number or recalibrate it. Until then, the caveat below
travels with every report.
"""
from __future__ import annotations

from typing import Any

CAVEAT = (
    "Conviction is evidence strength, NOT a probability the trade wins "
    "(uncalibrated until backtested)."
)


def _clamp01(x: float) -> float:
    return float(min(1.0, max(0.0, x)))


def label_for(pct: int) -> str:
    if pct >= 80:
        return "strong"
    if pct >= 65:
        return "moderate"
    if pct >= 45:
        return "mixed"
    return "weak"


def conviction(
    confluence_score: float, llm_conviction: float, config: dict[str, Any]
) -> tuple[int, str, str]:
    """Return (conviction_pct, label, caveat).

    ``confluence_score`` and ``llm_conviction`` are both in [0, 1].
    """
    cc = config["advisor"]["confidence"]
    w_conf = cc["weight_confluence"]
    w_llm = cc["weight_llm"]
    total = w_conf + w_llm
    if total <= 0:
        raise ValueError("confidence weights must sum to > 0")
    blended = (
        w_conf * _clamp01(confluence_score) + w_llm * _clamp01(llm_conviction)
    ) / total
    pct = round(100 * _clamp01(blended))
    return pct, label_for(pct), CAVEAT
