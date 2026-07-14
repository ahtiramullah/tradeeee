"""Phase D7 tests: trendline/channel detection (hermetic, synthetic OHLCV)."""
from __future__ import annotations

from quant_engine.structure.trendlines import detect_trendlines


def test_uptrend_detected_on_rising_series(config, ohlcv_trending_up):
    lines = detect_trendlines(ohlcv_trending_up, config, regime="TRENDING_UP")
    kinds = {l["kind"] for l in lines}
    assert "uptrend" in kinds
    up = next(l for l in lines if l["kind"] == "uptrend")
    p0, p1 = up["points"]
    assert p1["value"] > p0["value"]   # rising line
    assert p1["time"] > p0["time"]
    assert up["color"] == "#3fb950"


def test_downtrend_detected_on_falling_series(config, ohlcv_trending_down):
    lines = detect_trendlines(ohlcv_trending_down, config, regime="TRENDING_DOWN")
    kinds = {l["kind"] for l in lines}
    assert "downtrend" in kinds
    down = next(l for l in lines if l["kind"] == "downtrend")
    p0, p1 = down["points"]
    assert p1["value"] < p0["value"]   # falling line
    assert down["color"] == "#f85149"


def test_channel_only_drawn_with_matching_regime(config, ohlcv_trending_up):
    with_regime = detect_trendlines(ohlcv_trending_up, config, regime="TRENDING_UP")
    without_regime = detect_trendlines(ohlcv_trending_up, config, regime="RANGING")
    channel_kinds = {l["kind"] for l in with_regime} & {"channel_upper", "channel_lower"}
    no_channel_kinds = {l["kind"] for l in without_regime} & {"channel_upper", "channel_lower"}
    # RANGING must never draw a channel even if the trendline itself exists.
    assert no_channel_kinds == set()
    # (channel_kinds may be empty too if there aren't enough opposing swings —
    # only assert the RANGING case is strictly a subset.)
    assert no_channel_kinds <= channel_kinds


def test_no_crash_on_flat_or_short_series(config, ohlcv_ranging, make_ohlcv):
    # Ranging series may or may not produce a trend; must not raise.
    lines = detect_trendlines(ohlcv_ranging, config, regime="RANGING")
    assert isinstance(lines, list)

    # Series too short for any swing fractal (n=3 each side needs >= 7 rows).
    tiny = make_ohlcv(n=5, seed=1, timeframe_ms=3_600_000, trend=0.0)
    assert detect_trendlines(tiny, config, regime="RANGING") == []


def test_lines_are_two_point_segments(config, ohlcv_trending_down):
    lines = detect_trendlines(ohlcv_trending_down, config, regime="TRENDING_DOWN")
    for line in lines:
        assert len(line["points"]) == 2
        assert set(line["points"][0]) == {"time", "value"}
