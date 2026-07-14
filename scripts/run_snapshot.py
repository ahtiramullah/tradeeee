"""CLI: print the latest MarketSnapshot for a symbol/timeframe (Phase 3).

Usage:
    python scripts/run_snapshot.py --symbol BTCUSDT --timeframe 1h
"""
from __future__ import annotations

import argparse

from quant_engine import load_config
from quant_engine.data.store import Store
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry
from quant_engine.pipeline import latest_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print latest MarketSnapshot")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--timeframe", required=True)
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("scoring")
    store = Store(config["data"]["db_path"])
    registry = HealthRegistry(store, config)

    try:
        snap, dq = latest_snapshot(store, args.symbol, args.timeframe, config)
    except Exception as exc:  # noqa: BLE001
        log.exception("snapshot failed")
        registry.record_error("scoring", str(exc))
        return 1

    print(snap.to_json())

    if dq.quality == "degraded":
        registry.record_degraded(
            "scoring",
            reason=f"data degraded (stale={dq.is_stale}, gap_ratio={dq.gap_ratio:.4f})",
            metrics={"latest_score": snap.confluence_score, "bias": snap.bias},
        )
    else:
        registry.record_success(
            "scoring",
            metrics={"latest_score": snap.confluence_score, "bias": snap.bias,
                     "regime": snap.regime},
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
