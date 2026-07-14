"""CLI: keep the watchlist's candles fresh across every webapp timeframe.

Without this, a symbol only gets new candles when a human opens it on
/app or /research (auto-fetch on view) — anything not actively being looked
at quietly goes stale (found during the 2026-07-13 system audit: ETHUSDT was
8 days stale). This script is the missing scheduled refresher.

Reuses research.ensure_klines() — the same gap-aware fetcher the webapp uses
(only pulls the delta since the last stored candle, no wasted re-downloads) —
so it's cheap enough to run often. Cron-friendly: safe to re-run anytime,
never overwrites/duplicates (upsert on symbol/timeframe/open_time).

Usage:
    python scripts/refresh_watchlist.py
    python scripts/refresh_watchlist.py --symbol BTCUSDT

Suggested schedule: every 15 minutes (matches the finest tracked timeframe).
Not installed automatically — add a cron/launchd entry yourself, e.g.:
    */15 * * * * cd /path/to/tradeeee && .venv/bin/python scripts/refresh_watchlist.py >> logs/refresh_watchlist.log 2>&1
"""
from __future__ import annotations

import argparse

from quant_engine import load_config
from quant_engine.data.store import Store
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry
from quant_engine.research import ensure_klines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh watchlist candles across all chart timeframes")
    parser.add_argument("--symbol", help="single symbol (default: all in config.symbols)")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("data")
    store = Store(config["data"]["db_path"])
    registry = HealthRegistry(store, config)

    symbols = [args.symbol] if args.symbol else config["symbols"]
    timeframes = config["webapp"]["chart_timeframes"]

    results = []
    errors = []
    for symbol in symbols:
        for tf in timeframes:
            try:
                written, source = ensure_klines(store, symbol, tf, config)
                total = store.row_count(symbol, tf)
                results.append({
                    "symbol": symbol, "timeframe": tf, "written": written,
                    "source": source, "total_rows": total,
                })
                log.info("refreshed symbol={} tf={} written={} source={} total={}",
                          symbol, tf, written, source, total)
            except Exception as exc:  # noqa: BLE001 - surface, don't swallow
                errors.append(f"{symbol}/{tf}: {exc}")
                log.exception("refresh failed symbol={} tf={}", symbol, tf)

    if errors:
        registry.record_error("data", "; ".join(errors[:5]))
    else:
        registry.record_success("data", metrics={
            "symbols": len(symbols), "timeframes": len(timeframes),
            "rows_total": sum(r["total_rows"] for r in results),
        })

    print(f"\n{'symbol':<10} {'tf':<5} {'written':>8} {'source':<10} {'total':>9}")
    print("-" * 48)
    for r in results:
        print(f"{r['symbol']:<10} {r['timeframe']:<5} {r['written']:>8} "
              f"{r['source']:<10} {r['total_rows']:>9}")
    if errors:
        print(f"\n{len(errors)} error(s):")
        for e in errors:
            print(f"  - {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
