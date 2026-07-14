"""Alert delivery sinks — pluggable, one function per destination.

``console_sink`` and ``macos_popup_sink`` are real today. ``telegram_sink`` is
written now but inert until ``TELEGRAM_BOT_TOKEN`` is set — the Master Plan's
Phase 11 wants Telegram, but no bot token exists yet, so this sink degrades
to a logged no-op rather than being left unimplemented. Adding a token later
requires no router/config changes, only setting the env var.
"""
from __future__ import annotations

import os

from quant_engine.health.logger import get_logger

from .store import AlertRecord

log = get_logger("alerts")


def console_sink(alert: AlertRecord) -> None:
    print(f"🔔 [{alert.channel}] {alert.title} — {alert.message}", flush=True)
    log.info("alert channel={} symbol={} kind={} title={}",
              alert.channel, alert.symbol, alert.kind, alert.title)


def macos_popup_sink(alert: AlertRecord) -> None:
    """Native desktop notification — lifts quant_engine/advisor/notify.py's
    popup() in as a sink instead of a one-off call from scan_watchlist.py."""
    from quant_engine.advisor.notify import popup

    subtitle = f"{alert.symbol} · {alert.kind}"
    popup(alert.title, subtitle, alert.message)


def telegram_sink(alert: AlertRecord) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get(f"TELEGRAM_CHAT_ID_{alert.channel}")
    if not token or not chat_id:
        log.info(
            "telegram sink skipped for channel={} (no TELEGRAM_BOT_TOKEN / "
            "TELEGRAM_CHAT_ID_{} configured)", alert.channel, alert.channel,
        )
        return
    import httpx

    text = f"*{alert.title}*\n{alert.message}"
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
            timeout=10,
        ).raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("telegram sink failed for channel={}: {}", alert.channel, exc)


SINKS = {
    "console": console_sink,
    "macos_popup": macos_popup_sink,
    "telegram": telegram_sink,
}
