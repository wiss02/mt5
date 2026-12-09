"""
Orquestador en Vivo de `Nexus Gold v4+ Institutional Pro` (`Puerto 8040` · `Magic #998920`):
- Muestreo de ticks en tiempo real (50ms / 20 Hz) para Flujo Agresor Bid/Ask + Aceleración 2da Derivada.
- Pirámide Invertida de Riesgo Cero (Free-Roll): Capa 2 (0.50x) permitida ÚNICAMENTE cuando Capa 1
  ya tiene su Stop Loss físicamente asegurado en ganancia (>= +1.35R -> Break-Even cubierto).
- Monitor ECN de Slippage Real + Escudo High-Water Mark + Explicación en Español Simple en cada pulso.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import ta

from src.core.market_clock import quote_freshness
from src.core.market_heatmap import detect_market_session
from src.core.mt5_connector import (
    MAGIC_NUMBER_V4_PRO,
    MT5Connector,
    TERMINAL_CONFIGS,
    auto_trade_allowed_after_attach,
    _is_terminal_process_running,
)
from src.core.risk_calculator import RiskCalculator
from src.hft.engine import _is_daily_rollover_blackout
from src.hft.fast_trade_manager import HFTTradeManager
from src.hft.microstructure_engine import MicroLiquidityMapper, TickOrderFlowAnalyzer, is_gold_symbol
from src.v4_pro.smart_v4_engine import (
    SmartV4Architect,
    SmartV4OrderFlowSensor,
    V4MicroTick,
    V4PlusConfig,
)

ROOT = Path(__file__).resolve().parents[2]
V4P_STATE_FILE = ROOT / "data" / "v4_pro_state.json"
V4P_MANAGED_FILE = ROOT / "data" / "v4_pro_managed.json"
MAIN_STATE_FILE = ROOT / "data" / "live_state.json"

try:
    from src.core.macro_news_engine import MacroNewsEngine
except Exception:
    MacroNewsEngine = None


def _json_clean(val: Any) -> Any:
    if isinstance(val, dict):
        return {k: _json_clean(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_json_clean(v) for v in val]
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, float) and not math.isfinite(val):
        return None
    return val


class GoldV4ProOrchestrator:
    def __init__(
        self,
        connector: Optional[MT5Connector] = None,
        risk_pct: float = 2.0,
        auto_trade: bool = False,
        state_file: Path = V4P_STATE_FILE,
        managed_file: Path = V4P_MANAGED_FILE,
    ):
        self._lock = threading.RLock()
        self.cfg = V4PlusConfig()
        self.connector = connector or MT5Connector(active_mode="DEMO")
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        self.auto_trade = bool(auto_trade)
        self.state_file = Path(state_file)

        self.risk_calculator = RiskCalculator(risk_pct=self.risk_pct, min_rr_ratio=2.0)
        self.tick_ring: Deque[V4MicroTick] = deque()
        self.orderflow_sensor = SmartV4OrderFlowSensor(self.cfg)
        self.flow_helper = TickOrderFlowAnalyzer()
        self.liquidity_mapper = MicroLiquidityMapper()
        self.architect = SmartV4Architect(risk_pct=self.risk_pct, cfg=self.cfg)
        self.trade_manager = HFTTradeManager(managed_file=managed_file, magic_filter=MAGIC_NUMBER_V4_PRO)

        self.high_water_mark: float = 0.0
        self.recent_slippage_usd: Deque[float] = deque(maxlen=5)
        self.quarantine_until_mono: float = 0.0
        self._quarantine_started_mono: float = 0.0
        self._cooldown_until_mono: float = 0.0
        self._prev_gold_pos: List[Dict[str, Any]] = []
        self._last_exit_ctx: Optional[Dict[str, Any]] = None
        self._last_exec_m5_ts_by_login: Dict[int, int] = {}
        self._last_tick_key: Tuple[float, float] = (0.0, 0.0)
        self.macro_snapshot: Dict[str, Any] = self._load_cached_macro()
        self._last_macro_refresh_mono: float = 0.0

        self.last_orderflow: Dict[str, Any] = {}
        self.last_microstructure: Dict[str, Any] = {}
        self.last_decision: Dict[str, Any] = {}
        self.recent_events: List[Dict[str, Any]] = []
        self.fast_cycles: int = 0
        self.scan_cycles: int = 0
        self.last_scan_ms: float = 0.0
        self.last_error: str = ""

        self._stop_event = threading.Event()
        self._threads: List[threading.Thread] = []
        self._manual_disconnect: bool = False
        self._last_auto_attach_mono: float = 0.0

    @staticmethod
    def _load_cached_macro() -> Dict[str, Any]:
        for cand in (MAIN_STATE_FILE, ROOT / "data" / "macro_sniper_state.json"):
            try:
                if cand.exists():
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    snap = data.get("macro_snapshot") if isinstance(data, dict) else None
                    if isinstance(snap, dict) and snap:
                        return snap
            except Exception:
                pass
        return {}

    def check_macro_shock_gate(self, tick: Dict[str, Any]) -> Tuple[bool, str, Optional[str]]:
        """
        Escudo de 0ms contra gap instantáneo de FOMC/CPI (-4m a +2m) y protección de ganancias (<= 3.5m):
        - Congela nuevas aperturas SOLO en [-2.0m, +4.0m] del impacto (y exige spread <= $0.225 en [-10m, 0m]).
        - Pasados los primeros 2 min (+2:01 post-noticia) con spread normal, 8040 queda 100% libre para cazar con Kalman + Kolmogorov.
        """
        high_evs = ((self.macro_snapshot or {}).get("news") or {}).get("high_impact_events") or []
        spread_usd = max(0.0, float(tick.get("ask", 0.0) or 0.0) - float(tick.get("bid", 0.0) or 0.0))
        protect_title: Optional[str] = None
        for ev in high_evs:
            if not isinstance(ev, dict):
                continue
            try:
                m_ev = float(ev.get("minutes_to_event"))
            except (TypeError, ValueError):
                continue
            title = str(ev.get("title") or "Evento Macro USD")
            if 0.0 < m_ev <= 3.5:
                protect_title = title
            if -2.0 <= m_ev <= 4.0:
                return (
                    True,
                    f"Escudo Impacto Macro v4+ ({title}, {m_ev:+.1f}m): protegiendo contra gap inicial; listo para disparar tras +2.0m con spread limpio.",
                    protect_title,
                )
            if -10.0 <= m_ev < -2.0 and spread_usd > 0.225:
                return (
                    True,
                    f"Escudo Spread Post-Noticia v4+ ({title}): spread actual ${spread_usd:.2f} > $0.225; esperando normalización.",
                    protect_title,
                )
        return False, "", protect_title

    def _push_event(self, level: str, msg: str) -> None:
        self.recent_events.insert(0, {"timestamp": datetime.now().strftime("%H:%M:%S"), "level": level, "message": msg})
        if len(self.recent_events) > 45:
            del self.recent_events[45:]

    def set_auto_trade(self, enabled: bool, risk_pct: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            self.auto_trade = bool(enabled)
            if risk_pct is not None:
                self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
                self.risk_calculator.risk_pct = self.risk_pct
                self.architect.risk_pct = self.risk_pct
            self._persist_locked()
            return {"auto_trade": self.auto_trade, "risk_pct": self.risk_pct}

    def connect(self, mode: Optional[str] = None) -> bool:
        with self._lock:
            self._manual_disconnect = False
            target = (mode or self.connector.active_mode or "DEMO").upper()
            if target not in TERMINAL_CONFIGS:
                self.last_error = f"Modo inválido: {target}"
                return False
            ok = self.connector.connect(target)
            if not ok:
                self.last_error = getattr(self.connector, "last_error_message", "") or "No se pudo conectar a MT5."
                return False
            self.last_error = ""
            acct = self.connector.get_account_summary() or {}
            self.high_water_mark = max(float(acct.get("balance", 0) or 0), float(acct.get("equity", 0) or 0))
            self.tick_ring.clear()
            self._push_event("SYSTEM", f"Conectado a MT5 {target}. Motor v4+ Institutional Pro activo.")
            return True

    def disconnect(self) -> None:
        with self._lock:
            self._manual_disconnect = True
            self.connector.disconnect()

    def pulse_ticks_and_guardian(self) -> None:
        with self._lock:
            if not self.connector.is_connected:
                return
            broker_sym = self.risk_calculator.resolve_symbol("XAUUSD") or "XAUUSD"
            tick = self.connector.get_symbol_tick(broker_sym)
            now_ts = time.time()
            if tick:
                b = float(tick.get("bid", 0) or 0)
                a = float(tick.get("ask", 0) or 0)
                if b > 0 and a >= b and (b, a) != self._last_tick_key:
                    self._last_tick_key = (b, a)
                    self.tick_ring.append(V4MicroTick(ts=now_ts, bid=b, ask=a))
                while self.tick_ring and (now_ts - self.tick_ring[0].ts) > self.cfg.tick_window_sec:
                    self.tick_ring.popleft()

            acts = self.trade_manager.monitor_and_manage(self.connector)
            for act in acts:
                self._push_event("GUARDIAN", act)
            self.fast_cycles += 1

    def _compute_pyramid_eligibility(self, gold_positions: List[Dict[str, Any]], tick: Dict[str, Any]) -> Tuple[bool, int, str]:
        """
        Determina si se puede abrir Cupo VIP #1 (0 posiciones), Cupo VIP #2 junto a otro especialista en ganancia,
        o Capa 2 Free-Roll propia de v4+ (cuando la Capa 1 ya tiene su SL asegurado en ganancia).
        """
        if len(gold_positions) == 0:
            return True, 0, "Pista libre para Cupo VIP Oro #1."
        if len(gold_positions) >= max(2, self.cfg.max_layers):
            return False, len(gold_positions), f"Cupos VIP Oro completos ({len(gold_positions)}/{max(2, self.cfg.max_layers)})."

        lead = gold_positions[0]
        p_type = str(lead.get("type", "")).upper()
        p_open = float(lead.get("price_open", 0) or 0)
        p_sl = float(lead.get("sl", 0) or 0)
        p_profit = float(lead.get("profit", 0) or 0)
        cur_px = float(tick.get("bid") if p_type == "BUY" else tick.get("ask"))
        sl_in_profit = (p_type == "BUY" and p_sl >= p_open > 0) or (p_type == "SELL" and 0 < p_sl <= p_open)
        dist_fav = (cur_px - p_open) if p_type == "BUY" else (p_open - cur_px)

        if int(lead.get("magic", 0) or 0) != MAGIC_NUMBER_V4_PRO:
            if sl_in_profit or (dist_fav >= 1.20 and p_profit >= 0.0):
                return True, 0, "2.º Cupo VIP Oro habilitado en sinergia con otro especialista en ganancia."
            return False, 0, "1.ª entrada de otro módulo activa: esperando Break-Even o +$1.20 a favor para 2.º Cupo VIP."

        if not self.cfg.enable_free_roll_pyramid:
            return False, 1, "Capa 2 propia desactivada."
        if sl_in_profit and dist_fav >= 5.50:
            return True, 1, "Capa 1 asegurada en ganancia: habilitada Capa 2 con Riesgo Cero (0.50x)."
        return False, 1, "Capa 1 activa: esperando asegurar Break-Even antes de considerar Capa 2."

    def scan_and_evaluate(
        self,
        *,
        forced_action: Optional[str] = None,
        risk_pct: Optional[float] = None,
        auto_execute: Optional[bool] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        with self._lock:
            if not self.connector.is_connected:
                return {"success": False, "error": "MT5 no conectado."}

            acct = self.connector.get_account_summary() or {}
            all_pos = self.connector.get_open_positions()
            gold_pos = [p for p in all_pos if is_gold_symbol(p.get("symbol", ""))]

            eq = float(acct.get("equity", 0) or 0)
            bal = float(acct.get("balance", 0) or 0)
            self.high_water_mark = max(self.high_water_mark, bal, eq)
            hwm_dd = ((self.high_water_mark - min(bal, eq)) / self.high_water_mark * 100.0) if self.high_water_mark > 0 else 0.0

            broker_sym = self.risk_calculator.resolve_symbol("XAUUSD") or "XAUUSD"
            tick = self.connector.get_symbol_tick(broker_sym)
            if not tick:
                return {"success": False, "error": f"Sin cotización para {broker_sym}."}
            if tick.get("time_utc") and quote_freshness(tick["time_utc"])[0] != "Reciente":
                return {"success": False, "status": "STALE", "error": "Mercado cerrado o cotización de Oro en pausa."}

            df_m1 = self.connector.get_ohlcv(broker_sym, timeframe="M1", count=100)
            # Sembrar anillo de ticks si recién conectó usando ticks recientes de MT5
            if len(self.tick_ring) < self.cfg.min_ticks_in_window:
                rec_ticks = self.connector.get_recent_ticks(broker_sym, count=40, lookback_sec=6)
                for rt in (rec_ticks or []):
                    rb = float(rt.get("bid", 0) or 0)
                    ra = float(rt.get("ask", 0) or 0)
                    rts = float(rt.get("time_msc", time.time() * 1000.0)) / 1000.0
                    if rb > 0 and ra >= rb:
                        self.tick_ring.append(V4MicroTick(ts=rts, bid=rb, ask=ra))

            orderflow = self.orderflow_sensor.analyze(self.tick_ring, tick, df_m1=df_m1)
            flow_compat = self.flow_helper.analyze_ticks(broker_sym, tick, df_m1=df_m1)
            liq = self.liquidity_mapper.map_microstructure(
                self.connector,
                broker_sym,
                tick,
                tick_flow=flow_compat,
                preloaded_frames={"m1": df_m1},
                account_login=int(acct.get("login") or 0),
            )

            can_layer, layer_idx, layer_note = self._compute_pyramid_eligibility(gold_pos, tick)
            now_mono = time.monotonic()
            if now_mono < self.quarantine_until_mono and len(self.tick_ring) >= 5:
                tail5 = list(self.tick_ring)[-5:]
                if (now_mono - self._quarantine_started_mono) >= 35.0 and max(t.spread for t in tail5) <= 0.22:
                    self.quarantine_until_mono = 0.0
                    self.recent_slippage_usd.clear()
                    self._push_event("SYSTEM", "Cuarentena ECN liberada por confirmación real: liquidez y spread normalizados (<= $0.22).")
            in_quarantine = now_mono < self.quarantine_until_mono

            if self._prev_gold_pos and not gold_pos:
                prev_lead = self._prev_gold_pos[0]
                prev_act = str(prev_lead.get("type", "")).upper()
                prev_open = float(prev_lead.get("price_open") or 0.0)
                exit_px_now = float(tick.get("bid" if prev_act in ("BUY", "0") else "ask") or prev_open or 0.0)
                prev_pnl = float(prev_lead.get("profit") or 0.0)
                if abs(prev_pnl) > 1e-6:
                    exit_outcome = "WIN" if prev_pnl > 0 else "LOSS"
                elif prev_open > 0 and exit_px_now > 0:
                    fav_move = (exit_px_now - prev_open) if prev_act in ("BUY", "0") else (prev_open - exit_px_now)
                    exit_outcome = "WIN" if fav_move >= 0 else "LOSS"
                else:
                    exit_outcome = "WIN"
                self._last_exit_ctx = {
                    "action": "BUY" if prev_act in ("BUY", "0") else "SELL",
                    "exit_price": exit_px_now,
                    "outcome": exit_outcome,
                    "mono": now_mono,
                }
                # Solo 10s anti-doble-clic de liquidación; el reingreso depende 100% de Kalman + Hurst + Kolmogorov
                self._cooldown_until_mono = max(self._cooldown_until_mono, now_mono + 10.0)
            self._prev_gold_pos = list(gold_pos)

            login_now = int(acct.get("login") or 0)
            exec_m5_ts = int(self._last_exec_m5_ts_by_login.get(login_now, 0) or 0)
            exit_arg = None
            if isinstance(self._last_exit_ctx, dict) and self._last_exit_ctx.get("mono"):
                exit_arg = {
                    "action": self._last_exit_ctx["action"],
                    "exit_price": self._last_exit_ctx["exit_price"],
                    "outcome": self._last_exit_ctx.get("outcome", "WIN"),
                    "age_sec": round(max(0.0, time.monotonic() - float(self._last_exit_ctx["mono"])), 1),
                    "m5_closed_ts": exec_m5_ts,
                }
            elif exec_m5_ts > 0:
                exit_arg = {"m5_closed_ts": exec_m5_ts}

            from src.core.cfd_opus_coordinator import get_cfd_opus_coordinator
            from src.core.gold_l2_sensor import extract_dxy_context_from_macro_state, get_shared_gold_l2_snapshot

            l2_snap = get_shared_gold_l2_snapshot(allow_network=bool(self.auto_trade))
            dxy_ctx = extract_dxy_context_from_macro_state(self.macro_snapshot)
            opus_coord = get_cfd_opus_coordinator()
            opus_dir = opus_coord.get_active_directive(broker_sym)
            tick_enriched = {**tick, "gold_l2": l2_snap, "dxy_context": dxy_ctx, "opus_directive": opus_dir}
            if self.auto_trade:
                opus_coord.maybe_enqueue_regime_audit(
                    symbol=broker_sym,
                    liq=liq,
                    dxy_context=dxy_ctx,
                    l2_snapshot=l2_snap,
                    account_mode=str(acct.get("mode") or "REAL"),
                )

            decision = self.architect.evaluate_v4_opportunity(
                symbol=broker_sym,
                tick=tick_enriched,
                orderflow=orderflow,
                liq=liq,
                account=acct,
                open_positions=all_pos,
                df_m1=df_m1,
                forced_action=forced_action,
                risk_pct=risk_pct if risk_pct is not None else self.risk_pct,
                hwm_drawdown_pct=round(hwm_dd, 2),
                in_slippage_quarantine=in_quarantine,
                layer_index=layer_idx if can_layer else 0,
                last_exit_context=exit_arg,
            )
            decision["pyramid_note"] = layer_note
            decision["hwm_drawdown_pct"] = round(hwm_dd, 2)

            macro_blk, macro_msg, protect_ev_title = self.check_macro_shock_gate(tick)
            if protect_ev_title and gold_pos:
                for gp in gold_pos:
                    if int(gp.get("magic") or 0) != MAGIC_NUMBER_V4_PRO:
                        continue
                    p_open = float(gp.get("price_open") or 0.0)
                    p_sl = float(gp.get("sl") or 0.0)
                    p_tp = float(gp.get("tp") or 0.0)
                    p_buy = str(gp.get("type", "")).upper() in ("BUY", "COMPRA", "0")
                    cur_px = float(tick.get("bid" if p_buy else "ask") or gp.get("current_price") or 0.0)
                    init_r = abs(p_open - p_sl) if (p_open > 0 and p_sl > 0) else 0.0
                    fav_r = (((cur_px - p_open) if p_buy else (p_open - cur_px)) / init_r) if init_r > 0 else 0.0
                    already_safe = (p_sl >= p_open) if p_buy else (0 < p_sl <= p_open)
                    if fav_r >= 0.55 and not already_safe:
                        safe_sl = round(p_open + (0.15 * init_r if p_buy else -0.15 * init_r), int(tick.get("digits", 2)))
                        if self.connector.modify_position(int(gp["ticket"]), sl=safe_sl, tp=p_tp):
                            self._push_event(
                                "GUARDIAN",
                                f"🛡️ [v4+ ESCUDO PRE-NOTICIA] #{gp['ticket']} asegurado en Break-Even ({safe_sl}) antes de {protect_ev_title}.",
                            )

            if macro_blk and forced_action is None and decision.get("approved"):
                decision = dict(
                    decision,
                    approved=False,
                    verdict="HOLD",
                    reason_code="escudo_impacto_macro_v4",
                    plain_es=macro_msg,
                )

            self.last_orderflow = orderflow
            self.last_microstructure = liq
            self.last_decision = decision
            self.scan_cycles += 1
            self.last_scan_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            should_auto = self.auto_trade if auto_execute is None else bool(auto_execute)
            execution = None
            if should_auto and forced_action is None and decision.get("approved") and can_layer and not macro_blk:
                ro_blk, ro_msg = _is_daily_rollover_blackout(broker_sym)
                if not ro_blk and time.monotonic() >= self._cooldown_until_mono:
                    # En Capa 2 exigir que apunte en la MISMA dirección que la Capa 1
                    if layer_idx == 0 or str(gold_pos[0].get("type", "")).upper() == decision["action"]:
                        execution = self._execute_locked(broker_sym, decision, acct)

            self._persist_locked(account=acct, open_positions=gold_pos)
            return {
                "success": True,
                "broker_symbol": broker_sym,
                "orderflow": orderflow,
                "microstructure": liq,
                "decision": decision,
                "execution": execution,
                "scan_ms": self.last_scan_ms,
            }

    def _execute_locked(self, broker_symbol: str, decision: Dict[str, Any], account: Dict[str, Any]) -> Dict[str, Any]:
        from src.core.cfd_gold_arbitrator import (
            confirm_gold_m5_fill,
            evaluate_opus_circuit_breaker,
            release_gold_m5_claim,
            try_claim_gold_m5_slot,
        )

        action = decision["action"]
        lot = float(decision["approved_lot"])
        sl = float(decision["optimal_sl"])
        tp = float(decision["optimal_tp"])
        req_px = float(decision["entry_price"])
        login_exec = int(account.get("login") or 0)
        m5_ts = int(decision.get("m5_closed_ts") or 0)
        m5_age = float((self.last_microstructure or {}).get("m5_age_sec") or 0.0)

        cb = evaluate_opus_circuit_breaker(
            account=account,
            tick={"bid": req_px, "ask": req_px},
            candidate_signal=decision,
        )
        if cb.get("blocked"):
            self._push_event("GUARDIAN", cb["reason_es"])
            return {"success": False, "error": cb["reason_es"], "shadow_only": bool(cb.get("shadow_only"))}
        if float(cb.get("risk_multiplier", 1.0)) < 1.0:
            v_step = float((decision.get("lot_details") or {}).get("volume_step", 0.01) or 0.01)
            v_min = float((decision.get("lot_details") or {}).get("volume_min", 0.01) or 0.01)
            lot = round(max(v_min, int((lot * float(cb["risk_multiplier"])) / v_step) * v_step), 2)

        claim = try_claim_gold_m5_slot(
            account_login=login_exec,
            m5_closed_ts=m5_ts,
            bot_id="V4_8040",
            m5_age_sec=m5_age,
        )
        if not claim.get("allowed"):
            self._push_event("GUARDIAN", claim["reason_es"])
            return {"success": False, "error": claim["reason_es"]}

        layer_tag = f"L{int(decision.get('layer_index', 0)) + 1}"
        comment = f"V4P-{layer_tag}-{int(decision.get('setup_score', 86))}"

        try:
            res = self.connector.open_order(
                symbol=broker_symbol,
                order_type=action,
                volume=lot,
                sl=sl,
                tp=tp,
                comment=comment,
                risk_pct=float(decision.get("effective_risk_pct", self.risk_pct)),
                expected_login=account.get("login"),
                magic=MAGIC_NUMBER_V4_PRO,
                structural_confirmation=True,
            )
        except TypeError:
            res = self.connector.open_order(
                symbol=broker_symbol,
                order_type=action,
                volume=lot,
                sl=sl,
                tp=tp,
                comment=comment,
                risk_pct=float(decision.get("effective_risk_pct", self.risk_pct)),
                expected_login=account.get("login"),
            )
        if not res.get("success"):
            release_gold_m5_claim(login_exec, m5_ts, "V4_8040")
            err = res.get("error", "Error ejecutando orden v4+.")
            self._push_event("ERROR", err)
            return {"success": False, "error": err}
        confirm_gold_m5_fill(login_exec, m5_ts, "V4_8040")

        fill_px = float(res.get("price", req_px))
        direction = 1 if action == "BUY" else -1
        adv_slip = max(0.0, (fill_px - req_px) * direction)
        self.recent_slippage_usd.append(round(adv_slip, 3))
        if len(self.recent_slippage_usd) >= 3:
            avg_slip = sum(self.recent_slippage_usd) / len(self.recent_slippage_usd)
            if avg_slip > self.cfg.max_avg_slippage_usd:
                self._quarantine_started_mono = time.monotonic()
                self.quarantine_until_mono = self._quarantine_started_mono + self.cfg.toxicity_quarantine_sec
                self._push_event("WARNING", f"Toxicidad del bróker detectada (slippage medio ${avg_slip:.2f}): esperando normalización de spread.")

        ticket = int(res["ticket"])
        login_exec = int(account.get("login") or 0)
        if int(decision.get("m5_closed_ts") or 0) > 0:
            self._last_exec_m5_ts_by_login[login_exec] = int(decision["m5_closed_ts"])
        self.trade_manager.register_position(
            ticket=ticket,
            account_login=int(account.get("login") or 0),
            symbol=broker_symbol,
            pos_type=action,
            price_open=fill_px,
            sl=sl,
            tp=tp,
            trade_style=str(decision.get("trade_style", "DIRECT_1_TO_2")),
            is_counter_trend=bool(decision.get("is_counter_trend", False)),
            runner_potential=bool(decision.get("runner_potential", False)),
            breakeven_trigger_r=float(decision.get("breakeven_trigger_r", 1.35)),
        )
        self._cooldown_until_mono = time.monotonic() + 10.0
        msg = (
            f"🚀 [v4+ {layer_tag} #{ticket}] {broker_symbol} {action} {res.get('volume', lot)}L @ {fill_px:.2f} | "
            f"SL {sl:.2f} | TP {tp:.2f} | Slip ${adv_slip:.2f}"
        )
        self._push_event("EXECUTION", msg)
        return {
            "success": True,
            "ticket": ticket,
            "symbol": broker_symbol,
            "action": action,
            "volume": res.get("volume", lot),
            "entry_price": fill_px,
            "sl": sl,
            "tp": tp,
            "slippage_usd": round(adv_slip, 2),
        }

    def execute_manual(self, action: str = "AUTO", risk_pct: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            if not self.connector.is_connected:
                return {"success": False, "error": "Conecta primero MetaTrader 5."}
            req_act = action.upper() if action and action.upper() in ("BUY", "SELL") else None
            scan = self.scan_and_evaluate(forced_action=req_act, risk_pct=risk_pct, auto_execute=False)
            if not scan.get("success"):
                return scan
            dec = scan["decision"]
            if not dec.get("approved"):
                return {"success": False, "error": dec.get("plain_es", "No aprobado por escudos v4+.")}
            acct = self.connector.get_account_summary() or {}
            return self._execute_locked(scan["broker_symbol"], dec, acct)

    def close_gold_positions(self, ticket: Optional[int] = None) -> Dict[str, Any]:
        with self._lock:
            if not self.connector.is_connected:
                return {"success": False, "message": "MT5 no conectado."}
            positions = self.connector.get_open_positions()
            if ticket is not None:
                match = next((p for p in positions if int(p.get("ticket", 0)) == int(ticket)), None)
                if not match or not is_gold_symbol(match.get("symbol", "")):
                    return {"success": False, "message": "Solo se cierran posiciones de Oro (XAUUSD)."}
                try:
                    ok = self.connector.close_position(int(ticket), magic=MAGIC_NUMBER_V4_PRO)
                except TypeError:
                    ok = self.connector.close_position(int(ticket))
                return {"success": ok, "message": f"Posición #{ticket} cerrada." if ok else "No se pudo cerrar."}
            closed = 0
            for p in positions:
                if is_gold_symbol(p.get("symbol", "")):
                    try:
                        ok = self.connector.close_position(int(p["ticket"]), magic=MAGIC_NUMBER_V4_PRO)
                    except TypeError:
                        ok = self.connector.close_position(int(p["ticket"]))
                    if ok:
                        closed += 1
            return {"success": True, "closed": closed, "message": f"Cerradas {closed} posiciones de Oro."}

    def get_chart_payload(self, timeframe: str = "M1") -> Dict[str, Any]:
        with self._lock:
            if not self.connector.is_connected:
                return {"connected": False, "candles": [], "levels": {}}
            broker_sym = self.risk_calculator.resolve_symbol("XAUUSD") or "XAUUSD"
            tf = timeframe.upper() if timeframe.upper() in ("M1", "M5", "M15", "H1") else "M1"
            df = self.connector.get_ohlcv(broker_sym, timeframe=tf, count=100)
            if df is None or len(df) == 0:
                return {"connected": True, "symbol": broker_sym, "candles": [], "levels": {}}
            c = df["close"].astype(float)
            h = df["high"].astype(float)
            l = df["low"].astype(float)
            v_col = "volume" if "volume" in df.columns else ("tick_volume" if "tick_volume" in df.columns else None)
            vol = df[v_col].astype(float).clip(lower=1.0) if v_col else c * 0 + 1.0
            out = df.copy()
            out["ema9"] = ta.trend.ema_indicator(c, window=9)
            out["ema21"] = ta.trend.ema_indicator(c, window=21)
            out["vwap"] = (((h + l + c) / 3.0) * vol).cumsum() / vol.cumsum()
            w_info = (self.last_decision or {}).get("wall_info") or {}
            levels = {
                "optimal_sl": self.last_decision.get("optimal_sl"),
                "target_1_to_2": self.last_decision.get("target_1_to_2"),
                "optimal_tp": self.last_decision.get("optimal_tp"),
                "next_wall_10": w_info.get("next_wall_usd"),
            }
            return {"connected": True, "symbol": broker_sym, "timeframe": tf, "candles": out.to_dict(orient="records"), "levels": levels}

    def _persist_locked(
        self,
        *,
        account: Optional[Dict[str, Any]] = None,
        open_positions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        acct = account if account is not None else (self.connector.get_account_summary() if self.connector.is_connected else {})
        pos = open_positions if open_positions is not None else (
            [p for p in self.connector.get_open_positions() if is_gold_symbol(p.get("symbol", ""))]
            if self.connector.is_connected
            else []
        )
        avg_slip = round(sum(self.recent_slippage_usd) / len(self.recent_slippage_usd), 3) if self.recent_slippage_usd else 0.0
        state = {
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "connected": bool(self.connector.is_connected and acct),
            "mode": acct.get("mode", self.connector.active_mode),
            "auto_trade": self.auto_trade,
            "risk_pct": self.risk_pct,
            "account": acct,
            "open_positions": pos,
            "telemetry": {
                "fast_cycles": self.fast_cycles,
                "scan_cycles": self.scan_cycles,
                "last_scan_ms": self.last_scan_ms,
                "avg_slippage_usd": avg_slip,
                "high_water_mark": round(self.high_water_mark, 2),
                "in_quarantine": time.monotonic() < self.quarantine_until_mono,
            },
            "session": detect_market_session(),
            "orderflow": self.last_orderflow,
            "microstructure": self.last_microstructure,
            "decision": self.last_decision,
            "filter_counts": dict(self.architect.filter_counts),
            "recent_events": self.recent_events[:25],
        }
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(_json_clean(state), indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_file)
        except Exception:
            pass
        return state

    def get_snapshot(self, timeframe: str = "M1") -> Dict[str, Any]:
        with self._lock:
            snap = self._persist_locked()
            snap["chart"] = self.get_chart_payload(timeframe=timeframe)
            return snap

    def try_auto_connect_visible_terminal(self) -> bool:
        prev_mode = "DEMO"
        try:
            if self.state_file.exists():
                prev = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(prev, dict):
                    self.auto_trade = bool(prev.get("auto_trade", False))
                    if str(prev.get("mode", "")).upper() in ("DEMO", "REAL"):
                        prev_mode = str(prev["mode"]).upper()
                        self.connector.active_mode = prev_mode
                    if prev.get("risk_pct") is not None:
                        self.risk_pct = min(2.0, max(0.25, float(prev["risk_pct"])))
        except Exception:
            pass
        for cand_mode in (prev_mode, "REAL" if prev_mode != "REAL" else "DEMO"):
            t_path = TERMINAL_CONFIGS.get(cand_mode, {}).get("path")
            if t_path and _is_terminal_process_running(t_path):
                if self.connect(cand_mode):
                    if self.auto_trade and not auto_trade_allowed_after_attach(
                        prev_mode, self.connector.active_mode, self.auto_trade
                    ):
                        self.auto_trade = False
                        print(
                            f"[SEGURIDAD v4+] Auto-Trade guardado en {prev_mode} pero el terminal visible es "
                            f"{self.connector.active_mode}: se acopla en modo observación (Auto-Trade OFF).",
                            flush=True,
                        )
                    try:
                        self.scan_and_evaluate(auto_execute=False)
                    except Exception:
                        pass
                    return True
        return False

    def _fast_loop(self) -> None:
        while not self._stop_event.wait(0.05):
            try:
                if self.connector.is_connected:
                    self.pulse_ticks_and_guardian()
            except Exception:
                logging.exception("Error en lazo de ticks v4+")

    def _eval_loop(self) -> None:
        macro_engine = MacroNewsEngine() if MacroNewsEngine is not None else None
        while not self._stop_event.wait(0.50):
            try:
                now_m = time.monotonic()
                if now_m - self._last_macro_refresh_mono >= 45.0:
                    self._last_macro_refresh_mono = now_m
                    cached = self._load_cached_macro()
                    if cached:
                        self.macro_snapshot = cached
                    if macro_engine is not None:
                        try:
                            fresh = macro_engine.get_macro_snapshot("XAUUSD")
                            if isinstance(fresh, dict) and fresh:
                                self.macro_snapshot = fresh
                        except Exception:
                            pass
                if not self.connector.is_connected and not self._manual_disconnect:
                    if now_m - self._last_auto_attach_mono >= 4.0:
                        self._last_auto_attach_mono = now_m
                        self.try_auto_connect_visible_terminal()
                if self.connector.is_connected:
                    self.scan_and_evaluate()
            except Exception:
                logging.exception("Error en evaluador v4+")

    def start_background_threads(self) -> None:
        if self._threads:
            return
        self._stop_event.clear()
        for nm, fn in (("v4p-ticks", self._fast_loop), ("v4p-brain", self._eval_loop)):
            th = threading.Thread(target=fn, name=nm, daemon=True)
            th.start()
            self._threads.append(th)

    def stop_background_threads(self) -> None:
        self._stop_event.set()
        self._threads.clear()
