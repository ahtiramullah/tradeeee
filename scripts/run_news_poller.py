"""CLI: standalone news-polling daemon (Master Plan §22.2).

Long-running process — independent of scripts/dashboard.py and
scripts/run_whale_detector.py so any of the three can crash/restart without
affecting the others. Polls Google News RSS per bStock/driver topic on a
timer (config news.poll_minutes), stores raw items. Ingestion only — no LLM
analysis yet (that's a separate stage, see quant_engine/news/analysis.py).

Run it like any other long-lived service (cron @reboot, launchd, pm2, tmux):

    python scripts/run_news_poller.py

Ctrl-C to stop.
"""
from __future__ import annotations

import argparse
import asyncio

from quant_engine import load_config
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.news.ingest import NewsPoller


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Standalone news-polling daemon")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("news")

    poller = NewsPoller(config)
    try:
        asyncio.run(poller.run_forever())
    except KeyboardInterrupt:
        log.info("news poller stopped (Ctrl-C)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
