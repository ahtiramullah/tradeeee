"""Phase F2: WS message parsing, thresholds, and per-trade detection (hermetic)."""
from __future__ import annotations

import copy

import pytest

from quant_engine.data.store import Store
from quant_engine.whales.ingest import (
    WhaleDetector, parse_agg_trade, stream_url, threshold_for, watched_symbols,
)
from quant_engine.whales.store import WhaleStore

# A real captured combined-stream aggTrade envelope (Binance, BTCUSDT).
REAL_MESSAGE = {
    "stream": "btcusdt@aggTrade",
    "data": {
        "e": "aggTrade", "E": 1783611930191, "s": "BTCUSDT", "a": 4010449376,
        "p": "62972.36000000", "q": "0.00044000", "f": 6492921066,
        "l": 6492921066, "T": 1783611930191, "m": False, "M": True,
    },
}


def test_parse_agg_trade_real_message_shape():
    event = parse_agg_trade(REAL_MESSAGE)
    assert event.symbol == "BTCUSDT"
    assert event.event_time == 1783611930191
    assert event.agg_trade_id == 4010449376
    assert event.side == "buy"   # m=False -> taker bought
    assert event.price == pytest.approx(62972.36)
    assert event.quantity == pytest.approx(0.00044)
    assert event.notional_usd == pytest.approx(62972.36 * 0.00044)


def test_parse_agg_trade_ignores_non_aggtrade_payload():
    assert parse_agg_trade({"data": {"e": "trade"}}) is None
    assert parse_agg_trade({}) is None


def test_watched_symbols_falls_back_to_top_level(config):
    assert watched_symbols(config) == config["symbols"]


def test_watched_symbols_override(config):
    cfg = copy.deepcopy(config)
    cfg["whales"]["symbols"] = ["SOLUSDT"]
    assert watched_symbols(cfg) == ["SOLUSDT"]


def test_threshold_majors_vs_default(config):
    assert threshold_for("BTCUSDT", config) == config["whales"]["notional_threshold_usd"]["majors"]
    assert threshold_for("SOMEALTUSDT", config) == config["whales"]["notional_threshold_usd"]["default"]


def test_threshold_override_wins_over_majors(config):
    cfg = copy.deepcopy(config)
    cfg["whales"]["notional_threshold_usd"]["overrides"] = {"BTCUSDT": 999.0}
    assert threshold_for("BTCUSDT", cfg) == 999.0


def test_stream_url_combines_symbols(config):
    url = stream_url(["BTCUSDT", "ETHUSDT"], config)
    assert url.startswith("wss://stream.binance.com:9443/stream?streams=")
    assert "btcusdt@aggtrade" in url.lower()
    assert "ethusdt@aggtrade" in url.lower()


# -- WhaleDetector.handle_trade (hermetic, real tmp sqlite, no network) -------
def _event(agg_id, notional, side="buy", event_time=1_800_000_000_000, symbol="BTCUSDT"):
    from quant_engine.whales.store import WhaleEvent
    return WhaleEvent(symbol=symbol, event_time=event_time, side=side,
                      price=60000.0, quantity=notional / 60000.0,
                      notional_usd=notional, agg_trade_id=agg_id)


@pytest.fixture
def detector(config, tmp_path):
    store = Store(tmp_path / "engine.sqlite")
    whale_store = WhaleStore(tmp_path / "engine.sqlite")
    return WhaleDetector(config, store=store, whale_store=whale_store)


def test_handle_trade_below_threshold_ignored(detector):
    detector.handle_trade(_event(1, notional=1000.0))  # well below any threshold
    assert detector.events_seen == 0
    assert detector.whale_store.recent_events("BTCUSDT", limit=10) == []


def test_handle_trade_above_threshold_recorded(detector):
    threshold = threshold_for("BTCUSDT", detector.config)
    detector.handle_trade(_event(1, notional=threshold + 1))
    assert detector.events_seen == 1
    assert len(detector.whale_store.recent_events("BTCUSDT", limit=10)) == 1


def test_handle_trade_duplicate_agg_id_not_double_counted(detector):
    threshold = threshold_for("BTCUSDT", detector.config)
    ev = _event(1, notional=threshold + 1)
    detector.handle_trade(ev)
    detector.handle_trade(ev)  # simulate a reconnect replay of the same trade
    assert detector.events_seen == 1
    assert len(detector.whale_store.recent_events("BTCUSDT", limit=10)) == 1
