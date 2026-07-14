"""CLI: backfill whale-anomaly forward returns (Phase F, requirement 8).

Meant to run periodically via cron (e.g. every 15-30 min) — reuses the
existing candle store (``Store.load_df``), no new price-data source needed.

Usage:
    python scripts/backfill_whale_outcomes.py
"""
from __future__ import annotations

import argparse

from quant_engine import load_config
from quant_engine.data.store import Store
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry
from quant_engine.whales.outcomes import backfill_outcomes
from quant_engine.whales.store import WhaleStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill whale-anomaly forward returns")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("whales")
    store = Store(config["data"]["db_path"])
    whale_store = WhaleStore(config["data"]["db_path"])
    registry = HealthRegistry(store, config)

    try:
        result = backfill_outcomes(store, whale_store, config)
    except Exception as exc:  # noqa: BLE001
        log.exception("whale outcome backfill failed")
        registry.record_error("whale_backfill", str(exc))
        print(f"error: {exc}")
        return 1

    print(f"checked {result['checked']} pending outcome(s), updated {result['updated']}")
    log.info("whale outcome backfill: checked={} updated={}",
             result["checked"], result["updated"])
    registry.record_success("whale_backfill", metrics=result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
