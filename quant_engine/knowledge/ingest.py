"""Ingest clean, coin-specific TEXT news into the knowledge base (Phase B2/C1).

Sources are RSS *article* feeds from reputable crypto outlets — written articles
only, so video/audio/podcast clutter is excluded by construction. Each item is
kept only if it actually mentions the coin (symbol or name), stripped of HTML,
and upserted with content-hash dedup. This is the persistent counterpart to the
live web_search feed the analyst uses.

Feed list and coin-name map live in config (``knowledge.ingest.feeds`` /
``knowledge.coin_names``) — no magic values in code.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from ..health.logger import get_logger
from .vector_store import KnowledgeStore

log = get_logger("knowledge")

# Fallbacks when config omits knowledge.ingest.feeds / knowledge.coin_names.
DEFAULT_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
    "https://decrypt.co/feed",
]
DEFAULT_COIN_NAMES = {
    "BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "BNB": "BNB",
    "XRP": "XRP", "ADA": "Cardano", "DOGE": "Dogecoin", "AVAX": "Avalanche",
    "LINK": "Chainlink", "MATIC": "Polygon", "DOT": "Polkadot", "LTC": "Litecoin",
}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def feeds_from(config: dict[str, Any]) -> list[str]:
    return config["knowledge"]["ingest"].get("feeds") or DEFAULT_FEEDS


def coin_names_from(config: dict[str, Any]) -> dict[str, str]:
    return config["knowledge"].get("coin_names") or DEFAULT_COIN_NAMES


def base_asset(symbol: str) -> str:
    """BTCUSDT -> BTC (strip common quote assets)."""
    for quote in ("USDT", "USDC", "BUSD", "USD", "FDUSD"):
        if symbol.endswith(quote):
            return symbol[: -len(quote)]
    return symbol


def _strip_html(text: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text or "")).strip()


def _mentions(text: str, base: str, name: Optional[str]) -> bool:
    hay = text.lower()
    if re.search(rf"\b{re.escape(base.lower())}\b", hay):
        return True
    if name and name.lower() in hay:
        return True
    return False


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
            "title": _get("title"),
            "link": _get("link"),
            "description": _strip_html(_get("description")),
            "pubDate": _get("pubDate"),
        })
    return items


def ingest_symbol(
    symbol: str, store: KnowledgeStore, config: dict[str, Any],
    client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """Fetch feeds, keep text articles mentioning the coin, upsert.

    Returns metrics including per-source match counts (``by_source``) so it's
    always visible where the knowledge is coming from.
    """
    ic = config["knowledge"]["ingest"]
    base = base_asset(symbol)
    name = coin_names_from(config).get(base)
    limit = ic["per_symbol_limit"]

    owns_client = client is None
    client = client or httpx.Client(
        timeout=15, follow_redirects=True,
        headers={"User-Agent": "quant-engine/0.1"},
    )
    records: list[dict[str, Any]] = []
    by_source: dict[str, int] = {}
    try:
        for feed_url in feeds_from(config):
            try:
                resp = client.get(feed_url)
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("feed fetch failed {}: {}", feed_url, exc)
                continue
            source = urlparse(feed_url).netloc
            for it in _parse_feed(resp.text):
                blob = f"{it['title']}. {it['description']}".strip()
                if not it["title"] or not _mentions(blob, base, name):
                    continue
                records.append({
                    "symbol": symbol,
                    "text": blob[: ic["chunk_chars"]],
                    "url": it["link"],
                    "source": source,
                    "published_at": it["pubDate"],
                    "kind": "news",  # text article only
                })
                by_source[source] = by_source.get(source, 0) + 1
                if len(records) >= limit:
                    break
            if len(records) >= limit:
                break
    finally:
        if owns_client:
            client.close()

    added = store.upsert(records)
    log.info("ingest symbol={} matched={} added={}", symbol, len(records), added)
    return {"symbol": symbol, "matched": len(records), "added": added,
            "total": store.count(symbol), "by_source": by_source}


def ingest_all(config: dict[str, Any], symbols: Optional[list[str]] = None) -> list[dict]:
    store = KnowledgeStore(config)
    syms = symbols or config["symbols"]
    return [ingest_symbol(s, store, config) for s in syms]
