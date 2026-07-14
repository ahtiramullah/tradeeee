"""CoinGecko client — authentic coin info for the research card (Phase C1).

Free, keyless API: current price, market cap, rank, 24h change, and the coin's
own description. Cached for ``research.coingecko.cache_seconds`` to respect the
public rate limit; every call degrades to ``None`` on failure so the research
page never breaks because CoinGecko is down.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Optional

import httpx

from ..health.logger import get_logger

log = get_logger("knowledge")

_cache: dict[str, tuple[float, Any]] = {}


@dataclass(frozen=True)
class CoinInfo:
    id: str
    symbol: str            # base asset, e.g. "BTC"
    name: str
    current_price: Optional[float]
    market_cap: Optional[float]
    market_cap_rank: Optional[int]
    change_24h_pct: Optional[float]
    description: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GlobalMarket:
    """Is this coin's move coin-specific, or is the whole market moving?"""
    btc_dominance_pct: float
    total_market_cap_usd: float
    market_cap_change_24h_pct: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _cached(key: str, ttl: float):
    hit = _cache.get(key)
    if hit and (time.time() - hit[0]) < ttl:
        return hit[1]
    return None


def _remember(key: str, value: Any) -> Any:
    _cache[key] = (time.time(), value)
    return value


def _get_json(client: httpx.Client, url: str, params: dict) -> Any:
    resp = client.get(url, params=params)
    resp.raise_for_status()
    return resp.json()


def coin_info(
    base: str, config: dict[str, Any], client: Optional[httpx.Client] = None
) -> Optional[CoinInfo]:
    """Look up a base asset (e.g. "BTC") on CoinGecko. None on any failure."""
    cg = config["research"]["coingecko"]
    ttl = cg["cache_seconds"]
    key = f"coininfo:{base.upper()}"
    hit = _cached(key, ttl)
    if hit is not None:
        return hit

    owns = client is None
    client = client or httpx.Client(
        timeout=10, follow_redirects=True,
        headers={"User-Agent": "quant-engine/0.1"},
    )
    try:
        # 1. Resolve symbol -> coin id, preferring the highest-market-cap match
        #    (symbol collisions are common on CoinGecko).
        markets = _get_json(client, f"{cg['base_url']}/coins/markets", {
            "vs_currency": "usd", "symbols": base.lower(), "per_page": 1,
        })
        if not markets:
            return _remember(key, None)
        m = markets[0]

        # 2. Coin description (separate endpoint).
        description = ""
        try:
            detail = _get_json(client, f"{cg['base_url']}/coins/{m['id']}", {
                "localization": "false", "tickers": "false",
                "market_data": "false", "community_data": "false",
                "developer_data": "false", "sparkline": "false",
            })
            description = (detail.get("description", {}).get("en") or "").strip()
        except httpx.HTTPError:
            pass  # description is nice-to-have

        info = CoinInfo(
            id=m["id"],
            symbol=base.upper(),
            name=m.get("name") or base.upper(),
            current_price=m.get("current_price"),
            market_cap=m.get("market_cap"),
            market_cap_rank=m.get("market_cap_rank"),
            change_24h_pct=m.get("price_change_percentage_24h"),
            description=description[: cg["description_chars"]],
        )
        return _remember(key, info)
    except httpx.HTTPError as exc:
        log.warning("coingecko lookup failed for {}: {}", base, exc)
        return None
    finally:
        if owns:
            client.close()


def global_market(
    config: dict[str, Any], client: Optional[httpx.Client] = None
) -> Optional[GlobalMarket]:
    """BTC dominance + total market cap — market-wide context, not per-coin.

    Answers "is this coin's move real, or is everything just moving together"
    (especially useful for altcoins). None on any failure.
    """
    cg = config["research"]["coingecko"]
    ttl = cg["cache_seconds"]
    key = "global_market"
    hit = _cached(key, ttl)
    if hit is not None:
        return hit

    owns = client is None
    client = client or httpx.Client(
        timeout=10, follow_redirects=True,
        headers={"User-Agent": "quant-engine/0.1"},
    )
    try:
        data = _get_json(client, f"{cg['base_url']}/global", {})["data"]
        result = GlobalMarket(
            btc_dominance_pct=float(data["market_cap_percentage"]["btc"]),
            total_market_cap_usd=float(data["total_market_cap"]["usd"]),
            market_cap_change_24h_pct=float(data["market_cap_change_percentage_24h_usd"]),
        )
        return _remember(key, result)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("coingecko global lookup failed: {}", exc)
        return None
    finally:
        if owns:
            client.close()
