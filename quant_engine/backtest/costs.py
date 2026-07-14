"""Transaction cost model (CLAUDE.md 5.6).

Fees are charged per side; slippage is applied against the trader on both entry
and exit. Kept separate so the backtester can report results WITH and WITHOUT
costs to make the drag explicit.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CostModel:
    fee_pct_per_side: float
    slippage_pct: float

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "CostModel":
        bt = config["backtest"]
        return cls(
            fee_pct_per_side=bt["fee_pct_per_side"],
            slippage_pct=bt["slippage_pct"],
        )

    def entry_fill(self, price: float, direction: int) -> float:
        """Executed entry price after adverse slippage (buy higher/sell lower)."""
        return price * (1 + self.slippage_pct * direction)

    def exit_fill(self, price: float, direction: int) -> float:
        """Executed exit price after adverse slippage (sell lower/buy higher)."""
        return price * (1 - self.slippage_pct * direction)

    def fee(self, notional: float) -> float:
        """Fee for one side on a given notional."""
        return abs(notional) * self.fee_pct_per_side
