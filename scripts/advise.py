"""CLI: AI trading advisory for a coin (CLAUDE.md Phase B1).

Usage:
    python scripts/advise.py --symbol SOLUSDT --timeframe 1h
    python scripts/advise.py --symbol BTCUSDT --timeframe 1h --dry-run   # no API call
    python scripts/advise.py --symbol BTCUSDT --timeframe 1h --json

Needs ANTHROPIC_API_KEY (or `ant auth login`) for the live path. --dry-run works
offline and is deterministic.
"""
from __future__ import annotations

import argparse

from quant_engine import load_config
from quant_engine.advisor.analyst import build_advisory
from quant_engine.data.store import Store
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry
from quant_engine.pipeline import latest_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI trading advisory for a coin")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--timeframe", required=True)
    parser.add_argument("--dry-run", action="store_true", help="no API call (deterministic)")
    parser.add_argument("--json", action="store_true", help="emit the report as JSON")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("advisor")
    store = Store(config["data"]["db_path"])
    registry = HealthRegistry(store, config)

    try:
        snap, dq = latest_snapshot(store, args.symbol, args.timeframe, config)
    except Exception as exc:  # noqa: BLE001
        log.exception("snapshot failed")
        registry.record_error("advisor", f"snapshot: {exc}")
        print(f"error: {exc}")
        return 1

    # Optional RAG retrieval (Phase B2) — degrade gracefully if unavailable.
    knowledge = None
    if not args.dry_run:
        try:
            from quant_engine.knowledge.vector_store import retrieve_context
            knowledge = retrieve_context(args.symbol, config)
        except Exception as exc:  # noqa: BLE001
            log.info("knowledge retrieval skipped: {}", exc)

    try:
        report = build_advisory(
            snap, dq, config, knowledge=knowledge, dry_run=args.dry_run
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("advisory failed")
        registry.record_error("advisor", str(exc))
        print(f"error building advisory: {exc}")
        return 1

    print(report.to_json() if args.json else report.render())

    registry.record_success("advisor", metrics={
        "symbol": args.symbol, "timeframe": args.timeframe,
        "conviction": report.conviction_pct, "bias": report.bias,
        "mode": "dry-run" if args.dry_run else report.model,
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
