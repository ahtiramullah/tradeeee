/* Shared live chart (Phase D) — lightweight-charts + Binance WebSocket.
 *
 * createLiveChart(container, { symbol, timeframe, liveDot, onTick, onData })
 * renders our candles + volume + S/R zone price-lines + EMAs from /api/chart,
 * then streams live candle updates straight from Binance's public WebSocket.
 * The server sends deep history (config research.chart_candles) — the view
 * opens on the recent window and the user can scroll/zoom back TradingView-
 * style. On a closed candle it quietly refetches so zones/EMAs stay current.
 */
"use strict";

const EMA_COLORS = { ema_20: "#e3b341", ema_50: "#58a6ff", ema_200: "#bc8cff" };
const VISIBLE_BARS = 130;   // initial window; full history reachable by scroll

function createLiveChart(container, opts) {
  const chart = LightweightCharts.createChart(container, {
    layout: { background: { color: "#161b22" }, textColor: "#8b949e" },
    grid: { vertLines: { color: "#21262d" }, horzLines: { color: "#21262d" } },
    timeScale: { timeVisible: true, secondsVisible: false, rightOffset: 4 },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    watermark: {
      visible: true, text: opts.symbol, fontSize: 44,
      color: "rgba(139,148,158,0.12)", horzAlign: "center", vertAlign: "center",
    },
  });
  const candles = chart.addCandlestickSeries({
    upColor: "#3fb950", downColor: "#f85149",
    wickUpColor: "#3fb950", wickDownColor: "#f85149", borderVisible: false,
  });
  const volume = chart.addHistogramSeries({
    priceFormat: { type: "volume" }, priceScaleId: "vol",
    lastValueVisible: false, priceLineVisible: false,
  });
  chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.78, bottom: 0 } });
  candles.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: 0.24 } });

  const emaSeries = {};
  let priceLines = [];
  let trendSeries = [];
  let ws = null;
  let closedByUs = false;
  let lastCandle = null;
  let state = { symbol: opts.symbol, timeframe: opts.timeframe };

  new ResizeObserver(() => chart.applyOptions({
    width: container.clientWidth, height: container.clientHeight,
  })).observe(container);

  function setLive(on) {
    if (opts.liveDot) opts.liveDot.classList.toggle("on", on);
  }

  function drawZones(zones) {
    for (const l of priceLines) candles.removePriceLine(l);
    priceLines = [];
    // Sort so major (all-time) lines draw last / on top of recent lines.
    const ordered = [...zones].sort((a, b) => (a.scope === "macro" ? 1 : 0) - (b.scope === "macro" ? 1 : 0));
    for (const z of ordered) {
      const broken = (z.status || "").startsWith("BROKEN");
      const isMacro = z.scope === "macro";
      priceLines.push(candles.createPriceLine({
        price: z.center,
        lineWidth: isMacro ? 3 : (broken ? 1 : 2),
        lineStyle: isMacro
          ? LightweightCharts.LineStyle.Solid
          : (broken ? LightweightCharts.LineStyle.Dotted : LightweightCharts.LineStyle.Dashed),
        color: z.kind === "support" ? "#3fb950" : "#f85149",
        title: (isMacro ? "ALL-TIME " : "") + (z.kind === "support" ? "S " : "R ") + z.touches + "x",
      }));
    }
  }

  function drawTrendlines(trendlines) {
    for (const s of trendSeries) chart.removeSeries(s);
    trendSeries = [];
    for (const t of (trendlines || [])) {
      const series = chart.addLineSeries({
        color: t.color, lineWidth: 2,
        lineStyle: t.dashed ? LightweightCharts.LineStyle.Dashed
                            : LightweightCharts.LineStyle.Solid,
        priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      series.setData(t.points);
      trendSeries.push(series);
    }
  }

  async function fetchData(resetView) {
    const r = await fetch(`/api/chart?symbol=${encodeURIComponent(state.symbol)}` +
                          `&timeframe=${encodeURIComponent(state.timeframe)}`);
    if (!r.ok) throw new Error((await r.json()).error || r.statusText);
    const d = await r.json();
    candles.setData(d.candles);
    volume.setData(d.volume || []);
    lastCandle = d.candles[d.candles.length - 1] || null;
    for (const key of Object.keys(EMA_COLORS)) {
      if (!d.ema[key]) continue;
      if (!emaSeries[key]) {
        emaSeries[key] = chart.addLineSeries({
          color: EMA_COLORS[key], lineWidth: 1,
          priceLineVisible: false, lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
      }
      emaSeries[key].setData(d.ema[key]);
    }
    drawZones(d.zones);
    drawTrendlines(d.trendlines);
    if (resetView) {
      chart.applyOptions({ watermark: { text: state.symbol } });
      const n = d.candles.length;
      chart.timeScale().setVisibleLogicalRange({
        from: Math.max(0, n - VISIBLE_BARS), to: n + 4,
      });
    }
    if (opts.onData) opts.onData(d);
    return d;
  }

  function connectWS() {
    if (ws) { closedByUs = true; ws.close(); }
    closedByUs = false;
    const stream = `${state.symbol.toLowerCase()}@kline_${state.timeframe}`;
    ws = new WebSocket(`wss://stream.binance.com:9443/ws/${stream}`);
    const mySocket = ws;
    ws.onopen = () => setLive(true);
    ws.onmessage = (ev) => {
      const k = JSON.parse(ev.data).k;
      if (!k) return;
      const bar = {
        time: Math.floor(k.t / 1000),
        open: +k.o, high: +k.h, low: +k.l, close: +k.c,
      };
      // Never update() with a bar older than the last known one.
      if (lastCandle && bar.time < lastCandle.time) return;
      candles.update(bar);
      volume.update({
        time: bar.time, value: +k.v,
        color: bar.close >= bar.open ? "rgba(63,185,80,0.45)" : "rgba(248,81,73,0.45)",
      });
      lastCandle = bar;
      if (opts.onTick) opts.onTick(bar.close);
      if (k.x) fetchData(false).catch(() => {});  // candle closed -> refresh levels
    };
    ws.onclose = () => {
      setLive(false);
      if (!closedByUs && ws === mySocket) setTimeout(() => {
        if (ws === mySocket) connectWS();          // reconnect unless superseded
      }, 3000);
    };
    ws.onerror = () => mySocket.close();
  }

  async function switchTo(symbol, timeframe) {
    state = { symbol: symbol.toUpperCase(), timeframe };
    const d = await fetchData(true);
    connectWS();
    return d;
  }

  return { switchTo, get state() { return state; } };
}

/* Wire a .tf-switch button group to a live chart. */
function bindTimeframeSwitch(el, liveChart, onSwitched) {
  el.querySelectorAll("button[data-tf]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      el.querySelectorAll("button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const d = await liveChart.switchTo(liveChart.state.symbol, btn.dataset.tf);
      if (onSwitched) onSwitched(btn.dataset.tf, d);
    });
  });
}
