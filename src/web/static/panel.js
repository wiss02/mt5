"use strict";

const byId = (id) => document.getElementById(id);
const text = (id, content) => { const el = byId(id); if (el) el.textContent = content; };
const dash = "—";
const sections = {
  resumen: ["Centro de Mando", "Gráfico Pro, Entrada al 2%, Posiciones 1:2 y Debate Multi-Agente en una sola pantalla."],
  chat: ["Sala de Mando IA", "Diálogo directo con Antigravity (Perfiles Multi-Modelo + 6 Skills + MCP) y la red de agentes."],
  mercados: ["Gráfico y Mercados", "Gráfico institucional con abanico de EMAs y niveles proyectados."],
  riesgo: ["Gestor de Entrada (2%)", "Análisis estructural Precio A → Precio B, SL protegido y Candado 1:2."],
  posiciones: ["Posiciones y Candado 1:2", "Supervisión de operaciones vivas con cierre rápido y trailing M5/ATR."],
  agentes: ["Motor Cuantitativo y Macro", "Radar DXY/Bonos/VIX/Noticias y Escáner Multi-Factor en vivo (0 tokens)."],
  inteligencia: ["Mapa de Calor e IA", "Perfiles multi-modelo con respaldo Anthropic, mapa de calor Nasdaq/Liquidez y memoria QuantCoach."],
  calendario: ["Calendario PnL", "Rentabilidad diaria y semanal en % y USD con detalle de operaciones por fecha."],
  configuracion: ["Configuración del Sistema", "Estado de terminales DEMO y REAL y motores activos."],
};

let page = "resumen";
let snapshot = null;
let lastAgentsData = null;
let lastMacroData = null;
let lastPreviewPlan = null;
let currentDebatePassPlan = null;
let selectedDebateSymbol = null;
let lastAiProfileData = null;
let lastHeatmapData = null;
let lastLearningData = null;
let lastIntelligenceFetchAt = 0;
let intelligencePending = false;
const INTELLIGENCE_THROTTLE_MS = 20000;
let calYear = new Date().getFullYear();
let calMonth = new Date().getMonth() + 1;
let calScope = "nexus";
let lastCalendarData = null;
let selectedCalendarDate = null;
let lastCalendarFetchAt = 0;
let period = "M15";
let watch = null;
let focus = null;
let request = null;
let changingTerminal = false;
let catalog = [];
let watchDraft = new Set();
let plotlyLoading = null;
let chartVersion = 0;
const SPREAD_RADAR_PAGE_SIZE = 25;
const radarSpreadFormat = new Intl.NumberFormat("es-BO", {maximumSignificantDigits: 5});
let spreadRadarData = null;
let spreadRadarLimit = SPREAD_RADAR_PAGE_SIZE;
let spreadRadarRequest = null;
let spreadStructureRequest = null;
let spreadRadarAwaitingSnapshot = false;
const spreadStructureResults = new Map();
const spreadStructureCells = new Map();

const dateFormat = new Intl.DateTimeFormat("es-BO", {
  weekday: "short", day: "numeric", month: "short", timeZone: "America/La_Paz",
});
const currencyNumber = new Intl.NumberFormat("es-BO", {
  minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const chartDate = new Intl.DateTimeFormat("es-BO", {day: "numeric", month: "short", timeZone: "UTC"});
const chartTime = new Intl.DateTimeFormat("es-BO", {hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "UTC"});

function money(value, currency = "") {
  return Number.isFinite(value) ? [currencyNumber.format(value), currency].filter(Boolean).join(" ") : dash;
}

function price(value, digits) {
  return Number.isFinite(value) ? value.toFixed(Number.isInteger(digits) ? Math.min(12, Math.max(0, digits)) : 5) : dash;
}

function age(seconds) {
  if (!Number.isFinite(seconds)) return "Hora no verificada";
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`;
  return `${Math.floor(seconds / 86400)} d`;
}

async function api(path, options) {
  const response = await fetch(path, {cache: "no-store", ...options});
  const data = await response.json();
  if (!response.ok) throw new Error(data.message || data.error || "No se pudo completar la consulta.");
  return data;
}

function notice(message, tone = "warning") {
  const element = byId("panel-notice");
  if (!element) return;
  element.textContent = message;
  element.className = `alert alert-${tone} py-2 px-3 mb-3`;
  element.hidden = !message;
}

function symbolName(symbol) {
  const s = (symbol || "").toUpperCase();
  if (s.startsWith("XAU")) return "Oro · USD";
  if (s.startsWith("NAS") || s.startsWith("USTEC") || s.startsWith("US100")) return "Nasdaq 100";
  if (s.includes("OIL") || s.startsWith("XTI") || s.startsWith("WTI")) return "Petróleo (Solo Venta)";
  const names = {
    XAGUSD: "Plata · USD", EURUSD: "Euro · USD",
    GBPUSD: "Libra · USD", USDJPY: "Dólar · Yen", BTCUSD: "Bitcoin · USD",
  };
  return names[s.slice(0, 6)] || "MT5";
}

function canonicalBaseSymbol(symbol) {
  const s = (symbol || "").toUpperCase();
  if (s.startsWith("XAU") || s.includes("GOLD")) return "XAUUSD";
  if (s.startsWith("NAS") || s.startsWith("USTEC") || s.startsWith("US100") || s.startsWith("NDX")) return "NAS100";
  if (s.includes("OIL") || s.startsWith("XTI") || s.startsWith("WTI") || s.startsWith("USO")) return "USOIL";
  if (s.startsWith("EURUSD")) return "EURUSD";
  if (s.startsWith("GBPUSD")) return "GBPUSD";
  if (s.startsWith("USDJPY")) return "USDJPY";
  if (s.startsWith("BTC")) return "BTCUSD";
  return symbol;
}

function setTradeSymbolSelect(symbol) {
  const sel = byId("trade-symbol");
  if (!sel || !symbol) return;
  const base = canonicalBaseSymbol(symbol);
  let opt = [...sel.options].find((o) => o.value === symbol || o.value === base);
  if (!opt) {
    opt = document.createElement("option");
    opt.value = symbol;
    opt.textContent = `${symbol} — ${symbolName(symbol)}`;
    sel.append(opt);
  }
  sel.value = opt.value;
  document.querySelectorAll(".quick-sym-btn").forEach((btn) => {
    btn.classList.toggle("active", base === btn.dataset.sym.toUpperCase());
  });
}

function renderRoute(withFocus = false) {
  const key = window.location.hash.slice(1);
  page = Object.hasOwn(sections, key) ? key : "resumen";
  text("page-title", sections[page][0]);
  text("page-description", sections[page][1]);
  document.querySelectorAll("[data-pages]").forEach((section) => {
    section.hidden = !section.dataset.pages.split(" ").includes(page);
  });
  const chartCol = byId("chart-col");
  const riskCol = byId("risk-col");
  if (chartCol && riskCol) {
    chartCol.className = page === "mercados" ? "col-12" : "col-12 col-xl-7";
    riskCol.className = page === "riesgo" ? "col-12" : "col-12 col-xl-5";
  }
  document.querySelectorAll(".top-pill-nav a").forEach((link) => {
    const active = link.hash === `#${page}`;
    link.className = active ? "btn btn-sm btn-terminal nav-pill-link active" : "btn btn-sm btn-outline-secondary nav-pill-link";
  });
  if (withFocus && key !== "workspace") {
    byId("workspace")?.focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
  renderChart();
  if (page === "calendario") fetchPnlCalendar(true);
  refresh(true);
}

function drawAccount(data) {
  const account = data?.account || {};
  const connected = data?.connected === true;
  const positionCount = data?.positions?.length;
  text("balance", money(account.balance, account.currency));
  text("equity", money(account.equity, account.currency));
  text("floating-profit", money(account.floating_profit, account.currency));
  byId("floating-profit")?.classList.toggle("gain", account.floating_profit > 0);
  byId("floating-profit")?.classList.toggle("loss", account.floating_profit < 0);
  text("free-margin", money(account.free_margin, account.currency));
  text("position-count", Number.isInteger(positionCount) ? `${positionCount} posiciones activas` : "Posiciones abiertas");
  text("sidebar-server", account.server ? `${account.server} · 1:${account.leverage || dash}` : "MT5 Neural Desk · Candado 1:2");
  text("settings-server", account.server || dash);
  text("settings-account", data?.account_kind || dash);
  text("settings-leverage", account.leverage ? `1:${account.leverage}` : dash);

  const pill = byId("connection-state");
  if (pill) {
    pill.dataset.state = connected ? "online" : "offline";
    pill.dataset.kind = data?.account_kind || "";
  }
  text("connection-label", connected ? `MT5 ${data.account_kind}` : "Sin conexión MT5");
  text("terminal-button-label", connected ? `Cambiar (${data.account_kind})` : "Conectar MT5");
  if (byId("edit-watch")) byId("edit-watch").disabled = !connected;
  if (byId("disconnect")) byId("disconnect").disabled = !connected || changingTerminal;
  document.querySelectorAll("[data-period]").forEach((button) => { button.disabled = !connected; });
}

function smallEmpty(icon, label) {
  const empty = document.createElement("div");
  empty.className = "small-empty";
  const mark = document.createElement("i");
  mark.className = `bi ${icon}`;
  mark.setAttribute("aria-hidden", "true");
  const caption = document.createElement("p");
  caption.textContent = label;
  empty.append(mark, caption);
  return empty;
}

function drawWatch(data) {
  const quotes = data?.quotes ?? [];
  const tape = byId("ticker-tape");
  const list = byId("watch-list");

  if (tape) {
    if (!quotes.length) {
      const span = document.createElement("span");
      span.className = "small text-muted";
      span.textContent = data?.connected
        ? "Pulsa (+) en el gráfico para añadir instrumentos a la cinta en vivo."
        : "Conecta MetaTrader 5 para transmitir cotizaciones en tiempo real…";
      tape.replaceChildren(span);
    } else {
      tape.replaceChildren(...quotes.map((tick) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "ticker-chip";
        chip.setAttribute("aria-pressed", String(tick.symbol === focus));
        const dot = document.createElement("span");
        dot.className = `tick-dot ${tick.unavailable ? "" : tick.freshness === "Reciente" ? "fresh" : "stale"}`;
        const sym = document.createElement("strong");
        const shortLabel = canonicalBaseSymbol(tick.symbol);
        sym.textContent = shortLabel !== tick.symbol ? `${shortLabel} (${tick.symbol})` : tick.symbol;
        const val = document.createElement("span");
        val.className = "t-price";
        val.textContent = tick.unavailable ? "Sin tick" : price(tick.bid, tick.digits);
        const sp = document.createElement("span");
        sp.className = "t-spread";
        sp.textContent = tick.unavailable ? "—" : `${tick.spread_pips ?? 0}p`;
        chip.append(dot, sym, val, sp);
        chip.addEventListener("click", () => {
          focus = tick.symbol;
          setTradeSymbolSelect(tick.symbol);
          previewEntryAnalysis();
          refresh(true);
        });
        return chip;
      }));
    }
  }

  if (list) {
    if (!quotes.length) {
      list.replaceChildren(smallEmpty("bi-binoculars", "Sin instrumentos en seguimiento."));
    } else {
      list.replaceChildren(...quotes.map((tick) => {
        const row = document.createElement("button");
        row.type = "button";
        row.className = "watch-row";
        row.setAttribute("aria-pressed", String(tick.symbol === focus));
        const left = document.createElement("span");
        const st = document.createElement("strong");
        st.textContent = `${tick.symbol} · ${symbolName(tick.symbol)}`;
        left.append(st);
        const right = document.createElement("strong");
        right.textContent = tick.unavailable ? "Sin cotización" : `Bid ${price(tick.bid, tick.digits)} / Ask ${price(tick.ask, tick.digits)}`;
        row.append(left, right);
        row.addEventListener("click", () => {
          focus = tick.symbol;
          setTradeSymbolSelect(tick.symbol);
          refresh(true);
        });
        return row;
      }));
    }
  }

  const tick = quotes.find((entry) => entry.symbol === focus);
  text("watch-detail", tick && !tick.unavailable
    ? `· Bid ${price(tick.bid, tick.digits)} / Ask ${price(tick.ask, tick.digits)} (Spread ${tick.spread_pips ?? 0} pips)`
    : "");
}

function tableRows(id, rows) {
  const body = byId(id);
  if (!body) return;
  body.replaceChildren(...rows.map((values) => {
    const row = document.createElement("tr");
    values.forEach((value, index) => {
      const cell = document.createElement(index === 0 ? "th" : "td");
      if (index === 0) cell.scope = "row";
      if (value instanceof Node) {
        cell.append(value);
      } else {
        cell.textContent = value ?? dash;
      }
      row.append(cell);
    });
    return row;
  }));
}

function radarAccountKey(data) {
  if (!data?.connected) return null;
  return JSON.stringify([
    data.terminal_mode, data.account_kind, data.account?.server,
    data.account_context ?? data.account?.login,
  ]);
}

function canQuerySpreadRadar() {
  return Boolean(snapshot?.connected && !changingTerminal && !spreadRadarAwaitingSnapshot);
}

function resetSpreadRadar() {
  spreadRadarRequest?.abort();
  spreadRadarRequest = null;
  spreadStructureRequest?.abort();
  spreadStructureRequest = null;
  spreadRadarData = null;
  spreadRadarLimit = SPREAD_RADAR_PAGE_SIZE;
  spreadStructureResults.clear();
  byId("spread-radar-filter").value = "";
  byId("spread-radar-max").value = "";
  byId("spread-radar-refresh").disabled = !canQuerySpreadRadar();
  byId("spread-radar-progress").hidden = true;
  text("spread-radar-progress", "");
  text("spread-radar-status", canQuerySpreadRadar()
    ? "Pulsa Comparar spreads para consultar el catálogo."
    : "Conecta MetaTrader 5 para consultar el catálogo.");
  renderSpreadRadar();
}

function filteredSpreadRows() {
  const ceiling = byId("spread-radar-max");
  if (!spreadRadarData || !ceiling.validity.valid) return [];
  const limit = ceiling.value === "" ? Infinity : ceiling.valueAsNumber;
  const filter = byId("spread-radar-filter").value.trim().toLowerCase();
  return spreadRadarData.rows.filter((row) => row.spread_bps <= limit && row.symbol.toLowerCase().includes(filter));
}

function drawSpreadStructure(symbol) {
  const cells = spreadStructureCells.get(symbol);
  if (!cells) return;
  const result = spreadStructureResults.get(symbol);
  cells.state.textContent = result?.text ?? "Pendiente";
  cells.atr.textContent = Number.isFinite(result?.atr) ? `${money(result.atr)} %` : dash;
}

function updateSpreadControls(count = filteredSpreadRows().length) {
  byId("spread-radar-batch").disabled = !count || !canQuerySpreadRadar() || Boolean(spreadStructureRequest);
  byId("spread-radar-cancel").hidden = !spreadStructureRequest;
}

function renderSpreadRadar() {
  byId("spread-radar-results").hidden = !spreadRadarData;
  spreadStructureCells.clear();
  const matches = filteredSpreadRows();
  const visible = matches.slice(0, spreadRadarLimit);
  tableRows("spread-radar-rows", visible.map((row) => {
    const state = document.createElement("span");
    const atr = document.createElement("span");
    spreadStructureCells.set(row.symbol, {state, atr});
    drawSpreadStructure(row.symbol);
    const analyze = document.createElement("button");
    analyze.className = "btn btn-outline-secondary btn-sm";
    analyze.type = "button";
    analyze.textContent = "Analizar estructura";
    analyze.setAttribute("aria-label", `Analizar estructura de ${row.symbol}`);
    analyze.addEventListener("click", () => loadSpreadStructures([row.symbol]));
    return [row.symbol, row.bid, row.ask, radarSpreadFormat.format(row.spread_bps), atr, state, analyze];
  }));
  text("spread-radar-count", matches.length
    ? `Mostrando ${visible.length} de ${matches.length} símbolos.`
    : byId("spread-radar-max").validity.valid ? "No hay símbolos que mostrar." : "Introduce un spread máximo no negativo.");
  byId("spread-radar-more").hidden = visible.length >= matches.length;
  updateSpreadControls(matches.length);
}

function radarResponseMatchesAccount(data, account) {
  return canQuerySpreadRadar() && account === radarAccountKey(snapshot)
    && (data.account_context == null || snapshot.account_context == null
      || data.account_context === snapshot.account_context);
}

async function loadSpreadRadar() {
  if (!canQuerySpreadRadar() || spreadRadarRequest) return;
  resetSpreadRadar();
  const active = new AbortController();
  const account = radarAccountKey(snapshot);
  spreadRadarRequest = active;
  byId("spread-radar-refresh").disabled = true;
  text("spread-radar-status", "Consultando el catálogo de MT5…");
  try {
    const data = await api("/api/spread-radar", {signal: active.signal});
    if (active.signal.aborted) return;
    if (!radarResponseMatchesAccount(data, account)) {
      text("spread-radar-status", "La cuenta de MT5 cambió. Actualiza la comparación.");
      return;
    }
    if (!data.connected) {
      text("spread-radar-status", "MT5 se desconectó durante la consulta.");
      return;
    }
    const {untradable, invalid_quote, stale} = data.excluded;
    const capture = new Date(data.captured_at);
    const captured = data.captured_at && Number.isFinite(capture.getTime())
      ? ` Captura ${capture.toLocaleString("es-BO", {timeZone: "America/La_Paz"})} (Bolivia).`
      : "";
    text("spread-radar-status", `${data.rows.length} de ${data.total} símbolos comparados. Excluidos: ${untradable} no negociables, ${invalid_quote} con cotización inválida y ${stale} con cotización desactualizada.${captured}`);
    spreadRadarData = data;
    renderSpreadRadar();
  } catch (error) {
    if (!active.signal.aborted) text("spread-radar-status", error.message);
  } finally {
    if (spreadRadarRequest === active) {
      spreadRadarRequest = null;
      byId("spread-radar-refresh").disabled = !canQuerySpreadRadar();
    }
  }
}

async function loadSpreadStructures(symbols) {
  if (!canQuerySpreadRadar() || !spreadRadarData || !symbols.length) return;
  spreadStructureRequest?.abort();
  const active = new AbortController();
  const account = radarAccountKey(snapshot);
  spreadStructureRequest = active;
  const progress = byId("spread-radar-progress");
  progress.hidden = false;
  updateSpreadControls();
  let completed = 0;
  let errors = 0;
  try {
    for (const symbol of symbols) {
      progress.textContent = `${completed} de ${symbols.length} consultas completadas · Analizando ${symbol}…`;
      let data;
      try {
        data = await api(`/api/structure?${new URLSearchParams({symbol})}`, {signal: active.signal});
      } catch (error) {
        data = {error: error.message};
      }
      if (active.signal.aborted) break;
      if (!radarResponseMatchesAccount(data, account)) {
        resetSpreadRadar();
        text("spread-radar-status", "La cuenta de MT5 cambió. Actualiza la comparación.");
        return;
      }
      const {structure, error} = data;
      const states = {SIN_CAMBIO: "Sin cambio", RUPTURA: "Ruptura", CONFIRMADO: "Confirmado", SIN_DATOS: "Sin datos"};
      const directions = {BULLISH: "Alcista", BEARISH: "Bajista", NEUTRAL: "Neutral"};
      const description = error ? `Error: ${error}` : [
        states[structure?.state] || "Sin datos",
        directions[structure?.direction],
        Number.isFinite(structure?.level) ? `Nivel ${structure.level}` : null,
        structure?.summary,
      ].filter(Boolean).join(" · ");
      spreadStructureResults.set(symbol, {text: description, atr: data.spread_atr_pct});
      drawSpreadStructure(symbol);
      completed += 1;
      if (error) errors += 1;
    }
  } finally {
    if (spreadStructureRequest === active) {
      spreadStructureRequest = null;
      const outcome = active.signal.aborted ? "Análisis cancelado" : "Análisis finalizado";
      progress.textContent = `${outcome} · ${completed} de ${symbols.length} consultas completadas · ${errors} con error.`;
      updateSpreadControls();
    }
  }
}

async function closePositionByTicket(ticket, closeAll = false) {
  try {
    const res = await api("/api/close_position", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(closeAll ? {all: true} : {ticket}),
    });
    notice(res.message, "info");
    refresh(true);
  } catch (error) {
    notice(error.message, "danger");
  }
}

function drawPositions(data) {
  const positions = data?.positions;
  const managed = data?.managed_positions || {};
  const hasRows = Boolean(positions?.length);
  byId("positions-empty").hidden = hasRows;
  byId("positions-empty").querySelector("p").textContent = data?.connected
    ? positions ? "No hay posiciones abiertas en este momento." : "MT5 no devolvió las posiciones."
    : "Conecta MT5 para supervisar tus operaciones activas.";
  byId("positions-total").hidden = !Array.isArray(positions);
  text("positions-total", positions ? `${positions.length} activas` : "");
  byId("positions-table").hidden = !hasRows;
  if (byId("close-all-btn")) byId("close-all-btn").hidden = !hasRows;
  byId("positions-warning").hidden = !positions?.some((position) => !position.sl);

  if (hasRows) {
    tableRows("position-rows", positions.map((position) => {
      const meta = managed[String(position.ticket)] || {};
      const dirBadge = document.createElement("span");
      const isBuy = String(position.type).includes("COMPRA") || position.type === "BUY";
      dirBadge.className = isBuy ? "badge text-bg-success" : "badge text-bg-danger";
      dirBadge.textContent = isBuy ? "📈 COMPRA" : "📉 VENTA";

      const statusBadge = document.createElement("span");
      const currentR = Number.isFinite(meta.current_rr) ? ` · Actual ${meta.current_rr > 0 ? "+" : ""}${meta.current_rr}R` : "";
      if (meta.protected_at_1_to_2) {
        statusBadge.className = "badge text-bg-warning";
        statusBadge.textContent = `🔒 Candado 1:2 aplicado${currentR}`;
      } else {
        statusBadge.className = "badge text-bg-secondary";
        statusBadge.textContent = `⏳ Candado 1:2 pendiente${currentR}`;
      }

      const pnlSpan = document.createElement("strong");
      pnlSpan.className = position.profit >= 0 ? "gain" : "loss";
      pnlSpan.textContent = `${position.profit >= 0 ? "+" : ""}${money(position.profit, data.account.currency)}`;

      const closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.className = "btn btn-outline-danger btn-sm py-0 px-2";
      closeBtn.textContent = "✕ Cerrar";
      closeBtn.addEventListener("click", () => closePositionByTicket(position.ticket, false));

      return [
        position.symbol, dirBadge, position.volume, position.price_open, position.current_price,
        position.sl || "Sin SL", position.tp || "Sin TP", statusBadge, pnlSpan, closeBtn,
      ];
    }));
  }

  const actions = data?.guardian_actions || [];
  const box = byId("guardian-actions-box");
  const list = byId("guardian-actions-list");
  if (box && list) {
    box.hidden = !actions.length;
    list.replaceChildren(...actions.slice(0, 4).map((item) => {
      const div = document.createElement("div");
      div.textContent = `[${item.timestamp}] ${item.message}`;
      return div;
    }));
  }
}

function loadPlotly() {
  if (!plotlyLoading) {
    plotlyLoading = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/assets/plotly.js";
      script.onload = () => resolve(window.Plotly);
      script.onerror = () => {
        script.remove();
        plotlyLoading = null;
        reject(new Error("No se pudo cargar el gráfico."));
      };
      document.head.append(script);
    });
  }
  return plotlyLoading;
}

async function renderChart() {
  const version = ++chartVersion;
  if (!["resumen", "mercados"].includes(page)) return;
  const chart = byId("candle-chart");
  const data = snapshot;
  const hasCandles = Boolean(data?.candles?.length);
  text("instrument-title", data?.focus ? `${data.focus} · ${symbolName(data.focus)}` : "Gráfico Institucional MT5");
  text("instrument-caption", data?.focus ? `Temporalidad ${data.period} · Abanico EMAs 9/21/50 y Niveles Estructurales` : "Velas + EMAs 9/21/50 + Niveles SL / 1:2 / TP");
  chart.hidden = !hasCandles;
  byId("chart-empty").hidden = hasCandles;
  byId("reset-chart").hidden = !hasCandles;
  byId("chart-connect").hidden = Boolean(data?.connected);
  if (!hasCandles) {
    text("chart-empty-title", !data?.connected ? "Conecta MetaTrader 5" : data.focus ? "Velas no disponibles" : "Selecciona un mercado");
    text("chart-empty-caption", !data?.connected ? "Elige tu cuenta DEMO o REAL para ver las velas y las EMAs en vivo."
      : data.focus ? "MT5 todavía no devolvió velas para este periodo." : "Pulsa (+) arriba a la derecha para añadir instrumentos.");
    return;
  }
  try {
    const plotly = await loadPlotly();
    if (version !== chartVersion) return;
    const theme = getComputedStyle(document.documentElement);
    const color = (token) => theme.getPropertyValue(token).trim();
    const candle = data.candles;
    const times = candle.map((bar) => bar.time);
    const closes = candle.map((bar) => bar.close);

    const calcEma = (arr, span) => {
      const k = 2 / (span + 1);
      const out = [];
      let prev = arr[0] ?? 0;
      for (let i = 0; i < arr.length; i++) {
        prev = i === 0 ? arr[i] : arr[i] * k + prev * (1 - k);
        out.push(prev);
      }
      return out;
    };

    const traces = [
      {
        type: "candlestick", name: data.focus,
        x: times, open: candle.map((bar) => bar.open),
        high: candle.map((bar) => bar.high), low: candle.map((bar) => bar.low), close: closes,
        increasing: {line: {color: "#10b981", width: 1.2}, fillcolor: "#10b981"},
        decreasing: {line: {color: "#f43f5e", width: 1.2}, fillcolor: "#f43f5e"},
      },
      {
        type: "scatter", mode: "lines", name: "EMA 9",
        x: times, y: calcEma(closes, 9), line: {color: "#3b82f6", width: 1.4},
      },
      {
        type: "scatter", mode: "lines", name: "EMA 21",
        x: times, y: calcEma(closes, 21), line: {color: "#f59e0b", width: 1.6},
      },
      {
        type: "scatter", mode: "lines", name: "EMA 50",
        x: times, y: calcEma(closes, 50), line: {color: "#8b5cf6", width: 1.8},
      },
    ];

    // Dibujar líneas horizontales de SL, Candado 1:2 y TP si el activo coincide con el análisis actual
    const shapes = [];
    if (lastPreviewPlan && lastPreviewPlan.symbol === data.focus && times.length > 1) {
      const addLevel = (yVal, lineColor, dashStyle) => {
        if (!Number.isFinite(Number(yVal))) return;
        shapes.push({
          type: "line", xref: "paper", x0: 0, x1: 1, yref: "y", y0: Number(yVal), y1: Number(yVal),
          line: {color: lineColor, width: 1.2, dash: dashStyle},
        });
      };
      addLevel(lastPreviewPlan.optimal_sl, "#f43f5e", "dot");
      addLevel(lastPreviewPlan.target_1_to_2, "#fbbf24", "dash");
      addLevel(lastPreviewPlan.optimal_tp, "#10b981", "dash");
    }

    const tickCount = Math.min(times.length, Math.max(2, Math.min(7, Math.floor(chart.clientWidth / 105))));
    const ticks = Array.from({length: tickCount}, (_, i) => times[Math.floor((i + 0.5) * times.length / tickCount)]);
    const labels = ticks.map((time) => {
      const utc = new Date(time.endsWith("Z") || time.includes("+") ? time : `${time}Z`);
      return data.period === "D1" ? chartDate.format(utc) : `${chartTime.format(utc)}<br>${chartDate.format(utc)}`;
    });

    await plotly.react(chart, traces, {
      uirevision: `${data.revision}-${data.focus}-${data.period}`,
      autosize: true, dragmode: "pan", hovermode: "x unified",
      showlegend: false,
      shapes,
      paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
      font: {family: "Inter, Segoe UI, sans-serif", size: 11, color: color("--muted")},
      margin: {l: 8, r: 8, t: 14, b: 34},
      xaxis: {
        type: "category", gridcolor: color("--grid"), rangeslider: {visible: false},
        tickmode: "array", tickvals: ticks, ticktext: labels,
      },
      yaxis: {gridcolor: color("--grid"), side: "right", automargin: true, tickformat: "~g", zeroline: false},
    }, {
      responsive: true, displaylogo: false, displayModeBar: true,
      modeBarButtons: [["zoomIn2d", "zoomOut2d"]],
    });
  } catch {
    if (version !== chartVersion) return;
    chart.hidden = true;
    byId("reset-chart").hidden = true;
    byId("chart-empty").hidden = false;
    text("chart-empty-title", "No se pudo cargar el gráfico");
    text("chart-empty-caption", "Pulsa el icono de actualizar arriba para reintentar.");
  }
}

function effectBadgeClass(effect) {
  if (effect === "BULLISH") return "badge text-bg-success";
  if (effect === "BEARISH") return "badge text-bg-danger";
  return "badge text-bg-secondary";
}

function effectLabel(effect) {
  if (effect === "BULLISH") return "IMPULSA ORO 📈";
  if (effect === "BEARISH") return "PRESIÓN BAJA 📉";
  return "NEUTRAL ➖";
}

function trendLabelEs(trend) {
  const t = String(trend || "").toUpperCase();
  if (t === "BULLISH") return "ALCISTA 📈";
  if (t === "BEARISH") return "BAJISTA 📉";
  if (t === "FLAT" || t === "NEUTRAL") return "LATERAL ➖";
  return trend || "LATERAL";
}

function signalLabelEs(sig) {
  const s = String(sig || "").toUpperCase();
  if (s === "BUY") return "📈 COMPRA";
  if (s === "SELL") return "📉 VENTA";
  if (s === "HOLD") return "⏳ ESPERANDO";
  return sig || "⏳ ESPERANDO";
}

function drawMacroRadar(macroSnap) {
  const snap = macroSnap || lastMacroData || lastAgentsData?.macro_snapshot;
  if (!snap) return;
  lastMacroData = snap;

  const dxy = snap.dxy || {};
  const us10y = snap.us10y || {};
  const vix = snap.vix || {};
  const news = snap.news || {};
  const score = Number.isFinite(snap.macro_score_for_gold) ? snap.macro_score_for_gold : 0;
  const bias = snap.macro_bias_for_gold || "NEUTRAL";

  text("macro-alignment-summary", snap.symbol_macro_alignment || "Correlaciones en vivo: DXY, Bonos US10Y, VIX y Noticias");
  text("macro-gold-bias-badge", `Sesgo Macro Oro: ${trendLabelEs(bias)} (${score >= 0 ? "+" : ""}${score}/100)`);

  const dxyVal = dxy.price ? `${Number(dxy.price).toFixed(2)} (${(dxy.change_pct ?? 0) >= 0 ? "+" : ""}${Number(dxy.change_pct ?? 0).toFixed(2)}%)` : dash;
  text("macro-dxy-value", dxyVal);
  if (byId("macro-dxy-effect")) {
    byId("macro-dxy-effect").className = effectBadgeClass(dxy.gold_effect);
    byId("macro-dxy-effect").textContent = effectLabel(dxy.gold_effect);
  }
  text("macro-dxy-note", `Tendencia DXY: ${trendLabelEs(dxy.trend)}`);

  const tnxVal = us10y.yield_pct ? `${Number(us10y.yield_pct).toFixed(3)}% (${(us10y.change_pct ?? 0) >= 0 ? "+" : ""}${Number(us10y.change_pct ?? 0).toFixed(2)}%)` : dash;
  text("macro-us10y-value", tnxVal);
  if (byId("macro-us10y-effect")) {
    byId("macro-us10y-effect").className = effectBadgeClass(us10y.gold_effect);
    byId("macro-us10y-effect").textContent = effectLabel(us10y.gold_effect);
  }
  text("macro-us10y-note", `Tendencia Bonos: ${trendLabelEs(us10y.trend)}`);

  const vixVal = vix.level ? `${Number(vix.level).toFixed(2)} (${(vix.change_pct ?? 0) >= 0 ? "+" : ""}${Number(vix.change_pct ?? 0).toFixed(1)}%)` : dash;
  text("macro-vix-value", vixVal);
  if (byId("macro-vix-effect")) {
    byId("macro-vix-effect").className = effectBadgeClass(vix.gold_effect);
    byId("macro-vix-effect").textContent = effectLabel(vix.gold_effect);
  }
  text("macro-vix-note", `Régimen: ${vix.regime === "FEAR_SAFE_HAVEN" ? "REFUGIO ACTIVO 🛡️" : vix.regime === "CALM" ? "CALMA" : "NORMAL"}`);

  const newsStatus = news.status || "CLEAR";
  const semBadge = byId("macro-news-semaphore");
  if (semBadge) {
    if (newsStatus === "HIGH_IMPACT_BLOCK") {
      semBadge.className = "badge text-bg-warning";
      semBadge.textContent = "ALTA VOLATILIDAD ⚡";
    } else if (newsStatus === "CAUTION") {
      semBadge.className = "badge text-bg-info";
      semBadge.textContent = "EVENTO PRÓXIMO";
    } else {
      semBadge.className = "badge text-bg-success";
      semBadge.textContent = "FLUJO LIMPIO";
    }
  }
  text("macro-news-headline", news.headline_summary || "Sin eventos críticos inmediatos");
  const events = Array.isArray(news.high_impact_events) ? news.high_impact_events : [];
  text("macro-news-note", events.length
    ? `${events[0].title} (${events[0].country}) · ${events[0].minutes_to_event} min`
    : "Calendario Económico & Oro en vivo");
}

function renderDebateForSymbol(symbol) {
  const card = byId("debate-card");
  const container = byId("debate-messages");
  if (!card || !container || !lastAgentsData) return;
  const markets = Array.isArray(lastAgentsData.scanned_markets) ? lastAgentsData.scanned_markets : [];
  const market = markets.find((m) => m.symbol === symbol) || markets[0];
  const debateObj = market?.debate || lastAgentsData?.debates?.[symbol];
  if (!debateObj || !Array.isArray(debateObj.debate)) {
    card.hidden = true;
    return;
  }
  selectedDebateSymbol = market.symbol;
  card.hidden = false;
  const brokerTag = market.broker_symbol && market.broker_symbol !== market.symbol ? ` (${market.broker_symbol})` : "";
  text("debate-title", `Debate en Directo: ${market.symbol}${brokerTag} · ${symbolName(market.symbol)}`);
  text("debate-subtitle", `Precio: ${market.current_price ?? dash} · H1: ${trendLabelEs(market.macro_trend)} · Score: ${market.score ?? 0}/100`);
  text("debate-verdict-badge", `${signalLabelEs(debateObj.verdict)} · ${debateObj.consensus_score ?? 0}%`);

  // Barra visual Bull vs Bear
  const bullW = Number(debateObj.bull_confidence ?? 50);
  const bearW = Number(debateObj.bear_confidence ?? 50);
  const totalW = Math.max(1, bullW + bearW);
  const bullPct = Math.round((bullW / totalW) * 100);
  const bearPct = 100 - bullPct;
  text("tug-bull-label", `Fuerza Compradora ${bullW}%`);
  text("tug-bear-label", `Fuerza Vendedora ${bearW}%`);
  if (byId("tug-bull-bar")) byId("tug-bull-bar").style.width = `${bullPct}%`;
  if (byId("tug-bear-bar")) byId("tug-bear-bar").style.width = `${bearPct}%`;

  container.replaceChildren(...debateObj.debate.map((msg) => {
    const item = document.createElement("div");
    item.className = "debate-msg-card";
    item.dataset.agent = msg.agent || "";
    const header = document.createElement("div");
    header.className = "d-flex flex-wrap justify-content-between align-items-center gap-1 mb-1";
    const author = document.createElement("strong");
    author.className = "small";
    author.textContent = `${msg.avatar || "🤖"} ${msg.agent} · ${msg.role}`;
    const timeSpan = document.createElement("small");
    timeSpan.className = "text-muted";
    timeSpan.textContent = msg.timestamp || "";
    header.append(author, timeSpan);
    const body = document.createElement("div");
    body.className = "small";
    body.textContent = msg.text;
    item.append(header, body);
    return item;
  }));

  const execPlan = debateObj.execution_plan || {};
  const entryPlan = market.entry_plan || debateObj.entry_plan || lastAgentsData?.entry_plans?.[market.symbol] || {};
  const chosenAction = execPlan.action || entryPlan.action || (["BUY", "SELL"].includes(debateObj.verdict) ? debateObj.verdict : "SELL");
  const entryPrice = execPlan.entry_price ?? entryPlan.entry_price ?? market.entry_price ?? market.current_price;
  const slPrice = execPlan.sl ?? entryPlan.optimal_sl ?? market.sl_price;
  const slPips = execPlan.sl_pips ?? entryPlan.sl_pips;
  const target1to2 = execPlan.target_1_to_2 ?? entryPlan.target_1_to_2;
  const lockedSl1to2 = execPlan.locked_sl_at_1_to_2 ?? entryPlan.locked_profit_sl_at_1_2;
  const tpPrice = execPlan.tp ?? entryPlan.optimal_tp ?? market.tp_price;
  const tpRatio = execPlan.rr || entryPlan.tp_ratio || "1:3.0";
  const lotSize = execPlan.risk_error ? null : (execPlan.lot_2pct ?? entryPlan.recommended_lot);
  const sized = Number.isFinite(lotSize) && lotSize > 0;

  currentDebatePassPlan = sized ? {
    symbol: market.symbol,
    action: chosenAction,
    entry_price: entryPrice,
    sl_price: slPrice,
    sl_pips: slPips,
    target_1_to_2: target1to2,
    locked_sl_at_1_to_2: lockedSl1to2,
    tp_price: tpPrice,
    lot_size: lotSize,
    tp_ratio: entryPlan.effective_tp_ratio,
  } : null;
  if (byId("debate-exec-mt5-btn")) byId("debate-exec-mt5-btn").disabled = !sized;

  text("debate-pass-subtitle", `${market.symbol} · Proyección ${signalLabelEs(chosenAction)}`);
  const passBadge = byId("debate-pass-badge");
  if (passBadge) {
    passBadge.className = chosenAction === "BUY" ? "badge text-bg-success" : "badge text-bg-danger";
    passBadge.textContent = sized ? `${signalLabelEs(chosenAction)} · máx. 2%` : "Riesgo pendiente";
  }
  text("pass-entry-price", entryPrice ?? dash);
  text("pass-sl-price", slPrice ? `${slPrice}${slPips ? ` (${slPips}p)` : ""}` : dash);
  text("pass-lock-1-2", target1to2 ? `${target1to2} → SL ${lockedSl1to2 ?? dash}` : dash);
  text("pass-tp-price", tpPrice ? `${tpPrice} (${tpRatio})` : dash);
  text("pass-lot-size", sized ? `${lotSize} lotes` : (execPlan.risk_error || "Sin lote validado"));
  if (byId("debate-pass-result")) byId("debate-pass-result").hidden = true;
}

async function executeDebatePassTrade() {
  if (!currentDebatePassPlan) return;
  const btn = byId("debate-exec-mt5-btn");
  const resBox = byId("debate-pass-result");
  if (!btn || !resBox) return;
  btn.disabled = true;
  resBox.hidden = false;
  resBox.className = "alert alert-info mt-2 mb-0 py-2 px-3 small";
  resBox.textContent = `Enviando ${signalLabelEs(currentDebatePassPlan.action)} en ${currentDebatePassPlan.symbol} al 2% a MetaTrader 5…`;
  try {
    const payload = {
      symbol: currentDebatePassPlan.symbol,
      action: currentDebatePassPlan.action,
      risk_pct: 2.0,
      tp_ratio: currentDebatePassPlan.tp_ratio,
    };
    if (currentDebatePassPlan.sl_price) payload.sl_price = Number(currentDebatePassPlan.sl_price);
    const res = await api("/api/manual_trade", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    resBox.className = "alert alert-success mt-2 mb-0 py-2 px-3 small";
    resBox.textContent = `✅ Orden #${res.ticket} abierta: ${res.volume} lotes en ${res.symbol} @ ${res.entry_price} | SL: ${res.sl} | Umbral Candado 1:2 (+2R): ${res.target_1_to_2} | TP: ${res.tp}.`;
    refresh(true);
  } catch (error) {
    resBox.className = "alert alert-danger mt-2 mb-0 py-2 px-3 small";
    resBox.textContent = `❌ ${error.message}`;
  } finally {
    btn.disabled = false;
  }
}

let lastChatMsgCount = 0;

async function fetchCommandChat(forceScroll = false) {
  const container = byId("command-chat-messages");
  if (!container) return;
  try {
    const data = await api("/api/command_chat");
    const msgs = Array.isArray(data.messages) ? data.messages : [];
    if (msgs.length === lastChatMsgCount && !forceScroll) return;
    lastChatMsgCount = msgs.length;

    container.replaceChildren(...msgs.map((m) => {
      const bubble = document.createElement("div");
      const isUser = m.type === "user" || m.sender === "Tú";
      const isDirector = m.type === "director" || m.sender === "Antigravity";
      const isExec = m.type === "execution";
      bubble.className = `chat-bubble ${isUser ? "chat-bubble-user" : isDirector ? "chat-bubble-director" : isExec ? "chat-bubble-execution" : "chat-bubble-agent"}`;

      const meta = document.createElement("div");
      meta.className = "chat-meta";
      const author = document.createElement("span");
      author.className = "chat-author";
      author.textContent = `${m.avatar || "💬"} ${m.sender} (${m.role || "Agente"})`;
      const timeSpan = document.createElement("span");
      timeSpan.className = "chat-time";
      timeSpan.textContent = m.timestamp || "";
      meta.append(author, timeSpan);

      const body = document.createElement("div");
      body.className = "chat-text";
      body.textContent = m.text || "";

      bubble.append(meta, body);

      if (m.plan && typeof m.plan === "object") {
        const planCard = document.createElement("div");
        planCard.className = "chat-plan-card";
        const p = m.plan;
        const grid = document.createElement("div");
        grid.className = "chat-plan-grid";
        const items = [
          ["Activo", p.symbol],
          ["Operación", p.action],
          ["Entrada", p.entry_price],
          ["SL Estructural", p.sl],
          ["Umbral Candado 1:2 (+2R)", p.target_1_to_2],
          ["Take Profit", p.tp],
          ["Lote (máx. 2%)", (p.lot ?? p.volume) ? `${p.lot ?? p.volume} lotes` : "Sin lote validado"],
        ];
        items.forEach(([lbl, val]) => {
          if (val !== undefined && val !== null) {
            const el = document.createElement("div");
            el.className = "chat-plan-item";
            el.innerHTML = `<span class="text-muted small">${lbl}:</span> <strong>${val}</strong>`;
            grid.append(el);
          }
        });
        planCard.append(grid);

        if (m.type === "director" && p.action && !p.ticket) {
          const execBtn = document.createElement("button");
          execBtn.type = "button";
          execBtn.className = "btn btn-execute-cta btn-sm mt-2 w-100 py-1";
          execBtn.innerHTML = `<i class="bi bi-lightning-fill"></i> Ejecutar ${p.action} en MT5 al 2%`;
          execBtn.addEventListener("click", () => sendCommandChat(`Antigravity, ejecuta la orden de ${p.action} en ${p.symbol} al 2%`));
          planCard.append(execBtn);
        }
        bubble.append(planCard);
      }

      return bubble;
    }));

    container.scrollTop = container.scrollHeight;
  } catch {
    // Polling resiliente
  }
}

async function sendCommandChat(textToSend) {
  const input = byId("command-chat-input");
  const sendBtn = byId("command-chat-send");
  const msg = (textToSend || input?.value || "").trim();
  if (!msg) return;

  if (input) input.value = "";
  if (sendBtn) {
    sendBtn.disabled = true;
    sendBtn.innerHTML = `<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Pensando…`;
  }
  notice("Consultando Antigravity CLI (agy.exe) con datos vivos de MT5…", "info");

  try {
    await api("/api/command_chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg }),
    });
    notice("");
    await fetchCommandChat(true);
    fetchBridgeStatus();
    refresh(true);
  } catch (err) {
    notice(`Error en sala de mando: ${err.message}`, "danger");
  } finally {
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.innerHTML = `<i class="bi bi-send-fill" aria-hidden="true"></i> Enviar`;
    }
    input?.focus();
  }
}

function openDebatePlanInRiskManager() {
  if (!currentDebatePassPlan) return;
  setTradeSymbolSelect(currentDebatePassPlan.symbol);
  if (byId("trade-action")) byId("trade-action").value = ["BUY", "SELL"].includes(currentDebatePassPlan.action) ? currentDebatePassPlan.action : "AUTO";
  previewEntryAnalysis();
  byId("risk-col")?.scrollIntoView({behavior: "smooth", block: "nearest"});
}

function drawAutoTradeButton(isAuto) {
  const autoBtn = byId("auto-trade-btn");
  const autoLbl = byId("auto-trade-label");
  if (!autoBtn || !autoLbl) return;
  const active = isAuto === true;
  autoBtn.dataset.enabled = String(active);
  autoBtn.className = active ? "btn btn-success btn-sm" : "btn btn-outline-secondary btn-sm";
  autoLbl.textContent = active ? "Piloto IA: ACTIVADO 🟢" : "Piloto IA: EN PAUSA";
}

function drawAgents(data, message = "") {
  lastAgentsData = data;
  if (data?.macro_snapshot) drawMacroRadar(data.macro_snapshot);
  if (data && typeof data.auto_trade === "boolean") drawAutoTradeButton(data.auto_trade);

  text("agent-time", data
    ? `Último escaneo en vivo: ${data.last_update} · Renovación automática cada 12 s`
    : message || "Iniciando escaneo multimercado…");
  const mode = data?.mode;
  if (byId("agent-mode")) byId("agent-mode").hidden = !mode;
  text("agent-mode", mode || "");

  const alerts = [];
  if (data && data.other_account) {
    alerts.push("Mostrando captura previa; actualizando con la cuenta conectada…");
  }
  byId("agent-warning").hidden = !alerts.length;
  text("agent-warning", alerts.join(" "));
  const catalog = data?.other_account ? null : data?.catalog_scan;
  let catalogText = "";
  if (catalog?.error) catalogText = `Barrido de catálogo pendiente: ${catalog.error}`;
  else if (catalog) {
    const signals = catalog.candidates.map(item => `${item.symbol}: ${item.summary}`);
    catalogText = `Barrido automático · ${catalog.covered}/${catalog.eligible} activos recorridos en esta ronda. Último lote: ${catalog.reviewed} consultados, ${catalog.unavailable} sin datos suficientes. ${signals.join(" · ") || "Sin rupturas detectadas en el lote."}`;
    const review = catalog.antigravity;
    if (review) {
      const latest = review.reports.at(-1);
      catalogText += ` Antigravity: ${review.status}. `;
      if (latest) catalogText += `${latest.agent} (${latest.model || "modelo sin confirmar"}): ${latest.summary}`;
    }
  }
  text("catalog-scan", catalogText);

  const rows = Array.isArray(data?.scanned_markets) ? data.scanned_markets.filter((m) => m && typeof m === "object") : [];
  byId("agent-table").hidden = !rows.length;
  byId("agent-empty").hidden = Boolean(rows.length);

  tableRows("agent-rows", rows.map((market) => {
    const debate = market.debate || data?.debates?.[market.symbol] || {};
    const verdict = debate.verdict || market.signal || "HOLD";
    const consensus = Number.isFinite(debate.consensus_score) ? `${debate.consensus_score}%` : `${market.score ?? 0}%`;

    const sigBadge = document.createElement("span");
    sigBadge.className = market.signal === "BUY" ? "badge text-bg-success" : market.signal === "SELL" ? "badge text-bg-danger" : "badge text-bg-secondary";
    sigBadge.textContent = signalLabelEs(market.signal);

    const actionWrap = document.createElement("div");
    actionWrap.className = "d-flex gap-1";

    const debateBtn = document.createElement("button");
    debateBtn.type = "button";
    debateBtn.className = "btn btn-outline-secondary btn-sm py-0 px-2";
    debateBtn.textContent = "Ver Debate";
    debateBtn.addEventListener("click", () => renderDebateForSymbol(market.symbol));

    const prepBtn = document.createElement("button");
    prepBtn.type = "button";
    prepBtn.className = "btn btn-terminal btn-sm py-0 px-2";
    prepBtn.textContent = "Ticket 2%";
    prepBtn.addEventListener("click", () => {
      setTradeSymbolSelect(market.symbol);
      byId("trade-action").value = ["BUY", "SELL"].includes(market.signal) ? market.signal : "AUTO";
      focus = market.broker_symbol || market.symbol;
      previewEntryAnalysis();
      refresh(true);
    });

    actionWrap.append(debateBtn, prepBtn);
    const brokerSuffix = market.broker_symbol && market.broker_symbol !== market.symbol ? ` (${market.broker_symbol})` : "";

    return [
      `${market.symbol}${brokerSuffix} · ${symbolName(market.symbol)}`,
      sigBadge,
      `${market.score ?? 0}/100`,
      signalLabelEs(verdict),
      consensus,
      trendLabelEs(market.macro_trend),
      `RSI ${market.rsi ?? dash} · ${market.spread_pips ?? 0}p`,
      market.structure_change?.summary || dash,
      actionWrap,
    ];
  }));

  if (rows.length) {
    renderDebateForSymbol(selectedDebateSymbol || rows[0].symbol);
  } else if (byId("debate-card")) {
    byId("debate-card").hidden = true;
  }
}

const AI_ROLES_ORDER = [
  ["orchestrator", "Orquestador"],
  ["macro_radar", "MacroRadar"],
  ["bull_hunter", "BullHunter"],
  ["bear_critic", "BearCritic"],
  ["risk_sentinel", "RiskSentinel"],
  ["supreme_director", "Director CIO"],
  ["quant_coach", "QuantCoach"],
];

function drawAiProfile(data) {
  if (!data || typeof data !== "object") return;
  lastAiProfileData = data;

  const cfg = data.config || {};
  const profile = data.profile || {};
  const roles = data.resolved_roles || {};
  const activeId = String(cfg.active_profile || profile.id || "francotirador");

  text("ai-profile-desc", profile.description || "Enrutamiento multi-modelo con respaldo automático a Gemini");
  text("ai-profile-tier-badge", `Consumo ${profile.token_tier || dash} · ${profile.estimated_seconds || dash}`);

  document.querySelectorAll(".profile-pill-btn[data-profile]").forEach((btn) => {
    const isActive = btn.dataset.profile === activeId;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-pressed", String(isActive));
  });

  const sessionSelect = byId("ai-session-mode");
  if (sessionSelect && cfg.session_mode) {
    sessionSelect.value = cfg.session_mode;
  }

  const isExhausted = cfg.anthropic_quota_status === "EXHAUSTED";
  const toggleBtn = byId("anthropic-fallback-btn");
  if (toggleBtn) {
    toggleBtn.dataset.exhausted = String(isExhausted);
    toggleBtn.classList.toggle("is-fallback", isExhausted);
  }
  text(
    "anthropic-fallback-label",
    isExhausted
      ? "Estado Claude (Anthropic): En Respaldo Gemini · Restaurar Claude"
      : "Estado Claude (Anthropic): Activo · Activar Respaldo Gemini"
  );

  const metaParts = [
    `Escudo USD: máx. ${cfg.max_usd_correlated_positions ?? 2} pos.`,
    `Enfriamiento alertas: ${cfg.alert_cooldown_minutes ?? 15} min`,
  ];
  if (isExhausted && cfg.anthropic_exhausted_until) {
    metaParts.push(`Respaldo Gemini activo hasta ${String(cfg.anthropic_exhausted_until).replace("T", " ")}`);
  } else if (cfg.last_updated) {
    metaParts.push(`Actualizado ${cfg.last_updated}`);
  }
  text("ai-profile-meta", metaParts.join(" · "));
  const dirModel = roles.supreme_director?.model || "Gemini 4 Neon";
  const bearModel = roles.bear_critic?.model || "Claude Opus 5.5";
  const shortBear = bearModel.split(" [")[0];
  text("chat-models-badge", `${profile.id.toUpperCase()} · ${dirModel} + ${shortBear} · 6 Skills`);

  tableRows("ai-roles-rows", AI_ROLES_ORDER.map(([roleKey, roleLabel]) => {
    const entry = roles[roleKey] || {};
    const modelWrap = document.createElement("div");
    const modelMain = document.createElement("div");
    modelMain.className = "fw-semibold";
    modelMain.textContent = entry.model || dash;
    modelWrap.append(modelMain);
    if (entry.is_fallback && entry.primary_model && entry.primary_model !== entry.model) {
      const sub = document.createElement("div");
      sub.className = "small text-muted";
      sub.textContent = `Reemplaza a ${entry.primary_model}`;
      modelWrap.append(sub);
    }

    const badge = document.createElement("span");
    if (entry.is_fallback) {
      badge.className = "ai-fallback-badge";
      badge.textContent = "Respaldo";
      badge.title = entry.fallback_reason || "Reemplazo automático por Gemini";
    } else if (entry.provider === "anthropic") {
      badge.className = "ai-primary-badge is-anthropic";
      badge.textContent = "Claude";
    } else {
      badge.className = "ai-primary-badge";
      badge.textContent = "Primario";
    }

    return [roleLabel, modelWrap, badge];
  }));
}

async function updateAiProfile(payload) {
  const controls = [
    ...document.querySelectorAll(".profile-pill-btn"),
    byId("ai-session-mode"),
    byId("anthropic-fallback-btn"),
  ].filter(Boolean);
  controls.forEach((el) => { el.disabled = true; });
  try {
    const res = await api("/api/ai_profile", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    lastIntelligenceFetchAt = Date.now();
    drawAiProfile(res);
    const tone = payload.action === "exhaust_anthropic" ? "warning" : "success";
    notice(res.message || "Configuración de perfil IA actualizada.", tone);
  } catch (error) {
    notice(error.message || "No se pudo actualizar el perfil IA.", "danger");
  } finally {
    controls.forEach((el) => { el.disabled = false; });
  }
}

function regimeBadgeClass(regime) {
  const key = String(regime || "").toUpperCase();
  if (key === "TENDENCIA_ALCISTA_LIMPIA") return "regime-bull";
  if (key === "TENDENCIA_BAJISTA_LIMPIA") return "regime-bear";
  if (key === "EXPANSION_VOLATIL") return "regime-vol";
  if (key === "RANGO_LATERAL") return "regime-range";
  if (key === "TRANSICION_ESTRUCTURAL") return "regime-trans";
  return "regime-neutral";
}

function drawHeatmap(data) {
  if (!data || typeof data !== "object") return;
  lastHeatmapData = data;

  const session = data.session || {};
  const nasdaq = data.nasdaq_tech || {};
  const tiles = Array.isArray(nasdaq.tiles) ? nasdaq.tiles : [];
  const assets = Array.isArray(data.assets) ? data.assets : [];

  text("heatmap-session-badge", `Sesión: ${session.label || session.session || dash}`);
  text("heatmap-nasdaq-summary", nasdaq.bias_es || "Líderes del Nasdaq (8 Big-Tech) y liquidez institucional");
  text("heatmap-updated-at", data.timestamp ? `Act. ${String(data.timestamp).slice(11, 19)}` : "");

  const wPct = Number(nasdaq.weighted_change_pct ?? 0);
  const statsEl = byId("heatmap-nasdaq-stats");
  if (statsEl) {
    const sign = wPct > 0 ? "+" : "";
    statsEl.textContent = `Ponderado: ${sign}${wPct.toFixed(2)}% · ${nasdaq.advancers ?? 0} al alza / ${nasdaq.decliners ?? 0} a la baja`;
    statsEl.className = `small fw-semibold ${wPct > 0.2 ? "gain" : wPct < -0.2 ? "loss" : "text-muted"}`;
  }

  const grid = byId("nasdaq-heatmap-grid");
  if (grid) {
    if (!tiles.length) {
      grid.replaceChildren(smallEmpty("bi-grid-3x3-gap", "Sin cotizaciones del Nasdaq disponibles."));
    } else {
      grid.replaceChildren(...tiles.map((tile) => {
        const tone = tile.tone === "bull" || tile.tone === "bear" ? tile.tone : "flat";
        const pct = Number(tile.change_pct ?? 0);
        const card = document.createElement("div");
        card.className = `heatmap-tile tone-${tone}`;

        const top = document.createElement("div");
        top.className = "heatmap-tile-top";
        const tk = document.createElement("span");
        tk.className = "heatmap-ticker";
        tk.textContent = tile.ticker || dash;
        const pctEl = document.createElement("span");
        pctEl.className = "heatmap-pct";
        pctEl.textContent = `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%`;
        top.append(tk, pctEl);

        const bottom = document.createElement("div");
        bottom.className = "heatmap-tile-bottom";
        const nameEl = document.createElement("span");
        nameEl.className = "text-truncate";
        nameEl.textContent = tile.name || "";
        const priceEl = document.createElement("span");
        priceEl.textContent = Number(tile.price) > 0 ? Number(tile.price).toFixed(2) : dash;
        bottom.append(nameEl, priceEl);

        card.append(top, bottom);
        return card;
      }));
    }
  }

  const hasAssets = assets.length > 0;
  if (byId("heatmap-assets-empty")) byId("heatmap-assets-empty").hidden = hasAssets;
  if (byId("heatmap-assets-table")) byId("heatmap-assets-table").hidden = !hasAssets;

  if (hasAssets) {
    tableRows("heatmap-assets-rows", assets.map((asset) => {
      const symWrap = document.createElement("div");
      const symMain = document.createElement("div");
      symMain.className = "fw-bold";
      const suffix = asset.broker_symbol && asset.broker_symbol !== asset.symbol ? ` (${asset.broker_symbol})` : "";
      symMain.textContent = `${asset.symbol || dash}${suffix}`;
      const symPrice = document.createElement("div");
      symPrice.className = "small text-muted";
      symPrice.textContent = asset.price != null ? String(asset.price) : dash;
      symWrap.append(symMain, symPrice);

      const regimeWrap = document.createElement("div");
      const rBadge = document.createElement("span");
      rBadge.className = `regime-badge ${regimeBadgeClass(asset.regime)}`;
      rBadge.textContent = asset.regime_es || asset.regime || dash;
      regimeWrap.append(rBadge);
      if (asset.adx != null || asset.volatility_ratio != null) {
        const rMeta = document.createElement("div");
        rMeta.className = "small text-muted mt-1";
        rMeta.textContent = `ADX ${asset.adx ?? dash} · Vol ${asset.volatility_ratio ?? dash}x`;
        regimeWrap.append(rMeta);
      }

      const liqWrap = document.createElement("div");
      const pdLine = document.createElement("div");
      pdLine.textContent = asset.pdh != null && asset.pdl != null ? `${asset.pdh} / ${asset.pdl}` : dash;
      liqWrap.append(pdLine);
      if (asset.nearest_liquidity_magnet) {
        const mag = document.createElement("div");
        mag.className = "small text-muted";
        mag.textContent = `Imán: ${asset.nearest_liquidity_magnet}`;
        liqWrap.append(mag);
      }

      const pocVal = asset.poc != null ? String(asset.poc) : dash;

      const fvgs = Array.isArray(asset.fvg) ? asset.fvg : [];
      const fvgEl = document.createElement("span");
      if (fvgs.length) {
        const latest = fvgs[fvgs.length - 1];
        const isBullFvg = String(latest.type || "").includes("ALCISTA");
        fvgEl.className = `fvg-pill ${isBullFvg ? "fvg-bull" : "fvg-bear"}`;
        const extra = fvgs.length > 1 ? ` (+${fvgs.length - 1})` : "";
        fvgEl.textContent = `${isBullFvg ? "Alcista" : "Bajista"} ${latest.bottom}–${latest.top}${extra}`;
      } else {
        fvgEl.className = "fvg-pill";
        fvgEl.textContent = "Sin FVG";
      }

      const heat = Number(asset.heat_score ?? 0);
      const heatEl = document.createElement("span");
      heatEl.className = `heat-pill ${heat >= 20 ? "heat-bull" : heat <= -20 ? "heat-bear" : ""}`.trim();
      heatEl.textContent = `${heat > 0 ? "+" : ""}${heat}`;

      return [symWrap, regimeWrap, liqWrap, pocVal, fvgEl, heatEl];
    }));
  }
}

function alertTypeLabel(alertType) {
  if (alertType === "ENTRY_SETUP") return "Gatillo Entrada";
  if (alertType === "REGIME_SHIFT") return "Cambio Régimen";
  if (alertType === "POST_MORTEM") return "Post-Mortem";
  return alertType || "Alerta";
}

function drawLearning(data) {
  if (!data || typeof data !== "object") return;
  const merged = {
    journal: data.journal || lastLearningData?.journal || {},
    pending_alerts: Array.isArray(data.pending_alerts) ? data.pending_alerts : (lastLearningData?.pending_alerts || []),
    all_alerts: Array.isArray(data.all_alerts) ? data.all_alerts : (lastLearningData?.all_alerts || []),
  };
  lastLearningData = merged;

  const journal = merged.journal || {};
  const ccy = String(journal.currency || "USD").toUpperCase();
  const acctMode = String(journal.account_mode || "DEMO").toUpperCase();
  const totalClosed = Number(journal.total_closed ?? 0);
  const wins = Number(journal.wins ?? 0);
  const losses = Number(journal.losses ?? 0);
  const winRate = Number(journal.win_rate_pct ?? 0);
  const netProfit = Number(journal.net_closed_profit ?? 0);
  const lessons = Array.isArray(journal.coach_lessons) ? journal.coach_lessons : [];
  const recentTrades = Array.isArray(journal.recent_trades) ? journal.recent_trades : [];
  const pendingAlerts = merged.pending_alerts;
  const allAlerts = merged.all_alerts;

  text("learning-closed-badge", `${acctMode} (${ccy}) · ${totalClosed} ${totalClosed === 1 ? "cerrada" : "cerradas"}`);
  text("alerts-pending-badge", `${pendingAlerts.length} ${pendingAlerts.length === 1 ? "gatillo pendiente" : "gatillos pendientes"}`);

  text("learning-total-closed", String(totalClosed));
  text("learning-win-rate", `${winRate.toFixed(1)}%`);
  text("learning-wl", `${wins}G / ${losses}P`);
  const netEl = byId("learning-net-profit");
  if (netEl) {
    netEl.textContent = `${netProfit > 0 ? "+" : ""}${money(netProfit, ccy)}`;
    netEl.classList.toggle("gain", netProfit > 0);
    netEl.classList.toggle("loss", netProfit < 0);
  }

  text("learning-lessons-count", `${lessons.length} ${lessons.length === 1 ? "regla" : "reglas"}`);
  const lessonsBox = byId("learning-lessons-list");
  if (lessonsBox) {
    if (!lessons.length) {
      const empty = document.createElement("div");
      empty.className = "ai-meta-strip text-muted";
      empty.textContent = "Sin lecciones personalizadas aún. QuantCoach genera reglas automáticamente tras cada cierre en MT5 (Magic #998877).";
      lessonsBox.replaceChildren(empty);
    } else {
      lessonsBox.replaceChildren(...lessons.map((lesson) => {
        const card = document.createElement("div");
        const sev = String(lesson.severity || "INFO").toUpperCase();
        card.className = `lesson-item ${sev === "HIGH" ? "sev-high" : ""}`.trim();

        const head = document.createElement("div");
        head.className = "d-flex justify-content-between align-items-center flex-wrap gap-1 mb-1";
        const tag = document.createElement("strong");
        tag.className = "small";
        tag.textContent = `${lesson.symbol || "GLOBAL"} · ${lesson.regime || "ALL"}`;
        const sevBadge = document.createElement("span");
        sevBadge.className = sev === "HIGH" ? "ai-fallback-badge" : "ai-primary-badge";
        sevBadge.textContent = sev;
        head.append(tag, sevBadge);

        const body = document.createElement("div");
        body.textContent = lesson.text || "";
        card.append(head, body);
        return card;
      }));
    }
  }

  const recentWrap = byId("learning-recent-wrap");
  if (recentWrap) {
    recentWrap.hidden = !recentTrades.length;
    if (recentTrades.length) {
      tableRows("learning-recent-rows", recentTrades.slice(0, 5).map((tr) => {
        const dir = document.createElement("span");
        const isBuy = String(tr.action || "").toUpperCase() === "BUY";
        dir.className = isBuy ? "badge text-bg-success" : "badge text-bg-danger";
        dir.textContent = isBuy ? "BUY" : "SELL";

        const pnl = document.createElement("strong");
        const pVal = Number(tr.profit ?? 0);
        const trCcy = String(tr.currency || ccy).toUpperCase();
        pnl.className = pVal >= 0 ? "gain" : "loss";
        pnl.textContent = `${pVal >= 0 ? "+" : ""}${money(pVal, trCcy)}`;

        return [
          tr.symbol || dash,
          dir,
          tr.outcome || dash,
          pnl,
          tr.session || dash,
        ];
      }));
    }
  }

  const cliAudits = Array.isArray(data.cli_audits) ? data.cli_audits : [];
  const alertsBox = byId("learning-alerts-list");
  if (alertsBox) {
    if (!cliAudits.length) {
      const empty = document.createElement("div");
      empty.className = "ai-meta-strip text-muted";
      empty.textContent = "Aún no hay auditorías CLI registradas. Antigravity CLI (agy.exe) se activará automáticamente en el instante en que un activo pase todos los filtros cuantitativos.";
      alertsBox.replaceChildren(empty);
    } else {
      alertsBox.replaceChildren(...cliAudits.slice(0, 6).map((aud) => {
        const isApp = String(aud.verdict || "").toUpperCase() === "APPROVE";
        const card = document.createElement("div");
        card.className = `alert-queue-item ${isApp ? "type-postmortem" : "prio-high"}`.trim();

        const head = document.createElement("div");
        head.className = "d-flex justify-content-between align-items-center flex-wrap gap-1 mb-1";
        const title = document.createElement("strong");
        title.className = "small";
        title.textContent = `${isApp ? "✅ APPROVE" : "⛔ VETO"} · ${aud.symbol || dash} ${aud.action || ""} (${aud.confidence ?? 0}%)`;

        const right = document.createElement("small");
        right.className = "text-muted";
        right.textContent = `${aud.model_label || "CLI"} · ${aud.elapsed_sec ?? 0}s · ${aud.timestamp ? String(aud.timestamp).slice(11, 19) : ""}`;
        head.append(title, right);

        const body = document.createElement("div");
        body.textContent = aud.reasoning || "";
        card.append(head, body);
        return card;
      }));
    }
  }

  const historyWrap = byId("learning-alerts-history-wrap");
  const historyList = byId("learning-alerts-history");
  if (historyWrap && historyList) {
    const processed = allAlerts.filter((a) => a && a.status && a.status !== "PENDING").slice(-3).reverse();
    historyWrap.hidden = !processed.length;
    if (processed.length) {
      historyList.replaceChildren(...processed.map((a) => {
        const item = document.createElement("div");
        item.className = "alert-history-item";
        item.textContent = `[${a.status}] ${alertTypeLabel(a.type)} · ${a.symbol || dash} — ${a.reason || ""}`;
        return item;
      }));
    }
  }
}

async function dismissLearningAlert(alertId) {
  if (!alertId) return;
  try {
    const res = await api("/api/learning", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action: "dismiss_alert", alert_id: alertId}),
    });
    drawLearning(res);
  } catch (error) {
    notice(error.message || "No se pudo descartar la alerta.", "danger");
  }
}

async function fetchAiIntelligence(force = false) {
  const now = Date.now();
  if (!force && lastIntelligenceFetchAt > 0 && (now - lastIntelligenceFetchAt) < INTELLIGENCE_THROTTLE_MS) {
    return;
  }
  if (intelligencePending && !force) return;
  intelligencePending = true;
  lastIntelligenceFetchAt = now;

  const refreshBtn = byId("refresh-intelligence-btn");
  if (refreshBtn) refreshBtn.disabled = true;

  try {
    const [profileRes, heatmapRes, learningRes] = await Promise.allSettled([
      api("/api/ai_profile"),
      api("/api/heatmap"),
      api("/api/learning"),
    ]);

    if (profileRes.status === "fulfilled" && profileRes.value) {
      drawAiProfile(profileRes.value);
    } else if (!lastAiProfileData) {
      text("ai-profile-meta", "No se pudo consultar /api/ai_profile en este momento.");
    }

    if (heatmapRes.status === "fulfilled" && heatmapRes.value) {
      drawHeatmap(heatmapRes.value);
    } else if (!lastHeatmapData) {
      text("heatmap-nasdaq-stats", "Mapa de calor temporalmente no disponible.");
    }

    if (learningRes.status === "fulfilled" && learningRes.value) {
      drawLearning(learningRes.value);
    } else if (!lastLearningData) {
      const alertsBox = byId("learning-alerts-list");
      if (alertsBox) alertsBox.textContent = "No se pudo consultar /api/learning.";
    }
  } finally {
    intelligencePending = false;
    if (refreshBtn) refreshBtn.disabled = false;
  }
}

function applySnapshot(data) {
  const previousRadarAccount = radarAccountKey(snapshot);
  snapshot = data;
  if (spreadRadarAwaitingSnapshot || previousRadarAccount !== radarAccountKey(data)) {
    spreadRadarAwaitingSnapshot = false;
    resetSpreadRadar();
  }
  byId("spread-radar-refresh").disabled = !canQuerySpreadRadar() || Boolean(spreadRadarRequest);
  focus = data?.focus ?? null;
  if (data && typeof data.auto_trade === "boolean") drawAutoTradeButton(data.auto_trade);
  text("page-date", dateFormat.format());
  drawAccount(data);
  drawWatch(data);
  drawPositions(data);
  renderChart();
  const updated = data?.captured_at;
  text("last-update", updated ? `Sincronizado ${updated.slice(11, 19)}` : "Actualización automática · 5 s");
  if (data?.connected && data?.account?.algo_trading_enabled === false) {
    notice("⚠️ ATENCIÓN CRÍTICA: El botón 'Trading algorítmico' está APAGADO en MetaTrader 5. Actívalo en VERDE para permitir abrir operaciones y mover tus Stop Loss automáticamente.", "danger");
  } else if (data?.connected && data.account_kind !== data.terminal_mode) {
    notice(`El terminal seleccionado es ${data.terminal_mode}, pero MT5 reporta una cuenta ${data.account_kind}.`);
  } else if (data && !data.connected && data.message?.startsWith("MT5 no")) {
    notice(data.message);
  } else {
    notice("");
  }
}

async function refresh(force = false) {
  if (changingTerminal || (request && !force)) return;
  request?.abort();
  const active = new AbortController();
  request = active;
  const query = new URLSearchParams({period});
  if (watch !== null) {
    (watch.length ? watch : [""]).forEach((symbol) => query.append("watch", symbol));
  }
  if (focus) query.set("symbol", focus);
  try {
    const next = await api(`/api/snapshot?${query}`, {signal: active.signal});
    if (active.signal.aborted) return;
    if (snapshot && next.terminal_mode !== snapshot.terminal_mode && watch !== null) {
      spreadRadarAwaitingSnapshot = true;
      resetSpreadRadar();
      watch = null;
      focus = null;
      return refresh(true);
    }
    applySnapshot(next);
    if (["resumen", "agentes"].includes(page)) {
      try {
        const [agents, macro] = await Promise.all([
          api("/api/agents", {signal: active.signal}),
          api("/api/macro?symbol=XAUUSD", {signal: active.signal}).catch(() => null),
        ]);
        if (!active.signal.aborted) {
          if (macro) drawMacroRadar(macro);
          drawAgents(agents.snapshot);
          const feed = byId("radar-skill-reviews");
          const signals = agents.radar_signals;
          feed.replaceChildren();
          if (!signals?.length) feed.textContent = Array.isArray(signals)
            ? "Esperando señales del radar para esta conexión." : "Historial del radar no disponible.";
          for (const item of signals || []) {
            const card = document.createElement("p");
            const heading = document.createElement("strong");
            heading.textContent = `${item.symbol} · ${item.outcome || item.phase} · ${new Date(item.opened * 1000).toLocaleString()}`;
            card.append(heading, document.createElement("br"),
              `Escenario simulado · Entrada ${item.entry} · SL ${item.sl} · TP ${item.tp}`,
              document.createElement("br"), item.reviews.at(-1) || "Pendiente de revisión por Antigravity.");
            feed.append(card);
          }
        }
      } catch (error) {
        if (!active.signal.aborted) drawAgents(null, error.message);
      }
    }
    if (["resumen", "chat"].includes(page)) {
      fetchCommandChat();
    }
    if (["resumen", "chat", "agentes", "inteligencia"].includes(page)) {
      fetchAiIntelligence(false);
    }
    if (["resumen", "calendario"].includes(page)) {
      fetchPnlCalendar(false);
    }
    fetchBridgeStatus();
    if (["resumen", "riesgo"].includes(page) && next?.connected && byId("entry-preview-box")?.hidden) {
      previewEntryAnalysis();
    }
  } catch {
    if (active.signal.aborted) return;
    applySnapshot(null);
    if (["resumen", "agentes"].includes(page)) drawAgents(null, "No se pudo consultar el servidor local.");
    notice("Reconectando con el servidor local…");
  } finally {
    if (request === active) request = null;
  }
}

async function previewEntryAnalysis() {
  const box = byId("entry-preview-box");
  const msg = byId("entry-result-msg");
  const btn = byId("preview-entry-btn");
  if (!box || !btn) return;
  msg.hidden = true;
  btn.disabled = true;
  try {
    const chosenSym = byId("trade-symbol").value.trim() || "XAUUSD";
    const query = new URLSearchParams({
      symbol: chosenSym,
      action: byId("trade-action").value,
      risk_pct: byId("trade-risk").value || "2.0",
      tp_ratio: byId("trade-tp-ratio").value || "3.0",
    });
    const res = await api(`/api/entry_preview?${query}`);
    lastPreviewPlan = res;
    box.hidden = false;
    if (res.sell_only_mode && byId("trade-action")) {
      byId("trade-action").value = "SELL";
    }
    const balWarn = byId("preview-balance-warning");
    if (balWarn) {
      balWarn.hidden = !res.balance_warning;
      balWarn.textContent = res.balance_warning || "";
    }
    text("preview-title", `${res.symbol} → ${res.action_label || signalLabelEs(res.action)}`);
    text("preview-score", `Calidad ${res.entry_quality_score}/100 · H1 ${res.macro_bias_es || trendLabelEs(res.macro_bias)}`);

    const tiles = [
      ["Entrada Actual", res.entry_price, ""],
      ["Lote Exacto (2%)", `${res.recommended_lot} lotes`, "tile-lot"],
      ["Precio A → Precio B", `${res.price_a ?? dash} → ${res.price_b ?? dash}`, ""],
      ["SL Estructural", `${res.optimal_sl} (${res.sl_pips}p)`, "tile-sl"],
      ["Candado 1:2 (+2R → SL +1.2R)", `${res.target_1_to_2} → ${res.locked_profit_sl_at_1_2}`, "tile-lock"],
      ["Take Profit (Correr)", `${res.optimal_tp} (${res.tp_ratio})`, "tile-tp"],
    ];
    byId("preview-metrics").replaceChildren(...tiles.map(([label, val, extraClass]) => {
      const col = document.createElement("div");
      col.className = "col";
      const card = document.createElement("div");
      card.className = `blueprint-tile ${extraClass}`.trim();
      const dt = document.createElement("span");
      dt.className = "tile-label";
      dt.textContent = label;
      const dd = document.createElement("span");
      dd.className = "tile-val";
      dd.textContent = String(val ?? dash);
      card.append(dt, dd);
      col.append(card);
      return col;
    }));

    const bt = res.backtest || {};
    const wr = Number(bt.win_rate_pct ?? 0);
    text("preview-bt-label", bt.trades > 0
      ? `${wr}% Acierto (${bt.wins}G/${bt.losses}P) · ${bt.net_r >= 0 ? "+" : ""}${bt.net_r}R (${bt.net_pct_2risk >= 0 ? "+" : ""}${bt.net_pct_2risk}%)`
      : "Sin suficientes velas cerradas");
    if (byId("preview-bt-bar")) {
      byId("preview-bt-bar").style.width = `${Math.min(100, Math.max(8, wr))}%`;
      byId("preview-bt-bar").className = `progress-bar ${bt.net_r >= 0 ? "bg-success" : "bg-warning"}`;
    }

    text("preview-notes", (res.quality_notes || []).join(" · "));
    renderChart();
  } catch (error) {
    box.hidden = true;
    msg.hidden = false;
    msg.className = "alert alert-danger mt-3 mb-0 py-2 px-3 small";
    msg.textContent = error.message;
  } finally {
    btn.disabled = false;
  }
}

async function submitProtectedTrade(event) {
  event.preventDefault();
  const btn = byId("execute-entry-btn");
  const msg = byId("entry-result-msg");
  btn.disabled = true;
  msg.hidden = false;
  msg.className = "alert alert-info mt-3 mb-0 py-2 px-3 small";
  msg.textContent = "Calculando lote exacto al 2% y enviando orden protegida a MetaTrader 5…";
  try {
    const slPipsRaw = byId("trade-sl-pips").value.trim();
    const payload = {
      symbol: byId("trade-symbol").value.trim() || "XAUUSD",
      action: byId("trade-action").value,
      risk_pct: parseFloat(byId("trade-risk").value || "2.0"),
      tp_ratio: parseFloat(byId("trade-tp-ratio").value || "3.0"),
    };
    if (slPipsRaw) payload.sl_pips = parseFloat(slPipsRaw);
    const res = await api("/api/manual_trade", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    msg.className = "alert alert-success mt-3 mb-0 py-2 px-3 small";
    msg.textContent = `✅ Orden #${res.ticket} abierta: ${res.action} ${res.volume} lotes en ${res.symbol} @ ${res.entry_price} | SL: ${res.sl} | Umbral Candado 1:2 (+2R): ${res.target_1_to_2} (SL +1.2R: ${res.locked_sl_at_1_2 ?? res.locked_sl_at_1_to_2 ?? dash}) | TP: ${res.tp}.`;
    refresh(true);
  } catch (error) {
    msg.className = "alert alert-danger mt-3 mb-0 py-2 px-3 small";
    msg.textContent = `❌ ${error.message}`;
  } finally {
    btn.disabled = false;
  }
}

async function runLiveAgents() {
  const btn = byId("run-agents-btn");
  if (!btn) return;
  btn.disabled = true;
  text("agent-time", "Ejecutando Radar Macro y Debate de la Red Neuronal en vivo…");
  try {
    const res = await api("/api/agents/run", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({}),
    });
    if (res.state?.macro_snapshot) drawMacroRadar(res.state.macro_snapshot);
    drawAgents(res.snapshot);
    fetchAiIntelligence(true);
    notice(res.message, "success");
  } catch (error) {
    notice(error.message, "danger");
  } finally {
    btn.disabled = false;
  }
}

async function toggleAutoTrade() {
  const btn = byId("auto-trade-btn");
  if (!btn) return;
  const nextState = btn.dataset.enabled !== "true";
  btn.disabled = true;
  try {
    const res = await api("/api/auto_trade", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({enabled: nextState}),
    });
    drawAutoTradeButton(res.auto_trade === true);
    notice(res.message, res.auto_trade ? "success" : "info");
    refresh(true);
  } catch (error) {
    notice(error.message, "danger");
  } finally {
    btn.disabled = false;
  }
}

async function runManualTradeManager() {
  const btn = byId("run-manager-btn");
  if (!btn) return;
  btn.disabled = true;
  try {
    const res = await api("/api/manage_trades", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({}),
    });
    notice(res.message, "info");
    refresh(true);
  } catch (error) {
    notice(error.message, "danger");
  } finally {
    btn.disabled = false;
  }
}

async function updateTerminal(mode) {
  if (changingTerminal) return;
  changingTerminal = true;
  request?.abort();
  spreadRadarAwaitingSnapshot = true;
  resetSpreadRadar();
  const message = byId("terminal-message");
  message.hidden = false;
  message.classList.remove("text-danger");
  message.textContent = mode === "disconnect" ? "Desconectando…" : `Conectando a ${mode}…`;
  byId("connect").disabled = true;
  byId("disconnect").disabled = true;
  try {
    await api("/api/terminal", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({mode}),
    });
    bootstrap.Modal.getInstance(byId("terminal-modal"))?.hide();
  } catch (error) {
    message.classList.add("text-danger");
    message.textContent = error.message;
  } finally {
    changingTerminal = false;
    byId("connect").disabled = false;
    watch = null;
    focus = null;
    refresh(true);
  }
}

function drawCatalog() {
  const query = byId("symbol-search").value.trim().toLowerCase();
  const visible = catalog.filter((symbol) => symbol.toLowerCase().includes(query));
  const limit = watchDraft.size >= 8;
  text("watch-count", `${watchDraft.size} / 8 seleccionados${visible.length > 60 ? " · Escribe para filtrar" : ""}`);
  const options = visible.slice(0, 60).map((symbol) => {
    const row = document.createElement("label");
    row.className = "symbol-option";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.className = "form-check-input";
    input.checked = watchDraft.has(symbol);
    input.disabled = limit && !input.checked;
    input.addEventListener("change", () => {
      if (input.checked) watchDraft.add(symbol);
      else watchDraft.delete(symbol);
      drawCatalog();
    });
    row.append(input, document.createTextNode(`${symbol} (${symbolName(symbol)})`));
    return row;
  });
  byId("symbol-options").replaceChildren(...(options.length ? options : [smallEmpty("bi-search", "No se encontraron símbolos.")]));
}

function setTheme(theme) {
  const dark = theme !== "light";
  document.documentElement.dataset.bsTheme = dark ? "dark" : "light";
  const button = byId("theme-toggle");
  if (button) {
    button.setAttribute("aria-label", dark ? "Activar tema claro" : "Activar tema oscuro");
    button.firstElementChild.className = dark ? "bi bi-sun" : "bi bi-moon-stars";
  }
  renderChart();
}

document.querySelector(".skip-link")?.addEventListener("click", (event) => {
  event.preventDefault();
  byId("workspace")?.focus();
});
window.addEventListener("hashchange", () => renderRoute(true));
byId("refresh")?.addEventListener("click", () => {
  refresh(true);
  if (["resumen", "agentes", "inteligencia"].includes(page)) {
    fetchAiIntelligence(page === "inteligencia");
  }
  if (["resumen", "calendario"].includes(page)) {
    fetchPnlCalendar(true);
  }
});
document.querySelectorAll(".profile-pill-btn[data-profile]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const profileId = btn.dataset.profile;
    if (profileId) updateAiProfile({active_profile: profileId});
  });
});
byId("ai-session-mode")?.addEventListener("change", (event) => {
  const mode = event.target?.value;
  if (mode) updateAiProfile({session_mode: mode});
});
byId("anthropic-fallback-btn")?.addEventListener("click", () => {
  const btn = byId("anthropic-fallback-btn");
  const isExhausted = btn?.dataset.exhausted === "true";
  updateAiProfile({action: isExhausted ? "restore_anthropic" : "exhaust_anthropic"});
});
function drawBridgeStatus(bridge) {
  const btn = byId("bridge-status-btn");
  if (!btn || !bridge) return;
  const eff = bridge.effective_state || "offline";
  btn.dataset.state = eff;
  btn.dataset.enabled = String(Boolean(bridge.enabled));
  text("bridge-status-label", bridge.label || "CLI Antigravity: PAUSADO");
  const extra = [];
  if (bridge.last_model) extra.push(`Modelo: ${bridge.last_model}`);
  if (bridge.last_latency_sec) extra.push(`${bridge.last_latency_sec}s`);
  if (bridge.total_calls) extra.push(`${bridge.total_calls} llamadas`);
  const tail = extra.length ? ` · ${extra.join(" | ")}` : "";
  btn.title = `${bridge.last_action || "Antigravity CLI (agy.exe) por gatillo real"}${tail}`;
}

async function fetchBridgeStatus() {
  try {
    const st = await api("/api/bridge_status");
    drawBridgeStatus(st);
  } catch {
    // silencioso
  }
}

async function toggleBridgeStatus() {
  const btn = byId("bridge-status-btn");
  if (!btn) return;
  const nextEnabled = btn.dataset.enabled !== "true";
  btn.disabled = true;
  try {
    const res = await api("/api/bridge_status", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({enabled: nextEnabled}),
    });
    drawBridgeStatus(res.bridge);
    notice(res.message, nextEnabled ? "success" : "info");
  } catch (err) {
    notice(err.message, "danger");
  } finally {
    btn.disabled = false;
  }
}

function renderCalendarDayDetail(isoDate) {
  const data = lastCalendarData;
  if (!data) return;
  const day = data.days_map?.[isoDate];
  selectedCalendarDate = isoDate;
  document.querySelectorAll(".cal-day-cell[data-date]").forEach((el) => {
    el.classList.toggle("day-selected", el.dataset.date === isoDate);
  });
  const cur = data.currency || "USD";
  if (!day) {
    text("cal-detail-title", "Detalle del Día");
    text("cal-detail-sub", "Selecciona un día del calendario");
    text("cal-detail-badge", dash);
    if (byId("cal-detail-empty")) byId("cal-detail-empty").hidden = false;
    if (byId("cal-detail-table-wrap")) byId("cal-detail-table-wrap").hidden = true;
    return;
  }

  text("cal-detail-title", `Operaciones del ${day.date}`);
  const parts = [];
  if (day.trades > 0) parts.push(`${day.trades} cerradas (${day.wins}G / ${day.losses}P)`);
  if (day.open_count > 0) parts.push(`${day.open_count} abiertas en vivo (${day.open_profit >= 0 ? "+" : ""}${money(day.open_profit, cur)})`);
  text("cal-detail-sub", parts.length ? parts.join(" · ") : "Sin operaciones en esta fecha");

  const badge = byId("cal-detail-badge");
  const totalDayPnl = Number(day.profit || 0) + Number(day.open_profit || 0);
  const totalDayPct = Number(day.pct || 0) + Number(day.open_pct || 0);
  if (badge) {
    badge.textContent = (day.trades > 0 || day.open_count > 0)
      ? `${totalDayPnl >= 0 ? "+" : ""}${money(totalDayPnl, cur)} (${totalDayPct >= 0 ? "+" : ""}${totalDayPct.toFixed(2)}%)`
      : "0.00%";
  }

  const items = Array.isArray(day.items) ? day.items : [];
  if (byId("cal-detail-empty")) byId("cal-detail-empty").hidden = items.length > 0;
  if (byId("cal-detail-table-wrap")) byId("cal-detail-table-wrap").hidden = !items.length;

  if (items.length) {
    tableRows("cal-detail-rows", items.map((tr) => {
      const dirBadge = document.createElement("span");
      const isBuy = tr.action === "BUY" || tr.action === "COMPRA";
      dirBadge.className = isBuy ? "badge text-bg-success" : "badge text-bg-danger";
      dirBadge.textContent = isBuy ? "COMPRA" : "VENTA";

      const pnlEl = document.createElement("strong");
      pnlEl.className = tr.profit > 0 ? "gain" : tr.profit < 0 ? "loss" : "";
      pnlEl.textContent = `${tr.profit >= 0 ? "+" : ""}${money(tr.profit, cur)}`;

      const pctEl = document.createElement("span");
      pctEl.className = tr.pct > 0 ? "gain fw-semibold" : tr.pct < 0 ? "loss fw-semibold" : "text-muted";
      pctEl.textContent = `${tr.pct >= 0 ? "+" : ""}${Number(tr.pct || 0).toFixed(2)}%`;

      const statusTag = tr.outcome === "OPEN" ? "EN VIVO" : (tr.close_time || dash).slice(11, 16) || dash;
      const prices = tr.exit_price ? `${tr.entry_price} → ${tr.exit_price}` : String(tr.entry_price ?? dash);

      return [
        `#${tr.position_id}`,
        tr.symbol,
        dirBadge,
        tr.volume,
        prices,
        tr.executor_tag || "Nexus",
        statusTag,
        pnlEl,
        pctEl,
      ];
    }));
  }
}

function drawPnlCalendar(data) {
  if (!data || typeof data !== "object") return;
  lastCalendarData = data;
  const cur = data.currency || "USD";
  const today = data.today || {};
  const ms = data.month_summary || {};

  text("cal-month-label", data.month_label || `${calMonth}/${calYear}`);

  const todayVal = byId("cal-today-val");
  if (todayVal) {
    todayVal.textContent = `${today.total_profit >= 0 ? "+" : ""}${money(today.total_profit, cur)} (${today.total_pct >= 0 ? "+" : ""}${Number(today.total_pct || 0).toFixed(2)}%)`;
    todayVal.className = `cal-kpi-val ${today.total_profit > 0 ? "gain" : today.total_profit < 0 ? "loss" : ""}`;
  }
  text("cal-today-sub", `Cerrado: ${today.closed_profit >= 0 ? "+" : ""}${money(today.closed_profit, cur)} · Vivo: ${today.floating_profit >= 0 ? "+" : ""}${money(today.floating_profit, cur)} (${today.trades_open || 0} abiertas)`);

  const monthVal = byId("cal-month-val");
  if (monthVal) {
    monthVal.textContent = `${ms.net_profit >= 0 ? "+" : ""}${money(ms.net_profit, cur)} (${ms.net_pct >= 0 ? "+" : ""}${Number(ms.net_pct || 0).toFixed(2)}%)`;
    monthVal.className = `cal-kpi-val ${ms.net_profit > 0 ? "gain" : ms.net_profit < 0 ? "loss" : ""}`;
  }
  text("cal-month-sub", `${ms.total_trades || 0} operaciones cerradas (${data.scope === "all" ? "Toda la cuenta" : "Solo Nexus"})`);

  text("cal-pf-val", `${ms.win_rate_pct ?? 0}% · PF ${ms.profit_factor ?? 0}`);
  text("cal-pf-sub", `${ms.wins || 0} ganadas / ${ms.losses || 0} perdidas`);

  text("cal-days-val", `${ms.winning_days || 0}G / ${ms.losing_days || 0}P días`);
  text("cal-best-sub", ms.best_day
    ? `Mejor: ${ms.best_day.date.slice(5)} (${ms.best_day.profit >= 0 ? "+" : ""}${money(ms.best_day.profit, cur)}, ${ms.best_day.pct >= 0 ? "+" : ""}${ms.best_day.pct}%)`
    : "Sin días cerrados este mes");

  document.querySelectorAll(".cal-scope-btn").forEach((btn) => {
    const active = btn.dataset.scope === calScope;
    btn.className = active ? "btn btn-terminal cal-scope-btn" : "btn btn-outline-secondary cal-scope-btn";
    btn.setAttribute("aria-pressed", String(active));
  });

  const grid = byId("cal-grid-body");
  if (!grid) return;
  const weeks = Array.isArray(data.weeks) ? data.weeks : [];
  grid.replaceChildren(...weeks.map((week) => {
    const row = document.createElement("div");
    row.className = "cal-week-row";

    (week.days || []).forEach((d) => {
      const cell = document.createElement("button");
      cell.type = "button";
      const cls = ["cal-day-cell"];
      if (!d.in_month) cls.push("out-month");
      else if (d.trades > 0 && d.profit > 0) cls.push("day-win");
      else if (d.trades > 0 && d.profit < 0) cls.push("day-loss");
      else if (d.open_count > 0 && d.open_profit > 0) cls.push("day-win");
      else if (d.open_count > 0 && d.open_profit < 0) cls.push("day-loss");
      if (d.is_today) cls.push("day-today");
      cell.className = cls.join(" ");
      cell.dataset.date = d.date;
      cell.disabled = !d.in_month;

      const top = document.createElement("div");
      top.className = "cal-day-top";
      const num = document.createElement("span");
      num.textContent = String(d.day);
      top.append(num);
      if (d.is_today) {
        const tag = document.createElement("span");
        tag.className = "cal-today-tag";
        tag.textContent = "HOY";
        top.append(tag);
      }

      const mid = document.createElement("div");
      if (d.in_month && (d.trades > 0 || d.open_count > 0)) {
        const hasClosed = d.trades > 0;
        const showPnl = hasClosed ? d.profit : d.open_profit;
        const showPct = hasClosed ? d.pct : d.open_pct;
        const pnl = document.createElement("div");
        pnl.className = `cal-day-pnl ${showPnl > 0 ? "gain" : showPnl < 0 ? "loss" : ""}`;
        pnl.textContent = `${showPnl >= 0 ? "+" : ""}${currencyNumber.format(showPnl)}`;
        const pct = document.createElement("div");
        pct.className = `cal-day-pct ${showPct > 0 ? "gain" : showPct < 0 ? "loss" : "text-muted"}`;
        pct.textContent = `${showPct >= 0 ? "+" : ""}${Number(showPct || 0).toFixed(2)}%${!hasClosed ? " vivo" : ""}`;
        mid.append(pnl, pct);
      }

      const foot = document.createElement("div");
      foot.className = "cal-day-meta";
      if (d.in_month && d.trades > 0) {
        foot.textContent = `${d.trades} ops · ${d.wins}G/${d.losses}P`;
      } else if (d.in_month && d.open_count > 0) {
        foot.textContent = `${d.open_count} abiertas`;
      } else {
        foot.textContent = "";
      }

      cell.append(top, mid, foot);
      if (d.in_month) {
        cell.addEventListener("click", () => renderCalendarDayDetail(d.date));
      }
      row.append(cell);
    });

    const wBox = document.createElement("div");
    wBox.className = `cal-week-summary ${week.trades > 0 ? (week.profit > 0 ? "week-win" : week.profit < 0 ? "week-loss" : "") : ""}`.trim();
    const wTitle = document.createElement("span");
    wTitle.className = "tile-label";
    wTitle.textContent = `Sem ${week.week_num}`;
    const wPnl = document.createElement("strong");
    wPnl.className = `cal-day-pnl ${week.profit > 0 ? "gain" : week.profit < 0 ? "loss" : "text-muted"}`;
    wPnl.textContent = week.trades > 0 ? `${week.profit >= 0 ? "+" : ""}${currencyNumber.format(week.profit)}` : dash;
    const wSub = document.createElement("span");
    wSub.className = "cal-day-meta";
    wSub.textContent = week.trades > 0 ? `${week.pct >= 0 ? "+" : ""}${Number(week.pct || 0).toFixed(2)}% · ${week.trades} ops` : "0 ops";
    wBox.append(wTitle, wPnl, wSub);
    row.append(wBox);

    return row;
  }));

  // Seleccionar automáticamente el día más reciente con actividad o el día de hoy
  const daysVals = Object.values(data.days_map || {});
  const keepCurrent = selectedCalendarDate && data.days_map?.[selectedCalendarDate];
  const defaultDay = keepCurrent
    ? selectedCalendarDate
    : (daysVals.filter((d) => d.trades > 0 || d.open_count > 0).sort((a, b) => b.date.localeCompare(a.date))[0]?.date || data.today_iso);
  renderCalendarDayDetail(defaultDay);
}

async function fetchPnlCalendar(force = false) {
  const now = Date.now();
  if (!force && now - lastCalendarFetchAt < 15000) return;
  lastCalendarFetchAt = now;
  try {
    const q = new URLSearchParams({year: String(calYear), month: String(calMonth), scope: calScope});
    const data = await api(`/api/calendar?${q}`);
    drawPnlCalendar(data);
  } catch {
    // mantener vista previa
  }
}

byId("refresh-intelligence-btn")?.addEventListener("click", () => fetchAiIntelligence(true));
byId("cal-prev-month")?.addEventListener("click", () => {
  calMonth -= 1;
  if (calMonth < 1) { calMonth = 12; calYear -= 1; }
  selectedCalendarDate = null;
  fetchPnlCalendar(true);
});
byId("cal-next-month")?.addEventListener("click", () => {
  calMonth += 1;
  if (calMonth > 12) { calMonth = 1; calYear += 1; }
  selectedCalendarDate = null;
  fetchPnlCalendar(true);
});
byId("cal-month-label")?.addEventListener("click", () => {
  const now = new Date();
  calYear = now.getFullYear();
  calMonth = now.getMonth() + 1;
  selectedCalendarDate = null;
  fetchPnlCalendar(true);
});
document.querySelectorAll(".cal-scope-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    calScope = btn.dataset.scope || "nexus";
    selectedCalendarDate = null;
    fetchPnlCalendar(true);
  });
});
byId("preview-entry-btn")?.addEventListener("click", previewEntryAnalysis);
byId("trade-symbol")?.addEventListener("change", () => {
  const sym = byId("trade-symbol").value;
  setTradeSymbolSelect(sym);
  focus = sym;
  previewEntryAnalysis();
  refresh(true);
});
byId("trade-action")?.addEventListener("change", previewEntryAnalysis);
document.querySelectorAll(".quick-sym-btn").forEach((b) => {
  b.addEventListener("click", () => {
    setTradeSymbolSelect(b.dataset.sym);
    focus = b.dataset.sym;
    previewEntryAnalysis();
    refresh(true);
  });
});
byId("entry-form")?.addEventListener("submit", submitProtectedTrade);
byId("command-chat-form")?.addEventListener("submit", (e) => {
  e.preventDefault();
  sendCommandChat();
});
byId("refresh-chat-btn")?.addEventListener("click", () => fetchCommandChat(true));
document.querySelectorAll(".chat-prompt-btn").forEach((btn) => {
  btn.addEventListener("click", () => sendCommandChat(btn.dataset.prompt));
});
byId("run-agents-btn")?.addEventListener("click", runLiveAgents);
byId("auto-trade-btn")?.addEventListener("click", toggleAutoTrade);
byId("bridge-status-btn")?.addEventListener("click", toggleBridgeStatus);
byId("run-manager-btn")?.addEventListener("click", runManualTradeManager);
byId("close-all-btn")?.addEventListener("click", () => closePositionByTicket(0, true));
byId("debate-exec-mt5-btn")?.addEventListener("click", executeDebatePassTrade);
byId("debate-open-risk-btn")?.addEventListener("click", openDebatePlanInRiskManager);
byId("terminal-modal")?.addEventListener("show.bs.modal", () => {
  byId("terminal-mode").value = snapshot?.terminal_mode ?? "DEMO";
  byId("terminal-message").hidden = true;
});
byId("terminal-form")?.addEventListener("submit", (event) => {
  event.preventDefault();
  updateTerminal(byId("terminal-mode").value);
});
byId("disconnect")?.addEventListener("click", () => updateTerminal("disconnect"));
byId("spread-radar-refresh")?.addEventListener("click", loadSpreadRadar);
for (const id of ["spread-radar-filter", "spread-radar-max"]) {
  byId(id)?.addEventListener("input", () => {
    spreadRadarLimit = SPREAD_RADAR_PAGE_SIZE;
    renderSpreadRadar();
  });
}
byId("spread-radar-batch")?.addEventListener("click", () => {
  if (!spreadStructureRequest) loadSpreadStructures(filteredSpreadRows().map((row) => row.symbol));
});
byId("spread-radar-cancel")?.addEventListener("click", () => spreadStructureRequest?.abort());
byId("spread-radar-more")?.addEventListener("click", () => {
  spreadRadarLimit += SPREAD_RADAR_PAGE_SIZE;
  renderSpreadRadar();
});
byId("theme-toggle")?.addEventListener("click", () => {
  const theme = document.documentElement.dataset.bsTheme === "dark" ? "light" : "dark";
  localStorage.setItem("nexus-ui-theme", theme);
  setTheme(theme);
});
document.querySelector(".period-choices")?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-period]");
  if (!button || !snapshot?.connected) return;
  period = button.dataset.period;
  document.querySelectorAll("[data-period]").forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
  refresh(true);
});
byId("reset-chart")?.addEventListener("click", () => {
  window.Plotly?.relayout(byId("candle-chart"), {"xaxis.autorange": true, "yaxis.autorange": true});
});
byId("watch-modal")?.addEventListener("show.bs.modal", async () => {
  watchDraft = new Set(snapshot?.watch ?? []);
  catalog = [];
  byId("symbol-search").value = "";
  byId("save-watch").disabled = true;
  text("watch-count", "Cargando símbolos…");
  byId("symbol-options").replaceChildren();
  try {
    const data = await api("/api/symbols");
    catalog = data.symbols;
    drawCatalog();
    byId("save-watch").disabled = !catalog.length;
  } catch {
    text("watch-count", "No se pudieron cargar los símbolos de MT5.");
  }
});
byId("symbol-search")?.addEventListener("input", drawCatalog);
byId("save-watch")?.addEventListener("click", () => {
  watch = [...watchDraft];
  bootstrap.Modal.getInstance(byId("watch-modal"))?.hide();
  refresh(true);
});

setTheme(localStorage.getItem("nexus-ui-theme") || "light");
renderRoute();
fetchAiIntelligence(false);
fetchPnlCalendar(true);
fetchBridgeStatus();
setInterval(() => { if (!document.hidden) refresh(); }, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
if (byId("candle-chart")) {
  new ResizeObserver(([entry]) => {
    const chart = entry.target;
    if (entry.contentRect.width > 0 && chart.data) window.Plotly?.Plots?.resize(chart).catch(() => {});
  }).observe(byId("candle-chart"));
}
