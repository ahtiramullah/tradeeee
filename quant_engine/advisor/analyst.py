"""The Claude analyst (CLAUDE.md Phase B1).

Takes a deterministic MarketSnapshot plus (optionally) retrieved coin news, asks
Claude for a narrative read + risks + a clean text-news digest + its own
conviction, then assembles an AdvisoryReport. Price levels (entry/stop/target)
are taken from the snapshot — the LLM explains them, it does not invent them.

A ``dry_run`` path returns a deterministic report with no API call, so the whole
pipeline (and its honesty guarantees) is testable without spending tokens.

Design note: we ask for JSON in the prompt and parse it robustly rather than
using ``output_config.format``, to stay compatible with the ``web_search`` server
tool without a live round-trip to verify the combination. Structured outputs are
a later hardening.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from ..data.quality import DataQuality
from ..snapshot import MarketSnapshot
from .confidence import conviction
from .report import AdvisoryReport, AnalystOutput, NewsItem, ANALYST_OUTPUT_SPEC

_SYSTEM = """\
You are a disciplined crypto trading analyst. You are given a DETERMINISTIC market
snapshot (indicators, regime, support/resistance, a confluence score, and an
invalidation level) computed by a trustworthy quant engine. Your job is to explain
the setup, surface concrete RISKS, and gather CLEAN, coin-specific NEWS.

Hard rules:
- You are decision-support, not a signal service. Never promise profit or certainty.
- Do NOT invent or change price levels. The engine owns entry/stop/target.
- NEWS must be WRITTEN articles about the specific coin only. Exclude videos,
  audio/podcasts, price-only tickers, sponsored posts, and general/world news.
  If a result is off-topic or not a text article, drop it — do not include it.
- Be specific and brief. Risks should be actionable, not generic platitudes.
- Your llm_conviction is your honest read of setup quality in [0,1]; it is NOT a
  probability the trade wins.

If WHALE ACTIVITY context is provided, it is exchange-side aggregated-trade data
(large aggTrade prints on Binance), not a signal on its own. Interpret it like this:
- "Pressure" is (buy notional - sell notional) / total notional over a rolling
  window, in [-1, 1]. Strong aggressive buying/selling by large traders, but takers
  can be wrong — treat it as one input, not a conclusion.
- Compare whale pressure to recent price action: whale buying while price falls
  (or selling while price rises) is a DIVERGENCE worth flagging as a risk or a
  reason for caution, not automatically bullish/bearish.
- An "ANOMALY" flag means this window's whale volume is several times the recent
  baseline — unusually large or clustered activity, not a guaranteed reversal or
  continuation. Mention it as elevated conviction/risk context, never as a signal.
- If no whale activity is reported, say nothing about it — do not speculate.

Return ONLY a single JSON object with exactly these fields:
%s
No prose outside the JSON.""" % json.dumps(ANALYST_OUTPUT_SPEC, indent=2)


def _target_for(snap: MarketSnapshot) -> Optional[float]:
    if snap.bias == "LONG":
        return snap.structure.nearest_resistance
    if snap.bias == "SHORT":
        return snap.structure.nearest_support
    return None


def _assemble(
    snap: MarketSnapshot,
    dq: DataQuality,
    out: AnalystOutput,
    config: dict[str, Any],
    model: str,
) -> AdvisoryReport:
    pct, lbl, caveat = conviction(snap.confluence_score, out.llm_conviction, config)
    entry = snap.price if snap.bias != "NEUTRAL" else None
    report = AdvisoryReport(
        symbol=snap.symbol,
        timeframe=snap.timeframe,
        timestamp=snap.timestamp,
        price=snap.price,
        regime=snap.regime,
        bias=snap.bias,
        entry=entry,
        stop=snap.invalidation_level,
        target=_target_for(snap),
        conviction_pct=pct,
        conviction_label=lbl,
        conviction_caveat=caveat,
        technical_summary=out.technical_summary,
        risks=out.risks,
        news=out.news,
        stance=out.stance,
        data_quality=dq.quality,
        disclaimer=config["advisor"]["disclaimer"].strip(),
        model=model,
    )
    report.validate()
    return report


# ---------------------------------------------------------------------------
# Dry-run (no API) — deterministic narrative derived from the snapshot.
# ---------------------------------------------------------------------------
def _dry_run_output(snap: MarketSnapshot, dq: DataQuality) -> AnalystOutput:
    risks: list[str] = []
    if snap.regime == "RANGING":
        risks.append("Regime is RANGING — breakout entries frequently fail; expect chop.")
    if snap.regime == "HIGH_VOL":
        risks.append("HIGH_VOL regime — wide stops and slippage; size down.")
    if snap.indicators.atr_pct and snap.indicators.atr_pct > 3:
        risks.append(f"Elevated ATR ({snap.indicators.atr_pct:.1f}%) — volatile, wider risk.")
    if dq.quality == "degraded":
        risks.append("Underlying data is DEGRADED (stale/gappy) — treat this read with caution.")
    if snap.bias == "NEUTRAL":
        risks.append("No actionable bias — engine sees no confluent setup right now.")
    if not risks:
        risks.append("Standard market risk — the setup can invalidate at the stop level.")

    rsi = snap.indicators.rsi_14
    rsi_str = f"{rsi:.1f}" if rsi is not None else "n/a"
    summary = (
        f"{snap.regime} regime, engine bias {snap.bias} with confluence "
        f"{snap.confluence_score:.2f}. RSI {rsi_str}, "
        f"MACD {snap.indicators.macd_state}, EMA {snap.indicators.ema_alignment}."
    )
    return AnalystOutput(
        technical_summary=summary,
        risks=risks,
        news=[],  # dry-run does not fetch news
        llm_conviction=snap.confluence_score,  # anchor to the engine
        stance="agree",
    )


# ---------------------------------------------------------------------------
# Live path
# ---------------------------------------------------------------------------
def _extract_json(text: str) -> dict[str, Any]:
    """Best-effort parse of a JSON object from model text."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        return json.loads(m.group(0))
    raise ValueError("no JSON object found in analyst response")


def _parse_output(data: dict[str, Any], snap: MarketSnapshot) -> AnalystOutput:
    news = []
    for n in data.get("news", []) or []:
        headline = (n.get("headline") or "").strip()
        if not headline:
            continue  # drop empty / malformed items
        news.append(NewsItem(
            headline=headline,
            url=n.get("url"),
            sentiment=(n.get("sentiment") or "neutral").lower(),
            published=n.get("published"),
            impact=(n.get("impact") or "").strip() or None,
        ))
    try:
        llm_conv = float(data.get("llm_conviction"))
    except (TypeError, ValueError):
        llm_conv = snap.confluence_score
    risks = [str(r).strip() for r in (data.get("risks") or []) if str(r).strip()]
    return AnalystOutput(
        technical_summary=(data.get("technical_summary") or "").strip()
        or "No summary returned.",
        risks=risks or ["Standard market risk — setup can invalidate at the stop."],
        news=news,
        llm_conviction=llm_conv,
        stance=(data.get("stance") or "neutral").lower(),
    )


def _live_output(
    snap: MarketSnapshot,
    config: dict[str, Any],
    knowledge: Optional[list[str]],
    purpose: str,
    chain: Any = None,
    market_context: Optional[str] = None,
    whale_context: Optional[str] = None,
) -> tuple[AnalystOutput, str]:
    """Run the provider chain (Anthropic → Gemini fallback) and parse the JSON.

    Returns (analyst_output, provider_label). ``chain`` is injectable for tests.
    """
    from .providers import build_chain, run_chain

    knowledge_block = ""
    if knowledge:
        joined = "\n\n".join(f"- {c}" for c in knowledge)
        knowledge_block = f"\n\nRetrieved coin news (from the knowledge base):\n{joined}"

    context_block = f"\n\nMARKET CONTEXT:\n{market_context}" if market_context else ""
    whale_block = f"\n\nWHALE ACTIVITY:\n{whale_context}" if whale_context else ""

    user = (
        f"Analyze this deterministic market snapshot and produce your JSON report.\n\n"
        f"SNAPSHOT:\n{snap.to_json()}{context_block}{whale_block}{knowledge_block}\n\n"
        f"Search only for recent WRITTEN news about {snap.symbol}. "
        f"Return the JSON object now."
    )

    if chain is None:
        chain = build_chain(config)
    text, provider_label = run_chain(chain, _SYSTEM, user, config, purpose=purpose)

    data = _extract_json(text)
    return _parse_output(data, snap), provider_label


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------
def build_advisory(
    snap: MarketSnapshot,
    dq: DataQuality,
    config: dict[str, Any],
    *,
    knowledge: Optional[list[str]] = None,
    dry_run: bool = False,
    chain: Any = None,
    purpose: str = "advise",
    market_context: Optional[str] = None,
    whale_context: Optional[str] = None,
) -> AdvisoryReport:
    """Produce an AdvisoryReport for one snapshot.

    ``dry_run`` yields a deterministic, no-API report. ``chain`` (a provider
    chain from ``providers.build_chain``) may be injected for tests. ``purpose``
    is "advise" (deep model) or "scan" (cheap model) per the config chain.
    ``market_context`` (Phase E2) is a short factual string — Fear & Greed,
    funding rate, BTC dominance. ``whale_context`` (Phase F3) is the whale
    pressure/anomaly summary. Both fold into the prompt as extra evidence;
    neither touches the deterministic snapshot/score.
    """
    if dry_run:
        return _assemble(snap, dq, _dry_run_output(snap, dq), config, "dry-run")
    out, provider_label = _live_output(
        snap, config, knowledge, purpose, chain, market_context, whale_context
    )
    return _assemble(snap, dq, out, config, provider_label)
