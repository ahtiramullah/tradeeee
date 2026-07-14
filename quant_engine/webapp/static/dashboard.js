/* Dashboard page logic (Phase G5 redesign): hero verdict + workspace + compact
 * levels + coin autocomplete + live chart. */
"use strict";

document.addEventListener("DOMContentLoaded", async () => {
  setupSymbolAutocomplete();
  if (!window.DASH) return;
  const { symbol, timeframe, base } = window.DASH;

  // ---- live chart (levels card re-renders on every data refresh) ---------
  const live = createLiveChart(document.getElementById("chart"), {
    symbol, timeframe,
    liveDot: document.getElementById("live-dot"),
    onTick: (price) => {
      const el = document.getElementById("stat-price");
      if (el) el.textContent = price.toLocaleString(undefined, {
        minimumFractionDigits: 2, maximumFractionDigits: 2,
      });
    },
    onData: (d) => renderGuide(document.getElementById("lines-guide"), d.guide, d.guide_legend),
  });
  live.switchTo(symbol, timeframe).catch((e) => {
    console.error("chart:", e);
    document.getElementById("lines-guide").innerHTML =
      `<div class="faint">chart failed to load: ${escapeHtml(String(e.message || e))}</div>`;
  });
  bindTimeframeSwitch(document.getElementById("tf-switch"), live);

  // ---- coin stats (CoinGecko, async) -------------------------------------
  fetch(`/api/coin?base=${encodeURIComponent(base)}`)
    .then((r) => (r.ok ? r.json() : null))
    .then((c) => {
      if (!c) return;
      const chg = c.change_24h_pct;
      if (chg != null) {
        const el = document.getElementById("stat-change");
        el.innerHTML = `<span class="${chg >= 0 ? "up" : "down"}">` +
          `${chg >= 0 ? "▲" : "▼"} ${Math.abs(chg).toFixed(2)}% 24h</span>`;
      }
    })
    .catch(() => {});

  // ---- hero verdict + hot news (one advisory call, cached server-side) ----
  const heroEl = document.getElementById("hero-verdict");
  const newsEl = document.getElementById("news");

  if (window.DASH.engineVerdict && heroEl) {
    heroEl.insertAdjacentHTML("beforeend",
      '<div id="hero-upgrading" class="faint" style="margin-top:10px">' +
      '<span class="spinner"></span>LLM analyst is running a deep review ' +
      '(news + web search)… the engine verdict above is already final.</div>');
  }

  try {
    const r = await fetch(`/api/dashboard-news?symbol=${encodeURIComponent(symbol)}`);
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.statusText);
    if (d.verdict && heroEl) renderHero(heroEl, d.verdict, d.model, d.cached);
    renderNews(newsEl, d);
    if (d.market_context) renderMarketPulse(document.getElementById("market-pulse"), d.market_context);
  } catch (e) {
    const up = document.getElementById("hero-upgrading");
    if (up) up.innerHTML = "LLM analyst is currently unavailable — the engine verdict is final.";
    newsEl.innerHTML =
      `<div class="faint">news unavailable: ${escapeHtml(String(e.message || e))}</div>`;
  }
});

// ---- hero verdict band ------------------------------------------------------
const ACTION_META = { BUY: "▲", SELL: "▼", WAIT: "■" };

function renderHero(el, v, model, cached) {
  if (!v) {
    el.className = "hero-verdict wait";
    el.innerHTML = '<div class="faint">no verdict could be built for this coin yet (not enough data).</div>';
    return;
  }
  const cls = (v.action || "WAIT").toLowerCase();
  el.className = `hero-verdict ${cls}`;
  const dq = v.data_quality === "ok" ? "" :
    ' <span class="risk">[data stale/incomplete — use caution]</span>';
  const plan = (v.action !== "WAIT" && v.entry != null) ? `
    <div class="hero-plan">
      <div class="hero-chip"><div class="label">Entry</div><div class="value">${fmt(v.entry)}</div></div>
      <div class="hero-chip"><div class="label">Stop</div><div class="value" style="color:var(--red)">${fmt(v.stop)}</div></div>
      <div class="hero-chip"><div class="label">Target</div><div class="value" style="color:var(--green)">${fmt(v.target)}</div></div>
    </div>` : "";
  const risks = (v.risks || []).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
  el.innerHTML = `
    <div class="hero-verdict-top">
      <div class="hero-action"><span>${ACTION_META[v.action] || "■"}</span><span>${escapeHtml(v.action)}</span></div>
      <div class="hero-conv">conviction <b>${v.conviction_pct}%</b>
        <span class="faint">(${escapeHtml(v.conviction_label)})</span>${dq}</div>
    </div>
    <div class="hero-gauge"><div class="hero-gauge-fill ${cls}" style="width:${v.conviction_pct}%"></div></div>
    <div class="hero-caveat">⚠ ${escapeHtml(v.caveat)}</div>
    ${plan}
    <div class="hero-reason">${escapeHtml(v.summary || "")}</div>
    ${risks ? `<details class="hero-risks" open><summary>${(v.risks||[]).length} risk(s) to know about</summary><ul>${risks}</ul></details>` : ""}
    <div class="hero-footer">model: ${escapeHtml(String(model))}${cached ? " (cached)" : ""}
      · ${escapeHtml(v.disclaimer)}</div>`;
}

// ---- market pulse (Phase E2 data, Phase G5 compact rows) -------------------
function renderMarketPulse(el, mc) {
  const d = mc.data || {}, avail = mc.availability || {};
  const rows = [];

  if (d.fear_greed) {
    const fg = d.fear_greed;
    const cls = fg.value >= 55 ? "up" : fg.value <= 45 ? "down" : "";
    rows.push(pulseRow("Fear &amp; Greed", `<span class="${cls}">${fg.value}/100</span>`, escapeHtml(fg.classification)));
  } else {
    rows.push(pulseRow("Fear &amp; Greed", '<span class="faint">n/a</span>', avail.fear_greed || "unavailable"));
  }

  if (d.global_market) {
    const g = d.global_market, chg = g.market_cap_change_24h_pct;
    rows.push(pulseRow("BTC Dominance", `${g.btc_dominance_pct.toFixed(1)}%`,
      `<span class="${chg >= 0 ? "up" : "down"}">mcap ${chg >= 0 ? "▲" : "▼"} ${Math.abs(chg).toFixed(2)}%</span>`));
  } else {
    rows.push(pulseRow("BTC Dominance", '<span class="faint">n/a</span>', avail.global_market || "unavailable"));
  }

  if (d.derivatives) {
    const fr = d.derivatives.funding_rate_pct;
    const mood = fr > 0.02 ? "crowded long" : fr < -0.02 ? "crowded short" : "balanced";
    rows.push(pulseRow("Funding rate",
      `<span class="${fr >= 0 ? "up" : "down"}">${fr >= 0 ? "+" : ""}${fr.toFixed(4)}%</span>`, mood));
  } else {
    rows.push(pulseRow("Funding rate", '<span class="faint">n/a</span>',
      "no futures market (normal for small coins)"));
  }

  el.innerHTML = rows.join("");
}

function pulseRow(label, valueHtml, subHtml) {
  return `<div class="pulse-row"><div><div class="label">${label}</div><div class="sub">${subHtml}</div></div>
    <div class="value">${valueHtml}</div></div>`;
}

// ---- compact levels & signals (Phase G5 — kills the repeated-paragraph bug) --
// Support/resistance is already capped server-side to the top 3 most
// relevant levels (quant_engine/structure/story.py::chart_guide) — this just
// renders whatever it's given, showing only name/price/status per level
// (no touch count, no marketing clause) per the compact-card request.
function renderGuide(el, guide, legend) {
  if (!guide || !guide.length) {
    el.innerHTML = '<div class="faint">no levels found.</div>';
    return;
  }
  const levels = guide.filter((g) => g.kind === "support" || g.kind === "resistance");
  const other = guide.filter((g) => g.kind !== "support" && g.kind !== "resistance");

  const levelRow = (g) => `
    <li class="level-row ${g.scope === "macro" ? "macro" : ""}">
      <span class="swatch ${g.scope === "macro" ? "thick" : ""}" style="background:${g.color}"></span>
      <span class="lbl" title="${escapeAttr(g.text)}">${escapeHtml(g.title)}</span>
      ${g.status ? `<span class="status-pill">${escapeHtml(g.status)}</span>` : ""}
    </li>`;

  const otherRow = (g) => `
    <li class="level-row">
      <span class="swatch" style="background:${g.color}"></span>
      <span class="lbl" title="${escapeAttr(g.text)}">${escapeHtml(g.title)}</span>
      <span class="short">${escapeHtml(g.short || "")}</span>
      ${g.status ? `<span class="status-pill">${escapeHtml(g.status)}</span>` : ""}
    </li>`;

  const group = (title, items, rowFn) => items.length
    ? `<div class="level-group"><div class="level-group-title">${title}</div>
        <ul class="level-rows">${items.map(rowFn).join("")}</ul></div>` : "";

  el.innerHTML =
    (legend ? `<div class="legend-line">${escapeHtml(legend)}</div>` : "") +
    group("Key levels", levels, levelRow) +
    group("Trend &amp; momentum", other, otherRow);
}

// ---- news -------------------------------------------------------------------
function renderNews(el, d) {
  const items = d.news || [];
  if (!items.length) {
    el.innerHTML = '<div class="faint">no recent news found — ' +
      'run <code>python scripts/ingest_news.py</code> and check again.</div>';
    return;
  }
  const lis = items.map((n) => {
    const sent = (n.sentiment || "neutral").toLowerCase();
    const domain = n.url ? new URL(n.url).hostname.replace("www.", "") : "";
    const head = n.url
      ? `<a href="${escapeAttr(n.url)}" target="_blank" rel="noopener">${escapeHtml(n.headline)}</a>`
      : escapeHtml(n.headline);
    const meta = [domain, n.published].filter(Boolean).join(" · ");
    const impact = n.impact
      ? `<div class="news-impact">${escapeHtml(n.impact)}</div>` : "";
    return `<li class="${sent}">
      <div class="news-head">${head}</div>
      <div class="news-meta">${escapeHtml(meta)}</div>
      ${impact}
    </li>`;
  });
  const src = d.model ? `<div class="faint" style="margin-top:10px">source: ${escapeHtml(d.model)}` +
    (d.cached ? " (cached)" : "") + "</div>" : "";
  el.innerHTML = `<ul class="news-compact">${lis.join("")}</ul>${src}`;
}

// ---- coin search autocomplete (Phase G3) -----------------------------------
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
      `<div class="opt" data-symbol="${escapeAttr(s.base)}"><b>${escapeHtml(s.base)}</b><span>${escapeHtml(s.symbol)}</span></div>`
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

function fmt(x) {
  return x == null ? "—" : Number(x).toLocaleString(undefined, { maximumFractionDigits: 2 });
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function escapeAttr(s) { return escapeHtml(s); }
