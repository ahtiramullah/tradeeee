"""Fractal swing-point detection (CLAUDE.md 5.3, 7.2).

A swing high at candle T is a high strictly greater than the highs of the N
candles on each side. Because it needs N *future* candles to confirm, it only
becomes *usable* at candle T+N. We record ``confirmed_at`` = T+N for every swing,
and the rest of the engine must never use a swing before its confirmed_at
(this is the backbone of the no-lookahead guarantee).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import pandas as pd


@dataclass(frozen=True)
class Swing:
    index: int              # positional index of the pivot candle (T)
    timestamp: pd.Timestamp
    price: float
    kind: Literal["high", "low"]
    confirmed_index: int    # positional index at which it becomes usable (T+N)
    confirmed_at: pd.Timestamp


def detect_swings(df: pd.DataFrame, config: dict[str, Any]) -> list[Swing]:
    """Return all fractal swings in ``df`` with confirmation indices.

    A pivot at position i (for N candles each side) requires i-N >= 0 and
    i+N <= len-1, so the earliest and latest N candles can never be pivots.
    """
    n = config["structure"]["swing_fractal_n"]
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    idx = df.index
    length = len(df)
    swings: list[Swing] = []

    for i in range(n, length - n):
        window_h = highs[i - n : i + n + 1]
        window_l = lows[i - n : i + n + 1]
        center_h = highs[i]
        center_l = lows[i]

        # Strictly greater than every other high in the window -> swing high.
        if center_h == window_h.max() and (window_h < center_h).sum() == 2 * n:
            confirmed = i + n
            swings.append(Swing(
                index=i, timestamp=idx[i], price=float(center_h), kind="high",
                confirmed_index=confirmed, confirmed_at=idx[confirmed],
            ))
        # Strictly less than every other low in the window -> swing low.
        if center_l == window_l.min() and (window_l > center_l).sum() == 2 * n:
            confirmed = i + n
            swings.append(Swing(
                index=i, timestamp=idx[i], price=float(center_l), kind="low",
                confirmed_index=confirmed, confirmed_at=idx[confirmed],
            ))

    return swings


def swings_confirmed_by(swings: list[Swing], as_of_index: int) -> list[Swing]:
    """Filter swings to those confirmed at or before ``as_of_index`` (7.3).

    Callers building structure "as of" time T must use this to avoid lookahead.
    """
    return [s for s in swings if s.confirmed_index <= as_of_index]
