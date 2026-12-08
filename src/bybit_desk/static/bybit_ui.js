let LAST_STATE = {};
let LAST_FOCUS = {};
let SELECTED_SYMBOL = "";
let CURRENT_TF = "M5";
let FOLLOW_LEADER = true;
let NOTIFS_ENABLED = true;
let LAST_NOTIF_ID = -1;
let AUDIO_CTX = null;

async function apiPost(path, body = {}) {
  const r = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)
  });
  return await r.json();
}

function fmtPx(px) {
  const n = Number(px || 0);
  if (!Number.isFinite(n) || n === 0) return '0.00';
  if (n >= 1000) return n.toFixed(2);
  if (n >= 10) return n.toFixed(3);
  if (n >= 1) return n.toFixed(4);
  return n.toFixed(5);
}

function fmtUsd(val) {
  const n = Math.abs(Number(val || 0));
  if (n >= 1e9) return `$${(n / 1e9).toFixed(2)}B`;
  if (n >= 1e6) return `$${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `$${(n / 1e3).toFixed(1)}K`;
  return `$${n.toFixed(0)}`;
}

function playQuantumChime(sev) {
  if (!NOTIFS_ENABLED) return;
  try {
    if (!AUDIO_CTX) AUDIO_CTX = new (window.AudioContext || window.webkitAudioContext)();
    if (AUDIO_CTX.state === 'suspended') AUDIO_CTX.resume();
    const osc = AUDIO_CTX.createOscillator();
    const gain = AUDIO_CTX.createGain();
    osc.type = sev === 'EXECUTION' ? 'triangle' : 'sine';
    const f0 = sev === 'EXECUTION' ? 880 : (sev === 'SIGNAL' ? 740 : 587);
    osc.frequency.setValueAtTime(f0, AUDIO_CTX.currentTime);
    osc.frequency.exponentialRampToValueAtTime(f0 * 1.25, AUDIO_CTX.currentTime + 0.16);
    gain.gain.setValueAtTime(0.07, AUDIO_CTX.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, AUDIO_CTX.currentTime + 0.32);
    osc.connect(gain);
    gain.connect(AUDIO_CTX.destination);
    osc.start();
    osc.stop(AUDIO_CTX.currentTime + 0.34);
  } catch (e) {}
}

function toggleNotifications() {
  NOTIFS_ENABLED = !NOTIFS_ENABLED;
  const b = document.getElementById('btnNotif');
  if (b) {
    b.innerHTML = NOTIFS_ENABLED
      ? '<i class="bi bi-bell-fill me-1"></i>Sonar: ON'
      : '<i class="bi bi-bell-slash me-1"></i>Sonar: OFF';
    b.className = `btn btn-sm ${NOTIFS_ENABLED ? 'btn-outline-info' : 'btn-outline-secondary'}`;
  }
  if (NOTIFS_ENABLED) {
    playQuantumChime('SIGNAL');
    if ('Notification' in window && Notification.permission === 'default') {
      Notification.requestPermission();
    }
  }
}

function spawnToast(n) {
  if (!NOTIFS_ENABLED) return;
  const box = document.getElementById('toastBox');
  if (!box) return;
  const el = document.createElement('div');
  el.className = `q-toast sev-${n.severity || 'INFO'}`;
  el.onclick = () => { if (n.symbol && n.symbol !== 'BYBIT') selectCoin(n.symbol); el.remove(); };
  el.innerHTML = `<div class="fw-bold text-white mb-1" style="font-size:0.8rem;">${n.title || n.symbol}</div><div style="font-size:0.75rem;color:#cbd5e1;">${n.message || ''}</div>`;
  box.prepend(el);
  setTimeout(() => { if (el.parentNode) el.remove(); }, 8000);
  playQuantumChime(n.severity);
  if ('Notification' in window && Notification.permission === 'granted') {
    try { new Notification(n.title || 'Nexus Bybit v5+', { body: n.message || '' }); } catch (e) {}
  }
}

function selectCoin(sym) {
  if (!sym) return;
  SELECTED_SYMBOL = sym;
  FOLLOW_LEADER = false;
  updateFollowBtn();
  renderHeatmapAndTable();
  refreshFocus();
}

function toggleFollowAi() {
  FOLLOW_LEADER = !FOLLOW_LEADER;
  updateFollowBtn();
  if (FOLLOW_LEADER) refreshFocus();
}

function updateFollowBtn() {
  const b = document.getElementById('btnFollow');
  if (!b) return;
  b.innerHTML = FOLLOW_LEADER
    ? '<i class="bi bi-crosshair me-1"></i>Auto-Foco'
    : `<i class="bi bi-pin-angle-fill me-1"></i>${SELECTED_SYMBOL}`;
  b.className = `btn btn-sm ${FOLLOW_LEADER ? 'btn-info text-dark fw-bold' : 'btn-outline-warning fw-bold'}`;
}

function setTimeframe(tf) {
  CURRENT_TF = tf;
  document.querySelectorAll('#tfGroup button').forEach(btn => {
    const active = btn.textContent.trim() === tf;
    btn.className = active ? 'btn btn-info text-dark fw-bold' : 'btn btn-outline-secondary';
  });
  refreshFocus();
}

async function changeEngineMode(val) {
  if (val === 'PURE_MATH') {
    await apiPost('/api/bybit/controls', {ai_ambush_enabled: false});
  } else if (val === 'GEMINI_AI') {
    await apiPost('/api/bybit/controls', {ai_ambush_enabled: true, ai_provider_mode: 'GEMINI_ONLY'});
  } else if (val === 'CLAUDE_AI') {
    await apiPost('/api/bybit/controls', {ai_ambush_enabled: true, ai_provider_mode: 'HYBRID_CLAUDE'});
  }
  refreshState();
}

function renderHeatmapAndTable() {
  const radar = LAST_STATE.radar || [];
  const strip = document.getElementById('heatmapStrip');
  if (strip) {
    strip.innerHTML = radar.map(d => {
      const sym = d.symbol;
      const shortSym = sym.replace('USDT', '');
      const chg = Number(d.change_24h_pct || 0);
      const sc = Number(d.quant_score || 0);
      const isSel = sym === SELECTED_SYMBOL;
      const isHot = d.math_approved && sc >= 76;
      const act = d.candidate_action || 'HOLD';
      const actColor = d.is_accumulation_chop ? '#f59e0b' : (act === 'LONG' ? '#10b981' : (act === 'SHORT' ? '#f43f5e' : '#64748b'));

      return `<div class="hm-tile ${isSel ? 'active' : ''} ${isHot ? 'hot-signal' : ''}" onclick="selectCoin('${sym}')">
        <div class="d-flex justify-content-between align-items-center">
          <span class="hm-sym">${shortSym}</span>
          <span class="badge" style="background:${actColor};font-size:0.65rem;">${d.is_accumulation_chop ? 'CAJÓN' : act} ${sc}</span>
        </div>
        <div class="d-flex justify-content-between align-items-center mt-1">
          <span class="hm-px">$${fmtPx(d.live_price)}</span>
          <small class="${chg >= 0 ? 'text-success' : 'text-danger'} fw-bold" style="font-size:0.7rem;">${chg >= 0 ? '+' : ''}${chg.toFixed(1)}%</small>
        </div>
        <div class="hm-bar"><div style="width:${Math.min(100, sc)}%;height:100%;background:${actColor};"></div></div>
      </div>`;
    }).join('');
  }

  const tbR = document.getElementById('tbRadar');
  if (tbR) {
    tbR.innerHTML = radar.map(d => {
      const sym = d.symbol;
      const act = d.candidate_action || 'HOLD';
      const ofi = Number(d.ofi_pct || 0);
      const expR = Number(d.expected_net_r || 0);
      const sz = d.risk_sizing || {};
      const badgeCls = d.is_accumulation_chop ? 'bg-warning text-dark' : (act === 'LONG' ? 'bg-success' : (act === 'SHORT' ? 'bg-danger' : 'bg-secondary'));
      return `<tr onclick="selectCoin('${sym}')" style="cursor:pointer;" class="${sym === SELECTED_SYMBOL ? 'table-active' : ''}">
        <td class="fw-bold">${sym}</td>
        <td>$${fmtPx(d.live_price)}</td>
        <td><span class="${d.change_24h_pct >= 0 ? 'text-success' : 'text-danger'}">${d.change_24h_pct >= 0 ? '+' : ''}${d.change_24h_pct}%</span> <small class="text-secondary">(${fmtUsd(d.turnover_24h_usd)})</small></td>
        <td>${d.regime_es || d.regime} <small class="text-secondary">(H=${d.hurst})</small></td>
        <td class="${ofi >= 8 ? 'text-success' : (ofi <= -8 ? 'text-danger' : '')}">OFI ${ofi >= 0 ? '+' : ''}${ofi.toFixed(1)}% · L2 ${d.whale_pressure_pct}%</td>
        <td>VPIN ${Number(d.vpin || 0).toFixed(2)} · ${Number(d.hawkes_intensity || 1).toFixed(1)}x</td>
        <td><span class="badge ${badgeCls}">${d.is_accumulation_chop ? 'CAJÓN' : act} · ${d.quant_score}</span></td>
        <td>${(Number(d.win_prob || 0) * 100).toFixed(1)}% · <b class="${expR >= 0.3 ? 'text-success' : (expR < 0 ? 'text-danger' : '')}">${expR >= 0 ? '+' : ''}${expR.toFixed(2)}R</b></td>
        <td>${sz.approved ? `${sz.qty_str} ($${sz.notional_usd})` : '—'}</td>
        <td onclick="event.stopPropagation();">
          <button class="btn btn-outline-success btn-sm py-0 px-2" onclick="manualExec('${sym}','LONG')">L</button>
          <button class="btn btn-outline-danger btn-sm py-0 px-2" onclick="manualExec('${sym}','SHORT')">S</button>
        </td>
      </tr>`;
    }).join('');
  }
}

function renderPlotlyTerminal(foc) {
  const candles = foc.candles || [];
  if (!candles.length || typeof Plotly === 'undefined') return;

  const d = foc.dossier || {};
  const ob = foc.orderbook || {};
  const card = foc.ambush_card;
  const openPos = foc.open_position;

  const xs = candles.map(c => c.iso);
  const traceCandle = {
    x: xs,
    open: candles.map(c => c.o),
    high: candles.map(c => c.h),
    low: candles.map(c => c.l),
    close: candles.map(c => c.c),
    type: 'candlestick',
    name: foc.symbol,
    increasing: { line: { color: '#10b981', width: 1.3 }, fillcolor: 'rgba(16, 185, 129, 0.78)' },
    decreasing: { line: { color: '#f43f5e', width: 1.3 }, fillcolor: 'rgba(244, 63, 94, 0.78)' },
    yaxis: 'y'
  };

  const traceEma9 = {
    x: xs, y: candles.map(c => c.ema9),
    type: 'scatter', mode: 'lines', name: 'EMA 9',
    line: { color: '#38bdf8', width: 1.4 }, yaxis: 'y'
  };
  const traceEma21 = {
    x: xs, y: candles.map(c => c.ema21),
    type: 'scatter', mode: 'lines', name: 'EMA 21',
    line: { color: '#f7a600', width: 1.5 }, yaxis: 'y'
  };
  const traceVwap = {
    x: xs, y: candles.map(c => c.vwap),
    type: 'scatter', mode: 'lines', name: 'VWAP',
    line: { color: '#c084fc', width: 1.4, dash: 'dot' }, yaxis: 'y'
  };

  const traceVol = {
    x: xs,
    y: candles.map(c => c.v),
    type: 'bar',
    name: 'Volumen USDT',
    marker: {
      color: candles.map(c => c.c >= c.o ? 'rgba(16, 185, 129, 0.35)' : 'rgba(244, 63, 94, 0.35)')
    },
    yaxis: 'y2'
  };

  const shapes = [];
  const annotations = [];
  const x0 = xs[0], x1 = xs[xs.length - 1];
  const lastPx = candles[candles.length - 1].c;
  const isNear = (p) => p > 0 && Math.abs(p - lastPx) / lastPx < 0.045;

  const addHLine = (price, color, text, dash = 'solid') => {
    const p = Number(price || 0);
    if (!isNear(p)) return;
    shapes.push({
      type: 'line', xref: 'x', yref: 'y',
      x0, x1, y0: p, y1: p,
      line: { color, width: 1.3, dash }
    });
    annotations.push({
      xref: 'paper', yref: 'y', x: 0.01, y: p,
      text, showarrow: false,
      font: { color, size: 10 },
      bgcolor: 'rgba(7, 11, 18, 0.82)'
    });
  };

  if (ob.whale_bid_wall && ob.whale_bid_wall.price) {
    addHLine(ob.whale_bid_wall.price, '#38bdf8', `Muro Compra Ballena ${fmtUsd(ob.whale_bid_wall.usdt)}`, 'dash');
  }
  if (ob.whale_ask_wall && ob.whale_ask_wall.price) {
    addHLine(ob.whale_ask_wall.price, '#fb7185', `Muro Venta Ballena ${fmtUsd(ob.whale_ask_wall.usdt)}`, 'dash');
  }

  const slPx = openPos ? openPos.sl : (d.candidate_action !== 'HOLD' ? d.sl_price : 0);
  const tpPx = openPos ? openPos.tp : (d.candidate_action !== 'HOLD' ? d.tp_price : 0);
  if (slPx) addHLine(slPx, '#f43f5e', `SL -2% ($${fmtPx(slPx)})`, 'dot');
  if (tpPx) addHLine(tpPx, '#10b981', `TP 1:${d.tp_ratio || 2.08} ($${fmtPx(tpPx)})`, 'dot');

  if (card && card.ambush_zone_low && card.ambush_zone_high && isNear(card.ambush_zone_low)) {
    const armed = card.status === 'AMBUSH_ARMED';
    shapes.push({
      type: 'rect', xref: 'x', yref: 'y',
      x0, x1, y0: card.ambush_zone_low, y1: card.ambush_zone_high,
      fillcolor: armed ? 'rgba(16, 185, 129, 0.13)' : 'rgba(244, 63, 94, 0.09)',
      line: { color: armed ? '#10b981' : '#f43f5e', width: 1 }
    });
  }

  const layout = {
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: '#090e19',
    margin: { l: 8, r: 58, t: 10, b: 26 },
    showlegend: true,
    legend: { orientation: 'h', y: 1.04, x: 0, font: { color: '#94a3b8', size: 10 } },
    xaxis: {
      rangeslider: { visible: false },
      gridcolor: 'rgba(148,163,184,0.07)',
      tickfont: { color: '#64748b', size: 10 }
    },
    yaxis: {
      domain: [0.23, 1.0],
      side: 'right',
      gridcolor: 'rgba(148,163,184,0.08)',
      tickfont: { color: '#cbd5e1', size: 10.5 }
    },
    yaxis2: {
      domain: [0.0, 0.19],
      side: 'right',
      gridcolor: 'rgba(148,163,184,0.04)',
      showticklabels: false
    },
    shapes,
    annotations
  };

  Plotly.react('plotlyChart', [traceCandle, traceEma9, traceEma21, traceVwap, traceVol], layout, {
    responsive: true,
    displaylogo: false,
    modeBarButtonsToRemove: ['lasso2d', 'select2d']
  });
}

function renderFocusInspector(foc) {
  if (!foc || !foc.success) return;
  const sym = foc.symbol;
  const d = foc.dossier || {};
  const ob = foc.orderbook || {};
  const tf = foc.trade_flow || {};

  document.getElementById('obSym').textContent = sym;
  document.getElementById('agSym').textContent = sym;
  document.getElementById('chartTitle').textContent = `${sym} · ${foc.timeframe || CURRENT_TF}`;
  document.getElementById('chartPriceSub').textContent = `$${fmtPx(d.live_price || ob.mid_price)} (${d.change_24h_pct >= 0 ? '+' : ''}${d.change_24h_pct || 0}% 24h · Vol ${fmtUsd(d.turnover_24h_usd)})`;

  const regBadge = document.getElementById('chartRegimeBadge');
  regBadge.textContent = d.regime_es || d.regime || 'Analizando';
  regBadge.className = 'badge ' + (d.is_accumulation_chop ? 'bg-warning text-dark' : (d.math_approved ? 'bg-success' : 'bg-secondary'));

  const wProb = Number(d.win_prob || 0) * 100;
  const expR = Number(d.expected_net_r || 0);
  const ofi = Number(d.ofi_pct || 0);
  const vpin = Number(d.vpin || 0);
  const hwk = Number(d.hawkes_intensity || 1);
  const kelly = Number(d.kelly_risk_pct || 0);

  // KPIs superiores de la moneda activa
  document.getElementById('kFocProb').textContent = `${wProb.toFixed(1)}% (${sym.replace('USDT','')})`;
  document.getElementById('kFocProb').className = 'kpi-val ' + (expR >= 0.32 ? 'text-success' : (expR < 0 ? 'text-danger' : 'text-info'));
  document.getElementById('kFocExp').textContent = `Esperanza neta: ${expR >= 0 ? '+' : ''}${expR.toFixed(2)}R`;

  document.getElementById('kFocWhale').textContent = `OFI ${ofi >= 0 ? '+' : ''}${ofi.toFixed(1)}%`;
  document.getElementById('kFocWhale').className = 'kpi-val ' + (ofi >= 8 ? 'text-success' : (ofi <= -8 ? 'text-danger' : 'text-light'));
  document.getElementById('kFocVpin').textContent = `VPIN ${vpin.toFixed(2)} · Hawkes ${hwk.toFixed(1)}x`;

  // Explicación llana sobre el gráfico
  const explainEl = document.getElementById('coinPlainExplain');
  if (d.veto_es) {
    explainEl.innerHTML = `<i class="bi bi-shield-exclamation text-warning me-1"></i><b>Por qué espera en ${sym}:</b> ${d.veto_es} <span class="text-secondary">(Hurst ${d.hurst}, Rango 6h al ${d.range_pos_pct}%)</span>`;
  } else if (d.math_approved) {
    explainEl.innerHTML = `<i class="bi bi-check-circle-fill text-success me-1"></i><b>Ventaja Matemática Activa (${d.candidate_action}):</b> Prob. Kolmogorov ${wProb.toFixed(1)}%, Esperanza ${expR >= 0 ? '+' : ''}${expR.toFixed(2)}R, Kelly asigna ${kelly.toFixed(2)}%.`;
  }

  // Libro de Órdenes Nivel 2
  const bidDepth = Number(ob.bid_depth_25_usd || 1);
  const askDepth = Number(ob.ask_depth_25_usd || 1);
  const buyPct = Math.round((bidDepth / Math.max(1, bidDepth + askDepth)) * 100);
  document.getElementById('lblBuyPct').textContent = `Compras ${buyPct}% (${fmtUsd(bidDepth)})`;
  document.getElementById('lblSellPct').textContent = `Ventas ${100 - buyPct}% (${fmtUsd(askDepth)})`;
  document.getElementById('barBuyFill').style.width = `${buyPct}%`;
  document.getElementById('obTapeSpeed').textContent = `${fmtUsd(tf.usdt_per_sec || 0)}/s`;
  document.getElementById('obMidPx').textContent = `$${fmtPx(ob.mid_price || d.live_price)}`;
  document.getElementById('obSpread').textContent = `Spread ${ob.spread_bps || 0} bps`;

  const asks = (ob.top_asks || []).slice(0, 6).reverse();
  const bids = (ob.top_bids || []).slice(0, 6);
  const maxUsd = Math.max(1, ...asks.map(a => a.usdt), ...bids.map(b => b.usdt));

  document.getElementById('obAsks').innerHTML = asks.map(a => {
    const w = Math.min(100, Math.round((a.usdt / maxUsd) * 100));
    return `<div class="ob-row"><div class="ob-bar-ask" style="width:${w}%;"></div><span class="text-danger fw-semibold">${fmtPx(a.price)}</span><span class="text-secondary">${fmtUsd(a.usdt)}</span></div>`;
  }).join('');

  document.getElementById('obBids').innerHTML = bids.map(b => {
    const w = Math.min(100, Math.round((b.usdt / maxUsd) * 100));
    return `<div class="ob-row"><div class="ob-bar-bid" style="width:${w}%;"></div><span class="text-success fw-semibold">${fmtPx(b.price)}</span><span class="text-secondary">${fmtUsd(b.usdt)}</span></div>`;
  }).join('');

  // Cinta Real de Agresores
  const deltaP = Number(tf.aggressor_delta_pct || 0);
  const dBadge = document.getElementById('aggDeltaBadge');
  dBadge.textContent = `Delta ${deltaP >= 0 ? '+' : ''}${deltaP.toFixed(1)}%`;
  dBadge.className = deltaP >= 10 ? 'text-success fw-bold' : (deltaP <= -10 ? 'text-danger fw-bold' : 'text-secondary');

  const prints = tf.recent_prints || [];
  document.getElementById('liveTapeBox').innerHTML = prints.map(p => `
    <div class="tape-row">
      <span class="text-secondary">${p.time}</span>
      <span class="${p.side === 'BUY' ? 'text-success' : 'text-danger'} fw-bold">${p.side} ${fmtPx(p.price)}</span>
      <span class="${p.is_whale ? 'text-warning fw-bold' : 'text-light'}">${p.is_whale ? '🐋 ' : ''}${fmtUsd(p.usdt)}</span>
    </div>
  `).join('') || '<div class="text-secondary small">Esperando trades...</div>';

  // Las 8 Ecuaciones Cuánticas
  const kVel = Number(d.kalman_vel_bps || 0);
  document.getElementById('scorePill').textContent = `Score ${d.quant_score || 0}/100`;
  document.getElementById('scorePill').className = 'badge ' + ((d.quant_score || 0) >= 78 ? 'bg-success' : 'bg-secondary');
  document.getElementById('mKalman').textContent = `${kVel >= 0 ? '+' : ''}${kVel.toFixed(1)} bps`;
  document.getElementById('mHurst').textContent = `H=${d.hurst || 0.50} · θ=${d.ou_theta || 0.05}`;
  document.getElementById('mOfi').textContent = `${ofi >= 0 ? '+' : ''}${ofi.toFixed(1)}%`;
  document.getElementById('mOfi').className = 'q-val ' + (ofi >= 8 ? 'text-success' : (ofi <= -8 ? 'text-danger' : 'text-light'));
  document.getElementById('mVpin').textContent = `${vpin.toFixed(2)} · ${hwk.toFixed(1)}x`;
  document.getElementById('mKolm').textContent = `${wProb.toFixed(1)}% (${expR >= 0 ? '+' : ''}${expR.toFixed(2)}R)`;
  document.getElementById('mKolm').className = 'q-val ' + (expR >= 0.30 ? 'text-success' : (expR < 0 ? 'text-danger' : 'text-warning'));
  document.getElementById('mKelly').textContent = `${kelly.toFixed(2)}% · λ=${d.kyle_lambda || 0}`;

  const bw = d.whale_bid_wall || ob.whale_bid_wall || {};
  const aw = d.whale_ask_wall || ob.whale_ask_wall || {};
  document.getElementById('whaleWallsTxt').innerHTML =
    `<div class="d-flex justify-content-between"><span class="text-success">Soporte Ballena:</span><b>${fmtUsd(bw.usdt)} @ $${fmtPx(bw.price)}</b></div>` +
    `<div class="d-flex justify-content-between"><span class="text-danger">Techo Ballena:</span><b>${fmtUsd(aw.usdt)} @ $${fmtPx(aw.price)}</b></div>`;

  // Ticket Pre-Calculado <= 2.0%
  const sz = d.risk_sizing || {};
  if (sz.approved) {
    document.getElementById('tktLev').textContent = `${sz.effective_leverage}x (<=4x)`;
    document.getElementById('tktSummary').innerHTML =
      `<b>${sym} (${d.candidate_action}):</b> Cantidad <b>${sz.qty_str}</b> ($${sz.notional_usd} USDT)<br>` +
      `SL: <b>$${fmtPx(sz.sl_price)}</b> &rarr; TP: <b>$${fmtPx(sz.tp_price)}</b><br>` +
      `Pérdida máx c/comisión: <b class="text-info">$${sz.actual_risk_usdt} USDT (${sz.actual_risk_pct}%)</b>`;
  } else {
    document.getElementById('tktLev').textContent = '<= 4x';
    document.getElementById('tktSummary').innerHTML =
      `<b>${sym}:</b> En espera de señal activa (al pulsar LONG o SHORT calculará automáticamente el lote exacto &le; 2.0% con SL y TP).`;
  }

  renderPlotlyTerminal(foc);
}

async function refreshFocus() {
  try {
    const symParam = (!FOLLOW_LEADER && SELECTED_SYMBOL) ? `symbol=${encodeURIComponent(SELECTED_SYMBOL)}&` : '';
    const r = await fetch(`/api/bybit/focus?${symParam}tf=${encodeURIComponent(CURRENT_TF)}`);
    const foc = await r.json();
    if (foc && foc.success) {
      LAST_FOCUS = foc;
      if (FOLLOW_LEADER) SELECTED_SYMBOL = foc.symbol;
      renderFocusInspector(foc);
      renderHeatmapAndTable();
    }
  } catch (e) {}
}

async function refreshState() {
  try {
    const r = await fetch('/api/bybit/state');
    const st = await r.json();
    LAST_STATE = st;

    const isDemo = (st.mode || 'DEMO') === 'DEMO';
    document.getElementById('btn-mode-demo').className = `btn fw-bold ${isDemo ? 'btn-success' : 'btn-outline-success'}`;
    document.getElementById('btn-mode-real').className = `btn fw-bold ${!isDemo ? 'btn-danger' : 'btn-outline-danger'}`;

    const mir = st.mirror_capital_usdt ? String(Math.round(st.mirror_capital_usdt)) : '0';
    if (['40','100','0'].includes(mir)) document.getElementById('selMirror').value = mir;

    const engSel = document.getElementById('selEngineMode');
    if (engSel) {
      if (!st.ai_ambush_enabled) engSel.value = 'PURE_MATH';
      else if (st.ai_provider_mode === 'HYBRID_CLAUDE') engSel.value = 'CLAUDE_AI';
      else engSel.value = 'GEMINI_AI';
    }

    const btnAuto = document.getElementById('btnAuto');
    btnAuto.innerHTML = `<i class="bi bi-robot me-1"></i>Piloto 2%: ${st.auto_trade ? 'ACTIVO' : 'PAUSA'}`;
    btnAuto.className = `btn btn-sm fw-bold ${st.auto_trade ? 'btn-warning text-dark' : 'btn-outline-warning'}`;

    const tel = st.telemetry || {};
    const totMkts = tel.total_exchange_markets || 450;
    const actMkts = tel.active_universe_count || (st.radar || []).length || 18;
    document.getElementById('universe-badge').textContent = `Rastreando ${totMkts} Mercados Bybit → Top ${actMkts} Libros L2`;

    const w = st.wallet || {};
    document.getElementById('hdrSub').textContent = st.connected
      ? `Bybit V5 (${st.mode}) Conectado · Order Book Nivel 2 + Matemática Cuántica 24/7`
      : `Sin conexión: ${st.last_error || 'Revisa .env'}`;

    document.getElementById('kEquity').textContent = `$${Number(w.equity || 0).toFixed(2)} USDT`;
    document.getElementById('kWalletHint').textContent = `Disponible: $${Number(w.available_balance || 0).toFixed(2)} · Flotante: $${Number(w.unrealized_pnl || 0).toFixed(2)}`;
    document.getElementById('kEffCap').textContent = `$${Number(st.effective_capital_usdt || 0).toFixed(2)} USDT`;
    document.getElementById('kRiskUsd').textContent = `Máx pérdida (${st.risk_pct}%): $${Number(st.max_risk_per_trade_usdt || 0).toFixed(2)} c/fee`;

    const tPnl = Number(st.today_realized_pnl || 0);
    const elPnl = document.getElementById('kPnlToday');
    elPnl.textContent = `${tPnl >= 0 ? '+' : ''}$${tPnl.toFixed(2)} USDT`;
    elPnl.className = `kpi-val ${tPnl >= 0 ? 'text-success' : 'text-danger'}`;
    const stats = st.stats || {};
    document.getElementById('kWinRate').textContent = `Cerradas: ${stats.closed_count || 0} (${stats.wins || 0}W/${stats.losses || 0}L · WR ${stats.win_rate_pct || 0}%)`;

    const ai = st.ai_telemetry || {};
    document.getElementById('liveThoughtTxt').textContent = ai.current_thought || 'Analizando Libros de Órdenes Nivel 2...';
    document.getElementById('liveTimerTxt').textContent = `Ciclo #${tel.scan_cycles || 0} · ${tel.last_scan_ms || 0} ms`;
    document.getElementById('lastUpd').textContent = st.last_update || '';

    const opens = st.open_positions || [];
    document.getElementById('kOpenCnt').textContent = `${opens.length} / 3`;
    document.getElementById('badgeOpenTab').textContent = opens.length;

    renderHeatmapAndTable();

    // Posiciones abiertas
    document.getElementById('tbOpen').innerHTML = opens.map(p => {
      const u = Number(p.unrealized_pnl || 0);
      return `<tr onclick="selectCoin('${p.symbol}')" style="cursor:pointer;">
        <td class="fw-bold">${p.symbol}</td>
        <td><span class="badge ${p.action === 'LONG' ? 'bg-success' : 'bg-danger'}">${p.action} ${p.leverage}x</span></td>
        <td>${p.size}</td>
        <td>$${fmtPx(p.entry_price)}</td>
        <td>$${fmtPx(p.mark_price)}</td>
        <td class="small">SL: $${fmtPx(p.sl)} &middot; TP: $${fmtPx(p.tp)}</td>
        <td class="${u >= 0 ? 'text-success' : 'text-danger'} fw-bold">${u >= 0 ? '+' : ''}$${u.toFixed(2)} USDT</td>
        <td onclick="event.stopPropagation();"><button class="btn btn-danger btn-sm py-0 px-2" onclick="closePos('${p.symbol}')">Cerrar</button></td>
      </tr>`;
    }).join('') || '<tr><td colspan="8" class="text-secondary py-2">Sin posiciones abiertas en Bybit. Vigilando los 18 mercados más calientes para disparar con ventaja matemática.</td></tr>';

    // Notificaciones en Tiempo Real
    const notifs = st.live_notifications || [];
    document.getElementById('badgeNotifTab').textContent = notifs.length;
    if (notifs.length > 0) {
      if (LAST_NOTIF_ID === -1) {
        LAST_NOTIF_ID = notifs[0].id;
      } else {
        notifs.filter(n => n.id > LAST_NOTIF_ID).reverse().forEach(n => spawnToast(n));
        if (notifs[0].id > LAST_NOTIF_ID) LAST_NOTIF_ID = notifs[0].id;
      }
    }
    document.getElementById('boxNotifs').innerHTML = notifs.map(n => `
      <div class="p-2 mb-1 rounded border border-secondary" onclick="selectCoin('${n.symbol !== 'BYBIT' ? n.symbol : ''}')" style="cursor:pointer;background:#111a2b;">
        <div class="d-flex justify-content-between small fw-bold">
          <span class="text-info">${n.title}</span><span class="text-secondary">${n.timestamp}</span>
        </div>
        <div class="small text-light">${n.message}</div>
      </div>
    `).join('') || '<div class="text-secondary small">Aún sin alertas disparadas en este ciclo. Aquí se registrarán muros de ballenas, ráfagas VPIN/Hawkes y ejecuciones.</div>';

    // Cerradas
    document.getElementById('tbClosed').innerHTML = (st.closed_pnl || []).slice(0, 15).map(c => {
      const pnl = Number(c.closed_pnl || 0);
      return `<tr>
        <td class="fw-bold">${c.symbol}</td>
        <td>${c.position_action}</td>
        <td>${c.qty}</td>
        <td>$${fmtPx(c.avg_entry_price)} &rarr; $${fmtPx(c.avg_exit_price)}</td>
        <td class="${pnl >= 0 ? 'text-success' : 'text-danger'} fw-bold">${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)} USDT</td>
      </tr>`;
    }).join('') || '<tr><td colspan="5" class="text-secondary py-2">Sin operaciones cerradas registradas aún.</td></tr>';
  } catch (e) {}
}

async function toggleAuto() { await apiPost('/api/bybit/controls', {auto_trade: !LAST_STATE.auto_trade}); refreshState(); }
async function setMirror(val) { await apiPost('/api/bybit/controls', {mirror_capital_usdt: Number(val)}); refreshState(); }
async function switchMode(mode) {
  const res = await apiPost('/api/bybit/mode', {mode});
  if (!res.success) alert(res.error || 'Error cambiando modo');
  refreshState();
}
async function forceScan() { await apiPost('/api/bybit/scan', {}); refreshState(); refreshFocus(); }
async function manualExec(symbol, action) {
  const res = await apiPost('/api/bybit/execute', {symbol, action});
  if (!res.success) alert(res.error || 'Bloqueado por Guardián <= 2%');
  refreshState();
}
async function manualExecSelected(action) {
  const sym = SELECTED_SYMBOL || (LAST_FOCUS && LAST_FOCUS.symbol);
  if (!sym) return;
  await manualExec(sym, action);
}
async function closePos(symbol) { await apiPost('/api/bybit/close', {symbol}); refreshState(); }

window.addEventListener('DOMContentLoaded', () => {
  refreshState().then(() => refreshFocus());
  setInterval(refreshState, 2200);
  setInterval(refreshFocus, 2600);
});
