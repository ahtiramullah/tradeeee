"""Active per-component health checks (CLAUDE.md 8.3).

Each ``check_<component>`` actively verifies the component right now and returns
``(status, message, metrics)`` where status is OK / DEGRADED / DOWN / STALE.
These are consumed by scripts/healthcheck.py (the primary self-verification loop)
and by the dashboard.
"""
from __future__ import annotations

import time
from typing import Any, Optional

import pandas as pd

from ..data.quality import assess
from ..data.store import Store
from ..indicators.compute import compute_indicators
from ..regime.classify import classify
from ..scoring.confluence import compute_snapshot
from ..structure.swings import detect_swings

CheckResult = tuple[str, str, dict[str, Any]]

# Columns that must be non-NaN on the latest candle for indicators to be healthy.
_CORE_INDICATOR_COLS = ["rsi", "macd", "atr", "atr_pct", "bb_pos", "volume_vs_ma", "adx"]


def _primary_series(store: Store, config: dict[str, Any]) -> Optional[tuple[str, str]]:
    """Pick the (symbol, timeframe) with the most stored rows for analysis."""
    best: Optional[tuple[str, str]] = None
    best_rows = -1
    for sym in config["symbols"]:
        for tf in config["timeframes"]:
            rows = store.row_count(sym, tf)
            if rows > best_rows:
                best_rows, best = rows, (sym, tf)
    return best if best_rows > 0 else None


def _min_rows(config: dict[str, Any]) -> int:
    ind = config["indicators"]
    reg = config["regime"]
    return max(max(ind["ema_periods"]), reg["atr_percentile_lookback"]) + 5


def check_data(store: Store, config: dict[str, Any]) -> CheckResult:
    """Ping every configured exchange and check freshness of stored candles.

    Phase E1 made price data resilient (Binance -> Bybit failover); this check
    reports which exchanges are actually reachable right now, so a Binance-only
    outage shows as DEGRADED (a fallback still works) rather than DOWN.
    """
    from ..data.exchanges import ExchangeUnavailable, build_chain

    metrics: dict[str, Any] = {}
    primary = _primary_series(store, config)
    check_symbol = primary[0] if primary else config["symbols"][0]

    chain = build_chain(config)
    exchange_status: dict[str, str] = {}
    t0 = time.monotonic()
    for provider in chain:
        try:
            exchange_status[provider.name] = (
                "ok" if provider.symbol_exists(check_symbol, config) else "unreachable"
            )
        except ExchangeUnavailable as exc:
            exchange_status[provider.name] = f"down ({exc})"
    metrics["exchanges"] = exchange_status
    metrics["ping_ms"] = round((time.monotonic() - t0) * 1000, 1)

    if not any(v == "ok" for v in exchange_status.values()):
        return "DOWN", f"no configured exchange reachable: {exchange_status}", metrics

    if primary is None:
        return "DOWN", "no klines stored (run fetch_history)", metrics
    sym, tf = primary
    df = store.load_df(sym, tf)
    dq = assess(df, tf, config)
    metrics.update({
        "primary": f"{sym}/{tf}", "rows": len(df),
        "gap_count": dq.gap_count, "gap_ratio": round(dq.gap_ratio, 5),
        "newest_age_s": round(dq.newest_age_s, 1),
    })
    if dq.is_stale:
        return "STALE", f"newest {sym}/{tf} candle is stale ({dq.newest_age_s:.0f}s old)", metrics
    if dq.gap_ratio > config["data"]["gap_warn_ratio"]:
        return "DEGRADED", f"gap ratio {dq.gap_ratio:.3%} exceeds threshold", metrics
    if exchange_status.get(chain[0].name) != "ok":
        return "DEGRADED", f"primary exchange down, served by fallback ({exchange_status})", metrics
    return "OK", f"{sym}/{tf} fresh, {len(df)} rows", metrics


def check_indicators(store: Store, config: dict[str, Any]) -> CheckResult:
    primary = _primary_series(store, config)
    if primary is None:
        return "DOWN", "no data to compute indicators", {}
    sym, tf = primary
    df = store.load_df(sym, tf)
    if len(df) < _min_rows(config):
        return "DEGRADED", f"insufficient rows ({len(df)})", {"rows": len(df)}
    t0 = time.monotonic()
    ind = compute_indicators(df, config)
    ms = round((time.monotonic() - t0) * 1000, 1)
    nan_cols = [c for c in _CORE_INDICATOR_COLS if pd.isna(ind[c].iloc[-1])]
    metrics = {"compute_ms": ms, "rows": len(ind)}
    if nan_cols:
        return "DEGRADED", f"NaN on latest candle: {nan_cols}", metrics
    return "OK", f"computed in {ms}ms, no NaN tail", metrics


def check_structure(store: Store, config: dict[str, Any]) -> CheckResult:
    primary = _primary_series(store, config)
    if primary is None:
        return "DOWN", "no data for structure", {}
    sym, tf = primary
    df = store.load_df(sym, tf)
    if len(df) < _min_rows(config):
        return "DEGRADED", f"insufficient rows ({len(df)})", {"rows": len(df)}
    ind = compute_indicators(df, config)
    from ..scoring.confluence import build_structure_context
    ctx = build_structure_context(ind, config, at=-1)
    swings = detect_swings(ind, config)
    metrics = {"zone_count": len(ctx.zones), "swing_count": len(swings)}
    if len(ctx.zones) < 2:
        return "DEGRADED", f"only {len(ctx.zones)} zone(s) found", metrics
    return "OK", f"{len(ctx.zones)} zones, {len(swings)} swings", metrics


def check_regime(store: Store, config: dict[str, Any]) -> CheckResult:
    primary = _primary_series(store, config)
    if primary is None:
        return "DOWN", "no data for regime", {}
    sym, tf = primary
    df = store.load_df(sym, tf)
    if len(df) < _min_rows(config):
        return "DEGRADED", f"insufficient rows ({len(df)})", {"rows": len(df)}
    ind = compute_indicators(df, config)
    res = classify(ind, config)
    valid = {"TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOL"}
    metrics = {"regime": res.label, "adx": round(res.adx, 2),
               "atr_pct_rank": round(res.atr_percentile, 1)}
    if res.label not in valid:
        return "DOWN", f"invalid regime label {res.label}", metrics
    return "OK", f"regime={res.label}", metrics


def check_scoring(store: Store, config: dict[str, Any]) -> CheckResult:
    primary = _primary_series(store, config)
    if primary is None:
        return "DOWN", "no data for scoring", {}
    sym, tf = primary
    df = store.load_df(sym, tf)
    if len(df) < _min_rows(config):
        return "DEGRADED", f"insufficient rows ({len(df)})", {"rows": len(df)}
    ind = compute_indicators(df, config)
    try:
        snap = compute_snapshot(ind, sym, tf, config)
        snap.validate()  # schema/invariant validation
    except Exception as exc:  # noqa: BLE001
        return "DOWN", f"snapshot invalid: {exc}", {}
    return "OK", f"score={snap.confluence_score:.2f} bias={snap.bias}", {
        "latest_score": snap.confluence_score, "bias": snap.bias,
        "regime": snap.regime,
    }


def check_backtest(store: Store, config: dict[str, Any]) -> CheckResult:
    """Run a short backtest and an in-process no-lookahead spot check (8.2)."""
    primary = _primary_series(store, config)
    if primary is None:
        return "DOWN", "no data for backtest", {}
    sym, tf = primary
    df = store.load_df(sym, tf)
    min_needed = _min_rows(config) + 50
    if len(df) < min_needed:
        return "DEGRADED", f"insufficient rows for backtest ({len(df)})", {"rows": len(df)}

    # No-lookahead spot check on the tail: full vs truncated snapshot must match.
    ind_full = compute_indicators(df, config)
    t = len(df) - 5
    snap_full = compute_snapshot(ind_full, sym, tf, config, at=t)
    sub = compute_indicators(df.iloc[: t + 1], config)
    snap_sub = compute_snapshot(sub, sym, tf, config, at=-1)
    if snap_full.to_json() != snap_sub.to_json():
        return "DOWN", "no-lookahead check FAILED", {}

    from ..backtest.engine import run_backtest

    # Cap the window fed to the event-driven replay so this check stays a fast
    # feedback loop (CLAUDE.md 8.3) even as stored history grows into the tens
    # of thousands of rows — scripts/run_backtest.py still runs full history.
    days = config["observability"].get("healthcheck_backtest_days")
    bt_df = df.loc[df.index[-1] - pd.Timedelta(days=days):] if days else df
    result = run_backtest(bt_df, sym, tf, config)
    m = result.metrics(with_costs=True)
    return "OK", (
        f"no-lookahead ok, {m['n_trades']} trades, "
        f"return {m['total_return']:+.2%} (last {days or 'all'}d, {len(bt_df)} rows)"
    ), {
        "last_run": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "trades": m["n_trades"], "return": round(m["total_return"], 4),
        "no_lookahead": "passed", "backtest_window_days": days, "backtest_rows": len(bt_df),
    }


def check_advisor(store: Store, config: dict[str, Any]) -> CheckResult:
    """Verify the advisor can build a valid report (dry-run, no API/tokens)."""
    primary = _primary_series(store, config)
    if primary is None:
        return "DOWN", "no data for advisor", {}
    sym, tf = primary
    df = store.load_df(sym, tf)
    if len(df) < _min_rows(config):
        return "DEGRADED", f"insufficient rows ({len(df)})", {"rows": len(df)}
    try:
        from ..advisor.analyst import build_advisory
        from ..data.quality import assess
        dq = assess(df, tf, config)
        ind = compute_indicators(df, config)
        snap = compute_snapshot(ind, sym, tf, config)
        report = build_advisory(snap, dq, config, dry_run=True)
        report.validate()
    except Exception as exc:  # noqa: BLE001
        return "DOWN", f"advisory build failed: {exc}", {}
    from ..advisor.providers import provider_key_status
    return "OK", f"dry-run OK ({sym}/{tf}, bias {report.bias})", {
        "bias": report.bias, "conviction": report.conviction_pct,
        **{f"key_{k}": v for k, v in provider_key_status().items()},
    }


def check_knowledge(store: Store, config: dict[str, Any]) -> CheckResult:
    """Verify the vector store is reachable and how many news docs it holds."""
    try:
        from ..knowledge.vector_store import KnowledgeStore
        ks = KnowledgeStore(config)  # embedder is lazy — not loaded here
        total = ks.count()
        per_symbol = {s: ks.count(s) for s in config["symbols"]}
    except Exception as exc:  # noqa: BLE001
        return "DOWN", f"vector store unavailable: {exc}", {}
    if total == 0:
        return "DEGRADED", "knowledge base empty (run ingest_news)", {"docs": 0}
    missing = [s for s, n in per_symbol.items() if n == 0]
    detail = f"{total} news docs (" + ", ".join(f"{s}:{n}" for s, n in per_symbol.items()) + ")"
    if missing:
        return "DEGRADED", detail + f" — no docs for {','.join(missing)}", \
            {"docs": total, **per_symbol}
    return "OK", detail, {"docs": total, **per_symbol}


def check_market_context(store: Store, config: dict[str, Any]) -> CheckResult:
    """Reachability of the optional Phase E2 enrichment sources, right now.

    These never gate the app (advisory/UI degrade gracefully without them),
    so this check is DEGRADED — never DOWN — when a source is unreachable;
    it exists purely so a silent gap is visible instead of invisible.
    """
    from ..knowledge.coingecko import global_market
    from ..market.derivatives import funding_and_oi
    from ..market.sentiment import fear_greed

    primary = _primary_series(store, config)
    check_symbol = primary[0] if primary else config["symbols"][0]

    status = {
        "fear_greed": "ok" if fear_greed(config) is not None else "unavailable",
        "global_market": "ok" if global_market(config) is not None else "unavailable",
        "derivatives": "ok" if funding_and_oi(check_symbol, config) is not None else "unavailable",
    }
    unavailable = [k for k, v in status.items() if v == "unavailable"]
    if unavailable:
        return "DEGRADED", f"unavailable: {', '.join(unavailable)}", status
    return "OK", "all market-context sources reachable", status


def check_whales(store: Store, config: dict[str, Any]) -> CheckResult:
    """Is the standalone whale-detection daemon (qe-whale-detector) alive?

    Reads its heartbeat from component_health (written by WhaleDetector via
    the same HealthRegistry every other component uses). DEGRADED — never
    DOWN — when the daemon isn't running; whale detection is an enrichment,
    not a dependency of the core engine.
    """
    from datetime import datetime, timezone

    wc = config.get("whales", {})
    if not wc.get("enabled", True):
        return "OK", "whale detection disabled in config.yaml", {}

    rows = {r["component"]: r for r in store.read_health()}
    row = rows.get("whales")
    if row is None:
        return "DEGRADED", "whale detector has never reported in (run qe-whale-detector)", {}

    updated_at = row.get("updated_at")
    try:
        ts = datetime.strptime(updated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age_s = (datetime.now(timezone.utc) - ts).total_seconds()
    except (TypeError, ValueError):
        age_s = float("inf")

    metrics: dict[str, Any] = {"last_heartbeat": updated_at, "age_s": round(age_s, 1)}
    try:
        import json
        metrics.update(json.loads(row.get("metrics_json") or "{}"))
    except (TypeError, ValueError):
        pass

    stale_after = wc.get("websocket", {}).get("heartbeat_interval_s", 60) * 3
    if age_s > stale_after:
        return "DEGRADED", (
            f"whale detector heartbeat stale ({age_s:.0f}s old) — "
            f"is qe-whale-detector running?"
        ), metrics
    return "OK", "whale detector heartbeat fresh", metrics


def check_news_ingestion(store: Store, config: dict[str, Any]) -> CheckResult:
    """Is the standalone news-polling daemon (qe-news-poller) alive?

    Same pattern as check_whales: reads the daemon's own heartbeat from
    component_health. DEGRADED — never DOWN — when it isn't running; news
    is an enrichment for the stocks track, not a dependency of the crypto core.
    """
    from datetime import datetime, timezone

    rows = {r["component"]: r for r in store.read_health()}
    row = rows.get("news_ingestion")
    if row is None:
        return "DEGRADED", "news poller has never reported in (run qe-news-poller)", {}

    updated_at = row.get("updated_at")
    try:
        ts = datetime.strptime(updated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age_s = (datetime.now(timezone.utc) - ts).total_seconds()
    except (TypeError, ValueError):
        age_s = float("inf")

    metrics: dict[str, Any] = {"last_heartbeat": updated_at, "age_s": round(age_s, 1)}
    try:
        import json
        metrics.update(json.loads(row.get("metrics_json") or "{}"))
    except (TypeError, ValueError):
        pass

    stale_after = config.get("news", {}).get("poll_minutes", 15) * 60 * 2
    if age_s > stale_after:
        return "DEGRADED", (
            f"news poller heartbeat stale ({age_s:.0f}s old) — is qe-news-poller running?"
        ), metrics
    return "OK", "news poller heartbeat fresh", metrics


def check_news_analysis(store: Store, config: dict[str, Any]) -> CheckResult:
    """Did the last triage+analysis cycle complete? Same heartbeat-freshness
    shape as check_news_ingestion — DEGRADED (never DOWN) when it hasn't run
    recently or the daily LLM budget is exhausted (both are expected,
    recoverable states, not failures)."""
    from datetime import datetime, timezone

    rows = {r["component"]: r for r in store.read_health()}
    row = rows.get("news_analysis")
    if row is None:
        return "DEGRADED", "news analysis has never run yet", {}

    updated_at = row.get("updated_at")
    try:
        ts = datetime.strptime(updated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age_s = (datetime.now(timezone.utc) - ts).total_seconds()
    except (TypeError, ValueError):
        age_s = float("inf")

    metrics: dict[str, Any] = {"last_run": updated_at, "age_s": round(age_s, 1)}
    try:
        import json
        metrics.update(json.loads(row.get("metrics_json") or "{}"))
    except (TypeError, ValueError):
        pass

    if row.get("status") == "DEGRADED":
        return "DEGRADED", row.get("last_error_msg") or "news analysis degraded", metrics

    stale_after = config.get("news", {}).get("analysis_interval_minutes", 30) * 60 * 2
    if age_s > stale_after:
        return "DEGRADED", (
            f"news analysis stale ({age_s:.0f}s old) — is a cycle being run?"
        ), metrics
    return "OK", "news analysis up to date", metrics


def check_alert_router(store: Store, config: dict[str, Any]) -> CheckResult:
    """Is the alerts table reachable and receiving alerts across channels?

    OK as long as the table is queryable — an empty table (no alerts fired
    yet, e.g. a fresh install) is not a failure, just zero counts.
    """
    from datetime import datetime, timedelta, timezone

    from common.alerts import AlertStore

    try:
        alert_store = AlertStore(config["data"]["db_path"])
        since_ms = int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp() * 1000)
        metrics = {
            "fired_today": {
                channel: alert_store.count_since(channel, since_ms)
                for channel in ("CRYPTO", "STOCKS")
            },
        }
    except Exception as exc:  # noqa: BLE001
        return "DOWN", f"alerts table unreachable: {exc}", {}
    return "OK", "alert router reachable", metrics


ALL_CHECKS = {
    "data": check_data,
    "indicators": check_indicators,
    "structure": check_structure,
    "regime": check_regime,
    "scoring": check_scoring,
    "backtest": check_backtest,
    "advisor": check_advisor,
    "knowledge": check_knowledge,
    "market_context": check_market_context,
    "whales": check_whales,
    "news_ingestion": check_news_ingestion,
    "news_analysis": check_news_analysis,
    "alert_router": check_alert_router,
}


def run_all_checks(store: Store, config: dict[str, Any]) -> dict[str, CheckResult]:
    results: dict[str, CheckResult] = {}
    for name, fn in ALL_CHECKS.items():
        try:
            results[name] = fn(store, config)
        except Exception as exc:  # noqa: BLE001 - a check must never crash the run
            results[name] = ("DOWN", f"check raised: {exc}", {})
    return results
