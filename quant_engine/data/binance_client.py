"""Binance spot kline fetcher (CLAUDE.md 5.1).

Paginates ``/api/v3/klines`` at 1000 rows/request, throttles between calls, and
retries with exponential backoff on 429/418/5xx. Returns raw kline arrays so the
store persists exactly what Binance sent (immutability starts here).
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from ..health.logger import get_logger

# Binance interval -> milliseconds. Only the timeframes we support are listed.
_INTERVAL_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}


def interval_ms(timeframe: str) -> int:
    try:
        return _INTERVAL_MS[timeframe]
    except KeyError as exc:
        raise ValueError(f"unsupported timeframe: {timeframe}") from exc


class BinanceClient:
    """Rate-limit-aware REST client. Stateless apart from an httpx session."""

    def __init__(self, config: dict[str, Any]):
        d = config["data"]
        self.base_url: str = d["base_url"]
        self.klines_path: str = d["klines_path"]
        self.page_limit: int = d["page_limit"]
        self.timeout_s: float = d["request_timeout_s"]
        self.max_retries: int = d["max_retries"]
        self.backoff_base_s: float = d["backoff_base_s"]
        self.min_interval_s: float = d["min_request_interval_s"]
        self.log = get_logger("data")
        self._client = httpx.Client(base_url=self.base_url, timeout=self.timeout_s)
        self._last_request_ts = 0.0

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "BinanceClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def ping(self) -> bool:
        """Lightweight connectivity check used by health checks."""
        r = self._client.get("/api/v3/ping")
        r.raise_for_status()
        return True

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self.min_interval_s:
            time.sleep(self.min_interval_s - elapsed)
        self._last_request_ts = time.monotonic()

    def _get(self, params: dict[str, Any]) -> Any:
        """GET with retry/backoff. Returns parsed JSON or raises after retries."""
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            self._throttle()
            try:
                resp = self._client.get(self.klines_path, params=params)
            except httpx.HTTPError as exc:  # network-level failures
                last_exc = exc
                wait = self.backoff_base_s * (2 ** attempt)
                self.log.warning(
                    "network error, backing off {:.2f}s ({}): {}",
                    wait, attempt + 1, exc,
                )
                time.sleep(wait)
                continue

            if resp.status_code in (429, 418):  # rate limited / banned
                retry_after = float(resp.headers.get("Retry-After", 0) or 0)
                wait = max(retry_after, self.backoff_base_s * (2 ** attempt))
                self.log.warning(
                    "rate limited ({}), backing off {:.2f}s", resp.status_code, wait
                )
                time.sleep(wait)
                continue
            if resp.status_code >= 500:
                wait = self.backoff_base_s * (2 ** attempt)
                self.log.warning(
                    "server error {}, backing off {:.2f}s", resp.status_code, wait
                )
                time.sleep(wait)
                continue

            resp.raise_for_status()
            return resp.json()

        raise RuntimeError(
            f"binance request failed after {self.max_retries} retries"
        ) from last_exc

    def fetch_klines(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[list[Any]]:
        """Fetch all closed klines in [start_ms, end_ms], paginating forward.

        Only *closed* candles are returned: the still-forming candle (close_time
        in the future) is dropped so downstream never sees a repainting bar.
        """
        step = interval_ms(timeframe)
        now_ms = int(time.time() * 1000)
        cursor = start_ms
        out: list[list[Any]] = []
        self.log.info(
            "fetch started symbol={} tf={} start={} end={}",
            symbol, timeframe, start_ms, end_ms,
        )
        while cursor <= end_ms:
            batch = self._get({
                "symbol": symbol,
                "interval": timeframe,
                "startTime": cursor,
                "endTime": end_ms,
                "limit": self.page_limit,
            })
            if not batch:
                break
            # Drop the currently-forming candle (close_time in the future).
            batch = [k for k in batch if int(k[6]) <= now_ms]
            if not batch:
                break
            out.extend(batch)
            last_open = int(batch[-1][0])
            next_cursor = last_open + step
            if next_cursor <= cursor:  # safety against non-advancing pagination
                break
            cursor = next_cursor
            if len(batch) < self.page_limit:
                break  # reached the end of available data

        self.log.info(
            "fetch completed symbol={} tf={} rows={}", symbol, timeframe, len(out)
        )
        return out
