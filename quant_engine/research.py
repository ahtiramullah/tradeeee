"""On-demand any-coin research pipeline (Phase C2).

``research("BTC", "1h", config, store)`` does everything the research page
needs for one coin:

  1. resolve "btc" / "BTC" / "BTCUSDT" -> a valid Binance symbol,
  2. auto-fetch klines if the store has none (or they've gone stale),
  3. auto-ingest news into the knowledge base if that coin has none,
  4. compute the deterministic snapshot + structure context,
  5. run the advisory (provider chain: Anthropic -> Gemini) with RAG context,
  6. fetch CoinGecko coin info (price / rank / description),
  7. build chart data (candles + zones + EMAs) and the deterministic
     levels story for the technical card.

Every enrichment degrades gracefully — a missing LLM key or a CoinGecko outage
must never take down the deterministic core.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import pandas as pd

from .advisor.analyst import build_advisory
from .advisor.news_digest import simplify_and_rank_news
from .advisor.report import AdvisoryReport
from .data.exchanges import build_chain, fetch_klines_chain, resolve_symbol_chain
from .data.binance_client import interval_ms
from .data.quality import assess
from .data.store import Store
from .health.logger import get_logger
from .indicators.compute import compute_indicators
from .knowledge.coingecko import CoinInfo, GlobalMarket, coin_info, global_market
from .knowledge.ingest import base_asset, ingest_symbol
from .market.derivatives import DerivativesInfo, funding_and_oi
from .market.sentiment import FearGreed, fear_greed
from .scoring.confluence import build_structure_context, compute_snapshot
from .snapshot import MarketSnapshot
from .structure.story import levels_story
from .whales.context import gather_whale_context

log = get_logger("research")

_symbol_cache: dict[str, tuple[float, Optional[str]]] = {}
_SYMBOL_CACHE_TTL = 3600.0


class UnknownSymbol(ValueError):
    """The query cannot be resolved to a tradable symbol on any configured exchange."""


@dataclass
class ResearchBundle:
    symbol: str
    base: str
    timeframe: str
    snapshot: MarketSnapshot
    advisory: Optional[AdvisoryReport]
    advisory_error: Optional[str]
    coin: Optional[CoinInfo]
    chart: dict[str, Any]
    levels_story: list[str]
    guide: list[dict[str, Any]] = field(default_factory=list)
    guide_legend: str = ""
    news: list[dict[str, Any]] = field(default_factory=list)
    kb_news: list[dict[str, Any]] = field(default_factory=list)
    data_sources: dict[str, Any] = field(default_factory=dict)
    market_context: dict[str, Any] = field(default_factory=dict)
    whale_activity: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "base": self.base,
            "timeframe": self.timeframe,
            "snapshot": self.snapshot.to_dict(),
            "advisory": self.advisory.to_dict() if self.advisory else None,
            "advisory_error": self.advisory_error,
            "coin": self.coin.to_dict() if self.coin else None,
            "chart": self.chart,
            "levels_story": self.levels_story,
            "guide": self.guide,
            "guide_legend": self.guide_legend,
            "news": self.news,
            "kb_news": self.kb_news,
            "data_sources": self.data_sources,
            "market_context": self.market_context,
            "whale_activity": self.whale_activity,
        }


# ---------------------------------------------------------------------------
# 1. Symbol resolution — tries every configured exchange (Phase E1 failover)
# ---------------------------------------------------------------------------
def _cached_resolve(symbol: str, chain: list, config: dict[str, Any]) -> Optional[str]:
    """Which exchange lists ``symbol``, cached ~1h to avoid hammering the APIs."""
    hit = _symbol_cache.get(symbol)
    if hit and (time.time() - hit[0]) < _SYMBOL_CACHE_TTL:
        return hit[1]
    provider_name = resolve_symbol_chain(symbol, chain, config)
    if provider_name is not None:  # only cache confirmed hits — a transient
        _symbol_cache[symbol] = (time.time(), provider_name)  # outage shouldn't stick
    return provider_name


def resolve_symbol(query: str, config: dict[str, Any], store: Optional[Store] = None) -> str:
    """"btc" / "BTC" / "BTCUSDT" -> "BTCUSDT" (validated). Raises UnknownSymbol."""
    q = query.strip().upper()
    if not q or not q.isalnum():
        raise UnknownSymbol(f"invalid coin query: {query!r}")
    quote = config["research"]["quote_asset"]
    candidates = [q if q.endswith(quote) else f"{q}{quote}"]
    if q.endswith(quote) is False and q != base_asset(q):
        candidates.append(q)  # e.g. full symbol with another quote asset

    chain = build_chain(config)
    for candidate in candidates:
        # Anything already in our store is trusted (offline-friendly).
        if store is not None and store.row_count(candidate, config["timeframes"][0]) > 0:
            return candidate
        if _cached_resolve(candidate, chain, config) is not None:
            return candidate
    raise UnknownSymbol(
        f"'{query}' is not a tradable symbol on any configured exchange "
        f"(tried {', '.join(candidates)})"
    )


# ---------------------------------------------------------------------------
# 2. Data on demand
# ---------------------------------------------------------------------------
def _required_days(timeframe: str, config: dict[str, Any]) -> int:
    """Days of history needed so EMA200 etc. never starve on a coarse timeframe.

    ``research.auto_fetch_days`` is tuned for fine timeframes (15m/1h); on a
    timeframe like "1d" the same day-count is far too few candles. Scale by
    the actual indicator lookback so any timeframe gets enough rows.
    """
    min_rows = max(config["indicators"]["ema_periods"]) + max(
        config["regime"]["atr_percentile_lookback"], 5
    )
    safety = 1.5  # buffer for gaps / swing-detection lookback
    needed_days = int(min_rows * interval_ms(timeframe) * safety / 86_400_000) + 1
    return max(config["research"]["auto_fetch_days"], needed_days)


def ensure_klines(
    store: Store, symbol: str, timeframe: str, config: dict[str, Any]
) -> tuple[int, str]:
    """Fetch klines if missing, stale, or too thin for the indicators to run.

    Returns ``(rows_written, source)`` — ``source`` is the exchange that
    served the fetch (Phase E1 failover chain), or ``"cached"`` if the store
    already had fresh data and no fetch was needed.
    """
    now_ms = int(time.time() * 1000)
    latest = store.latest_open_time(symbol, timeframe)
    existing_rows = store.row_count(symbol, timeframe)
    min_rows = max(config["indicators"]["ema_periods"]) + max(
        config["regime"]["atr_percentile_lookback"], 5
    )
    # A prior fetch on a coarser timeframe (e.g. "1d") can leave rows < min_rows
    # even though they're "fresh" — that needs a full backfill, not just a gap fill.
    needs_backfill = existing_rows < min_rows
    stale_after = 2 * interval_ms(timeframe)
    if latest is not None and not needs_backfill and (now_ms - latest) < stale_after:
        return 0, "cached"

    if latest is None or needs_backfill:
        days = _required_days(timeframe, config)
        start_ms = now_ms - days * 86_400_000
    else:
        days = config["research"]["auto_fetch_days"]
        start_ms = max(now_ms - days * 86_400_000, latest)  # only the gap
    log.info("auto-fetch {} {} from {}", symbol, timeframe, start_ms)
    chain = build_chain(config)
    rows, source = fetch_klines_chain(symbol, timeframe, start_ms, now_ms, chain, config)
    written = store.upsert_klines(symbol, timeframe, rows)
    return written, source


def ensure_news(symbol: str, config: dict[str, Any]) -> int:
    """Ingest news for a coin the KB doesn't know yet. Returns docs added."""
    try:
        from .knowledge.vector_store import KnowledgeStore
        ks = KnowledgeStore(config)
        if ks.count(symbol) > 0:
            return 0
        return ingest_symbol(symbol, ks, config)["added"]
    except Exception as exc:  # noqa: BLE001 — KB is an enrichment, not the core
        log.warning("news ingest skipped for {}: {}", symbol, exc)
        return 0


# ---------------------------------------------------------------------------
# 3. Chart payload
# ---------------------------------------------------------------------------
def chart_data(
    df: pd.DataFrame, ctx, config: dict[str, Any], macro_zones: Optional[list] = None,
) -> dict[str, Any]:
    """Candles + volume + zones (with live status) + EMAs + trendlines.

    Zones combine two scopes: ``local`` (the current timeframe's own recent
    structure, as before) and ``macro`` (all-time levels from full daily
    history, Phase G2, passed in by the caller via
    ``structure.macro_levels.compute_macro_zones`` — computing it here too
    would just redo the same cached work) — the same major lines regardless
    of which timeframe is being viewed.
    """
    from .regime.classify import classify
    from .structure.story import zone_status
    from .structure.trendlines import detect_trendlines

    n = config["research"]["chart_candles"]
    tail = df.iloc[-n:]
    times = [int(ts.timestamp()) for ts in tail.index]
    candles = [
        {"time": t, "open": float(o), "high": float(h), "low": float(lo), "close": float(c)}
        for t, o, h, lo, c in zip(
            times, tail["open"], tail["high"], tail["low"], tail["close"]
        )
    ]
    volume = [
        {"time": t, "value": float(v),
         "color": "rgba(63,185,80,0.45)" if c >= o else "rgba(248,81,73,0.45)"}
        for t, v, o, c in zip(times, tail["volume"], tail["open"], tail["close"])
    ]
    ema = {}
    for period in config["indicators"]["ema_periods"]:
        col = f"ema_{period}"
        if col in tail.columns:
            ema[col] = [
                {"time": t, "value": float(v)}
                for t, v in zip(times, tail[col]) if pd.notna(v)
            ]
    lookback = config["research"].get("story_lookback", 30)
    closes = [float(c) for c in df["close"].iloc[-lookback:]]
    price = float(tail["close"].iloc[-1])

    def _zone_dict(z, scope: str) -> dict[str, Any]:
        return {"center": z.center, "low": z.low, "high": z.high, "touches": z.touches,
                "kind": "support" if z.center <= price else "resistance",
                "status": zone_status(closes, z), "scope": scope}

    zones = [_zone_dict(z, "local") for z in ctx.zones]
    zones += [_zone_dict(z, "macro") for z in (macro_zones or [])]

    regime_label = classify(df, config).label
    trendlines = detect_trendlines(df, config, regime=regime_label)
    return {"candles": candles, "volume": volume, "ema": ema, "zones": zones,
            "trendlines": trendlines, "regime": regime_label}


def chart_only(
    query: str, timeframe: str, config: dict[str, Any], store: Store
) -> dict[str, Any]:
    """Fast chart payload for a symbol/timeframe — no LLM, no CoinGecko.

    Used by the dashboard's timeframe switcher; zones are recomputed for the
    requested timeframe (support/resistance differ per timeframe by design).
    """
    symbol = resolve_symbol(query, config, store)
    _written, source = ensure_klines(store, symbol, timeframe, config)
    df = store.load_df(symbol, timeframe)
    min_rows = max(config["indicators"]["ema_periods"]) + 5
    if len(df) < min_rows:
        raise ValueError(
            f"not enough data for {symbol}/{timeframe}: {len(df)} rows, need {min_rows}"
        )
    ind = compute_indicators(df, config)
    ctx = build_structure_context(ind, config)
    from .structure.macro_levels import compute_macro_zones
    from .structure.story import GUIDE_LEGEND, chart_guide

    try:
        macro_zones = compute_macro_zones(symbol, config, store)
    except Exception as exc:  # noqa: BLE001 — macro lines are enrichment, not core
        log.warning("macro zones skipped for {}: {}", symbol, exc)
        macro_zones = []

    chart = chart_data(ind, ctx, config, macro_zones)
    guide = chart_guide(ind, ctx, config, trendlines=chart["trendlines"], macro_zones=macro_zones)
    return {"symbol": symbol, "timeframe": timeframe, "candles_source": source,
            "guide": guide, "guide_legend": GUIDE_LEGEND, **chart}


# ---------------------------------------------------------------------------
# 3.5 Market context (Phase E2) — optional enrichment, never blocks the core.
# ---------------------------------------------------------------------------
def gather_market_context(symbol: str, config: dict[str, Any]) -> dict[str, Any]:
    """Fear&Greed + funding/OI + BTC dominance — each independently optional."""
    return {
        "fear_greed": fear_greed(config),
        "derivatives": funding_and_oi(symbol, config),
        "global_market": global_market(config),
    }


def format_market_context(ctx: dict[str, Any]) -> Optional[str]:
    """Short factual lines for the LLM prompt; None if nothing is available."""
    lines: list[str] = []
    fg: Optional[FearGreed] = ctx.get("fear_greed")
    if fg:
        lines.append(f"Fear & Greed Index: {fg.value}/100 ({fg.classification}).")
    gm: Optional[GlobalMarket] = ctx.get("global_market")
    if gm:
        lines.append(
            f"BTC dominance: {gm.btc_dominance_pct:.1f}% of total crypto market cap "
            f"(24h market-cap change: {gm.market_cap_change_24h_pct:+.2f}%)."
        )
    deriv: Optional[DerivativesInfo] = ctx.get("derivatives")
    if deriv:
        lines.append(
            f"Perpetual funding rate: {deriv.funding_rate_pct:+.4f}% "
            f"({'longs paying shorts — crowded long' if deriv.funding_rate_pct > 0.02 else 'roughly balanced' if deriv.funding_rate_pct > -0.02 else 'shorts paying longs — crowded short'})."
        )
    return "\n".join(lines) if lines else None


def market_context_availability(ctx: dict[str, Any]) -> dict[str, str]:
    """"ok" / "unavailable" per source — the visible half of "nothing hides"."""
    return {k: ("ok" if v is not None else "unavailable") for k, v in ctx.items()}


def market_context_to_dict(ctx: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.to_dict() if v is not None else None) for k, v in ctx.items()}


# ---------------------------------------------------------------------------
# 4. The bundle
# ---------------------------------------------------------------------------
def research(
    query: str,
    timeframe: str,
    config: dict[str, Any],
    store: Store,
    *,
    dry_run: bool = False,
) -> ResearchBundle:
    symbol = resolve_symbol(query, config, store)
    base = base_asset(symbol)

    _written, candles_source = ensure_klines(store, symbol, timeframe, config)
    ensure_news(symbol, config)

    df = store.load_df(symbol, timeframe)
    min_rows = max(config["indicators"]["ema_periods"]) + 5
    if len(df) < min_rows:
        raise ValueError(
            f"not enough data for {symbol}/{timeframe}: {len(df)} rows, need {min_rows}"
        )
    dq = assess(df, timeframe, config)
    ind = compute_indicators(df, config)
    ctx = build_structure_context(ind, config)
    snap = compute_snapshot(ind, symbol, timeframe, config, data_quality=dq.quality)

    # KB retrieval — used for the advisory AND surfaced directly on the page.
    kb_news: list[dict[str, Any]] = []
    knowledge_texts: Optional[list[str]] = None
    try:
        from .knowledge.vector_store import KnowledgeStore
        ks = KnowledgeStore(config)
        rows = ks.query(symbol, f"{base} latest news, catalysts, and risks",
                        config["knowledge"]["retrieval"]["top_k"])
        kb_news = [{"text": r["text"], "url": r["url"], "source": r["source"],
                    "published_at": r["published_at"]} for r in rows]
        knowledge_texts = [r["text"] for r in kb_news] or None
    except Exception as exc:  # noqa: BLE001
        log.warning("kb retrieval skipped: {}", exc)

    # Market context (Phase E2) — Fear&Greed / funding-OI / BTC dominance.
    # Each source is independently optional; never blocks the bundle.
    mkt_ctx = gather_market_context(symbol, config)
    market_context_text = format_market_context(mkt_ctx)

    # Whale context (Phase F3) — exchange-side aggTrade pressure/anomalies.
    # Enrichment only; never touches the deterministic snapshot/score.
    whale_ctx: dict[str, Any] = {}
    whale_context_text: Optional[str] = None
    if config.get("whales", {}).get("enabled", True):
        try:
            whale_ctx = gather_whale_context(symbol, config)
            whale_context_text = whale_ctx.get("summary")
        except Exception as exc:  # noqa: BLE001
            log.warning("whale context skipped for {}: {}", symbol, exc)

    advisory: Optional[AdvisoryReport] = None
    advisory_error: Optional[str] = None
    try:
        advisory = build_advisory(
            snap, dq, config, knowledge=knowledge_texts, dry_run=dry_run,
            market_context=market_context_text, whale_context=whale_context_text,
        )
    except Exception as exc:  # noqa: BLE001 — page must render without LLM
        advisory_error = str(exc)
        log.warning("advisory unavailable for {}: {}", symbol, exc)

    info = coin_info(base, config)
    story = levels_story(ind, ctx, snap, config)
    from .structure.macro_levels import compute_macro_zones
    from .structure.story import GUIDE_LEGEND, chart_guide
    try:
        macro_zones = compute_macro_zones(symbol, config, store)
    except Exception as exc:  # noqa: BLE001 — macro lines are enrichment, not core
        log.warning("macro zones skipped for {}: {}", symbol, exc)
        macro_zones = []
    chart = chart_data(ind, ctx, config, macro_zones)
    guide = chart_guide(ind, ctx, config, trendlines=chart["trendlines"], macro_zones=macro_zones)

    # Unified news list — the main/most relevant item first, each with a
    # short Gemini-written line (falls back to raw order/text if unavailable).
    if advisory and advisory.news:
        raw_news = [{"headline": n.headline, "url": n.url, "sentiment": n.sentiment,
                     "published": n.published, "impact": n.impact} for n in advisory.news]
    else:
        raw_news = [{"headline": n["text"][:140], "url": n["url"], "sentiment": "neutral",
                     "published": n["published_at"], "impact": None} for n in kb_news]
    news = simplify_and_rank_news(raw_news, config)

    data_sources: dict[str, Any] = {
        "candles": candles_source,
        **market_context_availability(mkt_ctx),
    }

    return ResearchBundle(
        symbol=symbol, base=base, timeframe=timeframe,
        snapshot=snap, advisory=advisory, advisory_error=advisory_error,
        coin=info, chart=chart, levels_story=story,
        guide=guide, guide_legend=GUIDE_LEGEND, news=news, kb_news=kb_news,
        data_sources=data_sources,
        market_context=market_context_to_dict(mkt_ctx),
        whale_activity=whale_ctx,
    )
