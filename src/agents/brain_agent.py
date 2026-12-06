"""
Agente Cerebro (Brain / Orquestador Central con Red Neuronal de Debate de 3 Rondas).
Coordina en tiempo real:
- ScoutAgent (priorizando el Oro XAUUSD y resolviendo símbolos del broker con RiskCalculator)
- MacroNewsEngine (correlaciones institucionales DXY, US10Y, VIX y Calendario de Noticias)
- RiskCalculator (análisis profundo H1/M15/M5, SL estructural, Candado 1:2 a +1.2R, TP 1:3 y Lotaje 2%)
- ConsensusNetwork (Red Neuronal de Debate de 3 Rondas + Handoff al Gestor de Riesgo)
- RiskGuardian & TradeManager (protección de capital y gestión dinámica en vivo)
Persiste el estado completo (incluyendo macro_snapshot) en data/live_state.json.
"""

import json
import os
from datetime import datetime
from typing import Dict, Any, List, Optional

from src.core.mt5_connector import MT5Connector
from src.core.risk_calculator import RiskCalculator

try:
    from src.core.macro_news_engine import MacroNewsEngine
except Exception:
    MacroNewsEngine = None

from src.agents.scout_agent import ScoutAgent
from src.agents.risk_guardian import RiskGuardian
from src.agents.trade_manager import TradeManager
from src.agents.consensus_network import ConsensusNetwork
from src.agents.supreme_director import SupremeDirector

STATE_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "data", "live_state.json")


class BrainAgent:
    def __init__(self, default_mode: str = "DEMO", symbols: Optional[List[str]] = None, auto_trade: bool = False):
        self.connector = MT5Connector(active_mode=default_mode)
        self.scout = ScoutAgent(symbols=symbols)
        self.risk_calculator = RiskCalculator(risk_pct=2.0, min_rr_ratio=2.0)
        self.risk_guardian = RiskGuardian(risk_per_trade_pct=2.0)
        self.trade_manager = TradeManager()
        self.consensus_network = ConsensusNetwork()
        self.supreme_director = SupremeDirector(auto_execute=False)
        self.macro_engine = MacroNewsEngine() if MacroNewsEngine is not None else None
        self.auto_trade = auto_trade
        self.logs: List[Dict[str, str]] = []
        self.is_running = False

    def log(self, message: str, level: str = "INFO"):
        entry = {
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        }
        self.logs.insert(0, entry)
        if len(self.logs) > 60:
            self.logs.pop()
        print(f"[{entry['timestamp']}] [{level}] {message}", flush=True)

    def _default_macro_snapshot(self) -> Dict[str, Any]:
        return {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "dxy": {"price": 0.0, "change_pct": 0.0, "trend": "FLAT", "gold_effect": "NEUTRAL"},
            "us10y": {"yield_pct": 0.0, "change_pct": 0.0, "trend": "FLAT", "gold_effect": "NEUTRAL"},
            "vix": {"level": 0.0, "change_pct": 0.0, "regime": "NORMAL", "gold_effect": "NEUTRAL"},
            "news": {
                "status": "CLEAR",
                "headline_summary": "Sin eventos macroeconómicos de alto impacto inminentes en USD",
                "high_impact_events": [],
            },
            "macro_score_for_gold": 0,
            "macro_bias_for_gold": "NEUTRAL",
            "symbol_macro_alignment": "Telemetría macro inicializando.",
        }

    def initialize(self) -> bool:
        """Inicializa la conexión con la terminal MT5 configurada."""
        success = self.connector.connect()
        if success:
            acc = self.connector.get_account_summary()
            self.log(
                f"Cerebro conectado a terminal MT5 en modo {acc.get('mode')} (Cuenta {acc.get('login')} - {acc.get('server')})."
            )
            self.log(
                "Red Neuronal de Debate de 3 Rondas ACTIVADA (MacroRadar, BullHunter, BearCritic, DebateCrossNode, ChiefArbiter, RiskSentinel)."
            )
        else:
            self.log("Fallo al conectar con terminal MT5.", level="ERROR")
        return success

    def run_cycle(self) -> Dict[str, Any]:
        """
        Ejecuta un ciclo completo de monitoreo macro, escaneo H1/M15/M5, debate neuronal de 3 rondas y gestión:
        1. Obtener estado de la cuenta y posiciones abiertas.
        2. Monitorear posiciones abiertas (Candado 1:2 a +1.2R y Trailing Estructural M5).
        3. Consultar correlaciones Macro en vivo (DXY, US10Y, VIX, Noticias) centradas en XAUUSD.
        4. Escanear mercados con ScoutAgent (XAUUSD primero, resolviendo símbolo del broker).
        5. Calcular plan óptimo de entrada con RiskCalculator (2% lotaje, SL estructural, 1:2 y 1:3) y ejecutar Debate de 3 Rondas.
        6. Validar el decreto del Director y el plan de riesgo antes de ejecutar con auto_trade y consenso >= 75%.
        7. Persistir estado completo (incluyendo macro_snapshot) en data/live_state.json.
        """
        if not self.connector.is_connected:
            self.connector.connect()

        # 1. Estado de la cuenta y posiciones
        account = self.connector.get_account_summary()
        positions = self.connector.get_open_positions()
        balance = float(account.get("balance", 0.0) or 0.0)

        # 2. Gestión de operaciones vivas (Candado 1:2 -> +1.2R y Trailing M5)
        manage_actions = self.trade_manager.monitor_and_manage(self.connector)
        for act in manage_actions:
            self.log(act, level="ACTION")

        # 3. Instantánea Macro Institucional (DXY, US10Y, VIX, Noticias) centrada en el Oro (XAUUSD)
        macro_snapshot = self._default_macro_snapshot()
        if self.macro_engine is not None:
            try:
                macro_snapshot = self.macro_engine.get_macro_snapshot("XAUUSD")
            except Exception as e:
                self.log(f"Aviso consultando MacroNewsEngine: {e}", level="WARNING")

        # 4. Escaneo de mercados con los Scouts (XAUUSD primero)
        scanned_markets = self.scout.scan_all(self.connector)

        # 5. Análisis de entrada óptima (RiskCalculator) y Debates de 3 Rondas del Comité Neuronal
        debates_by_symbol: Dict[str, Any] = {}
        decision_events: List[Dict[str, Any]] = []

        for opp in scanned_markets:
            symbol = opp.get("symbol", "XAUUSD")
            broker_symbol = opp.get("broker_symbol") or self.risk_calculator.resolve_symbol(symbol) or symbol

            # Obtener alineación macro específica del símbolo (usa caché de 60s de MacroNewsEngine)
            sym_macro = macro_snapshot
            if self.macro_engine is not None:
                try:
                    sym_macro = self.macro_engine.get_macro_snapshot(symbol)
                except Exception:
                    sym_macro = macro_snapshot

            # Calcular plan estructural de entrada con RiskCalculator (SL detrás de Swing + ATR + Spread, 1:2, 1:3, Lote 2%)
            prelim_action = opp.get("signal") if opp.get("signal") in ["BUY", "SELL"] else None
            entry_plan: Dict[str, Any] = {"success": False}
            if opp.get("status") == "SCANNED":
                try:
                    entry_plan = self.risk_calculator.analyze_optimal_entry(
                        connector=self.connector,
                        symbol=broker_symbol,
                        action=prelim_action,
                        account_balance=balance,
                        risk_pct=2.0,
                        tp_ratio=3.0,
                    )
                except Exception as e:
                    entry_plan = {"success": False, "error": str(e)}
                if not isinstance(entry_plan, dict):
                    entry_plan = {"success": False, "error": "El motor de riesgo no devolvió un plan válido."}

            opp["entry_plan"] = entry_plan

            # Ejecutar la Red Neuronal de Debate de 3 Rondas + Handoff al Gestor de Riesgo
            debate_res = self.consensus_network.conduct_debate(
                symbol=symbol,
                market_data=opp,
                account_summary=account,
                macro_snapshot=sym_macro,
                entry_plan=entry_plan,
            )
            # Evaluar y firmar con el Director Supremo sin duplicar consultas MT5
            director_eval = None
            try:
                decree = self.supreme_director.audit_dossier(
                    connector=self.connector,
                    symbol=broker_symbol,
                    account=account,
                    open_positions=positions,
                    market_scan=opp,
                    macro_snap=sym_macro,
                    entry_plan=entry_plan,
                    debate_res=debate_res,
                    execute_if_approved=False,
                )
                if isinstance(decree, dict):
                    director_eval = decree
                if director_eval is not None and isinstance(debate_res.get("debate"), list):
                    debate_res["debate"].append({
                        "timestamp": datetime.now().strftime("%H:%M:%S"),
                        "agent": "SupremeDirector",
                        "role": "Director Supremo / CIO (Decisión Final)",
                        "avatar": "👑",
                        "text": director_eval.get("executive_summary", "Auditoría ejecutiva completada."),
                        "sentiment": "APPROVED" if director_eval.get("approved") else "HOLD",
                    })
            except Exception as e:
                self.log(f"[Director Supremo] Falló la auditoría de {broker_symbol}: {e}", level="WARNING")
            debate_res["director_decree"] = director_eval
            debates_by_symbol[symbol] = debate_res
            opp["debate"] = debate_res

            # Sincronizar niveles del plan neuronal en el objeto de mercado escaneado
            exec_plan = debate_res.get("execution_plan")
            if not isinstance(exec_plan, dict):
                exec_plan = {}
            if exec_plan:
                opp["entry_price"] = exec_plan.get("entry_price", opp.get("entry_price"))
                opp["sl_price"] = exec_plan.get("sl", opp.get("sl_price"))
                opp["target_1_to_2"] = exec_plan.get("target_1_to_2", opp.get("target_1_to_2"))
                opp["locked_sl_at_1_to_2"] = exec_plan.get("locked_sl_at_1_to_2", opp.get("locked_sl_at_1_to_2"))
                opp["tp_price"] = exec_plan.get("tp", opp.get("tp_price"))

            verdict = debate_res.get("verdict")
            consensus_score = debate_res.get("consensus_score", 0)

            if verdict in ["BUY", "SELL"] and consensus_score >= 75 and opp.get("status") == "SCANNED":
                self.log(
                    f"🏛️ [RED NEURONAL 3 RONDAS] {symbol} ({broker_symbol}) -> {verdict} con {consensus_score}% de consenso "
                    f"(Macro Score: {debate_res.get('macro_score', 0):+d}, Noticias: {debate_res.get('news_status', 'CLEAR')}).",
                    level="CONSENSUS",
                )

                approved = False
                guardian_lot = 0.0
                if director_eval is None:
                    reason = "Falta el decreto del Director Supremo."
                elif director_eval.get("approved") is not True or director_eval.get("veto_reasons"):
                    reason = director_eval.get("executive_summary") or "El Director Supremo vetó la entrada."
                elif director_eval.get("proposed_action") != verdict:
                    reason = "La dirección del decreto no coincide con el veredicto del comité."
                elif entry_plan.get("success") is not True or entry_plan.get("action") != verdict:
                    reason = entry_plan.get("error") or "Falta un plan determinista válido para el veredicto."
                elif debate_res.get("risk_approved") is not True:
                    reason = exec_plan.get("risk_error") or "El comité no aprobó el riesgo de la entrada."
                elif (
                    exec_plan.get("action") != verdict
                    or exec_plan.get("risk_error")
                    or any(
                        type(exec_plan.get(key)) not in (int, float)
                        or not 0 < exec_plan[key] < float("inf")
                        or exec_plan[key] != entry_plan.get(audited_key)
                        for key, audited_key in (("entry_price", "entry_price"), ("sl", "optimal_sl"), ("tp", "optimal_tp"))
                    )
                ):
                    reason = "El plan de ejecución debe usar los niveles del plan determinista auditado."
                else:
                    approved, reason, guardian_lot = self.risk_guardian.validate_opportunity(
                        symbol=broker_symbol,
                        signal_type=verdict,
                        entry_price=exec_plan["entry_price"],
                        sl_price=exec_plan["sl"],
                        tp_price=exec_plan["tp"],
                        account_summary=account,
                        open_positions=positions,
                        current_spread_pips=opp.get("spread_pips", 0.0),
                        tick_info=opp.get("tick_info") or {},
                    )

                lot_size = guardian_lot
                opp["lot_2pct"] = lot_size

                decision_events.append(
                    {
                        "symbol": symbol,
                        "broker_symbol": broker_symbol,
                        "verdict": verdict,
                        "consensus_score": consensus_score,
                        "approved": approved,
                        "reason": reason,
                        "lot": lot_size,
                        "entry_price": exec_plan.get("entry_price"),
                        "sl": exec_plan.get("sl"),
                        "target_1_to_2": exec_plan.get("target_1_to_2"),
                        "locked_sl_at_1_to_2": exec_plan.get("locked_sl_at_1_to_2"),
                        "tp": exec_plan.get("tp"),
                    }
                )

                if approved:
                    self.log(
                        f"🛡️ [HANDOFF GESTOR DE RIESGO] {symbol}: Lote 2% = {lot_size} | Entrada {exec_plan.get('entry_price')} | "
                        f"SL {exec_plan.get('sl')} | Candado 1:2 {exec_plan.get('target_1_to_2')} (+1.2R en {exec_plan.get('locked_sl_at_1_to_2')}) | "
                        f"TP 1:3 {exec_plan.get('tp')}.",
                        level="RISK",
                    )
                    if self.auto_trade:
                        order_res = self.connector.open_order(
                            symbol=broker_symbol,
                            order_type=verdict,
                            volume=lot_size,
                            sl=exec_plan["sl"],
                            tp=exec_plan["tp"],
                            comment=f"NeuralSwarm-{consensus_score}",
                            risk_pct=self.risk_guardian.risk_per_trade_pct,
                            expected_login=account.get("login"),
                        )
                        if order_res.get("success"):
                            positions = self.connector.get_open_positions()
                            self.log(
                                f"⚡ [ORDEN EJECUTADA] {verdict} {order_res.get('volume', lot_size)} lotes en {broker_symbol} (Ticket #{order_res.get('ticket')}).",
                                level="EXECUTION",
                            )
                        else:
                            self.log(f"❌ Error al enviar orden en {broker_symbol}: {order_res.get('error')}", level="ERROR")
                    else:
                        self.log(
                            f"ℹ️ Modo Simulación: Veredicto {verdict} ({consensus_score}%) listo para {symbol} (Auto-Trade desactivado).",
                            level="ALERT",
                        )
                else:
                    self.log(f"⛔ [VETO DE RIESGO] {symbol}: {reason}", level="WARNING")

        # 6. Estructurar snapshot del estado en vivo para el Panel Web
        state = {
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "mode": account.get("mode", self.connector.active_mode),
            "auto_trade": self.auto_trade,
            "account": account,
            "open_positions": positions,
            "macro_snapshot": macro_snapshot,
            "committee_roster": [
                {
                    "name": "MacroRadar",
                    "role": "Analista Macro DXY · Bonos US10Y · VIX · Noticias",
                    "avatar": "🌐",
                    "status": "ACTIVO",
                },
                {
                    "name": "BullHunter",
                    "role": "Nodo Alcista SMC & Liquidez",
                    "avatar": "🐂",
                    "status": "ACTIVO",
                },
                {
                    "name": "BearCritic",
                    "role": "Abogado del Diablo & Trampas",
                    "avatar": "🐻",
                    "status": "ACTIVO",
                },
                {
                    "name": "DebateCrossNode",
                    "role": "Réplica entre BullHunter y BearCritic",
                    "avatar": "🔄",
                    "status": "ACTIVO",
                },
                {
                    "name": "ChiefArbiter",
                    "role": "Orquestador Neuronal",
                    "avatar": "⚖️",
                    "status": "ACTIVO",
                },
                {
                    "name": "RiskSentinel",
                    "role": "Gestor de Entrada, SL/TP Estructural y Lotaje 2%",
                    "avatar": "🛡️",
                    "status": "ACTIVO",
                },
            ],
            "debates": debates_by_symbol,
            "scanned_markets": [
                {
                    "symbol": m.get("symbol"),
                    "broker_symbol": m.get("broker_symbol", m.get("symbol")),
                    "status": m.get("status"),
                    "signal": m.get("signal"),
                    "score": m.get("score"),
                    "macro_trend": m.get("macro_trend"),
                    "current_price": m.get("current_price"),
                    "entry_price": m.get("entry_price"),
                    "sl_price": m.get("sl_price"),
                    "target_1_to_2": m.get("target_1_to_2"),
                    "locked_sl_at_1_to_2": m.get("locked_sl_at_1_to_2"),
                    "tp_price": m.get("tp_price"),
                    "lot_2pct": m.get("lot_2pct"),
                    "swing_low": m.get("swing_low"),
                    "swing_high": m.get("swing_high"),
                    "structure_change": m.get("structure_change"),
                    "ema21": m.get("ema21"),
                    "ema50": m.get("ema50"),
                    "rsi": m.get("rsi"),
                    "rsi_m5": m.get("rsi_m5"),
                    "atr": m.get("atr"),
                    "atr_m5": m.get("atr_m5"),
                    "macd_diff": m.get("macd_diff"),
                    "liquidity_sweep": m.get("liquidity_sweep"),
                    "liquidity_note": m.get("liquidity_note"),
                    "spread_pips": m.get("spread_pips"),
                    "reasons": m.get("reasons", []),
                    "entry_plan": m.get("entry_plan"),
                    "debate": m.get("debate"),
                }
                for m in scanned_markets
            ],
            "decision_events": decision_events,
            "recent_logs": self.logs[:25],
        }

        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self.log(f"Error guardando estado JSON: {e}", level="ERROR")

        return state
