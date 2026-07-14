"""Phase N3: triage/analysis strict-JSON parsing, retry-on-invalid, run_analysis_cycle."""
from __future__ import annotations

import json

import pytest

from quant_engine.data.store import Store
from quant_engine.health.registry import HealthRegistry
from quant_engine.news.analysis import (
    PROMPT_VERSION, TriageResult, analyze, run_analysis_cycle, triage,
)
from quant_engine.news.store import NewsItem, NewsStore


class _FakeProvider:
    name = "fake"

    def __init__(self, texts):
        # Accepts a single string (always returned) or a list (one per call, in order).
        self._texts = texts if isinstance(texts, list) else [texts]
        self._i = 0

    def generate(self, system, user, model, config):
        text = self._texts[min(self._i, len(self._texts) - 1)]
        self._i += 1
        return text


def _fake_chain(texts):
    return [(_FakeProvider(texts), {"name": "fake", "model": "fake-model", "scan_model": "fake-scan"})]


def _config(budget=1.0):
    return {"news": {
        "news_half_life_hours": 12, "daily_llm_budget_usd": budget,
        "magnitude_weight": {"LOW": 0.3, "MEDIUM": 0.6, "HIGH": 1.0},
        "analysis_interval_minutes": 30,
    }}


def _items(n=2):
    return [
        {"id": i, "title": f"headline {i}", "matched_entities": ["TSLA"], "source": "a.example"}
        for i in range(n)
    ]


# ---- triage -----------------------------------------------------------------
def test_triage_parses_valid_json_array():
    payload = json.dumps([{"id": 0, "keep": True, "symbols": ["TSLA"]},
                          {"id": 1, "keep": False, "symbols": []}])
    results = triage(_items(2), _config(), chain=_fake_chain(payload))
    assert results == [TriageResult(0, True, ["TSLA"]), TriageResult(1, False, [])]


def test_triage_empty_input_makes_no_llm_call():
    # A chain that raises if called at all -> proves triage short-circuits on [].
    class _Boom:
        name = "boom"
        def generate(self, *a, **k):
            raise AssertionError("should not be called")
    assert triage([], _config(), chain=[(_Boom(), {"name": "boom", "model": "m", "scan_model": "m"})]) == []


def test_triage_degrades_to_empty_on_llm_failure():
    class _Failing:
        name = "failing"
        def generate(self, *a, **k):
            raise RuntimeError("provider down")
    chain = [(_Failing(), {"name": "failing", "model": "m", "scan_model": "m"})]
    assert triage(_items(1), _config(), chain=chain) == []


# ---- analyze ------------------------------------------------------------------
def test_analyze_parses_valid_json_array():
    payload = json.dumps([{
        "symbol": "TSLA", "impact": "bullish", "magnitude": "medium",
        "confidence": 0.7, "horizon": "days", "is_second_order": False,
        "reasoning": "demand beat", "source_item_ids": [0, 1],
    }])
    rows, attempted = analyze(_items(2), _config(), chain=_fake_chain(payload))
    assert len(rows) == 1
    assert attempted == [0, 1]  # both input positions were in the (successful) chunk
    r = rows[0]
    assert r.symbol == "TSLA" and r.impact == "BULLISH" and r.magnitude == "MEDIUM"
    assert r.confidence == pytest.approx(0.7)
    assert r.is_second_order is False
    assert r.source_item_ids == [0, 1]


def test_analyze_retries_once_on_invalid_json_then_succeeds():
    valid = json.dumps([{"symbol": "TSLA", "impact": "BEARISH", "magnitude": "HIGH",
                         "confidence": 0.9, "horizon": "hours", "is_second_order": True,
                         "reasoning": "oil spike", "source_item_ids": [0]}])
    rows, attempted = analyze(_items(1), _config(), chain=_fake_chain(["not json at all", valid]))
    assert len(rows) == 1
    assert rows[0].is_second_order is True
    assert attempted == [0]


def test_analyze_gives_up_after_second_invalid_json_without_raising():
    rows, attempted = analyze(_items(1), _config(), chain=_fake_chain(["nope", "still nope"]))
    assert rows == []
    assert attempted == []  # failed chunk -> nothing attempted, item stays pending for retry


def test_analyze_skips_malformed_rows_but_keeps_valid_ones():
    payload = json.dumps([
        {"symbol": "TSLA", "impact": "BULLISH", "magnitude": "LOW", "confidence": 0.5,
         "horizon": "days", "is_second_order": False, "reasoning": "ok", "source_item_ids": [0]},
        {"symbol": "NVDA", "impact": "SIDEWAYS_TYPO", "magnitude": "LOW", "confidence": 0.5,
         "horizon": "days", "is_second_order": False, "reasoning": "bad impact value", "source_item_ids": [1]},
    ])
    rows, attempted = analyze(_items(2), _config(), chain=_fake_chain(payload))
    assert len(rows) == 1
    assert rows[0].symbol == "TSLA"
    assert attempted == [0, 1]  # chunk succeeded even though one row was malformed


def test_analyze_empty_input_makes_no_llm_call():
    class _Boom:
        name = "boom"
        def generate(self, *a, **k):
            raise AssertionError("should not be called")
    assert analyze([], _config(), chain=[(_Boom(), {"name": "boom", "model": "m", "scan_model": "m"})]) == ([], [])


# ---- run_analysis_cycle --------------------------------------------------------
def test_run_analysis_cycle_end_to_end(tmp_path):
    db_path = tmp_path / "engine.sqlite"
    store = Store(db_path)
    news_store = NewsStore(db_path)
    registry = HealthRegistry(store, _config())

    news_store.insert_items([
        NewsItem(source="a", title="Tesla beats", url="https://a.example/1", matched_entities=["TSLA"]),
        NewsItem(source="a", title="irrelevant ad", url="https://a.example/2", matched_entities=["TSLA"]),
    ])

    triage_payload = json.dumps([{"id": 0, "keep": True, "symbols": ["TSLA"]},
                                 {"id": 1, "keep": False, "symbols": []}])
    analysis_payload = json.dumps([{
        "symbol": "TSLA", "impact": "BULLISH", "magnitude": "MEDIUM", "confidence": 0.8,
        "horizon": "days", "is_second_order": False, "reasoning": "earnings beat",
        "source_item_ids": [0],
    }])
    chain = _fake_chain([triage_payload, analysis_payload])

    result = run_analysis_cycle(_config(), news_store, registry, chain=chain)
    assert result["skipped"] is False
    assert result["items_triaged"] == 2
    assert result["items_kept"] == 1
    assert result["items_analyzed"] == 1
    assert news_store.unanalyzed_items() == []  # both items marked done

    rows = news_store.analysis_for_symbol("TSLA")
    assert len(rows) == 1 and rows[0]["prompt_version"] == PROMPT_VERSION

    health = {r["component"]: r for r in store.read_health()}
    assert health["news_analysis"]["status"] == "OK"


def test_run_analysis_cycle_leaves_kept_items_pending_when_analysis_fails(tmp_path):
    """A discovered live bug: an item that triage KEPT but whose analysis
    chunk then failed (quota/JSON error) must stay unanalyzed for the next
    cycle — not be silently marked done and lost forever."""
    db_path = tmp_path / "engine.sqlite"
    store = Store(db_path)
    news_store = NewsStore(db_path)
    registry = HealthRegistry(store, _config())

    news_store.insert_items([
        NewsItem(source="a", title="Tesla beats", url="https://a.example/1", matched_entities=["TSLA"]),
        NewsItem(source="a", title="irrelevant ad", url="https://a.example/2", matched_entities=["TSLA"]),
    ])
    triage_payload = json.dumps([{"id": 0, "keep": True, "symbols": ["TSLA"]},
                                 {"id": 1, "keep": False, "symbols": []}])
    # Analysis stage: both attempts return unparseable text -> chunk fails entirely.
    chain = _fake_chain([triage_payload, "not json", "still not json"])

    result = run_analysis_cycle(_config(), news_store, registry, chain=chain)
    assert result["items_analyzed"] == 0
    pending = news_store.unanalyzed_items()
    assert len(pending) == 1 and pending[0]["title"] == "Tesla beats"  # kept-but-failed item stays pending
    assert result["items_left_pending"] == 1


def test_run_analysis_cycle_skips_when_budget_exhausted(tmp_path):
    db_path = tmp_path / "engine.sqlite"
    store = Store(db_path)
    news_store = NewsStore(db_path)
    news_store.insert_items([NewsItem(source="a", title="t", url="https://a.example/1",
                                       matched_entities=["TSLA"])])
    config = _config(budget=0.001)  # smaller than even one triage call's cost
    registry = HealthRegistry(store, config)
    # Pre-seed the budget as already exhausted for today.
    from quant_engine.news.analysis import _today_str
    registry.record_degraded("news_analysis", "seed",
                              metrics={"date": _today_str(), "estimated_cost_usd": 999.0, "calls": 1})

    class _Boom:
        name = "boom"
        def generate(self, *a, **k):
            raise AssertionError("should not be called — budget should short-circuit")
    chain = [(_Boom(), {"name": "boom", "model": "m", "scan_model": "m"})]

    result = run_analysis_cycle(config, news_store, registry, chain=chain)
    assert result["skipped"] is True
    assert len(news_store.unanalyzed_items()) == 1  # left pending for tomorrow
