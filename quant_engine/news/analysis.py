"""Two-stage LLM analysis (Master Plan §22.3).

Stage 1 (triage, cheap): one batched call per cycle to discard irrelevant
headlines. Stage 2 (analysis, deep): batched by symbol/driver, produces the
strict-JSON schema the Master Plan specifies. Both stages reuse
``quant_engine/advisor/providers.py::run_chain`` exactly as-is — ``purpose``
already selects the cheap ``scan_model`` (triage) vs. the deep ``model``
(analysis), so this module needs no model config of its own. Mirrors
``quant_engine/advisor/analyst.py``'s strict-JSON pattern (system-prompt
field spec, ``json.loads``-then-regex extraction, hand-written ``validate()``)
but adds ONE retry-on-invalid-JSON that analyst.py doesn't have, since the
Master Plan's acceptance criteria wants invalid-JSON rate < 5%.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from ..data.store import Store
from ..health.logger import get_logger
from ..health.registry import HealthRegistry
from .store import NewsAnalysis, NewsStore

log = get_logger("news")

PROMPT_VERSION = "v1"

# Rough flat per-call cost estimates (this project has no token-level cost
# metering anywhere — same "configurably approximate, documented as such"
# spirit as everywhere else uncertain in this codebase). Analysis uses the
# deeper model so it's weighted heavier than triage.
_TRIAGE_CALL_COST_USD = 0.005
_ANALYSIS_CALL_COST_USD = 0.02

_TRIAGE_SYSTEM = """\
You are a fast relevance filter for financial news headlines about specific \
stocks or macro drivers (oil, interest rates, chip supply, etc).

For each numbered headline, decide whether it is substantive enough to warrant \
deeper analysis (keep) or should be discarded (ads, duplicate wire noise, \
off-topic, no real information content).

Return ONLY a JSON array, one object per input item, each with exactly these \
fields: {"id": <int, the input id>, "keep": <bool>, "symbols": [<str>, ...]} \
where "symbols" is the subset of the item's listed entities this headline is \
actually about (drop ones it doesn't really concern)."""

_ANALYSIS_SPEC = {
    "symbol": "the stock ticker this analysis is about",
    "impact": "BULLISH | BEARISH | NEUTRAL",
    "magnitude": "LOW | MEDIUM | HIGH",
    "confidence": "float 0-1 — your honest evidence strength, NOT a probability of price movement",
    "horizon": "hours | days | weeks",
    "is_second_order": "true if this reached the symbol via a macro driver (oil/rates/chips) rather than direct company news",
    "reasoning": "one or two concrete sentences citing what in the headlines supports this",
    "source_item_ids": "list of the input ids used to support this analysis",
}

_ANALYSIS_SYSTEM = f"""\
You are a disciplined financial news analyst. You are given a batch of \
already-triaged headlines, grouped by the entities (symbols/drivers) they \
concern. You are decision-support only — never promise price movement or \
certainty.

Hard rules:
- Only use facts present in the provided headlines. Never invent news.
- confidence is evidence strength, not a probability the price moves.
- Set is_second_order=true when the news is about a macro driver (oil, \
interest rates, chip supply) rather than the company itself.
- Produce ONE analysis object per distinct symbol that has supporting \
headlines in this batch.

Return ONLY a JSON array of objects, each with exactly these fields:
{json.dumps(_ANALYSIS_SPEC, indent=2)}"""

_RETRY_NOTE = (
    "\n\nYour previous response was not valid JSON. Return ONLY a valid JSON "
    "array this time, with no other text."
)


@dataclass(frozen=True)
class TriageResult:
    item_id: int
    keep: bool
    symbols: list[str] = field(default_factory=list)


def _extract_json_array(text: str) -> list[Any]:
    """Best-effort parse of a JSON array from model text (mirrors
    analyst.py's ``_extract_json`` but for an array, not an object)."""
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
        raise ValueError(f"expected a JSON array, got {type(data).__name__}")
    except json.JSONDecodeError:
        pass
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if m:
        data = json.loads(m.group(0))
        if isinstance(data, list):
            return data
    raise ValueError("no JSON array found in model response")


_TRIAGE_CHUNK_SIZE = 25  # keeps the JSON-array response comfortably inside max_tokens


def triage(items: list[dict[str, Any]], config: dict[str, Any], chain: Any = None) -> list[TriageResult]:
    """Stage 1: cheap batch relevance filter. Returns [] for an empty input
    (no LLM call needed). Chunks large inputs (a full poll cycle can be
    hundreds of items) so the response JSON array doesn't get truncated by
    max_tokens — a truncated array is invalid JSON, which silently discarded
    an entire cycle before this was chunked. Item ids in the prompt are the
    item's true index into ``items``, stable across chunks, so results from
    every chunk merge without remapping. One failed chunk is logged and
    skipped (keeps nothing from that chunk); it never blocks the others."""
    if not items:
        return []
    from ..advisor.providers import build_chain, run_chain

    chain = chain if chain is not None else build_chain(config)
    results: list[TriageResult] = []
    for start in range(0, len(items), _TRIAGE_CHUNK_SIZE):
        batch = items[start:start + _TRIAGE_CHUNK_SIZE]
        numbered = [
            {"id": start + i, "title": it["title"], "entities": it["matched_entities"]}
            for i, it in enumerate(batch)
        ]
        user = "Headlines to triage:\n" + json.dumps(numbered, indent=2) + "\n\nReturn the JSON array now."
        try:
            text, _ = run_chain(chain, _TRIAGE_SYSTEM, user, config, purpose="scan")
            data = _extract_json_array(text)
        except Exception as exc:  # noqa: BLE001 - triage is a filter, not the core
            log.warning("news triage batch [{}-{}] failed, keeping nothing from it: {}",
                        start, start + len(batch) - 1, exc)
            continue
        for d in data:
            try:
                item_id = int(d.get("id"))
            except (TypeError, ValueError):
                continue
            results.append(TriageResult(
                item_id=item_id, keep=bool(d.get("keep")),
                symbols=[str(s) for s in (d.get("symbols") or [])],
            ))
    return results


_ANALYSIS_CHUNK_SIZE = 15  # analysis responses are richer per-item (reasoning text)
                            # than triage's, so a smaller chunk than triage's 25


def analyze(
    kept_items: list[dict[str, Any]], config: dict[str, Any], chain: Any = None,
) -> tuple[list[NewsAnalysis], list[int]]:
    """Stage 2: deep batched analysis. Chunked the same way as ``triage()``
    and for the same reason (avoid max_tokens truncation on a large batch).
    Each chunk gets its own retry-once-on-invalid-JSON; a chunk that still
    fails after retry is skipped+logged ERROR, never raises — matches the
    Master Plan's acceptance criteria that a bad model response degrades the
    cycle, not crashes it. ``source_item_ids`` in the output are indices into
    that chunk's own item list (traceability within the batch), not global
    news_items ids.

    Returns ``(rows, attempted_positions)`` — ``attempted_positions`` are
    indices into the INPUT ``kept_items`` list whose chunk got a genuine LLM
    response (even if some individual rows in it were then dropped for bad
    fields). The caller uses this to know which items are safe to mark
    "done" — an item in a chunk that failed outright (quota/JSON error) must
    stay pending for the next cycle, not be silently lost forever."""
    if not kept_items:
        return [], []
    from ..advisor.providers import build_chain, run_chain

    chain = chain if chain is not None else build_chain(config)
    all_results: list[NewsAnalysis] = []
    attempted_positions: list[int] = []

    for start in range(0, len(kept_items), _ANALYSIS_CHUNK_SIZE):
        batch = kept_items[start:start + _ANALYSIS_CHUNK_SIZE]
        numbered = [
            {"id": i, "title": it["title"], "entities": it["matched_entities"],
             "source": it.get("source")}
            for i, it in enumerate(batch)
        ]
        user = "Analyze these grouped headlines:\n" + json.dumps(numbered, indent=2) + "\n\nReturn the JSON array now."

        def _call(extra: str = "") -> list[Any]:
            text, _ = run_chain(chain, _ANALYSIS_SYSTEM, user + extra, config, purpose="advise")
            return _extract_json_array(text)

        try:
            data = _call()
        except (ValueError, json.JSONDecodeError) as exc:
            log.warning("news analysis batch [{}-{}]: invalid JSON on first attempt ({}), retrying once",
                        start, start + len(batch) - 1, exc)
            try:
                data = _call(_RETRY_NOTE)
            except (ValueError, json.JSONDecodeError) as exc2:
                log.error("news analysis batch [{}-{}]: invalid JSON after retry, skipping "
                          "(left pending for next cycle): {}", start, start + len(batch) - 1, exc2)
                continue
        except Exception as exc:  # noqa: BLE001 - e.g. all providers unavailable
            log.error("news analysis batch [{}-{}] failed, left pending for next cycle: {}",
                       start, start + len(batch) - 1, exc)
            continue

        attempted_positions.extend(range(start, start + len(batch)))
        for d in data:
            try:
                na = NewsAnalysis(
                    symbol=str(d["symbol"]),
                    impact=str(d.get("impact", "NEUTRAL")).upper(),
                    magnitude=str(d.get("magnitude", "LOW")).upper(),
                    confidence=float(d.get("confidence", 0.0)),
                    horizon=str(d.get("horizon", "days")),
                    is_second_order=bool(d.get("is_second_order", False)),
                    reasoning=(str(d.get("reasoning", "")).strip() or "(no reasoning provided)"),
                    source_item_ids=[int(x) for x in (d.get("source_item_ids") or [])],
                )
                na.validate()
            except (KeyError, ValueError, TypeError) as exc:
                log.warning("news analysis: skipping malformed row: {}", exc)
                continue
            all_results.append(na)

    return all_results, attempted_positions


def _today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _read_budget_state(store: Store) -> dict[str, Any]:
    """Running daily cost estimate, persisted in component_health's own
    metrics_json — resets automatically the first time a cycle runs on a new
    UTC date, no separate scheduler needed."""
    rows = {r["component"]: r for r in store.read_health()}
    row = rows.get("news_analysis")
    fresh = {"date": _today_str(), "estimated_cost_usd": 0.0, "calls": 0}
    if not row:
        return fresh
    try:
        m = json.loads(row.get("metrics_json") or "{}")
    except (TypeError, ValueError):
        return fresh
    if m.get("date") != fresh["date"]:
        return fresh
    return {"date": fresh["date"], "estimated_cost_usd": float(m.get("estimated_cost_usd", 0.0)),
            "calls": int(m.get("calls", 0))}


def run_analysis_cycle(
    config: dict[str, Any], news_store: NewsStore, registry: HealthRegistry,
    chain: Any = None,
) -> dict[str, Any]:
    """One full triage+analyze cycle over whatever's unanalyzed. Skips Stage 2
    (logged WARNING, component DEGRADED) once the daily budget is exhausted —
    the budget resets automatically at UTC midnight via ``_read_budget_state``.
    """
    budget = config["news"]["daily_llm_budget_usd"]
    state = _read_budget_state(registry.store)
    if state["estimated_cost_usd"] >= budget:
        log.warning("news analysis: daily budget (${:.2f}) exhausted, skipping cycle", budget)
        registry.record_degraded(
            "news_analysis", f"daily budget ${budget:.2f} exhausted for {state['date']}",
            metrics=state,
        )
        return {"skipped": True, **state}

    items = news_store.unanalyzed_items()
    if not items:
        metrics = {**state, "items_triaged": 0, "items_kept": 0, "items_analyzed": 0}
        registry.record_success("news_analysis", metrics=metrics)
        return {"skipped": False, **metrics}

    triage_results = triage(items, config, chain=chain)
    triage_calls = -(-len(items) // _TRIAGE_CHUNK_SIZE)  # ceil division — chunking makes >1 call for large batches
    state["calls"] += triage_calls
    state["estimated_cost_usd"] += _TRIAGE_CALL_COST_USD * triage_calls

    by_id = {r.item_id: r for r in triage_results}
    kept_items: list[dict[str, Any]] = []
    kept_positions: list[int] = []   # position in `items` for each kept_items entry
    for idx, it in enumerate(items):
        tr = by_id.get(idx)
        if tr is None or not tr.keep:
            continue
        kept_items.append({**it, "matched_entities": tr.symbols or it["matched_entities"]})
        kept_positions.append(idx)

    analysis_rows: list[NewsAnalysis] = []
    analyzed_ok_positions: set[int] = set()
    if kept_items:
        analysis_rows, attempted_local = analyze(kept_items, config, chain=chain)
        analyzed_ok_positions = {kept_positions[i] for i in attempted_local}
        analysis_calls = -(-len(kept_items) // _ANALYSIS_CHUNK_SIZE)
        state["calls"] += analysis_calls
        state["estimated_cost_usd"] += _ANALYSIS_CALL_COST_USD * analysis_calls

    written = news_store.insert_analysis(analysis_rows, PROMPT_VERSION)

    # Safe to mark "done": triage explicitly discarded it, or triage kept it
    # AND its analysis chunk was genuinely attempted. Anything in a failed
    # triage/analysis chunk stays pending — retried on the next cycle rather
    # than silently lost to a transient quota/JSON hiccup.
    discarded_positions = {idx for idx, it in enumerate(items)
                           if by_id.get(idx) is not None and not by_id[idx].keep}
    safe_positions = discarded_positions | analyzed_ok_positions
    news_store.mark_analyzed([items[idx]["id"] for idx in safe_positions])

    metrics = {
        **state, "items_triaged": len(items), "items_kept": len(kept_items),
        "items_analyzed": written, "items_left_pending": len(items) - len(safe_positions),
    }
    invalid_json_rate = 0.0 if not kept_items else round(1 - len(analysis_rows) / max(len(kept_items), 1), 3)
    metrics["invalid_json_rate_estimate"] = invalid_json_rate
    registry.record_success("news_analysis", metrics=metrics)
    return {"skipped": False, **metrics}
