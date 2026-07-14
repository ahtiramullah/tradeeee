"""Structured JSON logging (CLAUDE.md 8.1).

loguru with two sinks: a rotating JSONL file for machines and a human-readable
console line. Every log call should pass ``component`` and ``event`` via
``logger.bind(...)`` or the ``extra=`` kwarg so the JSON stays queryable.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from loguru import logger

_CONFIGURED = False


def setup_logging(config: dict[str, Any]) -> "logger.__class__":
    """Idempotently configure the global loguru logger and return it.

    Safe to call from every CLI entrypoint; only the first call installs sinks.
    """
    global _CONFIGURED
    if _CONFIGURED:
        return logger

    obs = config["observability"]
    log_file = Path(obs["log_file"])
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logger.remove()

    # Human console sink.
    logger.add(
        sys.stderr,
        level=obs.get("console_level", "INFO"),
        format=(
            "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | "
            "<cyan>{extra[component]}</cyan> | {message}"
        ),
        filter=_ensure_component,
        backtrace=False,
        diagnose=False,
    )

    # Machine JSONL sink (one JSON object per line via serialize=True).
    logger.add(
        str(log_file),
        level="DEBUG",
        rotation=f"{obs.get('log_rotation_mb', 10)} MB",
        serialize=True,
        filter=_ensure_component,
        enqueue=True,
    )

    _CONFIGURED = True
    logger.bind(component="engine", event="logging_configured").info(
        "logging configured -> {}", log_file
    )
    return logger


def _ensure_component(record: dict[str, Any]) -> bool:
    """Guarantee a ``component`` key exists so format strings never KeyError."""
    record["extra"].setdefault("component", "engine")
    return True


def get_logger(component: str):
    """Return a logger bound to a component name (data/indicators/...)."""
    return logger.bind(component=component)
