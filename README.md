# Crypto Quant Signal Engine (PoC — Phase A)

A deterministic quant engine that converts raw Binance OHLCV candles into a
structured **MarketSnapshot** (JSON) per symbol per timeframe: indicators,
market structure (support/resistance + patterns), a regime label, a confluence
score (0–1), and an invalidation level.

This is **Phase A** only. There is **no** LLM, live trading, order execution, or
delivery layer here — by design (see `CLAUDE.md`). The success metric for this
PoC is a *trustworthy* backtest (provably free of lookahead), not a profitable
one.

---

## Quick start

```bash
# 1. Environment (Python 3.11+)
python3 -m venv .venv
source .venv/bin/activate
pip install -e .            # or: pip install -r requirements-lock.txt

export PYTHONPATH=.         # run scripts without installing entry points

# 2. Fetch history into SQLite (immutable raw klines)
python scripts/fetch_history.py --symbol BTCUSDT --days 365      # one symbol
python scripts/fetch_history.py --days 365                       # all config symbols/tf

# 3. Print the latest snapshot (matches CLAUDE.md section 4 exactly)
python scripts/run_snapshot.py --symbol BTCUSDT --timeframe 1h

# 4. Backtest the confluence strategy (with AND without costs + buy&hold)
python scripts/run_backtest.py --symbol BTCUSDT --timeframe 1h --days 365
python scripts/run_backtest.py --symbol BTCUSDT --timeframe 1h --walk-forward

# 5. Self-verification loop — ground truth for "what works right now"
python scripts/healthcheck.py

# 6. Ops dashboard (health cards + latest snapshots + log tail)
python scripts/dashboard.py       # http://127.0.0.1:8300

# extras
python scripts/plot_structure.py --symbol BTCUSDT --timeframe 1h   # PNG -> out/
pytest                                                              # 38 tests
```

Everything tunable lives in **`config.yaml`** (symbols, timeframes, indicator
params, structure/regime thresholds, scoring weights, costs, observability). No
magic numbers live in code.

---

## Phase B — AI trading advisor (decision-support)

On top of the deterministic engine sits an **advisor**: name a coin and get its
**risks**, relevant **news**, a **conviction %**, and a concrete
**entry/stop/target** — so *you* decide whether to jump in on Binance.

```bash
pip install -e ".[advisor]"          # anthropic + lancedb + fastembed
export ANTHROPIC_API_KEY=sk-...       # or: ant auth login   (live path only)

# One-coin advisory (live: Claude Sonnet 5 + web_search for clean text news)
python scripts/advise.py --symbol SOLUSDT --timeframe 1h
python scripts/advise.py --symbol BTCUSDT --timeframe 1h --dry-run   # offline, no tokens

# Build the news knowledge base (clean text articles only; deduped)
python scripts/ingest_news.py --symbol BTCUSDT     # or all config symbols

# Watchlist scan → desktop popup on high-conviction setups (macOS notification)
python scripts/scan_watchlist.py --timeframe 1h

# Dashboard advisor page (+ optional TradingView chart) — http://127.0.0.1:8300/advisor
python scripts/dashboard.py
```

**Provider fallback** — the advisor tries LLM providers in the order configured in
`config.yaml` (`advisor.providers`): **Anthropic first** (Claude Sonnet 5 +
`web_search`), and if its key/credits/quota are unavailable it **automatically falls
back to Gemini** (`google-genai`, Google Search grounding; free key at
aistudio.google.com/apikey). Every report's `model` field records which brain
produced it (e.g. `anthropic:claude-sonnet-5` or `gemini:gemini-2.5-flash`).
Fallback triggers only on availability errors (billing / auth / quota) — real bugs
still surface. Set at least one of `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` in `.env`.

**Honesty rules baked in** (see `quant_engine/advisor/`):
- **Conviction is evidence strength, NOT a win probability** — it is *anchored to
  the deterministic confluence score* (config-weighted) and every report renders
  that caveat plus a disclaimer. Not calibrated until a future backtest pass.
- **The LLM never invents price levels** — entry/stop/target come straight from the
  snapshot (`invalidation_level`, nearest S/R); the analyst only explains them.
- **Clean live news** — `web_search` is restricted to reputable crypto **text-news**
  domains and instructed to drop video/audio/price-tickers/general world news.
- **Anthropic has no embeddings API** — the vector DB uses a local `fastembed`
  (bge-small, ONNX, offline) model by default; Voyage AI is an optional upgrade.
- **TradingView can't be a data source** (no redistributable API); the dashboard
  embeds their free chart *widget* for your own visual review only.

This layer is decision-support — you place the trade. It makes no profit guarantee.

---

## Phase C — Coin research page (any coin, on demand)

Search any coin and get a full research view at
`http://127.0.0.1:8300/research?symbol=SOL` — three cards:

1. **Chart** — *our* candles rendered with TradingView's open-source
   lightweight-charts (vendored, no CDN), with **our S/R zones** (touch counts)
   and EMA 20/50/200 drawn on it. Optional external TradingView widget below.
2. **Research** — CoinGecko coin info (live price, 24h change, rank, market cap,
   description) + "hot news that can affect the trade" from the LLM analyst,
   falling back to knowledge-base headlines when no LLM is available.
3. **Technical analysis** — the deterministic **levels story**: each level with
   touches and live status (HOLDING / BROKEN ↑↓ / retested & HELD / TESTING),
   position in range, regime/RSI/MACD read — plus the analyst's conviction with
   its honesty caveat.

The pipeline behind it (`quant_engine/research.py`) is fully on-demand: an
unknown coin (e.g. SOL) is resolved to a Binance symbol, 90 days of klines are
auto-fetched, news auto-ingested, then snapshot → advisory → bundle. JSON at
`GET /api/research?symbol=SOL&timeframe=1h` (n8n-ready).

### The two knowledge bases (what's stored, from where)

- **KB-1 News** (`data/knowledge.lancedb`, LanceDB): text-only articles from
  reputable crypto RSS feeds (CoinDesk, Cointelegraph, Decrypt, Bitcoin
  Magazine, CryptoSlate, The Defiant — list in `config.yaml`), coin-filtered,
  HTML-stripped, deduped by content hash, embedded locally (bge-small).
  Inspect it any time: `python scripts/kb_stats.py --samples`.
- **KB-2 Charts** (`data/quant_engine.sqlite`): immutable raw Binance klines —
  the source for all structure/regime/indicator analysis. Same CLI shows
  per-symbol candle counts and date ranges.

---

## Phase D — Product web app (auth + live dashboard)

```bash
pip install -e ".[advisor,web]"
python scripts/dashboard.py        # http://127.0.0.1:8300
```

- **Sign up / log in** — local accounts (bcrypt-hashed in the same SQLite,
  signed session cookies). PoC-grade: no email verification / rate limiting —
  this is a localhost app for one person.
- **Dashboard (`/app`)** — opens on a **BTC chart by default**. The chart is
  **live**: the browser subscribes to Binance's public WebSocket and the
  current candle ticks in real time (TradingView feel), with volume bars,
  2000-candle history (scroll/zoom back), and a watermark. The **15m / 1h /
  4h / 1d switcher recomputes and redraws every level for that timeframe** —
  support/resistance zones AND trendlines/channels legitimately differ per
  timeframe (daily klines auto-backfill to ~450 days so EMA200 never starves).
  A **🎯 verdict card** renders BUY/SELL/WAIT instantly from the deterministic
  engine, then upgrades in place once the LLM analyst responds. A **🧭 "chart
  lines" card** explains, in plain language, what every line drawn on the
  chart is doing right now (see Trendlines below). Stats strip shows price
  (live), regime, engine bias, and CoinGecko rank/24h change. The **hot news**
  card lists analyst-curated items with sentiment badges, source + date, and
  a one-line *"why it matters"* impact note (LLM-provided); results are
  TTL-cached (10 min) per symbol so revisits don't re-bill the LLM.
- **Trendlines & channels** (`quant_engine/structure/trendlines.py`) — chart-
  only overlays, not part of the scoring engine: an **uptrend line** is a
  least-squares fit through recent confirmed swing lows (drawn only if the
  slope is positive); a **downtrend line** the same through swing highs
  (only if negative). A **channel line** is added parallel to whichever
  trendline matches the current regime, offset to just touch the most
  extreme point on the opposite side. Every line is anchored to real swing
  timestamps — never an invented level — and extended to the current bar.
- **Research (`/research`)** — the Phase C bundle, now loading asynchronously
  with a progress spinner (LLM research can take 30s+), same live chart with
  timeframe switching.
- **Ops (`/ops`)** — the original health view (moved from `/`; the
  machine-readable `GET /api/health` contract is unchanged). Page APIs
  (`/api/chart`, `/api/research`, …) require a logged-in session; `/api/health`
  stays open for n8n.

---

## Phase E — Dynamic, self-healing market-data layer

A full review of the data feeding the advisor surfaced two gaps: **Binance was
the only price source** (an outage, geo-block, or an unlisted coin took the
whole pipeline down with it), and the advisor had **no crypto-specific
predictive signal** — no funding rate, no market-wide sentiment, no sense of
whether a coin's move is its own or the whole market's. Phase E closes both,
reusing the exact "try in order, fall back only on availability errors" chain
pattern already proven live for the LLM (Anthropic → Gemini).

- **Price-source failover** (`quant_engine/data/exchanges.py`) — Binance
  primary, **Bybit** fallback (chosen over Kraken/Coinbase because its spot
  market uses the *same* `BTCUSDT`-style symbols as Binance — no
  quote-currency mapping, no ambiguity). A coin not listed on Binance, or
  Binance itself being briefly unreachable, no longer stalls the app; Bybit's
  rows are normalized into the exact raw-Binance-kline-array shape
  `Store.upsert_klines` already expects, so **the immutable storage layer
  needed zero changes**. Configure the chain in `data.exchanges`
  (`config.yaml`) — extensible to more exchanges later without touching the
  pattern.
- **Market context** (`quant_engine/market/`) — three free, keyless sources,
  each independently optional and cached:
  - **Fear & Greed Index** (alternative.me) — market-wide sentiment, 0-100.
  - **Funding rate + open interest** (Binance USDM Futures) — the single most
    crypto-specific predictive signal: crowded/expensive funding often
    precedes a squeeze. Most small-cap alts simply have no perpetual market —
    that returns `None` cleanly, not an error.
  - **BTC dominance + total market cap** (CoinGecko `/global`) — is this
    coin's move real, or is the whole market just moving together (especially
    useful for altcoins)?
  All three feed a short factual block into the LLM analyst's prompt (the
  **deterministic confluence score is never touched** — this is narrative
  context only, the same boundary the knowledge base already respects) and
  render as a compact strip on the dashboard and research pages.
- **Visibility** — a silent gap is worse than a visible one. `qe-health` gained
  a `market_context` component (DEGRADED, never DOWN, if a source is
  unreachable) and `check_data` now pings every configured exchange, showing
  which one actually served the last fetch. Every `/api/research` response
  carries a `data_sources` field naming which exchange served the candles and
  which enrichments were available for *that specific request* — visible
  per-coin, not just on a global health page.

---

## Phase F — Whale detection

Exchange-side aggTrade monitoring: a **standalone daemon** subscribes to one
combined Binance WebSocket stream for every watched symbol, flags trades above
a configurable notional threshold as "whale trades," rolls them into buy/sell
pressure per window, and detects volume anomalies against a trailing 7-day
baseline. Detection + logging + LLM/UI enrichment only — **no execution logic
reads this data**; this is intentionally the boundary of the current phase.

```bash
pip install -e ".[whales]"
python scripts/run_whale_detector.py       # long-running daemon, Ctrl-C to stop
python scripts/backfill_whale_outcomes.py  # run periodically via cron (~every 15-30 min)
```

- **Detection** (`quant_engine/whales/`) — `ingest.py` is the WS listener
  (reconnects forever with exponential backoff; there was no existing
  server-side WS connection to extend, so this is new — only the browser's
  chart makes its own, unrelated, client-side connection). `pressure.py`
  computes `(buy_notional - sell_notional) / total_notional` per rolling
  window; `anomaly.py` flags a window when its total whale notional exceeds
  `anomaly.multiplier` × the trailing mean of *active* historical windows
  (deliberately excluding empty windows — whale trades are sparse, so
  averaging in the silence would make any single trade look infinitely
  anomalous). `store.py` (`WhaleStore`) persists `whale_events` and
  `whale_outcomes` in the same SQLite file as the rest of the engine, with the
  same dedup/immutability philosophy as the klines table.
- **Enrichment** — `whale_activity` attaches to `ResearchBundle`
  (`/api/research`) and the dashboard's `/api/dashboard-news`, and a
  `WHALE ACTIVITY:` block folds into the advisor's prompt (`analyst.py`) —
  exactly the same enrichment boundary Phase E established for market
  context. **`MarketSnapshot` itself is untouched**: it's a CLAUDE.md-locked,
  no-lookahead-tested contract, and whale data is live/streaming, not
  candle-index-based, so it doesn't belong inside that audited core.
- **Calibration** (`whales/outcomes.py`) — this project's *first* real
  calibration-tracking table. Every anomaly gets a `whale_outcomes` row the
  moment it's flagged; `scripts/backfill_whale_outcomes.py` fills in forward
  returns at +15m/+1h/+4h once enough candles exist, reusing `Store.load_df` —
  no new price mechanism. `GET /api/whales/{symbol}` surfaces recent events,
  live pressure, and aggregate outcome stats.
- **Health** — the daemon writes a heartbeat into `component_health` every
  `whales.websocket.heartbeat_interval_s` via the *existing*
  `HealthRegistry` (not a new mechanism); `check_whales` reads it and reports
  DEGRADED (never DOWN) if the daemon isn't running — whale detection is an
  enrichment, not a dependency.

---

## Architecture

```
quant_engine/
  data/         binance_client.py (paginated, rate-limit aware) · store.py (SQLite, immutable)
                quality.py (gap/staleness gates)
  indicators/   compute.py (RSI, MACD, EMA 20/50/200, BBands, ATR, volume MA, ADX)
  structure/    swings.py (fractal + confirmed_at) · levels.py (S/R zones) · patterns.py
  regime/       classify.py (TRENDING_UP/DOWN, RANGING, HIGH_VOL)
  scoring/      confluence.py (4 weighted components + snapshot assembly)
  health/       registry.py · checks.py · logger.py (loguru JSON)
  backtest/     engine.py (event-driven + walk-forward) · costs.py
  snapshot.py   MarketSnapshot dataclass + JSON schema + validation
  pipeline.py   load -> indicators -> quality -> snapshot (single source of truth)
scripts/        fetch_history · run_snapshot · run_backtest · healthcheck · dashboard · plot_structure
tests/          indicators · structure · regime · no_lookahead · backtest_costs
```

The **MarketSnapshot** contract (see `snapshot.py` / `CLAUDE.md` §4) is what
every layer exists to produce. It carries an extra `data_quality` field
(`"ok"|"degraded"`) so a snapshot built from stale/gappy data can never be
silently trusted downstream (§8.5).

---

## No-lookahead guarantee (the important part)

Lookahead bias silently invalidates every backtest, so the engine is built to
make it impossible, and a test proves it:

- **Indicators** are all causal (Wilder RMA / EMA / rolling windows). Verified
  non-repainting: a past candle's value never changes when future candles
  arrive (`test_indicators.py::test_no_repaint_indicators`).
- **Swings** need `N` future candles to confirm, so every `Swing` records a
  `confirmed_index = pivot + N`. Nothing may use a swing before that bar.
- **Structure as-of-T** uses only swings with `confirmed_index <= T`; S/R zones
  and patterns follow.
- **`tests/test_no_lookahead.py`** computes a snapshot at 20 random historical
  timestamps two ways — using the full dataset vs. only data ≤ T — and asserts
  the JSON is byte-identical. It also proves the backtester's swing-precompute
  optimization is equivalent to naive per-slice recomputation.

The backtest's `check_backtest` health check re-runs a no-lookahead spot check
on every `healthcheck.py` invocation.

---

## Backtester: why a custom event-driven engine (deviation from CLAUDE.md §2)

`CLAUDE.md` §2 suggested wrapping **`backtesting.py`** or **`vectorbt`**. I chose
to write a small **custom event-driven engine** (`backtest/engine.py`) instead,
and want that trade-off to be explicit:

- **§7 requires per-bar structural confirmation gating** (swings usable only at
  `confirmed_index`, S/R rebuilt as-of each bar). `vectorbt` is vectorized and
  assumes precomputed signal arrays — expressing "recompute confirmed structure
  at each bar and derive stop/target from it" fights the library.
- **`backtesting.py`** is event-driven and would fit better, but its `Strategy`
  API wants indicator arrays registered up front and hides fill/slippage
  accounting; wiring the snapshot→bias→invalidation logic and an *auditable*
  cost model through it added indirection without buying much for a PoC whose
  whole point is a transparent, verifiable replay.
- The custom loop is ~250 lines, reads candles strictly left-to-right, and its
  cost model (`costs.py`) is unit-tested (`test_backtest_costs.py`), so the
  no-lookahead and cost claims are directly inspectable.

If this graduates past PoC, the natural upgrade is to port the strategy to
`backtesting.py` for richer analytics while keeping this engine as the
no-lookahead reference oracle. **Flagging this as a conscious deviation, not an
oversight.**

---

## Strategy & scoring (transparency note)

The confluence score is a weighted sum of four components — structure, trend,
momentum, volume (weights in `config.yaml`, must sum to 1.0) — with regime
gates: `RANGING` zeroes the trend component; `HIGH_VOL` multiplies the final
score by a penalty. A single *candidate direction* is chosen (trend-first,
mean-reversion at range extremes when ranging); `bias` is that direction only if
the score clears the threshold **and** a structural invalidation level exists.

None of these parameters are claimed optimal or profitable. They are exposed in
config precisely so they can be tuned/validated; the PoC deliberately ships an
honest, unoptimized default. On one year of BTCUSDT 1h the default strategy is
**unprofitable but internally consistent** (costs visibly worsen results), which
is the intended outcome for a trustworthy PoC.

---

## Observability

- **Structured logs**: loguru JSON lines to `logs/engine.jsonl` (rotating) plus
  a readable console sink; every record carries `component` + `event`.
- **Health registry**: `component_health` table (OK / DEGRADED / DOWN / STALE)
  updated on every run; `scripts/healthcheck.py` actively verifies each
  component (pings Binance, checks NaN tails, validates a fresh snapshot,
  re-runs a no-lookahead check) and exits non-zero on any DOWN.
- **Dashboard**: `scripts/dashboard.py` on `:8300` — HTML status cards + latest
  snapshots + log tail (auto-refresh 30s), and `GET /api/health` JSON for n8n or
  any future UI.

---

## Tech stack

Python 3.11+ · pandas · numpy · pandas-ta · httpx · SQLite (stdlib) · loguru ·
FastAPI/uvicorn · matplotlib · pytest. Pinned versions in `requirements-lock.txt`
(validated on Python 3.13 / pandas 3.0 / numpy 2.5).
