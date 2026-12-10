"""
Orquestador Central de Alta Frecuencia: Nexus HFT Turbo (`NexusHFTEngine`).
Coordina:
- Lazo ultrarrápido de 200ms (5 Hz) para muestreo de ticks y gestión SL/Candado 1:2.
- Escáner continuo de microestructura (1.5s) con Order Flow + Mapa Precio A -> Precio B.
- Comité Neuronal HFT de 5 nodos + Ejecución Determinista <= 2.0% en USD (DEMO) y USC (REAL).
- Sincronización asíncrona con DuckDB (`TradeJournal`) y `QuantCoach` (`AgyCLIBridge`).
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import MetaTrader5 as mt5
import ta

from src.agents.risk_guardian import (
    RiskGuardian,
    gold_or_duplicate_symbol_veto,
    non_gold_capacity_veto,
    usd_correlation_veto,
    usd_exposure_direction,
)
from src.core.agy_bridge import get_agy_bridge
from src.core.ai_profiles import get_resolved_roster, load_bridge_status, load_profile_config
from src.core.market_clock import quote_freshness
from src.core.market_heatmap import detect_market_session
from src.core.mt5_connector import (
    MAGIC_NUMBER_HFT,
    MT5Connector,
    TERMINAL_CONFIGS,
    auto_trade_allowed_after_attach,
    _is_terminal_process_running,
)
from src.core.risk_calculator import RiskCalculator
from src.hft.fast_trade_manager import HFTTradeManager
from src.hft.gold_isolation import HFTGoldJournal, append_hft_chat_message
from src.hft.hft_committee import HFTCommittee
from src.hft.microstructure_engine import (
    HFTEntryArchitect,
    MicroLiquidityMapper,
    TickOrderFlowAnalyzer,
    is_gold_symbol,
)

try:
    from src.core.macro_news_engine import MacroNewsEngine
except Exception:
    MacroNewsEngine = None

ROOT = Path(__file__).resolve().parents[2]
HFT_STATE_FILE = ROOT / "data" / "hft_live_state.json"
MAIN_STATE_FILE = ROOT / "data" / "live_state.json"
DEFAULT_HFT_SYMBOLS = ["XAUUSD"]
GOLD_ONLY_ERROR = "🥇 Modo Exclusivo ORO (XAUUSD): Este bot HFT opera única y exclusivamente Oro (XAUUSD)."


def _ny_datetime(now_utc: Optional[datetime] = None) -> datetime:
    dt_utc = now_utc or datetime.now(timezone.utc)
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    else:
        dt_utc = dt_utc.astimezone(timezone.utc)
    y = dt_utc.year
    mar1 = datetime(y, 3, 1, tzinfo=timezone.utc)
    dst_start = datetime(y, 3, 8 + ((6 - mar1.weekday()) % 7), 7, 0, tzinfo=timezone.utc)
    nov1 = datetime(y, 11, 1, tzinfo=timezone.utc)
    dst_end = datetime(y, 11, 1 + ((6 - nov1.weekday()) % 7), 6, 0, tzinfo=timezone.utc)
    offset_hours = -4 if dst_start <= dt_utc < dst_end else -5
    return dt_utc + timedelta(hours=offset_hours)


def _is_daily_rollover_blackout(symbol: str, now_utc: Optional[datetime] = None) -> Tuple[bool, str]:
    sym_u = (symbol or "").upper()
    if any(c in sym_u for c in ("BTC", "ETH", "SOL", "XRP")):
        return False, ""
    ny_now = _ny_datetime(now_utc)
    ny_mins = ny_now.hour * 60 + ny_now.minute
    if 995 <= ny_mins <= 1085:
        return (
            True,
            f"Escudo Anti-Rollover NY activo ({ny_now.strftime('%H:%M')} NY) para {symbol}.",
        )
    return False, ""


def _json_clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _json_clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_clean(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class NexusHFTEngine:
    def __init__(
        self,
        connector: Optional[MT5Connector] = None,
        symbols: Optional[List[str]] = None,
        risk_pct: float = 2.0,
        auto_trade: bool = False,
        state_file: Path = HFT_STATE_FILE,
        gold_only: bool = True,
        journal_db_path: Optional[Path] = None,
        strategy_version: str = "v1",
    ):
        self._lock = threading.RLock()
        self.connector = connector or MT5Connector(active_mode="DEMO")
        self.gold_only = bool(gold_only)
        raw_syms = list(symbols or DEFAULT_HFT_SYMBOLS)
        if self.gold_only:
            gold_syms = [s for s in raw_syms if is_gold_symbol(s)]
            self.symbols = gold_syms or ["XAUUSD"]
        else:
            self.symbols = raw_syms
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        self.auto_trade = bool(auto_trade)
        sv_init = str(strategy_version).lower()
        self.strategy_version: str = sv_init if sv_init in ("v1", "v2", "v3") else "v1"
        self.state_file = Path(state_file)

        self.risk_calculator = RiskCalculator(risk_pct=self.risk_pct, min_rr_ratio=2.0)
        self.flow_analyzer = TickOrderFlowAnalyzer()
        self.liquidity_mapper = MicroLiquidityMapper()
        self.entry_architect = HFTEntryArchitect(risk_pct=self.risk_pct, strategy_version=self.strategy_version)
        self.committee = HFTCommittee(risk_pct=self.risk_pct, min_approve_score=80)
        self.trade_manager = HFTTradeManager(magic_filter=MAGIC_NUMBER_HFT)
        self.trade_journal = (
            HFTGoldJournal(db_path=journal_db_path) if journal_db_path is not None else HFTGoldJournal()
        )
        self._cached_realized_pnl_today: float = 0.0
        self._cached_learning_summary: Dict[str, Any] = {}
        self._journal_cache_key: Optional[Tuple[int, str]] = None

        self.focus_symbol: str = self.symbols[0]
        self.gold_macro: Dict[str, Any] = self._load_cached_gold_macro()
        self.last_flow_by_symbol: Dict[str, Dict[str, Any]] = {}
        self.last_assets: List[Dict[str, Any]] = []
        self.last_debates: Dict[str, Any] = {}
        self.recent_events: List[Dict[str, Any]] = []
        self.guardian_actions: List[Dict[str, Any]] = []
        self._entry_cooldowns: Dict[Tuple[int, str, str], float] = {}
        self._last_exit_by_login: Dict[int, Dict[str, Any]] = {}
        self._last_exec_m5_ts_by_login: Dict[int, int] = {}
        self._last_exec_m1_ts_by_login: Dict[int, int] = {}
        self._prev_open_tickets_by_login: Dict[int, set[int]] = {}

        self.fast_cycles: int = 0
        self.scan_cycles: int = 0
        self.last_scan_ms: float = 0.0
        self.last_pulse_ms: float = 0.0
        self.last_error: str = ""

        self._stop_event = threading.Event()
        self._threads: List[threading.Thread] = []
        self._manual_disconnect: bool = False
        self._last_auto_attach_mono: float = 0.0

    @staticmethod
    def _load_cached_gold_macro() -> Dict[str, Any]:
        try:
            if MAIN_STATE_FILE.exists():
                data = json.loads(MAIN_STATE_FILE.read_text(encoding="utf-8"))
                snap = data.get("macro_snapshot") if isinstance(data, dict) else None
                if isinstance(snap, dict):
                    return snap
        except Exception:
            pass
        return {}

    def set_risk_pct(self, risk_pct: float) -> float:
        with self._lock:
            self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
            self.risk_calculator.risk_pct = self.risk_pct
            self.entry_architect.risk_pct = self.risk_pct
            self.committee.risk_pct = self.risk_pct
            return self.risk_pct

    def set_strategy_version(self, version: str) -> Dict[str, Any]:
        with self._lock:
            sv = str(version).lower()
            self.strategy_version = sv if sv in ("v1", "v2", "v3") else "v1"
            self.entry_architect.strategy_version = self.strategy_version
            lbl_map = {
                "v1": "v1 (Original Base Viernes · 5 Hz)",
                "v2": "v2 (Oro Optimizado: H4 + Space-to-Mean + Recarga · 5 Hz)",
                "v3": "v3 (Apex Quantum · 20 Hz Ultra-Frecuencia M1 + VWAP Z-Score)",
            }
            self._push_event("SYSTEM", f"Motor de entrada HFT cambiado a {lbl_map[self.strategy_version]}.")
            self._persist_state_locked()
            return {"strategy_version": self.strategy_version}

    def set_auto_trade(self, enabled: bool, risk_pct: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            self.auto_trade = bool(enabled)
            if risk_pct is not None:
                self.set_risk_pct(risk_pct)
            self._persist_state_locked()
            return {"auto_trade": self.auto_trade, "risk_pct": self.risk_pct}

    def _refresh_journal_cache_locked(self, acct: Dict[str, Any], *, sync_history: bool = False) -> List[Dict[str, Any]]:
        login = int(acct.get("login") or 0)
        acct_mode = str(acct.get("mode", self.connector.active_mode))
        acct_ccy = str(acct.get("currency", "USD"))
        newly_closed: List[Dict[str, Any]] = []
        if sync_history and self.connector.is_connected:
            try:
                newly_closed = self.trade_journal.sync_mt5_history(self.connector)
            except Exception:
                newly_closed = []
        try:
            self._cached_realized_pnl_today = self.trade_journal.get_today_realized_pnl(
                account_login=login,
                account_mode=acct_mode,
            )
            self._cached_learning_summary = self.trade_journal.get_summary(
                account_login=login,
                account_mode=acct_mode,
                currency=acct_ccy,
            )
        except Exception:
            self._cached_realized_pnl_today = 0.0
            self._cached_learning_summary = {}
        self._journal_cache_key = (login, acct_mode)
        return newly_closed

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
            self._refresh_journal_cache_locked(acct, sync_history=False)
            self._push_event("SYSTEM", f"Conectado a MT5 {target}. Motor HFT listo.")
            return True

    def disconnect(self) -> None:
        with self._lock:
            self._manual_disconnect = True
            self.connector.disconnect()
            self._push_event("SYSTEM", "Terminal MT5 desconectado.")

    def status(self) -> Dict[str, Any]:
        with self._lock:
            connected = bool(self.connector.is_connected)
            account = self.connector.get_account_summary() if connected else {}
            if connected and not account:
                connected = False
            return {
                "connected": connected,
                "mode": account.get("mode", self.connector.active_mode),
                "auto_trade": self.auto_trade,
                "risk_pct": self.risk_pct,
                "account": account,
                "fast_cycles": self.fast_cycles,
                "scan_cycles": self.scan_cycles,
                "last_pulse_ms": self.last_pulse_ms,
                "last_scan_ms": self.last_scan_ms,
                "last_error": self.last_error or getattr(self.connector, "last_error_message", ""),
            }

    def _push_event(self, level: str, message: str, symbol: str = "") -> None:
        self.recent_events.insert(0, {
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "symbol": symbol,
            "message": message,
        })
        if len(self.recent_events) > 60:
            del self.recent_events[60:]

    def _resolve_watchlist(self) -> List[Tuple[str, str]]:
        resolved: List[Tuple[str, str]] = []
        for sym in self.symbols:
            b_sym = self.risk_calculator.resolve_symbol(sym) or sym
            resolved.append((sym, b_sym))
        return resolved

    def _can_auto_fire(
        self,
        canon_sym: str,
        broker_sym: str,
        action: str,
        account: Dict[str, Any],
        open_positions: List[Dict[str, Any]],
        realized_pnl_today: float,
        *,
        confirmation_context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        ro_blk, ro_msg = _is_daily_rollover_blackout(broker_sym)
        if ro_blk:
            return False, ro_msg

        # Escudo Pre-Impacto y Choque Inicial FOMC/CPI (-2m a +15m): evita entrar en la trampa de spread de las 3:00/3:30 PM
        high_evs = ((self.gold_macro or {}).get("news") or {}).get("high_impact_events") or []
        for ev in high_evs:
            if not isinstance(ev, dict):
                continue
            try:
                m_ev = float(ev.get("minutes_to_event"))
            except (TypeError, ValueError):
                continue
            if -2.0 <= m_ev <= 15.0:
                ev_t = str(ev.get("title") or "Evento Macro USD")
                return (
                    False,
                    f"Escudo Evento Macro ({ev_t}, {m_ev:+.1f}m): HFT congelado en ventana crítica (-15m a +2m); delegando caza post-noticia a 8030.",
                )

        login = int(account.get("login") or 0)
        key = (login, RiskGuardian._clean_base_symbol(canon_sym), action.upper())
        now_mono = time.monotonic()
        until = self._entry_cooldowns.get(key, 0.0)
        if now_mono < until:
            rem = int(max(1, until - now_mono))
            return False, f"Seguro anti-duplicado HFT activo para {canon_sym} {action} ({rem}s restantes)."

        if login:
            cd_ok, cd_msg = self.trade_journal.check_symbol_cooldown(
                symbol=broker_sym,
                action=action,
                account_login=login,
                account_mode=str(account.get("mode", self.connector.active_mode)),
                confirmation_context=confirmation_context,
            )
            if not cd_ok:
                return False, cd_msg

        clean_target = RiskGuardian._clean_base_symbol(broker_sym)
        cap_msg = non_gold_capacity_veto(clean_target, open_positions, 4)
        if cap_msg:
            return False, cap_msg

        is_real_acct = (
            str(account.get("mode", "")).upper() == "REAL"
            or str(account.get("currency", "")).upper() == "USC"
        )
        dup_msg = gold_or_duplicate_symbol_veto(
            clean_target,
            action,
            open_positions,
            caller_magic=MAGIC_NUMBER_HFT,
            require_risk_free=is_real_acct,
        )
        if dup_msg:
            return False, dup_msg

        corr_msg = usd_correlation_veto(clean_target, action, open_positions)
        if corr_msg:
            return False, corr_msg

        ks_ok, ks_msg = self.committee.risk_guardian.check_daily_kill_switch(
            account, realized_pnl_today=realized_pnl_today
        )
        if not ks_ok:
            return False, ks_msg

        return True, "OK"

    def pulse_fast_loop(self) -> Dict[str, Any]:
        """Lazo rápido de 200ms: muestrea ticks de posiciones abiertas y gestiona salidas 1:2 / BE."""
        t0 = time.perf_counter()
        with self._lock:
            if not self.connector.is_connected:
                return {"connected": False, "actions": []}

            all_positions = self.connector.get_open_positions()
            gold_positions = [p for p in all_positions if is_gold_symbol(p.get("symbol", ""))]
            hot_symbols = {p["symbol"] for p in gold_positions if p.get("symbol")}
            focus_resolved = self.risk_calculator.resolve_symbol(self.focus_symbol) or self.focus_symbol
            hot_symbols.add(focus_resolved)

            for b_sym in hot_symbols:
                tick = self.connector.get_symbol_tick(b_sym)
                if tick:
                    recent = self.connector.get_recent_ticks(b_sym, count=60, lookback_sec=30)
                    flow = self.flow_analyzer.analyze_ticks(b_sym, tick, recent_ticks=recent)
                    self.last_flow_by_symbol[b_sym.upper()] = flow

            actions = self.trade_manager.monitor_and_manage(
                self.connector, flow_by_symbol=self.last_flow_by_symbol
            )
            # Escudo Pre-Noticia de Ganancias Flotantes (<= 3.5m antes de FOMC / CPI / Discurso Powell): asegura >= +0.55R en Break-Even
            if gold_positions:
                high_evs = ((self.gold_macro or {}).get("news") or {}).get("high_impact_events") or []
                imminent_ev = None
                for ev in high_evs:
                    if isinstance(ev, dict):
                        try:
                            m_ev = float(ev.get("minutes_to_event"))
                            if 0.0 < m_ev <= 3.5:
                                imminent_ev = str(ev.get("title") or "Evento Macro USD")
                                break
                        except (TypeError, ValueError):
                            pass
                if imminent_ev:
                    for gp in gold_positions:
                        if int(gp.get("magic") or 0) != MAGIC_NUMBER_HFT:
                            continue
                        p_open = float(gp.get("price_open") or 0.0)
                        p_sl = float(gp.get("sl") or 0.0)
                        p_tp = float(gp.get("tp") or 0.0)
                        p_buy = str(gp.get("type", "")).upper() in ("BUY", "COMPRA", "0")
                        t_now = self.connector.get_symbol_tick(gp.get("symbol", focus_resolved)) or {}
                        cur_px = float(t_now.get("bid" if p_buy else "ask") or gp.get("current_price") or 0.0)
                        init_r = abs(p_open - p_sl) if (p_open > 0 and p_sl > 0) else 0.0
                        fav_r = (((cur_px - p_open) if p_buy else (p_open - cur_px)) / init_r) if init_r > 0 else 0.0
                        already_safe = (p_sl >= p_open) if p_buy else (0 < p_sl <= p_open)
                        if fav_r >= 0.55 and not already_safe:
                            safe_sl = round(p_open + (0.15 * init_r if p_buy else -0.15 * init_r), int(t_now.get("digits", 2)))
                            if self.connector.modify_position(int(gp["ticket"]), sl=safe_sl, tp=p_tp):
                                actions.append(
                                    f"🛡️ [HFT ESCUDO PRE-NOTICIA] #{gp['ticket']} asegurado en Break-Even ({safe_sl}) antes de {imminent_ev}."
                                )
            now_str = datetime.now().strftime("%H:%M:%S")
            for act in actions:
                self.guardian_actions.insert(0, {"timestamp": now_str, "message": act})
                self._push_event("ACTION", act)
            if len(self.guardian_actions) > 40:
                del self.guardian_actions[40:]

            self.fast_cycles += 1
            self.last_pulse_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "connected": True,
                "actions": actions,
                "open_positions": len(gold_positions),
                "pulse_ms": self.last_pulse_ms,
            }

    def scan_symbol(
        self,
        symbol: str,
        action: Optional[str] = None,
        risk_pct: Optional[float] = None,
        *,
        account: Optional[Dict[str, Any]] = None,
        open_positions: Optional[List[Dict[str, Any]]] = None,
        realized_pnl_today: float = 0.0,
        recent_lessons: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if self.gold_only and not is_gold_symbol(symbol):
                return {"success": False, "symbol": symbol, "error": GOLD_ONLY_ERROR}
            if not self.connector.is_connected:
                return {"success": False, "symbol": symbol, "error": "MT5 no conectado."}

            acct = account or self.connector.get_account_summary() or {}
            positions = open_positions if open_positions is not None else self.connector.get_open_positions()
            broker_sym = self.risk_calculator.resolve_symbol(symbol) or symbol
            tick = self.connector.get_symbol_tick(broker_sym)
            if not tick and broker_sym != symbol:
                tick = self.connector.get_symbol_tick(symbol)
                if tick:
                    broker_sym = symbol

            if not tick:
                return {
                    "success": False,
                    "symbol": symbol,
                    "broker_symbol": broker_sym,
                    "status": "NO_TICK",
                    "error": f"Sin cotización en vivo para {broker_sym}.",
                }

            tick_spread_pips = tick.get("spread_pips")
            if tick_spread_pips is None:
                pip_sz = float(tick.get("pip_size") or 0.0) or 0.0001
                tick_spread_pips = round(max(0.0, float(tick["ask"]) - float(tick["bid"])) / pip_sz, 2)

            if tick.get("time_utc") and quote_freshness(tick["time_utc"])[0] != "Reciente":
                return {
                    "success": False,
                    "symbol": symbol,
                    "broker_symbol": broker_sym,
                    "status": "STALE",
                    "current_price": tick["bid"],
                    "spread_pips": tick_spread_pips,
                    "error": "Cotización del bróker en pausa o desactualizada.",
                }

            login = int(acct.get("login") or 0)
            df_m1 = self.connector.get_ohlcv(broker_sym, timeframe="M1", count=120)
            recent_ticks = self.connector.get_recent_ticks(broker_sym, count=200, lookback_sec=90)
            tick_flow = self.flow_analyzer.analyze_ticks(
                broker_sym, tick, recent_ticks=recent_ticks, df_m1=df_m1
            )
            self.last_flow_by_symbol[broker_sym.upper()] = tick_flow

            liq_map = self.liquidity_mapper.map_microstructure(
                self.connector,
                broker_sym,
                tick,
                tick_flow=tick_flow,
                preloaded_frames={"m1": df_m1},
                account_login=login,
            )

            if is_gold_symbol(broker_sym):
                from src.core.cfd_opus_coordinator import get_cfd_opus_coordinator
                from src.core.gold_l2_sensor import extract_dxy_context_from_macro_state, get_shared_gold_l2_snapshot

                l2_snap = get_shared_gold_l2_snapshot(allow_network=bool(self.auto_trade))
                dxy_ctx = extract_dxy_context_from_macro_state(self.gold_macro)
                opus_coord = get_cfd_opus_coordinator()
                opus_dir = opus_coord.get_active_directive(broker_sym)
                tick = {**tick, "gold_l2": l2_snap, "dxy_context": dxy_ctx, "opus_directive": opus_dir}
                if self.auto_trade:
                    opus_coord.maybe_enqueue_regime_audit(
                        symbol=broker_sym,
                        liq=liq_map,
                        dxy_context=dxy_ctx,
                        l2_snapshot=l2_snap,
                        account_mode=str(acct.get("mode") or "REAL"),
                    )

            raw_exit_ctx = self._last_exit_by_login.get(login)
            exec_m5_ts = int(self._last_exec_m5_ts_by_login.get(login, 0) or 0)
            exec_m1_ts = int(self._last_exec_m1_ts_by_login.get(login, 0) or 0)
            last_exit_ctx = None
            if isinstance(raw_exit_ctx, dict) and raw_exit_ctx.get("mono"):
                last_exit_ctx = {
                    "action": raw_exit_ctx.get("action"),
                    "exit_price": raw_exit_ctx.get("exit_price"),
                    "age_sec": round(max(0.0, time.monotonic() - float(raw_exit_ctx["mono"])), 1),
                    "outcome": raw_exit_ctx.get("outcome"),
                    "m5_closed_ts": exec_m5_ts,
                    "m1_closed_ts": exec_m1_ts,
                }
            elif exec_m5_ts > 0 or exec_m1_ts > 0:
                last_exit_ctx = {"m5_closed_ts": exec_m5_ts, "m1_closed_ts": exec_m1_ts}

            entry_plan = self.entry_architect.design_entry(
                symbol=broker_sym,
                tick=tick,
                tick_flow=tick_flow,
                liq=liq_map,
                account_summary=acct,
                action=action,
                risk_pct=risk_pct if risk_pct is not None else self.risk_pct,
                strategy_version=self.strategy_version,
                last_exit_context=last_exit_ctx,
            )

            committee_res = self.committee.evaluate(
                symbol=broker_sym,
                tick=tick,
                tick_flow=tick_flow,
                liq_map=liq_map,
                entry_plan=entry_plan,
                account=acct,
                open_positions=positions,
                realized_pnl_today=realized_pnl_today,
                recent_lessons=recent_lessons,
                session_info=detect_market_session(),
            )

            return {
                "success": True,
                "status": "SCANNED",
                "symbol": symbol,
                "broker_symbol": broker_sym,
                "tick": tick,
                "current_price": tick["bid"],
                "bid": tick["bid"],
                "ask": tick["ask"],
                "spread_pips": tick_spread_pips,
                "tick_flow": tick_flow,
                "microstructure": liq_map,
                "entry_plan": entry_plan,
                "committee": committee_res,
                "hft_score": committee_res["hft_score"],
                "verdict": committee_res["verdict"],
                "approved": committee_res["approved"],
                "price_a": liq_map.get("price_a"),
                "price_b": liq_map.get("price_b"),
                "magnet_label": liq_map.get("magnet_label"),
                "price_narrative_es": liq_map.get("price_narrative_es"),
            }

    def scan_all_microstructure(
        self,
        symbols: Optional[List[str]] = None,
        auto_execute: Optional[bool] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        with self._lock:
            if not self.connector.is_connected:
                return {"connected": False, "error": "MT5 no conectado."}

            acct = self.connector.get_account_summary() or {}
            all_positions = self.connector.get_open_positions()
            login = int(acct.get("login") or 0)
            acct_mode = str(acct.get("mode", self.connector.active_mode))

            # Detección instantánea (0ms) de cierres TP/SL entre dos ciclos para activar de inmediato el Escudo Anti-Punta Post-TP / Anti-Revancha Post-SL
            cur_hft_tickets = {
                int(p.get("ticket", 0))
                for p in all_positions
                if is_gold_symbol(p.get("symbol", ""))
                and (int(p.get("magic") or 0) == MAGIC_NUMBER_HFT or str(p.get("comment") or "").startswith("HFT-"))
            }
            prev_hft_tickets = self._prev_open_tickets_by_login.get(login, set())
            if prev_hft_tickets - cur_hft_tickets:
                closed_now = self._refresh_journal_cache_locked(acct, sync_history=True)
                if closed_now:
                    last_tr = closed_now[-1]
                    self._last_exit_by_login[login] = {
                        "action": last_tr.get("action"),
                        "exit_price": last_tr.get("close_price"),
                        "mono": time.monotonic(),
                        "outcome": last_tr.get("outcome"),
                    }
            elif self._journal_cache_key != (login, acct_mode):
                self._refresh_journal_cache_locked(acct, sync_history=False)
            self._prev_open_tickets_by_login[login] = cur_hft_tickets

            realized_pnl_today = self._cached_realized_pnl_today
            learning_summary = self._cached_learning_summary
            recent_lessons = learning_summary.get("recent_lessons", [])

            raw_targets = list(symbols or self.symbols)
            if self.gold_only:
                rejected = [s for s in raw_targets if not is_gold_symbol(s)]
                if symbols is not None and rejected and len(rejected) == len(raw_targets):
                    return {"success": False, "connected": True, "error": GOLD_ONLY_ERROR}
                target_list = [s for s in raw_targets if is_gold_symbol(s)] or ["XAUUSD"]
            else:
                target_list = raw_targets
            assets: List[Dict[str, Any]] = []
            debates: Dict[str, Any] = {}
            executions: List[Dict[str, Any]] = []
            should_exec = self.auto_trade if auto_execute is None else bool(auto_execute)

            for sym in target_list:
                res = self.scan_symbol(
                    sym,
                    account=acct,
                    open_positions=all_positions,
                    realized_pnl_today=realized_pnl_today,
                    recent_lessons=recent_lessons,
                )
                assets.append(res)
                if res.get("committee"):
                    debates[sym] = res["committee"]

                if (
                    should_exec
                    and res.get("approved")
                    and res.get("verdict") in ("BUY", "SELL")
                    and res.get("entry_plan", {}).get("success")
                ):
                    broker_sym = res["broker_symbol"]
                    verdict = res["verdict"]
                    plan_now = res.get("entry_plan") or {}
                    comm_now = res.get("committee") or {}
                    micro_now = res.get("microstructure") or {}
                    hft_score_now = float(comm_now.get("hft_score") or plan_now.get("setup_score") or 0.0)
                    has_sweep_now = str(micro_now.get("micro_sweep", "NONE")) != "NONE"
                    conf_ctx = {
                        "confirmed_signal": True,
                        "entry_price": float(plan_now.get("entry_price") or 0.0),
                        "score": hft_score_now,
                        "pulled_back_or_fresh": True,
                        "structural_reclaim": True,
                        "high_certainty_reversal": bool(hft_score_now >= 87.0 or has_sweep_now),
                    }
                    can_open, why = self._can_auto_fire(
                        sym,
                        broker_sym,
                        verdict,
                        acct,
                        all_positions,
                        realized_pnl_today,
                        confirmation_context=conf_ctx,
                    )
                    if can_open:
                        exec_rec = self._execute_from_dossier_locked(
                            canon_symbol=sym,
                            broker_symbol=broker_sym,
                            action=verdict,
                            entry_plan=res["entry_plan"],
                            committee_res=res["committee"],
                            account=acct,
                            regime=str(res.get("microstructure", {}).get("regime", "HFT")),
                        )
                        executions.append(exec_rec)
                        if exec_rec.get("success"):
                            all_positions = self.connector.get_open_positions()
                    else:
                        self._push_event("SHIELD", f"{sym} ({verdict}) retenido: {why}", symbol=sym)

            gold_positions = [p for p in all_positions if is_gold_symbol(p.get("symbol", ""))]
            self.last_assets = assets
            self.last_debates = debates
            self.scan_cycles += 1
            self.last_scan_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            snapshot = self._persist_state_locked(
                account=acct,
                open_positions=gold_positions,
                learning_summary=learning_summary,
            )
            snapshot["executions"] = executions
            return snapshot

    def _execute_from_dossier_locked(
        self,
        *,
        canon_symbol: str,
        broker_symbol: str,
        action: str,
        entry_plan: Dict[str, Any],
        committee_res: Dict[str, Any],
        account: Dict[str, Any],
        regime: str,
    ) -> Dict[str, Any]:
        if RiskCalculator.is_oil_symbol(broker_symbol) and action.upper() == "BUY":
            return {"success": False, "error": "Regla Petróleo: Prohibido BUY en Petróleo."}

        from src.core.cfd_gold_arbitrator import (
            confirm_gold_m5_fill,
            evaluate_opus_circuit_breaker,
            release_gold_m5_claim,
            try_claim_gold_m5_slot,
        )

        lot = float(committee_res.get("approved_lot") or entry_plan.get("recommended_lot") or 0.0)
        sl = float(entry_plan["optimal_sl"])
        tp = float(entry_plan["optimal_tp"])
        login_hft = int(account.get("login") or 0)
        m5_ts = int(entry_plan.get("m5_closed_ts") or entry_plan.get("m1_closed_ts") or 0)

        cb = evaluate_opus_circuit_breaker(
            account=account,
            tick={"bid": float(entry_plan.get("entry_price") or 0.0), "ask": float(entry_plan.get("entry_price") or 0.0)},
            candidate_signal=entry_plan,
        )
        if cb.get("blocked"):
            self._push_event("SHIELD", cb["reason_es"], symbol=canon_symbol)
            return {"success": False, "error": cb["reason_es"], "shadow_only": bool(cb.get("shadow_only"))}
        if float(cb.get("risk_multiplier", 1.0)) < 1.0:
            v_step = float((entry_plan.get("lot_details") or {}).get("volume_step", 0.01) or 0.01)
            v_min = float((entry_plan.get("lot_details") or {}).get("volume_min", 0.01) or 0.01)
            lot = round(max(v_min, int((lot * float(cb["risk_multiplier"])) / v_step) * v_step), 2)

        claim = try_claim_gold_m5_slot(
            account_login=login_hft,
            m5_closed_ts=m5_ts,
            bot_id="HFT_8020",
            m5_age_sec=1.0,
        )
        if not claim.get("allowed"):
            self._push_event("SHIELD", claim["reason_es"], symbol=canon_symbol)
            return {"success": False, "error": claim["reason_es"]}

        is_runner = bool(entry_plan.get("runner_potential", False))
        tag_prefix = "HFT-R" if is_runner else "HFT-D"
        score = int(committee_res.get("hft_score", 80) or 80)
        comment = f"{tag_prefix}-{score}"

        try:
            order_res = self.connector.open_order(
                symbol=broker_symbol,
                order_type=action,
                volume=lot,
                sl=sl,
                tp=tp,
                comment=comment,
                risk_pct=self.risk_pct,
                expected_login=account.get("login"),
                magic=MAGIC_NUMBER_HFT,
                structural_confirmation=True,
            )
        except TypeError:
            order_res = self.connector.open_order(
                symbol=broker_symbol,
                order_type=action,
                volume=lot,
                sl=sl,
                tp=tp,
                comment=comment,
                risk_pct=self.risk_pct,
                expected_login=account.get("login"),
            )
        if not order_res.get("success"):
            release_gold_m5_claim(login_hft, m5_ts, "HFT_8020")
            err = order_res.get("error", "Error enviando orden HFT a MT5.")
            self._push_event("ERROR", f"{broker_symbol} {action} falló: {err}", symbol=canon_symbol)
            return {"success": False, "error": err}
        confirm_gold_m5_fill(login_hft, m5_ts, "HFT_8020")

        ticket = int(order_res["ticket"])
        login = int(account.get("login") or 0)
        if int(entry_plan.get("m5_closed_ts") or 0) > 0:
            self._last_exec_m5_ts_by_login[login] = int(entry_plan["m5_closed_ts"])
        if int(entry_plan.get("m1_closed_ts") or 0) > 0:
            self._last_exec_m1_ts_by_login[login] = int(entry_plan["m1_closed_ts"])
        acct_mode = str(account.get("mode", self.connector.active_mode))
        acct_ccy = str(account.get("currency", "USD"))

        self.trade_manager.register_position(
            ticket=ticket,
            account_login=login,
            symbol=broker_symbol,
            pos_type=action,
            price_open=float(order_res.get("price", entry_plan["entry_price"])),
            sl=sl,
            tp=tp,
            trade_style=str(entry_plan.get("trade_style", "DIRECT_1_TO_2")),
            is_counter_trend=bool(entry_plan.get("is_counter_trend", False)),
            runner_potential=is_runner,
            breakeven_trigger_r=float(entry_plan.get("breakeven_trigger_r", 1.35)),
        )

        try:
            self.trade_journal.record_entry_snapshot(
                position_id=ticket,
                account_login=login,
                account_mode=acct_mode,
                currency=acct_ccy,
                symbol=broker_symbol,
                action=action,
                volume=float(order_res.get("volume", lot)),
                entry_price=float(order_res.get("price", entry_plan["entry_price"])),
                executor_tag=comment,
                regime=regime,
                session=detect_market_session().get("session", "DESCONOCIDA"),
                context={
                    "setup": entry_plan.get("setup_name"),
                    "price_a": entry_plan.get("price_a"),
                    "price_b": entry_plan.get("price_b"),
                    "hft_score": score,
                },
            )
        except Exception:
            pass

        cd_key = (login, RiskGuardian._clean_base_symbol(canon_symbol), action.upper())
        # Solo micro-seguro técnico anti-duplicado de tick (10s en v3 20Hz, 12s en v1/v2 5Hz); el reingreso se gobierna 100% por confirmación real
        cd_sec = 10.0 if self.strategy_version == "v3" else 12.0
        self._entry_cooldowns[cd_key] = time.monotonic() + cd_sec

        msg = (
            f"⚡ [HFT EJECUTADO #{ticket}] {broker_symbol} {action} {order_res.get('volume', lot)} lotes "
            f"(<= {self.risk_pct:.2f}%) | SL {sl} | 1:2 {entry_plan.get('target_1_to_2')} | TP {tp} ({entry_plan.get('trade_style')})."
        )
        self._push_event("EXECUTION", msg, symbol=canon_symbol)
        self._refresh_journal_cache_locked(account, sync_history=False)
        try:
            append_hft_chat_message(
                sender="Nexus HFT Gold",
                role=f"Ejecución Alta Frecuencia ({comment})",
                avatar="⚡",
                msg_type="execution",
                symbol=canon_symbol,
                text=msg,
                plan=entry_plan,
            )
        except Exception:
            pass

        return {
            "success": True,
            "ticket": ticket,
            "symbol": broker_symbol,
            "action": action,
            "volume": order_res.get("volume", lot),
            "entry_price": order_res.get("price", entry_plan["entry_price"]),
            "sl": sl,
            "target_1_to_2": entry_plan.get("target_1_to_2"),
            "tp": tp,
            "risk_pct": self.risk_pct,
            "trade_style": entry_plan.get("trade_style"),
            "comment": comment,
        }

    def execute_manual_or_auto_scalp(
        self,
        symbol: str,
        action: str = "AUTO",
        risk_pct: Optional[float] = None,
        preview_only: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            if self.gold_only and not is_gold_symbol(symbol):
                return {"success": False, "symbol": symbol, "error": GOLD_ONLY_ERROR}
            if not self.connector.is_connected:
                return {"success": False, "error": "Conecta primero MetaTrader 5."}

            eff_risk = min(2.0, max(0.25, float(risk_pct if risk_pct is not None else self.risk_pct)))
            req_act = action.upper() if action and action.upper() in ("BUY", "SELL") else None
            if RiskCalculator.is_oil_symbol(symbol) and req_act == "BUY":
                return {
                    "success": False,
                    "error": "🛢️ Regla Petróleo: Prohibido COMPRAR en USOIL/XTIUSD/WTI (SOLO VENTA).",
                }

            acct = self.connector.get_account_summary() or {}
            positions = self.connector.get_open_positions()
            login = int(acct.get("login") or 0)
            acct_mode = str(acct.get("mode", self.connector.active_mode))
            realized_pnl_today = self.trade_journal.get_today_realized_pnl(
                account_login=login, account_mode=acct_mode
            )

            scan = self.scan_symbol(
                symbol,
                action=req_act,
                risk_pct=eff_risk,
                account=acct,
                open_positions=positions,
                realized_pnl_today=realized_pnl_today,
            )
            if not scan.get("success"):
                return scan

            plan = scan.get("entry_plan", {})
            comm = scan.get("committee", {})
            if not plan.get("success"):
                return {"success": False, "error": plan.get("error", "Sin plan HFT válido."), "dossier": scan}

            if preview_only:
                return {"success": True, "preview_only": True, **scan}

            final_act = plan["action"]
            if not comm.get("risk_approved"):
                return {"success": False, "error": comm.get("risk_reason", "Rechazado por RiskGuardian."), "dossier": scan}
            if req_act is None and not comm.get("approved"):
                vetos = comm.get("veto_reasons") or ["Score HFT insuficiente."]
                return {"success": False, "error": vetos[0], "dossier": scan}

            ro_blk, ro_msg = _is_daily_rollover_blackout(scan["broker_symbol"])
            if ro_blk:
                return {"success": False, "error": ro_msg, "dossier": scan}

            # Permitir ejecución manual forzada solo si pasa RiskGuardian (escudo USD, 2%, spread, oil, anti-piso/techo)
            if comm.get("veto_reasons"):
                return {"success": False, "error": comm["veto_reasons"][0], "dossier": scan}

            prev_risk = self.risk_pct
            self.risk_pct = eff_risk
            try:
                return self._execute_from_dossier_locked(
                    canon_symbol=symbol,
                    broker_symbol=scan["broker_symbol"],
                    action=final_act,
                    entry_plan=plan,
                    committee_res=comm,
                    account=acct,
                    regime=str(scan.get("microstructure", {}).get("regime", "HFT")),
                )
            finally:
                self.risk_pct = prev_risk

    def get_chart_payload(self, symbol: str, timeframe: str = "M1") -> Dict[str, Any]:
        with self._lock:
            self.focus_symbol = symbol
            if not self.connector.is_connected:
                return {"connected": False, "candles": [], "levels": {}}
            broker_sym = self.risk_calculator.resolve_symbol(symbol) or symbol
            tf = timeframe.upper() if timeframe.upper() in ("M1", "M5", "M15", "M30", "H1") else "M1"
            df = self.connector.get_ohlcv(broker_sym, timeframe=tf, count=120)
            if df is None or len(df) == 0:
                return {"connected": True, "symbol": broker_sym, "candles": [], "levels": {}}

            c = df["close"].astype(float)
            h = df["high"].astype(float)
            l = df["low"].astype(float)
            vol = df["volume"].astype(float).clip(lower=1.0)
            df_out = df.copy()
            df_out["ema9"] = ta.trend.ema_indicator(c, window=9)
            df_out["ema21"] = ta.trend.ema_indicator(c, window=21)
            df_out["ema50"] = ta.trend.ema_indicator(c, window=50)
            typical = (h + l + c) / 3.0
            df_out["vwap"] = (typical * vol).cumsum() / vol.cumsum()

            asset = next((a for a in self.last_assets if a.get("symbol") == symbol or a.get("broker_symbol") == broker_sym), None)
            plan = (asset or {}).get("entry_plan", {})
            micro = (asset or {}).get("microstructure", {})
            levels = {
                "entry_price": plan.get("entry_price"),
                "optimal_sl": plan.get("optimal_sl"),
                "target_1_to_2": plan.get("target_1_to_2"),
                "optimal_tp": plan.get("optimal_tp"),
                "price_a": micro.get("price_a"),
                "price_b": micro.get("price_b"),
                "magnet_label": micro.get("magnet_label"),
                "micro_poc": micro.get("micro_poc"),
                "pdh": micro.get("pdh"),
                "pdl": micro.get("pdl"),
            }
            return {
                "connected": True,
                "symbol": symbol,
                "broker_symbol": broker_sym,
                "timeframe": tf,
                "candles": df_out.to_dict(orient="records"),
                "levels": levels,
            }

    def close_gold_positions(self, ticket: Optional[int] = None) -> Dict[str, Any]:
        """Cierra únicamente posiciones de Oro (XAUUSD); jamás toca posiciones de otros activos."""
        with self._lock:
            if not self.connector.is_connected:
                return {"success": False, "message": "MT5 no conectado."}
            positions = self.connector.get_open_positions()
            if ticket is not None:
                match = next((p for p in positions if int(p.get("ticket", 0)) == int(ticket)), None)
                if not match:
                    return {"success": False, "ticket": ticket, "message": f"Posición #{ticket} no encontrada."}
                if not is_gold_symbol(match.get("symbol", "")):
                    return {"success": False, "ticket": ticket, "message": GOLD_ONLY_ERROR}
                try:
                    ok = self.connector.close_position(int(ticket), magic=MAGIC_NUMBER_HFT)
                except TypeError:
                    ok = self.connector.close_position(int(ticket))
                if ok:
                    self._push_event("EXECUTION", f"Posición de Oro #{ticket} cerrada.", symbol="XAUUSD")
                return {
                    "success": ok,
                    "ticket": ticket,
                    "message": f"Posición de Oro #{ticket} cerrada." if ok else f"No se pudo cerrar #{ticket}.",
                }

            gold_positions = [p for p in positions if is_gold_symbol(p.get("symbol", ""))]
            closed = 0
            for p in gold_positions:
                try:
                    ok = self.connector.close_position(int(p["ticket"]), magic=MAGIC_NUMBER_HFT)
                except TypeError:
                    ok = self.connector.close_position(int(p["ticket"]))
                if ok:
                    closed += 1
            if closed > 0:
                self._push_event("EXECUTION", f"Cierre de emergencia Oro: {closed} posiciones cerradas.", symbol="XAUUSD")
            return {
                "success": True,
                "closed": closed,
                "message": f"Cierre de emergencia Oro: {closed} posiciones cerradas.",
            }

    def _persist_state_locked(
        self,
        *,
        account: Optional[Dict[str, Any]] = None,
        open_positions: Optional[List[Dict[str, Any]]] = None,
        learning_summary: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        acct = account if account is not None else (self.connector.get_account_summary() if self.connector.is_connected else {})
        raw_pos = open_positions if open_positions is not None else (self.connector.get_open_positions() if self.connector.is_connected else [])
        pos = [p for p in raw_pos if is_gold_symbol(p.get("symbol", ""))]
        try:
            roster = get_resolved_roster()
        except Exception:
            roster = {}
        try:
            bridge_st = load_bridge_status()
        except Exception:
            bridge_st = {"enabled": False, "cli_available": False, "effective_state": "offline"}

        state = {
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "connected": bool(self.connector.is_connected and acct),
            "mode": acct.get("mode", self.connector.active_mode),
            "gold_only": self.gold_only,
            "strategy_version": self.strategy_version,
            "auto_trade": self.auto_trade,
            "risk_pct": self.risk_pct,
            "focus_symbol": self.focus_symbol,
            "account": acct,
            "open_positions": pos,
            "managed_positions": self.trade_manager.load_managed_positions(),
            "telemetry": {
                "fast_cycles": self.fast_cycles,
                "scan_cycles": self.scan_cycles,
                "last_pulse_ms": self.last_pulse_ms,
                "last_scan_ms": self.last_scan_ms,
                "pulse_hz": 20.0 if self.strategy_version == "v3" else 5.0,
            },
            "session": detect_market_session(),
            "macro_snapshot": self.gold_macro,
            "ai_profile": roster,
            "bridge_status": bridge_st,
            "assets": self.last_assets,
            "debates": self.last_debates,
            "guardian_actions": self.guardian_actions[:20],
            "recent_events": self.recent_events[:35],
            "learning_summary": learning_summary or {},
        }
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(_json_clean(state), indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_file)
        except Exception as exc:
            logging.debug("No se pudo guardar hft_live_state.json: %s", exc)
        return state

    def get_snapshot(self, focus: Optional[str] = None, timeframe: str = "M1") -> Dict[str, Any]:
        with self._lock:
            if focus:
                self.focus_symbol = focus
            acct = self.connector.get_account_summary() if self.connector.is_connected else {}
            raw_pos = self.connector.get_open_positions() if self.connector.is_connected else []
            pos = [p for p in raw_pos if is_gold_symbol(p.get("symbol", ""))]
            snap = self._persist_state_locked(
                account=acct,
                open_positions=pos,
                learning_summary=self._cached_learning_summary,
            )
            snap["chart"] = self.get_chart_payload(self.focus_symbol, timeframe=timeframe)
            return snap

    def _fast_loop(self) -> None:
        while not self._stop_event.wait(0.05 if self.strategy_version == "v3" else 0.20):
            try:
                if self.connector.is_connected:
                    self.pulse_fast_loop()
            except Exception:
                logging.exception("Error en lazo rápido HFT")

    def _scanner_loop(self) -> None:
        while not self._stop_event.wait(0.25 if self.strategy_version == "v3" else 0.80):
            try:
                if not self.connector.is_connected and not self._manual_disconnect:
                    now_m = time.monotonic()
                    if now_m - self._last_auto_attach_mono >= 4.0:
                        self._last_auto_attach_mono = now_m
                        self.try_auto_connect_visible_terminal()
                if self.connector.is_connected:
                    self.scan_all_microstructure()
            except Exception:
                logging.exception("Error en escáner HFT 800ms")

    def _journal_coach_loop(self) -> None:
        macro_engine = MacroNewsEngine() if MacroNewsEngine is not None else None
        while not self._stop_event.wait(25.0):
            try:
                if macro_engine is not None:
                    try:
                        snap = macro_engine.get_macro_snapshot("XAUUSD")
                        if isinstance(snap, dict):
                            self.gold_macro = snap
                    except Exception:
                        pass
                if not self.connector.is_connected:
                    continue
                with self._lock:
                    acct = self.connector.get_account_summary() or {}
                    newly_closed = self._refresh_journal_cache_locked(acct, sync_history=True)
                    learning_summary = dict(self._cached_learning_summary)
                if newly_closed:
                    login_closed = int(acct.get("login") or 0)
                    last_tr = newly_closed[-1]
                    self._last_exit_by_login[login_closed] = {
                        "action": str(last_tr.get("action") or "").upper(),
                        "exit_price": float(last_tr.get("close_price") or last_tr.get("exit_price") or last_tr.get("entry_price") or 0.0),
                        "mono": time.monotonic(),
                        "outcome": str(last_tr.get("outcome") or "CLOSED"),
                    }
                    bridge = get_agy_bridge()
                    if load_bridge_status().get("enabled") and bridge.is_available():
                        for tr in newly_closed:
                            pm = bridge.analyze_closed_trade_postmortem(tr, learning_summary)
                            if pm.get("success") and pm.get("lesson_text"):
                                self.trade_journal.save_coach_lesson(
                                    rule_id=f"hft-coach-{tr.get('position_id')}",
                                    symbol=str(tr.get("symbol", "GLOBAL")),
                                    regime=str(tr.get("outcome", "CLOSED")),
                                    severity=pm.get("severity", "INFO"),
                                    lesson_text=pm["lesson_text"],
                                    account_mode=str(tr.get("account_mode", acct.get("mode", "DEMO"))),
                                )
            except Exception:
                logging.exception("Error en sincronización DuckDB / QuantCoach HFT")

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
                        self.set_risk_pct(float(prev["risk_pct"]))
                    if prev.get("strategy_version") in ("v1", "v2", "v3"):
                        self.strategy_version = str(prev["strategy_version"])
                        self.entry_architect.strategy_version = self.strategy_version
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
                            f"[SEGURIDAD HFT] Auto-Trade guardado en {prev_mode} pero el terminal visible es "
                            f"{self.connector.active_mode}: se acopla en modo observación (Auto-Trade OFF).",
                            flush=True,
                        )
                    try:
                        self.scan_all_microstructure(auto_execute=False)
                    except Exception:
                        pass
                    return True
        return False

    def start_background_threads(self) -> None:
        if self._threads:
            return
        self._stop_event.clear()
        specs = [
            ("hft-tick-guardian", self._fast_loop),
            ("hft-scanner", self._scanner_loop),
            ("hft-journal-coach", self._journal_coach_loop),
        ]
        for name, target in specs:
            th = threading.Thread(target=target, name=name, daemon=True)
            th.start()
            self._threads.append(th)

    def stop_background_threads(self) -> None:
        self._stop_event.set()
        self._threads.clear()
