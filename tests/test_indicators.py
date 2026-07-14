"""Phase 1 acceptance tests for the indicator layer (CLAUDE.md 5.2, Phase 1)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_engine.indicators.compute import (
    COL_ATR_PCT,
    COL_BB_POS,
    COL_RSI,
    COL_VOL_RATIO,
    compute_indicators,
    ema_alignment,
    macd_state,
)


def test_columns_appended(config, ohlcv_trending_up):
    out = compute_indicators(ohlcv_trending_up, config)
    for col in [COL_RSI, "macd", "macd_signal", "atr", COL_ATR_PCT, COL_BB_POS,
                COL_VOL_RATIO, "ema_20", "ema_50", "ema_200"]:
        assert col in out.columns, f"missing {col}"
    # Original columns preserved.
    for col in ["open", "high", "low", "close", "volume"]:
        assert col in out.columns


def test_no_nan_on_latest_candles(config, ohlcv_trending_up):
    """With enough history, the newest candles must not carry NaN indicators."""
    out = compute_indicators(ohlcv_trending_up, config)
    core = [COL_RSI, "macd", "atr", COL_ATR_PCT, COL_BB_POS, COL_VOL_RATIO]
    assert not out[core].tail(5).isna().any().any()


def test_rsi_bounds(config, ohlcv_ranging):
    out = compute_indicators(ohlcv_ranging, config)
    rsi = out[COL_RSI].dropna()
    assert (rsi >= 0).all() and (rsi <= 100).all()


def test_atr_pct_relationship(config, ohlcv_trending_up):
    out = compute_indicators(ohlcv_trending_up, config)
    # atr_pct == atr / close * 100 by definition.
    got = out["atr_pct"].dropna()
    expect = (out["atr"] / out["close"] * 100.0).loc[got.index]
    assert np.allclose(got.values, expect.values)


def test_determinism(config, ohlcv_trending_up):
    """Same input -> identical output (engine must be deterministic)."""
    a = compute_indicators(ohlcv_trending_up, config)
    b = compute_indicators(ohlcv_trending_up, config)
    pd.testing.assert_frame_equal(a, b)


def test_no_repaint_indicators(config, ohlcv_trending_up):
    """CLAUDE.md 7.5: a past candle's indicator must not change when future
    candles arrive. Compute on full series vs a truncated one and compare the
    overlapping tail."""
    full = compute_indicators(ohlcv_trending_up, config)
    cut = 350
    truncated = compute_indicators(ohlcv_trending_up.iloc[:cut], config)
    cols = [COL_RSI, "macd", "macd_signal", "atr", "ema_20", "ema_50", COL_BB_POS]
    # Compare the last 30 rows before the cut (well past warm-up).
    lo = cut - 30
    a = full[cols].iloc[lo:cut].reset_index(drop=True)
    b = truncated[cols].iloc[lo:cut].reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b, atol=1e-9, check_exact=False)


def test_macd_state_values(config, ohlcv_trending_up):
    out = compute_indicators(ohlcv_trending_up, config)
    state = macd_state(out, config)
    assert state in {"bullish_cross", "bearish_cross", "bullish", "bearish"}


def test_ema_alignment_format(config, ohlcv_trending_up):
    out = compute_indicators(ohlcv_trending_up, config)
    align = ema_alignment(out, config)
    # e.g. "20>50>200" — a permutation of the configured periods.
    parts = align.split(">")
    assert sorted(int(p) for p in parts) == sorted(config["indicators"]["ema_periods"])


def test_trending_up_alignment(config, ohlcv_trending_up):
    """A strongly up-trending series should end with 20>50>200."""
    out = compute_indicators(ohlcv_trending_up, config)
    assert ema_alignment(out, config) == "20>50>200"
