"""Phase N1: alert router — persistence, cooldown/dedup, channel isolation."""
from __future__ import annotations

from common.alerts.router import route
from common.alerts.store import AlertRecord, AlertStore


def _alert(channel="CRYPTO", symbol="BTCUSDT", kind="confluence"):
    return AlertRecord(
        channel=channel, symbol=symbol, kind=kind,
        title="title", message="message", payload={"x": 1},
    )


def _config(cooldown_seconds=0, sinks=("console",)):
    return {
        "alerts": {
            "crypto": {"sinks": list(sinks), "cooldown_seconds": cooldown_seconds},
            "stocks": {"sinks": list(sinks), "cooldown_seconds": cooldown_seconds},
        }
    }


def test_route_persists_alert(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    assert route(_alert(), _config(), store) is True
    recent = store.recent()
    assert len(recent) == 1
    assert recent[0]["symbol"] == "BTCUSDT"
    assert recent[0]["kind"] == "confluence"
    assert recent[0]["payload"] == {"x": 1}


def test_cooldown_suppresses_repeat(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    cfg = _config(cooldown_seconds=3600)
    assert route(_alert(), cfg, store) is True
    # Same (channel, symbol, kind) again immediately -> suppressed, not persisted.
    assert route(_alert(), cfg, store) is False
    assert len(store.recent()) == 1


def test_cooldown_zero_never_suppresses(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    cfg = _config(cooldown_seconds=0)
    assert route(_alert(), cfg, store) is True
    assert route(_alert(), cfg, store) is True
    assert len(store.recent()) == 2


def test_different_kind_is_not_suppressed_by_cooldown(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    cfg = _config(cooldown_seconds=3600)
    assert route(_alert(kind="confluence"), cfg, store) is True
    assert route(_alert(kind="whale_instant"), cfg, store) is True
    assert len(store.recent()) == 2


def test_channel_isolation(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    cfg = _config()
    route(_alert(channel="CRYPTO", symbol="BTCUSDT"), cfg, store)
    route(_alert(channel="STOCKS", symbol="TSLA", kind="news_pressure"), cfg, store)

    crypto_only = store.recent(channel="CRYPTO")
    stocks_only = store.recent(channel="STOCKS")
    assert [a["symbol"] for a in crypto_only] == ["BTCUSDT"]
    assert [a["symbol"] for a in stocks_only] == ["TSLA"]
    assert all(a["channel"] == "CRYPTO" for a in crypto_only)
    assert all(a["channel"] == "STOCKS" for a in stocks_only)


def test_invalid_channel_rejected(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    try:
        route(_alert(channel="BOGUS"), _config(), store)
        assert False, "expected ValueError"
    except ValueError:
        pass
    assert store.recent() == []


def test_unknown_sink_is_skipped_not_fatal(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    cfg = _config(sinks=("console", "carrier_pigeon"))
    # Must not raise even though "carrier_pigeon" isn't a real sink.
    assert route(_alert(), cfg, store) is True
    assert len(store.recent()) == 1


def test_count_since(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    cfg = _config()
    route(_alert(channel="CRYPTO"), cfg, store)
    route(_alert(channel="CRYPTO", kind="whale_instant"), cfg, store)
    route(_alert(channel="STOCKS", symbol="TSLA", kind="news_pressure"), cfg, store)
    assert store.count_since("CRYPTO", 0) == 2
    assert store.count_since("STOCKS", 0) == 1
