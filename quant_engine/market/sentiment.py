"""Fear & Greed Index — market-wide sentiment (Phase E2).

Free, keyless: alternative.me aggregates volatility, momentum, social media,
dominance, and surveys into one 0-100 number. Widely watched by crypto
traders as a quick contrarian-sentiment read. Cached ~30 min since the index
itself only updates once a day.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Optional

import httpx

from ..health.logger import get_logger

log = get_logger("market")

_cache: dict[str, tuple[float, Any]] = {}


@dataclass(frozen=True)
class FearGreed:
    value: int                  # 0-100
    classification: str         # "Extreme Fear" .. "Extreme Greed"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def fear_greed(
    config: dict[str, Any], client: Optional[httpx.Client] = None
) -> Optional[FearGreed]:
    """Latest Fear & Greed reading, or None if the API is unreachable."""
    mc = config.get("market", {}).get("fear_greed", {})
    ttl = mc.get("cache_seconds", 1800)
    key = "fear_greed"
    hit = _cache.get(key)
    if hit and (time.time() - hit[0]) < ttl:
        return hit[1]

    owns = client is None
    client = client or httpx.Client(timeout=10)
    try:
        resp = client.get(mc.get("url", "https://api.alternative.me/fng/"),
                          params={"limit": 1})
        resp.raise_for_status()
        item = resp.json()["data"][0]
        result = FearGreed(
            value=int(item["value"]),
            classification=item["value_classification"],
        )
        _cache[key] = (time.time(), result)
        return result
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as exc:
        log.warning("fear_greed unavailable: {}", exc)
        return None
    finally:
        if owns:
            client.close()
