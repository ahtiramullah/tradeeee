"""Channel router — persist, then dispatch to every configured sink.

``route()`` is the single entry point both tracks call. Hard separation is
enforced at the data layer, not just by convention: every alert carries a
``channel`` ("CRYPTO" | "STOCKS"), every read (dashboard, tests) can filter by
it, and a channel's own config (thresholds, cooldown, sinks) never touches
the other's.
"""
from __future__ import annotations

import time
from typing import Any

from quant_engine.health.logger import get_logger

from .sinks import SINKS
from .store import AlertRecord as Alert
from .store import AlertStore

log = get_logger("alerts")

VALID_CHANNELS = {"CRYPTO", "STOCKS"}


def route(alert: Alert, config: dict[str, Any], store: AlertStore) -> bool:
    """Persist ``alert`` and dispatch it to its channel's sinks.

    Returns False (and does not persist or dispatch) if suppressed by the
    channel's cooldown for this exact (channel, symbol, kind) — the same
    dedup key the whole system uses. Returns True otherwise, regardless of
    whether individual sinks succeeded (a sink failure is logged, never
    raised — one broken sink must not swallow the alert record itself,
    which is already safely persisted by that point).
    """
    if alert.channel not in VALID_CHANNELS:
        raise ValueError(f"invalid alert channel {alert.channel!r}; must be one of {VALID_CHANNELS}")

    channel_cfg = config.get("alerts", {}).get(alert.channel.lower(), {})
    cooldown_s = channel_cfg.get("cooldown_seconds", 0)
    if cooldown_s:
        last_ms = store.last_fired_at_ms(alert.channel, alert.symbol, alert.kind)
        if last_ms is not None:
            age_s = (time.time() * 1000 - last_ms) / 1000
            if age_s < cooldown_s:
                log.info(
                    "alert suppressed by cooldown: channel={} symbol={} kind={} "
                    "({:.0f}s < {}s)", alert.channel, alert.symbol, alert.kind,
                    age_s, cooldown_s,
                )
                return False

    store.insert(alert)

    for name in channel_cfg.get("sinks", ["console"]):
        fn = SINKS.get(name)
        if fn is None:
            log.warning("unknown alert sink {!r} in config, skipping", name)
            continue
        try:
            fn(alert)
        except Exception as exc:  # noqa: BLE001 - one bad sink must not lose the alert
            log.warning("alert sink {!r} failed for {}/{}: {}", name, alert.symbol, alert.kind, exc)

    return True


__all__ = ["Alert", "route", "VALID_CHANNELS"]
