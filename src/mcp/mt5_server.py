"""
Servidor MCP (Model Context Protocol) para MetaTrader 5 y el Comité de Agentes.
Permite que los agentes y subagentes de IA consulten precios, velas H1/M15/M5,
analicen entradas estructurales al 2% de riesgo, ejecuten debates de consenso
y gestionen posiciones con el Candado 1:2 y Trailing Dinámico.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import MCPServer
from src.core.mt5_connector import MT5Connector
from src.core.risk_calculator import RiskCalculator
from src.core.manual_trader import ManualTrader
from src.agents.brain_agent import BrainAgent
from src.agents.trade_manager import TradeManager
from src.agents.supreme_director import SupremeDirector
from src.core.ai_profiles import get_resolved_roster, mark_anthropic_quota_exhausted, restore_anthropic_quota
from src.core.market_heatmap import MarketHeatmapEngine
from src.core.trade_journal import TradeJournal
from src.hft.engine import HFT_STATE_FILE, NexusHFTEngine

mcp = MCPServer("mt5-nexus-trading")

_connector = MT5Connector(active_mode="DEMO")
_calculator = RiskCalculator(risk_pct=2.0)
_trade_manager = TradeManager()
_director = SupremeDirector(auto_execute=False)
_heatmap_engine = MarketHeatmapEngine()
_trade_journal = TradeJournal()
_hft_engine = NexusHFTEngine(connector=_connector, risk_pct=2.0, auto_trade=False)


def _ensure_connected(mode: Optional[str] = None) -> bool:
    if mode and mode.upper() in ("DEMO", "REAL") and _connector.active_mode != mode.upper():
        return _connector.switch_account(mode.upper())
    # Si el terminal se cerró por detrás, no devolver datos de cuenta "congelados": reconectar.
    if not _connector.is_alive():
        return _connector.connect()
    return True


@mcp.tool()
def mt5_status_and_account(mode: Optional[str] = None) -> Dict[str, Any]:
    """Devuelve el resumen de la cuenta conectada en MT5 (DEMO o REAL) y las posiciones abiertas."""
    if not _ensure_connected(mode):
        return {"connected": False, "error": "No se pudo conectar a MetaTrader 5."}
    return {
        "connected": True,
        "account": _connector.get_account_summary(),
        "open_positions": _connector.get_open_positions(),
    }


@mcp.tool()
def mt5_switch_terminal(mode: str) -> Dict[str, Any]:
    """Cambia entre la terminal DEMO y REAL de MetaTrader 5."""
    ok = _connector.switch_account(mode.upper())
    return {
        "success": ok,
        "mode": _connector.active_mode,
        "account": _connector.get_account_summary() if ok else {},
    }


@mcp.tool()
def mt5_analyze_entry(
    symbol: str,
    action: str = "AUTO",
    risk_pct: float = 2.0,
    tp_ratio: float = 3.0,
) -> Dict[str, Any]:
    """
    Analiza profundamente la estructura Multi-Temporal (H1, M15, M5) de un símbolo:
    Calcula Stop Loss estructural detrás de Swings + ATR + Spread, objetivo 1:2 (Candado Real +1.65R -> +2.00R),
    Take Profit adaptativo (1:2.05-2.10 con ADX < 28; Runner 1:3+ con ADX >= 28) y lotaje exacto <= 2% de la cuenta.
    tp_ratio=3.0 significa "automático" (lo decide el arquitecto SL/TP).
    """
    if not _ensure_connected():
        return {"success": False, "error": "MT5 no está conectado."}
    acc = _connector.get_account_summary()
    req_action = action.upper() if action and action.upper() in ("BUY", "SELL") else None
    return _calculator.analyze_optimal_entry(
        connector=_connector,
        symbol=symbol,
        action=req_action,
        account_balance=acc.get("balance", 0.0),
        risk_pct=risk_pct,
        tp_ratio=tp_ratio,
    )


@mcp.tool()
def mt5_scan_and_debate(mode: str = "DEMO", auto_trade: bool = False) -> Dict[str, Any]:
    """
    Ejecuta un ciclo completo del Cerebro Multi-Agente (Scout + Comité de 4 Agentes + Gestor 1:2)
    y actualiza data/live_state.json.
    """
    brain = BrainAgent(default_mode=mode.upper(), auto_trade=auto_trade)
    if not brain.initialize():
        return {"success": False, "error": f"No se pudo inicializar MT5 en modo {mode}."}
    state = brain.run_cycle()
    return {"success": True, "state": state}


@mcp.tool()
def mt5_execute_smart_trade(
    symbol: str,
    action: str = "AUTO",
    sl_pips: Optional[float] = None,
    sl_price: Optional[float] = None,
    risk_pct: float = 2.0,
    tp_ratio: float = 3.0,
) -> Dict[str, Any]:
    """
    Ejecuta una orden inteligente en MT5 calculando el lotaje exacto al 2% de riesgo,
    SL estructural y registro automático en el gestor de protección 1:2.
    """
    if not _ensure_connected():
        return {"success": False, "error": "MT5 no está conectado."}
    trader = ManualTrader(connector=_connector, risk_pct=risk_pct)
    return trader.execute_order(
        symbol=symbol,
        action=action,
        sl_price=sl_price,
        sl_pips=sl_pips,
        tp_ratio=tp_ratio,
        risk_pct=risk_pct,
    )


@mcp.tool()
def mt5_manage_open_trades() -> Dict[str, Any]:
    """
    Revisa todas las posiciones abiertas y aplica la gestión de AGENTS.md: Break-Even limpio (+0.12R) en +1.35R
    (+1.15R contra-tendencia), Candado Real 1:2 (+1.65R -> +2.00R) y Trailing según estructura M5 y ATR.
    """
    if not _ensure_connected():
        return {"success": False, "error": "MT5 no está conectado."}
    actions = _trade_manager.monitor_and_manage(_connector)
    return {
        "success": True,
        "actions_taken": actions,
        "managed_positions": _trade_manager.managed_positions,
        "open_positions": _connector.get_open_positions(),
    }


@mcp.tool()
def mt5_director_decree(symbol: str = "XAUUSD", execute_if_approved: bool = False) -> Dict[str, Any]:
    """
    Convoca al Director Supremo (CIO) para auditar el trabajo de todos los bots sobre `symbol`
    (Macro DXY/US10Y/VIX/Noticias + Red Neuronal de 3 Rondas + Gestor de Riesgo 2% + Candado 1:2)
    y emitir el Decreto Ejecutivo de Entrada.
    """
    if not _ensure_connected():
        return {"success": False, "error": "MT5 no está conectado."}
    return _director.evaluate_and_command(
        connector=_connector,
        symbol=symbol,
        execute_if_approved=execute_if_approved,
    )


@mcp.tool()
def mt5_heatmap_and_regime() -> Dict[str, Any]:
    """
    Devuelve el Mapa de Calor del Nasdaq Big-Tech (7 Magníficos + QQQ) y el Mapa de Calor
    de Liquidez Institucional (PDH/PDL, Asia Range, Volume POC, FVG y Régimen de Mercado) de los 7 activos.
    """
    _ensure_connected()
    return _heatmap_engine.build_full_heatmap(_connector)


@mcp.tool()
def mt5_learning_memory(symbol: Optional[str] = None, account_mode: Optional[str] = None) -> Dict[str, Any]:
    """
    Devuelve la memoria evolutiva de operaciones cerradas en DuckDB (Magic #998877),
    separada por perfil de cuenta (DEMO USD vs REAL USC), tasas de acierto y lecciones de QuantCoach.
    """
    acct = {}
    if _ensure_connected(account_mode):
        try:
            _trade_journal.sync_mt5_history(_connector)
            acct = _connector.get_account_summary() or {}
        except Exception:
            pass
    return _trade_journal.get_summary(
        symbol=symbol,
        account_login=acct.get("login"),
        account_mode=account_mode or acct.get("mode") or _connector.active_mode,
        currency=acct.get("currency"),
    )


@mcp.tool()
def mt5_ai_profile_status(
    mark_anthropic_exhausted: bool = False,
    restore_anthropic: bool = False,
) -> Dict[str, Any]:
    """
    Consulta el perfil multi-modelo activo (francotirador / institucional / ahorro) y la cadena
    de respaldo automática. Permite conmutar a respaldo Gemini si se agota la cuota de Anthropic.
    """
    if mark_anthropic_exhausted:
        mark_anthropic_quota_exhausted()
    elif restore_anthropic:
        restore_anthropic_quota()
    return get_resolved_roster()


@mcp.tool()
def mt5_hft_microstructure_radar(symbol: str = "XAUUSD", mode: Optional[str] = None) -> Dict[str, Any]:
    """
    Escanea en vivo Order Flow (ticks/s, Tick Delta %, absorción) y Microestructura
    Precio A -> Precio B (VWAP, Micro-POC, Micro-FVG, rango 6h) exclusivo de Oro (XAUUSD).
    """
    if not _ensure_connected(mode):
        return {"success": False, "error": "No se pudo conectar a MetaTrader 5."}
    target = (symbol or "XAUUSD").strip()
    if target.upper() == "ALL":
        return _hft_engine.scan_all_microstructure(auto_execute=False)
    return _hft_engine.scan_symbol(target)


@mcp.tool()
def mt5_hft_execute_scalp(
    symbol: str = "XAUUSD",
    action: str = "AUTO",
    risk_pct: float = 2.0,
    preview_only: bool = False,
) -> Dict[str, Any]:
    """
    Valida todas las reglas de AGENTS.md (<= 2.0% USD/USC, Petróleo SOLO VENTA,
    Anti-Piso/Techo, Escudo USD <= 2) y previsualiza o ejecuta una entrada HFT en MT5.
    """
    if not _ensure_connected():
        return {"success": False, "error": "MT5 no está conectado."}
    return _hft_engine.execute_manual_or_auto_scalp(
        symbol=symbol,
        action=action,
        risk_pct=risk_pct,
        preview_only=preview_only,
    )


@mcp.tool()
def mt5_hft_manage_positions() -> Dict[str, Any]:
    """
    Ejecuta un pulso inmediato del Gestor Ultrarrápido HFT:
    Break-Even limpio (+0.12R), cobro directo 1:2.05 o Candado Real 1:2 + Runner por Order Flow.
    """
    if not _ensure_connected():
        return {"success": False, "error": "MT5 no está conectado."}
    pulse = _hft_engine.pulse_fast_loop()
    return {
        "success": True,
        **pulse,
        "managed_positions": _hft_engine.trade_manager.load_managed_positions(),
        "open_positions": _connector.get_open_positions(),
    }


@mcp.tool()
def mt5_hft_status() -> Dict[str, Any]:
    """
    Devuelve la telemetría viva del bot HFT (latencia, ciclos, estado de hft_live_state.json y posiciones).
    """
    import json

    st = _hft_engine.status()
    disk_state: Dict[str, Any] = {}
    try:
        if HFT_STATE_FILE.exists():
            disk_state = json.loads(HFT_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        disk_state = {}
    return {
        "engine": st,
        "managed_positions": _hft_engine.trade_manager.load_managed_positions(),
        "last_state": disk_state,
    }


if __name__ == "__main__":
    mcp.run()
