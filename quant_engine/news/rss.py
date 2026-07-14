"""RSS fetch + parse (Master Plan §22.2).

Same hand-rolled ``httpx`` + ``ElementTree`` pattern as
``quant_engine/knowledge/ingest.py`` (this project deliberately has no
``feedparser`` dependency) — one Google News search-RSS query per symbol
(its primary name) and one per driver topic (its primary keyword). A
driver-sourced item's ``matched_entities`` is expanded to every symbol that
lists that driver (the second-order propagation rule, §22.1) plus the
driver's own name for traceability.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Optional
from urllib.parse import quote_plus, urlparse

import httpx

from ..health.logger import get_logger
from .store import NewsItem
from .universe import EntityMap

log = get_logger("news")

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _strip_html(text: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text or "")).strip()


def _search_url(query: str) -> str:
    return f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"


def _parse_feed(xml_text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items
    for item in root.iter("item"):
        def _get(tag: str) -> str:
            el = item.find(tag)
            return (el.text or "") if el is not None else ""
        items.append({
            "title": _strip_html(_get("title")),
            "link": _get("link"),
            "description": _strip_html(_get("description")),
            "pubDate": _get("pubDate"),
        })
    return items


def _fetch_query(client: httpx.Client, query: str) -> list[dict[str, str]]:
    try:
        resp = client.get(_search_url(query))
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("news feed fetch failed for query={!r}: {}", query, exc)
        return []
    return _parse_feed(resp.text)


def fetch_all(
    entity_map: EntityMap, config: dict[str, Any],
    client: Optional[httpx.Client] = None,
) -> list[NewsItem]:
    """One feed per symbol (primary name) + one per driver (primary keyword)."""
    nc = config["news"]
    per_feed_limit = nc.get("per_feed_limit", 20)

    owns_client = client is None
    client = client or httpx.Client(
        timeout=15, follow_redirects=True,
        headers={"User-Agent": "quant-engine-news/0.1"},
    )
    out: list[NewsItem] = []
    try:
        for symbol, entity in entity_map.entities.items():
            raw = _fetch_query(client, entity.names[0])[:per_feed_limit]
            for it in raw:
                if not it["title"] or not it["link"]:
                    continue
                out.append(NewsItem(
                    source=urlparse(it["link"]).netloc or "news.google.com",
                    title=it["title"], url=it["link"],
                    matched_entities=[symbol], published_at=it["pubDate"],
                ))

        for driver_name, driver in entity_map.drivers.items():
            affected = entity_map.symbols_for_driver(driver_name)
            if not affected:
                continue  # no symbol currently lists this driver — skip the query
            raw = _fetch_query(client, driver.keywords[0])[:per_feed_limit]
            for it in raw:
                if not it["title"] or not it["link"]:
                    continue
                out.append(NewsItem(
                    source=urlparse(it["link"]).netloc or "news.google.com",
                    title=it["title"], url=it["link"],
                    matched_entities=[driver_name, *affected], published_at=it["pubDate"],
                ))
    finally:
        if owns_client:
            client.close()

    return out
