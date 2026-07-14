"""Live whale-trade detection — Binance aggTrade WebSocket listener (Phase F2).

Standalone daemon (``scripts/run_whale_detector.py`` runs ``WhaleDetector``).
One combined-stream connection for every watched symbol; reconnects with
exponential backoff on any disconnect — a daemon never gives up permanently.
This is new: there is no existing server-side WS connection to extend (only
the browser's chart makes its own, unrelated, client-side connection).
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

import websockets

from common.alerts import Alert, AlertStore, route

from ..data.store import Store
from ..health.logger import get_logger
from ..health.registry import HealthRegistry
from .anomaly import detect_anomaly
from .pressure import classify_side
from .store import WhaleEvent, WhaleStore

log = get_logger("whales")


def watched_symbols(config: dict[str, Any]) -> list[str]:
    """``whales.symbols`` if set, else fall back to the top-level watchlist."""
    return config["whales"].get("symbols") or config["symbols"]


def threshold_for(symbol: str, config: dict[str, Any]) -> float:
    """Per-symbol notional threshold: overrides > majors > default."""
    wc = config["whales"]["notional_threshold_usd"]
    if symbol in (wc.get("overrides") or {}):
        return float(wc["overrides"][symbol])
    if symbol in (wc.get("majors_list") or []):
        return float(wc["majors"])
    return float(wc["default"])


def stream_url(symbols: list[str], config: dict[str, Any]) -> str:
    base = config["whales"]["websocket"]["base_url"]
    streams = "/".join(f"{s.lower()}@aggTrade" for s in symbols)
    return f"{base}/stream?streams={streams}"


def parse_agg_trade(payload: dict[str, Any]) -> Optional[WhaleEvent]:
    """One combined-stream message -> WhaleEvent, or None if not an aggTrade.

    Binance aggTrade fields: p=price, q=quantity, T=trade time (ms), a=agg
    trade id, m=isBuyerMaker (see pressure.classify_side for the semantics).
    """
    data = payload.get("data")
    if not data or data.get("e") != "aggTrade":
        return None
    price = float(data["p"])
    qty = float(data["q"])
    return WhaleEvent(
        symbol=data["s"],
        event_time=int(data["T"]),
        side=classify_side(is_buyer_maker=bool(data["m"])),
        price=price,
        quantity=qty,
        notional_usd=price * qty,
        agg_trade_id=int(data["a"]),
    )


class WhaleDetector:
    """Owns the WS connection lifecycle and per-trade detection logic."""

    def __init__(
        self, config: dict[str, Any],
        store: Optional[Store] = None,
        whale_store: Optional[WhaleStore] = None,
    ):
        self.config = config
        self.symbols = watched_symbols(config)
        self.store = store or Store(config["data"]["db_path"])
        self.whale_store = whale_store or WhaleStore(config["data"]["db_path"])
        self.alert_store = AlertStore(config["data"]["db_path"])
        self.registry = HealthRegistry(self.store, config)
        self.reconnects = 0
        self.events_seen = 0
        self.anomalies_seen = 0

    # -- per-trade detection (sync — pure logic + a handful of small DB writes) --
    def handle_trade(self, event: WhaleEvent) -> None:
        threshold = threshold_for(event.symbol, self.config)
        if event.notional_usd < threshold:
            return
        written = self.whale_store.insert_events([event])
        if written == 0:
            return  # duplicate delivery (e.g. right at a reconnect boundary)
        self.events_seen += 1
        log.info("whale trade symbol={} side={} notional={:.0f}",
                 event.symbol, event.side, event.notional_usd)

        instant_multiplier = self.config["whales"].get("alerts", {}).get("instant_multiplier")
        if instant_multiplier and event.notional_usd >= threshold * instant_multiplier:
            route(
                Alert(
                    channel="CRYPTO", symbol=event.symbol, kind="whale_instant",
                    title=f"{event.symbol} whale {event.side} · ${event.notional_usd:,.0f}",
                    message=f"single trade {event.quantity:.4f} @ {event.price:,.2f} "
                            f"({event.side}, {instant_multiplier:.1f}x the {threshold:,.0f} threshold)",
                    payload={"side": event.side, "price": event.price,
                             "quantity": event.quantity, "notional_usd": event.notional_usd},
                ),
                self.config, self.alert_store,
            )

        for window in self.config["whales"]["windows"]:
            result = detect_anomaly(
                self.whale_store, event.symbol, window, self.config,
                now_ms=event.event_time,
            )
            if result.is_anomaly:
                self.anomalies_seen += 1
                self.whale_store.insert_outcome(
                    event.symbol, event.event_time, window,
                    whale_pressure=result.pressure, price_at_anomaly=event.price,
                )
                log.warning(
                    "whale anomaly symbol={} window={} notional={:.0f} "
                    "baseline={:.0f} pressure={}",
                    event.symbol, window, result.current_notional,
                    result.baseline_mean or 0.0, result.pressure,
                )

    def _on_message(self, raw: str | bytes) -> None:
        try:
            payload = json.loads(raw)
            event = parse_agg_trade(payload)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            log.warning("whale WS message parse failed: {}", exc)
            return
        if event is not None:
            self.handle_trade(event)

    # -- liveness heartbeat, reused HealthRegistry (no new mechanism) -----------
    async def _heartbeat_loop(self) -> None:
        interval = self.config["whales"]["websocket"]["heartbeat_interval_s"]
        while True:
            await asyncio.sleep(interval)
            self.registry.record_success("whales", metrics={
                "symbols": self.symbols, "reconnects": self.reconnects,
                "events_seen": self.events_seen, "anomalies_seen": self.anomalies_seen,
            })

    # -- connection lifecycle: reconnect forever with exponential backoff -------
    async def run_forever(self) -> None:
        wc = self.config["whales"]["websocket"]
        backoff = wc["reconnect_initial_backoff_s"]
        url = stream_url(self.symbols, self.config)
        log.info("whale detector starting: symbols={} url={}", self.symbols, url)

        heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        try:
            while True:
                try:
                    async with websockets.connect(
                        url, ping_interval=20, ping_timeout=20
                    ) as ws:
                        log.info("whale WS connected")
                        backoff = wc["reconnect_initial_backoff_s"]  # reset on success
                        async for raw in ws:
                            self._on_message(raw)
                except (websockets.exceptions.WebSocketException, OSError) as exc:
                    self.reconnects += 1
                    log.warning(
                        "whale WS disconnected ({}); reconnecting in {:.1f}s",
                        exc, backoff,
                    )
                    self.registry.record_degraded(
                        "whales", f"reconnecting after disconnect: {exc}",
                        metrics={"reconnects": self.reconnects},
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(
                        backoff * wc["reconnect_backoff_multiplier"],
                        wc["reconnect_max_backoff_s"],
                    )
        finally:
            heartbeat_task.cancel()
