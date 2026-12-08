let LAST_STATE = {};
let LAST_FOCUS = {};
let SELECTED_SYMBOL = "";
let FOLLOW_AI = true;
let NOTIFS_ENABLED = true;
let LAST_NOTIF_ID = -1;
let AUDIO_CTX = null;

function playQuantumChime(sev) {
  if (!NOTIFS_ENABLED) return;
  try {
    if (!AUDIO_CTX) AUDIO_CTX = new (window.AudioContext || window.webkitAudioContext)();
    if (AUDIO_CTX.state === 'suspended') AUDIO_CTX.resume();
    const osc = AUDIO_CTX.createOscillator();
    const gain = AUDIO_CTX.createGain();
    osc.type = sev === 'EXECUTION' ? 'triangle' : 'sine';
    const baseFreq = sev === 'EXECUTION' ? 880 : (sev === 'SIGNAL' ? 740 : 587);
    osc.frequency.setValueAtTime(baseFreq, AUDIO_CTX.currentTime);
    osc.frequency.exponentialRampToValueAtTime(baseFreq * 1.25, AUDIO_CTX.currentTime + 0.16);
    gain.gain.setValueAtTime(0.08, AUDIO_CTX.currentTime);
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
    b.textContent = NOTIFS_ENABLED ? '🔔 Alertas en Vivo: ON' : '🔕 Alertas: OFF';
    b.className = NOTIFS_ENABLED ? 'btn-on' : 'btn-off';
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
  el.className = `toast-item sev-${n.severity || 'INFO'}`;
  el.onclick = () => { if (n.symbol && n.symbol !== 'BYBIT') selectCoin(n.symbol); el.remove(); };
  el.innerHTML = `<div class="toast-title">${n.title || n.symbol}</div><div class="toast-msg">${n.message || ''}</div>`;
  box.prepend(el);
  setTimeout(() => { if (el.parentNode) el.remove(); }, 8500);

  playQuantumChime(n.severity);
  if ('Notification' in window && Notification.permission === 'granted') {
    try { new Notification(n.title || 'Nexus Bybit v5+', { body: n.message || '' }); } catch (e) {}
  }
}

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

function fmtUsdCompact(val) {
  const n = Math.abs(Number(val || 0));
  if (n >= 1e6) return `$${(n / 1e6).toFixed(2)}M`;
  if (n >= 1e3) return `$${(n / 1e3).toFixed(1)}K`;
  return `$${n.toFixed(0)}`;
}

function selectCoin(sym) {
  SELECTED_SYMBOL = sym;
  FOLLOW_AI = false;
  updateFollowBtn();
  refreshFocus();
  renderRadarTable();
}

function toggleFollowAi() {
  FOLLOW_AI = !FOLLOW_AI;
  updateFollowBtn();
  if (FOLLOW_AI) refreshFocus();
}

function updateFollowBtn() {
  const b = document.getElementById('btnFollow');
  b.textContent = FOLLOW_AI ? '🎯 Seguir Foco IA: ON' : `📌 Fijo en ${SELECTED_SYMBOL || 'Moneda'}`;
  b.className = FOLLOW_AI ? 'btn-follow-on' : '';
}

function renderBrainPipeline(st) {
  const ai = st.ai_telemetry || {};
  const phase = ai.phase || 'RADAR_HUNTING';
  const armedList = (st.active_ambushes || []).filter(c => c.status === 'AMBUSH_ARMED');

  ['st1','st2','st3','st4','st5'].forEach(id => {
    document.getElementById(id).className = 'p-step';
  });

  document.getElementById('st1').classList.add('active');
  document.getElementById('st2').classList.add('active');
  document.getElementById('st3').classList.add('active');

  const phaseEl = document.getElementById('livePhaseTag');
  const timerEl = document.getElementById('liveTimerTxt');

  if (phase === 'STEP_1_BEAR_CRITIC') {
    document.getElementById('st4').classList.add('thinking');
    document.getElementById('st4Sub').textContent = `Auditando ${ai.target_symbol}...`;
    phaseEl.textContent = `[PASO 4/5 · ABOGADO DEL DIABLO PENSANDO EN ${ai.target_symbol}]`;
    timerEl.textContent = `⏱️ Deliberando: ${ai.elapsed_sec || 0}s`;
  } else if (phase === 'STEP_2_COMMANDER') {
    document.getElementById('st4').classList.add('active');
    document.getElementById('st5').classList.add('thinking');
    document.getElementById('st5Sub').textContent = `Armando ${ai.target_symbol}...`;
    phaseEl.textContent = `[PASO 5/5 · COMANDANTE CALCULANDO ZONA DE EMBOSCADA EN ${ai.target_symbol}]`;
    timerEl.textContent = `⏱️ Deliberando: ${ai.elapsed_sec || 0}s`;
  } else if (armedList.length > 0) {
    document.getElementById('st5').classList.add('armed');
    document.getElementById('st5Sub').textContent = `${armedList.length} trampa(s) lista(s)`;
    phaseEl.textContent = `[🎯 EMBOSCADA ACTIVA ESPERANDO PRECIO AL MILISEGUNDO]`;
    timerEl.textContent = `Escáner L2: ${(st.telemetry || {}).last_scan_ms || 0} ms`;
  } else {
    document.getElementById('st4Sub').textContent = 'Listo para auditar';
    document.getElementById('st5Sub').textContent = 'Exige nota >= 85%';
    phaseEl.textContent = `[📡 ESCÁNER CUÁNTICO RASTREANDO 10 LIBROS L2]`;
    timerEl.textContent = `Barrido #${(st.telemetry || {}).scan_cycles || 0} · ${(st.telemetry || {}).last_scan_ms || 0} ms`;
  }

  document.getElementById('liveThoughtTxt').textContent = ai.current_thought || 'Analizando microestructura...';

  // Flujo de pensamientos
  const boxT = document.getElementById('boxThoughts');
  const thoughts = ai.thought_stream || [];
  boxT.innerHTML = thoughts.map(t => `
    <div class="stream-item" onclick="selectCoin('${t.symbol || ''}')" style="cursor:pointer;">
      <div style="display:flex;justify-content:space-between;font-size:10.5px;color:var(--muted);margin-bottom:2px;">
        <span><b>${t.avatar || '🧠'} ${t.agent || 'IA'}</b> ${t.symbol ? '· <b class="cyn">' + t.symbol + '</b>' : ''}</span>
        <span>${t.timestamp || ''}</span>
      </div>
      <div>${t.text || ''}</div>
    </div>
  `).join('') || '<div style="color:var(--muted);font-size:12px;">Iniciando flujo de pensamiento...</div>';
}

function renderRadarTable() {
  const st = LAST_STATE;
  const ai = st.ai_telemetry || {};
  const ambMap = {};
  (st.active_ambushes || []).forEach(c => { ambMap[c.symbol] = c; });

  const tbR = document.getElementById('tbRadar');
  tbR.innerHTML = (st.radar || []).map(d => {
    const sym = d.symbol;
    const isSel = sym === SELECTED_SYMBOL;
    const card = ambMap[sym];
    const isAiHere = ai.busy && ai.target_symbol === sym;

    let stateBadge = `<span class="pill pill-hold">${d.regime_es || d.regime}</span>`;
    if (isAiHere) {
      stateBadge = `<span class="pill" style="background:rgba(168,85,247,0.28);color:#f0d6ff;border:1px solid #a855f7;">🧠 IA PENSANDO...</span>`;
    } else if (card && card.status === 'AMBUSH_ARMED') {
      stateBadge = `<span class="pill pill-armed">🎯 TRAMPA LISTA (${card.confidence}%)</span>`;
    } else if (card && card.status === 'VETOED') {
      stateBadge = `<span class="pill pill-veto">⛔ VETADA POR IA (${card.confidence}%)</span>`;
    } else if (d.is_accumulation_chop) {
      stateBadge = `<span class="pill pill-chop">🟨 CAJÓN BLOQUEADO</span>`;
    }

    const wp = Number(d.whale_pressure_pct || 0);
    const barPct = Math.max(6, Math.min(94, 50 + wp * 0.5));
    const act = d.candidate_action || 'HOLD';
    const actCls = act === 'LONG' ? 'pill-long' : (act === 'SHORT' ? 'pill-short' : 'pill-hold');
    const sz = d.risk_sizing || {};
    const szTxt = sz.approved ? `${sz.qty_str} <span style="color:var(--muted);">($${sz.notional_usd})</span>` : '—';

    return `<tr class="radar-row ${isSel ? 'selected' : ''}" onclick="selectCoin('${sym}')">
      <td><b>${sym}</b><div style="font-size:10.5px;color:var(--muted);">${d.change_24h_pct >= 0 ? '+' : ''}${d.change_24h_pct}% · Fund ${d.funding_rate_bps}bps</div></td>
      <td><b>$${fmtPx(d.live_price)}</b></td>
      <td>${stateBadge}<div style="font-size:10.3px;color:var(--muted);margin-top:2px;">H=${d.hurst} · ADX ${d.adx_m5} · R6h ${d.range_pos_pct}%</div></td>
      <td>
        <span class="${wp >= 8 ? 'pos' : (wp <= -8 ? 'neg' : '')}"><b>${wp >= 0 ? '+' : ''}${wp}%</b></span>
        <div class="whale-mini-bar"><div style="width:${barPct}%;height:100%;background:${wp >= 0 ? 'var(--green)' : 'var(--red)'};"></div></div>
      </td>
      <td><span class="pill ${actCls}">${act} · ${d.quant_score}</span></td>
      <td>${(Number(d.win_prob || 0) * 100).toFixed(0)}% · <b class="${d.expected_net_r >= 0.30 ? 'pos' : (d.expected_net_r < 0 ? 'neg' : '')}">${d.expected_net_r >= 0 ? '+' : ''}${Number(d.expected_net_r || 0).toFixed(2)}R</b></td>
      <td style="font-size:11px;">${szTxt}</td>
      <td onclick="event.stopPropagation();">
        <button class="mini-btn" onclick="manualExec('${sym}','LONG')">L</button>
        <button class="mini-btn" onclick="manualExec('${sym}','SHORT')">S</button>
      </td>
    </tr>`;
  }).join('') || '<tr><td colspan="8" style="color:var(--muted);">Escaneando...</td></tr>';
}

function renderFocusInspector(foc) {
  if (!foc || !foc.success) return;
  const sym = foc.symbol;
  const d = foc.dossier || {};
  const ob = foc.orderbook || {};
  const tf = foc.trade_flow || {};
  const card = foc.ambush_card || ((LAST_STATE.ambush_audit_log || []).find(x => x.symbol === sym));
  const ai = LAST_STATE.ai_telemetry || {};

  document.getElementById('obSym').textContent = sym;
  document.getElementById('agSym').textContent = sym;
  document.getElementById('kFocusHint').textContent = `Inspeccionando: ${sym}`;
  document.getElementById('chartTitle').textContent = `${sym} · M5 en Vivo ($${fmtPx(d.live_price || ob.mid_price)})`;

  const badge = document.getElementById('chartBadge');
  if (card && card.status === 'AMBUSH_ARMED') {
    badge.className = 'pill pill-armed';
    badge.textContent = `🎯 EMBOSCADA ${card.action} (${card.confidence}%)`;
  } else if (d.is_accumulation_chop) {
    badge.className = 'pill pill-chop';
    badge.textContent = '🟨 CAJÓN FILTRADO';
  } else {
    const a = d.candidate_action || 'HOLD';
    badge.className = 'pill ' + (a === 'LONG' ? 'pill-long' : (a === 'SHORT' ? 'pill-short' : 'pill-hold'));
    badge.textContent = `${a} · Score ${d.quant_score || 0}`;
  }

  // 1) Libro de Órdenes Nivel 2 Visual
  const bidDepth = Number(ob.bid_depth_25_usd || 1);
  const askDepth = Number(ob.ask_depth_25_usd || 1);
  const buyShare = Math.round((bidDepth / Math.max(1, bidDepth + askDepth)) * 100);
  document.getElementById('lblBuyPct').textContent = `Compras ${buyShare}% (${fmtUsdCompact(bidDepth)})`;
  document.getElementById('lblSellPct').textContent = `Ventas ${100 - buyShare}% (${fmtUsdCompact(askDepth)})`;
  document.getElementById('barBuyFill').style.width = `${buyShare}%`;
  document.getElementById('obTapeSpeed').textContent = `${fmtUsdCompact(tf.usdt_per_sec || 0)}/s`;
  document.getElementById('obMidPx').textContent = `$${fmtPx(ob.mid_price || d.live_price)} · Spread ${ob.spread_bps || 0} bps`;

  const asks = (ob.top_asks || []).slice(0, 7).reverse();
  const bids = (ob.top_bids || []).slice(0, 7);
  const maxLvlUsd = Math.max(1, ...asks.map(x => x.usdt), ...bids.map(x => x.usdt));

  document.getElementById('obAsks').innerHTML = asks.map(a => {
    const w = Math.min(100, Math.round((a.usdt / maxLvlUsd) * 100));
    return `<div class="ob-row"><div class="ob-bg-ask" style="width:${w}%;"></div><span class="neg">${fmtPx(a.price)}</span><span style="color:var(--muted);">${fmtUsdCompact(a.usdt)}</span></div>`;
  }).join('');

  document.getElementById('obBids').innerHTML = bids.map(b => {
    const w = Math.min(100, Math.round((b.usdt / maxLvlUsd) * 100));
    return `<div class="ob-row"><div class="ob-bg-bid" style="width:${w}%;"></div><span class="pos">${fmtPx(b.price)}</span><span style="color:var(--muted);">${fmtUsdCompact(b.usdt)}</span></div>`;
  }).join('');

  // 2) Ecuaciones Cuánticas L2 en Vivo (Estilo v4+ / v5+ Math Pro)
  const kVel = Number(d.kalman_vel_bps || 0);
  const ofi = Number(d.ofi_pct || 0);
  const vpin = Number(d.vpin || 0);
  const hwk = Number(d.hawkes_intensity || 1);
  const wProb = Number(d.win_prob || 0) * 100;
  const expR = Number(d.expected_net_r || 0);
  const kelly = Number(d.kelly_risk_pct || 0);

  const elK = document.getElementById('mKalman');
  if (elK) {
    elK.textContent = `${kVel >= 0 ? '+' : ''}${kVel.toFixed(1)} bps (Z=${d.kalman_vel_z || 0})`;
    elK.className = 'm-val ' + (kVel > 1 ? 'pos' : (kVel < -1 ? 'neg' : 'cyn'));
  }
  const elH = document.getElementById('mHurst');
  if (elH) elH.textContent = `H=${d.hurst || 0.5} · θ=${d.ou_theta || 0.05}`;

  const elO = document.getElementById('mOfi');
  if (elO) {
    elO.textContent = `${ofi >= 0 ? '+' : ''}${ofi.toFixed(1)}% (OBI ${d.obi_25_pct || 0}%)`;
    elO.className = 'm-val ' + (ofi >= 8 ? 'pos' : (ofi <= -8 ? 'neg' : ''));
  }
  const elV = document.getElementById('mVpin');
  if (elV) elV.textContent = `VPIN ${vpin.toFixed(2)} · ${hwk.toFixed(1)}x`;

  const elKm = document.getElementById('mKolm');
  if (elKm) {
    elKm.textContent = `${wProb.toFixed(1)}% (${expR >= 0 ? '+' : ''}${expR.toFixed(2)}R)`;
    elKm.className = 'm-val ' + (expR >= 0.30 ? 'pos' : (expR < 0 ? 'neg' : 'amb'));
  }
  const elKl = document.getElementById('mKelly');
  if (elKl) elKl.textContent = `Kelly ${kelly.toFixed(2)}% · λ=${d.kyle_lambda || 0}`;

  const mb = document.getElementById('mathModeBadge');
  if (mb) mb.textContent = LAST_STATE.ai_ambush_enabled ? 'Híbrido IA + Math' : '⚡ Motor v5+ Directo (0ms)';

  const wp = Number(d.whale_pressure_pct || 0);
  const bw = d.whale_bid_wall || ob.whale_bid_wall || {};
  const aw = d.whale_ask_wall || ob.whale_ask_wall || {};
  document.getElementById('agWhaleTag').textContent = `${wp >= 0 ? '+' : ''}${wp}% L2`;
  document.getElementById('agWhaleTxt').textContent =
    `Muro Compra: ${fmtUsdCompact(bw.usdt)} en $${fmtPx(bw.price)} | Muro Venta: ${fmtUsdCompact(aw.usdt)} en $${fmtPx(aw.price)} | Cinta: ${tf.aggressor_delta_pct || 0}% · Funding ${d.funding_rate_bps || 0} bps.`;

  const bearBox = document.getElementById('agBearBox');
  const cmdBox = document.getElementById('agCmdBox');
  if (bearBox) bearBox.style.display = LAST_STATE.ai_ambush_enabled ? 'block' : 'none';

  const confFill = document.getElementById('agConfFill');
  if (!LAST_STATE.ai_ambush_enabled) {
    const qSc = Number(d.quant_score || 0);
    const okMath = Boolean(d.math_approved && qSc >= 78 && expR >= 0.32);
    document.getElementById('agCmdTag').className = 'pill ' + (okMath ? 'pill-armed' : (d.is_accumulation_chop ? 'pill-chop' : 'pill-hold'));
    document.getElementById('agCmdTag').textContent = okMath ? `⚡ DISPARO LISTO (${qSc})` : `Score ${qSc}/100`;
    document.getElementById('agCmdTxt').textContent = d.veto_es
      ? `Freno Matemático: ${d.veto_es}`
      : `Ventaja Cuántica Lista (${d.candidate_action}): Kolmogorov ${wProb.toFixed(1)}%, E[R]=${expR >= 0 ? '+' : ''}${expR.toFixed(2)}R, Kelly ${kelly.toFixed(2)}% (SL ${fmtPx(d.sl_price)} → TP ${fmtPx(d.tp_price)}).`;
    confFill.style.width = `${Math.min(100, qSc)}%`;
    confFill.style.background = okMath ? 'var(--green)' : 'var(--cyan)';
  } else if (card) {
    const cVal = Number(card.confidence || 0);
    const armed = card.status === 'AMBUSH_ARMED';
    document.getElementById('agCmdTag').className = 'pill ' + (armed ? 'pill-armed' : 'pill-veto');
    document.getElementById('agCmdTag').textContent = `${armed ? '🎯 ARMADA' : '⛔ VETO'} · ${cVal}%`;
    document.getElementById('agCmdTxt').textContent =
      `${card.commander_thesis || ''} (Zona: $${fmtPx(card.ambush_zone_low)} – $${fmtPx(card.ambush_zone_high)}).`;
    confFill.style.width = `${cVal}%`;
    confFill.style.background = armed ? 'var(--green)' : 'var(--red)';
  } else {
    document.getElementById('agCmdTag').className = 'pill pill-hold';
    document.getElementById('agCmdTag').textContent = `Score ${d.quant_score || 0}/100`;
    document.getElementById('agCmdTxt').textContent = 'Esperando confluencia >= 85% para tender trampa adelantada al precio.';
    confFill.style.width = `${Math.min(100, Number(d.quant_score || 0))}%`;
    confFill.style.background = 'var(--purple)';
  }

  // 3) Dibujar Gráfico M5 Canvas con Velas, EMAs, VWAP, Muros Ballenas y Zona Emboscada
  drawCandlestickChart(foc.candles || [], d, ob, card, foc.open_position);
}

function drawCandlestickChart(candles, dossier, ob, card, openPos) {
  const canvas = document.getElementById('candleCanvas');
  const wrap = canvas.parentElement;
  const dpr = window.devicePixelRatio || 1;
  const w = wrap.clientWidth || 560;
  const h = wrap.clientHeight || 305;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  if (!candles.length) return;

  const padL = 10, padR = 68, padT = 14, padB = 18;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  let minP = Infinity, maxP = -Infinity;
  candles.forEach(c => {
    if (c.l < minP) minP = c.l;
    if (c.h > maxP) maxP = c.h;
  });

  // Incluir niveles relevantes si están cerca (dentro de 3.5% del rango visible)
  const midRef = candles[candles.length - 1].c;
  const near = (v) => v > 0 && Math.abs(v - midRef) / midRef < 0.032;
  [dossier.sl_price, dossier.tp_price, card && card.ambush_zone_low, card && card.ambush_zone_high,
   ob.whale_bid_wall && ob.whale_bid_wall.price, ob.whale_ask_wall && ob.whale_ask_wall.price].forEach(v => {
    const n = Number(v || 0);
    if (near(n)) { if (n < minP) minP = n; if (n > maxP) maxP = n; }
  });

  const span = Math.max((maxP - minP), midRef * 0.002);
  minP -= span * 0.08;
  maxP += span * 0.08;
  const yOf = (p) => padT + ((maxP - p) / (maxP - minP)) * plotH;
  const stepX = plotW / candles.length;

  // Grid horizontal
  ctx.strokeStyle = 'rgba(140, 160, 200, 0.09)';
  ctx.lineWidth = 1;
  ctx.font = '10px Segoe UI, sans-serif';
  ctx.fillStyle = '#7e92ba';
  for (let i = 0; i <= 4; i++) {
    const py = padT + (plotH * i) / 4;
    const pVal = maxP - ((maxP - minP) * i) / 4;
    ctx.beginPath(); ctx.moveTo(padL, py); ctx.lineTo(w - padR, py); ctx.stroke();
    ctx.fillText(fmtPx(pVal), w - padR + 5, py + 3);
  }

  // Zona de Emboscada IA sombreada
  if (card && card.ambush_zone_low && card.ambush_zone_high) {
    const y1 = yOf(Number(card.ambush_zone_high));
    const y2 = yOf(Number(card.ambush_zone_low));
    const armed = card.status === 'AMBUSH_ARMED';
    ctx.fillStyle = armed ? 'rgba(16, 217, 139, 0.14)' : 'rgba(244, 63, 94, 0.10)';
    ctx.fillRect(padL, Math.min(y1, y2), plotW, Math.max(3, Math.abs(y2 - y1)));
    ctx.strokeStyle = armed ? 'rgba(16, 217, 139, 0.65)' : 'rgba(244, 63, 94, 0.45)';
    ctx.strokeRect(padL, Math.min(y1, y2), plotW, Math.max(3, Math.abs(y2 - y1)));
    ctx.fillStyle = armed ? '#5bf7b8' : '#ff94a5';
    ctx.fillText(armed ? `🎯 EMBOSCADA IA (${card.action})` : `⛔ ZONA VETADA IA`, padL + 6, Math.min(y1, y2) + 11);
  }

  // Líneas de Muros Reales de Ballenas L2
  const drawHLine = (price, color, label, dashed = false) => {
    const p = Number(price || 0);
    if (!p || p < minP || p > maxP) return;
    const y = yOf(p);
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.15;
    if (dashed) ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillStyle = color;
    ctx.fillText(label, padL + 6, y - 3);
    ctx.restore();
  };

  if (ob.whale_bid_wall && ob.whale_bid_wall.price) {
    drawHLine(ob.whale_bid_wall.price, '#38bdf8', `🐋 Muro Compra ${fmtUsdCompact(ob.whale_bid_wall.usdt)}`, true);
  }
  if (ob.whale_ask_wall && ob.whale_ask_wall.price) {
    drawHLine(ob.whale_ask_wall.price, '#fb7185', `🐋 Muro Venta ${fmtUsdCompact(ob.whale_ask_wall.usdt)}`, true);
  }

  // SL y TP proyectados o activos
  const slPx = openPos ? openPos.sl : (dossier.candidate_action !== 'HOLD' ? dossier.sl_price : 0);
  const tpPx = openPos ? openPos.tp : (dossier.candidate_action !== 'HOLD' ? dossier.tp_price : 0);
  if (slPx) drawHLine(slPx, '#f43f5e', `SL ${fmtPx(slPx)}`, false);
  if (tpPx) drawHLine(tpPx, '#10d98b', `TP ${fmtPx(tpPx)}`, false);

  // Velas M5
  const bodyW = Math.max(3, stepX * 0.62);
  candles.forEach((c, idx) => {
    const cx = padL + idx * stepX + stepX * 0.5;
    const bull = c.c >= c.o;
    ctx.strokeStyle = bull ? '#10d98b' : '#f43f5e';
    ctx.fillStyle = bull ? '#10d98b' : '#f43f5e';
    ctx.lineWidth = 1.1;
    ctx.beginPath(); ctx.moveTo(cx, yOf(c.h)); ctx.lineTo(cx, yOf(c.l)); ctx.stroke();
    const yO = yOf(c.o), yC = yOf(c.c);
    ctx.fillRect(cx - bodyW / 2, Math.min(yO, yC), bodyW, Math.max(1.5, Math.abs(yC - yO)));
  });

  // Curvas EMA9, EMA21, VWAP
  const drawCurve = (key, color, dashed = false) => {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.4;
    if (dashed) ctx.setLineDash([3, 3]);
    ctx.beginPath();
    candles.forEach((c, idx) => {
      const cx = padL + idx * stepX + stepX * 0.5;
      const cy = yOf(c[key]);
      if (idx === 0) ctx.moveTo(cx, cy); else ctx.lineTo(cx, cy);
    });
    ctx.stroke();
    ctx.restore();
  };
  drawCurve('vwap', '#c084fc', true);
  drawCurve('ema21', '#f7a600', false);
  drawCurve('ema9', '#22d3ee', false);
}

async function refreshFocus() {
  try {
    const q = (!FOLLOW_AI && SELECTED_SYMBOL) ? `?symbol=${encodeURIComponent(SELECTED_SYMBOL)}` : '';
    const r = await fetch(`/api/bybit/focus${q}`);
    const foc = await r.json();
    if (foc && foc.success) {
      LAST_FOCUS = foc;
      if (FOLLOW_AI) SELECTED_SYMBOL = foc.symbol;
      renderFocusInspector(foc);
      renderRadarTable();
    }
  } catch (e) {}
}

async function refreshState() {
  try {
    const r = await fetch('/api/bybit/state');
    const st = await r.json();
    LAST_STATE = st;

    document.getElementById('selMode').value = st.mode || 'DEMO';
    if (document.getElementById('selAiProvider') && st.ai_provider_mode) {
      document.getElementById('selAiProvider').value = st.ai_provider_mode;
    }
    const mir = st.mirror_capital_usdt ? String(Math.round(st.mirror_capital_usdt)) : '0';
    if (['40','100','0'].includes(mir)) document.getElementById('selMirror').value = mir;

    const btnAuto = document.getElementById('btnAuto');
    btnAuto.textContent = st.auto_trade ? '🤖 Auto-Trade 2%: ON' : '🤖 Auto-Trade 2%: OFF';
    btnAuto.className = st.auto_trade ? 'btn-on' : 'btn-off';

    document.getElementById('btnAi').textContent = st.ai_ambush_enabled ? '🧠 Emboscada IA: ON' : '⚡ Cuántico Puro';

    const w = st.wallet || {};
    document.getElementById('hdrSub').textContent = st.connected
      ? `Bybit V5 (${st.mode}) en línea · Libro Nivel 2 Real + Enjambre IA 24/7`
      : `Desconectado: ${st.last_error || 'Verifica .env'}`;
    document.getElementById('kEquity').textContent = `$${Number(w.equity || 0).toFixed(2)} USDT`;
    document.getElementById('kWalletHint').textContent = `Disponible: $${Number(w.available_balance || 0).toFixed(2)} · Flotante: $${Number(w.unrealized_pnl || 0).toFixed(2)}`;
    document.getElementById('kEffCap').textContent = `$${Number(st.effective_capital_usdt || 0).toFixed(2)} USDT`;
    document.getElementById('kRiskUsd').textContent = `Máx pérdida (${st.risk_pct}%): $${Number(st.max_risk_per_trade_usdt || 0).toFixed(2)} c/comisión`;

    const tPnl = Number(st.today_realized_pnl || 0);
    const elPnl = document.getElementById('kPnlToday');
    elPnl.textContent = `${tPnl >= 0 ? '+' : ''}$${tPnl.toFixed(2)} USDT`;
    elPnl.className = 'kpi-val ' + (tPnl >= 0 ? 'pos' : 'neg');
    const stats = st.stats || {};
    document.getElementById('kWinRate').textContent = `Cerradas: ${stats.closed_count || 0} (${stats.wins || 0}W/${stats.losses || 0}L · WR ${stats.win_rate_pct || 0}%)`;

    const opens = st.open_positions || [];
    document.getElementById('kOpenCnt').textContent = `${opens.length} / 3`;
    const armedCnt = (st.active_ambushes || []).filter(a => a.status === 'AMBUSH_ARMED').length;
    document.getElementById('kArmedCnt').textContent = `${armedCnt} Armada(s)`;
    document.getElementById('lastUpd').textContent = st.last_update || '';

    renderBrainPipeline(st);
    renderRadarTable();

    // Notificaciones L2 y Señales Matemáticas en Tiempo Real
    const notifs = st.live_notifications || [];
    if (notifs.length > 0) {
      if (LAST_NOTIF_ID === -1) {
        LAST_NOTIF_ID = notifs[0].id;
      } else {
        const fresh = notifs.filter(n => n.id > LAST_NOTIF_ID).reverse();
        fresh.forEach(n => spawnToast(n));
        if (notifs[0].id > LAST_NOTIF_ID) LAST_NOTIF_ID = notifs[0].id;
      }
    }
    const boxN = document.getElementById('boxNotifs');
    if (boxN) {
      boxN.innerHTML = notifs.map(n => `
        <div class="stream-item" onclick="selectCoin('${n.symbol !== 'BYBIT' ? n.symbol : ''}')" style="cursor:pointer;border-left:3px solid ${n.severity === 'EXECUTION' ? 'var(--green)' : (n.severity === 'SIGNAL' ? 'var(--amber)' : 'var(--cyan)')};">
          <div style="display:flex;justify-content:space-between;font-size:10.8px;font-weight:700;margin-bottom:2px;">
            <span>${n.title}</span><span style="color:var(--muted);">${n.timestamp}</span>
          </div>
          <div style="color:#cbd8f6;">${n.message}</div>
        </div>
      `).join('') || '<div style="color:var(--muted);font-size:11.8px;">Vigilando los 10 Libros Nivel 2 en vivo: aquí saltarán al instante muros de ballenas plantados/retirados, ráfagas VPIN/Hawkes y señales matemáticas Kolmogorov + Kelly.</div>';
    }

    // Posiciones abiertas
    document.getElementById('tbOpen').innerHTML = opens.map(p => {
      const u = Number(p.unrealized_pnl || 0);
      return `<tr onclick="selectCoin('${p.symbol}')" style="cursor:pointer;">
        <td><b>${p.symbol}</b></td>
        <td><span class="pill ${p.action === 'LONG' ? 'pill-long' : 'pill-short'}">${p.action} ${p.leverage}x</span></td>
        <td>${p.size}</td>
        <td>$${fmtPx(p.entry_price)}</td>
        <td>$${fmtPx(p.mark_price)}</td>
        <td style="font-size:10.8px;">SL ${fmtPx(p.sl)}<br/>TP ${fmtPx(p.tp)}</td>
        <td class="${u >= 0 ? 'pos' : 'neg'}"><b>${u >= 0 ? '+' : ''}$${u.toFixed(2)}</b></td>
        <td onclick="event.stopPropagation();"><button class="mini-btn btn-off" onclick="closePos('${p.symbol}')">Cerrar</button></td>
      </tr>`;
    }).join('') || '<tr><td colspan="8" style="color:var(--muted);">Sin posiciones abiertas. Esperando que el precio toque una Emboscada Armada.</td></tr>';

    // Tarjetas Emboscadas
    const cards = st.active_ambushes || [];
    document.getElementById('boxAmbushes').innerHTML = cards.map(c => {
      const armed = c.status === 'AMBUSH_ARMED';
      return `<div class="ambush-card ${armed ? 'ambush-armed' : 'ambush-veto'}" onclick="selectCoin('${c.symbol}')">
        <div style="display:flex;justify-content:space-between;font-weight:700;margin-bottom:3px;">
          <span>${armed ? '🎯 TRAMPA ARMADA' : '⛔ VETO IA'} · ${c.symbol} ${c.action} (${c.confidence}%)</span>
          <span style="font-size:10.8px;color:var(--muted);">${Math.round((c.remaining_sec||0)/60)}m · TP 1:${c.optimal_tp_ratio}</span>
        </div>
        <div style="color:var(--cyan);font-size:11px;margin-bottom:3px;">Banda: [$${fmtPx(c.ambush_zone_low)} – $${fmtPx(c.ambush_zone_high)}] · ${c.models_used || ''}</div>
        <div>${c.commander_thesis || ''}</div>
      </div>`;
    }).join('') || '<div style="color:var(--muted);font-size:11.8px;">Aún no hay emboscadas armadas en este ciclo; observa arriba el flujo de pensamiento mientras la IA audita candidatos.</div>';

    // Cerradas
    document.getElementById('tbClosed').innerHTML = (st.closed_pnl || []).slice(0, 8).map(c => {
      const pnl = Number(c.closed_pnl || 0);
      return `<tr>
        <td><b>${c.symbol}</b></td>
        <td>${c.position_action}</td>
        <td style="font-size:11px;">$${fmtPx(c.avg_entry_price)} → $${fmtPx(c.avg_exit_price)}</td>
        <td class="${pnl >= 0 ? 'pos' : 'neg'}"><b>${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}</b></td>
      </tr>`;
    }).join('') || '<tr><td colspan="4" style="color:var(--muted);">Sin operaciones cerradas aún.</td></tr>';
  } catch (e) {}
}

async function toggleAuto() { await apiPost('/api/bybit/controls', {auto_trade: !LAST_STATE.auto_trade}); refreshState(); }
async function toggleAi() { await apiPost('/api/bybit/controls', {ai_ambush_enabled: !LAST_STATE.ai_ambush_enabled}); refreshState(); }
async function setMirror(val) { await apiPost('/api/bybit/controls', {mirror_capital_usdt: Number(val)}); refreshState(); }
async function setAiProvider(val) { await apiPost('/api/bybit/controls', {ai_provider_mode: val}); refreshState(); }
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
async function closePos(symbol) { await apiPost('/api/bybit/close', {symbol}); refreshState(); }

window.addEventListener('resize', () => {
  if (LAST_FOCUS && LAST_FOCUS.candles) {
    drawCandlestickChart(LAST_FOCUS.candles, LAST_FOCUS.dossier || {}, LAST_FOCUS.orderbook || {}, LAST_FOCUS.ambush_card, LAST_FOCUS.open_position);
  }
});

refreshState().then(() => refreshFocus());
setInterval(refreshState, 2000);
setInterval(refreshFocus, 2500);
