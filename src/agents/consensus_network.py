"""
Red Neuronal de Debate Multi-Ronda (3 Rondas + Handoff al Gestor de Riesgo).
Centrada en el Oro (XAUUSD) y activos principales, conectada en tiempo real con las
correlaciones Macro Institucionales (DXY, Bonos US10Y, VIX, Noticias) y el Gestor de Riesgo (RiskCalculator).

Arquitectura de 3 Rondas:
- Ronda 1 (Capa Sensorial Macro & Institucional):
  1. 🌐 MacroRadar (Analista Macro DXY · Bonos US10Y · VIX · Noticias)
  2. 🐂 BullHunter (Nodo Alcista SMC & Liquidez)
  3. 🐻 BearCritic (Abogado del Diablo & Trampas)
- Ronda 2 (Capa Oculta de Réplica Cruzada / Debate Neuronal):
  4. 🔄 DebateCrossNode (Réplica entre BullHunter y BearCritic)
- Ronda 3 (Capa de Decisión y Envío al Gestor de Riesgo SL/TP):
  5. ⚖️ ChiefArbiter (Orquestador Neuronal)
  6. 🛡️ RiskSentinel (Gestor de Entrada, SL/TP Estructural y Lotaje 2%)
"""

import json
import os
from datetime import datetime
from typing import Dict, Any, List, Optional
from src.core.risk_calculator import RiskCalculator

DEBATE_LOG_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "data", "agent_debate.json")


class ConsensusNetwork:
    def __init__(self, min_consensus_threshold: int = 75):
        self.min_consensus_threshold = min_consensus_threshold
        self.debate_history: List[Dict[str, Any]] = []

    def _extract_macro_context(self, symbol: str, macro_snapshot: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Extrae y normaliza las métricas macro (DXY, US10Y, VIX, Noticias) para el activo."""
        snap = macro_snapshot or {}
        dxy = snap.get("dxy") if isinstance(snap.get("dxy"), dict) else {}
        us10y = snap.get("us10y") if isinstance(snap.get("us10y"), dict) else {}
        vix = snap.get("vix") if isinstance(snap.get("vix"), dict) else {}
        news = snap.get("news") if isinstance(snap.get("news"), dict) else {}

        dxy_price = float(dxy.get("price", 0.0) or 0.0)
        dxy_chg = float(dxy.get("change_pct", 0.0) or 0.0)
        dxy_trend = str(dxy.get("trend", "FLAT") or "FLAT")
        dxy_gold_effect = str(dxy.get("gold_effect", "NEUTRAL") or "NEUTRAL")

        tnx_yield = float(us10y.get("yield_pct", us10y.get("price", 0.0)) or 0.0)
        tnx_chg = float(us10y.get("change_pct", 0.0) or 0.0)
        tnx_trend = str(us10y.get("trend", "FLAT") or "FLAT")
        tnx_gold_effect = str(us10y.get("gold_effect", "NEUTRAL") or "NEUTRAL")

        vix_level = float(vix.get("level", vix.get("price", 0.0)) or 0.0)
        vix_chg = float(vix.get("change_pct", 0.0) or 0.0)
        vix_regime = str(vix.get("regime", "NORMAL") or "NORMAL")
        vix_gold_effect = str(vix.get("gold_effect", "NEUTRAL") or "NEUTRAL")

        news_status = str(news.get("status", snap.get("news_status", "CLEAR")) or "CLEAR")
        news_summary = str(
            news.get("headline_summary", "Sin eventos macroeconómicos de alto impacto inminentes en USD")
        )
        high_impact_events = news.get("high_impact_events", []) if isinstance(news.get("high_impact_events"), list) else []

        gold_macro_score = int(snap.get("macro_score_for_gold", snap.get("macro_score", 0)) or 0)
        gold_macro_bias = str(snap.get("macro_bias_for_gold", "NEUTRAL") or "NEUTRAL")

        sym_upper = (symbol or "XAUUSD").upper()
        is_gold = "XAU" in sym_upper or "GOLD" in sym_upper
        is_usd_base = sym_upper.startswith("USD")

        # Para pares con USD como moneda base (ej. USDJPY), un DXY alcista empuja al par al alza
        if is_usd_base:
            asset_macro_score = -gold_macro_score
        else:
            asset_macro_score = gold_macro_score

        if asset_macro_score >= 20:
            asset_macro_bias = "BULLISH"
        elif asset_macro_score <= -20:
            asset_macro_bias = "BEARISH"
        else:
            asset_macro_bias = "NEUTRAL"

        return {
            "is_gold": is_gold,
            "is_usd_base": is_usd_base,
            "dxy_price": dxy_price,
            "dxy_chg": dxy_chg,
            "dxy_trend": dxy_trend,
            "dxy_gold_effect": dxy_gold_effect,
            "tnx_yield": tnx_yield,
            "tnx_chg": tnx_chg,
            "tnx_trend": tnx_trend,
            "tnx_gold_effect": tnx_gold_effect,
            "vix_level": vix_level,
            "vix_chg": vix_chg,
            "vix_regime": vix_regime,
            "vix_gold_effect": vix_gold_effect,
            "news_status": news_status,
            "news_summary": news_summary,
            "high_impact_events": high_impact_events,
            "gold_macro_score": gold_macro_score,
            "gold_macro_bias": gold_macro_bias,
            "asset_macro_score": asset_macro_score,
            "asset_macro_bias": asset_macro_bias,
            "alignment_text": snap.get("symbol_macro_alignment", ""),
        }

    def _build_execution_plan(
        self,
        symbol: str,
        chosen_action: str,
        market_data: Dict[str, Any],
        entry_plan: Optional[Dict[str, Any]],
        account_summary: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Construye el plan de ejecución exacto combinando el análisis de RiskCalculator (entry_plan)
        y los niveles estructurales de M5/M15.
        """
        tick_info = market_data.get("tick_info") or {}
        digits = int(tick_info.get("digits", 2 if "XAU" in symbol.upper() else 5))
        point = float(tick_info.get("point", 0.01 if "XAU" in symbol.upper() else 0.00001))
        spread_pips = float(market_data.get("spread_pips", 0.0) or 0.0)
        atr = float(market_data.get("atr", 0.001) or 0.001)
        swing_low = float(market_data.get("swing_low") or market_data.get("current_price", 0.0) or 0.0)
        swing_high = float(market_data.get("swing_high") or market_data.get("current_price", 0.0) or 0.0)

        is_oil = RiskCalculator.is_oil_symbol(symbol)
        if is_oil:
            plan_action = "SELL"
        else:
            plan_action = chosen_action if chosen_action in ["BUY", "SELL"] else (
                (entry_plan or {}).get("action")
                or (market_data.get("signal") if market_data.get("signal") in ["BUY", "SELL"] else None)
                or ("BUY" if market_data.get("macro_trend") != "BEARISH" else "SELL")
            )
        is_buy = plan_action == "BUY"

        if entry_plan and entry_plan.get("success") and entry_plan.get("action") == plan_action:
            entry_price = round(float(entry_plan.get("entry_price", market_data.get("current_price", 0.0))), digits)
            sl = round(float(entry_plan.get("optimal_sl", market_data.get("sl_price", 0.0))), digits)
            target_1_to_2 = round(float(entry_plan.get("target_1_to_2", 0.0)), digits)
            locked_sl_at_1_to_2 = round(float(entry_plan.get("locked_profit_sl_at_1_2", 0.0)), digits)
            tp = round(float(entry_plan.get("optimal_tp", market_data.get("tp_price", 0.0))), digits)
            rr_str = str(entry_plan.get("tp_ratio", "1:3.0"))
            sl_pips = float(entry_plan.get("sl_pips", 0.0) or 0.0)
        else:
            # Recalcular para la dirección decidida por el Comité Neuronal
            bid = float(tick_info.get("bid") or market_data.get("current_price", 0.0) or 0.0)
            ask = float(tick_info.get("ask") or market_data.get("current_price", 0.0) or 0.0)
            spread_price = abs(ask - bid)
            entry_price = ask if is_buy else bid
            protection_buffer = (0.4 * atr) + spread_price

            if is_buy:
                raw_sl = swing_low - protection_buffer
                sl_dist = max(1.1 * atr, min(2.8 * atr, entry_price - raw_sl if entry_price > raw_sl else 1.5 * atr))
                sl = round(entry_price - sl_dist, digits)
                target_1_to_2 = round(entry_price + (2.0 * sl_dist), digits)
                locked_sl_at_1_to_2 = round(entry_price + (1.2 * sl_dist), digits)
                tp = round(entry_price + (3.0 * sl_dist), digits)
            else:
                raw_sl = swing_high + protection_buffer
                sl_dist = max(1.1 * atr, min(2.8 * atr, raw_sl - entry_price if raw_sl > entry_price else 1.5 * atr))
                sl = round(entry_price + sl_dist, digits)
                target_1_to_2 = round(entry_price - (2.0 * sl_dist), digits)
                locked_sl_at_1_to_2 = round(entry_price - (1.2 * sl_dist), digits)
                tp = round(entry_price - (3.0 * sl_dist), digits)

            divisor = 10 if digits in [3, 5] else 1
            sl_pips = round(( abs(entry_price - sl) / point ) / divisor, 1) if point > 0 else 0.0
            rr_str = "1:3.0"

        lot_2pct = None
        lot_details: Dict[str, Any] = {}
        risk_error = None
        try:
            lot_2pct, lot_details = RiskCalculator.size_from_tick(
                symbol, entry_price, sl, account_summary.get("balance"), RiskCalculator.MAX_RISK_PCT, tick_info
            )
        except ValueError as error:
            risk_error = str(error)

        return {
            "action": plan_action,
            "entry_price": entry_price,
            "sl": sl,
            "target_1_to_2": target_1_to_2,
            "locked_sl_at_1_to_2": locked_sl_at_1_to_2,
            "tp": tp,
            "lot_2pct": lot_2pct,
            "rr": rr_str,
            "sl_pips": sl_pips,
            "risk_amount": lot_details.get("actual_risk_amount"),
            "risk_pct": lot_details.get("actual_risk_pct"),
            "risk_error": risk_error,
            "spread_pips": spread_pips,
        }

    def conduct_debate(
        self,
        symbol: str,
        market_data: Dict[str, Any],
        account_summary: Dict[str, Any],
        macro_snapshot: Optional[Dict[str, Any]] = None,
        entry_plan: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Ejecuta la Red Neuronal de Debate de 3 Rondas + Handoff al Gestor de Riesgo (RiskSentinel).
        Retorna el diálogo completo por rondas, pesos sinápticos, contexto macro, veredicto y plan de ejecución.
        """
        price = float(market_data.get("current_price") or (entry_plan or {}).get("entry_price") or 0.0)
        spread = float(market_data.get("spread_pips", 0.0) or 0.0)
        macro_trend = str(market_data.get("macro_trend", "NEUTRAL") or "NEUTRAL")
        rsi = float(market_data.get("rsi", 50.0) or 50.0)
        rsi_m5 = float(market_data.get("rsi_m5", rsi) or rsi)
        atr = float(market_data.get("atr", 0.001) or 0.001)
        ema21 = float(market_data.get("ema21", price) or price)
        ema50 = float(market_data.get("ema50", price) or price)
        macd_diff = float(market_data.get("macd_diff", 0.0) or 0.0)
        swing_low = float(market_data.get("swing_low") or (price - 1.5 * atr))
        swing_high = float(market_data.get("swing_high") or (price + 1.5 * atr))
        h1_swing_high = float(market_data.get("h1_swing_high") or swing_high)
        h1_swing_low = float(market_data.get("h1_swing_low") or swing_low)
        liquidity_note = str(market_data.get("liquidity_note", "Flujo institucional en observación"))
        liquidity_dir = str(market_data.get("liquidity_direction", "NEUTRAL"))
        liquidity_struct = market_data.get("liquidity_structure") if isinstance(market_data.get("liquidity_structure"), dict) else {}
        prelim_signal = str(market_data.get("signal", "HOLD") or "HOLD")

        macro_ctx = self._extract_macro_context(symbol, macro_snapshot)
        macro_score = macro_ctx["asset_macro_score"]
        news_status = macro_ctx["news_status"]

        debate_messages: List[Dict[str, Any]] = []
        now_str = datetime.now().strftime("%H:%M:%S")

        def add_msg(
            agent_name: str,
            role: str,
            avatar: str,
            text: str,
            sentiment: str = "NEUTRAL",
            round_num: int = 1,
            round_title: str = "Ronda 1 — Capa Sensorial Macro & Institucional",
            weight: Optional[int] = None,
        ):
            msg = {
                "timestamp": now_str,
                "round": round_num,
                "round_title": round_title,
                "agent": agent_name,
                "role": role,
                "avatar": avatar,
                "text": text,
                "sentiment": sentiment,
            }
            if weight is not None:
                msg["weight"] = weight
            debate_messages.append(msg)

        # =========================================================================
        # RONDA 1 — CAPA SENSORIAL MACRO & INSTITUCIONAL
        # =========================================================================
        r1_title = "Ronda 1 — Capa Sensorial Macro & Institucional"

        # 1.1 🌐 MacroRadar
        dxy_str = (
            f"DXY en {macro_ctx['dxy_price']:.2f} ({macro_ctx['dxy_chg']:+.2f}%, {macro_ctx['dxy_trend']})"
            if macro_ctx["dxy_price"] > 0
            else f"DXY en estado {macro_ctx['dxy_trend']}"
        )
        tnx_str = (
            f"Bonos US10Y rindiendo {macro_ctx['tnx_yield']:.2f}% ({macro_ctx['tnx_chg']:+.2f}%, {macro_ctx['tnx_trend']})"
            if macro_ctx["tnx_yield"] > 0
            else f"Bonos US10Y en tendencia {macro_ctx['tnx_trend']}"
        )
        vix_str = (
            f"VIX en {macro_ctx['vix_level']:.2f} ({macro_ctx['vix_chg']:+.2f}%, régimen {macro_ctx['vix_regime']})"
            if macro_ctx["vix_level"] > 0
            else f"VIX en régimen {macro_ctx['vix_regime']}"
        )

        if macro_ctx["is_gold"]:
            macro_effect_explain = (
                f"Para el Oro ({symbol}), el DXY ejerce presión {macro_ctx['dxy_gold_effect']} y los rendimientos reales US10Y "
                f"actúan en sentido {macro_ctx['tnx_gold_effect']}, mientras el VIX aporta flujo de refugio {macro_ctx['vix_gold_effect']}. "
                f"Score Macro Institucional: {macro_score:+d}/100 ({macro_ctx['asset_macro_bias']})."
            )
        elif macro_ctx["is_usd_base"]:
            macro_effect_explain = (
                f"Para {symbol} (USD base), la tracción del dólar ({macro_ctx['dxy_trend']}) y los bonos US10Y ({macro_ctx['tnx_trend']}) "
                f"generan un impulso macro de {macro_score:+d}/100 ({macro_ctx['asset_macro_bias']})."
            )
        else:
            macro_effect_explain = (
                f"Para {symbol}, la correlación inversa con el DXY ({macro_ctx['dxy_trend']}) y los rendimientos US10Y ({macro_ctx['tnx_trend']}) "
                f"arroja un Score Macro de {macro_score:+d}/100 ({macro_ctx['asset_macro_bias']})."
            )

        macro_sentiment = (
            "VETO"
            if news_status == "HIGH_IMPACT_BLOCK"
            else ("BULLISH" if macro_score >= 15 else ("BEARISH" if macro_score <= -15 else "NEUTRAL"))
        )

        add_msg(
            agent_name="MacroRadar",
            role="Analista Macro DXY · Bonos US10Y · VIX · Noticias",
            avatar="🌐",
            text=(
                f"[Ronda 1 · Telemetría Macro] {dxy_str} | {tnx_str} | {vix_str}. "
                f"{macro_effect_explain} Estado de Noticias: [{news_status}] — {macro_ctx['news_summary']}."
            ),
            sentiment=macro_sentiment,
            round_num=1,
            round_title=r1_title,
            weight=macro_score,
        )

        # 1.2 🐂 BullHunter (Nodo Alcista SMC & Liquidez)
        bull_confidence = 35
        bull_args: List[str] = []

        if macro_trend == "BULLISH":
            bull_confidence += 24
            bull_args.append(f"tendencia institucional H1 alcista sobre EMA50 ({market_data.get('ema50_h1', ema50)})")
        elif price >= ema21:
            bull_confidence += 12
            bull_args.append(f"precio sosteniéndose sobre EMA21 M15 ({ema21})")

        if liquidity_dir == "BULLISH" or liquidity_struct.get("m5_trend") == "BULLISH":
            bull_confidence += 14
            bull_args.append(f"absorción de compras en M15/M5 ({liquidity_note})")
        else:
            bull_args.append(f"soporte estructural defendido en Swing Low {swing_low}")

        if 35 <= rsi <= 65:
            bull_confidence += 10
            bull_args.append(f"RSI M15 en {rsi:.1f} (M5 en {rsi_m5:.1f}) con margen de expansión y ATR en {atr}")

        if macd_diff > 0:
            bull_confidence += 8
            bull_args.append("histograma MACD positivo confirmando flujo de órdenes comprador")

        if prelim_signal == "BUY":
            bull_confidence += 8

        # Respuesta de BullHunter al contexto DXY/Bonos
        if macro_score >= 15:
            macro_boost = min(16, int(abs(macro_score) * 0.3))
            bull_confidence += macro_boost
            bull_macro_reply = (
                f"Además, el viento de cola macro ({dxy_str} y {tnx_str}) respalda compras institucionales en {symbol}."
            )
        elif macro_score <= -15:
            macro_penalty = min(18, int(abs(macro_score) * 0.3))
            bull_confidence -= macro_penalty
            bull_macro_reply = (
                f"Reconozco viento en contra del DXY/US10Y (Score {macro_score:+d}), por lo que exijo confirmación estricta sobre {ema21} antes de comprar."
            )
        else:
            bull_macro_reply = (
                f"Con el DXY y los Bonos US10Y en equilibrio neutral, la estructura técnica de liquidez en {swing_low} manda."
            )

        bull_confidence = max(10, min(96, bull_confidence))
        add_msg(
            agent_name="BullHunter",
            role="Nodo Alcista SMC & Liquidez",
            avatar="🐂",
            text=(
                f"[Ronda 1 · Tesis Alcista ({bull_confidence}%)] En {symbol} @ {price}: detecto "
                + ", ".join(bull_args)
                + f". {bull_macro_reply}"
            ),
            sentiment="BULLISH" if bull_confidence >= 55 else "NEUTRAL",
            round_num=1,
            round_title=r1_title,
            weight=bull_confidence,
        )

        # 1.3 🐻 BearCritic (Abogado del Diablo & Trampas)
        bear_confidence = 35
        bear_attacks: List[str] = []

        if macro_trend == "BEARISH":
            bear_confidence += 24
            bear_attacks.append(
                f"la estructura mayor H1 es BAJISTA bajo resistencia institucional en {h1_swing_high}"
            )
        elif liquidity_struct.get("near_h1_resistance"):
            bear_confidence += 14
            bear_attacks.append(
                f"el precio está chocando contra el techo de oferta H1 en {h1_swing_high} (riesgo de bull-trap)"
            )

        if liquidity_dir == "BEARISH" or liquidity_struct.get("m5_trend") == "BEARISH":
            bear_confidence += 14
            bear_attacks.append(f"hay distribución y rechazo vendedor en M15/M5 ({liquidity_note})")

        if price < ema21:
            bear_confidence += 10
            bear_attacks.append(f"el precio cotiza por debajo de la EMA21 M15 ({ema21}) con techo en Swing High {swing_high}")

        if macd_diff < 0:
            bear_confidence += 8
            bear_attacks.append("el momentum MACD es negativo")

        if rsi > 66:
            bear_confidence += 12
            bear_attacks.append(f"RSI M15 ({rsi:.1f}) acusa agotamiento comprador cerca de sobrecompra")
        elif 34 <= rsi <= 62 and macro_trend == "BEARISH":
            bear_confidence += 10
            bear_attacks.append(f"RSI ({rsi:.1f}) tiene amplio recorrido libre hacia abajo")

        if prelim_signal == "SELL":
            bear_confidence += 8

        # Crítica sobre DXY, Bonos, Spread y Noticias
        max_normal_spread = 35.0 if macro_ctx["is_gold"] else (85.0 if "BTC" in symbol.upper() else 2.5)
        if spread > max_normal_spread:
            bear_confidence += 15
            bear_attacks.append(f"el spread actual ({spread} pips) degrada la esperanza matemática")

        if macro_score <= -15:
            macro_bear_boost = min(16, int(abs(macro_score) * 0.3))
            bear_confidence += macro_bear_boost
            bear_attacks.append(
                f"la fuerza del DXY y los rendimientos US10Y (Score {macro_score:+d}) presionan a la baja a {symbol}"
            )
        elif macro_score >= 15:
            macro_bear_penalty = min(16, int(abs(macro_score) * 0.3))
            bear_confidence -= macro_bear_penalty

        if news_status == "HIGH_IMPACT_BLOCK":
            bear_confidence = max(bear_confidence, 88)
            bear_attacks.append(
                f"ALERTA DE NOTICIAS ({news_status}): operar en medio de publicación macro es una trampa de latencia y deslizamiento"
            )
        elif news_status == "CAUTION":
            bear_confidence += 6
            bear_attacks.append(f"calendario en estado CAUTION ({macro_ctx['news_summary']})")

        if not bear_attacks:
            bear_attacks.append(
                f"aunque no hay divergencia bajista crítica en M15, advierto vigilar barridos de stops bajo {swing_low} y la resistencia en {swing_high}"
            )

        bear_confidence = max(10, min(96, bear_confidence))
        add_msg(
            agent_name="BearCritic",
            role="Abogado del Diablo & Trampas",
            avatar="🐻",
            text=(
                f"[Ronda 1 · Contrapeso Bajista ({bear_confidence}%)] Replico a BullHunter en {symbol}: "
                + "; ".join(bear_attacks)
                + "."
            ),
            sentiment="BEARISH" if bear_confidence >= 55 else "NEUTRAL",
            round_num=1,
            round_title=r1_title,
            weight=bear_confidence,
        )

        # =========================================================================
        # RONDA 2 — CAPA OCULTA DE RÉPLICA CRUZADA (DEBATE NEURONAL)
        # =========================================================================
        r2_title = "Ronda 2 — Capa Oculta de Réplica Cruzada (Debate Neuronal)"

        # Contrastar pesos sinápticos: Estructura Técnica (M15/M5/H1) vs Fuerza Macro (DXY/US10Y/VIX)
        tech_delta = bull_confidence - bear_confidence
        if tech_delta >= 10 and macro_score >= 10:
            # Resonancia sináptica alcista (Técnico + Macro alineados al alza)
            bull_confidence = min(97, bull_confidence + 7)
            bear_confidence = max(8, bear_confidence - 7)
            cross_conclusion = (
                f"RESONANCIA SINÁPTICA ALCISTA: BullHunter demuestra absorción institucional en {swing_low} y MacroRadar "
                f"confirma apoyo de DXY/Bonos US10Y ({macro_score:+d}). Las objeciones de BearCritic quedan neutralizadas. "
                f"Pesos ajustados -> BullHunter: {bull_confidence}% vs BearCritic: {bear_confidence}%."
            )
            cross_sentiment = "BULLISH"
        elif tech_delta <= -10 and macro_score <= -10:
            # Resonancia sináptica bajista (Técnico + Macro alineados a la baja)
            bear_confidence = min(97, bear_confidence + 7)
            bull_confidence = max(8, bull_confidence - 7)
            cross_conclusion = (
                f"RESONANCIA SINÁPTICA BAJISTA: BearCritic impone su tesis con rechazo en {swing_high} respaldado por "
                f"presión macro de DXY/US10Y ({macro_score:+d}). BullHunter retira compras agresivas. "
                f"Pesos ajustados -> BearCritic: {bear_confidence}% vs BullHunter: {bull_confidence}%."
            )
            cross_sentiment = "BEARISH"
        elif abs(tech_delta) >= 16 and abs(macro_score) < 15:
            # Dominio técnico puro con macro neutral
            dominant_node = "BullHunter (Flujo Comprador SMC)" if tech_delta > 0 else "BearCritic (Flujo Vendedor SMC)"
            if tech_delta > 0:
                bull_confidence = min(95, bull_confidence + 4)
                bear_confidence = max(12, bear_confidence - 4)
            else:
                bear_confidence = min(95, bear_confidence + 4)
                bull_confidence = max(12, bull_confidence - 4)
            cross_conclusion = (
                f"DOMINIO ESTRUCTURAL M15/M5: Con DXY y US10Y neutrales ({macro_score:+d}), se impone {dominant_node} "
                f"por confluencia de EMAs, RSI ({rsi:.1f}) y liquidez ({liquidity_note}). "
                f"Pesos finales -> BullHunter: {bull_confidence}% vs BearCritic: {bear_confidence}%."
            )
            cross_sentiment = "BULLISH" if tech_delta > 0 else "BEARISH"
        else:
            # Choque o divergencia entre Estructura Técnica y Fuerza Macro
            cross_conclusion = (
                f"CHOQUE SINÁPTICO (DIVERGENCIA): Estructura técnica M15/M5 (Bull {bull_confidence}% vs Bear {bear_confidence}%) "
                f"colisiona con el flujo Macro DXY/US10Y/VIX (Score {macro_score:+d}). Ningún nodo logra supremacía absoluta "
                f"sin correr riesgo de barrido en el rango {swing_low} – {swing_high}."
            )
            cross_sentiment = "NEUTRAL"

        add_msg(
            agent_name="DebateCrossNode",
            role="Réplica entre BullHunter y BearCritic",
            avatar="🔄",
            text=f"[Ronda 2 · Cruce Sináptico Técnico vs Macro] {cross_conclusion}",
            sentiment=cross_sentiment,
            round_num=2,
            round_title=r2_title,
            weight=max(bull_confidence, bear_confidence),
        )

        # =========================================================================
        # RONDA 3 — CAPA DE DECISIÓN Y ENVÍO AL GESTOR DE RIESGO (SL/TP)
        # =========================================================================
        r3_title = "Ronda 3 — Capa de Decisión y Envío al Gestor de Riesgo (SL/TP)"

        balance = float(account_summary.get("balance", 0.0) or 0.0)
        currency = str(account_summary.get("currency", "USD") or "USD")
        is_oil = RiskCalculator.is_oil_symbol(symbol)
        max_allowed_spread = 8.0 if macro_ctx["is_gold"] else (95.0 if "BTC" in symbol.upper() else 6.0)

        risk_approved = True
        risk_veto_reasons: List[str] = []

        if balance <= 0:
            risk_approved = False
            risk_veto_reasons.append("Balance de cuenta en 0 o no disponible")
        if spread > max_allowed_spread:
            risk_approved = False
            risk_veto_reasons.append(f"Spread actual ({spread} pips) excede límite seguro ({max_allowed_spread} pips)")

        # Evaluación del veredicto por ChiefArbiter
        final_verdict = "HOLD"
        consensus_score = 0

        if not risk_approved:
            final_verdict = "HOLD"
            consensus_score = 0
            arbiter_text = (
                f"[Ronda 3 · Sentencia Neuronal] ⛔ OPERACIÓN RETENIDA (HOLD) en {symbol}: "
                + " | ".join(risk_veto_reasons)
                + ". Se instruye a RiskSentinel mantener el capital en liquidez y dejar pre-calculados los niveles."
            )
            arbiter_sentiment = "HOLD"
        else:
            if not is_oil and bull_confidence > bear_confidence and (bull_confidence >= 68 and bear_confidence <= 52):
                consensus_score = int(round((bull_confidence * 0.65) + ((100 - bear_confidence) * 0.35)))
                if prelim_signal == "BUY" and consensus_score < self.min_consensus_threshold and bull_confidence >= 70:
                    consensus_score = self.min_consensus_threshold
                if consensus_score >= self.min_consensus_threshold:
                    final_verdict = "BUY"
            elif bear_confidence > bull_confidence and (bear_confidence >= 68 and bull_confidence <= 52):
                consensus_score = int(round((bear_confidence * 0.65) + ((100 - bull_confidence) * 0.35)))
                if prelim_signal == "SELL" and consensus_score < self.min_consensus_threshold and bear_confidence >= 70:
                    consensus_score = self.min_consensus_threshold
                if consensus_score >= self.min_consensus_threshold:
                    final_verdict = "SELL"
            else:
                consensus_score = int(round(max(bull_confidence, bear_confidence)))
                final_verdict = "HOLD"

            if final_verdict in ["BUY", "SELL"]:
                arbiter_text = (
                    f"[Ronda 3 · Sentencia Neuronal] ✅ VEREDICTO APROBADO: {final_verdict} en {symbol} con "
                    f"{consensus_score}% de Consenso Neuronal (Bull {bull_confidence}% | Bear {bear_confidence}% | "
                    f"Macro {macro_score:+d} | Noticias {news_status}). "
                    f"Envío orden de entrada al Gestor de Riesgo (RiskSentinel) para dimensionar SL/TP estructural y lotaje al 2%."
                )
                arbiter_sentiment = final_verdict
            else:
                arbiter_text = (
                    f"[Ronda 3 · Sentencia Neuronal] ⏸️ VEREDICTO: HOLD (Mantener al Margen) en {symbol}. "
                    f"Consenso Neuronal en {consensus_score}% (umbral requerido: {self.min_consensus_threshold}%). "
                    f"Se pasa a RiskSentinel para dejar pre-calculado el mapa estructural SL/TP al 2% por si se activa gatillo."
                )
                arbiter_sentiment = "HOLD"

        add_msg(
            agent_name="ChiefArbiter",
            role="Orquestador Neuronal",
            avatar="⚖️",
            text=arbiter_text,
            sentiment=arbiter_sentiment,
            round_num=3,
            round_title=r3_title,
            weight=consensus_score,
        )

        # Construir plan matemático de ejecución con RiskCalculator / estructura M5-M15
        execution_plan = self._build_execution_plan(
            symbol=symbol,
            chosen_action=final_verdict,
            market_data=market_data,
            entry_plan=entry_plan,
            account_summary=account_summary,
        )

        # 3.2 🛡️ RiskSentinel (Gestor de Entrada, SL/TP Estructural y Lotaje 2%)
        sizing_error = execution_plan["risk_error"]
        if sizing_error and final_verdict in ("BUY", "SELL"):
            risk_approved = False
            risk_veto_reasons.append(sizing_error)
        if sizing_error:
            sizing_text = f"Lotaje pendiente de validación ({sizing_error})."
        else:
            sizing_text = (
                f"Lote {execution_plan['lot_2pct']} | Pérdida estimada al SL antes de comisiones "
                f"{execution_plan['risk_amount']:.2f} {currency} ({execution_plan['risk_pct']:.2f}%)."
            )
        structural_ref = swing_low if execution_plan["action"] == "BUY" else swing_high
        if risk_approved and final_verdict in ["BUY", "SELL"]:
            sentinel_text = (
                f"[Ronda 3 · Handoff Gestor de Riesgo] 🎯 ORDEN RECIBIDA de ChiefArbiter para {symbol} ({final_verdict}): "
                f"Precio de Entrada = {execution_plan['entry_price']} | "
                f"Stop Loss Estructural = {execution_plan['sl']} (protegido detrás de Swing M5/M15 en {structural_ref} + colchón ATR {atr} + Spread {spread} pips, {execution_plan['sl_pips']} pips) | "
                f"Meta Candado 1:2 = {execution_plan['target_1_to_2']} (al tocarse mueve SL automáticamente a {execution_plan['locked_sl_at_1_to_2']} asegurando +1.2R libre de riesgo) | "
                f"Take Profit 1:3 = {execution_plan['tp']} (Ratio {execution_plan['rr']} para dejar correr ganancias) | "
                f"{sizing_text}"
            )
            sentinel_sentiment = "APPROVED"
        elif not risk_approved:
            sentinel_text = (
                f"[Ronda 3 · Veto de Protección] ⛔ EJECUCIÓN RETENIDA en {symbol}: "
                + " | ".join(risk_veto_reasons)
                + f". Niveles estructurales calculados en espera ({execution_plan['action']}): Entrada {execution_plan['entry_price']} | "
                f"SL {execution_plan['sl']} | Meta 1:2 {execution_plan['target_1_to_2']} (Candado +1.2R en {execution_plan['locked_sl_at_1_to_2']}) | "
                f"TP 1:3 {execution_plan['tp']}."
            )
            sentinel_sentiment = "VETO"
        else:
            sentinel_text = (
                f"[Ronda 3 · Mapa Estructural Pre-Calculado] 🛡️ En espera de gatillo ({final_verdict}) en {symbol}. "
                f"Plan listo para proyección {execution_plan['action']}: Entrada = {execution_plan['entry_price']} | "
                f"SL Estructural (Swing {structural_ref} + ATR + Spread) = {execution_plan['sl']} ({execution_plan['sl_pips']} pips) | "
                f"Meta Candado 1:2 = {execution_plan['target_1_to_2']} (SL a +1.2R en {execution_plan['locked_sl_at_1_to_2']}) | "
                f"Take Profit 1:3 = {execution_plan['tp']} | {sizing_text}"
            )
            sentinel_sentiment = "APPROVED"

        add_msg(
            agent_name="RiskSentinel",
            role="Gestor de Entrada, SL/TP Estructural y Lotaje 2%",
            avatar="🛡️",
            text=sentinel_text,
            sentiment=sentinel_sentiment,
            round_num=3,
            round_title=r3_title,
            weight=100 if risk_approved else 0,
        )

        debate_result = {
            "symbol": symbol,
            "timestamp": now_str,
            "verdict": final_verdict,
            "consensus_score": consensus_score,
            "bull_confidence": bull_confidence,
            "bear_confidence": bear_confidence,
            "macro_score": macro_score,
            "news_status": news_status,
            "risk_approved": risk_approved,
            "execution_plan": execution_plan,
            "debate": debate_messages,
        }

        self.save_debate(debate_result)
        return debate_result

    def save_debate(self, debate_result: Dict[str, Any]):
        """Persiste el debate neuronal para que la plataforma web lo muestre en tiempo real."""
        try:
            os.makedirs(os.path.dirname(DEBATE_LOG_FILE), exist_ok=True)
            # Reemplazar debate previo del mismo símbolo o insertar al inicio
            existing_idx = next(
                (i for i, d in enumerate(self.debate_history) if d.get("symbol") == debate_result.get("symbol")),
                None,
            )
            if existing_idx is not None:
                self.debate_history.pop(existing_idx)
            self.debate_history.insert(0, debate_result)
            if len(self.debate_history) > 15:
                self.debate_history.pop()
            tmp_path = f"{DEBATE_LOG_FILE}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.debate_history, f, indent=2, ensure_ascii=False)
            for attempt in range(4):
                try:
                    os.replace(tmp_path, DEBATE_LOG_FILE)
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    import time
                    time.sleep(0.06)
        except Exception as e:
            print(f"[ERROR] No se pudo guardar debate de agentes: {e}", flush=True)
