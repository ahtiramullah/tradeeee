"""CLI: standalone whale-detection daemon (Phase F2).

Long-running process — independent of scripts/dashboard.py so either can
crash/restart without affecting the other. Subscribes to one combined Binance
aggTrade WebSocket stream for every watched symbol, records whale-sized
trades, computes rolling buy/sell pressure, and flags volume anomalies vs. a
trailing 7-day baseline. Detection + logging only — no execution logic reads
this data yet.

Run it like any other long-lived service (cron @reboot, launchd, pm2, tmux):

    python scripts/run_whale_detector.py

Reconnects forever with exponential backoff; Ctrl-C to stop.
"""
from __future__ import annotations

import argparse
import asyncio

from quant_engine import load_config
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.whales.ingest import WhaleDetector, watched_symbols


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Standalone whale-detection daemon")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("whales")

    if not config.get("whales", {}).get("enabled", True):
        log.info("whale detection disabled in config.yaml (whales.enabled: false)")
        return 0

    detector = WhaleDetector(config)
    log.info("watching symbols: {}", watched_symbols(config))
    try:
        asyncio.run(detector.run_forever())
    except KeyboardInterrupt:
        log.info("whale detector stopped (Ctrl-C)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
