"""Phase 2 acceptance tests for the structure layer (CLAUDE.md 5.3, 7.2)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_engine.structure.levels import (
    build_zones,
    nearest_zones,
    position_in_range,
)
from quant_engine.structure.patterns import detect_pattern
from quant_engine.structure.swings import (
    Swing,
    detect_swings,
    swings_confirmed_by,
)


def _df(rows: list[dict]) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="1h", tz="UTC",
                        name="open_time")
    return pd.DataFrame(rows, index=idx)


def test_detect_single_swing_high(config):
    # Ascending then descending -> a clear peak at the middle index.
    highs = [10, 11, 12, 13, 20, 13, 12, 11, 10]
    rows = [{"open": h - 1, "high": h, "low": h - 2, "close": h - 0.5, "volume": 1}
            for h in highs]
    df = _df(rows)
    cfg = {"structure": {**config["structure"], "swing_fractal_n": 3}}
    swings = detect_swings(df, cfg)
    highs_found = [s for s in swings if s.kind == "high"]
    assert any(s.index == 4 and s.price == 20 for s in highs_found)


def test_confirmed_at_offset(config):
    """A swing confirms exactly N candles after the pivot (CLAUDE.md 7.2)."""
    n = 3
    lows = [20, 19, 18, 17, 5, 17, 18, 19, 20]
    rows = [{"open": lo + 1, "high": lo + 2, "low": lo, "close": lo + 0.5, "volume": 1}
            for lo in lows]
    df = _df(rows)
    cfg = {"structure": {**config["structure"], "swing_fractal_n": n}}
    swings = detect_swings(df, cfg)
    low = next(s for s in swings if s.kind == "low" and s.price == 5)
    assert low.confirmed_index == low.index + n


def test_swings_confirmed_by_filters_future():
    swings = [
        Swing(4, pd.Timestamp("2024-01-01", tz="UTC"), 5.0, "low", 7,
              pd.Timestamp("2024-01-01", tz="UTC")),
    ]
    assert swings_confirmed_by(swings, as_of_index=6) == []
    assert len(swings_confirmed_by(swings, as_of_index=7)) == 1


def test_build_and_nearest_zones(config):
    # Swings clustered near 100 and near 120.
    ts = pd.Timestamp("2024-01-01", tz="UTC")
    swings = [
        Swing(i, ts, price, "high", i, ts)
        for i, price in enumerate([100.0, 100.5, 99.8, 120.0, 120.4])
    ]
    atr = 2.0  # zone width = 0.5 * 2 = 1.0
    zones = build_zones(swings, atr, config)
    centers = sorted(round(z.center, 1) for z in zones)
    assert any(abs(c - 100.1) < 1.0 for c in centers)
    assert any(abs(c - 120.2) < 1.0 for c in centers)

    support, resistance = nearest_zones(zones, price=110.0)
    assert support is not None and support.center < 110.0
    assert resistance is not None and resistance.center > 110.0
    assert support.kind == "support" and resistance.kind == "resistance"


def test_position_in_range(config):
    ts = pd.Timestamp("2024-01-01", tz="UTC")
    zones = build_zones(
        [Swing(0, ts, 100.0, "low", 0, ts), Swing(1, ts, 200.0, "high", 1, ts)],
        atr=5.0, config=config,
    )
    support, resistance = nearest_zones(zones, price=150.0)
    pos = position_in_range(150.0, support, resistance)
    assert abs(pos - 0.5) < 1e-6


def test_bullish_engulfing_detection(config):
    # Prev candle bearish (open 105, close 100); current bullish engulfs it.
    rows = [
        {"open": 105, "high": 106, "low": 99, "close": 100, "volume": 1},
        {"open": 99, "high": 108, "low": 98, "close": 107, "volume": 1},
    ]
    df = _df(rows)
    hit = detect_pattern(df, atr=2.0, support=None, resistance=None, config=config)
    assert hit is not None and hit.name == "bullish_engulfing"
    assert hit.direction == "bullish"


def test_pin_bar_detection(config):
    # Long lower wick, small body near the top -> bullish pin bar.
    rows = [
        {"open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 1},
        {"open": 100.0, "high": 100.5, "low": 94.0, "close": 100.2, "volume": 1},
    ]
    df = _df(rows)
    hit = detect_pattern(df, atr=2.0, support=None, resistance=None, config=config)
    assert hit is not None and hit.name == "pin_bar" and hit.direction == "bullish"


def test_doji_detection(config):
    rows = [
        {"open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 1},
        {"open": 100.0, "high": 102, "low": 98, "close": 100.01, "volume": 1},
    ]
    df = _df(rows)
    hit = detect_pattern(df, atr=5.0, support=None, resistance=None, config=config)
    assert hit is not None and hit.name == "doji"


def test_pattern_location_tagging(config):
    """A pattern near a support zone must be tagged 'support' (section 4)."""
    from quant_engine.structure.levels import Zone
    rows = [
        {"open": 105, "high": 106, "low": 99, "close": 100, "volume": 1},
        {"open": 99, "high": 108, "low": 98, "close": 107, "volume": 1},
    ]
    df = _df(rows)
    support = Zone(center=107.0, low=106.5, high=107.5, touches=3, kind="support")
    hit = detect_pattern(df, atr=2.0, support=support, resistance=None, config=config)
    assert hit.location == "support"
    assert hit.label == "bullish_engulfing_at_support"
