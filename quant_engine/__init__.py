"""Crypto Quant Signal Engine — deterministic market-snapshot engine (PoC).

Public surface is intentionally small; import submodules directly for internals.
No module keeps global state — every function takes an explicit config dict
(CLAUDE.md section 9).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

__version__ = "0.1.0"

# Repository root = parent of this package directory.
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config.yaml"


def _load_env() -> None:
    """Load repo-root .env into the process env, if python-dotenv is present.

    Keeps API keys (ANTHROPIC_API_KEY, VOYAGE_API_KEY) out of the shell profile
    and out of code. Optional: the base engine runs fine without the dep or file.
    Existing environment variables are not overridden.
    """
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / ".env", override=False)


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load config.yaml into a plain dict (and .env into the environment).

    Passing config around explicitly (rather than importing a singleton) keeps
    modules pure and testable. Callers may override the path for tests.
    """
    _load_env()
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    with open(cfg_path, "r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    _validate_config(cfg)
    return cfg


def _validate_config(cfg: dict[str, Any]) -> None:
    """Fail fast on the invariants the rest of the engine relies on."""
    weights = cfg["scoring"]["weights"]
    total = sum(weights.values())
    if abs(total - 1.0) > 1e-9:
        raise ValueError(
            f"scoring.weights must sum to 1.0 (got {total:.6f}): {weights}"
        )
    if not cfg["symbols"]:
        raise ValueError("config.symbols is empty")
    if not cfg["timeframes"]:
        raise ValueError("config.timeframes is empty")
    providers = cfg.get("advisor", {}).get("providers")
    if providers is not None:
        if not providers:
            raise ValueError("advisor.providers must not be empty")
        known = {"anthropic", "gemini"}
        for p in providers:
            if p.get("name") not in known:
                raise ValueError(f"unknown advisor provider: {p.get('name')} (known: {known})")
            if not p.get("model") or not p.get("scan_model"):
                raise ValueError(f"advisor provider {p.get('name')} needs model + scan_model")
    exchanges = cfg.get("data", {}).get("exchanges")
    if exchanges is not None:
        if not exchanges:
            raise ValueError("data.exchanges must not be empty")
        known_ex = {"binance", "bybit"}
        for e in exchanges:
            if e.get("name") not in known_ex:
                raise ValueError(f"unknown exchange provider: {e.get('name')} (known: {known_ex})")
    whales = cfg.get("whales")
    if whales is not None and whales.get("enabled"):
        if not whales.get("windows"):
            raise ValueError("whales.windows must not be empty")
        if not whales.get("outcomes", {}).get("return_horizons_minutes"):
            raise ValueError("whales.outcomes.return_horizons_minutes must not be empty")


__all__ = ["load_config", "ROOT", "DEFAULT_CONFIG_PATH", "__version__"]
