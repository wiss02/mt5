"""
Módulo Gestor de Entrada y Ejecución Inteligente (Smart Entry & Manual Trader).
Antes de entrar al mercado (Skill `dynamic-sl-tp-architect`):
1. Analiza profundamente la estructura Multi-Temporal (H1, M15, M5), Swings, ATR e Imanes de Liquidez.
2. Si no se fuerza un SL fijo, coloca el Stop Loss estructural óptimo detrás de liquidez + spread.
3. Calcula el lotaje exacto al 2% de riesgo de la cuenta (USD o USC Centavo).
4. Adapta el TP a imanes reales (evitando TPs lejanos irreales) y vincula la orden al TradeManager
   para Break-Even (+0.75R/+0.85R), parcial (+1.40R), Candado 1:2 (+1.2R) y Runner dinámico en M5.
"""

from datetime import datetime
from typing import Dict, Any, Optional
from src.core.mt5_connector import MT5Connector, get_pip_size
from src.core.risk_calculator import RiskCalculator
from src.agents.trade_manager import TradeManager


class ManualTrader:
    def __init__(self, connector: Optional[MT5Connector] = None, risk_pct: float = 2.0):
        self.connector = connector or MT5Connector()
        self.calculator = RiskCalculator(risk_pct=risk_pct)
        self.trade_manager = TradeManager()

    def preview_entry(
        self,
        symbol: str,
        action: Optional[str] = None,
        risk_pct: Optional[float] = None,
        tp_ratio: float = 3.0,
        liquidity_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Analiza profundamente el mercado antes de entrar y devuelve la propuesta óptima
        (Entrada, SL estructural, meta 1:2, TP adaptativo y lote exacto al 2%).
        """
        if not self.connector.is_connected:
            if not self.connector.connect():
                return {"success": False, "error": "No se pudo conectar a la terminal MT5 activa."}

        account = self.connector.get_account_summary()
        balance = account.get("balance", 0.0)
        return self.calculator.analyze_optimal_entry(
            connector=self.connector,
            symbol=symbol,
            action=action,
            account_balance=balance,
            risk_pct=risk_pct,
            tp_ratio=tp_ratio,
            liquidity_context=liquidity_context,
        )

    def execute_order(
        self,
        symbol: str,
        action: str = "AUTO",
        sl_price: Optional[float] = None,
        sl_pips: Optional[float] = None,
        tp_ratio: Optional[float] = None,
        risk_pct: Optional[float] = None,
        comment: str = "SmartEntry-2pct",
        liquidity_context: Optional[Dict[str, Any]] = None,
        allow_sl_recalc: bool = False,
    ) -> Dict[str, Any]:
        """
        Analiza profundamente la entrada, calcula el lotaje exacto al 2% y ejecuta la orden en MT5,
        dejándola vinculada al Gestor Dinámico (TradeManager) para asegurar ganancias en 1:2 y alargarlas en M5.
        """
        if not self.connector.is_connected:
            if not self.connector.connect():
                return {"success": False, "error": "No se pudo conectar a la terminal MT5 activa."}

        account = self.connector.get_account_summary()
        balance = account.get("balance", 0.0)
        currency = account.get("currency", "")

        if balance <= 0:
            return {"success": False, "error": f"Balance de cuenta insuficiente ({balance} {currency})."}

        # Regla institucional del usuario: Petróleo SOLO EN VENTA (SELL)
        if self.calculator.is_oil_symbol(symbol):
            if action and action.upper() == "BUY":
                return {
                    "success": False,
                    "error": "🛢️ Regla Institucional Activa: El Petróleo (USOIL/WTI) está configurado SOLO EN VENTA (SELL).",
                }
            requested_action = "SELL"
        else:
            requested_action = action.upper() if action and action.upper() in ["BUY", "SELL"] else None

        analysis = self.calculator.analyze_optimal_entry(
            connector=self.connector,
            symbol=symbol,
            action=requested_action,
            account_balance=balance,
            risk_pct=risk_pct,
            tp_ratio=float(tp_ratio) if tp_ratio is not None else 3.0,
            liquidity_context=liquidity_context,
            size_position=False,
        )

        if not analysis.get("success"):
            return analysis

        resolved_symbol = analysis["symbol"]
        final_action = analysis["action"]
        is_buy = final_action == "BUY"

        tick = self.connector.get_symbol_tick(resolved_symbol)
        if not tick:
            return {"success": False, "error": f"No se pudo obtener cotización de {resolved_symbol}."}

        entry_price = tick["ask"] if is_buy else tick["bid"]
        point = tick["point"]
        digits = tick["digits"]
        pip_sz = get_pip_size(resolved_symbol, digits, point)

        # Si el usuario especificó un SL manual explícito, respetarlo; si es automático y el precio ya cruzó, recalcular
        if sl_price is not None and sl_price > 0:
            calculated_sl = round(sl_price, digits)
            if allow_sl_recalc and ((is_buy and calculated_sl >= entry_price) or (not is_buy and calculated_sl <= entry_price)):
                calculated_sl = analysis["optimal_sl"]
        elif sl_pips is not None and sl_pips > 0:
            pips_dist = sl_pips * pip_sz
            calculated_sl = round(entry_price - pips_dist if is_buy else entry_price + pips_dist, digits)
        else:
            calculated_sl = analysis["optimal_sl"]

        if is_buy and calculated_sl >= entry_price:
            return {"success": False, "error": "Para BUY, el Stop Loss debe ser menor al precio de entrada."}
        if not is_buy and calculated_sl <= entry_price:
            return {"success": False, "error": "Para SELL, el Stop Loss debe ser mayor al precio de entrada."}

        risk_dist = abs(entry_price - calculated_sl)
        arch_tp_ratio = float(analysis.get("effective_tp_ratio") or (2.15 if analysis.get("is_counter_trend") else 2.8))
        if tp_ratio is not None and not analysis.get("is_counter_trend") and abs(float(tp_ratio) - 3.0) > 1e-6:
            effective_tp_ratio = max(2.0, min(4.0, float(tp_ratio)))
        elif tp_ratio is not None and analysis.get("is_counter_trend") and float(tp_ratio) <= 2.35:
            effective_tp_ratio = max(2.0, float(tp_ratio))
        else:
            effective_tp_ratio = max(2.0, arch_tp_ratio)

        reward_dist = risk_dist * effective_tp_ratio
        calculated_tp = round(entry_price + reward_dist if is_buy else entry_price - reward_dist, digits)
        target_1_2 = round(entry_price + (2.0 * risk_dist) if is_buy else entry_price - (2.0 * risk_dist), digits)
        locked_sl_1_2 = round(entry_price + (1.65 * risk_dist) if is_buy else entry_price - (1.65 * risk_dist), digits)

        try:
            lot, details = self.calculator.calculate_lot(
                symbol=resolved_symbol,
                entry_price=entry_price,
                sl_price=calculated_sl,
                account_balance=balance,
                risk_pct=risk_pct
            )
        except Exception as e:
            return {"success": False, "error": f"Error calculando lotaje: {str(e)}"}

        order_res = self.connector.open_order(
            symbol=resolved_symbol,
            order_type=final_action,
            volume=lot,
            sl=calculated_sl,
            tp=calculated_tp,
            comment=comment,
            risk_pct=details["target_risk_pct"],
            expected_login=account.get("login"),
        )

        if not order_res.get("success"):
            return {
                "success": False,
                "error": order_res.get("error", "Fallo al enviar orden a MT5"),
                "entry_analysis": analysis,
                "calculation_details": details
            }

        # Registrar inmediatamente en el TradeManager para vigilancia cada 3s y alargamiento Runner
        details = order_res.get("calculation_details", details)
        ticket_str = str(order_res["ticket"])
        is_ct = bool(analysis.get("is_counter_trend", False))
        be_trig = float(analysis.get("breakeven_trigger_r", 1.15 if is_ct else 1.35))
        self.trade_manager.managed_positions = self.trade_manager.load_managed_positions()
        self.trade_manager.managed_positions[ticket_str] = {
            "account_login": account.get("login"),
            "symbol": resolved_symbol,
            "type": final_action,
            "initial_sl": calculated_sl,
            "initial_tp": calculated_tp,
            "price_open": order_res.get("price", entry_price),
            "is_counter_trend": is_ct,
            "trade_style": analysis.get("trade_style", "DIRECT_1_TO_2"),
            "runner_potential": bool(analysis.get("runner_potential", False)),
            "breakeven_trigger_r": be_trig,
            "breakeven_locked": False,
            "partial_locked": False,
            "protected_at_1_to_2": False,
            "trailing_active": False,
            "tp_expansions": 0,
            "max_rr_reached": 0.0,
            "last_update": datetime.now().strftime("%H:%M:%S"),
        }
        self.trade_manager.save_managed_positions()

        return {
            "success": True,
            "ticket": order_res["ticket"],
            "symbol": resolved_symbol,
            "action": final_action,
            "volume": order_res.get("volume", lot),
            "entry_price": order_res.get("price", entry_price),
            "sl": calculated_sl,
            "target_1_to_2": target_1_2,
            "locked_sl_at_1_2": locked_sl_1_2,
            "tp": calculated_tp,
            "risk_amount": details["actual_risk_amount"],
            "risk_pct": details["actual_risk_pct"],
            "risk_includes_commission": details["includes_commission"],
            "currency": currency,
            "tp_ratio": f"1:{effective_tp_ratio:.2f}".rstrip("0").rstrip(".") if "." in f"{effective_tp_ratio:.2f}" else f"1:{effective_tp_ratio:.1f}",
            "trade_style": analysis.get("trade_style"),
            "sl_tp_rationale": analysis.get("sl_tp_rationale"),
            "entry_quality_score": analysis.get("entry_quality_score"),
            "quality_notes": analysis.get("quality_notes", []),
            "protection_rule": (
                f"Sin parciales: SL libre hasta +{be_trig:.2f}R (Break-Even +0.12R), Candado 1:2 en {target_1_2} "
                f"(-> SL {locked_sl_1_2}, +1.65R y +2.00R en +2.35R) con Runner en ADX >= 28."
            )
        }
