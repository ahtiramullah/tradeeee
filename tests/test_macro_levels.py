"""Phase G2: all-time macro support/resistance (hermetic — network stubbed)."""
from __future__ import annotations

import time

import pandas as pd
import pytest

from quant_engine.data.store import Store
from quant_engine.structure import macro_levels as ml


@pytest.fixture(autouse=True)
def _clear_cache():
    ml._macro_cache.clear()
    yield
    ml._macro_cache.clear()


def _seed_daily(store: Store, symbol: str, start_iso: str, days: int, price: float = 100.0):
    start_ms = int(pd.Timestamp(start_iso).timestamp() * 1000)
    day_ms = 86_400_000
    rows = [
        [start_ms + i * day_ms, price, price + 1, price - 1, price,
         10.0, start_ms + (i + 1) * day_ms - 1, price * 10, 5]
        for i in range(days)
    ]
    store.upsert_klines(symbol, "1d", rows)


# -- ensure_full_history: freshness AND depth, not just freshness ------------
def test_skips_fetch_when_fresh_and_already_deep(config, tmp_path, monkeypatch):
    store = Store(tmp_path / "engine.sqlite")
    _seed_daily(store, "BTCUSDT", config["research"]["full_history_start"], days=10)
    # Extend to "now" so the latest candle is fresh.
    now_ms = int(time.time() * 1000)
    _seed_daily(store, "BTCUSDT",
               pd.Timestamp(now_ms - 86_400_000, unit="ms", tz="UTC").isoformat(), days=1)

    def _boom(*a, **k):
        raise AssertionError("fetch_klines_chain must not be called when already fresh+deep")
    monkeypatch.setattr(ml, "fetch_klines_chain", _boom)

    written, source = ml.ensure_full_history(store, "BTCUSDT", config)
    assert written == 0 and source == "cached"


def test_backfills_from_target_start_when_shallow(config, tmp_path, monkeypatch):
    """The exact bug this fixes: some recent daily data exists (e.g. from the
    ordinary indicator-driven fetch) but nowhere near full history — a
    freshness-only check would wrongly call this 'done'."""
    store = Store(tmp_path / "engine.sqlite")
    now_ms = int(time.time() * 1000)
    recent_start = pd.Timestamp(now_ms - 5 * 86_400_000, unit="ms", tz="UTC").isoformat()
    _seed_daily(store, "BTCUSDT", recent_start, days=5)  # fresh, but shallow

    seen = {}
    def _fake_fetch(symbol, timeframe, start_ms, end_ms, chain, config):
        seen["start_ms"] = start_ms
        return [], "binance"
    monkeypatch.setattr(ml, "fetch_klines_chain", _fake_fetch)
    monkeypatch.setattr(ml, "build_chain", lambda config: [])

    ml.ensure_full_history(store, "BTCUSDT", config)
    target_ms = int(pd.Timestamp(config["research"]["full_history_start"]).timestamp() * 1000)
    assert seen["start_ms"] == target_ms


def test_gap_fills_from_latest_when_deep_but_stale(config, tmp_path, monkeypatch):
    store = Store(tmp_path / "engine.sqlite")
    _seed_daily(store, "BTCUSDT", config["research"]["full_history_start"], days=10)
    # Latest stored candle is old (not extended to "now") -> stale but deep.
    latest = store.latest_open_time("BTCUSDT", "1d")

    seen = {}
    def _fake_fetch(symbol, timeframe, start_ms, end_ms, chain, config):
        seen["start_ms"] = start_ms
        return [], "binance"
    monkeypatch.setattr(ml, "fetch_klines_chain", _fake_fetch)
    monkeypatch.setattr(ml, "build_chain", lambda config: [])

    ml.ensure_full_history(store, "BTCUSDT", config)
    assert seen["start_ms"] == latest  # gap-fill from latest, not a full re-backfill


# -- compute_macro_zones ------------------------------------------------------
def test_empty_for_brand_new_coin(config, tmp_path, monkeypatch):
    store = Store(tmp_path / "engine.sqlite")
    monkeypatch.setattr(ml, "ensure_full_history", lambda *a, **k: (0, "cached"))
    zones = ml.compute_macro_zones("NEWCOINUSDT", config, store)
    assert zones == []


def test_caches_and_skips_recompute_within_ttl(config, tmp_path, monkeypatch):
    store = Store(tmp_path / "engine.sqlite")
    _seed_daily(store, "BTCUSDT", config["research"]["full_history_start"], days=250)

    calls = {"n": 0}
    def _counted(*a, **k):
        calls["n"] += 1
        return (0, "cached")
    monkeypatch.setattr(ml, "ensure_full_history", _counted)

    ml.compute_macro_zones("BTCUSDT", config, store)
    ml.compute_macro_zones("BTCUSDT", config, store)
    assert calls["n"] == 1  # second call served from the in-memory cache


def test_zones_scoped_per_symbol(config, tmp_path, monkeypatch):
    store = Store(tmp_path / "engine.sqlite")
    _seed_daily(store, "BTCUSDT", config["research"]["full_history_start"], days=250, price=100.0)
    monkeypatch.setattr(ml, "ensure_full_history", lambda *a, **k: (0, "cached"))

    btc_zones = ml.compute_macro_zones("BTCUSDT", config, store)
    eth_zones = ml.compute_macro_zones("ETHUSDT", config, store)  # no data seeded
    assert eth_zones == []
    # BTC may or may not find swings in this flat synthetic series, but it
    # must not crash and must not pick up ETH's (nonexistent) data.
    assert isinstance(btc_zones, list)
