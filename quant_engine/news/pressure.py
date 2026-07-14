"""news_pressure — decayed impact score (Master Plan §22.4).

Deterministic and recomputable purely from stored ``news_analysis`` rows +
``now_ms`` (same replay philosophy as the crypto engine: feed the same rows,
get the same score, forever — no hidden state).

Unlike ``quant_engine/whales/pressure.py`` (a hard rolling window, no decay),
this genuinely needs half-life decay — older news should matter less but
never disappear abruptly at a window edge.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from .store import NewsStore

_IMPACT_SIGN = {"BULLISH": 1.0, "BEARISH": -1.0, "NEUTRAL": 0.0}


def compute_news_pressure(
    symbol: str, config: dict[str, Any], store: NewsStore, now_ms: Optional[int] = None,
) -> float:
    """Weighted sum of impact_sign * magnitude_weight * confidence * decay,
    clamped to [-1, 1]. Rows from the future (clock skew) are ignored rather
    than adding negative age, which would inflate their weight above 1.0."""
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    nc = config["news"]
    half_life_h = nc["news_half_life_hours"]
    mag_weight = nc["magnitude_weight"]

    total = 0.0
    for row in store.analysis_for_symbol(symbol):
        age_h = (now_ms - row["analyzed_at_ms"]) / 3_600_000.0
        if age_h < 0:
            continue
        weight = 0.5 ** (age_h / half_life_h)
        sign = _IMPACT_SIGN.get(row["impact"], 0.0)
        mag = mag_weight.get(row["magnitude"], 0.0)
        total += sign * mag * row["confidence"] * weight

    return max(-1.0, min(1.0, total))


def distinct_source_count(symbol: str, store: NewsStore) -> int:
    """How many distinct source_item_ids back this symbol's analyses —
    the news_pressure alert kind requires >= 2 (Master Plan §23)."""
    ids: set[int] = set()
    for row in store.analysis_for_symbol(symbol):
        ids.update(row["source_item_ids"])
    return len(ids)
