"""Phase F3: whale context assembly + plain-English summary (hermetic)."""
from __future__ import annotations

from quant_engine.whales.context import gather_whale_context
from quant_engine.whales.store import WhaleEvent, WhaleStore

NOW = 1_800_000_000_000


def _event(agg_id, notional, side="buy", t_offset_s=-60):
    return WhaleEvent(symbol="BTCUSDT", event_time=NOW + t_offset_s * 1000, side=side,
                      price=60000.0, quantity=notional / 60000.0,
                      notional_usd=notional, agg_trade_id=agg_id)


def test_no_data_degrades_cleanly(config, tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    ctx = gather_whale_context("BTCUSDT", config, whale_store=store, now_ms=NOW)
    assert ctx["recent_events"] == []
    assert "No whale-sized trades detected" in ctx["summary"]
    assert set(ctx["pressure"].keys()) == set(config["whales"]["windows"])
    for p in ctx["pressure"].values():
        assert p["trade_count"] == 0


def test_summary_reflects_buy_pressure(config, tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_events([_event(1, 300_000, "buy"), _event(2, 200_000, "buy")])
    ctx = gather_whale_context("BTCUSDT", config, whale_store=store, now_ms=NOW)
    assert "buy pressure" in ctx["summary"]
    assert ctx["pressure"]["15m"]["trade_count"] == 2
    assert len(ctx["recent_events"]) == 2


def test_summary_flags_anomaly(config, tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    # Quiet 7-day baseline of small bursts...
    agg = 1
    for day in range(7):
        t = -(86_400) * (day + 1) - 950
        store.insert_events([_event(agg, 50_000, "buy", t_offset_s=t)])
        agg += 1
    # ...then a burst far above it in the live window.
    store.insert_events([_event(agg, 900_000, "buy", t_offset_s=-30)])

    ctx = gather_whale_context("BTCUSDT", config, whale_store=store, now_ms=NOW)
    assert ctx["anomalies"]["15m"]["is_anomaly"] is True
    assert "ANOMALY" in ctx["summary"]


def test_context_scoped_per_symbol(config, tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_events([_event(1, 500_000, "sell")])
    ctx = gather_whale_context("ETHUSDT", config, whale_store=store, now_ms=NOW)
    assert ctx["recent_events"] == []
    assert "No whale-sized trades" in ctx["summary"]
