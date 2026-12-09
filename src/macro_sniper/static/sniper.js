(() => {
  let timeframe = "M5";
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

  function renderPriceChart(chart) {
    const el = $("price-chart");
    if (!chart || !chart.connected || !chart.candles || !chart.candles.length) {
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
        name: chart.symbol || "XAUUSD",
        increasing: { line: { color: "#10b981" } },
        decreasing: { line: { color: "#ef4444" } },
      },
      { type: "scatter", mode: "lines", x, y: c.map((r) => r.ema9), name: "EMA 9", line: { color: "#38bdf8", width: 1.4 } },
      { type: "scatter", mode: "lines", x, y: c.map((r) => r.ema21), name: "EMA 21", line: { color: "#fbbf24", width: 1.5 } },
      { type: "scatter", mode: "lines", x, y: c.map((r) => r.vwap), name: "VWAP", line: { color: "#c084fc", width: 1.5, dash: "dot" } },
    ];

    const shapes = [];
    const lv = chart.levels || {};
    const addLine = (val, color, dash = "solid") => {
      if (typeof val === "number" && Number.isFinite(val)) {
        shapes.push({ type: "line", xref: "paper", x0: 0, x1: 1, y0: val, y1: val, line: { color, width: 1.4, dash } });
      }
    };
    addLine(lv.optimal_sl, "#ef4444", "dash");
    addLine(lv.target_1_to_2, "#fbbf24", "dot");
    addLine(lv.optimal_tp, "#10b981", "dash");
    addLine(lv.pre_news_high, "#f59e0b", "dot");
    addLine(lv.pre_news_low, "#38bdf8", "dot");

    Plotly.react(
      el,
      traces,
      {
        paper_bgcolor: "rgba(0,0,0,0)",
        plot_bgcolor: "#071018",
        font: { color: "#cbd5e1", size: 11 },
        margin: { l: 42, r: 16, t: 10, b: 26 },
        xaxis: { rangeslider: { visible: false }, gridcolor: "#162434" },
        yaxis: { gridcolor: "#162434", side: "right" },
        legend: { orientation: "h", y: 1.08 },
        shapes,
      },
      { responsive: true, displayModeBar: false }
    );
  }

  function renderLeadLagChart(curve) {
    const el = $("leadlag-chart");
    if (!curve || !curve.times || !curve.times.length) {
      el.innerHTML = `<div class="d-flex h-100 align-items-center justify-content-center text-secondary">Curva Lead-Lag DXY+US10Y vs Oro lista al conectar MT5.</div>`;
      return;
    }
    const traces = [
      {
        type: "scatter",
        mode: "lines",
        x: curve.times,
        y: curve.fair_gold_z,
        name: "Valor Justo Macro (-DXY -US10Y)",
        line: { color: "#10b981", width: 2.2 },
      },
      {
        type: "scatter",
        mode: "lines",
        x: curve.times,
        y: curve.gold_z,
        name: "Impulso Real XAUUSD",
        line: { color: "#fbbf24", width: 2.0 },
      },
      {
        type: "bar",
        x: curve.times,
        y: curve.gap_sigma,
        name: "Brecha Lead-Lag (σ)",
        marker: {
          color: (curve.gap_sigma || []).map((v) => (v >= 1.05 ? "rgba(16,185,129,0.55)" : v <= -1.05 ? "rgba(239,68,68,0.55)" : "rgba(148,163,184,0.22)")),
        },
      },
    ];
    Plotly.react(
      el,
      traces,
      {
        paper_bgcolor: "rgba(0,0,0,0)",
        plot_bgcolor: "#071018",
        font: { color: "#cbd5e1", size: 11 },
        margin: { l: 42, r: 16, t: 8, b: 24 },
        xaxis: { gridcolor: "#162434" },
        yaxis: { gridcolor: "#162434", title: "Z-Score (σ)", side: "right" },
        legend: { orientation: "h", y: 1.12 },
      },
      { responsive: true, displayModeBar: false }
    );
  }

  function renderState(st) {
    latestState = st;
    const conn = Boolean(st.connected);
    $("conn-pill").className = `pill ${conn ? "pill-on" : "pill-off"}`;
    $("conn-label").textContent = conn ? `MT5 ${st.mode} · XAUUSD` : "Sin conexión MT5";

    const tel = st.telemetry || {};
    $("telemetry-pill").textContent = `Radar 2.0s · Scan ${tel.last_scan_ms || 0} ms · Guardián ${tel.last_pulse_ms || 0} ms`;

    const acct = st.account || {};
    const ccy = acct.currency || "";
    $("kpi-balance").textContent = acct.balance !== undefined ? `${acct.balance.toFixed(2)} ${ccy}` : "—";
    $("kpi-mode").textContent = conn ? `Cuenta #${acct.login || ""} · ${acct.server || ""}` : "Sin cuenta activa";
    $("kpi-equity").textContent = acct.equity !== undefined ? `${acct.equity.toFixed(2)} ${ccy}` : "—";
    $("kpi-profit").textContent = acct.floating_profit !== undefined ? `Flotante: ${acct.floating_profit >= 0 ? "+" : ""}${acct.floating_profit.toFixed(2)} ${ccy}` : "Flotante: 0.00";

    const ll = st.lead_lag || {};
    const plan = st.entry_plan || {};
    const comm = st.committee || {};
    const micro = st.microstructure || {};

    const gap = Number(ll.lead_lag_gap_sigma || 0);
    const press = Number(ll.macro_fair_pressure || 0);
    $("kpi-gap").textContent = `${gap >= 0 ? "+" : ""}${gap.toFixed(2)}σ`;
    $("kpi-gap").className = `kpi-val ${gap >= 1.05 ? "text-emerald" : gap <= -1.05 ? "text-danger" : "text-warning"}`;
    $("kpi-div-state").textContent = ll.divergence_state || "NEUTRAL_EQUILIBRIUM";

    $("kpi-pressure").textContent = `${press >= 0 ? "+" : ""}${press.toFixed(1)} / 100`;
    $("kpi-verdict").textContent = `Veredicto: ${comm.verdict || "HOLD"} (${comm.macro_score || 0}/100)`;

    $("m-dxy-z").textContent = ll.dxy_z_3m !== undefined ? `${ll.dxy_z_3m >= 0 ? "+" : ""}${ll.dxy_z_3m}σ` : "—";
    $("m-dxy-src").textContent = ll.dxy_source || "Fuente: —";
    $("m-yield-z").textContent = ll.yield_z_3m !== undefined ? `${ll.yield_z_3m >= 0 ? "+" : ""}${ll.yield_z_3m}σ` : "—";
    $("m-us10y").textContent = ll.us10y_yield_pct ? `US10Y: ${ll.us10y_yield_pct}% (${ll.us10y_change_pct >= 0 ? "+" : ""}${ll.us10y_change_pct}%)` : "Proxy USDJPY MT5";
    $("m-vix").textContent = ll.vix_level ? `${ll.vix_level}` : "—";
    $("m-vix-reg").textContent = `Régimen: ${ll.vix_regime || "NORMAL"}`;
    $("m-gold-z").textContent = ll.gold_z_3m !== undefined ? `${ll.gold_z_3m >= 0 ? "+" : ""}${ll.gold_z_3m}σ / ${ll.gold_z_5m || 0}σ` : "—";
    $("m-gold-px").textContent = `XAUUSD: ${micro.current_price ?? "—"}`;
    $("m-setup").textContent = plan.setup_name || "WAIT_MACRO_DIVERGENCE";
    $("m-sltp").textContent = plan.optimal_sl ? `SL ${plan.optimal_sl} · TP ${plan.optimal_tp}` : "SL / TP: —";
    $("m-ab").textContent = micro.price_a && micro.price_b ? `${micro.price_a} → ${micro.price_b}` : "—";
    $("m-magnet").textContent = `Imán: ${micro.magnet_label || "—"}`;

    $("narrative-bar").textContent = `🎯 ${ll.narrative_es || "Esperando datos en vivo de XAUUSD + Canasta DXY + Tasas…"}`;

    const ev = st.event_context || {};
    if ($("ev-title")) {
      $("ev-title").textContent = ev.event_title ? `${ev.event_title}` : "Calendario Macro en Vigilancia";
      $("ev-phase").textContent = ev.phase_label_es || "Sin choque macro inmediato";
      $("ev-badge").className = `badge me-2 ${ev.active ? "bg-danger text-white" : "bg-warning text-dark"}`;
      $("ev-badge").textContent = ev.active ? `ACTIVO · ${ev.phase || "EVENTO"}` : "MODO EVENTO FOMC / CPI";
      const bx = ev.box;
      $("ev-box").textContent = bx ? `[${bx.low} – ${bx.high}]` : "Se traza T-15m";
      const spOk = ev.spread_ok !== false;
      $("ev-spread").textContent = ev.spread_pips !== undefined ? `${Number(ev.spread_pips).toFixed(2)}p (${spOk ? "OK" : "BLOQUEADO"})` : "—";
      $("ev-spread").className = spOk ? "text-emerald" : "text-danger";
      const sig = ev.signal || {};
      $("ev-trigger").textContent = sig.approved
        ? `${sig.action} · ${sig.setup_name} (${sig.certainty_score}%)`
        : (ev.active ? "Esperando confirmación >= 88%" : "En guardia");
      $("ev-trigger").className = sig.approved ? "text-emerald" : "text-info";
    }

    if (st.profile && document.activeElement !== $("profile-select")) {
      $("profile-select").value = st.profile;
    }
    if (st.risk_pct && document.activeElement !== $("risk-select")) {
      $("risk-select").value = String(Number(st.risk_pct).toFixed(1));
    }
    $("btn-auto").className = `btn btn-sm ${st.auto_trade ? "btn-warning" : "btn-outline-warning"}`;
    $("auto-label").textContent = st.auto_trade ? "Piloto Macro: ACTIVO" : "Piloto Macro: PAUSA";

    const positions = st.open_positions || [];
    $("positions-box").innerHTML = positions.length
      ? positions
          .map(
            (p) =>
              `<div class="d-flex justify-content-between align-items-center border-bottom border-secondary py-1">
                <span><strong>#${p.ticket}</strong> ${p.symbol} ${p.type} ${p.volume}L · PnL: <strong>${p.profit}</strong></span>
                <button class="btn btn-xs btn-outline-danger py-0 px-2" data-close="${p.ticket}">Cerrar</button>
              </div>`
          )
          .join("")
      : "Sin posiciones abiertas en Oro.";

    $("positions-box").querySelectorAll("[data-close]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          const r = await postJson("/api/sniper/close", { ticket: Number(b.dataset.close) });
          showNotice(r.message, "warning");
          refresh();
        } catch (e) { showNotice(e.message, "danger"); }
      });
    });

    const deb = comm.debate || [];
    $("debate-box").innerHTML = deb.length
      ? deb
          .map((d) => {
            const cls = d.sentiment === "VETO" ? "debate-veto" : d.sentiment === "HOLD" ? "debate-hold" : "";
            return `<div class="debate-item ${cls}"><div><strong>${d.avatar || ""} ${d.agent}</strong> <span class="text-secondary">· ${d.role}</span></div><div>${d.text}</div></div>`;
          })
          .join("")
      : `<div class="text-secondary small">Sin debate aún.</div>`;

    const chat = st.chat_history || [];
    $("chat-box").innerHTML = chat
      .slice(-15)
      .map((c) => `<div class="debate-item"><strong>${c.sender}:</strong> ${c.text}</div>`)
      .join("");

    renderPriceChart(st.chart);
    renderLeadLagChart((st.chart && st.chart.lead_lag_curve) || ll.lead_lag_curve);
  }

  async function refresh() {
    try {
      const res = await fetch(`/api/sniper/state?period=${encodeURIComponent(timeframe)}`);
      const data = await res.json();
      renderState(data);
    } catch (_) {}
  }

  $("btn-demo").addEventListener("click", async () => {
    try {
      const r = await postJson("/api/terminal", { mode: "DEMO" });
      showNotice(r.message, "success");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-real").addEventListener("click", async () => {
    try {
      const r = await postJson("/api/terminal", { mode: "REAL" });
      showNotice(r.message, "success");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("profile-select").addEventListener("change", async () => {
    try {
      const r = await postJson("/api/sniper/profile", { profile: $("profile-select").value });
      showNotice(r.message, "info");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("risk-select").addEventListener("change", async () => {
    try {
      const r = await postJson("/api/sniper/auto_trade", { enabled: Boolean(latestState && latestState.auto_trade), risk_pct: Number($("risk-select").value) });
      showNotice(r.message, "info");
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-auto").addEventListener("click", async () => {
    try {
      const next = !(latestState && latestState.auto_trade);
      const r = await postJson("/api/sniper/auto_trade", { enabled: next, risk_pct: Number($("risk-select").value) });
      showNotice(r.message, "warning");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-scan").addEventListener("click", async () => {
    try {
      await postJson("/api/sniper/scan", {});
      showNotice("Escaneo Lead-Lag completado.", "info");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  $("btn-close-all").addEventListener("click", async () => {
    try {
      const r = await postJson("/api/sniper/close", { all: true });
      showNotice(r.message, "danger");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  async function fire(action) {
    try {
      const r = await postJson("/api/sniper/execute", { action, risk_pct: Number($("risk-select").value) });
      showNotice(`Disparo Macro #${r.ticket}: ${r.symbol} ${r.action} ${r.volume} lotes.`, "success");
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  }

  $("btn-buy").addEventListener("click", () => fire("BUY"));
  $("btn-auto-fire").addEventListener("click", () => fire("AUTO"));
  $("btn-sell").addEventListener("click", () => fire("SELL"));

  $("tf-group").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      timeframe = btn.dataset.tf;
      $("tf-group").querySelectorAll("button").forEach((b) => {
        b.className = `btn ${b === btn ? "btn-emerald active" : "btn-outline-secondary"}`;
      });
      refresh();
    });
  });

  $("chat-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const inp = $("chat-input");
    const msg = inp.value.trim();
    if (!msg) return;
    inp.value = "";
    try {
      await postJson("/api/sniper/chat", { message: msg });
      refresh();
    } catch (e) { showNotice(e.message, "danger"); }
  });

  refresh();
  setInterval(refresh, 1500);
})();
