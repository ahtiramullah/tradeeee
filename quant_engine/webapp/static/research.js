/* Research page logic (Phase G6): async bundle fetch, rendered with the same
 * workspace/compact-row/macro-zone design system as the dashboard (G5), just
 * without a full-width hero — this page is multi-coin/on-demand, not a
 * single "your portfolio" view. */
"use strict";

document.addEventListener("DOMContentLoaded", async () => {
  setupSymbolAutocomplete();
  if (!window.RESEARCH) return;
  const { symbol, timeframe, dry_run, timeframes } = window.RESEARCH;
  const results = document.getElementById("results");
  const progress = document.getElementById("progress");

  const hints = [
    "auto-fetching klines / news…",
    "building structure and indicators…",
    "analyst is running (LLM) — this may take a moment…",
  ];
  let hi = 0;
  const ticker = setInterval(() => {
    if (progress) progress.textContent = hints[Math.min(hi++, hints.length - 1)];
  }, 4000);

  let d;
  try {
    const r = await fetch(`/api/research?symbol=${encodeURIComponent(symbol)}` +
      `&timeframe=${encodeURIComponent(timeframe)}&dry_run=${dry_run}`);
    d = await r.json();
    if (!r.ok) throw new Error(d.error || r.statusText);
  } catch (e) {
    clearInterval(ticker);
    results.innerHTML = `<div class="flash-error">❌ ${esc(String(e.message || e))}</div>`;
    return;
  }
  clearInterval(ticker);

  results.innerHTML = symbolHeader(d) + `<div class="workspace">
    <div class="main">
      <div class="card">
        <div id="chart"></div>
        <div class="chart-legend">
          <span style="color:#3fb950">━ support</span> ·
          <span style="color:#f85149">━ resistance</span> ·
          <span style="color:#e3b341">─ EMA20</span> ·
          <span style="color:#58a6ff">─ EMA50</span> ·
          <span style="color:#bc8cff">─ EMA200</span> ·
          <span style="color:#3fb950">╱ uptrend</span> ·
          <span style="color:#f85149">╲ downtrend</span> ·
          thick solid = all-time major level · dashed = recent/channel
        </div>
      </div>
      <div class="card">
        <h2><span class="dot"></span>Levels &amp; signals</h2>
        <div id="lines-guide">${guideHtml(d)}</div>
      </div>
      ${analystCard(d)}
    </div>
    <div class="aside">
      <div class="card">
        <h2><span class="dot"></span>Market pulse</h2>
        ${pulseHtml(d)}
      </div>
      ${coinCard(d)}
      <div class="card">
        <h2><span class="dot"></span>Hot news</h2>
        ${newsHtml(d)}
      </div>
    </div>
  </div>`;

  // Live chart with timeframe switching (shared chart.js).
  const live = createLiveChart(document.getElementById("chart"), {
    symbol: d.symbol, timeframe: d.timeframe,
    liveDot: document.getElementById("live-dot"),
    onTick: (price) => {
      const el = document.getElementById("stat-price");
      if (el) el.textContent = price.toLocaleString(undefined, {
        minimumFractionDigits: 2, maximumFractionDigits: 2,
      });
    },
    onData: (cd) => {
      const el = document.getElementById("lines-guide");
      if (el) el.innerHTML = guideHtml(cd);
    },
  });
  live.switchTo(d.symbol, d.timeframe);
  bindTimeframeSwitch(document.getElementById("tf-switch"), live);
});

function symbolHeader(d) {
  const s = d.snapshot, c = d.coin;
  const chg = c && c.change_24h_pct;
  const chgHtml = chg != null
    ? `<span class="${chg >= 0 ? "up" : "down"}">${chg >= 0 ? "▲" : "▼"} ${Math.abs(chg).toFixed(2)}% 24h</span>`
    : `<span class="faint">24h —</span>`;
  const tfs = (window.RESEARCH.timeframes || []).map((tf) =>
    `<button data-tf="${tf}" class="${tf === d.timeframe ? "active" : ""}">${tf}</button>`
  ).join("");
  return `<div class="symbol-header">
    <span class="price" id="stat-price">${Number(s.price).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>
    <span class="name">${esc(d.symbol)} · ${chgHtml}</span>
    <span class="pill regime-pill">${esc(s.regime)}</span>
    <span class="tf-switch" id="tf-switch">${tfs}</span>
    <span class="faint"><span class="live-dot" id="live-dot"></span>live</span>
  </div>`;
}

function guideHtml(d) {
  const guide = d.guide || [];
  if (!guide.length) {
    return d.levels_story && d.levels_story.length
      ? `<ul class="story">${d.levels_story.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>`
      : '<div class="faint">no levels found.</div>';
  }
  // Support/resistance is already capped server-side to the top 3 most
  // relevant levels (quant_engine/structure/story.py::chart_guide) — shown
  // as name/price/status only, no touch count or marketing clause.
  const levels = guide.filter((g) => g.kind === "support" || g.kind === "resistance");
  const other = guide.filter((g) => g.kind !== "support" && g.kind !== "resistance");

  const levelRow = (g) => `
    <li class="level-row ${g.scope === "macro" ? "macro" : ""}">
      <span class="swatch ${g.scope === "macro" ? "thick" : ""}" style="background:${g.color}"></span>
      <span class="lbl" title="${esc(g.text)}">${esc(g.title)}</span>
      ${g.status ? `<span class="status-pill">${esc(g.status)}</span>` : ""}
    </li>`;
  const otherRow = (g) => `
    <li class="level-row">
      <span class="swatch" style="background:${g.color}"></span>
      <span class="lbl" title="${esc(g.text)}">${esc(g.title)}</span>
      <span class="short">${esc(g.short || "")}</span>
      ${g.status ? `<span class="status-pill">${esc(g.status)}</span>` : ""}
    </li>`;
  const group = (title, items, rowFn) => items.length
    ? `<div class="level-group"><div class="level-group-title">${title}</div>
        <ul class="level-rows">${items.map(rowFn).join("")}</ul></div>` : "";

  return (d.guide_legend ? `<div class="legend-line">${esc(d.guide_legend)}</div>` : "") +
    group("Key levels", levels, levelRow) +
    group("Trend &amp; momentum", other, otherRow);
}

function pulseHtml(d) {
  const mc = d.market_context || {};
  const fg = mc.fear_greed, gm = mc.global_market, dv = mc.derivatives;
  const row = (label, valueHtml, subHtml) =>
    `<div class="pulse-row"><div><div class="label">${label}</div><div class="sub">${subHtml}</div></div>
      <div class="value">${valueHtml}</div></div>`;

  const rows = [
    fg ? row("Fear &amp; Greed", `${fg.value}/100`, esc(fg.classification))
       : row("Fear &amp; Greed", '<span class="faint">n/a</span>', "unavailable"),
    gm ? row("BTC Dominance", `${gm.btc_dominance_pct.toFixed(1)}%`,
          `<span class="${gm.market_cap_change_24h_pct >= 0 ? "up" : "down"}">mcap ${gm.market_cap_change_24h_pct >= 0 ? "▲" : "▼"} ${Math.abs(gm.market_cap_change_24h_pct).toFixed(2)}%</span>`)
       : row("BTC Dominance", '<span class="faint">n/a</span>', "unavailable"),
    dv ? row("Funding rate", `${dv.funding_rate_pct >= 0 ? "+" : ""}${dv.funding_rate_pct.toFixed(4)}%`,
          dv.funding_rate_pct > 0.02 ? "crowded long" : dv.funding_rate_pct < -0.02 ? "crowded short" : "balanced")
       : row("Funding rate", '<span class="faint">n/a</span>', "no futures market (normal for small coins)"),
  ];
  const src = d.data_sources && d.data_sources.candles && d.data_sources.candles !== "binance"
    ? `<div class="faint" style="margin-top:6px">candles served by fallback exchange: ${esc(d.data_sources.candles)}</div>` : "";
  return rows.join("") + src;
}

function coinCard(d) {
  const c = d.coin;
  if (!c) return "";
  const body = c.description
    ? `<p style="font-size:13px" class="muted">${esc(c.description)}</p>` : "";
  return `<div class="card">
    <h2><span class="dot"></span>${esc(c.name)}</h2>
    <div><span class="pill">#${c.market_cap_rank ?? "?"}</span>
      <span class="muted">${c.market_cap ? "$" + (c.market_cap / 1e9).toFixed(1) + "B mcap" : ""}</span></div>
    ${body}
  </div>`;
}

function analystCard(d) {
  const a = d.advisory;
  if (!a) {
    const err = d.advisory_error
      ? `<div class="faint">LLM analyst unavailable (${esc(d.advisory_error.slice(0, 140))}…) — the engine levels above are still reliable.</div>`
      : `<div class="faint">analyst read not available yet.</div>`;
    return `<div class="card"><h2><span class="dot"></span>Analyst read</h2>${err}</div>`;
  }
  const plan = a.bias !== "NEUTRAL" ? `
    <div class="hero-plan">
      <div class="hero-chip"><div class="label">Entry</div><div class="value">${fmt(a.entry)}</div></div>
      <div class="hero-chip"><div class="label">Stop</div><div class="value" style="color:var(--red)">${fmt(a.stop)}</div></div>
      <div class="hero-chip"><div class="label">Target</div><div class="value" style="color:var(--green)">${fmt(a.target)}</div></div>
    </div>` : "";
  const risks = (a.risks || []).map((r) => `<li>${esc(r)}</li>`).join("");
  const dq = d.snapshot.data_quality === "ok" ? "" : ' <span class="risk">[data DEGRADED]</span>';
  return `<div class="card">
    <h2><span class="dot"></span>Analyst read${dq}
      <span class="hint">bias <b>${esc(a.bias)}</b> · conviction ${a.conviction_pct}% (${esc(a.conviction_label)})</span>
    </h2>
    <div class="hero-caveat">⚠ ${esc(a.conviction_caveat)}</div>
    ${plan}
    <p style="font-size:13px">${esc(a.technical_summary)}</p>
    ${risks ? `<details class="hero-risks" open><summary>${(a.risks || []).length} risk(s) to know about</summary><ul>${risks}</ul></details>` : ""}
    <div class="faint">model: ${esc(String(a.model))} · ${esc(a.disclaimer)}</div>
  </div>`;
}

function fmt(x) {
  return x == null ? "—" : Number(x).toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function newsHtml(d) {
  // d.news is server-ranked (most relevant first) and Gemini-summarized —
  // see quant_engine/advisor/news_digest.py. Falls back to kb_news if the
  // unified field is ever missing (older cached bundle shape).
  const items = (d.news && d.news.length)
    ? d.news
    : (d.kb_news || []).slice(0, 5).map((n) => ({
        headline: n.text.slice(0, 120) + "…", url: n.url,
        sentiment: "neutral", published: n.published_at, source: n.source,
      }));
  if (!items.length) return '<div class="faint">no news found</div>';
  const lis = items.map((n) => {
    const sent = (n.sentiment || "neutral").toLowerCase();
    const domain = n.url ? new URL(n.url).hostname.replace("www.", "") : (n.source || "");
    const head = n.url
      ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.headline)}</a>`
      : esc(n.headline);
    const meta = [domain, n.published].filter(Boolean).join(" · ");
    const impact = n.impact ? `<div class="news-impact">${esc(n.impact)}</div>` : "";
    return `<li class="${sent}">
      <div class="news-head">${head}</div>
      <div class="news-meta">${esc(meta)}</div>
      ${impact}
    </li>`;
  });
  const advErr = d.advisory_error
    ? `<div class="faint" style="margin-top:10px">LLM analyst unavailable — showing knowledge-base news instead.</div>` : "";
  return `<ul class="news-compact">${lis.join("")}</ul>${advErr}`;
}

// ---- coin search autocomplete (Phase G3, shared pattern with dashboard.js) --
function setupSymbolAutocomplete() {
  const input = document.getElementById("symbol-input");
  const dropdown = document.getElementById("symbol-dropdown");
  if (!input || !dropdown) return;

  let all = [];
  fetch("/api/symbols").then((r) => r.json()).then((d) => { all = d.symbols || []; }).catch(() => {});

  let hiIndex = -1;
  function render(matches) {
    hiIndex = -1;
    if (!matches.length) { dropdown.innerHTML = '<div class="empty">no match</div>'; dropdown.classList.add("open"); return; }
    dropdown.innerHTML = matches.slice(0, 30).map((s) =>
      `<div class="opt" data-symbol="${esc(s.base)}"><b>${esc(s.base)}</b><span>${esc(s.symbol)}</span></div>`
    ).join("");
    dropdown.classList.add("open");
  }

  input.addEventListener("input", () => {
    const q = input.value.trim().toUpperCase();
    if (!q) { dropdown.classList.remove("open"); return; }
    render(all.filter((s) => s.base.startsWith(q) || s.symbol.startsWith(q)));
  });
  input.addEventListener("focus", () => { if (input.value.trim()) input.dispatchEvent(new Event("input")); });
  document.addEventListener("click", (e) => {
    if (!dropdown.contains(e.target) && e.target !== input) dropdown.classList.remove("open");
  });
  dropdown.addEventListener("click", (e) => {
    const opt = e.target.closest(".opt");
    if (!opt) return;
    input.value = opt.dataset.symbol;
    dropdown.classList.remove("open");
    input.form.submit();
  });
  input.addEventListener("keydown", (e) => {
    const opts = dropdown.querySelectorAll(".opt");
    if (e.key === "ArrowDown" && opts.length) { e.preventDefault(); hiIndex = Math.min(hiIndex + 1, opts.length - 1); highlight(opts); }
    else if (e.key === "ArrowUp" && opts.length) { e.preventDefault(); hiIndex = Math.max(hiIndex - 1, 0); highlight(opts); }
    else if (e.key === "Enter" && hiIndex >= 0 && opts[hiIndex]) {
      e.preventDefault();
      input.value = opts[hiIndex].dataset.symbol;
      dropdown.classList.remove("open");
      input.form.submit();
    }
  });
  function highlight(opts) {
    opts.forEach((o, i) => o.classList.toggle("hi", i === hiIndex));
    if (opts[hiIndex]) opts[hiIndex].scrollIntoView({ block: "nearest" });
  }
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
