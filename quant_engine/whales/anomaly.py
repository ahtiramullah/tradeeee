"""Whale-volume anomaly detection vs. a trailing baseline (Phase F).

"Anomaly" = current window's total whale notional exceeds ``multiplier`` times
the historical mean notional per same-size window, over the trailing
``lookback_days``. A cold start with no history never fires a false anomaly —
"nothing to compare against" is not "3x more than zero."
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

from .pressure import compute_pressure, window_seconds
from .store import WhaleEvent, WhaleStore


@dataclass(frozen=True)
class AnomalyResult:
    window: str
    current_notional: float
    baseline_mean: Optional[float]   # None when there's no trailing history
    multiplier: float
    is_anomaly: bool
    pressure: Optional[float]        # current window's pressure score

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": self.window, "current_notional": self.current_notional,
            "baseline_mean": self.baseline_mean, "multiplier": self.multiplier,
            "is_anomaly": self.is_anomaly, "pressure": self.pressure,
        }


def _bucket_mean_notional(
    events: list[WhaleEvent], window_secs: int
) -> Optional[float]:
    """Mean total notional per non-overlapping ``window_secs`` bucket, counting
    only buckets that actually had whale activity.

    Whale trades are sparse — most windows in a 7-day lookback have none at
    all. Averaging across those empty windows too would push the baseline
    toward zero, so *any* whale trade after a quiet stretch would look like
    "infinity x the baseline" and fire every time — useless. Instead this
    answers "when whales ARE active, how big is a typical burst" — an anomaly
    is then a burst *larger than normal whale activity*, not merely presence.
    """
    if not events:
        return None
    df = pd.DataFrame({"t": [e.event_time for e in events],
                       "n": [e.notional_usd for e in events]})
    df["t"] = pd.to_datetime(df["t"], unit="ms", utc=True)
    bucketed = df.set_index("t")["n"].resample(f"{window_secs}s").sum()
    active = bucketed[bucketed > 0]
    if active.empty:
        return None
    return float(active.mean())


def detect_anomaly(
    store: WhaleStore, symbol: str, window: str, config: dict[str, Any],
    now_ms: Optional[int] = None,
) -> AnomalyResult:
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    secs = window_seconds(window)
    ac = config["whales"]["anomaly"]
    lookback_ms = ac["lookback_days"] * 86_400_000

    current_events = store.events_since(symbol, now_ms - secs * 1000, now_ms)
    current = compute_pressure(current_events, now_ms, window)

    hist_start = now_ms - lookback_ms - secs * 1000
    hist_end = now_ms - secs * 1000   # excludes the still-forming current window
    history = store.events_since(symbol, hist_start, hist_end)
    baseline_mean = _bucket_mean_notional(history, secs)

    multiplier = ac["multiplier"]
    is_anomaly = (
        baseline_mean is not None and baseline_mean > 0
        and current.total_notional > multiplier * baseline_mean
    )

    return AnomalyResult(
        window=window, current_notional=current.total_notional,
        baseline_mean=baseline_mean, multiplier=multiplier,
        is_anomaly=is_anomaly, pressure=current.pressure,
    )
