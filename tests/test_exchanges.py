"""Phase E1 tests: exchange failover chain (hermetic, mocked httpx transports)."""
from __future__ import annotations

import time

import httpx
import pytest

from quant_engine.data import exchanges as exchanges_module
from quant_engine.data.exchanges import (
    BybitProvider,
    ExchangeUnavailable,
    build_chain,
    fetch_klines_chain,
    list_symbols,
    resolve_symbol_chain,
)


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# -- BybitProvider: real response shapes, mocked transport ------------------
def test_bybit_symbol_exists_true(config):
    def handler(request):
        return httpx.Response(200, json={"retCode": 0, "result": {"list": [{"symbol": "BTCUSDT"}]}})
    p = BybitProvider(client=_client(handler))
    assert p.symbol_exists("BTCUSDT", config) is True


def test_bybit_symbol_exists_false_on_empty_list(config):
    def handler(request):
        return httpx.Response(200, json={"retCode": 0, "result": {"list": []}})
    p = BybitProvider(client=_client(handler))
    assert p.symbol_exists("XYZNOTACOINUSDT", config) is False


def test_bybit_symbol_exists_raises_unavailable_on_http_error(config):
    def handler(request):
        raise httpx.ConnectError("dns failure", request=request)
    p = BybitProvider(client=_client(handler))
    with pytest.raises(ExchangeUnavailable):
        p.symbol_exists("BTCUSDT", config)


def test_bybit_klines_normalized_to_binance_shape(config):
    """Bybit's [time,o,h,l,c,vol,turnover] -> raw-Binance-array 9-tuple."""
    now_ms = int(time.time() * 1000)
    closed_open = now_ms - 2 * 3_600_000  # safely closed 1h candle

    def handler(request):
        return httpx.Response(200, json={
            "retCode": 0,
            "result": {"list": [
                [str(closed_open), "100", "110", "90", "105", "50", "5250"],
            ]},
        })

    p = BybitProvider(client=_client(handler))
    rows = p.fetch_klines("BTCUSDT", "1h", closed_open, now_ms, config)
    assert len(rows) == 1
    open_time, o, h, l, c, vol, close_time, quote_vol, trades = rows[0]
    assert open_time == closed_open
    assert (o, h, l, c, vol) == (100.0, 110.0, 90.0, 105.0, 50.0)
    assert close_time == open_time + 3_600_000 - 1
    assert quote_vol == 5250.0
    assert trades == 0


def test_bybit_drops_unclosed_candle(config):
    now_ms = int(time.time() * 1000)
    forming_open = now_ms - 60_000  # candle still forming (1h interval)

    def handler(request):
        return httpx.Response(200, json={
            "retCode": 0,
            "result": {"list": [[str(forming_open), "1", "1", "1", "1", "1", "1"]]},
        })

    p = BybitProvider(client=_client(handler))
    rows = p.fetch_klines("BTCUSDT", "1h", forming_open, now_ms, config)
    assert rows == []


def test_bybit_unsupported_timeframe_is_unavailable_not_crash(config):
    p = BybitProvider(client=_client(lambda r: httpx.Response(200, json={})))
    with pytest.raises(ExchangeUnavailable):
        p.fetch_klines("BTCUSDT", "3m", 0, 1, config)


# -- chain plumbing (fake providers, mirrors test_providers.py) --------------
class _Ok:
    def __init__(self, name, symbol_ok=True, rows=None):
        self.name = name
        self._symbol_ok = symbol_ok
        self._rows = rows or [[0, 1, 1, 1, 1, 1, 1, 1, 0]]

    def symbol_exists(self, symbol, config):
        return self._symbol_ok

    def fetch_klines(self, symbol, timeframe, start_ms, end_ms, config):
        return self._rows


class _Unavailable:
    def __init__(self, name):
        self.name = name

    def symbol_exists(self, symbol, config):
        raise ExchangeUnavailable(f"{self.name} down")

    def fetch_klines(self, symbol, timeframe, start_ms, end_ms, config):
        raise ExchangeUnavailable(f"{self.name} down")


class _Buggy:
    name = "buggy"

    def symbol_exists(self, symbol, config):
        raise ValueError("our own bug")

    def fetch_klines(self, symbol, timeframe, start_ms, end_ms, config):
        raise ValueError("our own bug")


def test_resolve_symbol_chain_first_hit_wins(config):
    chain = [_Ok("binance", symbol_ok=True), _Ok("bybit", symbol_ok=True)]
    assert resolve_symbol_chain("BTCUSDT", chain, config) == "binance"


def test_resolve_symbol_chain_falls_back(config):
    chain = [_Unavailable("binance"), _Ok("bybit", symbol_ok=True)]
    assert resolve_symbol_chain("BTCUSDT", chain, config) == "bybit"


def test_resolve_symbol_chain_none_when_nobody_lists_it(config):
    chain = [_Ok("binance", symbol_ok=False), _Ok("bybit", symbol_ok=False)]
    assert resolve_symbol_chain("NOPEUSDT", chain, config) is None


def test_fetch_klines_chain_falls_back_on_unavailable(config):
    rows = [[0, 1, 1, 1, 1, 1, 1, 1, 0]]
    chain = [_Unavailable("binance"), _Ok("bybit", rows=rows)]
    got_rows, source = fetch_klines_chain("BTCUSDT", "1h", 0, 1, chain, config)
    assert source == "bybit" and got_rows == rows


def test_fetch_klines_chain_generic_bug_does_not_fall_back(config):
    chain = [_Buggy(), _Ok("bybit")]
    with pytest.raises(ValueError, match="our own bug"):
        fetch_klines_chain("BTCUSDT", "1h", 0, 1, chain, config)


def test_fetch_klines_chain_all_fail_names_every_reason(config):
    chain = [_Unavailable("binance"), _Unavailable("bybit")]
    with pytest.raises(RuntimeError) as exc:
        fetch_klines_chain("BTCUSDT", "1h", 0, 1, chain, config)
    msg = str(exc.value)
    assert "binance" in msg and "bybit" in msg


def test_build_chain_from_config(config):
    chain = build_chain(config)
    assert [p.name for p in chain] == ["binance", "bybit"]


def test_build_chain_rejects_unknown_exchange(config):
    import copy
    bad = copy.deepcopy(config)
    bad["data"]["exchanges"] = [{"name": "kraken"}]
    with pytest.raises(ValueError, match="unknown exchange provider"):
        build_chain(bad)


# -- list_symbols (Phase G3 coin dropdown) -----------------------------------
@pytest.fixture(autouse=True)
def _clear_symbol_cache():
    exchanges_module._symbol_list_cache = None
    yield
    exchanges_module._symbol_list_cache = None


def test_list_symbols_filters_quote_and_status(config):
    def handler(request):
        return httpx.Response(200, json={"symbols": [
            {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "ETHUSDT", "baseAsset": "ETH", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "BTCUSDC", "baseAsset": "BTC", "quoteAsset": "USDC", "status": "TRADING"},
            {"symbol": "OLDUSDT", "baseAsset": "OLD", "quoteAsset": "USDT", "status": "BREAK"},
        ]})
    symbols = list_symbols(config, client=_client(handler))
    got = {s["symbol"] for s in symbols}
    assert got == {"BTCUSDT", "ETHUSDT"}  # wrong quote / not trading excluded


def test_list_symbols_sorted_and_shaped(config):
    def handler(request):
        return httpx.Response(200, json={"symbols": [
            {"symbol": "SOLUSDT", "baseAsset": "SOL", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "ADAUSDT", "baseAsset": "ADA", "quoteAsset": "USDT", "status": "TRADING"},
        ]})
    symbols = list_symbols(config, client=_client(handler))
    assert [s["symbol"] for s in symbols] == ["ADAUSDT", "SOLUSDT"]
    assert symbols[0] == {"symbol": "ADAUSDT", "base": "ADA"}


def test_list_symbols_caches(config):
    calls = {"n": 0}
    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json={"symbols": [
            {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"},
        ]})
    list_symbols(config, client=_client(handler))
    list_symbols(config, client=_client(handler))
    assert calls["n"] == 1


def test_list_symbols_returns_empty_on_failure_with_no_cache(config):
    def handler(request):
        return httpx.Response(500)
    assert list_symbols(config, client=_client(handler)) == []
