"""CLI: backtest the confluence strategy and print a report (Phase 4).

Usage:
    python scripts/run_backtest.py --symbol BTCUSDT --timeframe 1h --days 365
    python scripts/run_backtest.py --symbol BTCUSDT --timeframe 1h --walk-forward
"""
from __future__ import annotations

import argparse
import time

from quant_engine import load_config
from quant_engine.backtest.engine import run_backtest, walk_forward
from quant_engine.data.store import Store
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry


def _fmt_pct(x: float) -> str:
    if x == float("inf"):
        return "inf"
    return f"{x * 100:+.2f}%"


def _print_report(title: str, m_costs: dict, m_nocosts: dict) -> None:
    print(f"\n=== {title} ===")
    header = f"{'metric':<18}{'with costs':>14}{'without costs':>16}"
    print(header)
    print("-" * len(header))
    rows = [
        ("trades", m_costs["n_trades"], m_nocosts["n_trades"], False),
        ("total return", m_costs["total_return"], m_nocosts["total_return"], True),
        ("win rate", m_costs["win_rate"], m_nocosts["win_rate"], True),
        ("profit factor", m_costs["profit_factor"], m_nocosts["profit_factor"], False),
        ("max drawdown", m_costs["max_drawdown"], m_nocosts["max_drawdown"], True),
        ("avg return/trade", m_costs["avg_return"], m_nocosts["avg_return"], True),
    ]
    for label, a, b, is_pct in rows:
        av = _fmt_pct(a) if is_pct else (f"{a:.2f}" if isinstance(a, float) else str(a))
        bv = _fmt_pct(b) if is_pct else (f"{b:.2f}" if isinstance(b, float) else str(b))
        print(f"{label:<18}{av:>14}{bv:>16}")
    print(f"{'buy & hold':<18}{_fmt_pct(m_costs['buy_hold_return']):>14}"
          f"{_fmt_pct(m_nocosts['buy_hold_return']):>16}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backtest the confluence strategy")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--timeframe", required=True)
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--walk-forward", action="store_true")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("backtest")
    store = Store(config["data"]["db_path"])
    registry = HealthRegistry(store, config)

    end_ms = int(time.time() * 1000)
    start_ms = end_ms - args.days * 86_400_000
    df = store.load_df(args.symbol, args.timeframe, start=start_ms, end=end_ms)
    if df.empty:
        print(f"no data for {args.symbol}/{args.timeframe}; run fetch_history first")
        registry.record_error("backtest", "no data")
        return 1

    log.info("backtest start symbol={} tf={} rows={}", args.symbol, args.timeframe, len(df))

    try:
        result = run_backtest(df, args.symbol, args.timeframe, config)
    except Exception as exc:  # noqa: BLE001
        log.exception("backtest failed")
        registry.record_error("backtest", str(exc))
        return 1

    m_costs = result.metrics(with_costs=True)
    m_nocosts = result.metrics(with_costs=False)
    _print_report(
        f"{args.symbol} {args.timeframe}  {result.start}  ->  {result.end}",
        m_costs, m_nocosts,
    )

    # Exit-reason breakdown for transparency.
    reasons: dict[str, int] = {}
    for t in result.trades:
        reasons[t.exit_reason] = reasons.get(t.exit_reason, 0) + 1
    if reasons:
        print("\nexit reasons:", ", ".join(f"{k}={v}" for k, v in sorted(reasons.items())))

    if args.walk_forward:
        print("\n=== walk-forward (out-of-sample test windows) ===")
        wins = walk_forward(df, args.symbol, args.timeframe, config)
        if not wins:
            print("(not enough data to form walk-forward windows)")
        hdr = f"{'test window':<26}{'trades':>8}{'return':>12}{'buy&hold':>12}"
        print(hdr)
        print("-" * len(hdr))
        for w in wins:
            m = w.result.metrics(with_costs=True)
            label = f"{w.test_start.date()}..{w.test_end.date()}"
            print(f"{label:<26}{m['n_trades']:>8}{_fmt_pct(m['total_return']):>12}"
                  f"{_fmt_pct(m['buy_hold_return']):>12}")

    registry.record_success("backtest", metrics={
        "last_run": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "n_trades": m_costs["n_trades"],
        "total_return": round(m_costs["total_return"], 4),
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
