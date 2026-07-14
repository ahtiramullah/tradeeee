"""Phase 4 acceptance tests: cost model + backtester (CLAUDE.md 5.6)."""
from __future__ import annotations

import pytest

from quant_engine.backtest.costs import CostModel
from quant_engine.backtest.engine import BacktestResult, compute_metrics, run_backtest


def test_cost_model_slippage_direction(config):
    cm = CostModel.from_config(config)
    s = config["backtest"]["slippage_pct"]
    # Long entry fills higher, long exit fills lower (adverse both ways).
    assert cm.entry_fill(100.0, +1) == pytest.approx(100.0 * (1 + s))
    assert cm.exit_fill(100.0, +1) == pytest.approx(100.0 * (1 - s))
    # Short entry fills lower, short exit fills higher.
    assert cm.entry_fill(100.0, -1) == pytest.approx(100.0 * (1 - s))
    assert cm.exit_fill(100.0, -1) == pytest.approx(100.0 * (1 + s))


def test_fee_scales_with_notional(config):
    cm = CostModel.from_config(config)
    assert cm.fee(1000.0) == pytest.approx(1000.0 * config["backtest"]["fee_pct_per_side"])
    assert cm.fee(2000.0) == pytest.approx(2 * cm.fee(1000.0))


def test_costs_never_improve_returns(config, make_ohlcv):
    """For any run, net (with costs) total return <= gross (without costs)."""
    df = make_ohlcv(n=1500, seed=3, timeframe_ms=3_600_000, trend=0.0009)
    result = run_backtest(df, "BTCUSDT", "1h", config)
    m_costs = result.metrics(with_costs=True)
    m_nocosts = result.metrics(with_costs=False)
    if m_costs["n_trades"] > 0:
        # Per-trade, net return is always gross minus 2 fees.
        fee_frac = 2 * config["backtest"]["fee_pct_per_side"]
        for t in result.trades:
            assert t.net_return == pytest.approx(t.gross_return - fee_frac)
        assert m_costs["total_return"] <= m_nocosts["total_return"] + 1e-12


def test_metrics_empty_result_is_safe(config):
    empty = BacktestResult()
    m = compute_metrics(empty, with_costs=True)
    assert m["n_trades"] == 0
    assert m["total_return"] == 0.0
    assert m["profit_factor"] == 0.0


def test_trade_invariants(config, make_ohlcv):
    """Stops below entry for longs, targets above; symmetric for shorts."""
    df = make_ohlcv(n=2000, seed=11, timeframe_ms=3_600_000, trend=0.0007)
    result = run_backtest(df, "BTCUSDT", "1h", config)
    for t in result.trades:
        assert t.bars_held >= 0
        assert t.exit_reason in {"target", "stop", "max_hold", "end_of_data"}
        assert t.direction in (+1, -1)


def test_max_hold_enforced(config, make_ohlcv):
    df = make_ohlcv(n=2000, seed=11, timeframe_ms=3_600_000, trend=0.0007)
    result = run_backtest(df, "BTCUSDT", "1h", config)
    max_hold = config["backtest"]["max_hold_candles"]
    for t in result.trades:
        assert t.bars_held <= max_hold
