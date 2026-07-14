"""Price-source failover chain (Phase E1) — Binance primary, Bybit fallback.

Same "try in order, log + fall back only on availability errors, raise only
if everything fails" pattern already proven live for the LLM provider chain
(``advisor/providers.py``). If Binance is unreachable, geo-blocked, or a coin
simply isn't listed there, the chain transparently tries the next exchange —
the rest of the app (Store, indicators, structure, scoring) never needs to
know which exchange actually served the candles.

Bybit was chosen as the fallback (over Kraken/Coinbase) because its spot
market uses the *same* symbol convention as Binance (``BTCUSDT``, not
``BTC-USD`` or a Kraken altname) — no symbol-translation table, no
quote-currency ambiguity, and its kline timestamps are already milliseconds
(matching Binance) rather than seconds. Its rows are normalized into the
exact raw-Binance-kline-array shape ``Store.upsert_klines`` expects, so the
immutable storage layer needs zero changes.
"""
from __future__ import annotations

import time
from typing import Any, Optional, Protocol

import httpx

from ..health.logger import get_logger
from .binance_client import BinanceClient, interval_ms

log = get_logger("data")


class ExchangeUnavailable(Exception):
    """Provider cannot serve this request — fall back to the next exchange."""


class PriceProvider(Protocol):
    name: str

    def symbol_exists(self, symbol: str, config: dict[str, Any]) -> bool: ...

    def fetch_klines(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int, config: dict[str, Any]
    ) -> list[list[Any]]:
        """Return rows in raw-Binance-kline-array shape (see Store.upsert_klines)."""
        ...


# ---------------------------------------------------------------------------
# Binance — primary, wraps the existing (untouched) BinanceClient.
# ---------------------------------------------------------------------------
class BinanceProvider:
    name = "binance"

    def symbol_exists(self, symbol: str, config: dict[str, Any]) -> bool:
        url = f"{config['data']['base_url']}/api/v3/exchangeInfo"
        try:
            resp = httpx.get(url, params={"symbol": symbol}, timeout=10)
            return resp.status_code == 200 and bool(resp.json().get("symbols"))
        except httpx.HTTPError as exc:
            raise ExchangeUnavailable(f"binance exchangeInfo unreachable: {exc}") from exc

    def fetch_klines(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int, config: dict[str, Any]
    ) -> list[list[Any]]:
        try:
            with BinanceClient(config) as client:
                return client.fetch_klines(symbol, timeframe, start_ms, end_ms)
        except (httpx.HTTPError, RuntimeError) as exc:
            # BinanceClient._get raises plain RuntimeError once its own
            # retry/backoff budget is exhausted (network/rate-limit) — that's
            # an availability failure for us too, not a bug to propagate.
            raise ExchangeUnavailable(f"binance klines unreachable: {exc}") from exc


# ---------------------------------------------------------------------------
# Bybit — fallback, free & keyless, same BTCUSDT-style symbols as Binance.
# ---------------------------------------------------------------------------
_BYBIT_INTERVAL = {
    "1m": "1", "5m": "5", "15m": "15", "1h": "60", "4h": "240",
    "1d": "D", "1w": "W",
}


class BybitProvider:
    name = "bybit"
    base_url = "https://api.bybit.com"

    def __init__(self, client: Optional[httpx.Client] = None):
        self._client = client  # injectable for tests

    def symbol_exists(self, symbol: str, config: dict[str, Any]) -> bool:
        client = self._client or httpx.Client(timeout=10)
        try:
            resp = client.get(
                f"{self.base_url}/v5/market/instruments-info",
                params={"category": "spot", "symbol": symbol},
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("retCode") == 0 and bool(data.get("result", {}).get("list"))
        except httpx.HTTPError as exc:
            raise ExchangeUnavailable(f"bybit instruments-info unreachable: {exc}") from exc
        finally:
            if self._client is None:
                client.close()

    def fetch_klines(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int, config: dict[str, Any]
    ) -> list[list[Any]]:
        interval = _BYBIT_INTERVAL.get(timeframe)
        if interval is None:
            raise ExchangeUnavailable(f"bybit: unsupported timeframe {timeframe}")
        step = interval_ms(timeframe)
        limit = min(config["data"]["page_limit"], 1000)
        out: list[list[Any]] = []
        cursor = start_ms
        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=15)
        try:
            while cursor <= end_ms:
                resp = client.get(f"{self.base_url}/v5/market/kline", params={
                    "category": "spot", "symbol": symbol, "interval": interval,
                    "start": cursor, "end": end_ms, "limit": limit,
                })
                resp.raise_for_status()
                data = resp.json()
                if data.get("retCode") != 0:
                    raise ExchangeUnavailable(f"bybit error: {data.get('retMsg')}")
                rows = data["result"]["list"]
                if not rows:
                    break
                rows.sort(key=lambda r: int(r[0]))  # bybit returns newest-first
                out.extend(rows)
                next_cursor = int(rows[-1][0]) + step
                if next_cursor <= cursor:
                    break
                cursor = next_cursor
                if len(rows) < limit:
                    break
        except httpx.HTTPError as exc:
            raise ExchangeUnavailable(f"bybit klines unreachable: {exc}") from exc
        finally:
            if owns_client:
                client.close()

        now_ms = int(time.time() * 1000)
        normalized = []
        for r in out:
            open_time = int(r[0])
            close_time = open_time + step - 1
            if close_time > now_ms:
                continue  # drop the still-forming candle, mirrors BinanceClient
            o, h, l, c, vol = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
            quote_vol = float(r[6]) if len(r) > 6 else vol * c
            normalized.append([open_time, o, h, l, c, vol, close_time, quote_vol, 0])
        return normalized


_PROVIDER_CLASSES: dict[str, type] = {
    "binance": BinanceProvider,
    "bybit": BybitProvider,
}


def build_chain(config: dict[str, Any]) -> list[PriceProvider]:
    """Instantiate the configured exchange chain, in priority order."""
    entries = config.get("data", {}).get("exchanges") or [{"name": "binance"}]
    chain = []
    for entry in entries:
        cls = _PROVIDER_CLASSES.get(entry["name"])
        if cls is None:
            raise ValueError(f"unknown exchange provider: {entry['name']}")
        chain.append(cls())
    return chain


def resolve_symbol_chain(
    symbol: str, chain: list[PriceProvider], config: dict[str, Any]
) -> Optional[str]:
    """Return the name of the first exchange that lists ``symbol``, or None."""
    failures: list[str] = []
    for provider in chain:
        try:
            if provider.symbol_exists(symbol, config):
                return provider.name
        except ExchangeUnavailable as exc:
            log.warning("{} unavailable while resolving {}: {}", provider.name, symbol, exc)
            failures.append(f"{provider.name}: {exc}")
    return None


def fetch_klines_chain(
    symbol: str, timeframe: str, start_ms: int, end_ms: int,
    chain: list[PriceProvider], config: dict[str, Any],
) -> tuple[list[list[Any]], str]:
    """Try each exchange in order; return (rows, provider_name) from the first
    that serves data. Raises RuntimeError naming every failure if all fail.
    """
    failures: list[str] = []
    for provider in chain:
        try:
            rows = provider.fetch_klines(symbol, timeframe, start_ms, end_ms, config)
            if failures:
                log.warning("fell back to {} for {} after: {}",
                            provider.name, symbol, "; ".join(failures))
            return rows, provider.name
        except ExchangeUnavailable as exc:
            log.warning("{} unavailable for {}: {} — trying next exchange",
                        provider.name, symbol, exc)
            failures.append(f"{provider.name}: {exc}")
    raise RuntimeError(
        f"no exchange available for {symbol}/{timeframe} — " + "; ".join(failures)
    )


# ---------------------------------------------------------------------------
# Symbol list — for the dashboard's coin search dropdown (Phase G3). Every
# coin listed here is something ``resolve_symbol`` can actually serve.
# ---------------------------------------------------------------------------
_symbol_list_cache: tuple[float, list[dict[str, str]]] | None = None


def list_symbols(
    config: dict[str, Any], client: Optional[httpx.Client] = None
) -> list[dict[str, str]]:
    """All tradable ``{symbol, base}`` USDT pairs on Binance, cached ~24h.

    Used purely to populate the search dropdown — a coin missing from this
    list (e.g. Binance-down, or it's Bybit-only) can still usually resolve
    via ``resolve_symbol``'s exchange chain; this is a convenience list, not
    the source of truth for what's tradable.
    """
    global _symbol_list_cache
    ttl_s = config.get("webapp", {}).get("symbol_list_cache_hours", 24) * 3600
    if _symbol_list_cache and (time.time() - _symbol_list_cache[0]) < ttl_s:
        return _symbol_list_cache[1]

    owns = client is None
    client = client or httpx.Client(timeout=15)
    try:
        resp = client.get(f"{config['data']['base_url']}/api/v3/exchangeInfo")
        resp.raise_for_status()
        data = resp.json()
        quote = config["research"]["quote_asset"]
        symbols = sorted(
            (
                {"symbol": s["symbol"], "base": s["baseAsset"]}
                for s in data.get("symbols", [])
                if s.get("quoteAsset") == quote and s.get("status") == "TRADING"
            ),
            key=lambda s: s["symbol"],
        )
        _symbol_list_cache = (time.time(), symbols)
        return symbols
    except httpx.HTTPError as exc:
        log.warning("symbol list unavailable: {}", exc)
        return _symbol_list_cache[1] if _symbol_list_cache else []
    finally:
        if owns:
            client.close()
