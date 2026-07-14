"""Phase (news card simplification): Gemini-only rank + simplify, hermetic."""
from __future__ import annotations

import json

from quant_engine.advisor.news_digest import simplify_and_rank_news


class _FakeProvider:
    name = "gemini"

    def __init__(self, text, capture=None):
        self._text = text
        self._capture = capture

    def generate(self, system, user, model, config):
        if self._capture is not None:
            self._capture["config"] = config
            self._capture["user"] = user
        return self._text


def _config():
    return {
        "advisor": {
            "providers": [
                {"name": "anthropic", "model": "claude-sonnet-5", "scan_model": "claude-haiku-4-5"},
                {"name": "gemini", "model": "gemini-2.5-pro", "scan_model": "gemini-2.5-flash"},
            ],
            "news": {"enable_web_search": True, "allowed_domains": ["coindesk.com"]},
        },
    }


def _items(n=3):
    return [
        {"headline": f"headline {i}", "url": f"https://x/{i}", "sentiment": "neutral",
         "published": "2026-07-14", "impact": None}
        for i in range(n)
    ]


def test_empty_input_returns_empty_no_call():
    class _Boom:
        def generate(self, *a, **k):
            raise AssertionError("should not be called")
    assert simplify_and_rank_news([], _config(), provider=_Boom()) == []


def test_reorders_and_summarizes():
    payload = json.dumps([
        {"id": 2, "summary": "Most important thing, in one line."},
        {"id": 0, "summary": "Second most important."},
    ])
    out = simplify_and_rank_news(_items(3), _config(), provider=_FakeProvider(payload))
    assert [o["headline"] for o in out] == ["headline 2", "headline 0"]
    assert out[0]["impact"] == "Most important thing, in one line."
    assert out[1]["impact"] == "Second most important."


def test_falls_back_on_invalid_json():
    out = simplify_and_rank_news(_items(3), _config(), provider=_FakeProvider("not json"))
    assert [o["headline"] for o in out] == ["headline 0", "headline 1", "headline 2"]
    assert out[0]["impact"] is None  # untouched, original item


def test_falls_back_on_provider_exception():
    class _Failing:
        def generate(self, *a, **k):
            raise RuntimeError("gemini 429: quota")
    out = simplify_and_rank_news(_items(2), _config(), provider=_Failing())
    assert len(out) == 2 and out[0]["headline"] == "headline 0"


def test_no_gemini_configured_returns_original_capped_no_call():
    class _Boom:
        def generate(self, *a, **k):
            raise AssertionError("should not be called — no gemini entry configured")
    config = {"advisor": {"providers": [
        {"name": "anthropic", "model": "m", "scan_model": "m"},
    ]}}
    out = simplify_and_rank_news(_items(5), config, limit=3, provider=_Boom())
    assert len(out) == 3


def test_respects_limit():
    payload = json.dumps([{"id": i, "summary": f"s{i}"} for i in range(5)])
    out = simplify_and_rank_news(_items(5), _config(), limit=2, provider=_FakeProvider(payload))
    assert len(out) == 2


def test_disables_web_search_for_the_digest_call():
    capture: dict = {}
    payload = json.dumps([{"id": 0, "summary": "ok"}])
    simplify_and_rank_news(_items(1), _config(), provider=_FakeProvider(payload, capture))
    assert capture["config"]["advisor"]["news"]["enable_web_search"] is False
    # Original config object must not be mutated in place.
    assert _config()["advisor"]["news"]["enable_web_search"] is True


def test_ignores_out_of_range_or_malformed_ids():
    payload = json.dumps([
        {"id": 99, "summary": "out of range, dropped"},
        {"id": "not-an-int", "summary": "malformed, dropped"},
        {"id": 1, "summary": "valid"},
    ])
    out = simplify_and_rank_news(_items(3), _config(), provider=_FakeProvider(payload))
    assert len(out) == 1 and out[0]["headline"] == "headline 1"
