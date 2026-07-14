"""Component health registry (CLAUDE.md 8.2).

Each component writes its row on every run via ``record_success`` /
``record_error`` / ``record_status``. Status values: OK, DEGRADED, DOWN, STALE.
Rows are persisted in the ``component_health`` SQLite table by the Store.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from ..data.store import Store
from .logger import get_logger

VALID_STATUS = {"OK", "DEGRADED", "DOWN", "STALE"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class HealthRegistry:
    """Writes/reads component health rows. No global state; takes a Store."""

    def __init__(self, store: Store, config: dict[str, Any]):
        self.store = store
        self.config = config
        self.log = get_logger("health")

    def record_status(
        self,
        component: str,
        status: str,
        *,
        metrics: Optional[dict[str, Any]] = None,
        error_msg: Optional[str] = None,
    ) -> dict[str, Any]:
        if status not in VALID_STATUS:
            raise ValueError(f"invalid status {status!r}; must be one of {VALID_STATUS}")
        now = _now_iso()
        is_ok = status == "OK"
        is_err = status == "DOWN"
        record = {
            "component": component,
            "status": status,
            "last_success_at": now if is_ok else None,
            "last_error_at": now if is_err else None,
            "last_error_msg": error_msg,
            "metrics_json": json.dumps(metrics or {}, default=str),
            "updated_at": now,
        }
        self.store.upsert_health(record)
        level = "info" if is_ok else "warning" if status in {"DEGRADED", "STALE"} else "error"
        getattr(self.log, level)(
            "component={} status={} {}", component, status, error_msg or ""
        )
        return record

    def record_success(
        self, component: str, metrics: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        return self.record_status(component, "OK", metrics=metrics)

    def record_degraded(
        self, component: str, reason: str, metrics: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        return self.record_status(
            component, "DEGRADED", metrics=metrics, error_msg=reason
        )

    def record_stale(
        self, component: str, reason: str, metrics: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        return self.record_status(component, "STALE", metrics=metrics, error_msg=reason)

    def record_error(
        self, component: str, error_msg: str, metrics: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        return self.record_status(
            component, "DOWN", metrics=metrics, error_msg=error_msg
        )

    def read_all(self) -> list[dict[str, Any]]:
        return self.store.read_health()
