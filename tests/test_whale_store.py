"""Phase F: WhaleStore persistence — dedup, ordering, outcome backfill (hermetic)."""
from __future__ import annotations

import pytest

from quant_engine.whales.store import WhaleEvent, WhaleStore

NOW = 1_800_000_000_000


def _event(agg_id, t_offset_s=0, side="buy", notional=300_000):
    return WhaleEvent(
        symbol="BTCUSDT", event_time=NOW + t_offset_s * 1000, side=side,
        price=60000.0, quantity=notional / 60000.0, notional_usd=notional,
        agg_trade_id=agg_id,
    )


def test_insert_and_dedup_on_agg_trade_id(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    events = [_event(1), _event(2)]
    assert store.insert_events(events) == 2
    # Re-inserting the same agg_trade_ids (e.g. after a WS reconnect replay) adds nothing.
    assert store.insert_events(events) == 0
    assert len(store.recent_events("BTCUSDT", limit=10)) == 2


def test_insert_events_empty_list_is_noop(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    assert store.insert_events([]) == 0


def test_recent_events_ordered_newest_first_and_limited(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_events([_event(1, t_offset_s=-30), _event(2, t_offset_s=-10),
                         _event(3, t_offset_s=-20)])
    recent = store.recent_events("BTCUSDT", limit=2)
    assert len(recent) == 2
    assert recent[0].event_time > recent[1].event_time  # newest first


def test_events_since_filters_by_time_range(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_events([_event(1, t_offset_s=-1000), _event(2, t_offset_s=-10)])
    got = store.events_since("BTCUSDT", NOW - 100_000)
    assert len(got) == 1 and got[0].agg_trade_id == 2


def test_events_since_scoped_per_symbol(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_events([_event(1)])
    eth_event = WhaleEvent(symbol="ETHUSDT", event_time=NOW, side="buy",
                          price=3000.0, quantity=100.0, notional_usd=300_000,
                          agg_trade_id=99)
    store.insert_events([eth_event])
    assert len(store.events_since("BTCUSDT", NOW - 60_000)) == 1
    assert len(store.events_since("ETHUSDT", NOW - 60_000)) == 1


# -- whale_outcomes -----------------------------------------------------------
def test_insert_outcome_and_dedup(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_outcome("BTCUSDT", NOW, "1h", whale_pressure=0.8, price_at_anomaly=60000.0)
    store.insert_outcome("BTCUSDT", NOW, "1h", whale_pressure=0.9, price_at_anomaly=61000.0)
    pending = store.pending_outcomes()
    assert len(pending) == 1
    assert pending[0]["price_at_anomaly"] == 60000.0  # first insert wins, no overwrite


def test_update_outcome_returns_partial_then_full(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_outcome("BTCUSDT", NOW, "15m", whale_pressure=0.5, price_at_anomaly=60000.0)
    outcome_id = store.pending_outcomes()[0]["id"]

    store.update_outcome_returns(outcome_id, return_15m=0.012)
    pending = store.pending_outcomes()
    assert len(pending) == 1  # still pending: return_1h/return_4h missing
    assert pending[0]["return_15m"] == 0.012

    store.update_outcome_returns(outcome_id, return_1h=0.03, return_4h=-0.01)
    assert store.pending_outcomes() == []  # fully backfilled now


def test_outcome_stats_aggregates_by_symbol(tmp_path):
    store = WhaleStore(tmp_path / "whales.sqlite")
    store.insert_outcome("BTCUSDT", NOW, "15m", whale_pressure=0.5, price_at_anomaly=60000.0)
    oid = store.pending_outcomes()[0]["id"]
    store.update_outcome_returns(oid, return_15m=0.02, return_1h=0.04, return_4h=0.01)

    stats = store.outcome_stats("BTCUSDT")
    assert stats["n"] == 1
    assert stats["avg_15m"] == pytest.approx(0.02)
    assert store.outcome_stats("ETHUSDT")["n"] == 0
