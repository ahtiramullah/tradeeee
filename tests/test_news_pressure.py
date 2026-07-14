"""Phase N3: news_pressure half-life decay — determinism + math."""
from __future__ import annotations

import pytest

from quant_engine.news.pressure import compute_news_pressure, distinct_source_count
from quant_engine.news.store import NewsAnalysis, NewsStore

NOW_MS = 1_800_000_000_000


def _config(half_life_hours=12):
    return {"news": {
        "news_half_life_hours": half_life_hours,
        "magnitude_weight": {"LOW": 0.3, "MEDIUM": 0.6, "HIGH": 1.0},
    }}


def test_no_analysis_gives_zero_pressure(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    assert compute_news_pressure("TSLA", _config(), store, now_ms=NOW_MS) == 0.0


def test_bullish_analysis_gives_positive_pressure(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    store.insert_analysis([NewsAnalysis(
        symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
        horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1],
    )], prompt_version="v1")
    pressure = compute_news_pressure("TSLA", _config(), store, now_ms=NOW_MS)
    assert pressure > 0


def test_bearish_analysis_gives_negative_pressure(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    store.insert_analysis([NewsAnalysis(
        symbol="TSLA", impact="BEARISH", magnitude="HIGH", confidence=1.0,
        horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1],
    )], prompt_version="v1")
    assert compute_news_pressure("TSLA", _config(), store, now_ms=NOW_MS) < 0


def test_pressure_decays_toward_zero_with_age(tmp_path, monkeypatch):
    store = NewsStore(tmp_path / "news.sqlite")
    # Freeze insertion time, then measure pressure at increasing offsets.
    monkeypatch.setattr("quant_engine.news.store._now", lambda: ("2026-01-01T00:00:00Z", NOW_MS))
    store.insert_analysis([NewsAnalysis(
        symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
        horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1],
    )], prompt_version="v1")

    immediate = compute_news_pressure("TSLA", _config(half_life_hours=12), store, now_ms=NOW_MS)
    one_half_life = compute_news_pressure(
        "TSLA", _config(half_life_hours=12), store, now_ms=NOW_MS + 12 * 3_600_000
    )
    two_half_lives = compute_news_pressure(
        "TSLA", _config(half_life_hours=12), store, now_ms=NOW_MS + 24 * 3_600_000
    )
    assert immediate == pytest.approx(1.0)  # HIGH(1.0) * conf(1.0) * sign(1.0)
    assert one_half_life == pytest.approx(0.5, abs=1e-6)
    assert two_half_lives == pytest.approx(0.25, abs=1e-6)


def test_pressure_is_deterministic_recomputable_from_same_rows(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    store.insert_analysis([
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="MEDIUM", confidence=0.6,
                     horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1]),
        NewsAnalysis(symbol="TSLA", impact="BEARISH", magnitude="LOW", confidence=0.4,
                     horizon="days", is_second_order=True, reasoning="y", source_item_ids=[2]),
    ], prompt_version="v1")
    first = compute_news_pressure("TSLA", _config(), store, now_ms=NOW_MS)
    second = compute_news_pressure("TSLA", _config(), store, now_ms=NOW_MS)
    assert first == second  # same stored rows + same now_ms -> identical result, always


def test_pressure_clamped_to_unit_range(tmp_path, monkeypatch):
    store = NewsStore(tmp_path / "news.sqlite")
    monkeypatch.setattr("quant_engine.news.store._now", lambda: ("2026-01-01T00:00:00Z", NOW_MS))
    rows = [NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="HIGH", confidence=1.0,
                          horizon="days", is_second_order=False, reasoning="x", source_item_ids=[i])
            for i in range(20)]
    store.insert_analysis(rows, prompt_version="v1")
    pressure = compute_news_pressure("TSLA", _config(), store, now_ms=NOW_MS)
    assert pressure == pytest.approx(1.0)


def test_distinct_source_count(tmp_path):
    store = NewsStore(tmp_path / "news.sqlite")
    store.insert_analysis([
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="LOW", confidence=0.5,
                     horizon="days", is_second_order=False, reasoning="x", source_item_ids=[1, 2]),
        NewsAnalysis(symbol="TSLA", impact="BULLISH", magnitude="LOW", confidence=0.5,
                     horizon="days", is_second_order=False, reasoning="y", source_item_ids=[2, 3]),
    ], prompt_version="v1")
    assert distinct_source_count("TSLA", store) == 3  # {1, 2, 3}
