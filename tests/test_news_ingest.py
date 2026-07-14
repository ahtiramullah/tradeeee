"""Phase N2: RSS fetch/parse, entity tagging, dedup, poller (hermetic, mocked httpx)."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from quant_engine.news.ingest import NewsPoller
from quant_engine.news.rss import fetch_all
from quant_engine.news.store import NewsItem, NewsStore, canonicalize_url
from quant_engine.news.universe import Driver, Entity, EntityMap


def _rss(items: list[tuple[str, str]]) -> str:
    """items: list of (title, link) -> minimal Google-News-shaped RSS XML."""
    body = "".join(
        f"<item><title>{t}</title><link>{link}</link>"
        f"<pubDate>Mon, 13 Jul 2026 10:00:00 GMT</pubDate>"
        f"<description>desc</description></item>"
        for t, link in items
    )
    return f'<?xml version="1.0"?><rss><channel>{body}</channel></rss>'


def _entity_map():
    return EntityMap(
        entities={
            "TSLA": Entity(symbol="TSLA", names=["Tesla"], sector="auto_ev", drivers=["oil_prices"]),
            "NVDA": Entity(symbol="NVDA", names=["Nvidia"], sector="semis", drivers=[]),
        },
        drivers={
            "oil_prices": Driver(name="oil_prices", keywords=["crude oil price"]),
            "unused_driver": Driver(name="unused_driver", keywords=["should never be queried"]),
        },
    )


def _config(per_feed_limit=20):
    return {"news": {"per_feed_limit": per_feed_limit}}


def test_fetch_all_tags_symbol_items_with_symbol():
    def handler(request: httpx.Request) -> httpx.Response:
        q = parse_qs(urlparse(str(request.url)).query)["q"][0]
        if q == "Tesla":
            return httpx.Response(200, text=_rss([("Tesla headline", "https://a.example/tesla1")]))
        return httpx.Response(200, text=_rss([]))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = fetch_all(_entity_map_no_drivers(), _config(), client=client)
    assert len(items) == 1
    assert items[0].matched_entities == ["TSLA"]
    assert items[0].title == "Tesla headline"


def _entity_map_no_drivers():
    return EntityMap(
        entities={
            "TSLA": Entity(symbol="TSLA", names=["Tesla"], sector="auto_ev", drivers=[]),
            "NVDA": Entity(symbol="NVDA", names=["Nvidia"], sector="semis", drivers=[]),
        },
        drivers={},
    )


def test_fetch_all_expands_driver_items_to_affected_symbols_and_driver_name():
    def handler(request: httpx.Request) -> httpx.Response:
        q = parse_qs(urlparse(str(request.url)).query)["q"][0]
        if q == "crude oil price":
            return httpx.Response(200, text=_rss([("OPEC cuts output", "https://a.example/opec1")]))
        return httpx.Response(200, text=_rss([]))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = fetch_all(_entity_map(), _config(), client=client)
    driver_items = [i for i in items if i.url == "https://a.example/opec1"]
    assert len(driver_items) == 1
    assert set(driver_items[0].matched_entities) == {"oil_prices", "TSLA"}


def test_fetch_all_never_queries_a_driver_with_no_affected_symbols():
    seen_queries = []

    def handler(request: httpx.Request) -> httpx.Response:
        q = parse_qs(urlparse(str(request.url)).query)["q"][0]
        seen_queries.append(q)
        return httpx.Response(200, text=_rss([]))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetch_all(_entity_map(), _config(), client=client)
    assert "should never be queried" not in seen_queries


def test_fetch_all_skips_items_missing_title_or_link():
    def handler(request: httpx.Request) -> httpx.Response:
        q = parse_qs(urlparse(str(request.url)).query)["q"][0]
        if q == "Tesla":
            xml = ('<?xml version="1.0"?><rss><channel>'
                   '<item><title></title><link>https://a.example/x</link></item>'
                   '</channel></rss>')
            return httpx.Response(200, text=xml)
        return httpx.Response(200, text=_rss([]))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    items = fetch_all(_entity_map_no_drivers(), _config(), client=client)
    assert items == []


def test_canonicalize_url_strips_query_and_fragment():
    a = canonicalize_url("https://ex.com/a?utm_source=x&y=2#frag")
    b = canonicalize_url("https://ex.com/a")
    assert a == b == "https://ex.com/a"


def test_news_store_dedups_on_canonical_url(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    item1 = NewsItem(source="a.example", title="t1", url="https://a.example/x?utm=1",
                      matched_entities=["TSLA"])
    item2 = NewsItem(source="a.example", title="t1 (reworded)", url="https://a.example/x?utm=2",
                      matched_entities=["TSLA"])
    assert store.insert_items([item1]) == 1
    assert store.insert_items([item2]) == 0  # same canonical URL -> deduped
    assert len(store.items_for_symbol("TSLA")) == 1


def test_news_store_items_for_symbol_scoped_correctly(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    store.insert_items([
        NewsItem(source="a", title="tsla news", url="https://a.example/1", matched_entities=["TSLA"]),
        NewsItem(source="a", title="nvda news", url="https://a.example/2", matched_entities=["NVDA"]),
        NewsItem(source="a", title="oil news", url="https://a.example/3",
                 matched_entities=["oil_prices", "TSLA"]),
    ])
    tsla_items = store.items_for_symbol("TSLA")
    assert {i["title"] for i in tsla_items} == {"tsla news", "oil news"}
    assert len(store.items_for_symbol("NVDA")) == 1


def test_news_poller_poll_once_persists_and_updates_health(tmp_path, monkeypatch):
    from quant_engine.data.store import Store

    db_path = tmp_path / "engine.sqlite"
    store = Store(db_path)
    news_store = NewsStore(db_path)
    config = {"data": {"db_path": str(db_path)}, "news": {"per_feed_limit": 20}}

    fake_items = [NewsItem(source="a", title="t", url="https://a.example/1", matched_entities=["TSLA"])]
    monkeypatch.setattr("quant_engine.news.ingest.fetch_all", lambda *a, **k: fake_items)

    poller = NewsPoller(config, store=store, news_store=news_store, entity_map=_entity_map_no_drivers())
    metrics = poller.poll_once()

    assert metrics["fetched"] == 1
    assert metrics["written"] == 1
    health_rows = {r["component"]: r for r in store.read_health()}
    assert health_rows["news_ingestion"]["status"] == "OK"
