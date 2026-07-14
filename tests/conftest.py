"""Shared pytest fixtures.

Tests are hermetic: they use deterministic synthetic OHLCV rather than the
network, so they run anywhere and never flake on Binance availability.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_engine import load_config


@pytest.fixture(scope="session")
def config() -> dict:
    return load_config()


def _make_ohlcv(n: int, seed: int, timeframe_ms: int, trend: float) -> pd.DataFrame:
    """Deterministic geometric-random-walk OHLCV with a controllable drift.

    ``trend`` > 0 drifts price up, < 0 down, 0 for a sideways series.
    """
    rng = np.random.default_rng(seed)
    rets = rng.normal(loc=trend, scale=0.008, size=n)
    close = 30000.0 * np.exp(np.cumsum(rets))
    # Intrabar range proportional to price.
    span = np.abs(rng.normal(0, 0.004, size=n)) * close + 1.0
    open_ = np.empty(n)
    open_[0] = close[0]
    open_[1:] = close[:-1]
    high = np.maximum(open_, close) + span * rng.uniform(0.2, 1.0, size=n)
    low = np.minimum(open_, close) - span * rng.uniform(0.2, 1.0, size=n)
    volume = np.abs(rng.normal(1000, 300, size=n)) + 50.0

    start = pd.Timestamp("2024-01-01T00:00:00Z")
    idx = pd.DatetimeIndex(
        [start + pd.Timedelta(milliseconds=timeframe_ms * i) for i in range(n)],
        name="open_time",
    )
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


@pytest.fixture
def ohlcv_trending_up() -> pd.DataFrame:
    return _make_ohlcv(n=400, seed=42, timeframe_ms=3_600_000, trend=0.0015)


@pytest.fixture
def ohlcv_trending_down() -> pd.DataFrame:
    return _make_ohlcv(n=400, seed=7, timeframe_ms=3_600_000, trend=-0.0015)


@pytest.fixture
def ohlcv_ranging() -> pd.DataFrame:
    return _make_ohlcv(n=400, seed=13, timeframe_ms=3_600_000, trend=0.0)


@pytest.fixture
def make_ohlcv():
    """Factory fixture for tests that need custom series."""
    return _make_ohlcv
