"""Phase B tests: advisor report, confidence, and analyst (hermetic, no tokens)."""
from __future__ import annotations

import json

import pytest

from quant_engine.advisor.analyst import build_advisory
from quant_engine.advisor.confidence import conviction, label_for
from quant_engine.data.quality import assess
from quant_engine.indicators.compute import compute_indicators
from quant_engine.scoring.confluence import compute_snapshot


def _snapshot_and_dq(df, config, tf="1h"):
    ind = compute_indicators(df, config)
    snap = compute_snapshot(ind, "BTCUSDT", tf, config)
    dq = assess(df, tf, config)
    return snap, dq


# -- confidence ------------------------------------------------------------
def test_conviction_blend(config):
    # weights default 0.6 confluence / 0.4 llm
    pct, label, caveat = conviction(1.0, 0.0, config)
    assert pct == 60
    pct2, _, _ = conviction(0.0, 1.0, config)
    assert pct2 == 40
    assert "not a probability" in caveat.lower()


def test_conviction_bounds(config):
    for c in (-1.0, 0.0, 0.5, 1.0, 2.0):
        for l in (-1.0, 0.0, 1.0, 5.0):
            pct, _, _ = conviction(c, l, config)
            assert 0 <= pct <= 100


def test_label_bands():
    assert label_for(90) == "strong"
    assert label_for(70) == "moderate"
    assert label_for(50) == "mixed"
    assert label_for(10) == "weak"


# -- dry-run report --------------------------------------------------------
def test_dry_run_report_valid(config, ohlcv_trending_up):
    snap, dq = _snapshot_and_dq(ohlcv_trending_up, config)
    report = build_advisory(snap, dq, config, dry_run=True)
    report.validate()  # must not raise
    assert report.model == "dry-run"
    assert 0 <= report.conviction_pct <= 100
    assert report.risks  # never empty


def test_report_always_has_disclaimer_and_caveat(config, ohlcv_trending_up,
                                                 ohlcv_trending_down, ohlcv_ranging):
    for df in (ohlcv_trending_up, ohlcv_trending_down, ohlcv_ranging):
        snap, dq = _snapshot_and_dq(df, config)
        report = build_advisory(snap, dq, config, dry_run=True)
        assert report.disclaimer.strip()
        assert "not a probability" in report.conviction_caveat.lower()


def test_levels_sourced_from_snapshot_not_llm(config, ohlcv_trending_up):
    """entry/stop/target must come from the deterministic snapshot."""
    snap, dq = _snapshot_and_dq(ohlcv_trending_up, config)
    report = build_advisory(snap, dq, config, dry_run=True)
    assert report.stop == snap.invalidation_level
    if snap.bias == "LONG":
        assert report.target == snap.structure.nearest_resistance
        assert report.entry == snap.price
    elif snap.bias == "SHORT":
        assert report.target == snap.structure.nearest_support
        assert report.entry == snap.price
    else:
        assert report.entry is None


def test_report_json_roundtrip(config, ohlcv_trending_up):
    snap, dq = _snapshot_and_dq(ohlcv_trending_up, config)
    report = build_advisory(snap, dq, config, dry_run=True)
    parsed = json.loads(report.to_json())
    assert parsed["symbol"] == "BTCUSDT"
    assert "disclaimer" in parsed


# -- mocked live call (through the provider chain seam) ---------------------
class _FakeProvider:
    name = "fake"

    def __init__(self, text):
        self._text = text

    def generate(self, system, user, model, config):
        return self._text


def _fake_chain(text):
    return [(_FakeProvider(text), {"name": "fake", "model": "fake-model",
                                   "scan_model": "fake-scan"})]


def test_live_path_with_mocked_client(config, ohlcv_trending_up):
    snap, dq = _snapshot_and_dq(ohlcv_trending_up, config)
    payload = {
        "technical_summary": "Uptrend intact; pullback into support.",
        "risks": ["Macro headline risk", "Thin weekend liquidity"],
        "news": [
            {"headline": "Spot ETF sees record inflows", "url": "https://x/a",
             "sentiment": "positive", "published": "2026-07-01"},
            {"headline": "", "url": None, "sentiment": "neutral"},  # dropped (no headline)
        ],
        "llm_conviction": 0.8,
        "stance": "agree",
    }
    report = build_advisory(
        snap, dq, config, dry_run=False, chain=_fake_chain(json.dumps(payload))
    )
    report.validate()
    # LLM narrative flowed through:
    assert report.technical_summary.startswith("Uptrend intact")
    assert len(report.news) == 1  # the empty-headline item was dropped
    assert report.news[0].sentiment == "positive"
    # Deterministic levels still from the snapshot, not the LLM:
    assert report.stop == snap.invalidation_level
    # Report records which provider:model produced it:
    assert report.model == "fake:fake-model"


def test_live_path_tolerates_wrapped_json(config, ohlcv_trending_up):
    """Analyst may wrap JSON in prose; parser must still recover it."""
    snap, dq = _snapshot_and_dq(ohlcv_trending_up, config)
    body = 'Here is my analysis:\n{"technical_summary":"ok","risks":["r"],' \
           '"news":[],"llm_conviction":0.5,"stance":"neutral"}\nDone.'
    report = build_advisory(snap, dq, config, dry_run=False, chain=_fake_chain(body))
    assert report.technical_summary == "ok"
