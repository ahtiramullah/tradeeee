"""LLM provider chain — Anthropic first, automatic Gemini fallback (Phase B).

Each provider takes the already-built system/user prompts and returns raw text
containing the analyst JSON. Providers raise ``ProviderUnavailable`` for errors
that should trigger fallback to the next provider in the chain (missing key,
billing/credits, auth, quota, SDK missing). Any other error propagates — a bug
in our request must surface, not silently switch brains.

The chain order lives in ``config.yaml`` under ``advisor.providers``.
"""
from __future__ import annotations

import os
import time
from typing import Any, Optional, Protocol

from ..health.logger import get_logger

log = get_logger("advisor")


class ProviderUnavailable(Exception):
    """Provider cannot serve requests right now — fall back to the next one."""


class Provider(Protocol):
    name: str

    def generate(self, system: str, user: str, model: str, config: dict[str, Any]) -> str:
        """Return raw response text (should contain the analyst JSON)."""
        ...


# ---------------------------------------------------------------------------
# Anthropic — Claude + web_search server tool
# ---------------------------------------------------------------------------
class AnthropicProvider:
    name = "anthropic"

    def __init__(self, client: Any = None):
        self._client = client  # injectable for tests

    def generate(self, system: str, user: str, model: str, config: dict[str, Any]) -> str:
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderUnavailable("anthropic SDK not installed") from exc

        if self._client is None:
            if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
                raise ProviderUnavailable("ANTHROPIC_API_KEY not set")
            self._client = anthropic.Anthropic()

        adv = config["advisor"]
        news_cfg = adv["news"]
        tools = []
        if news_cfg.get("enable_web_search"):
            tools.append({
                "type": "web_search_20260209",
                "name": "web_search",
                "max_uses": news_cfg.get("max_searches", 4),
                "allowed_domains": news_cfg.get("allowed_domains") or None,
            })

        messages = [{"role": "user", "content": user}]
        system_blocks = [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ]

        text = ""
        for _ in range(6):  # bounded server-tool (pause_turn) loop
            try:
                resp = self._client.messages.create(
                    model=model,
                    max_tokens=adv.get("max_tokens", 4000),
                    system=system_blocks,
                    messages=messages,
                    tools=tools or anthropic.NOT_GIVEN,
                    thinking={"type": "adaptive"},
                )
            except anthropic.APIStatusError as exc:
                low = str(exc).lower()
                # Fallback-eligible: billing, auth, quota. Anything else is on us.
                if exc.status_code in (401, 403, 429) or "credit balance" in low:
                    raise ProviderUnavailable(
                        f"anthropic {exc.status_code}: "
                        f"{'credit balance too low' if 'credit balance' in low else 'auth/quota error'}"
                    ) from exc
                raise
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            text = "".join(
                b.text for b in resp.content if getattr(b, "type", "") == "text"
            )
            break
        return text


# ---------------------------------------------------------------------------
# Gemini — google-genai + Google Search grounding
# ---------------------------------------------------------------------------
class GeminiProvider:
    name = "gemini"

    # Free tier throws transient 503s under load — retry with exponential
    # backoff before giving up (spikes usually clear within a minute).
    _RETRIES = 5
    _RETRY_WAIT_S = (4, 8, 16, 30, 45)

    def __init__(self, client: Any = None):
        self._client = client  # injectable for tests

    def generate(self, system: str, user: str, model: str, config: dict[str, Any]) -> str:
        try:
            from google import genai
            from google.genai import errors, types
        except ImportError as exc:
            raise ProviderUnavailable("google-genai SDK not installed") from exc

        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if self._client is None:
            if not api_key:
                raise ProviderUnavailable("GEMINI_API_KEY not set")
            self._client = genai.Client(api_key=api_key)

        # Google Search grounding = Gemini's web_search. No allowed_domains
        # support — the system prompt's text-only/coin-specific rules do the
        # filtering, plus a nudge toward the configured outlets.
        tools = []
        news_cfg = config["advisor"]["news"]
        if news_cfg.get("enable_web_search"):
            tools.append(types.Tool(google_search=types.GoogleSearch()))
            domains = news_cfg.get("allowed_domains") or []
            if domains:
                system = (
                    f"{system}\n\nWhen searching for news, prefer these outlets: "
                    f"{', '.join(domains)}. Discard results from other sources "
                    f"unless nothing relevant exists there."
                )

        # Gemini 2.5 counts "thinking" tokens against max_output_tokens; unbounded
        # thinking (~4k tokens) starves the JSON and truncates it (MAX_TOKENS).
        # Bound the thinking and budget for it explicitly.
        thinking_budget = 1024
        gen_config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=config["advisor"].get("max_tokens", 4000) + thinking_budget,
            thinking_config=types.ThinkingConfig(thinking_budget=thinking_budget),
            tools=tools or None,
        )

        last_exc: Optional[Exception] = None
        for attempt in range(self._RETRIES):
            try:
                resp = self._client.models.generate_content(
                    model=model, contents=user, config=gen_config
                )
                return resp.text or ""
            except errors.ServerError as exc:  # 5xx — transient (503 high demand)
                last_exc = exc
                wait = self._RETRY_WAIT_S[min(attempt, len(self._RETRY_WAIT_S) - 1)]
                log.warning("gemini transient {} (attempt {}/{}, retrying in {}s)",
                            exc.code, attempt + 1, self._RETRIES, wait)
                time.sleep(wait)
            except errors.ClientError as exc:  # 4xx
                if exc.code in (401, 403, 429):
                    raise ProviderUnavailable(f"gemini {exc.code}: auth/quota error") from exc
                raise
        raise ProviderUnavailable(f"gemini unavailable after retries: {last_exc}")


_PROVIDER_CLASSES: dict[str, type] = {
    "anthropic": AnthropicProvider,
    "gemini": GeminiProvider,
}


def build_chain(config: dict[str, Any]) -> list[tuple[Provider, dict[str, Any]]]:
    """Instantiate the configured provider chain: [(provider, provider_cfg), ...]."""
    chain = []
    for entry in config["advisor"]["providers"]:
        cls = _PROVIDER_CLASSES.get(entry["name"])
        if cls is None:
            raise ValueError(f"unknown advisor provider: {entry['name']}")
        chain.append((cls(), entry))
    return chain


def run_chain(
    chain: list[tuple[Provider, dict[str, Any]]],
    system: str,
    user: str,
    config: dict[str, Any],
    purpose: str = "advise",
) -> tuple[str, str]:
    """Try providers in order; return (text, "provider:model") from the first
    that works. ``purpose`` selects ``model`` (advise) or ``scan_model`` (scan).
    """
    failures: list[str] = []
    for provider, entry in chain:
        model = entry["scan_model"] if purpose == "scan" else entry["model"]
        try:
            text = provider.generate(system, user, model, config)
            if failures:
                log.warning("fell back to {} after: {}", provider.name, "; ".join(failures))
            return text, f"{provider.name}:{model}"
        except ProviderUnavailable as exc:
            log.warning("{} unavailable: {} — trying next provider", provider.name, exc)
            failures.append(f"{provider.name}: {exc}")
    raise RuntimeError(
        "no LLM provider available — " + "; ".join(failures)
        + ". Add credits/keys (see .env.example) or run with --dry-run."
    )


def provider_key_status() -> dict[str, str]:
    """Which provider keys are present in the environment (for health metrics)."""
    return {
        "anthropic": "key set" if (os.getenv("ANTHROPIC_API_KEY")
                                   or os.getenv("ANTHROPIC_AUTH_TOKEN")) else "no key",
        "gemini": "key set" if (os.getenv("GEMINI_API_KEY")
                                or os.getenv("GOOGLE_API_KEY")) else "no key",
    }
