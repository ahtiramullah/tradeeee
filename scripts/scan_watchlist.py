"""CLI: scan the watchlist and pop up an alert on high-conviction setups (Phase B3).

Runs the advisor across configured symbols (cheap scan model) and fires a desktop
popup for any coin whose conviction clears the configured threshold — the
"let me know when to jump in" flow. No Telegram.

Usage:
    python scripts/scan_watchlist.py --timeframe 1h
    python scripts/scan_watchlist.py --timeframe 1h --dry-run   # offline, deterministic
"""
from __future__ import annotations

import argparse

from common.alerts import Alert, AlertStore, route
from quant_engine import load_config
from quant_engine.advisor.analyst import build_advisory
from quant_engine.data.store import Store
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry
from quant_engine.pipeline import latest_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan watchlist; popup on high conviction")
    parser.add_argument("--timeframe", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("advisor")
    store = Store(config["data"]["db_path"])
    registry = HealthRegistry(store, config)
    alert_store = AlertStore(config["data"]["db_path"])

    threshold = config["advisor"]["confidence"]["alert_threshold"]

    alerts = 0
    last_mode = "dry-run"
    print(f"{'symbol':<10}{'bias':<9}{'conv':>5}  alert")
    print("-" * 34)
    for symbol in config["symbols"]:
        try:
            snap, dq = latest_snapshot(store, symbol, args.timeframe, config)
            report = build_advisory(
                snap, dq, config, dry_run=args.dry_run, purpose="scan"
            )
            last_mode = report.model
        except Exception as exc:  # noqa: BLE001
            log.warning("scan skipped {}: {}", symbol, exc)
            print(f"{symbol:<10}{'—':<9}{'—':>5}  (skipped)")
            continue

        fired = ""
        if report.conviction_pct >= threshold and report.bias != "NEUTRAL":
            title = f"{report.symbol} {report.bias} · {report.conviction_pct}%"
            message = (
                f"entry {report.entry} · stop {report.stop} · target {report.target}"
                if report.bias != "NEUTRAL" else report.technical_summary
            )
            fired_ok = route(
                Alert(
                    channel="CRYPTO", symbol=report.symbol, kind="confluence",
                    title=title, message=message,
                    payload={"timeframe": report.timeframe, "regime": report.regime,
                             "conviction_pct": report.conviction_pct, "bias": report.bias},
                ),
                config, alert_store,
            )
            if fired_ok:
                alerts += 1
                fired = "🔔"
            else:
                fired = "(cooldown)"
        print(f"{symbol:<10}{report.bias:<9}{report.conviction_pct:>4}%  {fired}")

    registry.record_success("advisor", metrics={
        "scanned": len(config["symbols"]), "alerts": alerts,
        "threshold": threshold, "mode": last_mode,
    })
    print(f"\n{alerts} alert(s) at/above conviction {threshold}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
