"""AdvisoryReport — the advisor's output contract (Phase B).

The report merges two sources of truth:
  * Deterministic engine fields (price, regime, bias, entry, stop, target) come
    straight from the MarketSnapshot — the LLM never invents price levels.
  * Narrative fields (technical_summary, risks, news, the analyst's own
    conviction) come from the Claude analyst.

Every report carries a disclaimer and renders conviction with an explicit
"evidence strength, not a win probability" caveat (CLAUDE.md Phase B honesty
constraints).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Optional


# JSON-schema-ish description of exactly what the analyst LLM must return. Kept as
# a plain dict so it can be embedded in the prompt (and, later, an output_config
# format). The analyst returns ONLY these fields; our code supplies the rest.
ANALYST_OUTPUT_SPEC = {
    "technical_summary": "1-3 sentence plain-language read of the chart state.",
    "risks": "list of concise, specific risk strings for this setup.",
    "news": (
        "list of {headline, url, sentiment(one of positive/negative/neutral), "
        "published, impact} objects — WRITTEN news articles about THIS coin only; "
        "impact = one short sentence: WHY this news matters for the trade. "
        "Exclude video, audio/podcasts, price-only tickers, and general/world news."
    ),
    "llm_conviction": "float 0.0-1.0 — your own conviction this setup is worth acting on.",
    "stance": "one of agree / disagree / neutral vs the engine's bias.",
}


@dataclass(frozen=True)
class NewsItem:
    headline: str
    url: Optional[str]
    sentiment: str          # positive | negative | neutral
    published: Optional[str] = None
    impact: Optional[str] = None   # one line: why this matters for the trade


@dataclass(frozen=True)
class AnalystOutput:
    """What the Claude analyst returns (narrative only — no price levels)."""
    technical_summary: str
    risks: list[str]
    news: list[NewsItem]
    llm_conviction: float
    stance: str             # agree | disagree | neutral (vs engine bias)


@dataclass(frozen=True)
class AdvisoryReport:
    symbol: str
    timeframe: str
    timestamp: str
    price: float
    regime: str
    bias: str                       # LONG | SHORT | NEUTRAL (from the engine)
    entry: Optional[float]          # = price when actionable
    stop: Optional[float]           # = snapshot invalidation_level (engine)
    target: Optional[float]         # = nearest resistance/support (engine)
    conviction_pct: int             # 0-100 evidence strength (NOT win probability)
    conviction_label: str
    conviction_caveat: str
    technical_summary: str
    risks: list[str]
    news: list[NewsItem]
    stance: str
    data_quality: str               # ok | degraded
    disclaimer: str
    model: str = "dry-run"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def validate(self) -> None:
        """Enforce the honesty + integrity invariants. Raises ValueError."""
        if not 0 <= self.conviction_pct <= 100:
            raise ValueError(f"conviction_pct out of [0,100]: {self.conviction_pct}")
        if self.bias not in {"LONG", "SHORT", "NEUTRAL"}:
            raise ValueError(f"invalid bias: {self.bias}")
        if self.data_quality not in {"ok", "degraded"}:
            raise ValueError(f"invalid data_quality: {self.data_quality}")
        if not self.disclaimer.strip():
            raise ValueError("disclaimer must be present on every report")
        # The caveat must make clear the number is not a win probability.
        if "not a probability" not in self.conviction_caveat.lower() and \
           "not a win probability" not in self.conviction_caveat.lower():
            raise ValueError("conviction_caveat must disclaim win-probability meaning")
        # A non-NEUTRAL call must carry a stop the trader can act on.
        if self.bias != "NEUTRAL" and self.stop is None:
            raise ValueError("actionable bias requires a stop (invalidation) level")

    def render(self) -> str:
        """Human-readable terminal rendering."""
        lines = [
            f"═══ ADVISORY · {self.symbol} {self.timeframe} · {self.timestamp} ═══",
            f"  price {self.price}   regime {self.regime}   bias {self.bias}"
            + ("   [data: DEGRADED]" if self.data_quality == "degraded" else ""),
            f"  conviction {self.conviction_pct}% ({self.conviction_label})",
            f"    ⚠ {self.conviction_caveat}",
        ]
        if self.bias != "NEUTRAL":
            lines.append(
                f"  plan: entry {self.entry}  stop {self.stop}  target {self.target}"
            )
        lines.append(f"  read: {self.technical_summary}")
        if self.risks:
            lines.append("  risks:")
            lines += [f"    • {r}" for r in self.risks]
        if self.news:
            lines.append("  news:")
            for n in self.news:
                src = f" ({n.url})" if n.url else ""
                lines.append(f"    • [{n.sentiment}] {n.headline}{src}")
        else:
            lines.append("  news: (none surfaced)")
        lines.append(f"  model: {self.model}")
        lines.append(f"  {self.disclaimer}")
        return "\n".join(lines)
