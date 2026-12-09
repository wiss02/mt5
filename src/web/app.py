"""Servidor local del panel Nexus con Gestor Dinámico 1:2 y Comité Multi-Agente en Vivo."""

from __future__ import annotations

import argparse
import gzip
import inspect
import json
import logging
import math
import os
import sys
import threading
import time
import warnings
from datetime import datetime, timedelta, timezone

warnings.filterwarnings("ignore", message=".*inplace keyword.*")
warnings.filterwarnings("ignore", message=".*Pandas4Warning.*")
warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", module=r"yfinance(\..*)?")
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from plotly.offline import get_plotlyjs

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.mt5_connector import (
    MAGIC_NUMBER,
    TIMEFRAMES,
    TERMINAL_CONFIGS,
    _is_terminal_process_running,
    auto_trade_allowed_after_attach,
)
from src.core.manual_trader import ManualTrader
from src.core.risk_calculator import RiskCalculator
from src.core.command_chat import load_chat_history, append_chat_message, handle_user_chat_command, feed_agent_context
from src.core.agy_bridge import get_agy_bridge
from src.core.ai_profiles import (
    get_resolved_roster,
    load_profile_config,
    save_profile_config,
    mark_anthropic_quota_exhausted,
    restore_anthropic_quota,
    load_bridge_status,
    save_bridge_status,
)
from src.core.market_heatmap import MarketHeatmapEngine, detect_market_session
from src.core.trade_journal import TradeJournal
from src.core.alert_queue import AlertQueueManager
from src.agents.scout_agent import ScoutAgent
from src.agents.consensus_network import ConsensusNetwork
from src.agents.risk_guardian import (
    RiskGuardian,
    gold_or_duplicate_symbol_veto,
    non_gold_capacity_veto,
    usd_correlation_veto,
    usd_exposure_direction,
)
from src.agents.supreme_director import SupremeDirector
from src.agents.trade_manager import TradeManager, MANAGED_POS_FILE
from src.web.mt5_service import MT5ReadService, quote_freshness

try:
    from src.core.macro_news_engine import MacroNewsEngine
except Exception:
    MacroNewsEngine = None

STATIC = Path(__file__).resolve().parent / "static"
STATE_FILE = ROOT / "data" / "live_state.json"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/assets/panel.css": ("panel.css", "text/css; charset=utf-8"),
    "/assets/panel.js": ("panel.js", "text/javascript; charset=utf-8"),
    "/assets/vendor/bootstrap.min.css": ("vendor/bootstrap.min.css", "text/css; charset=utf-8"),
    "/assets/vendor/bootstrap.bundle.min.js": ("vendor/bootstrap.bundle.min.js", "text/javascript; charset=utf-8"),
    "/assets/vendor/bootstrap-icons.min.css": ("vendor/bootstrap-icons.min.css", "text/css; charset=utf-8"),
    "/assets/vendor/fonts/bootstrap-icons.woff2": ("vendor/fonts/bootstrap-icons.woff2", "font/woff2"),
}


@lru_cache(maxsize=2)
def plotly_bundle(compressed: bool) -> bytes:
    bundle = get_plotlyjs().encode("utf-8")
    return gzip.compress(bundle, compresslevel=5) if compressed else bundle


def load_managed_positions() -> dict:
    try:
        p = Path(MANAGED_POS_FILE)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


_MACRO_ENGINE = None
_MACRO_ENGINE_CLS = None
_HEATMAP_ENGINE = MarketHeatmapEngine(ttl_seconds=60)
_TRADE_JOURNAL = TradeJournal()
_ALERT_QUEUE = AlertQueueManager()
_CONSENSUS_NET = ConsensusNetwork()
_RISK_GUARDIAN = RiskGuardian(risk_per_trade_pct=2.0)
_SUPREME_DIRECTOR = SupremeDirector(auto_execute=False)


def _ny_datetime(now_utc: datetime | None = None) -> datetime:
    """Convierte UTC a hora de Nueva York (EST/EDT) sin depender de paquetes tzdata externos en Windows."""
    dt_utc = now_utc or datetime.now(timezone.utc)
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    else:
        dt_utc = dt_utc.astimezone(timezone.utc)
    y = dt_utc.year
    # 2.º domingo de marzo (07:00 UTC) a 1.er domingo de noviembre (06:00 UTC) = EDT (UTC-4), resto EST (UTC-5)
    mar1 = datetime(y, 3, 1, tzinfo=timezone.utc)
    dst_start = datetime(y, 3, 8 + ((6 - mar1.weekday()) % 7), 7, 0, tzinfo=timezone.utc)
    nov1 = datetime(y, 11, 1, tzinfo=timezone.utc)
    dst_end = datetime(y, 11, 1 + ((6 - nov1.weekday()) % 7), 6, 0, tzinfo=timezone.utc)
    offset_hours = -4 if dst_start <= dt_utc < dst_end else -5
    return dt_utc + timedelta(hours=offset_hours)


def _is_daily_rollover_blackout(symbol: str, now_utc: datetime | None = None) -> tuple[bool, str]:
    """
    Bloquea aperturas nuevas 25 min antes del cierre diario NY (16:35–18:05 NY) en índices/metales/forex/petróleo
    para evitar gaps de reapertura y spreads ensanchados de rollover (Cripto 24/7 queda exento).
    """
    sym_u = (symbol or "").upper()
    if any(c in sym_u for c in ("BTC", "ETH", "SOL", "XRP")):
        return False, ""
    ny_now = _ny_datetime(now_utc)
    ny_mins = ny_now.hour * 60 + ny_now.minute
    # 16:35 NY (995 min) a 18:05 NY (1085 min)
    if 995 <= ny_mins <= 1085:
        return (
            True,
            f"Escudo Anti-Rollover NY activo ({ny_now.strftime('%H:%M')} NY): no abrir {symbol} cerca del cierre/reapertura diaria (16:35–18:05 NY).",
        )
    return False, ""


def _check_high_impact_whipsaw_guard(
    symbol: str,
    spread_pips: float,
    dist_ema21_atr: float,
    macro_snap: dict | None,
) -> tuple[bool, str]:
    """
    Protocolo Anti-Latigazo en Noticias Rojas (NFP/CPI/FOMC):
    - `minutes_to_event > 0`: minutos faltantes antes del dato; `< 0`: minutos transcurridos tras el dato.
    - En Oro (XAUUSD, Regla #4 sin veto rígido): solo frena el minuto exacto del impacto (-2 a +2 min),
      o si post-noticia el spread sigue abierto (> 4.2 pips) o la vela climática está desbocada (|dist_ema21_atr| > 1.65).
    - En otros activos: frena desde 8 min antes hasta 3 min después del impacto High para evitar deslizamientos graves.
    """
    if not isinstance(macro_snap, dict):
        return False, ""
    events = (macro_snap.get("news") or {}).get("high_impact_events") or []
    high_evs = [
        e for e in events
        if isinstance(e, dict) and str(e.get("impact", "")).lower() == "high" and e.get("minutes_to_event") is not None
    ]
    if not high_evs:
        return False, ""

    sym_u = (symbol or "").upper()
    is_gold = ("XAU" in sym_u) or ("GOLD" in sym_u)

    for ev in high_evs:
        try:
            m_ev = float(ev.get("minutes_to_event"))
        except (TypeError, ValueError):
            continue
        title = str(ev.get("title") or "Noticia Roja")
        if is_gold:
            if -2.0 <= m_ev <= 2.0:
                return True, f"Protocolo Absorción Oro ({title}): esperando cierre de los primeros 2 min del impacto para evitar latigazo inicial."
            if -15.0 <= m_ev <= 10.0:
                if spread_pips > 4.2:
                    return True, f"Protocolo Spread Post-Noticia Oro ({title}): spread actual {spread_pips:.1f} pips > 4.2 pips; esperando normalización."
                if m_ev < 0 and abs(dist_ema21_atr) > 1.65:
                    return True, f"Protocolo Anti-Clímax Oro ({title}): precio extendido ({dist_ema21_atr:+.2f} ATR vs EMA21); esperando absorción/pullback M5."
        else:
            if -3.0 <= m_ev <= 8.0:
                return True, f"Escudo Anti-Deslizamiento ({title}, {m_ev:+.0f}m): bloqueando {symbol} durante el impacto de noticia High."
    return False, ""


def _can_open_live_position(
    target_sym: str,
    target_act: str,
    live_positions: list[dict],
    account: dict | None = None,
    realized_pnl_today: float = 0.0,
    max_open: int = 4,
    *,
    confirmation_context: dict | None = None,
) -> tuple[bool, str]:
    """Verifica al disparar Rollover NY, Kill-Switch, Desbloqueo por Confirmación, duplicados y exposición USD."""
    ro_blk, ro_msg = _is_daily_rollover_blackout(target_sym)
    if ro_blk:
        return False, ro_msg
    if account:
        ks_ok, ks_msg = _RISK_GUARDIAN.check_daily_kill_switch(account, realized_pnl_today=realized_pnl_today)
        if not ks_ok:
            return False, ks_msg
        if account.get("login"):
            cd_ok, cd_msg = _TRADE_JOURNAL.check_symbol_cooldown(
                symbol=target_sym,
                action=target_act,
                account_login=int(account["login"]),
                account_mode=str(account.get("mode", "DEMO")),
                confirmation_context=confirmation_context,
            )
            if not cd_ok:
                return False, cd_msg

    clean_target = RiskGuardian._clean_base_symbol(target_sym)
    cap_msg = non_gold_capacity_veto(clean_target, live_positions, max_open)
    if cap_msg:
        return False, cap_msg
    dup_msg = gold_or_duplicate_symbol_veto(
        clean_target,
        target_act,
        live_positions,
        caller_magic=MAGIC_NUMBER,
    )
    if dup_msg:
        return False, dup_msg
    corr_msg = usd_correlation_veto(clean_target, target_act, live_positions)
    if corr_msg:
        return False, corr_msg

    return True, "OK"


def get_live_macro_snapshot(symbol: str = "XAUUSD") -> dict:
    global _MACRO_ENGINE, _MACRO_ENGINE_CLS
    try:
        if MacroNewsEngine is not None:
            if _MACRO_ENGINE is None or _MACRO_ENGINE_CLS is not MacroNewsEngine:
                _MACRO_ENGINE = MacroNewsEngine()
                _MACRO_ENGINE_CLS = MacroNewsEngine
            snap = _MACRO_ENGINE.get_macro_snapshot(symbol)
            if isinstance(snap, dict):
                return snap
    except Exception:
        logging.debug("Fallback macro snapshot para %s", symbol, exc_info=True)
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
        "symbol_macro_alignment": f"Radar macro activo para {symbol}.",
    }


def agent_snapshot(current_account: dict, path: Path = STATE_FILE) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        updated = datetime.strptime(data.get("last_update", ""), "%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError, TypeError):
        return None

    freshness, age = quote_freshness(updated)
    account = data.get("account")
    other_account = (
        isinstance(account, dict)
        and bool(account.get("login") and current_account.get("login"))
        and (account["login"], account.get("server")) != (current_account["login"], current_account.get("server"))
    )
    return {
        "last_update": data["last_update"],
        "freshness": freshness,
        "age_seconds": age,
        "mode": data.get("mode"),
        "auto_trade": data.get("auto_trade"),
        "other_account": other_account,
        "macro_snapshot": data.get("macro_snapshot"),
        "entry_plan": data.get("entry_plan"),
        "entry_plans": data.get("entry_plans", {}),
        "committee_roster": data.get("committee_roster", []),
        "debates": data.get("debates", {}),
        "scanned_markets": data.get("scanned_markets", []),
        "catalog_scan": data.get("catalog_scan"),
        "decision_events": data.get("decision_events", []),
        "recent_logs": data.get("recent_logs", []),
        "managed_positions": load_managed_positions(),
    }


def _cli_account_is_current(service: MT5ReadService, account_context: str) -> bool:
    status = service.status()
    return bool(account_context and status.get("connected") and status.get("account_context") == account_context)


def _cli_execution_is_current(service: MT5ReadService, account_context: str) -> bool:
    return bool(
        _cli_account_is_current(service, account_context)
        and getattr(service, "cli_auto_trade_enabled", lambda: False)()
        and load_bridge_status().get("enabled")
    )


def _claim_cli_execution(service, bridge, account_context, broker_symbol, action, verdict) -> bool:
    return (
        _cli_execution_is_current(service, account_context)
        and bridge.claim_trigger(account_context, broker_symbol, action, verdict)
    )


def run_live_committee_scan(service: MT5ReadService, symbols: list[str] | None = None, auto_trade: bool = False) -> dict:
    """
    Ejecuta el escaneo multimercado, el Radar Macro del Oro (DXY, US10Y, VIX, Noticias)
    y el debate neuronal multi-ronda de los 5 nodos sobre la conexión activa del panel
    de forma segura (thread-safe), sin bloquear MT5 con llamadas de red externas.
    """
    # 1. Consultas HTTP externas FUERA de service._lock para no congelar el panel ni el vigilante de 3s
    macro_snap = get_live_macro_snapshot("XAUUSD")
    try:
        nasdaq_snap = _HEATMAP_ENGINE.get_nasdaq_tech_heatmap()
    except Exception:
        nasdaq_snap = {}

    roster_info = get_resolved_roster()
    bridge = get_agy_bridge()
    bridge_st = load_bridge_status()
    cli_gate_active = bool(bridge_st.get("enabled") and bridge.is_available())

    with service._lock:
        status = service.status()
        if not status.get("connected"):
            raise ValueError("Conecta primero MetaTrader 5 desde el panel para escanear en vivo.")

        connector = service.connector
        account = connector.get_account_summary()
        positions = connector.get_open_positions()
        acct_login = account.get("login")
        acct_mode = account.get("mode", connector.active_mode)
        acct_ccy = account.get("currency", "USD")

        trade_manager = TradeManager()
        manage_actions = trade_manager.monitor_and_manage(connector)

        avail_symbols = service.symbols()
        if not symbols:
            symbols = ["XAUUSD", "NAS100", "USOIL", "EURUSD", "GBPUSD", "USDJPY", "BTCUSD"]

        # Garantizar siempre al Oro (XAUUSD o su variante como XAUUSD.sc) como primer símbolo
        existing_gold = [s for s in symbols if s.upper().startswith("XAUUSD")]
        if existing_gold:
            gold_sym = existing_gold[0]
        else:
            gold_candidates = [s for s in (avail_symbols or []) if s.upper().startswith("XAUUSD")]
            if gold_candidates:
                gold_candidates.sort(key=lambda s: (s.upper() != "XAUUSD", len(s), s))
                gold_sym = gold_candidates[0]
            else:
                gold_sym = "XAUUSD"
        symbols = [gold_sym] + [s for s in symbols if s != gold_sym and not s.upper().startswith("XAUUSD")]

        risk_calc = RiskCalculator(risk_pct=2.0)
        scout = ScoutAgent(symbols=symbols)
        consensus = _CONSENSUS_NET
        risk_guardian = _RISK_GUARDIAN

        def _pulse_sl_between_symbols() -> None:
            if positions:
                for p_act in trade_manager.monitor_and_manage(connector):
                    manage_actions.append(p_act)

        scanned_markets = scout.scan_all(connector, on_step=_pulse_sl_between_symbols)
        preloaded_scans = {str(m.get("symbol")): m for m in scanned_markets if m.get("symbol")}
        debates_by_symbol = {}
        entry_plans_by_symbol = {}
        decision_events = []
        logs = []

        # Sincronización DuckDB aislada por perfil de cuenta (DEMO USD vs REAL USC) + Post-Mortem QuantCoach
        try:
            newly_closed = _TRADE_JOURNAL.sync_mt5_history(connector)
            learning_summary = _TRADE_JOURNAL.get_summary(
                account_login=acct_login,
                account_mode=acct_mode,
                currency=acct_ccy,
            )
            for closed_tr in newly_closed:
                tr_ccy = closed_tr.get("currency", acct_ccy)
                append_chat_message(
                    sender=f"Registro DuckDB · {closed_tr.get('account_mode', acct_mode)}",
                    role="Cierre Detectado en Tiempo Real",
                    avatar="📒",
                    msg_type="agent",
                    symbol=closed_tr.get("symbol", "XAUUSD"),
                    text=f"[CIERRE #{closed_tr.get('position_id')}] {closed_tr.get('symbol')} ({closed_tr.get('action')}) cerró en {closed_tr.get('profit', 0):+.2f} {tr_ccy} ({closed_tr.get('outcome')}). {closed_tr.get('note', '')}",
                )
                if cli_gate_active:
                    def _run_coach(tr=dict(closed_tr), lsum=dict(learning_summary)) -> None:
                        pm = bridge.analyze_closed_trade_postmortem(tr, lsum)
                        if pm.get("success") and pm.get("lesson_text"):
                            _TRADE_JOURNAL.save_coach_lesson(
                                rule_id=f"coach-{tr.get('position_id')}",
                                symbol=str(tr.get("symbol", "GLOBAL")),
                                regime=str(tr.get("outcome", "CLOSED")),
                                severity=pm.get("severity", "INFO"),
                                lesson_text=pm["lesson_text"],
                                account_mode=str(tr.get("account_mode", acct_mode)),
                            )
                            append_chat_message(
                                sender=f"QuantCoach · {pm.get('model_label', 'CLI')}",
                                role=f"Antigravity CLI Real ({pm.get('elapsed_sec', 0)}s · {pm.get('tokens', 0)} tok)",
                                avatar="🎓",
                                msg_type="agent",
                                symbol=tr.get("symbol", "XAUUSD"),
                                text=f"[LECCIÓN GUARDADA EN DUCKDB · #{tr.get('position_id')}] {pm['lesson_text']}",
                            )
                    threading.Thread(target=_run_coach, daemon=True).start()
        except Exception:
            newly_closed = []
            learning_summary = {}

        realized_pnl_today = _TRADE_JOURNAL.get_today_realized_pnl(
            account_login=acct_login,
            account_mode=acct_mode,
        )
        ks_ok, ks_msg = risk_guardian.check_daily_kill_switch(account, realized_pnl_today=realized_pnl_today)

        # Mapa de calor reutilizando las velas H1/M15 ya leídas por ScoutAgent (0 doble descarga a MT5)
        try:
            heatmap_snap = _HEATMAP_ENGINE.build_full_heatmap(
                connector,
                symbols=symbols,
                preloaded_scans=preloaded_scans,
                preloaded_nasdaq=nasdaq_snap,
            )
            heatmap_by_sym = {str(a.get("symbol", "")).upper(): a for a in heatmap_snap.get("assets", [])}
        except Exception:
            heatmap_snap = {}
            heatmap_by_sym = {}

        now_time = datetime.now().strftime("%H:%M:%S")
        for act in manage_actions:
            logs.append({"timestamp": now_time, "level": "ACTION", "message": act})

        sig = inspect.signature(consensus.conduct_debate)
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())

        for opp in scanned_markets:
            # Intercalar vigilancia rápida de SL entre cada símbolo escaneado para 0 latencia durante el ciclo de 12s
            if positions:
                try:
                    intra_acts = trade_manager.monitor_and_manage(connector)
                    for ia in intra_acts:
                        logs.insert(0, {"timestamp": datetime.now().strftime("%H:%M:%S"), "level": "ACTION", "message": ia})
                except Exception:
                    logging.exception("Error en vigilancia intra-ciclo de SL")
            sym = opp.get("symbol")
            skill_hm = heatmap_by_sym.get(str(sym).upper()) or next(
                (v for k, v in heatmap_by_sym.items() if str(sym).upper().startswith(k[:5])), {}
            )
            if opp.get("status") != "SCANNED":
                pause_reason = opp.get("reason") or "Mercado en pausa o sin cotización reciente del bróker."
                opp.pop("_frames", None)
                opp.pop("_journal_instance", None)
                opp["skill_heatmap"] = skill_hm
                opp["macro_snapshot"] = macro_snap
                paused_plan = {"symbol": sym, "success": False, "status": opp.get("status", "WAITING_DATA"), "error": pause_reason}
                entry_plans_by_symbol[sym] = paused_plan
                opp["entry_plan"] = paused_plan
                paused_debate = {
                    "symbol": sym,
                    "verdict": "HOLD",
                    "consensus_score": 0,
                    "summary": pause_reason,
                    "debate": [],
                    "director_decree": {
                        "symbol": sym,
                        "approved": False,
                        "decree_status": "MARKET_PAUSED",
                        "proposed_action": "HOLD",
                        "director_score": 0,
                        "executive_summary": f"⏸️ {sym}: {pause_reason}",
                        "veto_reasons": [pause_reason],
                    },
                }
                debates_by_symbol[sym] = paused_debate
                opp["debate"] = paused_debate
                logs.append({
                    "timestamp": now_time,
                    "level": "INFO",
                    "message": f"[{sym}] En pausa de sesión / cotización cerrada ({pause_reason})",
                })
                continue

            pre_frames = opp.get("_frames")
            pre_tick = opp.get("tick_info")

            try:
                forced_action = opp.get("signal") if opp.get("signal") in ("BUY", "SELL") else None
                entry_plan = risk_calc.analyze_optimal_entry(
                    connector=connector,
                    symbol=sym,
                    action=forced_action,
                    account_balance=float(account.get("balance", 0.0) or 0.0),
                    risk_pct=2.0,
                    tp_ratio=3.0,
                    liquidity_context=skill_hm,
                    preloaded_frames=pre_frames,
                    preloaded_tick=pre_tick,
                )
                if not isinstance(entry_plan, dict):
                    entry_plan = {"success": False, "error": "El motor de riesgo no devolvió un plan."}
            except Exception as exc:
                entry_plan = {"symbol": sym, "success": False, "error": str(exc)}

            entry_plans_by_symbol[sym] = entry_plan
            opp["entry_plan"] = entry_plan
            opp["macro_snapshot"] = macro_snap
            opp["skill_heatmap"] = skill_hm
            opp["skill_memory"] = learning_summary
            opp["_journal_instance"] = _TRADE_JOURNAL
            if not opp.get("sl_price") and entry_plan.get("optimal_sl"):
                opp["sl_price"] = entry_plan["optimal_sl"]
            if not opp.get("tp_price") and entry_plan.get("optimal_tp"):
                opp["tp_price"] = entry_plan["optimal_tp"]

            debate_kwargs = {}
            if accepts_var_kw or "macro_snapshot" in sig.parameters:
                debate_kwargs["macro_snapshot"] = macro_snap
            if accepts_var_kw or "entry_plan" in sig.parameters:
                debate_kwargs["entry_plan"] = entry_plan

            debate_res = consensus.conduct_debate(sym, opp, account, **debate_kwargs)
            if isinstance(debate_res, dict):
                # FIX BUG #1: Si el Comité votó BUY/SELL distinto al entry_plan preliminar (ej. Scout en HOLD),
                # recalcular entry_plan en la dirección votada ANTES de auditar con SupremeDirector.
                voted_verdict = debate_res.get("verdict")
                if (
                    voted_verdict in ("BUY", "SELL")
                    and not (RiskCalculator.is_oil_symbol(sym) and voted_verdict == "BUY")
                    and str(entry_plan.get("action") or "").upper() != voted_verdict
                ):
                    try:
                        aligned_plan = risk_calc.analyze_optimal_entry(
                            connector=connector,
                            symbol=sym,
                            action=voted_verdict,
                            account_balance=float(account.get("balance", 0.0) or 0.0),
                            risk_pct=2.0,
                            tp_ratio=3.0,
                            liquidity_context=skill_hm,
                            preloaded_frames=pre_frames,
                            preloaded_tick=pre_tick,
                        )
                        if isinstance(aligned_plan, dict) and aligned_plan.get("success"):
                            entry_plan = aligned_plan
                            entry_plans_by_symbol[sym] = entry_plan
                            opp["entry_plan"] = entry_plan
                            opp["sl_price"] = entry_plan.get("optimal_sl")
                            opp["tp_price"] = entry_plan.get("optimal_tp")
                            debate_res["entry_plan"] = entry_plan
                    except Exception:
                        pass

                debate_res.setdefault("entry_plan", entry_plan)
                debate_res.setdefault("macro_snapshot", macro_snap)
                try:
                    max_sp = risk_guardian._max_spread_for(sym)
                    cur_sp = float(opp.get("spread_pips", 0.0) or 0.0)
                    direct_python_exec = bool(auto_trade and not cli_gate_active and ks_ok and cur_sp <= max_sp)
                    _SUPREME_DIRECTOR.auto_execute = direct_python_exec
                    director_eval = _SUPREME_DIRECTOR.audit_dossier(
                        connector=connector,
                        symbol=sym,
                        account=account,
                        open_positions=positions,
                        market_scan=opp,
                        macro_snap=macro_snap,
                        entry_plan=entry_plan,
                        debate_res=debate_res,
                        execute_if_approved=direct_python_exec,
                        persist_immediately=False,
                    )
                    if director_eval.get("execution_receipt") and director_eval["execution_receipt"].get("success"):
                        positions = connector.get_open_positions()
                        rec_py = director_eval["execution_receipt"]
                        _TRADE_JOURNAL.record_entry_snapshot(
                            position_id=int(rec_py["ticket"]),
                            account_login=int(acct_login or 0),
                            account_mode=str(acct_mode),
                            currency=str(acct_ccy),
                            symbol=rec_py["symbol"],
                            action=rec_py["action"],
                            volume=float(rec_py["volume"]),
                            entry_price=float(rec_py["entry_price"]),
                            executor_tag=f"Director-{director_eval.get('director_score', 85)}",
                            regime=str(skill_hm.get("regime", "AUTO")),
                        )

                    # Compuerta previa obligatoria: Kill-Switch diario y Spread máximo ANTES de consumir CLI o abrir órdenes
                    max_sp = risk_guardian._max_spread_for(sym)
                    cur_sp = float(opp.get("spread_pips", 0.0) or 0.0)
                    if director_eval.get("approved") and not ks_ok:
                        director_eval["approved"] = False
                        director_eval["decree_status"] = "BLOCKED_DAILY_KILL_SWITCH"
                        director_eval["veto_reasons"].insert(0, ks_msg)
                        director_eval["executive_summary"] = f"🛑 {ks_msg}"
                    elif director_eval.get("approved") and cur_sp > max_sp:
                        sp_msg = f"Spread elevado ({cur_sp:.1f} pips > máx {max_sp:.1f} pips en {sym})."
                        director_eval["approved"] = False
                        director_eval["decree_status"] = "BLOCKED_HIGH_SPREAD"
                        director_eval["veto_reasons"].insert(0, sp_msg)
                        director_eval["executive_summary"] = f"⏳ {sp_msg}"
                    else:
                        ro_blk, ro_msg = _is_daily_rollover_blackout(sym)
                        nw_blk, nw_msg = _check_high_impact_whipsaw_guard(
                            sym,
                            cur_sp,
                            float(opp.get("dist_ema21_atr") or entry_plan.get("dist_ema21_atr") or 0.0),
                            macro_snap,
                        )
                        if director_eval.get("approved") and ro_blk:
                            director_eval["approved"] = False
                            director_eval["decree_status"] = "BLOCKED_DAILY_ROLLOVER"
                            director_eval["veto_reasons"].insert(0, ro_msg)
                            director_eval["executive_summary"] = f"⏳ {ro_msg}"
                        elif director_eval.get("approved") and nw_blk:
                            director_eval["approved"] = False
                            director_eval["decree_status"] = "BLOCKED_NEWS_WHIPSAW"
                            director_eval["veto_reasons"].insert(0, nw_msg)
                            director_eval["executive_summary"] = f"⏳ {nw_msg}"

                    # Gatillo Event-Driven hacia Antigravity CLI Real (agy.exe) SOLO cuando pasa todos los filtros Python
                    if director_eval.get("approved") and cli_gate_active:
                        prop_act = str(director_eval.get("proposed_action") or "").upper()
                        account_context = status.get("account_context")
                        broker_symbol = opp.get("broker_symbol")
                        cached_cli = (
                            bridge.get_cached_verdict(broker_symbol, prop_act, account_context=account_context)
                            if account_context and broker_symbol else None
                        )
                        if cached_cli:
                            director_eval["cli_audit"] = cached_cli
                            if cached_cli.get("verdict") == "VETO":
                                director_eval["approved"] = False
                                director_eval["decree_status"] = "VETOED_BY_ANTIGRAVITY_CLI"
                                director_eval["veto_reasons"].append(f"CLI ({cached_cli.get('model_label')}): {cached_cli.get('reasoning')}")
                                director_eval["executive_summary"] = (
                                    f"⛔ VETO ANTIGRAVITY CLI ({cached_cli.get('model_label')}): {cached_cli.get('reasoning')}"
                                )
                            elif cached_cli.get("verdict") == "APPROVE" and auto_trade:
                                conf_val = float(cached_cli.get("confidence") or director_eval.get("director_score") or 85.0)
                                cli_conf_ctx = {
                                    "confirmed_signal": True,
                                    "entry_price": float(entry_plan.get("entry_price") or opp.get("current_price") or 0.0),
                                    "score": conf_val,
                                    "pulled_back_or_fresh": True,
                                    "structural_reclaim": True,
                                    "high_certainty_reversal": bool(conf_val >= 87.0 or str(opp.get("liquidity_sweep", "NONE")) != "NONE"),
                                }
                                can_open, why_open = _can_open_live_position(
                                    sym,
                                    prop_act,
                                    positions,
                                    account=account,
                                    realized_pnl_today=realized_pnl_today,
                                    confirmation_context=cli_conf_ctx,
                                )
                                if (
                                    can_open
                                    and _claim_cli_execution(service, bridge, account_context, broker_symbol, prop_act, cached_cli)
                                ):
                                    trader = ManualTrader(connector=connector, risk_pct=2.0)
                                    cli_tp_r = cached_cli.get("optimal_tp_ratio") or entry_plan.get("effective_tp_ratio")
                                    rec = trader.execute_order(
                                        symbol=broker_symbol,
                                        action=prop_act,
                                        sl_price=entry_plan.get("optimal_sl"),
                                        tp_ratio=cli_tp_r,
                                        risk_pct=2.0,
                                        comment=f"CLI-{cached_cli.get('confidence', 85)}",
                                        liquidity_context=skill_hm,
                                        allow_sl_recalc=True,
                                    )
                                    director_eval["execution_receipt"] = rec
                                    if rec.get("success"):
                                        positions = connector.get_open_positions()
                                        _TRADE_JOURNAL.record_entry_snapshot(
                                            position_id=int(rec["ticket"]),
                                            account_login=int(acct_login or 0),
                                            account_mode=str(acct_mode),
                                            currency=str(acct_ccy),
                                            symbol=rec["symbol"],
                                            action=rec["action"],
                                            volume=float(rec["volume"]),
                                            entry_price=float(rec["entry_price"]),
                                            executor_tag=f"CLI-{cached_cli.get('confidence', 85)}",
                                            regime=str(skill_hm.get("regime", "AUTO")),
                                        )
                                        append_chat_message(
                                            sender="Ejecución Automática 2%",
                                            role=f"Aprobado por {cached_cli.get('model_label', 'CLI')}",
                                            avatar="⚡",
                                            msg_type="execution",
                                            symbol=sym,
                                            text=(
                                                f"⚡ [AUTO-TRADE APROBADO POR CLI] Orden #{rec.get('ticket')} en {sym}: "
                                                f"{rec.get('action')} {rec.get('volume')} lotes (2%) | SL: {rec.get('sl')} | "
                                                f"Candado 1:2: {rec.get('target_1_to_2')} | TP ({rec.get('tp_ratio')}): {rec.get('tp')}."
                                            ),
                                            plan=rec,
                                        )
                                elif not can_open:
                                    director_eval["veto_reasons"].append(why_open)
                        else:
                            lessons_list = [
                                (l.get("text") or l.get("lesson_text"))
                                for l in (learning_summary.get("coach_lessons") or [])[:4]
                                if isinstance(l, dict)
                            ]
                            compact_dossier = {
                                "symbol": sym,
                                "proposed_action": prop_act,
                                "price": opp.get("current_price"),
                                "spread_pips": opp.get("spread_pips"),
                                "spread_atr_pct": opp.get("spread_atr_pct"),
                                "structure_change": opp.get("structure_change"),
                                "account_mode": acct_mode,
                                "account_currency": acct_ccy,
                                "account_context": account_context,
                                "broker_symbol": opp.get("broker_symbol"),
                                "tech_score": opp.get("score"),
                                "director_score": director_eval.get("director_score"),
                                "price_a": entry_plan.get("price_a", opp.get("price_a")),
                                "price_b": entry_plan.get("price_b", opp.get("price_b")),
                                "acceleration_atr": opp.get("acceleration_ratio"),
                                "macro_trend_h1": opp.get("macro_trend"),
                                "trade_style": entry_plan.get("trade_style", "WITH_TREND_SWING"),
                                "sl_tp_rationale": entry_plan.get("sl_tp_rationale", ""),
                                "range_6h": {
                                    "low": opp.get("range_low_6h"),
                                    "high": opp.get("range_high_6h"),
                                    "pos_pct": opp.get("range_pos_pct"),
                                },
                                "range_24h_h1": {
                                    "low": opp.get("range_low_24h"),
                                    "high": opp.get("range_high_24h"),
                                    "pos_pct": opp.get("range_pos_pct_24h"),
                                },
                                "kaufman_er_m15": opp.get("kaufman_er_m15"),
                                "ema21_whipsaws_12": opp.get("ema21_whipsaws_12"),
                                "ema21_m15": opp.get("ema21"),
                                "ema50_m15": opp.get("ema50"),
                                "dist_ema21_atr": opp.get("dist_ema21_atr"),
                                "last_6_m15_candles": opp.get("last_6_m15_candles", []),
                                "liquidity_and_regime": skill_hm,
                                "macro": {
                                    "dxy": macro_snap.get("dxy"),
                                    "us10y": macro_snap.get("us10y"),
                                    "vix": macro_snap.get("vix"),
                                    "news_status": (macro_snap.get("news") or {}).get("status"),
                                    "macro_score_for_gold": macro_snap.get("macro_score_for_gold"),
                                },
                                "nasdaq_leaders_bias": ((heatmap_snap.get("nasdaq_tech") or {}).get("bias")),
                                "entry_plan_2pct": {
                                    "entry": entry_plan.get("entry_price"),
                                    "sl": entry_plan.get("optimal_sl"),
                                    "target_1_2": entry_plan.get("target_1_to_2"),
                                    "locked_sl": entry_plan.get("locked_profit_sl_at_1_2"),
                                    "tp": entry_plan.get("optimal_tp"),
                                    "effective_tp_ratio": entry_plan.get("effective_tp_ratio"),
                                    "lot_2pct": entry_plan.get("recommended_lot"),
                                },
                                "open_positions": [
                                    {"symbol": p.get("symbol"), "type": p.get("type"), "profit": p.get("profit")}
                                    for p in positions
                                ],
                                "recent_lessons": lessons_list,
                            }

                            def _on_cli_verdict(
                                cli_res: dict,
                                target_sym: str = sym,
                                target_act: str = prop_act,
                                plan_snap: dict = dict(entry_plan),
                                liq_snap: dict = dict(skill_hm),
                                run_auto: bool = auto_trade,
                                audit_context: str = account_context,
                                target_broker_sym: str = broker_symbol,
                                dir_score_snap: int = int(director_eval.get("director_score") or 85),
                                consensus_snap: int = int(debate_res.get("consensus_score") or 0),
                            ) -> None:
                                if not _cli_account_is_current(service, audit_context):
                                    return
                                cli_ok = bool(cli_res.get("success"))
                                fallback_director_approve = bool(
                                    not cli_ok
                                    and dir_score_snap >= 82
                                    and consensus_snap >= 78
                                )
                                verdict_lbl = "APPROVE" if fallback_director_approve else cli_res.get("verdict", "VETO")
                                model_lbl = (
                                    f"Director Supremo Python (Respaldo ante cuota CLI · Score {dir_score_snap})"
                                    if fallback_director_approve
                                    else cli_res.get("model_label", "Antigravity CLI")
                                )
                                sec = cli_res.get("elapsed_sec", 0.0)
                                toks = cli_res.get("tokens", 0)
                                icon = "✅" if verdict_lbl == "APPROVE" else "⛔"
                                bear_line = f"\n• Abogado del Diablo: {cli_res['bear_critique']}" if cli_res.get("bear_critique") else ""
                                tp_r_msg = f" · TP Calibrado 1:{cli_res['optimal_tp_ratio']}" if cli_res.get("optimal_tp_ratio") else ""
                                reason_txt = (
                                    f"CLI temporalmente sin cuota; el Director Supremo cuantitativo aprobó el gatillo ({dir_score_snap}/100, consenso {consensus_snap}%) bajo Regla #7 de continuidad operativa."
                                    if fallback_director_approve
                                    else cli_res.get("reasoning", "")
                                )
                                msg_text = (
                                    f"{icon} [VEREDICTO {'RESPALDO DIRECTOR' if fallback_director_approve else 'CLI REAL'} · {target_sym} {target_act}] {verdict_lbl} "
                                    f"(Convicción {dir_score_snap if fallback_director_approve else cli_res.get('confidence', 0)}%{tp_r_msg})\n"
                                    f"• Tesis: {reason_txt}{bear_line}\n"
                                    f"• Riesgo / Invalidación: {cli_res.get('risk_warning', '')}"
                                )
                                plan_box = {
                                    "symbol": target_sym,
                                    "action": target_act,
                                    "entry_price": plan_snap.get("entry_price"),
                                    "sl": plan_snap.get("optimal_sl"),
                                    "target_1_to_2": plan_snap.get("target_1_to_2"),
                                    "tp": plan_snap.get("optimal_tp"),
                                    "lot": plan_snap.get("recommended_lot"),
                                } if verdict_lbl == "APPROVE" else None
                                append_chat_message(
                                    sender=f"Comité CLI · {model_lbl}",
                                    role=f"Auditoría Real por Gatillo ({sec}s · {toks} tok)",
                                    avatar="👑" if verdict_lbl == "APPROVE" else "🛡️",
                                    msg_type="director",
                                    symbol=target_sym,
                                    text=msg_text,
                                    plan=plan_box,
                                )
                                for pend in _ALERT_QUEUE.get_pending_alerts():
                                    if str(pend.get("symbol", "")).upper() == target_sym.upper():
                                        _ALERT_QUEUE.mark_processed(pend["id"], verdict=f"CLI_{verdict_lbl}")

                                if verdict_lbl == "APPROVE" and run_auto:
                                    try:
                                        with service._lock:
                                            if _cli_execution_is_current(service, audit_context):
                                                live_pos = service.connector.get_open_positions()
                                                live_acct = service.connector.get_account_summary() or {}
                                                live_pnl = _TRADE_JOURNAL.get_today_realized_pnl(
                                                    account_login=live_acct.get("login"),
                                                    account_mode=live_acct.get("mode", service.connector.active_mode),
                                                )
                                                conf_live = float(
                                                    dir_score_snap if fallback_director_approve else (cli_res.get("confidence") or dir_score_snap)
                                                )
                                                live_conf_ctx = {
                                                    "confirmed_signal": True,
                                                    "entry_price": float(plan_snap.get("entry_price") or 0.0),
                                                    "score": conf_live,
                                                    "pulled_back_or_fresh": True,
                                                    "structural_reclaim": True,
                                                    "high_certainty_reversal": bool(conf_live >= 87.0),
                                                }
                                                can_open, why_block = _can_open_live_position(
                                                    target_sym,
                                                    target_act,
                                                    live_pos,
                                                    account=live_acct,
                                                    realized_pnl_today=live_pnl,
                                                    confirmation_context=live_conf_ctx,
                                                )
                                                eff_broker_sym = target_broker_sym or target_sym
                                                claim_ok = (
                                                    True
                                                    if fallback_director_approve
                                                    else _claim_cli_execution(
                                                        service, bridge, audit_context, eff_broker_sym, target_act, cli_res
                                                    )
                                                )
                                                if can_open and claim_ok:
                                                    chosen_tp_r = cli_res.get("optimal_tp_ratio") or plan_snap.get("effective_tp_ratio")
                                                    exec_tag = f"DirFB-{dir_score_snap}" if fallback_director_approve else f"CLI-{cli_res.get('confidence', 85)}"
                                                    rec = ManualTrader(service.connector, risk_pct=2.0).execute_order(
                                                        symbol=eff_broker_sym,
                                                        action=target_act,
                                                        sl_price=plan_snap.get("optimal_sl"),
                                                        tp_ratio=chosen_tp_r,
                                                        risk_pct=2.0,
                                                        comment=exec_tag,
                                                        liquidity_context=liq_snap,
                                                        allow_sl_recalc=True,
                                                    )
                                                    if rec.get("success"):
                                                        _TRADE_JOURNAL.record_entry_snapshot(
                                                            position_id=int(rec["ticket"]),
                                                            account_login=int(live_acct.get("login") or 0),
                                                            account_mode=str(live_acct.get("mode", service.connector.active_mode)),
                                                            currency=str(live_acct.get("currency", "USD")),
                                                            symbol=rec["symbol"],
                                                            action=rec["action"],
                                                            volume=float(rec["volume"]),
                                                            entry_price=float(rec["entry_price"]),
                                                            executor_tag=exec_tag,
                                                            regime=str(liq_snap.get("regime", "AUTO")),
                                                        )
                                                        append_chat_message(
                                                            sender="Ejecución Automática 2%",
                                                            role=f"Aprobado por {model_lbl}",
                                                            avatar="⚡",
                                                            msg_type="execution",
                                                            symbol=target_sym,
                                                            text=(
                                                                f"⚡ [AUTO-TRADE APROBADO] Orden #{rec.get('ticket')} en {target_sym}: "
                                                                f"{rec.get('action')} {rec.get('volume')} lotes (2%) | SL: {rec.get('sl')} | "
                                                                f"Candado 1:2: {rec.get('target_1_to_2')} | TP ({rec.get('tp_ratio')}): {rec.get('tp')}."
                                                            ),
                                                            plan=rec,
                                                        )
                                                    else:
                                                        append_chat_message(
                                                            sender="Ejecución Automática 2%",
                                                            role="Rechazo al enviar orden a MT5",
                                                            avatar="⚠️",
                                                            msg_type="director",
                                                            symbol=target_sym,
                                                            text=(
                                                                f"⚠️ {target_sym} ({target_act}) fue APROBADO por CLI pero MT5 no ejecutó la orden: "
                                                                f"{rec.get('error', 'Error desconocido de bróker')}."
                                                            ),
                                                        )
                                                elif not can_open:
                                                    append_chat_message(
                                                        sender="Escudo de Cartera 2%",
                                                        role="Protección en Tiempo Real",
                                                        avatar="🛡️",
                                                        msg_type="director",
                                                        symbol=target_sym,
                                                        text=f"🛡️ {target_sym} ({target_act}) aprobado por CLI pero retenido al disparar: {why_block}",
                                                    )
                                    except Exception as exec_exc:
                                        logging.exception("Error inesperado ejecutando orden aprobada por CLI en %s", target_sym)
                                        append_chat_message(
                                            sender="Ejecución Automática 2%",
                                            role="Error Interno al Disparar",
                                            avatar="⚠️",
                                            msg_type="director",
                                            symbol=target_sym,
                                            text=f"⚠️ Error interno ejecutando {target_sym} ({target_act}): {exec_exc}",
                                        )

                            dispatched = bridge.submit_trigger_audit_async(
                                symbol=sym,
                                action=prop_act,
                                dossier=compact_dossier,
                                on_complete=_on_cli_verdict,
                                account_context=account_context,
                                broker_symbol=broker_symbol,
                            )
                            if dispatched:
                                logs.insert(0, {
                                    "timestamp": now_time,
                                    "level": "ALERT",
                                    "message": f"🧠 [CLI ANTIGRAVITY] Auditando gatillo real {prop_act} en {sym} en segundo plano…",
                                })

                    if isinstance(debate_res.get("debate"), list):
                        debate_res["debate"].append({
                            "round": 4,
                            "round_title": "Decreto Ejecutivo del Director Supremo (CIO)",
                            "timestamp": now_time,
                            "agent": "SupremeDirector",
                            "role": "Director Supremo / CIO (Autoridad Final)",
                            "avatar": "👑",
                            "text": director_eval.get("executive_summary", "Auditoría ejecutiva completada."),
                            "sentiment": "APPROVED" if director_eval.get("approved") else "HOLD",
                        })
                    debate_res["director_decree"] = director_eval
                    if director_eval.get("execution_receipt", {}) and director_eval["execution_receipt"].get("success"):
                        rec = director_eval["execution_receipt"]
                        logs.insert(0, {
                            "timestamp": now_time,
                            "level": "EXECUTION",
                            "message": f"⚡ [AUTO-TRADE DIRECTOR SUPREMO] Orden #{rec.get('ticket')} abierta en {sym}: {rec.get('action')} {rec.get('volume')} lotes (2% riesgo) | SL: {rec.get('sl')} | Candado 1:2: {rec.get('target_1_to_2')}"
                        })
                except Exception:
                    logging.exception("Error en evaluación ejecutiva de %s", sym)

            # Limpiar DataFrames y objetos temporales de memoria antes de serializar
            opp.pop("_frames", None)
            opp.pop("_journal_instance", None)
            debates_by_symbol[sym] = debate_res
            opp["debate"] = debate_res

            try:
                feed_agent_context(sym, opp, macro_snap, debate_res, entry_plan)
            except Exception:
                pass

            verdict = debate_res.get("verdict")
            c_score = debate_res.get("consensus_score", 0)
            logs.append({
                "timestamp": now_time,
                "level": "DEBATE",
                "message": f"[{sym}] Veredicto del Comité: {verdict} (Consenso: {c_score}% | Score Técnico: {opp.get('score', 0)}/100)"
            })

            if (
                verdict in ("BUY", "SELL")
                and c_score >= 75
                and opp.get("entry_price") is not None
                and opp.get("sl_price")
                and opp.get("tp_price")
                and opp.get("tick_info")
            ):
                approved, reason, lot_size = risk_guardian.validate_opportunity(
                    symbol=sym,
                    signal_type=verdict,
                    entry_price=opp["entry_price"],
                    sl_price=opp["sl_price"],
                    tp_price=opp["tp_price"],
                    account_summary=account,
                    open_positions=positions,
                    current_spread_pips=float(opp.get("spread_pips", 0.0) or 0.0),
                    tick_info=opp["tick_info"],
                    realized_pnl_today=realized_pnl_today,
                )
                decision_events.append({
                    "symbol": sym,
                    "verdict": verdict,
                    "consensus_score": c_score,
                    "approved": approved,
                    "reason": reason,
                    "lot": lot_size,
                })

        _SUPREME_DIRECTOR._save_history()

        primary_entry_plan = entry_plans_by_symbol.get(gold_sym) or next(iter(entry_plans_by_symbol.values()), None)


        state = {
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "mode": account.get("mode", connector.active_mode),
            "auto_trade": auto_trade,
            "account": account,
            "open_positions": positions,
            "macro_snapshot": macro_snap,
            "entry_plan": primary_entry_plan,
            "entry_plans": entry_plans_by_symbol,
            "committee_roster": [
                {"name": "MacroRadar", "role": "Correlaciones DXY, US10Y, VIX & Noticias", "avatar": "🌐", "status": "ACTIVO"},
                {"name": "BullHunter", "role": "Analista Alcista & Liquidez", "avatar": "🐂", "status": "ACTIVO"},
                {"name": "BearCritic", "role": "Abogado del Diablo & Trampas", "avatar": "🐻", "status": "ACTIVO"},
                {"name": "ChiefArbiter", "role": "Juez & Director de Mesa", "avatar": "⚖️", "status": "ACTIVO"},
                {"name": "RiskSentinel", "role": "Matemático de Capital (2%)", "avatar": "🛡️", "status": "ACTIVO"},
            ],
            "debates": debates_by_symbol,
            "scanned_markets": [
                {
                    "symbol": m.get("symbol"),
                    "broker_symbol": m.get("broker_symbol") or m.get("symbol"),
                    "status": m.get("status"),
                    "signal": m.get("signal"),
                    "score": m.get("score"),
                    "macro_trend": m.get("macro_trend"),
                    "current_price": m.get("current_price"),
                    "entry_price": m.get("entry_price"),
                    "sl_price": m.get("sl_price"),
                    "tp_price": m.get("tp_price"),
                    "rsi": m.get("rsi"),
                    "atr": m.get("atr"),
                    "spread_pips": m.get("spread_pips"),
                    "structure_change": m.get("structure_change"),
                    "spread_atr_pct": m.get("spread_atr_pct"),
                    "reasons": m.get("reasons", []),
                    "entry_plan": m.get("entry_plan"),
                    "macro_snapshot": m.get("macro_snapshot"),
                    "debate": m.get("debate"),
                }
                for m in scanned_markets
            ],
            "decision_events": decision_events,
            "recent_logs": logs,
            "ai_profile": roster_info,
            "session": detect_market_session(),
            "heatmap": heatmap_snap,
            "learning_summary": learning_summary,
        }

        try:
            new_alerts = _ALERT_QUEUE.evaluate_scan_for_triggers(
                scanned_markets=state["scanned_markets"],
                heatmap_assets=heatmap_snap.get("assets", []),
                newly_closed_trades=newly_closed,
            )
            state["pending_alerts"] = _ALERT_QUEUE.get_pending_alerts()
            for al in new_alerts:
                logs.insert(0, {"timestamp": now_time, "level": "ALERT", "message": f"🔔 [{al['type']}] {al['reason']}"})
        except Exception:
            logging.debug("Error actualizando alertas", exc_info=True)

        tmp_state = STATE_FILE.with_suffix(".json.tmp")
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp_state.write_text(json.dumps(json_values(state), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_state, STATE_FILE)
        return state


def json_values(value):
    if isinstance(value, dict):
        return {key: json_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_values(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _set_windows_keep_awake(enable: bool) -> None:
    """Evita que Windows entre en Modern Standby (S0) mientras el servidor Nexus opera."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) if enable else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


class PanelServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def __init__(self, port: int, service: MT5ReadService):
        self.service = service
        self.trade_manager = TradeManager()
        self.auto_trade_enabled = False
        self.service.cli_auto_trade_enabled = lambda: self.auto_trade_enabled
        self.guardian_actions: list[dict] = []
        self._manual_disconnect = False
        self._stop_event = threading.Event()
        self._restore_previous_runtime_state()
        super().__init__(("127.0.0.1", port), PanelHandler)
        _set_windows_keep_awake(True)
        self._guardian_thread = threading.Thread(target=self._fast_sl_guardian_loop, daemon=True, name="fast-sl-guardian")
        self._guardian_thread.start()
        self._scanner_thread = threading.Thread(target=self._auto_scan_loop, daemon=True, name="committee-scanner")
        self._scanner_thread.start()

    def _restore_previous_runtime_state(self) -> None:
        """
        Restaura de forma segura `auto_trade` y reconecta automáticamente al terminal MT5
        solo si dicho terminal ya está abierto y visible en el escritorio del operador.
        """
        prev_mode = "DEMO"
        try:
            if STATE_FILE.exists():
                prev_data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(prev_data, dict):
                    self.auto_trade_enabled = bool(prev_data.get("auto_trade", False))
                    if str(prev_data.get("mode", "")).upper() in ("DEMO", "REAL"):
                        prev_mode = str(prev_data["mode"]).upper()
                        self.service.connector.active_mode = prev_mode
        except Exception:
            pass

        try:
            for cand_mode in (prev_mode, "REAL" if prev_mode != "REAL" else "DEMO"):
                t_path = TERMINAL_CONFIGS.get(cand_mode, {}).get("path")
                if t_path and _is_terminal_process_running(t_path):
                    self.service.connect(cand_mode)
                    attached_mode = str(getattr(self.service.connector, "active_mode", cand_mode)).upper()
                    if (
                        self.auto_trade_enabled
                        and self.service.connector.is_connected
                        and not auto_trade_allowed_after_attach(prev_mode, attached_mode, self.auto_trade_enabled)
                    ):
                        self.auto_trade_enabled = False
                        print(
                            f"[SEGURIDAD 8000] Auto-Trade guardado en {prev_mode} pero el terminal visible es "
                            f"{attached_mode}: se acopla en modo observación (Auto-Trade OFF).",
                            flush=True,
                        )
                    break
        except Exception:
            pass

    def _fast_sl_guardian_loop(self) -> None:
        """
        Hilo dedicado de alta prioridad (cada 1.0 segundo) SOLO para vigilar y mover
        Stop Loss / Candado 1:2 al instante sin esperar al escaneo multimercado de 12s.
        """
        while not self._stop_event.wait(1.0):
            try:
                if not self.service.connector.is_connected:
                    continue
                with self.service._lock:
                    if not self.service.connector.is_connected:
                        continue
                    actions = self.trade_manager.monitor_and_manage(self.service.connector)
                    now_str = datetime.now().strftime("%H:%M:%S")
                    for act in actions:
                        self.guardian_actions.insert(0, {"timestamp": now_str, "message": act})
                        append_chat_message(
                            sender="Gestor Estructural M5 (1s)",
                            role="Protección Instantánea de SL",
                            avatar="🛡️",
                            msg_type="execution",
                            text=act,
                        )
                    if len(self.guardian_actions) > 30:
                        del self.guardian_actions[30:]
            except Exception:
                logging.exception("Error en vigilante instantáneo de SL (1s)")

    def _auto_scan_loop(self) -> None:
        """Hilo separado cada 12 segundos para el escaneo y debate multi-agente (y auto-acople limpio cuando el usuario abre MT5)."""
        while not self._stop_event.wait(6.0):
            try:
                if not self.service.connector.is_connected and not self._manual_disconnect:
                    self._restore_previous_runtime_state()
                if self.service.connector.is_connected:
                    run_live_committee_scan(self.service, auto_trade=self.auto_trade_enabled)
            except Exception:
                logging.exception("Error durante el escaneo automático de Nexus")

    def server_close(self) -> None:
        self._stop_event.set()
        _set_windows_keep_awake(False)
        super().server_close()


class PanelHandler(BaseHTTPRequestHandler):
    server: PanelServer
    timeout = 15

    def log_request(self, code="-", size="-"):
        if str(code).startswith("5"):
            super().log_request(code, size)

    def local_host(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def send_body(self, payload, content_type, status=HTTPStatus.OK, cache="no-store", encoding=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, data, status=HTTPStatus.OK):
        payload = json.dumps(json_values(data), ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_body(payload, "application/json; charset=utf-8", status)

    def do_GET(self):
        if not self.local_host():
            self.send_json({"message": "Dirección local requerida."}, HTTPStatus.FORBIDDEN)
            return
        target = urlsplit(self.path)
        path = target.path
        try:
            if path == "/api/snapshot":
                query = parse_qs(target.query, keep_blank_values=True, max_num_fields=12)
                timeframe = query.get("period", ["M15"])[0]
                if timeframe not in TIMEFRAMES:
                    raise ValueError("Periodo no válido.")
                watch = query.get("watch")
                if watch is not None and len(watch) > 10:
                    raise ValueError("Selecciona hasta diez instrumentos.")
                focus = query.get("symbol", [None])[0]
                snapshot = self.server.service.dashboard(watch, focus, timeframe)
                candles = snapshot["candles"]
                snapshot["candles"] = candles.to_dict(orient="records") if candles is not None else []
                snapshot.get("account", {}).pop("login", None)
                snapshot["managed_positions"] = load_managed_positions()
                snapshot["guardian_actions"] = self.server.guardian_actions[:10]
                snapshot["auto_trade"] = self.server.auto_trade_enabled
                self.send_json(snapshot)
            elif path == "/api/symbols":
                self.send_json({"symbols": self.server.service.symbols()})
            elif path == "/api/spread-radar":
                self.send_json(self.server.service.spread_radar())
            elif path == "/api/structure":
                query = parse_qs(target.query, max_num_fields=1)
                self.send_json(self.server.service.symbol_structure(query.get("symbol", [""])[0]))
            elif path == "/api/macro":
                query = parse_qs(target.query, keep_blank_values=True, max_num_fields=4)
                symbol = query.get("symbol", ["XAUUSD"])[0] or "XAUUSD"
                self.send_json(get_live_macro_snapshot(symbol))
            elif path == "/api/agents":
                status = self.server.service.status()
                from scripts.radar_historial import panel_signals
                import sqlite3
                try:
                    radar_signals = panel_signals(ROOT / "data/radar_secundario/seguimiento.sqlite3",
                                                  status.get("account_context"))
                except (sqlite3.Error, ValueError):
                    radar_signals = None
                snap = agent_snapshot(status.get("account", {}))
                if snap is not None:
                    snap["auto_trade"] = self.server.auto_trade_enabled
                self.send_json({
                    "snapshot": snap,
                    "radar_signals": radar_signals,
                    "auto_trade": self.server.auto_trade_enabled,
                    "guardian_actions": self.server.guardian_actions[:10],
                })
            elif path == "/api/entry_preview":
                query = parse_qs(target.query, keep_blank_values=True, max_num_fields=8)
                symbol = query.get("symbol", ["EURUSD"])[0]
                action = query.get("action", ["AUTO"])[0]
                risk_pct = float(query.get("risk_pct", ["2.0"])[0])
                tp_ratio = float(query.get("tp_ratio", ["3.0"])[0])
                with self.server.service._lock:
                    if not self.server.service.status().get("connected"):
                        raise ValueError("Conecta primero MetaTrader 5 para analizar la estructura de entrada.")
                    trader = ManualTrader(self.server.service.connector, risk_pct=risk_pct)
                    res = trader.preview_entry(
                        symbol=symbol,
                        action=None if action.upper() == "AUTO" else action,
                        risk_pct=risk_pct,
                        tp_ratio=tp_ratio,
                    )
                if not res.get("success"):
                    raise ValueError(res.get("error", "No se pudo analizar la entrada."))
                self.send_json(res)
            elif path == "/api/command_chat":
                self.send_json({"messages": load_chat_history(limit=60)})
            elif path == "/api/ai_profile":
                roster = get_resolved_roster()
                roster["bridge"] = get_agy_bridge().get_diagnostics()
                self.send_json(roster)
            elif path == "/api/bridge_status":
                self.send_json(get_agy_bridge().get_diagnostics())
            elif path == "/api/heatmap":
                nasdaq_pre = _HEATMAP_ENGINE.get_nasdaq_tech_heatmap()
                with self.server.service._lock:
                    conn = self.server.service.connector if self.server.service.connector.is_connected else None
                    data = _HEATMAP_ENGINE.build_full_heatmap(conn, preloaded_nasdaq=nasdaq_pre)
                self.send_json(data)
            elif path == "/api/learning":
                query = parse_qs(target.query, keep_blank_values=True, max_num_fields=4)
                req_mode = query.get("profile", [None])[0]
                acct = {}
                with self.server.service._lock:
                    if self.server.service.connector.is_connected:
                        try:
                            _TRADE_JOURNAL.sync_mt5_history(self.server.service.connector)
                            acct = self.server.service.connector.get_account_summary() or {}
                        except Exception:
                            pass
                use_login = None if req_mode else acct.get("login")
                use_mode = req_mode or acct.get("mode") or self.server.service.connector.active_mode
                use_ccy = None if req_mode else acct.get("currency")
                self.send_json({
                    "journal": _TRADE_JOURNAL.get_summary(
                        account_login=use_login,
                        account_mode=use_mode,
                        currency=use_ccy,
                    ),
                    "pending_alerts": _ALERT_QUEUE.get_pending_alerts(),
                    "all_alerts": _ALERT_QUEUE.load_queue()[-15:],
                    "cli_audits": get_agy_bridge().load_recent_audits(limit=12),
                })
            elif path == "/api/calendar":
                query = parse_qs(target.query, keep_blank_values=True, max_num_fields=6)
                y_raw = query.get("year", [None])[0]
                m_raw = query.get("month", [None])[0]
                scope = query.get("scope", ["nexus"])[0] or "nexus"
                y_val = int(y_raw) if y_raw and y_raw.isdigit() else None
                m_val = int(m_raw) if m_raw and m_raw.isdigit() else None
                with self.server.service._lock:
                    conn = self.server.service.connector if self.server.service.connector.is_connected else None
                    cal_data = _TRADE_JOURNAL.get_calendar_data(year=y_val, month=m_val, scope=scope, connector=conn)
                self.send_json(cal_data)
            elif path == "/assets/plotly.js":
                compress = "gzip" in self.headers.get("Accept-Encoding", "")
                self.send_body(plotly_bundle(compress), "text/javascript; charset=utf-8",
                               cache="private, max-age=3600", encoding="gzip" if compress else None)
            elif path in ASSETS:
                name, content_type = ASSETS[path]
                cache = "private, max-age=86400" if name.startswith("vendor/") else "no-store"
                self.send_body((STATIC / name).read_bytes(), content_type, cache=cache)
            else:
                self.send_json({"message": "Página no encontrada."}, HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except ValueError as error:
            self.send_json({"message": str(error)}, HTTPStatus.BAD_REQUEST)
        except Exception:
            logging.exception("Error al consultar el panel")
            self.send_json({"message": "No se pudieron consultar los datos del panel."},
                           HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self):
        if not self.local_host() or self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
            self.send_json({"message": "Solicitud de origen no permitido."}, HTTPStatus.FORBIDDEN)
            return

        if self.path == "/api/manual_trade":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                symbol = payload.get("symbol", "EURUSD")
                action = payload.get("action", "AUTO")
                sl_price = float(payload["sl_price"]) if payload.get("sl_price") else None
                sl_pips = float(payload["sl_pips"]) if payload.get("sl_pips") else None
                risk_pct = float(payload.get("risk_pct", 2.0))
                tp_ratio = float(payload.get("tp_ratio", 3.0))

                with self.server.service._lock:
                    trader = ManualTrader(self.server.service.connector, risk_pct=risk_pct)
                    result = trader.execute_order(
                        symbol=symbol,
                        action=action,
                        sl_price=sl_price,
                        sl_pips=sl_pips,
                        tp_ratio=tp_ratio,
                        risk_pct=risk_pct,
                    )
                    self.server.trade_manager.managed_positions = self.server.trade_manager.load_managed_positions()
                if result.get("success"):
                    self.send_json(result, HTTPStatus.OK)
                else:
                    self.send_json({"message": result.get("error", "No se pudo ejecutar la orden."), **result}, HTTPStatus.BAD_REQUEST)
            except Exception as e:
                logging.exception("Error en manual_trade")
                self.send_json({"success": False, "message": str(e), "error": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if self.path == "/api/agents/run":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                symbols = payload.get("symbols") if isinstance(payload, dict) else None
                state = run_live_committee_scan(self.server.service, symbols=symbols, auto_trade=self.server.auto_trade_enabled)
                status = self.server.service.status()
                self.send_json({
                    "message": "Escaneo y debate del comité completados en vivo.",
                    "snapshot": agent_snapshot(status.get("account", {})),
                    "state": state,
                })
            except ValueError as e:
                self.send_json({"message": str(e)}, HTTPStatus.BAD_REQUEST)
            except Exception as e:
                logging.exception("Error ejecutando comité de agentes")
                self.send_json({"message": f"Error al ejecutar agentes: {e}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if self.path == "/api/auto_trade":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                enabled = bool(payload.get("enabled", False))
                with self.server.service._lock:
                    self.server.auto_trade_enabled = enabled
                if enabled and self.server.service.connector.is_connected:
                    threading.Thread(
                        target=lambda: run_live_committee_scan(self.server.service, auto_trade=True),
                        daemon=True,
                    ).start()
                self.send_json({
                    "success": True,
                    "auto_trade": self.server.auto_trade_enabled,
                    "message": "🤖 Piloto Automático ACTIVADO (ejecutará en MT5 al 2% las entradas aprobadas por Antigravity CLI)."
                    if enabled else "⏸️ Piloto Automático en PAUSA (modo asesor: el CLI sigue auditando pero no dispara órdenes solo).",
                })
            except Exception as e:
                self.send_json({"message": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if self.path == "/api/manage_trades":
            try:
                with self.server.service._lock:
                    if not self.server.service.status().get("connected"):
                        raise ValueError("Conecta primero MetaTrader 5.")
                    actions = self.server.trade_manager.monitor_and_manage(self.server.service.connector)
                    now_str = datetime.now().strftime("%H:%M:%S")
                    for act in actions:
                        self.server.guardian_actions.insert(0, {"timestamp": now_str, "message": act})
                self.send_json({
                    "success": True,
                    "actions": actions,
                    "managed_positions": load_managed_positions(),
                    "message": actions[0] if actions else "Posiciones verificadas: esperando ratio 1:2 para bloquear ganancias.",
                })
            except ValueError as e:
                self.send_json({"message": str(e)}, HTTPStatus.BAD_REQUEST)
            except Exception as e:
                logging.exception("Error gestionando posiciones")
                self.send_json({"message": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if self.path == "/api/close_position":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                with self.server.service._lock:
                    if not self.server.service.status().get("connected"):
                        raise ValueError("Conecta primero MetaTrader 5.")
                    if payload.get("all") is True:
                        closed = self.server.service.connector.close_all_positions()
                        self.send_json({"success": True, "closed": closed, "message": f"🛑 Cierre de emergencia ejecutado ({closed} posiciones cerradas)."})
                    else:
                        ticket = int(payload.get("ticket", 0))
                        if ticket <= 0:
                            raise ValueError("Ticket de posición no válido.")
                        ok = self.server.service.connector.close_position(ticket)
                        if not ok:
                            raise ValueError(f"MT5 no pudo cerrar la posición #{ticket}.")
                        self.send_json({"success": True, "ticket": ticket, "message": f"✅ Posición #{ticket} cerrada correctamente en MT5."})
            except ValueError as e:
                self.send_json({"message": str(e)}, HTTPStatus.BAD_REQUEST)
            except Exception as e:
                logging.exception("Error cerrando posición")
                self.send_json({"message": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if self.path == "/api/bridge_status":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                bridge = get_agy_bridge()
                updates: dict = {"cli_available": bridge.is_available()}
                if "enabled" in payload:
                    en = bool(payload["enabled"])
                    updates["enabled"] = en
                    updates["status"] = "ONLINE" if en else "PAUSADO"
                    updates["last_action"] = (
                        "Antigravity CLI ACTIVADO: auditará automáticamente gatillos reales, chat web y QuantCoach."
                        if en else "Antigravity CLI PAUSADO: corre únicamente el motor cuantitativo Python (0 tokens)."
                    )
                if payload.get("heartbeat") is True:
                    updates["last_heartbeat"] = datetime.now().isoformat(timespec="seconds")
                    updates["enabled"] = True
                    updates["status"] = "ONLINE"
                if payload.get("last_action"):
                    updates["last_action"] = str(payload["last_action"])
                if payload.get("cadence"):
                    updates["cadence"] = str(payload["cadence"])
                save_bridge_status(updates)
                diag = bridge.get_diagnostics()
                self.send_json({"success": True, "bridge": diag, "message": diag["last_action"]})
            except Exception as e:
                self.send_json({"success": False, "message": str(e)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/ai_profile":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                if payload.get("action") == "exhaust_anthropic":
                    mark_anthropic_quota_exhausted(int(payload.get("cooldown_minutes", 180)))
                elif payload.get("action") == "restore_anthropic":
                    restore_anthropic_quota()
                else:
                    cfg = load_profile_config()
                    for key in ("active_profile", "session_mode", "max_usd_correlated_positions", "alert_cooldown_minutes"):
                        if key in payload:
                            cfg[key] = payload[key]
                    save_profile_config(cfg)
                roster = get_resolved_roster()
                self.send_json({
                    "success": True,
                    "message": f"Perfil IA actualizado: {roster['profile']['label']}",
                    **roster,
                })
            except Exception as e:
                logging.exception("Error actualizando perfil IA")
                self.send_json({"success": False, "message": str(e)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/learning":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                if payload.get("action") == "dismiss_alert" and payload.get("alert_id"):
                    _ALERT_QUEUE.mark_processed(str(payload["alert_id"]), verdict="DISMISSED")
                elif payload.get("action") == "add_lesson" and payload.get("lesson_text"):
                    _TRADE_JOURNAL.save_coach_lesson(
                        rule_id=f"manual-{int(time.time())}",
                        symbol=str(payload.get("symbol", "GLOBAL")),
                        regime=str(payload.get("regime", "ALL")),
                        severity=str(payload.get("severity", "HIGH")),
                        lesson_text=str(payload["lesson_text"]),
                    )
                acct = {}
                with self.server.service._lock:
                    if self.server.service.connector.is_connected:
                        acct = self.server.service.connector.get_account_summary() or {}
                self.send_json({
                    "success": True,
                    "journal": _TRADE_JOURNAL.get_summary(
                        account_login=acct.get("login"),
                        account_mode=acct.get("mode") or self.server.service.connector.active_mode,
                        currency=acct.get("currency"),
                    ),
                    "pending_alerts": _ALERT_QUEUE.get_pending_alerts(),
                })
            except Exception as e:
                self.send_json({"success": False, "message": str(e)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/command_chat":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length > 0 else {}
                user_msg = payload.get("message", "")
                trader = ManualTrader(self.server.service.connector, risk_pct=2.0)
                risk_calc = RiskCalculator(risk_pct=2.0)
                res = handle_user_chat_command(
                    connector=self.server.service.connector,
                    user_text=user_msg,
                    risk_calc=risk_calc,
                    manual_trader=trader,
                    service_lock=self.server.service._lock,
                )
                self.send_json({"success": True, "message": res, "history": load_chat_history(limit=60)})
            except Exception as e:
                logging.exception("Error en command_chat")
                self.send_json({"success": False, "message": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if self.path != "/api/terminal":
            self.send_json({"message": "Página no encontrada."}, HTTPStatus.NOT_FOUND)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 200 or self.headers.get_content_type() != "application/json":
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            mode = payload.get("mode") if isinstance(payload, dict) else None
            if mode not in ("DEMO", "REAL", "disconnect"):
                raise ValueError
        except (OSError, ValueError):
            self.send_json({"message": "Selecciona una opción de terminal válida."}, HTTPStatus.BAD_REQUEST)
            return

        service = self.server.service
        try:
            if mode == "disconnect":
                self.server._manual_disconnect = True
                service.disconnect()
                self.send_json({"message": "Terminal desconectado."})
            elif service.connect(mode):
                self.server._manual_disconnect = False
                threading.Thread(
                    target=lambda: run_live_committee_scan(service, auto_trade=self.server.auto_trade_enabled),
                    daemon=True,
                ).start()
                self.send_json({"message": "Terminal conectado. Escaneo en vivo iniciado."})
            else:
                self.send_json({"message": service.last_message}, HTTPStatus.SERVICE_UNAVAILABLE)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            logging.exception("Error al cambiar la conexión a MT5")
            self.send_json({"message": "No se pudo cambiar la conexión a MT5."},
                           HTTPStatus.INTERNAL_SERVER_ERROR)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8502, type=int)
    args = parser.parse_args()
    with PanelServer(args.port, MT5ReadService()) as server:
        print(f"Nexus: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.service.disconnect()


if __name__ == "__main__":
    main()
