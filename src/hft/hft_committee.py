"""
Comité Neuronal HFT de 5 Nodos en Tiempo Real (< 5 ms por activo):
1. TapeReaderNode     (⚡ Order Flow & Velocidad de Cinta)
2. LiquidityMagnetNode (🎯 Trayectoria Precio A -> Precio B & Imanes)
3. TrapDetectorNode   (🐻 Abogado del Diablo HFT: Anti-Piso/Techo, Petróleo Solo Venta, Muros, DuckDB)
4. HFTRiskSentinel    (🛡️ Doble Cerradura <= 2.0%, Escudo Correlación USD, Kill-Switch)
5. HFTApexDirector    (👑 Decreto Ejecutivo Final BUY / SELL / HOLD)
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from src.agents.risk_guardian import RiskGuardian
from src.core.ai_profiles import get_resolved_roster
from src.core.risk_calculator import RiskCalculator


class HFTCommittee:
    """Evalúa cada pulso HFT con debate estructurado de 5 nodos en español claro."""

    def __init__(self, risk_pct: float = 2.0, min_approve_score: int = 80):
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        self.min_approve_score = int(min_approve_score)
        self.risk_guardian = RiskGuardian(risk_per_trade_pct=self.risk_pct)

    def evaluate(
        self,
        symbol: str,
        tick: Optional[Dict[str, Any]],
        tick_flow: Dict[str, Any],
        liq_map: Dict[str, Any],
        entry_plan: Dict[str, Any],
        account: Dict[str, Any],
        open_positions: List[Dict[str, Any]],
        realized_pnl_today: float = 0.0,
        recent_lessons: Optional[List[Dict[str, Any]]] = None,
        session_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        self.risk_guardian.risk_per_trade_pct = self.risk_pct
        now_str = datetime.now().strftime("%H:%M:%S")
        try:
            roster = get_resolved_roster()
            roles = roster.get("resolved_roles", {})
            bull_model = roles.get("bull_hunter", {}).get("model", "Motor HFT")
            bear_model = roles.get("bear_critic", {}).get("model", "Motor HFT")
            risk_model = roles.get("risk_sentinel", {}).get("model", "Python RiskGuardian")
            dir_model = roles.get("supreme_director", {}).get("model", "Motor HFT")
        except Exception:
            bull_model = bear_model = dir_model = "Motor Determinista HFT"
            risk_model = "Python RiskGuardian"

        action = str(entry_plan.get("action") or "HOLD").upper()
        if action not in ("BUY", "SELL"):
            action = "HOLD"

        delta = float(tick_flow.get("tick_delta_pct", 0.0) or 0.0)
        vel = float(tick_flow.get("velocity_ratio", 0.0) or 0.0)
        tps = float(tick_flow.get("ticks_per_sec", 0.0) or 0.0)
        abs_state = str(tick_flow.get("absorption_state", "NEUTRAL"))
        spread_spike = float(tick_flow.get("spread_spike_ratio", 1.0) or 1.0)
        curr_spread = float(tick_flow.get("current_spread_pips", 0.0) or 0.0)

        debate_log: List[Dict[str, Any]] = []
        veto_reasons: List[str] = []

        # Nodo 1: TapeReaderNode
        tape_aligned = (
            (action == "BUY" and delta >= 12.0)
            or (action == "SELL" and delta <= -12.0)
        )
        sustained_pulses = int(
            tick_flow.get("sustained_bull_pulses" if action == "BUY" else "sustained_bear_pulses", 0) or 0
        )
        has_sustained_field = "sustained_delta_pct" in tick_flow
        sustained_delta = float(tick_flow.get("sustained_delta_pct", delta) or 0.0)
        wf_m5_ok = bool(entry_plan.get("walkforward_m5_validated"))
        tape_score = 0
        if action in ("BUY", "SELL"):
            if wf_m5_ok:
                tape_score = 32 if tape_aligned else 26
            else:
                tape_score = 32 if (tape_aligned and vel >= 1.15) else (24 if tape_aligned else 10)
            if tape_aligned and sustained_pulses >= 2:
                tape_score = min(34, tape_score + 4)
        tape_msg = (
            f"[{bull_model}] Cinta en {symbol}: {tps:.2f} ticks/s ({vel:.2f}x base), "
            f"Tick Delta {delta:+.1f}% | Sostenido {sustained_pulses}/3 ({sustained_delta:+.1f}%) ({tick_flow.get('summary_es', abs_state)})."
        )
        debate_log.append({
            "timestamp": now_str,
            "agent": "TapeReaderNode",
            "model": bull_model,
            "role": "Order Flow & Velocidad de Cinta",
            "avatar": "⚡",
            "sentiment": "BULLISH" if delta > 0 else ("BEARISH" if delta < 0 else "NEUTRAL"),
            "text": tape_msg,
        })

        # Nodo 2: LiquidityMagnetNode
        price_a = liq_map.get("price_a")
        price_b = liq_map.get("price_b")
        magnet_lbl = liq_map.get("magnet_label", "Imán Intradía")
        nearest_r = entry_plan.get("nearest_magnet_r")
        range_pos = float(liq_map.get("range_pos_pct", 50.0) or 50.0)
        eff_adx = float(liq_map.get("eff_adx", 20.0) or 20.0)
        liq_score = 0
        if entry_plan.get("success"):
            liq_score = 34 if (nearest_r is None or nearest_r >= 2.02) else 18
        liq_msg = (
            f"[{bull_model}] Estructura Precio A ({price_a}) -> Precio B ({price_b} · {magnet_lbl}). "
            f"Rango 6h: {range_pos:.1f}% | ADX: {eff_adx:.1f} | Estilo: {entry_plan.get('trade_style', 'WAIT')}."
        )
        debate_log.append({
            "timestamp": now_str,
            "agent": "LiquidityMagnetNode",
            "model": bull_model,
            "role": "Mapa Precio A -> Precio B e Imanes",
            "avatar": "🎯",
            "sentiment": liq_map.get("flow_bias", "NEUTRAL"),
            "text": liq_msg,
        })

        # Nodo 3: TrapDetectorNode (Abogado del Diablo HFT)
        is_oil = RiskCalculator.is_oil_symbol(symbol)
        if is_oil and action == "BUY":
            veto_reasons.append("Regla Petróleo: Prohibido COMPRAR en USOIL/WTI (SOLO VENTA).")
        if not entry_plan.get("success"):
            err = entry_plan.get("error") or "No cumple arquetipo ni geometría HFT."
            veto_reasons.append(err)

        if abs_state == "DEAD_TAPE" and action in ("BUY", "SELL"):
            veto_reasons.append("Cinta muerta (baja frecuencia de ticks) sin liquidez para HFT.")
        if spread_spike > 2.25 and curr_spread > 0.5:
            veto_reasons.append(f"Pico anómalo de spread ({spread_spike:.2f}x sobre mediana).")
        strat_ver = str(entry_plan.get("strategy_version") or "v1").lower()
        setup_nm = str(entry_plan.get("setup_name") or "")
        m5_trend_pre = str(liq_map.get("m5_trend", "NEUTRAL"))
        is_real_acct_gate = (
            str(account.get("mode", "")).upper() == "REAL"
            or str(account.get("currency", "")).upper() == "USC"
        )
        ema21_m1_gate = float(liq_map.get("ema21_m1") or entry_plan.get("entry_price") or 0.0)
        atr_m1_gate = max(float(liq_map.get("atr_m1") or 1.5), 0.10)
        ep_gate = float(entry_plan.get("entry_price") or 0.0)
        tight_ema_pullback = abs(ep_gate - ema21_m1_gate) <= (0.85 * atr_m1_gate) if (ep_gate > 0 and ema21_m1_gate > 0) else False
        if is_real_acct_gate:
            is_ny_m1_ou = bool(wf_m5_ok and setup_nm == "HFT_M1_OU_KALMAN_SNAPBACK")
            gold_trend_cont = bool(
                ("XAU" in symbol.upper() or "GOLD" in symbol.upper())
                and (
                    (eff_adx >= 28.0 and tight_ema_pullback and ((action == "BUY" and m5_trend_pre == "BULLISH") or (action == "SELL" and m5_trend_pre == "BEARISH")))
                    or (wf_m5_ok and setup_nm == "HFT_KILLZONE_BREAKOUT_RUNNER")
                    or is_ny_m1_ou
                )
            )
            min_s_gate = 45.0 if is_oil else ((15.0 if is_ny_m1_ou else (18.0 if wf_m5_ok else 22.0)) if gold_trend_cont else (0.0 if (wf_m5_ok and setup_nm == "HFT_6H_LIQUIDITY_SWEEP") else 35.0))
            max_b_gate = (85.0 if is_ny_m1_ou else (82.0 if not wf_m5_ok else 85.0)) if gold_trend_cont else (100.0 if (wf_m5_ok and setup_nm == "HFT_6H_LIQUIDITY_SWEEP") else 75.0)
        else:
            gold_trend_cont = bool(
                ("XAU" in symbol.upper() or "GOLD" in symbol.upper())
                and (
                    (eff_adx >= 26.0 and ((action == "BUY" and m5_trend_pre == "BULLISH") or (action == "SELL" and m5_trend_pre == "BEARISH")))
                    or (strat_ver == "v3" and setup_nm in ("V3_MICRO_SQUEEZE_IGNITION", "V3_RIBBON_SURF_SCALP", "V3_M1_FVG_CONTINUATION"))
                )
            )
            min_s_gate = 45.0 if is_oil else ((8.0 if strat_ver == "v3" else 12.0) if gold_trend_cont else (22.0 if (strat_ver == "v3" and setup_nm == "V3_VWAP_ZSCORE_SNAPBACK") else 35.0))
            max_b_gate = (92.0 if strat_ver == "v3" else 88.0) if gold_trend_cont else (78.0 if (strat_ver == "v3" and setup_nm == "V3_VWAP_ZSCORE_SNAPBACK") else 75.0)
        if action == "SELL" and range_pos < min_s_gate:
            veto_reasons.append(f"Anti-Piso: VENTA bloqueada en suelo del rango 6h ({range_pos:.1f}%).")
        if action == "BUY" and range_pos > max_b_gate:
            veto_reasons.append(f"Anti-Techo: COMPRA bloqueada en techo del rango 6h ({range_pos:.1f}%).")
        if action in ("BUY", "SELL") and eff_adx < 18.0 and nearest_r is not None and nearest_r < 1.65:
            veto_reasons.append(f"Muro cercano en rango lateral (ADX {eff_adx:.1f} < 18, imán a {nearest_r:.2f}R < 1.65R).")

        # Mejora #2: Bloqueo direccional de muros contrarios sin alineación M5
        m5_trend = str(liq_map.get("m5_trend", "NEUTRAL"))
        m5_aligned = bool(
            entry_plan.get(
                "m5_aligned",
                (action == "BUY" and m5_trend == "BULLISH") or (action == "SELL" and m5_trend == "BEARISH"),
            )
        )
        opposing_wall_r = entry_plan.get("opposing_wall_r")
        opposing_wall_label = entry_plan.get("opposing_wall_label") or "Muro M5/M15"
        allow_v3_ema_cross = (
            strat_ver == "v3"
            and setup_nm == "V3_VWAP_ZSCORE_SNAPBACK"
            and opposing_wall_label == "EMA21 M5"
            and eff_adx < 25.0
        )
        if (
            action in ("BUY", "SELL")
            and entry_plan.get("success")
            and (not m5_aligned)
            and (not allow_v3_ema_cross)
            and opposing_wall_r is not None
            and 0.35 <= float(opposing_wall_r) < 1.75
        ):
            veto_reasons.append(
                f"Muro contrario cercano ({opposing_wall_label} a {float(opposing_wall_r):.2f}R < 1.75R) sin alineación M5."
            )

        # Mejora #3: Filtro Anti-Chispazo (exigir persistencia real cuando el flujo sostenido contradice la dirección)
        if (
            has_sustained_field
            and entry_plan.get("success")
            and action in ("BUY", "SELL")
            and sustained_pulses == 0
            and ((action == "BUY" and sustained_delta < -5.0) or (action == "SELL" and sustained_delta > 5.0))
        ):
            veto_reasons.append(
                f"Chispazo efímero de cinta sin persistencia de Order Flow (delta sostenido {sustained_delta:+.1f}%)."
            )

        # Modo Cuenta REAL: elevar exigencia en todas las versiones HFT (v1/v2/v3) contra ruido lateral
        is_real_acct = (
            str(account.get("mode", "")).upper() == "REAL"
            or str(account.get("currency", "")).upper() == "USC"
        )
        if is_real_acct and action in ("BUY", "SELL") and "kaufman_er_m1" in liq_map and not wf_m5_ok:
            er_m1_val = float(liq_map.get("kaufman_er_m1", 0.35) or 0.0)
            if er_m1_val < 0.18 and eff_adx < 18.0 and str(liq_map.get("micro_sweep", "NONE")) == "NONE":
                veto_reasons.append(
                    f"Rigor Cuenta REAL HFT: mercado sin eficiencia direccional (ER {er_m1_val:.2f} < 0.18, ADX {eff_adx:.1f} < 18)."
                )
        for lesson in (recent_lessons or []):
            sev = str(lesson.get("severity", "")).upper()
            l_sym = str(lesson.get("symbol", "")).upper()
            l_txt = str(lesson.get("lesson_text", ""))
            if sev == "HIGH" and l_sym in ("GLOBAL", symbol.upper()):
                low_txt = l_txt.lower()
                if "adx < 18" in low_txt and eff_adx < 18.0:
                    veto_reasons.append(f"Lección DuckDB [HIGH]: {l_txt}")
                elif "pos_pct < 45" in low_txt and action == "SELL" and range_pos < 45.0:
                    veto_reasons.append(f"Lección DuckDB [HIGH]: {l_txt}")

        trap_msg = (
            f"[{bear_model}] Auditoría de trampas OK: sin bloqueos Anti-Piso/Techo ni muros antes de 1:2."
            if not veto_reasons
            else f"[{bear_model}] VETO ADVERSARIAL: {' | '.join(veto_reasons)}"
        )
        debate_log.append({
            "timestamp": now_str,
            "agent": "TrapDetectorNode",
            "model": bear_model,
            "role": "Abogado del Diablo HFT & Trampas",
            "avatar": "🐻",
            "sentiment": "VETO" if veto_reasons else "CLEAR",
            "text": trap_msg,
        })

        # Nodo 4: HFTRiskSentinel (Determinista Python)
        risk_approved = False
        risk_reason = "Sin plan ejecutable."
        approved_lot = 0.0
        if entry_plan.get("success") and action in ("BUY", "SELL") and tick:
            from src.core.mt5_connector import MAGIC_NUMBER_HFT
            risk_approved, risk_reason, approved_lot = self.risk_guardian.validate_opportunity(
                symbol=symbol,
                signal_type=action,
                entry_price=float(entry_plan["entry_price"]),
                sl_price=float(entry_plan["optimal_sl"]),
                tp_price=float(entry_plan["optimal_tp"]),
                account_summary=account,
                open_positions=open_positions,
                current_spread_pips=curr_spread,
                tick_info=tick,
                realized_pnl_today=realized_pnl_today,
                caller_magic=MAGIC_NUMBER_HFT,
            )
            if risk_approved and entry_plan.get("recommended_lot"):
                approved_lot = min(float(approved_lot), float(entry_plan["recommended_lot"]))
            if not risk_approved:
                veto_reasons.append(risk_reason)
        elif not veto_reasons:
            veto_reasons.append(risk_reason)

        debate_log.append({
            "timestamp": now_str,
            "agent": "HFTRiskSentinel",
            "model": risk_model,
            "role": "Doble Cerradura <= 2.0% & Escudo USD",
            "avatar": "🛡️",
            "sentiment": "APPROVED" if risk_approved else "HOLD",
            "text": f"[{risk_model}] {risk_reason}",
        })

        # Nodo 5: HFTApexDirector (umbral selectivo >= 85 en Sesión Asiática y >= 86 en Cuenta REAL)
        is_asia = (session_info or {}).get("session") == "ASIA"
        effective_min_score = self.min_approve_score
        if is_asia:
            effective_min_score = max(effective_min_score, 85)
        if is_real_acct:
            effective_min_score = max(effective_min_score, 86)

        setup_score = int(entry_plan.get("setup_score", 0) or 0)
        bonus_align = 20 if ((tape_aligned or wf_m5_ok) and entry_plan.get("success")) else 8
        raw_score = min(100, round(0.45 * setup_score + tape_score + liq_score * 0.5 + bonus_align))
        if not entry_plan.get("success"):
            raw_score = min(raw_score, 45)
        if veto_reasons:
            raw_score = min(raw_score, 58)

        approved = bool(
            action in ("BUY", "SELL")
            and entry_plan.get("success")
            and risk_approved
            and not veto_reasons
            and raw_score >= effective_min_score
        )
        verdict = action if approved else "HOLD"
        if approved:
            dir_summary = (
                f"[{dir_model}] APROBADO {action} en {symbol} (Score HFT {raw_score}/100 | Lote {approved_lot} <= {self.risk_pct:.2f}%). "
                f"Setup {entry_plan.get('setup_name')} | Objetivo {entry_plan.get('tp_note')}."
            )
        else:
            main_why = veto_reasons[0] if veto_reasons else f"Score HFT {raw_score}/100 < umbral {effective_min_score}."
            dir_summary = f"[{dir_model}] ESPERAR (HOLD) en {symbol}: {main_why}"

        debate_log.append({
            "timestamp": now_str,
            "agent": "HFTApexDirector",
            "model": dir_model,
            "role": "Director Ejecutivo HFT (Decisión Final)",
            "avatar": "👑",
            "sentiment": "APPROVED" if approved else "HOLD",
            "text": dir_summary,
        })

        return {
            "symbol": symbol,
            "verdict": verdict,
            "proposed_action": action,
            "approved": approved,
            "hft_score": raw_score,
            "consensus_score": raw_score,
            "risk_approved": risk_approved,
            "approved_lot": approved_lot,
            "risk_reason": risk_reason,
            "veto_reasons": veto_reasons,
            "executive_summary": dir_summary,
            "debate": debate_log,
        }
