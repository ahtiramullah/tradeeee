"""CLI: pull N days of klines into SQLite (CLAUDE.md Phase 1).

Usage:
    python scripts/fetch_history.py --symbol BTCUSDT --days 365
    python scripts/fetch_history.py --days 365          # all config symbols/tf
"""
from __future__ import annotations

import argparse
import time

from quant_engine import load_config
from quant_engine.data.binance_client import BinanceClient
from quant_engine.data.store import Store
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry


def fetch_symbol_timeframe(
    client: BinanceClient, store: Store, symbol: str, timeframe: str, days: int
) -> dict:
    """Fetch `days` of history for one symbol/timeframe; return metrics dict."""
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - days * 86_400_000
    t0 = time.monotonic()
    rows = client.fetch_klines(symbol, timeframe, start_ms, end_ms)
    latency_ms = (time.monotonic() - t0) * 1000.0
    written = store.upsert_klines(symbol, timeframe, rows)
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "fetched": len(rows),
        "written": written,
        "total_rows": store.row_count(symbol, timeframe),
        "fetch_latency_ms": round(latency_ms, 1),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch Binance klines into SQLite")
    parser.add_argument("--symbol", help="single symbol (default: all in config)")
    parser.add_argument("--timeframe", help="single timeframe (default: all in config)")
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("data")
    store = Store(config["data"]["db_path"])
    registry = HealthRegistry(store, config)

    symbols = [args.symbol] if args.symbol else config["symbols"]
    timeframes = [args.timeframe] if args.timeframe else config["timeframes"]

    results = []
    with BinanceClient(config) as client:
        for symbol in symbols:
            for tf in timeframes:
                try:
                    m = fetch_symbol_timeframe(client, store, symbol, tf, args.days)
                    results.append(m)
                    log.info(
                        "stored symbol={} tf={} written={} total={}",
                        symbol, tf, m["written"], m["total_rows"],
                    )
                except Exception as exc:  # noqa: BLE001 - surface, don't swallow
                    log.exception("fetch failed symbol={} tf={}", symbol, tf)
                    registry.record_error("data", f"{symbol}/{tf}: {exc}")

    # Update data health from the last successful fetch results.
    if results:
        total = sum(r["total_rows"] for r in results)
        registry.record_success(
            "data",
            metrics={
                "symbols": len(symbols),
                "timeframes": len(timeframes),
                "rows_total": total,
                "last_batch": results[-1],
            },
        )

    # Human-readable summary table.
    print(f"\n{'symbol':<10} {'tf':<5} {'fetched':>8} {'written':>8} {'total':>9}")
    print("-" * 44)
    for r in results:
        print(
            f"{r['symbol']:<10} {r['timeframe']:<5} {r['fetched']:>8} "
            f"{r['written']:>8} {r['total_rows']:>9}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
