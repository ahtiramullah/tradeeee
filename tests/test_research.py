"""Phase C tests: research pipeline, levels story, chart data, CoinGecko (hermetic)."""
from __future__ import annotations

import httpx
import pytest

from quant_engine.data.store import Store
from quant_engine.indicators.compute import compute_indicators
from quant_engine.knowledge.coingecko import coin_info
from quant_engine.research import chart_data, resolve_symbol, UnknownSymbol
from quant_engine.scoring.confluence import build_structure_context, compute_snapshot
from quant_engine.structure.levels import Zone
from quant_engine.structure.story import (
    BROKEN_DOWN, BROKEN_UP, HOLDING, RETESTED_HELD, TESTING,
    levels_story, zone_status,
)


# -- zone status -------------------------------------------------------------
def test_zone_status_holding():
    zone = Zone(center=100.0, low=99.0, high=101.0, touches=3, kind="")
    assert zone_status([105, 106, 104, 107], zone) == HOLDING


def test_zone_status_broken_down():
    zone = Zone(center=100.0, low=99.0, high=101.0, touches=3, kind="")
    # closes went from above the zone to below it -> support broke
    assert zone_status([105, 103, 100, 97, 96], zone) == BROKEN_DOWN


def test_zone_status_broken_up():
    zone = Zone(center=100.0, low=99.0, high=101.0, touches=3, kind="")
    assert zone_status([95, 97, 100, 104, 106], zone) == BROKEN_UP


def test_zone_status_retested_held():
    zone = Zone(center=100.0, low=99.0, high=101.0, touches=3, kind="")
    # dipped into the zone, closed back above -> retest held
    assert zone_status([105, 100, 104, 106], zone) == RETESTED_HELD


def test_zone_status_testing_now():
    zone = Zone(center=100.0, low=99.0, high=101.0, touches=3, kind="")
    assert zone_status([105, 103, 100], zone) == TESTING


# -- levels story ------------------------------------------------------------
def _prepared(df, config):
    ind = compute_indicators(df, config)
    ctx = build_structure_context(ind, config)
    snap = compute_snapshot(ind, "BTCUSDT", "1h", config)
    return ind, ctx, snap


def test_levels_story_lines(config, ohlcv_ranging):
    ind, ctx, snap = _prepared(ohlcv_ranging, config)
    story = levels_story(ind, ctx, snap, config)
    assert story, "story must never be empty"
    joined = "\n".join(story)
    # Every top zone appears with touches + a status:
    for z in ctx.zones:
        assert f"({z.touches} touches)" in joined
    assert "regime" in joined
    assert "RSI" in joined


def test_levels_story_is_deterministic(config, ohlcv_trending_up):
    ind, ctx, snap = _prepared(ohlcv_trending_up, config)
    assert levels_story(ind, ctx, snap, config) == levels_story(ind, ctx, snap, config)


# -- chart data --------------------------------------------------------------
def test_chart_data_shape(config, ohlcv_trending_up):
    ind, ctx, _ = _prepared(ohlcv_trending_up, config)
    chart = chart_data(ind, ctx, config)
    n = config["research"]["chart_candles"]
    assert 0 < len(chart["candles"]) <= n
    candle = chart["candles"][-1]
    assert set(candle) == {"time", "open", "high", "low", "close"}
    # volume series parallel to candles, each bar colored
    assert len(chart["volume"]) == len(chart["candles"])
    assert set(chart["volume"][-1]) == {"time", "value", "color"}
    assert all(k.startswith("ema_") for k in chart["ema"])
    for z in chart["zones"]:
        assert z["kind"] in ("support", "resistance")
        assert z["touches"] >= 1
        assert z["status"]  # live HOLDING/BROKEN/... status always present
        assert z["scope"] in ("local", "macro")  # G2: local vs all-time zones
    # times ascending (lightweight-charts requirement)
    times = [c["time"] for c in chart["candles"]]
    assert times == sorted(times)
    # regime + trendlines are attached to the same payload
    assert chart["regime"] in ("TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOL")
    assert isinstance(chart["trendlines"], list)
    for t in chart["trendlines"]:
        assert t["kind"] in ("uptrend", "downtrend", "channel_upper", "channel_lower")
        assert len(t["points"]) == 2


def test_chart_data_merges_macro_zones(config, ohlcv_trending_up):
    ind, ctx, _ = _prepared(ohlcv_trending_up, config)
    macro = [Zone(center=1_000_000.0, low=999_000.0, high=1_001_000.0, touches=99, kind="")]
    chart = chart_data(ind, ctx, config, macro_zones=macro)
    macro_out = [z for z in chart["zones"] if z["scope"] == "macro"]
    local_out = [z for z in chart["zones"] if z["scope"] == "local"]
    assert len(macro_out) == 1 and macro_out[0]["touches"] == 99
    assert len(local_out) == len(ctx.zones)


def test_chart_guide_entries(config, ohlcv_ranging):
    from quant_engine.structure.story import chart_guide
    ind, ctx, _ = _prepared(ohlcv_ranging, config)
    guide = chart_guide(ind, ctx, config)
    kinds = {g["kind"] for g in guide}
    # every zone gets an entry, plus the EMA lines and the volume explainer
    assert kinds & {"support", "resistance"}
    assert "ema" in kinds and "volume" in kinds
    n_zone_entries = sum(1 for g in guide if g["kind"] in ("support", "resistance"))
    # capped to the top 3 most relevant to price, never more (see the
    # dedicated ranking tests below), even if more zones exist.
    assert 0 < n_zone_entries <= 3
    for g in guide:
        assert g["title"] and g["text"] and g["color"]
        # G4: a short one-clause headline for the compact row (not the full
        # paragraph repeated on every entry) plus a scope tag.
        assert g["short"] and len(g["short"]) < len(g["text"])
        assert g["scope"] in ("local", "macro")


def test_zone_guide_entry_labels_macro_zones_distinctly(config, ohlcv_ranging):
    from quant_engine.structure.story import GUIDE_LEGEND, _zone_guide_entry
    ind, ctx, _ = _prepared(ohlcv_ranging, config)
    price = float(ind["close"].iloc[-1])
    closes = [float(c) for c in ind["close"].iloc[-30:]]
    zone = Zone(center=price * 0.9, low=price * 0.89, high=price * 0.91, touches=42, kind="")
    entry = _zone_guide_entry(zone, price, closes, "macro")
    assert entry["scope"] == "macro"
    assert "Major" in entry["title"]
    # G6 simplification: name + price only, no touch count in the visible title.
    assert "touches" not in entry["title"]
    assert GUIDE_LEGEND  # exported so the UI can print it once, not per row


def _empty_ctx():
    """A StructureContext with no zones of its own, so a test's synthetic
    ``macro_zones`` are the only candidates competing in the ranking —
    isolated from whatever real zones the fixture data happens to produce."""
    from quant_engine.scoring.confluence import StructureContext
    return StructureContext(support=None, resistance=None, position_in_range=None,
                            pattern=None, zones=[])


def _force_all_holding(monkeypatch):
    """Ranking tests care about distance/touches ordering, not real close-vs-
    zone interaction — force every zone to read as HOLDING (non-broken) so
    the ranking math is the only thing under test."""
    import quant_engine.structure.story as story_mod
    monkeypatch.setattr(story_mod, "zone_status", lambda closes, zone: story_mod.HOLDING)


def test_chart_guide_returns_top_3_closest_levels(config, ohlcv_ranging, monkeypatch):
    """From all support/resistance candidates, only the 3 closest-to-price
    survive — the rest are dropped so the card doesn't repeat a wall of rows."""
    from quant_engine.structure.story import chart_guide
    _force_all_holding(monkeypatch)
    ind, _, _ = _prepared(ohlcv_ranging, config)
    price = float(ind["close"].iloc[-1])
    zones = [
        Zone(center=price * 1.001, low=price, high=price * 1.002, touches=5, kind=""),   # closest
        Zone(center=price * 1.01, low=price, high=price * 1.02, touches=5, kind=""),
        Zone(center=price * 0.99, low=price * 0.98, high=price, touches=5, kind=""),
        Zone(center=price * 1.5, low=price * 1.4, high=price * 1.6, touches=99, kind=""),  # far — excluded
        Zone(center=price * 0.5, low=price * 0.4, high=price * 0.6, touches=99, kind=""),  # far — excluded
    ]
    guide = chart_guide(ind, _empty_ctx(), config, macro_zones=zones)
    zone_entries = [g for g in guide if g["kind"] in ("support", "resistance")]
    assert len(zone_entries) == 3
    from quant_engine.structure.story import _fmt
    shown_prices = {e["title"].split()[-1] for e in zone_entries}
    assert shown_prices == {_fmt(z.center) for z in zones[:3]}
    assert _fmt(zones[3].center) not in shown_prices
    assert _fmt(zones[4].center) not in shown_prices


def test_chart_guide_excludes_broken_levels(config, ohlcv_ranging, monkeypatch):
    import quant_engine.structure.story as story_mod
    ind, _, _ = _prepared(ohlcv_ranging, config)
    price = float(ind["close"].iloc[-1])
    # A zone right next to price — would win on proximity alone if it weren't broken.
    broken_zone = Zone(center=price * 1.001, low=price, high=price * 1.002, touches=50, kind="")
    monkeypatch.setattr(story_mod, "zone_status",
                        lambda closes, zone: story_mod.BROKEN_DOWN)
    guide = story_mod.chart_guide(ind, _empty_ctx(), config, macro_zones=[broken_zone])
    zone_entries = [g for g in guide if g["kind"] in ("support", "resistance")]
    assert zone_entries == []  # broken -> never shown, no matter how close/well-touched


def test_chart_guide_prefers_more_touches_on_distance_ties(config, ohlcv_ranging, monkeypatch):
    from quant_engine.structure.story import chart_guide
    _force_all_holding(monkeypatch)
    ind, _, _ = _prepared(ohlcv_ranging, config)
    price = float(ind["close"].iloc[-1])
    # Two zones equidistant from price; the one with more touches should win
    # the tie and appear first.
    near_low_touch = Zone(center=price * 1.02, low=price * 1.01, high=price * 1.03, touches=2, kind="")
    near_high_touch = Zone(center=price * 0.98, low=price * 0.97, high=price * 0.99, touches=20, kind="")
    guide = chart_guide(ind, _empty_ctx(), config, macro_zones=[near_low_touch, near_high_touch])
    zone_entries = [g for g in guide if g["kind"] in ("support", "resistance")]
    assert len(zone_entries) == 2
    from quant_engine.structure.story import _fmt
    assert _fmt(near_high_touch.center) in zone_entries[0]["title"]


def test_chart_guide_includes_trendlines(config, ohlcv_trending_up):
    from quant_engine.structure.story import chart_guide
    from quant_engine.structure.trendlines import detect_trendlines
    ind, ctx, _ = _prepared(ohlcv_trending_up, config)
    trendlines = detect_trendlines(ind, config, regime="TRENDING_UP")
    guide = chart_guide(ind, ctx, config, trendlines=trendlines)
    guide_kinds = {g["kind"] for g in guide}
    for t in trendlines:
        assert t["kind"] in guide_kinds


# -- symbol resolution -------------------------------------------------------
def test_resolve_symbol_rejects_garbage(config):
    with pytest.raises(UnknownSymbol):
        resolve_symbol("!!!", config)


def test_resolve_symbol_unknown(config, monkeypatch):
    monkeypatch.setattr("quant_engine.research.resolve_symbol_chain", lambda *a, **k: None)
    with pytest.raises(UnknownSymbol):
        resolve_symbol("XYZNOTACOIN", config)


def test_resolve_symbol_appends_quote(config, monkeypatch):
    seen = []

    def fake_resolve(symbol, chain, cfg):
        seen.append(symbol)
        return "binance" if symbol == "SOLUSDT" else None

    monkeypatch.setattr("quant_engine.research.resolve_symbol_chain", fake_resolve)
    assert resolve_symbol("sol", config) == "SOLUSDT"
    assert seen == ["SOLUSDT"]


# -- coingecko (mocked transport) ---------------------------------------------
def _cg_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_coin_info_parses(config):
    def handler(request):
        if "coins/markets" in str(request.url):
            return httpx.Response(200, json=[{
                "id": "bitcoin", "name": "Bitcoin", "current_price": 62000.0,
                "market_cap": 1.2e12, "market_cap_rank": 1,
                "price_change_percentage_24h": -1.5,
            }])
        return httpx.Response(200, json={"description": {"en": "First crypto." * 100}})

    info = coin_info("BTCTEST", config, client=_cg_client(handler))
    assert info.name == "Bitcoin"
    assert info.current_price == 62000.0
    assert info.market_cap_rank == 1
    max_chars = config["research"]["coingecko"]["description_chars"]
    assert len(info.description) <= max_chars


def test_coin_info_none_on_failure(config):
    def handler(request):
        return httpx.Response(500)

    assert coin_info("FAILCOIN", config, client=_cg_client(handler)) is None


def test_coin_info_none_on_unknown(config):
    def handler(request):
        return httpx.Response(200, json=[])

    assert coin_info("NOSUCHCOIN", config, client=_cg_client(handler)) is None
