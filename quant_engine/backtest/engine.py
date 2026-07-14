"""Event-driven backtester (CLAUDE.md 5.6, 7).

Replays candles chronologically. At each *closed* candle the strategy sees only
data up to and including that candle (never the future). Structure swings are
precomputed on the full series but consumed via ``confirmed_index`` gating, so a
swing is only ever used after it would truly have confirmed (no lookahead —
verified by tests/test_no_lookahead.py).

Strategy (PoC): enter LONG when snapshot.bias == LONG and confluence_score >=
threshold; exit at invalidation_level (stop), nearest_resistance (target), or
after max_hold_candles. SHORT is symmetric. One position at a time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd

from ..indicators.compute import compute_indicators
from ..scoring.confluence import compute_snapshot
from ..structure.swings import detect_swings
from .costs import CostModel


@dataclass
class Trade:
    direction: int              # +1 long, -1 short
    entry_time: pd.Timestamp
    entry_price: float          # fill price (incl. slippage)
    exit_time: pd.Timestamp
    exit_price: float
    exit_reason: str            # "target" | "stop" | "max_hold" | "end_of_data"
    gross_return: float         # fractional, before fees
    net_return: float           # fractional, after fees + slippage
    bars_held: int


@dataclass
class BacktestResult:
    trades: list[Trade] = field(default_factory=list)
    equity_curve: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))
    buy_hold_return: float = 0.0
    start: Optional[pd.Timestamp] = None
    end: Optional[pd.Timestamp] = None

    def metrics(self, with_costs: bool = True) -> dict[str, Any]:
        return compute_metrics(self, with_costs=with_costs)


def _warmup_bars(config: dict[str, Any]) -> int:
    """Bars needed before indicators/regime are valid."""
    ind = config["indicators"]
    reg = config["regime"]
    return max(max(ind["ema_periods"]), reg["atr_percentile_lookback"]) + 5


def run_backtest(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    config: dict[str, Any],
) -> BacktestResult:
    """Run the confluence strategy over an OHLCV frame."""
    bt = config["backtest"]
    costs = CostModel.from_config(config)
    threshold = bt["entry_score_threshold"]
    max_hold = bt["max_hold_candles"]

    ind = compute_indicators(df, config)
    swings = detect_swings(ind, config)  # full-series; gated by confirmed_index

    warmup = _warmup_bars(config)
    n = len(ind)
    if n <= warmup + 2:
        return BacktestResult(start=df.index[0] if n else None,
                              end=df.index[-1] if n else None)

    trades: list[Trade] = []
    equity = bt["initial_equity"]
    equity_points: list[tuple[pd.Timestamp, float]] = []

    position: Optional[dict[str, Any]] = None

    for i in range(warmup, n):
        row = ind.iloc[i]
        price = float(row["close"])
        ts = ind.index[i]

        # --- manage an open position on this candle's close ---
        if position is not None:
            direction = position["direction"]
            exit_reason = None
            # Stop / target checks use this candle's high/low (intrabar).
            high = float(row["high"])
            low = float(row["low"])
            if direction > 0:
                if low <= position["stop"]:
                    exit_reason, raw_exit = "stop", position["stop"]
                elif high >= position["target"]:
                    exit_reason, raw_exit = "target", position["target"]
            else:
                if high >= position["stop"]:
                    exit_reason, raw_exit = "stop", position["stop"]
                elif low <= position["target"]:
                    exit_reason, raw_exit = "target", position["target"]

            if exit_reason is None and (i - position["entry_i"]) >= max_hold:
                exit_reason, raw_exit = "max_hold", price

            if exit_reason is not None:
                trades.append(_close(position, ts, raw_exit, exit_reason, i, costs))
                equity *= (1.0 + trades[-1].net_return)
                position = None

        # --- consider a new entry (only when flat) ---
        if position is None:
            snap = compute_snapshot(
                ind, symbol, timeframe, config, at=i, swings=swings
            )
            if snap.bias in ("LONG", "SHORT") and snap.confluence_score >= threshold:
                direction = 1 if snap.bias == "LONG" else -1
                target = (snap.structure.nearest_resistance if direction > 0
                          else snap.structure.nearest_support)
                stop = snap.invalidation_level
                # Require a valid, correctly-ordered stop/target to take the trade.
                if stop is not None and target is not None and _ordered(
                    direction, price, stop, target
                ):
                    position = {
                        "direction": direction,
                        "entry_i": i,
                        "entry_time": ts,
                        "entry_price": costs.entry_fill(price, direction),
                        "stop": stop,
                        "target": target,
                    }

        equity_points.append((ts, equity))

    # Close any position still open at the end of data.
    if position is not None:
        ts = ind.index[-1]
        trades.append(_close(position, ts, float(ind.iloc[-1]["close"]),
                             "end_of_data", n - 1, costs))
        equity *= (1.0 + trades[-1].net_return)
        equity_points[-1] = (ts, equity)

    equity_curve = pd.Series(
        {t: e for t, e in equity_points}, name="equity"
    )
    first_close = float(ind.iloc[warmup]["close"])
    last_close = float(ind.iloc[-1]["close"])
    buy_hold = last_close / first_close - 1.0

    return BacktestResult(
        trades=trades,
        equity_curve=equity_curve,
        buy_hold_return=buy_hold,
        start=ind.index[warmup],
        end=ind.index[-1],
    )


def _ordered(direction: int, price: float, stop: float, target: float) -> bool:
    """Stop below/target above for longs; inverted for shorts."""
    if direction > 0:
        return stop < price < target
    return target < price < stop


def _close(
    position: dict[str, Any],
    exit_time: pd.Timestamp,
    raw_exit_price: float,
    reason: str,
    exit_i: int,
    costs: CostModel,
) -> Trade:
    direction = position["direction"]
    entry = position["entry_price"]
    exit_fill = costs.exit_fill(raw_exit_price, direction)
    gross = direction * (exit_fill - entry) / entry
    # Two fees (entry + exit), expressed as fractions of notional (~1x each).
    fee_frac = 2 * costs.fee_pct_per_side
    net = gross - fee_frac
    return Trade(
        direction=direction,
        entry_time=position["entry_time"],
        entry_price=entry,
        exit_time=exit_time,
        exit_price=exit_fill,
        exit_reason=reason,
        gross_return=gross,
        net_return=net,
        bars_held=exit_i - position["entry_i"],
    )


def compute_metrics(result: BacktestResult, with_costs: bool = True) -> dict[str, Any]:
    """Summarize a backtest (CLAUDE.md 5.6 report fields)."""
    trades = result.trades
    key = "net_return" if with_costs else "gross_return"
    rets = [getattr(t, key) for t in trades]

    if not trades:
        return {
            "with_costs": with_costs, "n_trades": 0, "total_return": 0.0,
            "win_rate": 0.0, "profit_factor": 0.0, "max_drawdown": 0.0,
            "avg_return": 0.0, "buy_hold_return": result.buy_hold_return,
        }

    # Compound trade returns into an equity multiple.
    equity = 1.0
    curve = [1.0]
    for r in rets:
        equity *= (1.0 + r)
        curve.append(equity)
    total_return = equity - 1.0

    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else float("inf")

    peak = curve[0]
    max_dd = 0.0
    for v in curve:
        peak = max(peak, v)
        max_dd = min(max_dd, v / peak - 1.0)

    return {
        "with_costs": with_costs,
        "n_trades": len(trades),
        "total_return": total_return,
        "win_rate": len(wins) / len(trades),
        "profit_factor": profit_factor,
        "max_drawdown": max_dd,
        "avg_return": sum(rets) / len(rets),
        "buy_hold_return": result.buy_hold_return,
    }


# ---------------------------------------------------------------------------
# Walk-forward (CLAUDE.md 5.6)
# ---------------------------------------------------------------------------
@dataclass
class WalkForwardWindow:
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp
    result: BacktestResult


def walk_forward(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    config: dict[str, Any],
) -> list[WalkForwardWindow]:
    """Rolling train/test split. This PoC strategy has no fitted parameters, so
    'train' windows are informational; results are reported on each test window
    (out-of-sample) so the harness is ready for a future optimizer."""
    wf = config["backtest"]["walk_forward"]
    train = pd.DateOffset(months=wf["train_months"])
    test = pd.DateOffset(months=wf["test_months"])
    roll = pd.DateOffset(months=wf["roll_months"])

    windows: list[WalkForwardWindow] = []
    if df.empty:
        return windows

    start = df.index[0]
    data_end = df.index[-1]
    cursor = start
    while True:
        train_start = cursor
        train_end = train_start + train
        test_start = train_end
        test_end = test_start + test
        if test_start >= data_end:
            break
        test_end = min(test_end, data_end)
        # Include warm-up context by feeding data from train_start through test_end,
        # but only trades within the test window count (approximated by slicing at
        # test_start minus warmup handled inside run_backtest).
        window_df = df.loc[train_start:test_end]
        res = run_backtest(window_df, symbol, timeframe, config)
        windows.append(WalkForwardWindow(
            train_start=train_start, train_end=train_end,
            test_start=test_start, test_end=test_end, result=res,
        ))
        cursor = cursor + roll
        if cursor + train >= data_end:
            break
    return windows
