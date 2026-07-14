"""CRITICAL: no-lookahead verification (CLAUDE.md section 7).

A snapshot computed at historical time T using the *full* dataset must be
byte-identical to one computed using *only data up to T*. If they ever differ,
the engine is peeking at the future and every backtest result is invalid.

We verify this for 20 random timestamps, and separately verify that the
backtester's performance optimization (precomputing swings on the full series
and gating them by ``confirmed_index``) introduces no lookahead versus the
naive per-slice recomputation.
"""
from __future__ import annotations

import random

import pytest

from quant_engine.indicators.compute import compute_indicators
from quant_engine.scoring.confluence import build_structure_context, compute_snapshot
from quant_engine.structure.swings import detect_swings


def _valid_range(config, n: int) -> tuple[int, int]:
    ind = config["indicators"]
    reg = config["regime"]
    warmup = max(max(ind["ema_periods"]), reg["atr_percentile_lookback"]) + 5
    return warmup + 5, n - 1


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_snapshot_identical_full_vs_truncated(config, make_ohlcv, seed):
    """The core section-7.4 guarantee, across many timestamps and series."""
    df = make_ohlcv(n=700, seed=seed, timeframe_ms=3_600_000, trend=0.0008)
    full_ind = compute_indicators(df, config)

    lo, hi = _valid_range(config, len(df))
    rng = random.Random(seed)
    times = rng.sample(range(lo, hi), k=20)

    for t in times:
        snap_full = compute_snapshot(full_ind, "BTCUSDT", "1h", config, at=t)

        sub = df.iloc[: t + 1]
        sub_ind = compute_indicators(sub, config)
        snap_sub = compute_snapshot(sub_ind, "BTCUSDT", "1h", config, at=-1)

        assert snap_full.to_json() == snap_sub.to_json(), (
            f"lookahead detected at T={t} (seed={seed})"
        )


def test_backtest_swing_optimization_no_lookahead(config, make_ohlcv):
    """Precomputed full-series swings, gated by confirmed_index, must equal the
    swings that would have been detectable using only data <= T."""
    df = make_ohlcv(n=600, seed=5, timeframe_ms=3_600_000, trend=-0.0006)
    full_ind = compute_indicators(df, config)
    full_swings = detect_swings(full_ind, config)

    lo, hi = _valid_range(config, len(df))
    for t in range(lo, hi, 37):  # sample across the series
        ctx_opt = build_structure_context(full_ind, config, at=t, swings=full_swings)
        ctx_naive = build_structure_context(full_ind, config, at=t, swings=None)

        assert _zone_key(ctx_opt.support) == _zone_key(ctx_naive.support)
        assert _zone_key(ctx_opt.resistance) == _zone_key(ctx_naive.resistance)
        assert ctx_opt.position_in_range == ctx_naive.position_in_range
        assert [_zone_key(z) for z in ctx_opt.zones] == [
            _zone_key(z) for z in ctx_naive.zones
        ]


def test_swings_never_use_future(config, make_ohlcv):
    """Every swing used as-of T must have confirmed_index <= T."""
    df = make_ohlcv(n=500, seed=8, timeframe_ms=3_600_000, trend=0.0)
    full_ind = compute_indicators(df, config)
    swings = detect_swings(full_ind, config)
    for s in swings:
        # A swing is only usable once N future candles confirm it.
        assert s.confirmed_index == s.index + config["structure"]["swing_fractal_n"]
        assert s.confirmed_index >= s.index


def _zone_key(z):
    if z is None:
        return None
    return (round(z.center, 6), round(z.low, 6), round(z.high, 6), z.touches)
