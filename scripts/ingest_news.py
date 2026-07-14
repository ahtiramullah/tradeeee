"""CLI: refresh the coin news knowledge base (CLAUDE.md Phase B2).

Pulls clean, coin-specific TEXT news (no video/audio) into the LanceDB vector
store, deduped by content hash.

Usage:
    python scripts/ingest_news.py                      # all config symbols
    python scripts/ingest_news.py --symbol BTCUSDT
"""
from __future__ import annotations

import argparse

from quant_engine import load_config
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry
from quant_engine.data.store import Store
from quant_engine.knowledge.ingest import ingest_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest coin news into the vector DB")
    parser.add_argument("--symbol", help="single symbol (default: all in config)")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("knowledge")
    registry = HealthRegistry(Store(config["data"]["db_path"]), config)

    symbols = [args.symbol] if args.symbol else None
    try:
        results = ingest_all(config, symbols)
    except Exception as exc:  # noqa: BLE001
        log.exception("ingest failed")
        registry.record_error("knowledge", str(exc))
        print(f"error: {exc}")
        return 1

    print(f"\n{'symbol':<10}{'matched':>9}{'added':>7}{'total':>7}  sources")
    print("-" * 70)
    for r in results:
        srcs = ", ".join(f"{s}:{n}" for s, n in sorted(r.get("by_source", {}).items()))
        print(f"{r['symbol']:<10}{r['matched']:>9}{r['added']:>7}{r['total']:>7}  {srcs}")

    total = sum(r["total"] for r in results)
    registry.record_success("knowledge", metrics={
        "symbols": len(results), "docs_total": total,
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
