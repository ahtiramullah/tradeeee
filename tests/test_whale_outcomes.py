"""Phase F: forward-return calibration backfill (hermetic, synthetic candles)."""
from __future__ import annotations

import pandas as pd
import pytest

from quant_engine.data.store import Store
from quant_engine.whales.outcomes import backfill_outcomes
from quant_engine.whales.store import WhaleStore

ANOMALY_TIME = pd.Timestamp("2026-01-01T00:00:00Z").value // 1_000_000  # ms epoch


def _seed_candles(store: Store, symbol: str, minutes: int, price: float):
    """One 15m candle whose open_time lands exactly at anomaly_time + minutes."""
    open_time = ANOMALY_TIME + minutes * 60_000
    row = [open_time, price, price, price, price, 1.0, open_time + 900_000 - 1, price, 1]
    store.upsert_klines(symbol, "15m", [row])


@pytest.fixture
def stores(config, tmp_path):
    db = tmp_path / "engine.sqlite"
    return Store(db), WhaleStore(db)


def test_backfill_fills_available_horizons(config, stores):
    store, whale_store = stores
    whale_store.insert_outcome("BTCUSDT", ANOMALY_TIME, "15m",
                               whale_pressure=0.5, price_at_anomaly=100.0)
    _seed_candles(store, "BTCUSDT", 15, price=110.0)   # +15m -> +10%
    _seed_candles(store, "BTCUSDT", 60, price=90.0)    # +1h -> -10%
    # No +4h candle yet -> that horizon stays pending.

    now_ms = ANOMALY_TIME + 120 * 60_000  # 2h later: 15m/1h horizons have passed, 4h has not
    result = backfill_outcomes(store, whale_store, config, now_ms=now_ms)
    assert result["checked"] == 1 and result["updated"] == 1

    pending = whale_store.pending_outcomes()
    assert len(pending) == 1  # still pending: return_4h missing
    assert pending[0]["return_15m"] == pytest.approx(0.10)
    assert pending[0]["return_1h"] == pytest.approx(-0.10)
    assert pending[0]["return_4h"] is None


def test_backfill_skips_horizon_not_yet_passed(config, stores):
    store, whale_store = stores
    whale_store.insert_outcome("BTCUSDT", ANOMALY_TIME, "15m",
                               whale_pressure=0.5, price_at_anomaly=100.0)
    _seed_candles(store, "BTCUSDT", 15, price=110.0)

    now_ms = ANOMALY_TIME + 5 * 60_000  # only 5 minutes have passed
    result = backfill_outcomes(store, whale_store, config, now_ms=now_ms)
    assert result["updated"] == 0
    assert whale_store.pending_outcomes()[0]["return_15m"] is None


def test_backfill_skips_when_candle_not_stored_yet(config, stores):
    store, whale_store = stores
    whale_store.insert_outcome("BTCUSDT", ANOMALY_TIME, "15m",
                               whale_pressure=0.5, price_at_anomaly=100.0)
    # No candles seeded at all -> nothing to compute from, even though time has passed.
    now_ms = ANOMALY_TIME + 300 * 60_000
    result = backfill_outcomes(store, whale_store, config, now_ms=now_ms)
    assert result["checked"] == 1 and result["updated"] == 0


def test_backfill_fully_completes_and_leaves_pending_empty(config, stores):
    store, whale_store = stores
    whale_store.insert_outcome("BTCUSDT", ANOMALY_TIME, "1h",
                               whale_pressure=-0.3, price_at_anomaly=50.0)
    _seed_candles(store, "BTCUSDT", 15, price=51.0)
    _seed_candles(store, "BTCUSDT", 60, price=52.0)
    _seed_candles(store, "BTCUSDT", 240, price=53.0)

    now_ms = ANOMALY_TIME + 500 * 60_000
    result = backfill_outcomes(store, whale_store, config, now_ms=now_ms)
    assert result["updated"] == 1
    assert whale_store.pending_outcomes() == []
    stats = whale_store.outcome_stats("BTCUSDT")
    assert stats["n"] == 1


def test_backfill_noop_when_nothing_pending(config, stores):
    store, whale_store = stores
    assert backfill_outcomes(store, whale_store, config) == {"checked": 0, "updated": 0}
