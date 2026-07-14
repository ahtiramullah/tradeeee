"""The product webapp (Phase D) — auth, routing, dashboard, research, ops.

One FastAPI process serving:
  /login /signup /logout      local auth (see auth.py)
  /app                        live dashboard (default BTCUSDT)
  /research                   async coin research (Phase C bundle)
  /ops                        the original ops/health view (unprotected)
  /api/chart                  fast candles+zones+ema (timeframe switcher)
  /api/coin                   CoinGecko info
  /api/dashboard-news         advisory news, TTL-cached per symbol
  /api/research               full ResearchBundle (n8n-ready)
  /api/whales/{symbol}        recent whale events + pressure + outcome stats
  /api/health                 unchanged machine-readable health
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from common.alerts import AlertStore

from .. import load_config
from ..advisor.analyst import build_advisory
from ..advisor.news_digest import simplify_and_rank_news
from ..data.exchanges import list_symbols
from ..data.store import Store
from ..health.logger import get_logger, setup_logging
from ..knowledge.coingecko import coin_info
from ..knowledge.ingest import base_asset
from ..pipeline import latest_snapshot
from ..research import (
    UnknownSymbol, market_context_to_dict, chart_only, ensure_klines,
    format_market_context, gather_market_context, market_context_availability,
    research, resolve_symbol,
)
from ..whales.context import gather_whale_context
from ..whales.store import WhaleStore
from .auth import AuthError, UserStore, session_secret

_HERE = Path(__file__).parent

# In-memory TTL cache for dashboard news (avoid re-billing the LLM per visit).
_NEWS_TTL_S = 600.0
_news_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _tf_sorted(timeframes: list[str]) -> list[str]:
    def minutes(tf: str) -> int:
        unit = tf[-1]
        n = int(tf[:-1])
        return n * {"m": 1, "h": 60, "d": 1440, "w": 10080}[unit]
    return sorted(timeframes, key=minutes)


def create_app(config: Optional[dict[str, Any]] = None) -> FastAPI:
    config = config or load_config()
    setup_logging(config)
    log = get_logger("webapp")
    store = Store(config["data"]["db_path"])
    users = UserStore(config["data"]["db_path"])
    whale_store = WhaleStore(config["data"]["db_path"])
    alert_store = AlertStore(config["data"]["db_path"])
    templates = Jinja2Templates(directory=_HERE / "templates")

    app = FastAPI(title="Quant Engine", version="0.2.0")
    app.add_middleware(SessionMiddleware, secret_key=session_secret(config))
    app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")
    # Cache-buster: newest mtime of the static dir — browsers reload JS/CSS the
    # moment any asset changes, no hard refresh needed.
    static_v = str(int(max(p.stat().st_mtime for p in (_HERE / "static").iterdir())))
    templates.env.globals["static_v"] = static_v

    def user_of(request: Request) -> Optional[dict[str, Any]]:
        return request.session.get("user")

    def render(request: Request, template: str, **ctx: Any) -> HTMLResponse:
        ctx.setdefault("user", user_of(request))
        return templates.TemplateResponse(request, template, ctx)

    def login_redirect() -> RedirectResponse:
        return RedirectResponse("/login", status_code=303)

    # ---------------- auth ----------------
    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return RedirectResponse("/app" if user_of(request) else "/login", status_code=303)

    @app.get("/signup", response_class=HTMLResponse)
    def signup_form(request: Request):
        return render(request, "signup.html", user=None)

    @app.post("/signup", response_class=HTMLResponse)
    def signup(request: Request, email: str = Form(...), password: str = Form(...)):
        try:
            uid = users.create_user(email, password)
        except AuthError as exc:
            return render(request, "signup.html", user=None, error=str(exc), email=email)
        request.session["user"] = {"id": uid, "email": email.strip().lower()}
        return RedirectResponse("/app", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        if user_of(request):
            return RedirectResponse("/app", status_code=303)
        return render(request, "login.html", user=None)

    @app.post("/login", response_class=HTMLResponse)
    def login(request: Request, email: str = Form(...), password: str = Form(...)):
        u = users.verify_user(email, password)
        if u is None:
            return render(request, "login.html", user=None,
                          error="Incorrect email or password.", email=email)
        request.session["user"] = u
        return RedirectResponse("/app", status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # ---------------- dashboard ----------------
    @app.get("/app", response_class=HTMLResponse)
    def dashboard(request: Request, symbol: str = "BTC", timeframe: str = "1h"):
        if not user_of(request):
            return login_redirect()
        timeframes = _tf_sorted(config["webapp"]["chart_timeframes"])
        if timeframe not in timeframes:
            timeframe = "1h" if "1h" in timeframes else timeframes[0]
        ctx: dict[str, Any] = {
            "active": "dashboard", "timeframes": timeframes,
            "timeframe": timeframe, "symbol_input": symbol,
            "snapshot": None, "error": None, "engine_verdict": None,
        }
        try:
            resolved = resolve_symbol(symbol, config, store)
            ensure_klines(store, resolved, timeframe, config)
            snap, _dq = latest_snapshot(store, resolved, timeframe, config)
            ctx.update(symbol=resolved, base=base_asset(resolved), snapshot=snap)
            # Instant deterministic verdict (no LLM, ~ms) — the page shows this
            # immediately; the LLM verdict upgrades it asynchronously.
            try:
                dry = build_advisory(snap, _dq, config, dry_run=True)
                ctx["engine_verdict"] = _verdict_of(dry)
            except Exception as exc:  # noqa: BLE001
                log.warning("engine verdict failed: {}", exc)
                ctx["engine_verdict"] = None
        except UnknownSymbol as exc:
            ctx["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            log.exception("dashboard failed")
            ctx["error"] = f"dashboard error: {exc}"
        return render(request, "dashboard.html", **ctx)

    # ---------------- research ----------------
    @app.get("/research", response_class=HTMLResponse)
    def research_page(request: Request, symbol: str = "", timeframe: str = "1h",
                      dry_run: bool = False):
        if not user_of(request):
            return login_redirect()
        return render(request, "research.html", active="research",
                      timeframes=_tf_sorted(config["webapp"]["chart_timeframes"]),
                      timeframe=timeframe, symbol=symbol.strip(),
                      symbol_input=symbol, dry_run=dry_run)

    @app.get("/advisor")
    def advisor_redirect():
        return RedirectResponse("/research", status_code=301)

    # ---------------- ops (unprotected, localhost view) ----------------
    @app.get("/ops", response_class=HTMLResponse)
    def ops(request: Request):
        health = _collect_health()
        snapshots = _collect_snapshots()
        return render(request, "ops.html", active="ops",
                      user=user_of(request) or {"email": "ops"},
                      health=health, snapshots=snapshots,
                      crypto_alerts=alert_store.recent(channel="CRYPTO", limit=20),
                      stock_alerts=alert_store.recent(channel="STOCKS", limit=20),
                      log_tail="\n".join(_tail_log(50)) or "(no log lines yet)")

    # ---------------- APIs ----------------
    @app.get("/api/chart")
    def api_chart(request: Request, symbol: str, timeframe: str = "1h"):
        if not user_of(request):
            return JSONResponse({"error": "login required"}, status_code=401)
        try:
            return JSONResponse(chart_only(symbol, timeframe, config, store))
        except UnknownSymbol as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/coin")
    def api_coin(request: Request, base: str):
        if not user_of(request):
            return JSONResponse({"error": "login required"}, status_code=401)
        info = coin_info(base, config)
        if info is None:
            return JSONResponse({"error": "coin not found"}, status_code=404)
        return JSONResponse(info.to_dict())

    @app.get("/api/symbols")
    def api_symbols(request: Request):
        if not user_of(request):
            return JSONResponse({"error": "login required"}, status_code=401)
        return JSONResponse({"symbols": list_symbols(config)})

    @app.get("/api/dashboard-news")
    def api_dashboard_news(request: Request, symbol: str):
        if not user_of(request):
            return JSONResponse({"error": "login required"}, status_code=401)
        try:
            resolved = resolve_symbol(symbol, config, store)
        except UnknownSymbol as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

        hit = _news_cache.get(resolved)
        if hit and (time.time() - hit[0]) < _NEWS_TTL_S:
            return JSONResponse({**hit[1], "cached": True})

        payload = _build_news(resolved)
        _news_cache[resolved] = (time.time(), payload)
        return JSONResponse({**payload, "cached": False})

    def _verdict_of(report: Any) -> dict[str, Any]:
        """Map an AdvisoryReport onto a clear BUY / SELL / WAIT verdict."""
        action = {"LONG": "BUY", "SHORT": "SELL"}.get(report.bias, "WAIT")
        return {
            "action": action,
            "bias": report.bias,
            "conviction_pct": report.conviction_pct,
            "conviction_label": report.conviction_label,
            "caveat": report.conviction_caveat,
            "entry": report.entry, "stop": report.stop, "target": report.target,
            "summary": report.technical_summary,
            "risks": report.risks[:4],
            "regime": report.regime,
            "data_quality": report.data_quality,
            "model": report.model,
            "disclaimer": report.disclaimer,
        }

    def _build_news(symbol: str) -> dict[str, Any]:
        """Advisory news + verdict via the provider chain; deterministic fallback."""
        kb_items: list[dict[str, Any]] = []
        knowledge: Optional[list[str]] = None
        try:
            from ..knowledge.vector_store import KnowledgeStore
            ks = KnowledgeStore(config)
            rows = ks.query(symbol, f"{base_asset(symbol)} latest news and catalysts",
                            config["knowledge"]["retrieval"]["top_k"])
            kb_items = [
                {"headline": r["text"][:140], "url": r["url"], "sentiment": "neutral",
                 "published": r["published_at"], "impact": None}
                for r in rows
            ]
            knowledge = [r["text"] for r in rows] or None
        except Exception as exc:  # noqa: BLE001
            log.warning("kb news skipped: {}", exc)

        try:
            snap, dq = latest_snapshot(store, symbol, "1h", config)
        except Exception as exc:  # noqa: BLE001
            log.warning("dashboard snapshot unavailable: {}", exc)
            return {"news": simplify_and_rank_news(kb_items, config), "verdict": None,
                    "model": "knowledge-base (no data)"}

        mkt_ctx = gather_market_context(symbol, config)
        market_context_text = format_market_context(mkt_ctx)
        market_context_payload = {
            "data": market_context_to_dict(mkt_ctx),
            "availability": market_context_availability(mkt_ctx),
        }

        whale_ctx: dict[str, Any] = {}
        whale_context_text = None
        if config.get("whales", {}).get("enabled", True):
            try:
                whale_ctx = gather_whale_context(symbol, config)
                whale_context_text = whale_ctx.get("summary")
            except Exception as exc:  # noqa: BLE001
                log.warning("whale context skipped: {}", exc)

        try:
            report = build_advisory(snap, dq, config, knowledge=knowledge,
                                    market_context=market_context_text,
                                    whale_context=whale_context_text)
            news = [
                {"headline": n.headline, "url": n.url, "sentiment": n.sentiment,
                 "published": n.published, "impact": n.impact}
                for n in report.news
            ] or kb_items
            news = simplify_and_rank_news(news, config)
            return {"news": news, "verdict": _verdict_of(report), "model": report.model,
                    "market_context": market_context_payload, "whale_activity": whale_ctx}
        except Exception as exc:  # noqa: BLE001
            # LLM unavailable — deterministic engine verdict still stands.
            log.warning("dashboard news LLM unavailable: {}", exc)
            report = build_advisory(snap, dq, config, dry_run=True)
            return {"news": simplify_and_rank_news(kb_items, config), "verdict": _verdict_of(report),
                    "model": "engine-only (LLM unavailable)",
                    "market_context": market_context_payload, "whale_activity": whale_ctx}

    @app.get("/api/whales/{symbol}")
    def api_whales(request: Request, symbol: str):
        if not user_of(request):
            return JSONResponse({"error": "login required"}, status_code=401)
        try:
            resolved = resolve_symbol(symbol, config, store)
        except UnknownSymbol as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        ctx = gather_whale_context(resolved, config, whale_store=whale_store)
        ctx["outcome_stats"] = whale_store.outcome_stats(resolved)
        return JSONResponse(ctx)

    @app.get("/api/research")
    def api_research(request: Request, symbol: str, timeframe: str = "1h",
                     dry_run: bool = False):
        if not user_of(request):
            return JSONResponse({"error": "login required"}, status_code=401)
        try:
            bundle = research(symbol, timeframe, config, store, dry_run=dry_run)
            return JSONResponse(bundle.to_dict())
        except UnknownSymbol as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except Exception as exc:  # noqa: BLE001
            log.exception("research failed")
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/health")
    def api_health():
        return JSONResponse({
            "components": _collect_health(),
            "snapshots": _collect_snapshots(),
        })

    # ---------------- ops helpers ----------------
    def _collect_health() -> list[dict[str, Any]]:
        rows = store.read_health()
        for r in rows:
            try:
                r["metrics"] = json.loads(r.get("metrics_json") or "{}")
            except json.JSONDecodeError:
                r["metrics"] = {}
        return rows

    def _collect_snapshots() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for sym in config["symbols"]:
            for tf in config["timeframes"]:
                if store.row_count(sym, tf) == 0:
                    continue
                try:
                    snap, dq = latest_snapshot(store, sym, tf, config)
                    out.append({"snapshot": snap.to_dict(), "data_quality": dq.quality})
                except Exception as exc:  # noqa: BLE001
                    out.append({"error": f"{sym}/{tf}: {exc}"})
        return out

    def _tail_log(n: int = 50) -> list[str]:
        path = Path(config["observability"]["log_file"])
        if not path.exists():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        rendered: list[str] = []
        for line in lines[-n:]:
            try:
                rec = json.loads(line)
                rendered.append((rec.get("text") or "").strip() or line)
            except json.JSONDecodeError:
                rendered.append(line)
        return rendered

    return app
