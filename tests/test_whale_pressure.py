"""Phase F: whale pressure score calculation (hermetic, synthetic events)."""
from __future__ import annotations

import pytest

from quant_engine.whales.pressure import compute_pressure, window_seconds
from quant_engine.whales.store import WhaleEvent

NOW = 1_800_000_000_000  # arbitrary fixed ms epoch, deterministic


def _event(t_offset_s: int, side: str, notional: float) -> WhaleEvent:
    return WhaleEvent(
        symbol="BTCUSDT", event_time=NOW + t_offset_s * 1000, side=side,
        price=60000.0, quantity=notional / 60000.0, notional_usd=notional,
    )


def test_all_buy_gives_pressure_one():
    events = [_event(-10, "buy", 100_000), _event(-5, "buy", 50_000)]
    r = compute_pressure(events, NOW, "15m")
    assert r.buy_notional == 150_000 and r.sell_notional == 0
    assert r.pressure == 1.0
    assert r.trade_count == 2


def test_all_sell_gives_pressure_negative_one():
    events = [_event(-10, "sell", 200_000)]
    r = compute_pressure(events, NOW, "15m")
    assert r.pressure == -1.0


def test_balanced_gives_pressure_zero():
    events = [_event(-10, "buy", 100_000), _event(-5, "sell", 100_000)]
    r = compute_pressure(events, NOW, "15m")
    assert r.pressure == 0.0


def test_empty_window_gives_none_not_crash():
    r = compute_pressure([], NOW, "15m")
    assert r.pressure is None
    assert r.total_notional == 0
    assert r.trade_count == 0


def test_events_outside_window_are_excluded():
    # 15m window = 900s; this event is 2000s old -> must not count.
    events = [_event(-2000, "buy", 999_000)]
    r = compute_pressure(events, NOW, "15m")
    assert r.trade_count == 0 and r.pressure is None


def test_partial_window_filtering_mixed_ages():
    events = [
        _event(-100, "buy", 50_000),    # inside 15m window
        _event(-2000, "sell", 500_000), # outside 15m window -> excluded
    ]
    r = compute_pressure(events, NOW, "15m")
    assert r.trade_count == 1
    assert r.buy_notional == 50_000 and r.sell_notional == 0


@pytest.mark.parametrize("window,secs", [("15m", 900), ("1h", 3600), ("4h", 14400)])
def test_window_seconds_mapping(window, secs):
    assert window_seconds(window) == secs


def test_unsupported_window_raises():
    with pytest.raises(ValueError, match="unsupported whale window"):
        window_seconds("2d")
