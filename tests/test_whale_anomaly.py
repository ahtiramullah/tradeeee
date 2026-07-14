"""Phase F: whale-volume anomaly detection vs. trailing baseline (hermetic)."""
from __future__ import annotations

from quant_engine.whales.anomaly import detect_anomaly
from quant_engine.whales.store import WhaleEvent, WhaleStore

NOW = 1_800_000_000_000
DAY_MS = 86_400_000


def _event(symbol, t_offset_s, side, notional, agg_id):
    return WhaleEvent(
        symbol=symbol, event_time=NOW + t_offset_s * 1000, side=side,
        price=60000.0, quantity=notional / 60000.0, notional_usd=notional,
        agg_trade_id=agg_id,
    )


def test_no_history_never_fires_false_anomaly(config, tmp_path):
    """Cold start: current window has whale trades but zero trailing history —
    'nothing to compare against' must not be treated as '3x more than zero'."""
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_events([_event("BTCUSDT", -60, "buy", 500_000, 1)])
    result = detect_anomaly(store, "BTCUSDT", "15m", config, now_ms=NOW)
    assert result.baseline_mean is None
    assert result.is_anomaly is False


def test_anomaly_fires_above_multiplier(config, tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    # Seed a quiet 7-day trailing history: ~50k notional per 15m bucket.
    events = []
    agg_id = 1
    for day in range(7):
        for bucket in range(4):  # a few buckets per day, evenly spread
            t = -(1 * DAY_MS // 1000) * (day + 1) - bucket * 900 - 950  # before the live window
            events.append(_event("BTCUSDT", t, "buy", 50_000, agg_id))
            agg_id += 1
    store.insert_events(events)

    # Current 15m window: a single 500k trade -> 10x the ~50k baseline.
    store.insert_events([_event("BTCUSDT", -60, "buy", 500_000, agg_id)])

    result = detect_anomaly(store, "BTCUSDT", "15m", config, now_ms=NOW)
    assert result.baseline_mean is not None
    assert result.current_notional == 500_000
    assert result.is_anomaly is True
    assert result.pressure == 1.0  # all-buy in the live window


def test_anomaly_does_not_fire_below_multiplier(config, tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    events = []
    agg_id = 1
    for day in range(7):
        for bucket in range(4):
            t = -(86_400) * (day + 1) - bucket * 900 - 950
            events.append(_event("BTCUSDT", t, "buy", 200_000, agg_id))
            agg_id += 1
    store.insert_events(events)
    # Current window roughly matches the baseline -> not 3x -> no anomaly.
    store.insert_events([_event("BTCUSDT", -60, "buy", 210_000, agg_id)])

    result = detect_anomaly(store, "BTCUSDT", "15m", config, now_ms=NOW)
    assert result.is_anomaly is False


def test_anomaly_scoped_per_symbol(config, tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_events([_event("ETHUSDT", -60, "buy", 999_000, 1)])
    result = detect_anomaly(store, "BTCUSDT", "15m", config, now_ms=NOW)
    assert result.current_notional == 0
    assert result.pressure is None
    assert result.is_anomaly is False
