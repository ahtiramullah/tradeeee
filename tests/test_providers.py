"""Provider-chain fallback tests (hermetic, no tokens, no SDKs required)."""
from __future__ import annotations

import pytest

from quant_engine.advisor.providers import (
    ProviderUnavailable,
    build_chain,
    provider_key_status,
    run_chain,
)


class _Ok:
    def __init__(self, name, text):
        self.name = name
        self._text = text

    def generate(self, system, user, model, config):
        return self._text


class _Unavailable:
    def __init__(self, name, reason):
        self.name = name
        self._reason = reason

    def generate(self, system, user, model, config):
        raise ProviderUnavailable(self._reason)


class _Buggy:
    name = "buggy"

    def generate(self, system, user, model, config):
        raise ValueError("our own bug")


def _entry(name):
    return {"name": name, "model": f"{name}-deep", "scan_model": f"{name}-cheap"}


def test_first_provider_wins(config):
    chain = [(_Ok("anthropic", "A"), _entry("anthropic")),
             (_Ok("gemini", "G"), _entry("gemini"))]
    text, label = run_chain(chain, "sys", "usr", config)
    assert text == "A" and label == "anthropic:anthropic-deep"


def test_fallback_on_unavailable(config):
    """Billing/credits failure on provider 1 → provider 2 serves the request."""
    chain = [(_Unavailable("anthropic", "credit balance too low"), _entry("anthropic")),
             (_Ok("gemini", "G"), _entry("gemini"))]
    text, label = run_chain(chain, "sys", "usr", config)
    assert text == "G" and label == "gemini:gemini-deep"


def test_purpose_scan_selects_scan_model(config):
    chain = [(_Ok("gemini", "G"), _entry("gemini"))]
    _, label = run_chain(chain, "sys", "usr", config, purpose="scan")
    assert label == "gemini:gemini-cheap"


def test_generic_error_does_not_fall_back(config):
    """A bug in provider 1 must surface — never silently switch brains."""
    chain = [(_Buggy(), _entry("buggy")),
             (_Ok("gemini", "G"), _entry("gemini"))]
    with pytest.raises(ValueError, match="our own bug"):
        run_chain(chain, "sys", "usr", config)


def test_all_fail_names_every_reason(config):
    chain = [(_Unavailable("anthropic", "credit balance too low"), _entry("anthropic")),
             (_Unavailable("gemini", "GEMINI_API_KEY not set"), _entry("gemini"))]
    with pytest.raises(RuntimeError) as exc:
        run_chain(chain, "sys", "usr", config)
    msg = str(exc.value)
    assert "credit balance too low" in msg and "GEMINI_API_KEY not set" in msg


def test_build_chain_from_config(config):
    chain = build_chain(config)
    assert [p.name for p, _ in chain] == ["anthropic", "gemini"]


def test_build_chain_rejects_unknown_provider(config):
    import copy
    bad = copy.deepcopy(config)
    bad["advisor"]["providers"] = [{"name": "openai", "model": "x", "scan_model": "y"}]
    with pytest.raises(ValueError, match="unknown advisor provider"):
        build_chain(bad)


def test_missing_keys_marked_unavailable(config, monkeypatch):
    """Without keys, real providers raise ProviderUnavailable (not a crash)."""
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    chain = build_chain(config)
    for provider, entry in chain:
        with pytest.raises(ProviderUnavailable):
            provider.generate("sys", "usr", entry["model"], config)
    status = provider_key_status()
    assert status == {"anthropic": "no key", "gemini": "no key"}
