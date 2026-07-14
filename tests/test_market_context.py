"""Phase E2 tests: Fear&Greed, funding/OI, BTC dominance (hermetic, mocked httpx)."""
from __future__ import annotations

import httpx
import pytest

from quant_engine.knowledge import coingecko
from quant_engine.knowledge.coingecko import global_market
from quant_engine.market import derivatives, sentiment
from quant_engine.market.derivatives import funding_and_oi
from quant_engine.market.sentiment import fear_greed
from quant_engine.research import (
    format_market_context,
    gather_market_context,
    market_context_availability,
    market_context_to_dict,
)


@pytest.fixture(autouse=True)
def _clear_market_caches():
    """Each client module keeps a module-level TTL cache — reset between tests
    so one test's successful (cached) result can't leak into the next test's
    failure-path assertion."""
    sentiment._cache.clear()
    derivatives._cache.clear()
    coingecko._cache.clear()
    yield
    sentiment._cache.clear()
    derivatives._cache.clear()
    coingecko._cache.clear()


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# -- fear_greed ---------------------------------------------------------------
def test_fear_greed_parses(config):
    def handler(request):
        return httpx.Response(200, json={
            "data": [{"value": "22", "value_classification": "Extreme Fear"}],
        })
    fg = fear_greed(config, client=_client(handler))
    assert fg.value == 22 and fg.classification == "Extreme Fear"


def test_fear_greed_none_on_failure(config):
    def handler(request):
        return httpx.Response(500)
    assert fear_greed(config, client=_client(handler)) is None


def test_fear_greed_none_on_malformed_body(config):
    def handler(request):
        return httpx.Response(200, json={"data": []})  # missing [0]
    assert fear_greed(config, client=_client(handler)) is None


# -- derivatives ----------------------------------------------------------------
def test_derivatives_parses(config):
    def handler(request):
        if "premiumIndex" in str(request.url):
            return httpx.Response(200, json={
                "lastFundingRate": "0.0001", "nextFundingTime": 1234567890,
            })
        return httpx.Response(200, json={"openInterest": "12345.6"})
    d = funding_and_oi("BTCUSDT", config, client=_client(handler))
    assert d.symbol == "BTCUSDT"
    assert d.funding_rate_pct == pytest.approx(0.01)
    assert d.open_interest == 12345.6


def test_derivatives_none_when_no_perpetual_market(config):
    """A 400 from premiumIndex means the symbol has no futures — not an error."""
    def handler(request):
        return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
    assert funding_and_oi("SOMESMALLALTUSDT", config, client=_client(handler)) is None


def test_derivatives_survives_open_interest_failure(config):
    """Open interest is a bonus field; funding rate alone still returns."""
    def handler(request):
        if "premiumIndex" in str(request.url):
            return httpx.Response(200, json={
                "lastFundingRate": "0.0002", "nextFundingTime": None,
            })
        return httpx.Response(500)
    d = funding_and_oi("BTCUSDT", config, client=_client(handler))
    assert d is not None and d.open_interest is None


def test_derivatives_none_on_connectivity_failure(config):
    def handler(request):
        raise httpx.ConnectError("no dns", request=request)
    assert funding_and_oi("BTCUSDT", config, client=_client(handler)) is None


# -- global_market ----------------------------------------------------------------
def test_global_market_parses(config):
    def handler(request):
        return httpx.Response(200, json={"data": {
            "market_cap_percentage": {"btc": 56.1},
            "total_market_cap": {"usd": 2.2e12},
            "market_cap_change_percentage_24h_usd": 0.9,
        }})
    g = global_market(config, client=_client(handler))
    assert g.btc_dominance_pct == 56.1
    assert g.total_market_cap_usd == 2.2e12


def test_global_market_none_on_failure(config):
    def handler(request):
        return httpx.Response(503)
    assert global_market(config, client=_client(handler)) is None


# -- research.py glue: gather / format / availability ---------------------------
def test_market_context_availability_maps_none_to_unavailable():
    ctx = {"a": object(), "b": None}
    assert market_context_availability(ctx) == {"a": "ok", "b": "unavailable"}


def test_market_context_to_dict_handles_none():
    class Fake:
        def to_dict(self):
            return {"x": 1}
    ctx = {"a": Fake(), "b": None}
    assert market_context_to_dict(ctx) == {"a": {"x": 1}, "b": None}


def test_format_market_context_none_when_all_unavailable():
    assert format_market_context({"fear_greed": None, "derivatives": None,
                                   "global_market": None}) is None


def test_format_market_context_includes_available_lines(config):
    from quant_engine.knowledge.coingecko import GlobalMarket
    from quant_engine.market.sentiment import FearGreed
    ctx = {
        "fear_greed": FearGreed(value=62, classification="Greed"),
        "global_market": GlobalMarket(btc_dominance_pct=54.2,
                                       total_market_cap_usd=2e12,
                                       market_cap_change_24h_pct=0.3),
        "derivatives": None,
    }
    text = format_market_context(ctx)
    assert "62/100" in text and "Greed" in text
    assert "54.2%" in text
    assert "Funding" not in text  # derivatives unavailable -> line omitted


def test_gather_market_context_never_raises_on_total_outage(config, monkeypatch):
    """Every upstream down at once must still return a dict of Nones, not raise."""
    monkeypatch.setattr("quant_engine.research.fear_greed", lambda *a, **k: None)
    monkeypatch.setattr("quant_engine.research.funding_and_oi", lambda *a, **k: None)
    monkeypatch.setattr("quant_engine.research.global_market", lambda *a, **k: None)
    ctx = gather_market_context("BTCUSDT", config)
    assert ctx == {"fear_greed": None, "derivatives": None, "global_market": None}
    assert format_market_context(ctx) is None
    assert market_context_availability(ctx) == {
        "fear_greed": "unavailable", "derivatives": "unavailable", "global_market": "unavailable",
    }
