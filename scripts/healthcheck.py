"""CLI: run all health checks, print a status table, persist results (Phase 4).

Exits non-zero if any component is DOWN. This is the engine's primary
self-verification loop (CLAUDE.md 8.3): run it after every phase or bug fix and
treat its output as ground truth for what works.

Usage:
    python scripts/healthcheck.py
"""
from __future__ import annotations

import argparse
import json

from quant_engine import load_config
from quant_engine.health.checks import run_all_checks
from quant_engine.health.logger import get_logger, setup_logging
from quant_engine.health.registry import HealthRegistry
from quant_engine.data.store import Store

_ICON = {"OK": "🟢", "DEGRADED": "🟡", "STALE": "🟡", "DOWN": "🔴"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run component health checks")
    parser.add_argument("--config", default=None)
    parser.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    setup_logging(config)
    log = get_logger("health")
    store = Store(config["data"]["db_path"])
    registry = HealthRegistry(store, config)

    results = run_all_checks(store, config)

    # Persist every result to component_health.
    for component, (status, message, metrics) in results.items():
        registry.record_status(
            component, status, metrics=metrics,
            error_msg=None if status == "OK" else message,
        )

    if args.json:
        payload = {
            c: {"status": s, "message": m, "metrics": mt}
            for c, (s, m, mt) in results.items()
        }
        print(json.dumps(payload, indent=2, default=str))
    else:
        width = max(12, max(len(c) for c in results) + 2)
        print(f"\n{'component':<{width}}{'status':<10}{'detail'}")
        print("-" * 72)
        for component, (status, message, _metrics) in results.items():
            icon = _ICON.get(status, "  ")
            print(f"{component:<{width}}{icon} {status:<7} {message}")

    down = [c for c, (s, _m, _mt) in results.items() if s == "DOWN"]
    if down:
        log.error("healthcheck: DOWN components: {}", down)
        print(f"\nFAILED — DOWN: {', '.join(down)}")
        return 1
    print("\nall components OK / DEGRADED (none DOWN)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
