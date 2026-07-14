"""Load and validate entity_map.yaml (Master Plan §22.1).

The single source of truth for symbol <-> news mapping. Adding a bStock is a
config change here, never a code change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from .. import ROOT

DEFAULT_ENTITY_MAP_PATH = ROOT / "entity_map.yaml"


@dataclass(frozen=True)
class Driver:
    name: str
    keywords: list[str]


@dataclass(frozen=True)
class Entity:
    symbol: str
    names: list[str]
    sector: str
    drivers: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class EntityMap:
    entities: dict[str, Entity]
    drivers: dict[str, Driver]

    @property
    def symbols(self) -> list[str]:
        return list(self.entities.keys())

    def symbols_for_driver(self, driver_name: str) -> list[str]:
        """Every symbol that lists this driver — how a macro headline
        (e.g. an OPEC production cut) propagates to all affected symbols
        (second-order effects, Master Plan §22.1)."""
        return [s for s, e in self.entities.items() if driver_name in e.drivers]


def load_entity_map(path: Optional[str | Path] = None) -> EntityMap:
    p = Path(path) if path is not None else DEFAULT_ENTITY_MAP_PATH
    with open(p, "r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}

    driver_raw = raw.pop("drivers", {}) or {}
    drivers = {
        name: Driver(name=name, keywords=list(spec.get("keywords") or []))
        for name, spec in driver_raw.items()
    }
    for name, d in drivers.items():
        if not d.keywords:
            raise ValueError(f"entity_map.yaml: driver {name!r} has no keywords")

    entities: dict[str, Entity] = {}
    for symbol, spec in raw.items():
        names = list((spec or {}).get("names") or [])
        if not names:
            raise ValueError(f"entity_map.yaml: symbol {symbol!r} has no names")
        symbol_drivers = list((spec or {}).get("drivers") or [])
        unknown = [d for d in symbol_drivers if d not in drivers]
        if unknown:
            raise ValueError(
                f"entity_map.yaml: symbol {symbol!r} references unknown driver(s) {unknown}"
            )
        entities[symbol] = Entity(
            symbol=symbol, names=names, sector=(spec or {}).get("sector", ""),
            drivers=symbol_drivers,
        )

    return EntityMap(entities=entities, drivers=drivers)
