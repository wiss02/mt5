(() => {
  const focusSymbol = "XAUUSD";
  let timeframe = "M1";
  let latestState = null;

  const $ = (id) => document.getElementById(id);

  function showNotice(msg, kind = "info") {
    const el = $("alert-banner");
    el.className = `alert alert-${kind} py-2 px-3 mb-3`;
    el.textContent = msg;
    el.classList.remove("d-none");
    setTimeout(() => el.classList.add("d-none"), 5000);
  }

  async function postJson(url, body = {}) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || data.message || "Error HTTP");
    return data;
  }

  function renderChart(chart) {
    const el = $("hft-chart");
    if (!chart || !chart.connected || !chart.candles || chart.candles.length === 0) {
      el.innerHTML = `<div class="d-flex h-100 align-items-center justify-content-center text-secondary">Conecta MetaTrader 5 para graficar XAUUSD (${timeframe}).</div>`;
      return;
    }
    const c = chart.candles;
    const x = c.map((r) => r.time);
    const traces = [
      {
        type: "candlestick",
        x,
        open: c.map((r) => r.open),
        high: c.map((r) => r.high),
        low: c.map((r) => r.low),
        close: c.map((r) => r.close),
        name: chart.broker_symbol || focusSymbol,
        increasing: { line: { color: "#10b981" } },
        decreasing: { line: { color: "#ef4444" } },
      },
      { type: "scatter", mode: "lines", x, y: c.map((r) => r.ema9), name: "EMA 9", line: { color: "#38bdf8", width: 1.4 } },
      { type: "scatter", mode: "lines", x, y: c.map((r) => r.ema21), name: "EMA 21", line: { color: "#f59e0b", width: 1.5 } },
      { type: "scatter", mode: "lines", x, y: c.map((r) => r.vwap), name: "VWAP", line: { color: "#c084fc", width: 1.6, dash: "dot" } },
    ];

    const shapes = [];
    const lv = chart.levels || {};
    const addLine = (val, color, dash = "solid") => {
      if (typeof val === "number" && Number.isFinite(val)) {
        shapes.push({
          type: "line",
          xref: "paper",
          x0: 0,
          x1: 1,
          y0: val,
          y1: val,
          line: { color, width: 1.3, dash },
        });
      }
    };
    addLine(lv.optimal_sl, "#ef4444", "dash");
    addLine(lv.target_1_to_2, "#f59e0b", "dot");
    addLine(lv.optimal_tp, "#10b981", "dash");
    addLine(lv.price_b, "#38bdf8", "dashdot");

    Plotly.react(
      el,
      traces,
      {
        paper_bgcolor: "#111927",
        plot_bgcolor: "#0b1220",
        font: { color: "#cbd5e1", size: 11 },
        margin: { l: 48, r: 16, t: 10, b: 28 },
        xaxis: { rangeslider: { visible: false }, gridcolor: "#1e293b" },
        yaxis: { gridcolor: "#1e293b", side: "right" },
        legend: { orientation: "h", y: 1.06 },
        shapes,
      },
      { responsive: true, displayModeBar: false }
    );
  }

  function renderGoldCards(state, asset) {
    const micro = (asset && asset.microstructure) || {};
    const macro = state.macro_snapshot || {};
    const dxy = macro.dxy || {};
    const us10y = macro.us10y || {};
    const vix = macro.vix || {};

    $("gold-vwap").textContent = micro.vwap_m1 ?? "—";
    $("gold-poc").textContent = `Micro-POC: ${micro.micro_poc ?? "—"}`;
    $("gold-pdh").textContent = `PDH: ${micro.pdh ?? "—"}`;
    $("gold-pdl").textContent = `PDL: ${micro.pdl ?? "—"}`;

    $("gold-dxy").textContent = dxy.price ? `${dxy.price} (${dxy.change_pct >= 0 ? "+" : ""}${dxy.change_pct}%)` : "—";
    $("gold-dxy-eff").textContent = `Efecto Oro: ${dxy.gold_effect || "NEUTRAL"}`;
    $("gold-us10y").textContent = us10y.yield_pct ? `${us10y.yield_pct}%` : "—";
    $("gold-us10y-eff").textContent = `Tendencia: ${us10y.trend || "FLAT"}`;
    $("gold-vix").textContent = vix.level ? `${vix.level}` : "—";
    $("gold-vix-reg").textContent = `Régimen: ${vix.regime || "NORMAL"}`;

    if (asset && asset.price_a !== undefined && asset.price_b !== undefined) {
      $("gold-ab").textContent = `${asset.price_a} → ${asset.price_b}`;
      $("gold-magnet").textContent = `Imán: ${asset.magnet_label || "Intradía"}`;
    } else {
      $("gold-ab").textContent = "—";
      $("gold-magnet").textContent = "Imán: —";
    }
  }

  function renderSelectedAsset(state) {
    const assets = state.assets || [];
    const asset = assets[0];
    renderGoldCards(state, asset);
    if (!asset) return;

    const bSym = asset.broker_symbol || focusSymbol;
    const sel = $("symbol-select");
    sel.innerHTML = `<option value="XAUUSD" selected>${bSym} (Exclusivo Oro)</option>`;

    $("chart-title").textContent = `${bSym} (Oro) · ${timeframe}`;
    $("chart-narrative").textContent = asset.price_narrative_es || "Analizando flujo de órdenes en Oro…";

    const flow = asset.tick_flow || {};
    const delta = Number(flow.tick_delta_pct || 0);
    $("tick-delta-lbl").textContent = `${delta >= 0 ? "+" : ""}${delta.toFixed(1)}%`;
    $("tps-lbl").textContent = `${Number(flow.ticks_per_sec || 0).toFixed(2)}/s (${Number(flow.velocity_ratio || 0).toFixed(2)}x)`;
    $("abs-state-lbl").textContent = flow.summary_es || flow.absorption_state || "—";

    const pct = Math.max(5, Math.min(95, 50 + delta / 2));
    const bar = $("delta-bar");
    bar.style.width = `${pct}%`;
    bar.className = `progress-bar ${delta >= 12 ? "bg-success" : delta <= -12 ? "bg-danger" : "bg-info"}`;

    const plan = asset.entry_plan || {};
    const micro = asset.microstructure || {};
    $("p-entry").textContent = plan.entry_price ?? asset.current_price ?? "—";
    $("p-sl").textContent = plan.optimal_sl ?? "—";
    $("p-lock").textContent = plan.target_1_to_2 ?? "—";
    $("p-tp").textContent = plan.optimal_tp ?? "—";
    $("p-lot").textContent = plan.recommended_lot ?? "—";
    $("p-range").textContent = micro.range_pos_pct !== undefined ? `${micro.range_pos_pct}%` : "—";

    const debate = (asset.committee && asset.committee.debate) || [];
    $("debate-box").innerHTML = debate.length
      ? debate
          .map((d) => {
            const cls = d.sentiment === "VETO" ? "msg-veto" : d.sentiment === "APPROVED" ? "msg-ok" : "";
            return `<div class="msg-item ${cls}"><div><strong>${d.avatar || ""} ${d.agent}</strong> <span class="text-secondary">· ${d.role}</span></div><div>${d.text}</div></div>`;
          })
          .join("")
      : `<div class="text-secondary">Sin debate para XAUUSD todavía.</div>`;
  }

  function renderState(state) {
    latestState = state;
    const conn = Boolean(state.connected);
    const pill = $("conn-pill");
    pill.className = `pill ${conn ? "pill-on" : "pill-off"}`;
    $("conn-label").textContent = conn ? `MT5 ${state.mode} · XAUUSD` : "Sin conexión MT5";

    const tel = state.telemetry || {};
    $("telemetry-pill").textContent = `${tel.pulse_hz || 5} Hz · Pulso ${tel.last_pulse_ms || 0} ms · Scan ${tel.last_scan_ms || 0} ms`;

    const acct = state.account || {};
    const ccy = acct.currency || "";
    $("kpi-balance").textContent = acct.balance !== undefined ? `${acct.balance.toFixed(2)} ${ccy}` : "—";
    $("kpi-equity").textContent = acct.equity !== undefined ? `${acct.equity.toFixed(2)} ${ccy}` : "—";
    $("kpi-profit").textContent = acct.floating_profit !== undefined ? `${acct.floating_profit >= 0 ? "+" : ""}${acct.floating_profit.toFixed(2)} ${ccy}` : "—";
    $("kpi-margin").textContent = acct.free_margin !== undefined ? `${acct.free_margin.toFixed(2)} ${ccy}` : "—";
    $("kpi-mode").textContent = conn ? `Cuenta #${acct.login || ""} · ${acct.server || ""}` : "Sin cuenta activa";
    $("kpi-session").textContent = (state.session && state.session.label) || "Sesión";

    const positions = state.open_positions || [];
    $("kpi-pos-count").textContent = `${positions.length} posiciones abiertas`;

    const autoBtn = $("btn-auto");
    autoBtn.className = `btn btn-sm ${state.auto_trade ? "btn-warning" : "btn-outline-warning"}`;
    $("auto-label").textContent = state.auto_trade ? "Piloto HFT: ACTIVO" : "Piloto HFT: PAUSA";
    if (state.risk_pct) $("risk-select").value = String(Number(state.risk_pct).toFixed(1));

    const assets = state.assets || [];
    const tbody = $("radar-body");
    if (!assets.length) {
      tbody.innerHTML = `<tr><td colspan="10" class="text-center text-secondary py-3">Esperando primer escaneo de XAUUSD…</td></tr>`;
    } else {
      tbody.innerHTML = assets
        .map((a) => {
          const fl = a.tick_flow || {};
          const mc = a.microstructure || {};
          const v = a.verdict || "HOLD";
          const vCls = v === "BUY" ? "bg-success" : v === "SELL" ? "bg-danger" : "bg-secondary";
          const delta = Number(fl.tick_delta_pct || 0);
          return `<tr class="radar-row active-row">
            <td><strong>${a.broker_symbol || a.symbol}</strong></td>
            <td>${a.current_price ?? "—"}</td>
            <td>${a.spread_pips ?? "—"}</td>
            <td>${fl.ticks_per_sec ?? 0}</td>
            <td class="${delta >= 12 ? "text-success" : delta <= -12 ? "text-danger" : "text-secondary"}">${delta >= 0 ? "+" : ""}${delta}%</td>
            <td><span class="badge bg-dark border border-secondary">${fl.absorption_state || "—"}</span></td>
            <td>${mc.range_pos_pct !== undefined ? mc.range_pos_pct + "%" : "—"}</td>
            <td>${a.price_a ?? "—"} &rarr; <strong>${a.price_b ?? "—"}</strong> <small class="text-secondary">(${a.magnet_label || ""})</small></td>
            <td><strong>${a.hft_score ?? 0}</strong>/100</td>
            <td><span class="badge ${vCls}">${v}</span></td>
          </tr>`;
        })
        .join("");
    }

    const managed = state.managed_positions || {};
    const posBox = $("positions-box");
    if (!positions.length) {
      posBox.innerHTML = "Sin posiciones abiertas.";
    } else {
      posBox.innerHTML = positions
        .map((p) => {
          const m = managed[`${acct.login}:${p.ticket}`] || managed[String(p.ticket)] || {};
          const phase = m.protected_at_1_to_2
            ? "CANDADO 1:2"
            : m.near_1_2_locked
            ? "ESCUDO 1:1"
            : m.breakeven_locked
            ? "BREAKEVEN"
            : "FASE 0";
          return `<div class="msg-item d-flex justify-content-between align-items-center">
            <div>
              <strong>#${p.ticket} ${p.symbol} ${p.type}</strong> (${p.volume} lotes) · <span class="badge bg-info text-dark">${phase}</span><br>
              <span>Entrada: ${p.price_open} | SL: ${p.sl} | TP: ${p.tp} | R: ${m.current_rr ?? "0"}R | PnL: <strong class="${p.profit >= 0 ? "text-success" : "text-danger"}">${p.profit}</strong></span>
            </div>
            <button class="btn btn-outline-danger btn-sm close-pos-btn" data-ticket="${p.ticket}">Cerrar</button>
          </div>`;
        })
        .join("");

      posBox.querySelectorAll(".close-pos-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await postJson("/api/hft/close", { ticket: Number(btn.dataset.ticket) });
            showNotice(res.message, "success");
            refresh();
          } catch (e) {
            showNotice(e.message, "danger");
          }
        });
      });
    }

    const evs = state.recent_events || [];
    $("events-box").innerHTML = evs.length
      ? evs.map((e) => `<div class="msg-item"><small class="text-secondary">[${e.timestamp}]</small> ${e.message}</div>`).join("")
      : `<div class="text-secondary">Sin eventos todavía.</div>`;

    const chat = state.chat_history || [];
    $("chat-box").innerHTML = chat.length
      ? chat.slice(-15).map((c) => `<div class="msg-item"><strong>${c.sender || "Sistema"}:</strong> ${c.text || ""}</div>`).join("")
      : `<div class="text-secondary">Sala de Mando lista.</div>`;

    renderSelectedAsset(state);
    if ($("strategy-select") && state.strategy_version && document.activeElement !== $("strategy-select")) {
      $("strategy-select").value = state.strategy_version;
    }
    renderChart(state.chart);
  }

  async function refresh() {
    try {
      const res = await fetch(`/api/hft/state?symbol=${encodeURIComponent(focusSymbol)}&period=${encodeURIComponent(timeframe)}`);
      const data = await res.json();
      renderState(data);
    } catch (e) {
      // Silencioso en polling rápido
    }
  }

  $("btn-demo").addEventListener("click", async () => {
    try {
      const res = await postJson("/api/terminal", { mode: "DEMO" });
      showNotice(res.message, "success");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-real").addEventListener("click", async () => {
    try {
      const res = await postJson("/api/terminal", { mode: "REAL" });
      showNotice(res.message, "success");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-auto").addEventListener("click", async () => {
    try {
      const next = !(latestState && latestState.auto_trade);
      const res = await postJson("/api/hft/auto_trade", { enabled: next, risk_pct: Number($("risk-select").value) });
      showNotice(res.message, "warning");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  if ($("strategy-select")) {
    $("strategy-select").addEventListener("change", async () => {
      try {
        const res = await postJson("/api/hft/strategy", { version: $("strategy-select").value });
        showNotice(res.message, "info");
        refresh();
      } catch (e) { showNotice(e.message, "danger"); }
    });
  }

  $("risk-select").addEventListener("change", async () => {
    try {
      const res = await postJson("/api/hft/auto_trade", { enabled: Boolean(latestState && latestState.auto_trade), risk_pct: Number($("risk-select").value) });
      showNotice(res.message, "info");
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-scan").addEventListener("click", async () => {
    try {
      await postJson("/api/hft/scan", {});
      showNotice("Escaneo HFT de XAUUSD completado.", "info");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-close-all").addEventListener("click", async () => {
    try {
      const res = await postJson("/api/hft/close", { all: true });
      showNotice(res.message, "danger");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("tf-group").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      timeframe = btn.dataset.tf;
      $("tf-group").querySelectorAll("button").forEach((b) => {
        b.className = `btn ${b === btn ? "btn-info active" : "btn-outline-secondary"}`;
      });
      refresh();
    });
  });

  async function fireTrade(action) {
    try {
      const res = await postJson("/api/hft/execute", {
        symbol: focusSymbol,
        action,
        risk_pct: Number($("risk-select").value),
      });
      showNotice(`Orden #${res.ticket} abierta en ORO: ${res.symbol} ${res.action} ${res.volume} lotes.`, "success");
      refresh();
    } catch (e) {
      showNotice(e.message, "danger");
    }
  }

  $("btn-buy").addEventListener("click", () => fireTrade("BUY"));
  $("btn-sell").addEventListener("click", () => fireTrade("SELL"));
  $("btn-auto-exec").addEventListener("click", () => fireTrade("AUTO"));

  $("chat-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const inp = $("chat-input");
    const msg = inp.value.trim();
    if (!msg) return;
    inp.value = "";
    try {
      await postJson("/api/hft/chat", { message: msg });
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  refresh();
  setInterval(refresh, 1000);
})();
