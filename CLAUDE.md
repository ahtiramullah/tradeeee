# Crypto Quant Signal Engine — Project Spec (PoC)

> This file is the source of truth for this project. Read it fully before writing any code.
> Build in the phase order defined below. Do not skip ahead. Each phase has acceptance
> criteria that must pass before starting the next phase.

## 1. What we are building

A deterministic **quant engine** for crypto that converts raw OHLCV candles into a
structured "market snapshot" (JSON) per symbol per timeframe. The snapshot contains
indicators, market structure (support/resistance, patterns), a market regime label,
a confluence score (0–1), and an invalidation level.

This engine is **Phase A** of a larger system. Later phases (NOT in this PoC) will feed
the snapshot to a Claude-based analyst layer and deliver signals via n8n → Telegram.
The quant engine must therefore be a clean, importable Python package with no LLM
dependencies.

**Non-goals for this PoC:** live trading, order execution, LLM calls, Telegram delivery,
dashboards. Do not build these.

## 2. Tech stack

- Python 3.11+, package layout with `pyproject.toml`
- `pandas`, `numpy`, `pandas-ta` for indicators
- `httpx` for Binance REST (historical klines)
- `sqlite3` (stdlib) for storage — table per raw kline set, immutable raw data
- `backtesting.py` or `vectorbt` for the backtester wrapper (choose one, justify in README)
- `pytest` for tests
- Config via a single `config.yaml` (symbols, timeframes, indicator params, weights)

## 3. Package structure

```
quant_engine/
├── pyproject.toml
├── config.yaml
├── CLAUDE.md                  # this file
├── quant_engine/
│   ├── __init__.py
│   ├── data/
│   │   ├── binance_client.py  # REST kline fetcher, paginated, rate-limit aware
│   │   └── store.py           # SQLite read/write, raw klines immutable
│   ├── indicators/
│   │   └── compute.py         # RSI, MACD, EMA 20/50/200, BBands, ATR, volume MA
│   ├── structure/
│   │   ├── swings.py          # swing high/low detection (fractal / zigzag)
│   │   ├── levels.py          # cluster swings → support/resistance zones
│   │   └── patterns.py        # engulfing, pin bar, doji — scored ONLY at levels
│   ├── regime/
│   │   └── classify.py        # TRENDING_UP / TRENDING_DOWN / RANGING / HIGH_VOL
│   ├── scoring/
│   │   └── confluence.py      # weighted score 0–1 + snapshot assembly
│   ├── snapshot.py            # dataclass + JSON schema for MarketSnapshot
│   ├── health/
│   │   ├── registry.py        # component health registry + status table writes
│   │   ├── checks.py          # per-component health check functions
│   │   └── logger.py          # structured JSON logging setup (loguru)
│   └── backtest/
│       ├── engine.py          # event-driven replay, walk-forward split helper
│       └── costs.py           # fees (0.1%/side) + slippage model
├── scripts/
│   ├── fetch_history.py       # CLI: pull N days of klines for config symbols
│   ├── run_snapshot.py        # CLI: print latest snapshot for a symbol/timeframe
│   ├── run_backtest.py        # CLI: backtest confluence strategy, print report
│   ├── healthcheck.py         # CLI: run all checks, print status table, exit != 0 on failure
│   └── dashboard.py           # FastAPI health dashboard on localhost:8300
└── tests/
    ├── test_indicators.py
    ├── test_structure.py
    ├── test_regime.py
    ├── test_no_lookahead.py   # CRITICAL — see section 7
    └── test_backtest_costs.py
```

## 4. Core data contract: MarketSnapshot

Every layer's job is to help produce this. Implement as a dataclass with `.to_json()`.

```json
{
  "symbol": "BTCUSDT",
  "timeframe": "1h",
  "timestamp": "2026-07-02T10:00:00Z",
  "price": 67420.5,
  "regime": "TRENDING_UP",
  "structure": {
    "nearest_support": 66800.0,
    "nearest_resistance": 68500.0,
    "position_in_range": 0.36,
    "recent_pattern": "bullish_engulfing_at_support",
    "pattern_location": "support"
  },
  "indicators": {
    "rsi_14": 54.2,
    "macd_state": "bullish_cross",
    "ema_alignment": "20>50>200",
    "atr_pct": 1.8,
    "bb_position": 0.61,
    "volume_vs_ma20": 1.35
  },
  "confluence_score": 0.74,
  "score_breakdown": {"structure": 0.30, "trend": 0.25, "momentum": 0.12, "volume": 0.07},
  "invalidation_level": 66500.0,
  "bias": "LONG"
}
```

Rules:
- `confluence_score` is a weighted sum defined in `config.yaml` (weights must sum to 1).
- `bias` is LONG / SHORT / NEUTRAL derived from score thresholds in config.
- `invalidation_level` = nearest structural level that, if broken, kills the bias
  (support for LONG, resistance for SHORT). Never null when bias != NEUTRAL.
- A candlestick pattern contributes to the score ONLY if it occurs within
  `level_proximity_atr` (config, default 0.5 × ATR) of a support/resistance zone.
  A pattern mid-range contributes zero.

## 5. Layer specifications

### 5.1 Data layer
- Fetch Binance spot klines via REST `/api/v3/klines`, paginate 1000 per request.
- Timeframes: 4h, 1h, 15m (from config).
- Store raw klines in SQLite exactly as received (immutable). Never overwrite;
  upsert on (symbol, timeframe, open_time).
- Provide `load_df(symbol, timeframe, start, end) -> pd.DataFrame` with a
  UTC DatetimeIndex and columns: open, high, low, close, volume.

### 5.2 Indicators
- Use `pandas-ta`. All params from config. Return the input df with appended columns.
- `macd_state`: one of bullish_cross, bearish_cross, bullish, bearish (cross = within
  last 3 candles).
- `atr_pct` = ATR(14) / close × 100.

### 5.3 Structure
- Swings: fractal method — a swing high is a high greater than N highs on each side
  (N from config, default 3). Same inverted for lows.
- Levels: cluster swing points within `zone_width_atr` (default 0.5 × ATR) into zones;
  a zone's strength = number of touches. Keep top K zones (default 6).
- `position_in_range` = (price − nearest_support) / (nearest_resistance − nearest_support).
- Patterns: implement engulfing, pin bar (wick ≥ 2× body), doji. Tag each with its
  location relative to zones.

### 5.4 Regime
- Inputs: ADX(14), ATR percentile over lookback 100, EMA 20/50/200 alignment.
- TRENDING_UP: ADX > 25 and EMA20 > EMA50 > EMA200.
- TRENDING_DOWN: ADX > 25 and EMA20 < EMA50 < EMA200.
- HIGH_VOL: ATR percentile > 90 (overrides others).
- RANGING: everything else.
- Thresholds in config.

### 5.5 Scoring
- Components (each normalized 0–1): structure (price at/near level + pattern at level),
  trend (regime + EMA alignment agreement), momentum (RSI zone + MACD state),
  volume (volume_vs_ma20 confirmation).
- Weighted sum with config weights. Also produce `score_breakdown`.
- Regime gate: if regime == RANGING, cap trend component at 0; if HIGH_VOL,
  multiply final score by `high_vol_penalty` (default 0.7).

### 5.6 Backtest
- Event-driven: replay candles chronologically; the strategy sees only data up to the
  current closed candle.
- Strategy for the PoC: enter LONG when snapshot bias == LONG and score ≥ threshold
  (config, default 0.7); exit at invalidation_level (stop) or at
  nearest_resistance (target), or after `max_hold_candles`.
- Costs: 0.1% fee per side + slippage = 0.05% (config). Report results with AND
  without costs so the difference is visible.
- Walk-forward helper: split data into rolling train/test windows
  (e.g. optimize on 6 months, test on next 2, roll by 2).
- Report: total return, max drawdown, win rate, profit factor, number of trades,
  vs buy-and-hold benchmark. Print as a table.

## 6. Build phases and acceptance criteria

**Phase 1 — data + indicators**
- `scripts/fetch_history.py --symbol BTCUSDT --days 365` fills SQLite for all timeframes.
- `load_df` returns a clean df; indicator columns appended; `pytest tests/test_indicators.py` passes.

**Phase 2 — structure**
- Swings and zones computed on real BTCUSDT data; visual sanity check: dump a matplotlib
  PNG of price with zones overlaid to `/out/` for manual review.
- Patterns detected and correctly tagged with location. Tests pass.

**Phase 3 — regime + scoring**
- `scripts/run_snapshot.py --symbol BTCUSDT --timeframe 1h` prints a valid
  MarketSnapshot JSON matching section 4 exactly.
- Score breakdown sums correctly; regime gates applied. Tests pass.

**Phase 4 — backtest**
- `scripts/run_backtest.py --symbol BTCUSDT --timeframe 1h --days 365` prints the
  report with and without costs, plus buy-and-hold benchmark.
- `tests/test_no_lookahead.py` passes (section 7).
- Walk-forward mode runs and prints per-window results.

Stop after Phase 4. Do not add LLM integration, live trading, or delivery layers.

## 7. Lookahead bias — hard rules

This is the most important section. Violations silently invalidate every backtest result.

1. Indicators for candle T may use only candles ≤ T (closed candles).
2. Swing detection needs N future candles to confirm — therefore a swing at candle T
   is only *usable* at candle T+N. The structure module must expose
   `confirmed_at` for every swing and the backtester must respect it.
3. S/R zones available at time T are built only from swings with confirmed_at ≤ T.
4. `test_no_lookahead.py` must verify: compute a snapshot at historical time T using
   the full dataset, then recompute using only data ≤ T — the two snapshots must be
   identical. Run this for 20 random timestamps.
5. No indicator that repaints. If pandas-ta output for past candles changes when new
   candles arrive, it is banned.

## 8. Observability — health, logging, and dashboard

Every component must be able to answer "am I working right now?" — visible to the end
user via a dashboard, and machine-readable so the assistant can self-diagnose.

### 8.1 Structured logging
- Use `loguru` with JSON sink to `logs/engine.jsonl` (rotating, 10 MB) plus
  human-readable console output.
- Every log entry includes: `component` (data / indicators / structure / regime /
  scoring / backtest), `event`, `symbol`, `timeframe` where applicable.
- Log at INFO for lifecycle events (fetch started/completed, rows written, snapshot
  produced), WARNING for degraded conditions (rate-limit backoff, data gaps),
  ERROR with full context for failures. Never swallow exceptions silently.

### 8.2 Health registry (SQLite table `component_health`)
Columns: `component`, `status` (OK / DEGRADED / DOWN / STALE), `last_success_at`,
`last_error_at`, `last_error_msg`, `metrics_json`, `updated_at`.

Each component updates its row on every run:
- **data**: OK if last fetch succeeded AND newest candle age < 2 × timeframe
  (else STALE). metrics: rows stored, gaps detected, last fetch latency.
- **indicators**: OK if computed without NaN tail on latest candles. metrics: compute ms.
- **structure**: OK if ≥ 2 zones found on active symbols. metrics: zone count, swing count.
- **regime**: OK if a valid label produced. metrics: current regime, ADX.
- **scoring**: OK if snapshot validates against the schema. metrics: latest score.
- **backtest**: OK if last run completed and no-lookahead test passed. metrics: last
  run timestamp, trades, return.

### 8.3 Health checks and self-diagnosis
- `quant_engine/health/checks.py`: one `check_<component>()` per component that
  actively verifies (e.g., ping Binance, query newest candle timestamp, validate a
  fresh snapshot against schema). Each returns `(status, message, metrics)`.
- `scripts/healthcheck.py` runs all checks, prints a status table, writes results to
  `component_health`, and exits non-zero if anything is DOWN. **The assistant should
  run this script after completing any phase or fixing any bug, and treat its output
  as the ground truth for what works** — this is the primary self-verification loop.

### 8.4 Status dashboard
- `scripts/dashboard.py`: minimal FastAPI app on `localhost:8300` with two views:
  - `GET /` — HTML page: one status card per component (green OK / yellow
    DEGRADED-STALE / red DOWN), showing last success time, key metrics, and last
    error if any. Auto-refresh every 30s. Plus the latest MarketSnapshot per symbol
    and a tail of the last 50 log lines.
  - `GET /api/health` — the same as JSON (this is what n8n or any future UI consumes).
- Keep it dependency-light: FastAPI + a single inline-styled HTML template. No React,
  no build step — this is an internal ops view, not the product dashboard.

### 8.5 Data quality gates
- The data layer must detect gaps (missing candles) and log them as WARNING with the
  gap range; a gap ratio > 1% over the loaded window marks the component DEGRADED.
- Snapshots produced from DEGRADED or STALE data must carry
  `"data_quality": "degraded"` so downstream consumers (and later the LLM layer)
  never trust silently-bad input.

### 8.6 Acceptance criteria (applies to every phase)
- After each phase, `python scripts/healthcheck.py` shows OK for all components built
  so far.
- Dashboard renders and reflects a forced failure correctly (e.g., stop network →
  data goes STALE within one check cycle).

## 9. Coding standards

- Type hints everywhere; dataclasses for data contracts.
- No global state; every module takes config as a parameter.
- Every magic number lives in `config.yaml`.
- Small functions; each testable in isolation.
- README.md with setup instructions and example commands.

## 10. Context for the assistant

The developer (Ahtiram) is an experienced backend engineer (Node/NestJS, Python,
LangChain, n8n). Explain decisions briefly, don't over-explain basics. Prefer
correctness and testability over cleverness. When uncertain about a financial/strategy
choice, implement it configurably and note the tradeoff — do not present any strategy
as guaranteed profitable. This PoC's success metric is a *trustworthy* backtest,
not a profitable one.
