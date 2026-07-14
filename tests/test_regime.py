"""Phase 3 acceptance tests: regime + scoring + snapshot (CLAUDE.md 5.4, 5.5)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_engine.indicators.compute import compute_indicators
from quant_engine.regime.classify import classify
from quant_engine.scoring.confluence import compute_snapshot
from quant_engine.snapshot import MarketSnapshot

SNAPSHOT_KEYS = {
    "symbol", "timeframe", "timestamp", "price", "regime", "structure",
    "indicators", "confluence_score", "score_breakdown", "invalidation_level",
    "bias", "data_quality",
}
STRUCTURE_KEYS = {
    "nearest_support", "nearest_resistance", "position_in_range",
    "recent_pattern", "pattern_location",
}
INDICATOR_KEYS = {
    "rsi_14", "macd_state", "ema_alignment", "atr_pct", "bb_position",
    "volume_vs_ma20",
}


def test_regime_trending_up(config, ohlcv_trending_up):
    ind = compute_indicators(ohlcv_trending_up, config)
    res = classify(ind, config)
    # A strong uptrend should be TRENDING_UP or HIGH_VOL (never down/ranging here).
    assert res.label in {"TRENDING_UP", "HIGH_VOL"}
    if res.label == "TRENDING_UP":
        assert res.ema_alignment == "20>50>200"
        assert res.adx > config["regime"]["adx_trend_threshold"]


def test_regime_trending_down(config, ohlcv_trending_down):
    ind = compute_indicators(ohlcv_trending_down, config)
    res = classify(ind, config)
    assert res.label in {"TRENDING_DOWN", "HIGH_VOL"}


def test_high_vol_override(config, make_ohlcv):
    """A late volatility spike should flip the latest candle to HIGH_VOL."""
    df = make_ohlcv(n=400, seed=99, timeframe_ms=3_600_000, trend=0.001)
    # Inject a large range on the final candles to push ATR percentile > 90.
    df = df.copy()
    last = df.index[-3:]
    df.loc[last, "high"] = df.loc[last, "high"] * 1.15
    df.loc[last, "low"] = df.loc[last, "low"] * 0.85
    ind = compute_indicators(df, config)
    res = classify(ind, config)
    assert res.label == "HIGH_VOL"


def test_snapshot_schema_matches_section4(config, ohlcv_trending_up):
    ind = compute_indicators(ohlcv_trending_up, config)
    snap = compute_snapshot(ind, "BTCUSDT", "1h", config)
    d = snap.to_dict()
    assert set(d.keys()) == SNAPSHOT_KEYS
    assert set(d["structure"].keys()) == STRUCTURE_KEYS
    assert set(d["indicators"].keys()) == INDICATOR_KEYS


def test_score_breakdown_sums_to_score(config, ohlcv_trending_up):
    """Breakdown must sum to confluence_score unless HIGH_VOL penalty applied."""
    ind = compute_indicators(ohlcv_trending_up, config)
    snap = compute_snapshot(ind, "BTCUSDT", "1h", config)
    total = sum(snap.score_breakdown.values())
    if snap.regime == "HIGH_VOL":
        expected = total * config["scoring"]["high_vol_penalty"]
        assert abs(snap.confluence_score - expected) < 1e-6
    else:
        assert abs(snap.confluence_score - total) < 1e-6


def test_confluence_score_in_unit_interval(config, ohlcv_trending_up,
                                           ohlcv_trending_down, ohlcv_ranging):
    for df in (ohlcv_trending_up, ohlcv_trending_down, ohlcv_ranging):
        ind = compute_indicators(df, config)
        snap = compute_snapshot(ind, "BTCUSDT", "1h", config)
        assert 0.0 <= snap.confluence_score <= 1.0


def test_ranging_gate_zeroes_trend(config, ohlcv_ranging):
    """When RANGING, the trend component contribution must be 0 (CLAUDE.md 5.6)."""
    ind = compute_indicators(ohlcv_ranging, config)
    snap = compute_snapshot(ind, "BTCUSDT", "1h", config)
    if snap.regime == "RANGING":
        assert snap.score_breakdown["trend"] == 0.0


def test_bias_requires_invalidation(config, ohlcv_trending_up, ohlcv_trending_down,
                                    ohlcv_ranging):
    """CLAUDE.md section 4: invalidation_level never null when bias != NEUTRAL."""
    for df in (ohlcv_trending_up, ohlcv_trending_down, ohlcv_ranging):
        ind = compute_indicators(df, config)
        snap = compute_snapshot(ind, "BTCUSDT", "1h", config)
        if snap.bias != "NEUTRAL":
            assert snap.invalidation_level is not None
        snap.validate()  # must not raise


def test_snapshot_json_roundtrip(config, ohlcv_trending_up):
    import json
    ind = compute_indicators(ohlcv_trending_up, config)
    snap = compute_snapshot(ind, "BTCUSDT", "1h", config)
    parsed = json.loads(snap.to_json())
    assert parsed["symbol"] == "BTCUSDT"
    assert isinstance(parsed["confluence_score"], (int, float))
