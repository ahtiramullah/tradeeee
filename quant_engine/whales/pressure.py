"""Whale buy/sell pressure — pure functions, no network, no state (Phase F).

``classify_side`` is the one gotcha worth over-documenting: Binance's aggTrade
``isBuyerMaker`` flag is easy to get backwards.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .store import WhaleEvent

_WINDOW_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400}


def window_seconds(window: str) -> int:
    try:
        return _WINDOW_SECONDS[window]
    except KeyError as exc:
        raise ValueError(f"unsupported whale window: {window!r}") from exc


def classify_side(is_buyer_maker: bool) -> str:
    """Binance aggTrade field ``m`` (isBuyerMaker) -> "buy" | "sell".

    ``isBuyerMaker=True`` means the BUYER posted the resting maker order, so
    the TAKER (the aggressor whose trade prints) was the SELLER -> "sell".
    ``isBuyerMaker=False`` means the SELLER was the maker, so the taker
    bought -> "buy". This is the opposite of what the name suggests at a
    glance — get it backwards and every whale_pressure sign flips.
    """
    return "sell" if is_buyer_maker else "buy"


@dataclass(frozen=True)
class PressureResult:
    window: str
    buy_notional: float
    sell_notional: float
    total_notional: float
    trade_count: int
    pressure: Optional[float]   # (buy-sell)/total; None when total == 0

    def to_dict(self) -> dict:
        return {
            "window": self.window, "buy_notional": self.buy_notional,
            "sell_notional": self.sell_notional, "total_notional": self.total_notional,
            "trade_count": self.trade_count, "pressure": self.pressure,
        }


def compute_pressure(
    events: list[WhaleEvent], now_ms: int, window: str
) -> PressureResult:
    """Buy/sell notional + pressure score over the trailing ``window``.

    ``events`` may span more than the window — only trades within
    ``[now_ms - window_seconds, now_ms]`` are counted.
    """
    secs = window_seconds(window)
    cutoff = now_ms - secs * 1000
    in_window = [e for e in events if cutoff <= e.event_time <= now_ms]

    buy = sum(e.notional_usd for e in in_window if e.side == "buy")
    sell = sum(e.notional_usd for e in in_window if e.side == "sell")
    total = buy + sell
    pressure = (buy - sell) / total if total > 0 else None

    return PressureResult(
        window=window, buy_notional=buy, sell_notional=sell,
        total_notional=total, trade_count=len(in_window), pressure=pressure,
    )
