"""Gemini-only news digest: rank by relevance, write a short plain-English
line per item.

Deliberately calls ``GeminiProvider`` directly rather than the Anthropic-
first advisor chain — this is a lightweight, high-volume filter/summarize
task, independent of whichever provider ends up handling the main technical
advisory. Web search is explicitly disabled for this call (it only reasons
over the headlines it's given, never fetches new ones), which also keeps it
fast and cheap.

Pure enrichment: any failure (quota, parse error, missing key) falls back to
the original list, unranked and unsummarized, capped at ``limit`` — the news
card must never break because this step failed.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from ..health.logger import get_logger
from .providers import GeminiProvider

log = get_logger("advisor")

_SYSTEM = """\
You are a concise news editor for crypto traders. You are given a numbered \
list of news items (headline + optional detail) about one coin.

Your job:
1. Drop pure noise/duplicates/off-topic items — keep only what actually \
matters for a trader.
2. Order the ones you keep by importance/relevance — the single most \
important, market-moving item first.
3. For each kept item, write ONE short, plain-English sentence (max ~18 \
words) explaining why it matters. Simple, to the point, no jargon.

Never invent facts not present in the input. Return ONLY a JSON array (in \
your chosen order) of objects: {"id": <input id>, "summary": <your one-line \
sentence>}."""


def _gemini_model(config: dict[str, Any], purpose: str = "scan") -> Optional[str]:
    for entry in config.get("advisor", {}).get("providers", []):
        if entry.get("name") == "gemini":
            return entry["scan_model"] if purpose == "scan" else entry["model"]
    return None


def _extract_json_array(text: str) -> list[Any]:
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


def simplify_and_rank_news(
    items: list[dict[str, Any]], config: dict[str, Any], *,
    limit: int = 8, provider: Any = None,
) -> list[dict[str, Any]]:
    """Re-orders ``items`` (most relevant first) and replaces ``impact`` with
    a short Gemini-written summary. Each item needs at least a ``headline``
    key; ``impact``/``text`` (if present) is passed along as extra detail.

    Falls back to ``items[:limit]`` unchanged if Gemini is unavailable, has
    no key configured, or the response doesn't parse — never raises.
    """
    if not items:
        return items

    model = _gemini_model(config)
    if not model:
        return items[:limit]

    numbered = [
        {"id": i, "headline": it.get("headline") or "",
         "detail": (it.get("impact") or it.get("text") or "")[:200]}
        for i, it in enumerate(items)
    ]
    user = "News items:\n" + json.dumps(numbered, indent=2) + "\n\nReturn the JSON array now."

    # Pure text-reasoning task over the given headlines — no need to search
    # the web, and doing so would just add latency/cost for no benefit here.
    advisor_cfg = config.get("advisor", {})
    news_cfg = {**advisor_cfg.get("news", {}), "enable_web_search": False}
    digest_config = {**config, "advisor": {**advisor_cfg, "news": news_cfg}}

    try:
        gen = provider or GeminiProvider()
        text = gen.generate(_SYSTEM, user, model, digest_config)
        data = _extract_json_array(text)
    except Exception as exc:  # noqa: BLE001 - enrichment only, never break the news card
        log.warning("news digest unavailable, using original order: {}", exc)
        return items[:limit]

    ranked: list[dict[str, Any]] = []
    for d in data:
        try:
            idx = int(d.get("id"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not (0 <= idx < len(items)):
            continue
        item = dict(items[idx])
        summary = str(d.get("summary") or "").strip()
        if summary:
            item["impact"] = summary
        ranked.append(item)
        if len(ranked) >= limit:
            break

    return ranked or items[:limit]
