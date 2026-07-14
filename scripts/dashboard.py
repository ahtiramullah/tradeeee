"""Launcher for the Quant Engine web app (Phase D).

Serves the product UI (login/signup, live dashboard, research) plus the ops
health view at /ops and machine-readable /api/health (CLAUDE.md 8.4 — the ops
view moved from / to /ops when the product UI took over the root; the JSON
contract is unchanged).

Run:
    python scripts/dashboard.py        # serves on config host:port (8300)
"""
from __future__ import annotations

import uvicorn

from quant_engine import load_config
from quant_engine.webapp import create_app


def main(argv: list[str] | None = None) -> int:
    config = load_config()
    app = create_app(config)
    obs = config["observability"]
    uvicorn.run(app, host=obs["dashboard_host"], port=obs["dashboard_port"],
                log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
