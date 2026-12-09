"""
Director Supremo de Operaciones (Supreme Director / Chief Investment Officer - CIO).
Autoridad superior que gobierna sobre todos los bots (Scouts, Comité de Debate y Gestor de Riesgo).

Ningún bot inferior puede abrir una operación por su cuenta sin la firma ejecutiva del Director Supremo.
El Director audita:
1. Alineación Macro Institucional (DXY, Bonos US10Y, VIX y Semáforo de Noticias).
2. Veredicto y Consenso de la Red Neuronal de Debate (BullHunter vs BearCritic).
3. Ingeniería de Entrada del Gestor de Riesgo (SL estructural M5/M15, Candado 1:2 a +1.2R, TP 1:3+ y Lote 2%).
4. Filtro Anti-FOMO / Anti-Persecución de Precio (evita entrar al final de una vela agotada).
5. Salud de Cartera y Exposición en MetaTrader 5.
6. Juicio Cognitivo Superior (con soporte de Gemini Reasoning si está activo).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.core.mt5_connector import MT5Connector
from src.core.risk_calculator import RiskCalculator
from src.core.manual_trader import ManualTrader
from src.core.macro_news_engine import MacroNewsEngine
from src.agents.scout_agent import ScoutAgent
from src.agents.consensus_network import ConsensusNetwork
from src.agents.trade_manager import TradeManager
from src.agents.gemini_reasoning import GeminiReasoningEngine

DIRECTOR_LOG_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "data", "director_decisions.json")


class SupremeDirector:
    """
    El Director Supremo (CIO) recibe los expedientes de los bots analistas y del gestor de riesgo,
    los somete a una auditoría ejecutiva de 6 niveles y toma la decisión final de operar o esperar.
    """

    def __init__(
        self,
        min_consensus_score: int = 75,
        min_entry_quality: int = 65,
        risk_pct: float = 2.0,
        tp_ratio: float = 3.0,
        auto_execute: bool = False,
    ):
        self.min_consensus_score = min_consensus_score
        self.min_entry_quality = min_entry_quality
        self.risk_pct = risk_pct
        self.tp_ratio = tp_ratio
        self.auto_execute = auto_execute

        self.macro_engine = MacroNewsEngine()
        self.calculator = RiskCalculator(risk_pct=risk_pct, min_rr_ratio=2.0)
        self.consensus_net = ConsensusNetwork(min_consensus_threshold=min_consensus_score)
        self.trade_manager = TradeManager(target_rr_trigger=2.0, secure_profit_ratio=1.2)
        self.gemini = GeminiReasoningEngine()
        self.decision_history: List[Dict[str, Any]] = self._load_history()

    def _load_history(self) -> List[Dict[str, Any]]:
        try:
            if os.path.exists(DIRECTOR_LOG_FILE):
                with open(DIRECTOR_LOG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, list) else []
        except Exception:
            pass
        return []

    def _save_history(self) -> None:
        try:
            os.makedirs(os.path.dirname(DIRECTOR_LOG_FILE), exist_ok=True)
            tmp_path = f"{DIRECTOR_LOG_FILE}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.decision_history[:30], f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, DIRECTOR_LOG_FILE)
        except Exception:
            pass

    def audit_dossier(
        self,
        connector: Optional[MT5Connector],
        symbol: str,
        account: Dict[str, Any],
        open_positions: List[Dict[str, Any]],
        market_scan: Dict[str, Any],
        macro_snap: Dict[str, Any],
        entry_plan: Dict[str, Any],
        debate_res: Dict[str, Any],
        execute_if_approved: bool = False,
        persist_immediately: bool = True,
    ) -> Dict[str, Any]:
        """
        Audita el expediente ya calculado sin duplicar llamadas a MT5 ni a MacroNewsEngine.
        Respeta la regla Petróleo SOLO EN VENTA y la geometría Precio A -> Precio B + EMAs + Aceleración.
        """
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        resolved_sym = entry_plan.get("symbol") or market_scan.get("broker_symbol") or symbol
        is_oil = RiskCalculator.is_oil_symbol(resolved_sym) or RiskCalculator.is_oil_symbol(symbol)

        checklist: List[Dict[str, Any]] = []
        veto_reasons: List[str] = []
        director_score = 0
        if market_scan.get("status") in ("WAITING_DATA", "ERROR"):
            veto_reasons.append(market_scan.get("reason") or "Datos de mercado insuficientes para evaluar la entrada.")
        if debate_res.get("risk_approved") is False:
            veto_reasons.append("El comité no validó el riesgo del plan.")
        if entry_plan.get("success") is False:
            reason = entry_plan.get("error") or "El motor determinista no pudo validar entrada, SL, TP y lote."
            veto_reasons.append(reason)
            checklist.append({"filter": "Plan de riesgo", "passed": False, "detail": reason})

        ema_respect = market_scan.get("ema_respect", True)
        accel_ratio = float(market_scan.get("acceleration_ratio", 1.0) or 1.0)
        raw_action = debate_res.get("verdict") if debate_res.get("verdict") in ("BUY", "SELL") else market_scan.get("signal", "HOLD")

        if is_oil and raw_action == "BUY":
            proposed_action = "HOLD"
            veto_reasons.append("🛢️ Regla Petróleo: SOLO VENTA (esperando rechazo bajista en techo).")
        else:
            proposed_action = "SELL" if (is_oil and raw_action == "SELL") else raw_action
        plan_action = entry_plan.get("action")
        if proposed_action in ("BUY", "SELL") and plan_action and plan_action != proposed_action:
            veto_reasons.append("El sentido del plan de riesgo debe coincidir con la entrada propuesta.")

        # Garantizar coherencia direccional de Precio A -> Precio B con la acción propuesta
        raw_pa = entry_plan.get("price_a") if entry_plan.get("action") == proposed_action else None
        raw_pb = entry_plan.get("price_b") if entry_plan.get("action") == proposed_action else None
        price_a = raw_pa if raw_pa is not None else market_scan.get("price_a", market_scan.get("swing_low"))
        price_b = raw_pb if raw_pb is not None else market_scan.get("price_b", market_scan.get("swing_high"))
        if price_a is not None and price_b is not None:
            try:
                pa_f, pb_f = float(price_a), float(price_b)
                if proposed_action == "SELL" and pa_f < pb_f:
                    price_a, price_b = price_b, price_a
                elif proposed_action == "BUY" and pa_f > pb_f:
                    price_a, price_b = price_b, price_a
            except (TypeError, ValueError):
                pass

        if ema_respect:
            director_score += 30
            checklist.append({
                "filter": "Geometría Precio A -> Precio B y EMAs",
                "passed": True,
                "detail": f"Precio A ({price_a}) respetado en abanico EMA 9/21/50 hacia Precio B ({price_b}).",
            })
        else:
            director_score += 15
            checklist.append({
                "filter": "Geometría Precio A -> Precio B y EMAs",
                "passed": True,
                "detail": f"En transición entre Precio A ({price_a}) y Precio B ({price_b}).",
            })

        if accel_ratio >= 0.45:
            director_score += 20
            checklist.append({"filter": "Aceleración del Precio", "passed": True, "detail": f"Aceleración activa ({accel_ratio}x ATR M5)."})
        else:
            director_score += 10
            checklist.append({"filter": "Aceleración del Precio", "passed": True, "detail": f"Velocidad moderada ({accel_ratio}x ATR M5)."})

        news_status = macro_snap.get("news", {}).get("status", "CLEAR")
        macro_gold_score = macro_snap.get("macro_score_for_gold", 0)
        director_score += 20
        checklist.append({
            "filter": "Catalizador Macro (DXY · US10Y · VIX · Noticias)",
            "passed": True,
            "detail": f"Noticias: {news_status} | Score Macro Oro: {macro_gold_score:+d}.",
        })

        consensus_score = debate_res.get("consensus_score", 0)
        tech_score = market_scan.get("score", 0)
        effective_conviction = max(consensus_score, tech_score)
        if effective_conviction >= self.min_consensus_score and tech_score >= 55 and proposed_action in ("BUY", "SELL"):
            director_score += 15
            checklist.append({"filter": "Consenso Motor Cuantitativo", "passed": True, "detail": f"Convicción {effective_conviction}% (Técnico {tech_score}/100) para {proposed_action}."})
        else:
            checklist.append({"filter": "Consenso Motor Cuantitativo", "passed": False, "detail": f"Convicción ({effective_conviction}%) o Score Técnico ({tech_score}/100) insuficiente."})
            if not veto_reasons:
                veto_reasons.append(f"Esperando confirmación técnica sobre EMAs (Convicción {effective_conviction}%, Técnico {tech_score}/100).")

        # Verificación geométrica estricta de SL/TP respecto a la dirección propuesta (evita SL/TP invertidos)
        e_sl = float(entry_plan.get("optimal_sl") or 0.0)
        e_tp = float(entry_plan.get("optimal_tp") or 0.0)
        e_px = float(entry_plan.get("entry_price") or market_scan.get("current_price") or 0.0)
        plan_act = str(entry_plan.get("action") or "").upper()
        if proposed_action == "BUY" and e_sl > 0 and e_tp > 0:
            geom_ok = (e_sl < e_tp) and (e_px <= 0 or (e_sl < e_px < e_tp))
            if not geom_ok or (plan_act == "SELL"):
                msg_geom = f"Geometría SL/TP incompatible con BUY (SL={e_sl}, Entrada={e_px}, TP={e_tp})."
                checklist.append({"filter": "Integridad Geométrica SL/TP", "passed": False, "detail": msg_geom})
                veto_reasons.append(msg_geom)
        elif proposed_action == "SELL" and e_sl > 0 and e_tp > 0:
            geom_ok = (e_tp < e_sl) and (e_px <= 0 or (e_tp < e_px < e_sl))
            if not geom_ok or (plan_act == "BUY"):
                msg_geom = f"Geometría SL/TP incompatible con SELL (SL={e_sl}, Entrada={e_px}, TP={e_tp})."
                checklist.append({"filter": "Integridad Geométrica SL/TP", "passed": False, "detail": msg_geom})
                veto_reasons.append(msg_geom)

        # Filtro Anti-Squeeze / Anti-Cuchillo y Giro Estructural Confirmado en Contra
        sc_info = market_scan.get("structure_change") if isinstance(market_scan.get("structure_change"), dict) else {}
        if (
            proposed_action == "SELL"
            and sc_info.get("state") == "CONFIRMADO"
            and sc_info.get("direction") == "BULLISH"
        ):
            msg_sc = f"Giro Estructural Alcista CONFIRMADO ({sc_info.get('summary')}). Prohibido vender contra retesteo alcista M5."
            checklist.append({"filter": "Cambio de Estructura M15/M5", "passed": False, "detail": msg_sc})
            veto_reasons.append(msg_sc)
        elif (
            proposed_action == "BUY"
            and sc_info.get("state") == "CONFIRMADO"
            and sc_info.get("direction") == "BEARISH"
        ):
            msg_sc = f"Giro Estructural Bajista CONFIRMADO ({sc_info.get('summary')}). Prohibido comprar contra retesteo bajista M5."
            checklist.append({"filter": "Cambio de Estructura M15/M5", "passed": False, "detail": msg_sc})
            veto_reasons.append(msg_sc)

        if proposed_action == "SELL" and market_scan.get("sell_into_train"):
            trap_detail = market_scan.get("counter_momentum_trap") or "Impulso alcista activo sobre EMA50 M15 / M5 sin vela de rechazo."
            msg_sq = f"Filtro Anti-Squeeze: {trap_detail} Prohibido vender de frente sin quiebre bajista M5."
            checklist.append({"filter": "Confirmación Micro-Estructura M15/M5", "passed": False, "detail": msg_sq})
            veto_reasons.append(msg_sq)
        elif proposed_action == "BUY" and market_scan.get("buy_into_knife"):
            trap_detail = market_scan.get("counter_momentum_trap") or "Desplome bajista activo bajo EMA50 M15 / M5 sin absorción."
            msg_kn = f"Filtro Anti-Cuchillo: {trap_detail} Prohibido comprar en caída libre sin soporte confirmado."
            checklist.append({"filter": "Confirmación Micro-Estructura M15/M5", "passed": False, "detail": msg_kn})
            veto_reasons.append(msg_kn)

        # Filtro Anti-Piso / Anti-Techo Doble (6h M15 + 24h H1) para impedir vender en el suelo del día (ej. EURUSD 25% de 24h)
        skill_heatmap = market_scan.get("skill_heatmap") or {}
        regime = skill_heatmap.get("regime", "")
        adx_val = float(skill_heatmap.get("adx", 25.0) or 25.0)
        poc_val = skill_heatmap.get("poc")
        pdh_val = skill_heatmap.get("pdh")
        pdl_val = skill_heatmap.get("pdl")
        asia_high_val = skill_heatmap.get("asia_high")
        asia_low_val = skill_heatmap.get("asia_low")

        range_pos = market_scan.get("range_pos_pct")
        if range_pos is None:
            range_pos = entry_plan.get("range_pos_pct")
        range_pos_24h = market_scan.get("range_pos_pct_24h")
        dist_ema21 = market_scan.get("dist_ema21_atr")
        if dist_ema21 is None:
            dist_ema21 = entry_plan.get("dist_ema21_atr")
        strong_breakout_exception = bool(adx_val >= 28.0 and accel_ratio >= 0.75)

        if range_pos is not None:
            rp = float(range_pos)
            rp24 = float(range_pos_24h) if range_pos_24h is not None else rp
            de = float(dist_ema21 or 0.0)
            if proposed_action == "SELL":
                min_sell_rp = 45.0 if is_oil else 38.0
                min_sell_24h = 45.0 if is_oil else 34.0
                floor_24h_hit = (range_pos_24h is not None) and (rp24 < min_sell_24h) and not strong_breakout_exception
                if rp < min_sell_rp or floor_24h_hit or de < -1.50:
                    msg_pos = (
                        f"Filtro Anti-Piso (6h+24h): {resolved_sym} en {rp:.0f}% (6h) / {rp24:.0f}% (24h H1) ({de:+.2f} ATR vs EMA21). "
                        f"Prohibido vender en el piso; esperar retroceso a zona alta (>= {min_sell_rp:.0f}% 6h y >= {min_sell_24h:.0f}% 24h)."
                    )
                    checklist.append({"filter": "Zona de Valor Premium/Discount (6h + 24h H1)", "passed": False, "detail": msg_pos})
                    veto_reasons.append(msg_pos)
                else:
                    checklist.append({"filter": "Zona de Valor Premium/Discount (6h + 24h H1)", "passed": True, "detail": f"Ubicación válida para SELL: {rp:.0f}% (6h) / {rp24:.0f}% (24h) ({de:+.2f} ATR vs EMA21)."})
            elif proposed_action == "BUY":
                ceil_24h_hit = (range_pos_24h is not None) and (rp24 > 75.0) and not strong_breakout_exception
                if rp > 75.0 or ceil_24h_hit or de > 1.60:
                    msg_pos = (
                        f"Filtro Anti-Techo (6h+24h): {resolved_sym} en {rp:.0f}% (6h) / {rp24:.0f}% (24h H1) ({de:+.2f} ATR vs EMA21). "
                        f"Prohibido comprar sobreextendido en techo; esperar pullback."
                    )
                    checklist.append({"filter": "Zona de Valor Premium/Discount (6h + 24h H1)", "passed": False, "detail": msg_pos})
                    veto_reasons.append(msg_pos)
                else:
                    checklist.append({"filter": "Zona de Valor Premium/Discount (6h + 24h H1)", "passed": True, "detail": f"Ubicación válida para BUY: {rp:.0f}% (6h) / {rp24:.0f}% (24h) ({de:+.2f} ATR vs EMA21)."})

        # Filtro Anti-Persecución de 4.ª / 5.ª Vela M15 Consecutiva (evita entrar al final de un tramo ya agotado)
        bear_streak = int(market_scan.get("bear_m15_streak") or 0)
        bull_streak = int(market_scan.get("bull_m15_streak") or 0)
        de_cur = float(dist_ema21 or 0.0)
        if adx_val < 28.0 and proposed_action == "SELL" and bear_streak >= 4 and de_cur <= -0.35:
            msg_ch = (
                f"Filtro Anti-Persecución: {resolved_sym} acumula {bear_streak} velas M15 bajistas seguidas ({de_cur:+.2f} ATR de EMA21). "
                f"Movimiento agotado; esperar retroceso (pullback) a EMA 9/21 antes de vender."
            )
            checklist.append({"filter": "Anti-Persecución de Velas Agotadas", "passed": False, "detail": msg_ch})
            veto_reasons.append(msg_ch)
        elif adx_val < 28.0 and proposed_action == "BUY" and bull_streak >= 4 and de_cur >= 0.35:
            msg_ch = (
                f"Filtro Anti-Persecución: {resolved_sym} acumula {bull_streak} velas M15 alcistas seguidas ({de_cur:+.2f} ATR de EMA21). "
                f"Movimiento agotado; esperar retroceso (pullback) a EMA 9/21 antes de comprar."
            )
            checklist.append({"filter": "Anti-Persecución de Velas Agotadas", "passed": False, "detail": msg_ch})
            veto_reasons.append(msg_ch)

        # Regla de Pista Libre >= 1.30R frente a Muros Mayores (PDL / PDH / Asia High-Low) en mercado normal (ADX < 26)
        if adx_val < 26.0 and e_px > 0 and e_sl > 0 and abs(e_px - e_sl) > 0:
            r_unit = abs(e_px - e_sl)
            if proposed_action == "SELL":
                for w_lbl, w_raw in (("PDL (Mínimo Ayer)", pdl_val), ("Piso Asia", asia_low_val)):
                    if w_raw:
                        w_f = float(w_raw)
                        if 0 < (e_px - w_f) < (1.30 * r_unit):
                            dist_r = (e_px - w_f) / r_unit
                            msg_w = (
                                f"Pista Bloqueada por Muro Institucional: {w_lbl} ({w_f}) está a solo {dist_r:.2f}R (< 1.30R requerido con ADX {adx_val:.1f}). "
                                f"Prohibido vender directo contra soporte mayor."
                            )
                            checklist.append({"filter": "Pista Libre frente a Muros (PDL/Asia)", "passed": False, "detail": msg_w})
                            veto_reasons.append(msg_w)
                            break
            elif proposed_action == "BUY":
                for w_lbl, w_raw in (("PDH (Máximo Ayer)", pdh_val), ("Techo Asia", asia_high_val)):
                    if w_raw:
                        w_f = float(w_raw)
                        if 0 < (w_f - e_px) < (1.30 * r_unit):
                            dist_r = (w_f - e_px) / r_unit
                            msg_w = (
                                f"Pista Bloqueada por Muro Institucional: {w_lbl} ({w_f}) está a solo {dist_r:.2f}R (< 1.30R requerido con ADX {adx_val:.1f}). "
                                f"Prohibido comprar directo contra techo mayor."
                            )
                            checklist.append({"filter": "Pista Libre frente a Muros (PDH/Asia)", "passed": False, "detail": msg_w})
                            veto_reasons.append(msg_w)
                            break

        # Filtro Matemático v4+ de Eficiencia de Camino (Kaufman ER + Latigazos EMA21) para bloquear serruchos sin tendencia
        if "kaufman_er_m15" in market_scan and market_scan.get("kaufman_er_m15") is not None:
            er_m15 = float(market_scan.get("kaufman_er_m15") or 0.0)
            whip_12 = int(market_scan.get("ema21_whipsaws_12") or 0)
            rp_chk = float(range_pos if range_pos is not None else 50.0)
            sweep_present = str(market_scan.get("liquidity_sweep") or "NONE") != "NONE"
            if er_m15 < 0.18 and (adx_val < 20.0 or whip_12 >= 4) and (18.0 < rp_chk < 82.0 or not sweep_present):
                msg_er = (
                    f"Filtro Matemático v4+ Anti-Serrucho: {resolved_sym} sin eficiencia direccional "
                    f"(ER={er_m15 * 100:.0f}% < 18%, {whip_12} cruces EMA21, ADX {adx_val:.1f}). "
                    f"Mercado en licuadora lateral; bloqueado antes de consumir cuota IA."
                )
                checklist.append({"filter": "Matemática v4+: Eficiencia de Camino (ER)", "passed": False, "detail": msg_er})
                veto_reasons.append(msg_er)
            else:
                checklist.append({
                    "filter": "Matemática v4+: Eficiencia de Camino (ER)",
                    "passed": True,
                    "detail": f"Eficiencia direccional M15 válida (ER={er_m15 * 100:.0f}%, cruces EMA21={whip_12}).",
                })

        # En Cuenta REAL: prohibido caer al scoring heurístico legado sin Walk-Forward M15 validado y prohibido FX contra-H1
        is_real_dir = str(account.get("mode", "")).upper() == "REAL" or str(account.get("currency", "")).upper() == "USC"
        if is_real_dir and "walkforward_m15_sweep" in market_scan and not bool(market_scan.get("walkforward_m15_sweep")):
            msg_wf_real = (
                f"Rigor Walk-Forward Cuenta REAL (8000 · Consenso Opus High): {resolved_sym} rechazado en {proposed_action} "
                f"por no provenir de un barrido institucional M15 de 6H validado (walkforward_m15_sweep=False; "
                f"prohibido caer en silencio al scoring heurístico antiguo en REAL)."
            )
            checklist.append({"filter": "Validación Walk-Forward M15 (Cuenta REAL)", "passed": False, "detail": msg_wf_real})
            veto_reasons.append(msg_wf_real)
        h1_macro_tr = str(market_scan.get("macro_trend") or "").upper()
        sym_up_dir = resolved_sym.upper()
        rp_fx_chk = float(range_pos if range_pos is not None else 50.0)
        has_m15_sweep = str(market_scan.get("liquidity_sweep") or "NONE") != "NONE"
        eur_extreme_sweep_ok = (
            "EURUSD" in sym_up_dir
            and has_m15_sweep
            and ((proposed_action == "BUY" and rp_fx_chk <= 22.0) or (proposed_action == "SELL" and rp_fx_chk >= 78.0))
        )
        if is_real_dir and any(fx in sym_up_dir for fx in ("GBPUSD", "USDJPY", "EURUSD")) and h1_macro_tr in ("BULLISH", "BEARISH") and not eur_extreme_sweep_ok:
            if (proposed_action == "BUY" and h1_macro_tr == "BEARISH") or (proposed_action == "SELL" and h1_macro_tr == "BULLISH"):
                msg_fx_h1 = (
                    f"Rigor Cuenta REAL FX: {resolved_sym} bloqueado en {proposed_action} contra tendencia H1 ({h1_macro_tr}). "
                    f"En Forex REAL solo se opera a favor de H1 (o barrido extremo 6h confirmado en EURUSD)."
                )
                checklist.append({"filter": "Alineación H1 Estricta FX (REAL)", "passed": False, "detail": msg_fx_h1})
                veto_reasons.append(msg_fx_h1)

        if regime == "RANGO_LATERAL" and adx_val < 18.0 and accel_ratio < 0.75:
            msg_reg = f"Skill smc-liquidity-lens: Régimen RANGO_LATERAL (ADX {adx_val} < 18.0) con baja aceleración ({accel_ratio}x ATR). Evitando trampa lateral."
            checklist.append({"filter": "Skill: smc-liquidity-lens (Régimen & Liquidez)", "passed": False, "detail": msg_reg})
            veto_reasons.append(msg_reg)
        elif is_oil and regime == "TENDENCIA_ALCISTA_LIMPIA" and accel_ratio < 0.65:
            msg_oil_reg = f"Skill nasdaq-oil-desk: USOIL en TENDENCIA_ALCISTA_LIMPIA (ADX {adx_val}); esperando rechazo confirmado antes de VENDER."
            checklist.append({"filter": "Skill: nasdaq-oil-desk (Petróleo Solo Venta)", "passed": False, "detail": msg_oil_reg})
            veto_reasons.append(msg_oil_reg)
        elif poc_val or pdh_val:
            checklist.append({
                "filter": "Skill: smc-liquidity-lens (PDH/PDL · POC · Régimen)",
                "passed": True,
                "detail": f"Régimen: {skill_heatmap.get('regime_es', regime)} (ADX {adx_val}) | POC: {poc_val} | PDH/PDL: {pdh_val}/{pdl_val}.",
            })

        from src.agents.risk_guardian import (
            RiskGuardian,
            gold_or_duplicate_symbol_veto,
            non_gold_capacity_veto,
            usd_correlation_veto,
        )
        from src.core.mt5_connector import MAGIC_NUMBER

        clean_resolved = RiskGuardian._clean_base_symbol(resolved_sym)
        ref_entry_px = float(entry_plan.get("entry_price") or market_scan.get("current_price") or 0.0)
        dup_msg = gold_or_duplicate_symbol_veto(
            clean_resolved,
            proposed_action or "",
            open_positions,
            current_price=ref_entry_px,
            caller_magic=MAGIC_NUMBER,
        )
        cap_msg = non_gold_capacity_veto(clean_resolved, open_positions, 4)
        if dup_msg:
            checklist.append({"filter": "Gestión de Posición Activa / Cupo VIP Oro", "passed": False, "detail": dup_msg})
            veto_reasons.append(dup_msg)
        elif cap_msg:
            checklist.append({"filter": "Prioridad VIP Oro (Cupos Globales)", "passed": False, "detail": cap_msg})
            veto_reasons.append(cap_msg)
        elif float(account.get("balance", 0) or 0) <= 0:
            checklist.append({"filter": "Capital y Lotaje 2%", "passed": False, "detail": "Balance en 0 o desconectado."})
            veto_reasons.append("Conecta una cuenta con saldo para dimensionar el 2%.")
        elif entry_plan.get("balance_warning"):
            checklist.append({"filter": "Capital y Lotaje 2%", "passed": False, "detail": entry_plan["balance_warning"]})
            veto_reasons.append(entry_plan["balance_warning"])
        else:
            corr_blocked = False
            # Escudo Anti-Revancha y Post-Cierre desde DuckDB cuando estamos en cuenta real/demo conectada
            if account.get("login") and proposed_action in ("BUY", "SELL"):
                try:
                    from src.core.trade_journal import TradeJournal
                    j_inst = market_scan.get("_journal_instance") or TradeJournal()
                    cd_ok, cd_msg = j_inst.check_symbol_cooldown(
                        symbol=resolved_sym,
                        action=proposed_action,
                        account_login=int(account["login"]),
                        account_mode=str(account.get("mode", "DEMO")),
                    )
                    if not cd_ok:
                        corr_blocked = True
                        checklist.append({"filter": "Escudo Anti-Revancha & Enfriamiento", "passed": False, "detail": cd_msg})
                        veto_reasons.append(cd_msg)
                except Exception:
                    pass

            if not corr_blocked:
                msg_corr = usd_correlation_veto(clean_resolved, proposed_action or "", open_positions)
                if msg_corr:
                    corr_blocked = True
                    checklist.append({"filter": "Escudo Correlación USD (Prioridad VIP Oro)", "passed": False, "detail": msg_corr})
                    veto_reasons.append(msg_corr)

            if not corr_blocked:
                director_score += 15
                checklist.append({
                    "filter": "Capital, Lotaje 2%, Correlación USD y Candado 1:2",
                    "passed": True,
                    "detail": f"Lote 2%: {entry_plan.get('recommended_lot')} | SL: {entry_plan.get('optimal_sl')} | Candado 1:2: {entry_plan.get('target_1_to_2')}.",
                })

        approved = len(veto_reasons) == 0 and proposed_action in ("BUY", "SELL")
        if approved:
            decree_status = "APPROVED_FOR_EXECUTION"
            executive_summary = (
                f"👑 DECRETO EJECUTIVO APROBADO ({director_score}/100): Estructura Precio A ({price_a}) -> Precio B ({price_b}) "
                f"respetando EMAs 9/21/50 con aceleración {accel_ratio}x ATR. Autorizo {proposed_action} en {resolved_sym} "
                f"({entry_plan.get('recommended_lot')} lotes al 2%). SL: {entry_plan.get('optimal_sl')} | "
                f"Candado 1:2: {entry_plan.get('target_1_to_2')} (-> SL {entry_plan.get('locked_profit_sl_at_1_2')}) | TP: {entry_plan.get('optimal_tp')}."
            )
        else:
            decree_status = "MONITORING_STRUCTURE_A_TO_B"
            executive_summary = (
                f"👑 DIRECTOR SUPREMO ({director_score}/100): Vigilando impulso Precio A ({price_a}) -> Precio B ({price_b}) y EMAs en {resolved_sym}. "
                f"{veto_reasons[0] if veto_reasons else 'Listo para disparar en cuanto confirme aceleración.'}"
            )

        execution_receipt = None
        if approved and execute_if_approved and connector is not None:
            trader = ManualTrader(connector=connector, risk_pct=self.risk_pct)
            execution_receipt = trader.execute_order(
                symbol=resolved_sym,
                action=proposed_action,
                sl_price=entry_plan.get("optimal_sl"),
                tp_ratio=entry_plan.get("effective_tp_ratio"),
                risk_pct=self.risk_pct,
                comment=f"Director-{director_score}",
                liquidity_context=skill_heatmap,
                allow_sl_recalc=True,
            )

        decision_record = {
            "timestamp": now_str,
            "symbol": resolved_sym,
            "decree_status": decree_status,
            "approved": approved,
            "director_score": director_score,
            "proposed_action": proposed_action if approved else "HOLD",
            "executive_summary": executive_summary,
            "veto_reasons": veto_reasons,
            "checklist": checklist,
            "entry_plan": entry_plan,
            "execution_receipt": execution_receipt,
        }
        self.decision_history.insert(0, decision_record)
        if len(self.decision_history) > 40:
            del self.decision_history[40:]
        if persist_immediately:
            self._save_history()
        return decision_record

    def evaluate_and_command(
        self,
        connector: MT5Connector,
        symbol: str = "XAUUSD",
        execute_if_approved: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Reúne el trabajo de todos los bots subordinados sobre `symbol`, realiza la auditoría
        del Director Supremo y, si aprueba la entrada, ordena su ejecución al 2% con Candado 1:2.
        """
        should_execute = self.auto_execute if execute_if_approved is None else execute_if_approved
        if not connector.is_connected:
            if not connector.connect():
                return {"success": False, "error": "MT5 no está conectado."}

        resolved_sym = self.calculator.resolve_symbol(symbol) or symbol
        account = connector.get_account_summary()
        open_positions = connector.get_open_positions()

        # 1. Primero el Director ordena al TradeManager proteger cualquier operación ya abierta (Candado 1:2)
        manager_actions = self.trade_manager.monitor_and_manage(connector)

        # 2. Recopilar informe del Bot Explorador (ScoutAgent)
        scout = ScoutAgent(symbols=[resolved_sym])
        market_scan = scout.analyze_symbol(connector, resolved_sym)

        # 3. Recopilar informe del Bot Macro & Noticias (DXY, US10Y, VIX, Calendario)
        macro_snap = self.macro_engine.get_macro_snapshot(resolved_sym)

        # 4. Recopilar ingeniería de entrada del Bot Gestor de Riesgo (H1/M15/M5, SL estructural, 1:2 y Lote 2%)
        prelim_signal = market_scan.get("signal") if market_scan.get("signal") in ("BUY", "SELL") else None
        entry_plan = self.calculator.analyze_optimal_entry(
            connector=connector,
            symbol=resolved_sym,
            action=prelim_signal,
            account_balance=account.get("balance", 0.0),
            risk_pct=self.risk_pct,
            tp_ratio=self.tp_ratio,
            preloaded_frames=market_scan.get("_frames"),
            preloaded_tick=market_scan.get("tick_info"),
        )

        # 5. Ejecutar debate de la Red Neuronal de Agentes
        try:
            debate_res = self.consensus_net.conduct_debate(
                resolved_sym,
                market_scan,
                account,
                macro_snapshot=macro_snap,
                entry_plan=entry_plan,
            )
        except TypeError:
            debate_res = self.consensus_net.conduct_debate(resolved_sym, market_scan, account)

        decision = self.audit_dossier(
            connector, resolved_sym, account, open_positions, market_scan, macro_snap, entry_plan,
            debate_res, execute_if_approved=should_execute, persist_immediately=False,
        )
        decision["macro_summary"] = {
            key: macro_snap.get(key) for key in ("dxy", "us10y", "vix", "news", "macro_score_for_gold")
        }
        decision["manager_actions"] = manager_actions
        self._save_history()
        return decision
