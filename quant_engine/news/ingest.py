"""Timer-based news polling daemon (Master Plan §22.2, §22.3, §23).

Mirrors ``quant_engine/whales/ingest.py::WhaleDetector``'s shape (ctor wiring,
``run_forever``, heartbeat via the shared ``HealthRegistry``) but polls on a
timer instead of holding a WebSocket open — there's no live push feed for
RSS, so the daemon just wakes up every ``news.poll_minutes``.

One process does all three news-track jobs (ingest, analyze, stock alerts) —
same single-daemon-does-detection-and-alerting philosophy already used by
``WhaleDetector``, rather than three separate processes to operate.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

from common.alerts import AlertStore

from ..data.store import Store
from ..health.logger import get_logger
from ..health.registry import HealthRegistry
from .alerts import run_stock_alert_checks
from .analysis import run_analysis_cycle
from .rss import fetch_all
from .store import NewsStore
from .universe import EntityMap, load_entity_map

log = get_logger("news")


class NewsPoller:
    """Owns the poll loop, the analysis cycle, and stock alert checks."""

    def __init__(
        self, config: dict[str, Any],
        store: Optional[Store] = None,
        news_store: Optional[NewsStore] = None,
        alert_store: Optional[AlertStore] = None,
        entity_map: Optional[EntityMap] = None,
    ):
        self.config = config
        self.entity_map = entity_map or load_entity_map()
        self.store = store or Store(config["data"]["db_path"])
        self.news_store = news_store or NewsStore(config["data"]["db_path"])
        self.alert_store = alert_store or AlertStore(config["data"]["db_path"])
        self.registry = HealthRegistry(self.store, config)
        self.polls = 0
        self.items_seen = 0
        self._last_analysis_ms: float = 0.0

    def poll_once(self) -> dict[str, Any]:
        """One fetch+store cycle — sync, safe to call directly (tests, CLI)."""
        items = fetch_all(self.entity_map, self.config)
        fetched = len(items)
        written = self.news_store.insert_items(items)
        self.polls += 1
        self.items_seen += written
        dedup_ratio = round(1.0 - (written / fetched), 3) if fetched else 0.0
        metrics = {
            "fetched": fetched, "written": written, "dedup_ratio": dedup_ratio,
            "polls": self.polls, "items_seen_total": self.items_seen,
        }
        log.info("news poll fetched={} written={} dedup_ratio={}", fetched, written, dedup_ratio)
        self.registry.record_success("news_ingestion", metrics=metrics)
        return metrics

    def analysis_cycle_once(self) -> dict[str, Any]:
        """Triage+analyze whatever's pending, then check the 3 stock alert
        kinds for every tracked symbol — sync, safe to call directly."""
        result = run_analysis_cycle(self.config, self.news_store, self.registry)
        fired = run_stock_alert_checks(
            self.entity_map.symbols, self.config, self.news_store, self.alert_store,
        )
        log.info("stock alerts fired: {}", fired)
        return {**result, "alerts_fired": fired}

    async def run_forever(self) -> None:
        poll_interval_s = self.config["news"]["poll_minutes"] * 60
        analysis_interval_s = self.config["news"]["analysis_interval_minutes"] * 60
        log.info(
            "news poller starting: symbols={} drivers={} poll_interval={}s analysis_interval={}s",
            self.entity_map.symbols, list(self.entity_map.drivers),
            poll_interval_s, analysis_interval_s,
        )
        while True:
            try:
                await asyncio.to_thread(self.poll_once)
            except Exception as exc:  # noqa: BLE001 - one bad poll must not kill the daemon
                log.warning("news poll failed: {}", exc)
                self.registry.record_degraded("news_ingestion", f"poll failed: {exc}")

            if time.monotonic() - self._last_analysis_ms >= analysis_interval_s:
                self._last_analysis_ms = time.monotonic()
                try:
                    await asyncio.to_thread(self.analysis_cycle_once)
                except Exception as exc:  # noqa: BLE001 - one bad cycle must not kill the daemon
                    log.warning("news analysis cycle failed: {}", exc)
                    self.registry.record_degraded("news_analysis", f"cycle failed: {exc}")

            await asyncio.sleep(poll_interval_s)
