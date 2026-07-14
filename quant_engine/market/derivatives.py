"""Funding rate + open interest — crowded-trade / squeeze risk (Phase E2).

Free, keyless: Binance USDM Futures ``premiumIndex`` (funding rate) and
``openInterest``. The single most crypto-specific predictive signal missing
from the engine before this phase — extreme/expensive funding often precedes
a reversal (over-leveraged longs or shorts get squeezed). Most small-cap alts
have no perpetual contract at all; that's normal and returns ``None``, not
an error.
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
class DerivativesInfo:
    symbol: str
    funding_rate_pct: float     # e.g. 0.0058 means 0.0058%
    next_funding_time: Optional[int]
    open_interest: Optional[float]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def funding_and_oi(
    symbol: str, config: dict[str, Any], client: Optional[httpx.Client] = None
) -> Optional[DerivativesInfo]:
    """Funding rate + open interest for ``symbol``'s USDM perpetual, if any."""
    mc = config.get("market", {}).get("derivatives", {})
    ttl = mc.get("cache_seconds", 300)
    key = f"deriv:{symbol}"
    hit = _cache.get(key)
    if hit and (time.time() - hit[0]) < ttl:
        return hit[1]

    base_url = mc.get("fapi_base_url", "https://fapi.binance.com")
    owns = client is None
    client = client or httpx.Client(timeout=10)
    try:
        premium = client.get(f"{base_url}/fapi/v1/premiumIndex", params={"symbol": symbol})
        if premium.status_code == 400:
            _cache[key] = (time.time(), None)  # confirmed: no perpetual market
            return None
        premium.raise_for_status()
        p = premium.json()

        oi_value: Optional[float] = None
        try:
            oi_resp = client.get(f"{base_url}/fapi/v1/openInterest", params={"symbol": symbol})
            if oi_resp.status_code == 200:
                oi_value = float(oi_resp.json()["openInterest"])
        except (httpx.HTTPError, KeyError, ValueError):
            pass  # open interest is a bonus field; funding rate alone is still useful

        result = DerivativesInfo(
            symbol=symbol,
            funding_rate_pct=float(p["lastFundingRate"]) * 100,
            next_funding_time=p.get("nextFundingTime"),
            open_interest=oi_value,
        )
        _cache[key] = (time.time(), result)
        return result
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("derivatives unavailable for {}: {}", symbol, exc)
        return None
    finally:
        if owns:
            client.close()
