"""
Orquestador Central del Bot Francotirador Macro Lead-Lag: `GoldMacroSniperEngine` (Puerto 8030).
- Aislamiento completo en Oro (`XAUUSD` · `MAGIC_NUMBER_MACRO_SNIPER = 998910` · tag `MSN-*`).
- Diario DuckDB propio (`data/macro_sniper_gold.duckdb`) y gestión sin parciales (`HFTTradeManager`).
- Cruza en tiempo real Canasta DXY Sintética ICE (MT5) + Pulso Tasas USDJPY/US10Y + VIX Refugio.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta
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
from src.core.ai_profiles import get_resolved_roster, load_bridge_status, load_profile_config
from src.core.market_clock import quote_freshness
from src.core.market_heatmap import detect_market_session
from src.core.mt5_connector import (
    MAGIC_NUMBER_MACRO_SNIPER,
    MT5Connector,
    TERMINAL_CONFIGS,
    auto_trade_allowed_after_attach,
    _is_terminal_process_running,
)
from src.core.risk_calculator import RiskCalculator
from src.core.trade_journal import TradeJournal
from src.hft.engine import _is_daily_rollover_blackout
from src.hft.fast_trade_manager import HFTTradeManager
from src.hft.gold_isolation import NON_GOLD_MENTION_RE
from src.hft.microstructure_engine import MicroLiquidityMapper, TickOrderFlowAnalyzer, is_gold_symbol
from src.macro_sniper.lead_lag_engine import (
    SNIPER_PROFILES,
    CrossAssetLeadLagRadar,
    MacroSniperArchitect,
    MacroSniperCommittee,
)
from src.macro_sniper.news_event_reactor import MacroEventSniperReactor

try:
    from src.core.macro_news_engine import MacroNewsEngine
except Exception:
    MacroNewsEngine = None

ROOT = Path(__file__).resolve().parents[2]
SNIPER_STATE_FILE = ROOT / "data" / "macro_sniper_state.json"
SNIPER_MANAGED_FILE = ROOT / "data" / "macro_sniper_managed.json"
SNIPER_JOURNAL_DB = ROOT / "data" / "macro_sniper_gold.duckdb"
SNIPER_LESSONS_MD = ROOT / "data" / "macro_sniper_lessons.md"
SNIPER_CHAT_FILE = ROOT / "data" / "macro_sniper_chat.json"
MAIN_STATE_FILE = ROOT / "data" / "live_state.json"

GOLD_SNIPER_ONLY_MSG = (
    "🎯 Francotirador Macro Exclusivo ORO (XAUUSD): Este bot opera únicamente Oro cruzando DXY + US10Y + VIX."
)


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


class MacroSniperJournal(TradeJournal):
    """Diario DuckDB aislado exclusivamente para el Francotirador Macro de Oro (Magic #998910 / MSN-*)."""

    def __init__(self, db_path: Path = SNIPER_JOURNAL_DB, lessons_path: Path = SNIPER_LESSONS_MD):
        super().__init__(db_path=db_path, lessons_path=lessons_path)

    def sync_mt5_history(self, connector: Any, days: int = 14) -> List[Dict[str, Any]]:
        if not connector or not getattr(connector, "is_connected", False):
            return []
        acct = connector.get_account_summary() or {}
        login = int(acct.get("login", 0) or 0)
        mode_clean = str(acct.get("mode") or getattr(connector, "active_mode", "DEMO") or "DEMO").upper()
        ccy_clean = str(acct.get("currency") or ("USC" if mode_clean == "REAL" else "USD")).upper()
        if ccy_clean == "USC":
            mode_clean = "REAL"

        deals = mt5.history_deals_get(datetime.now() - timedelta(days=days), datetime.now() + timedelta(hours=2)) or []
        by_pos: Dict[int, List[Any]] = {}
        sniper_pids = set()
        for d in deals:
            pid = int(getattr(d, "position_id", 0) or 0)
            if pid <= 0:
                continue
            by_pos.setdefault(pid, []).append(d)
            d_sym = str(getattr(d, "symbol", "") or "")
            d_magic = int(getattr(d, "magic", 0) or 0)
            d_cmt = str(getattr(d, "comment", "") or "")
            if is_gold_symbol(d_sym) and (d_magic == MAGIC_NUMBER_MACRO_SNIPER or d_cmt.startswith("MSN-")):
                sniper_pids.add(pid)

        newly_closed: List[Dict[str, Any]] = []
        now = datetime.now()
        be_threshold = 25.0 if ccy_clean == "USC" else 5.0
        with self._connect() as con:
            existing_rows = {
                row[0]: (row[1], row[2])
                for row in con.execute("SELECT position_id, outcome, profit FROM trade_episodes").fetchall()
            }
            for pid in sorted(sniper_pids):
                p_deals = sorted(by_pos.get(pid, []), key=lambda x: x.time)
                in_deals = [d for d in p_deals if d.entry == 0]
                out_deals = [d for d in p_deals if d.entry != 0]
                if not in_deals or not out_deals:
                    continue
                d_in = in_deals[0]
                d_out = out_deals[-1]
                sym = str(d_in.symbol)
                if not is_gold_symbol(sym):
                    continue
                net_pnl = round(sum(float(d.profit) + float(d.swap) + float(d.commission) for d in p_deals), 2)
                outcome = "WIN" if net_pnl > be_threshold else ("LOSS" if net_pnl < -be_threshold else "BREAKEVEN")
                prev = existing_rows.get(pid)
                if prev and prev[0] in ("WIN", "LOSS", "BREAKEVEN") and abs(float(prev[1] or 0.0) - net_pnl) < 0.01:
                    continue
                action = "BUY" if d_in.type == 0 else "SELL"
                open_dt = datetime.fromtimestamp(d_in.time)
                close_dt = datetime.fromtimestamp(d_out.time)
                dur_min = round(max(0.1, (close_dt - open_dt).total_seconds() / 60.0), 1)
                con.execute(
                    """
                    INSERT OR REPLACE INTO trade_episodes (
                        position_id, account_login, account_mode, currency, symbol, action,
                        volume, entry_price, close_price, open_time, close_time, duration_minutes,
                        profit, commission, swap, outcome, executor_tag, regime, session, context_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        pid,
                        login,
                        mode_clean,
                        ccy_clean,
                        sym,
                        action,
                        float(d_in.volume),
                        float(d_in.price),
                        float(d_out.price),
                        open_dt,
                        close_dt,
                        dur_min,
                        net_pnl,
                        round(sum(float(d.commission) for d in p_deals), 2),
                        round(sum(float(d.swap) for d in p_deals), 2),
                        outcome,
                        str(d_in.comment or "MSN-Gold"),
                        "MACRO_LEAD_LAG",
                        detect_market_session().get("session", "DESCONOCIDA"),
                        "{}",
                        now,
                    ],
                )
                newly_closed.append({
                    "position_id": pid,
                    "symbol": sym,
                    "action": action,
                    "entry_price": float(d_in.price),
                    "close_price": float(d_out.price),
                    "profit": net_pnl,
                    "outcome": outcome,
                    "account_mode": mode_clean,
                })
        return newly_closed


def load_sniper_chat(chat_file: Path = SNIPER_CHAT_FILE, limit: int = 40) -> List[Dict[str, Any]]:
    default_msg = [{
        "timestamp": datetime.now().strftime("%H:%M:%S"),
        "sender": "Francotirador Macro Oro",
        "text": (
            "🎯 Radar Lead-Lag activo (Puerto 8030 · Magic #998910). "
            "Monitoreando divergencias en vivo entre Canasta DXY Sintética MT5 + Bonos US10Y/USDJPY + VIX frente a XAUUSD."
        ),
    }]
    try:
        if chat_file.exists():
            rows = json.loads(chat_file.read_text(encoding="utf-8"))
            if isinstance(rows, list) and rows:
                return rows[-limit:]
    except Exception:
        pass
    return default_msg


def append_sniper_chat(sender: str, text: str, chat_file: Path = SNIPER_CHAT_FILE) -> List[Dict[str, Any]]:
    hist = load_sniper_chat(chat_file=chat_file, limit=80)
    hist.append({"timestamp": datetime.now().strftime("%H:%M:%S"), "sender": sender, "text": text})
    hist = hist[-80:]
    try:
        chat_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = chat_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(hist, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, chat_file)
    except Exception:
        pass
    return hist


def handle_sniper_chat(engine: "GoldMacroSniperEngine", user_msg: str, chat_file: Path = SNIPER_CHAT_FILE) -> str:
    clean = (user_msg or "").strip()
    if not clean:
        return "Escribe una consulta sobre la divergencia DXY / US10Y / VIX frente al Oro (XAUUSD)."
    append_sniper_chat("Operador", clean, chat_file=chat_file)
    # Permitir hablar de DXY, US10Y, VIX y XAUUSD, pero bloquear órdenes sobre petróleo/cripto/acciones
    low = clean.lower()
    if any(w in low for w in ("compra", "vende", "abre", "opera", "short", "long")) and NON_GOLD_MENTION_RE.search(clean):
        if not any(m in low for m in ("dxy", "us10y", "bono", "dolar", "dólar", "oro", "xau")):
            append_sniper_chat("Francotirador Macro", GOLD_SNIPER_ONLY_MSG, chat_file=chat_file)
            return GOLD_SNIPER_ONLY_MSG

    ll = engine.last_lead_lag or {}
    plan = engine.last_entry_plan or {}
    comm = engine.last_committee or {}
    reply = (
        f"🎯 Radiografía Lead-Lag XAUUSD ({engine.profile.upper()}): "
        f"Fuente {ll.get('dxy_source', 'En espera')} | DXY Z(3m)={ll.get('dxy_z_3m', 0):+.2f}σ | "
        f"Tasas Z(3m)={ll.get('yield_z_3m', 0):+.2f}σ | VIX={ll.get('vix_level', 0):.1f} ({ll.get('vix_regime', 'NORMAL')}) | "
        f"Presión Macro={ll.get('macro_fair_pressure', 0):+.1f}/100 | Brecha={ll.get('lead_lag_gap_sigma', 0):+.2f}σ "
        f"({ll.get('divergence_state', 'WAIT')}). Veredicto actual: {comm.get('verdict', 'HOLD')} "
        f"({plan.get('setup_name', 'WAIT_MACRO_DIVERGENCE')})."
    )
    append_sniper_chat("Francotirador Macro", reply, chat_file=chat_file)
    return reply


class GoldMacroSniperEngine:
    """Motor autónomo Francotirador Macro Lead-Lag exclusivo para Oro (XAUUSD)."""

    def __init__(
        self,
        connector: Optional[MT5Connector] = None,
        risk_pct: float = 2.0,
        profile: str = "balanced",
        auto_trade: bool = False,
        state_file: Path = SNIPER_STATE_FILE,
        journal_db_path: Path = SNIPER_JOURNAL_DB,
        managed_file: Path = SNIPER_MANAGED_FILE,
    ):
        self._lock = threading.RLock()
        self.connector = connector or MT5Connector(active_mode="DEMO")
        self.symbol = "XAUUSD"
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        self.profile = profile if profile in SNIPER_PROFILES else "balanced"
        self.auto_trade = bool(auto_trade)
        self.state_file = Path(state_file)

        self.risk_calculator = RiskCalculator(risk_pct=self.risk_pct, min_rr_ratio=2.0)
        self.flow_analyzer = TickOrderFlowAnalyzer()
        self.liquidity_mapper = MicroLiquidityMapper()
        self.lead_lag_radar = CrossAssetLeadLagRadar(risk_calculator=self.risk_calculator)
        self.event_reactor = MacroEventSniperReactor()
        self.architect = MacroSniperArchitect(risk_pct=self.risk_pct, profile=self.profile)
        self.committee = MacroSniperCommittee(risk_pct=self.risk_pct)
        self.trade_manager = HFTTradeManager(managed_file=managed_file, magic_filter=MAGIC_NUMBER_MACRO_SNIPER)
        self.journal = MacroSniperJournal(db_path=journal_db_path)

        self.macro_snapshot: Dict[str, Any] = self._load_cached_macro()
        self.last_lead_lag: Dict[str, Any] = {}
        self.last_event_context: Dict[str, Any] = {}
        self.last_microstructure: Dict[str, Any] = {}
        self.last_entry_plan: Dict[str, Any] = {}
        self.last_committee: Dict[str, Any] = {}
        self.last_tick: Dict[str, Any] = {}
        self.last_flow: Dict[str, Any] = {}
        self.recent_events: List[Dict[str, Any]] = []
        self.guardian_actions: List[Dict[str, Any]] = []
        self._entry_cooldowns: Dict[Tuple[int, str], float] = {}
        self._last_exit_by_login: Dict[int, Dict[str, Any]] = {}
        self._last_exec_m5_ts_by_login: Dict[int, int] = {}
        self._prev_open_tickets_by_login: Dict[int, set[int]] = {}
        self._cached_realized_pnl_today: float = 0.0
        self._cached_learning_summary: Dict[str, Any] = {}

        self.scan_cycles: int = 0
        self.fast_cycles: int = 0
        self.last_scan_ms: float = 0.0
        self.last_pulse_ms: float = 0.0
        self.last_error: str = ""

        self._stop_event = threading.Event()
        self._threads: List[threading.Thread] = []
        self._manual_disconnect: bool = False
        self._last_auto_attach_mono: float = 0.0

    @staticmethod
    def _load_cached_macro() -> Dict[str, Any]:
        try:
            if MAIN_STATE_FILE.exists():
                data = json.loads(MAIN_STATE_FILE.read_text(encoding="utf-8"))
                snap = data.get("macro_snapshot") if isinstance(data, dict) else None
                if isinstance(snap, dict):
                    return snap
        except Exception:
            pass
        return {}

    def _push_event(self, level: str, message: str) -> None:
        self.recent_events.insert(0, {
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        })
        if len(self.recent_events) > 50:
            del self.recent_events[50:]

    def set_risk_pct(self, risk_pct: float) -> float:
        with self._lock:
            self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
            self.risk_calculator.risk_pct = self.risk_pct
            self.architect.risk_pct = self.risk_pct
            self.committee.risk_pct = self.risk_pct
            return self.risk_pct

    def set_profile(self, profile: str) -> Dict[str, Any]:
        with self._lock:
            p = str(profile).lower()
            self.profile = p if p in SNIPER_PROFILES else "balanced"
            self.architect.profile = self.profile
            labels = {
                "conservative": "Conservador (Brecha >= 1.30σ · Score >= 84)",
                "balanced": "Balanceado Institucional (Brecha >= 1.05σ · Score >= 80)",
                "aggressive": "Agresivo Reactivo (Brecha >= 0.85σ · Score >= 76)",
            }
            self._push_event("SYSTEM", f"Perfil Francotirador cambiado a {labels[self.profile]}.")
            self._persist_state_locked()
            return {"profile": self.profile, "label": labels[self.profile]}

    def set_auto_trade(self, enabled: bool, risk_pct: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            self.auto_trade = bool(enabled)
            if risk_pct is not None:
                self.set_risk_pct(risk_pct)
            self._persist_state_locked()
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
            self._refresh_journal_locked(acct, sync_history=False)
            self._push_event("SYSTEM", f"Conectado a MT5 {target}. Radar Lead-Lag DXY+US10Y listo.")
            return True

    def disconnect(self) -> None:
        with self._lock:
            self._manual_disconnect = True
            self.connector.disconnect()
            self._push_event("SYSTEM", "MT5 desconectado.")

    def _refresh_journal_locked(self, acct: Dict[str, Any], *, sync_history: bool = False) -> List[Dict[str, Any]]:
        login = int(acct.get("login") or 0)
        mode_str = str(acct.get("mode", self.connector.active_mode))
        ccy_str = str(acct.get("currency", "USD"))
        closed: List[Dict[str, Any]] = []
        if sync_history and self.connector.is_connected:
            try:
                closed = self.journal.sync_mt5_history(self.connector)
            except Exception:
                closed = []
        try:
            self._cached_realized_pnl_today = self.journal.get_today_realized_pnl(account_login=login, account_mode=mode_str)
            self._cached_learning_summary = self.journal.get_summary(account_login=login, account_mode=mode_str, currency=ccy_str)
        except Exception:
            self._cached_realized_pnl_today = 0.0
            self._cached_learning_summary = {}
        return closed

    def pulse_guardian(self) -> Dict[str, Any]:
        """Vigila cada 300ms las posiciones abiertas de Oro del Francotirador para BE +1.35R y Cobro 1:2 / Runner."""
        t0 = time.perf_counter()
        with self._lock:
            if not self.connector.is_connected:
                return {"connected": False, "actions": []}
            actions = self.trade_manager.monitor_and_manage(
                self.connector,
                flow_by_symbol={self.last_tick.get("symbol", "XAUUSD").upper(): self.last_flow} if self.last_flow else None,
            )
            now_str = datetime.now().strftime("%H:%M:%S")
            for act in actions:
                self.guardian_actions.insert(0, {"timestamp": now_str, "message": act})
                self._push_event("GUARDIAN", act)
            if len(self.guardian_actions) > 30:
                del self.guardian_actions[30:]
            self.fast_cycles += 1
            self.last_pulse_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {"connected": True, "actions": actions, "pulse_ms": self.last_pulse_ms}

    def scan_lead_lag(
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
            all_positions = self.connector.get_open_positions()
            gold_positions = [p for p in all_positions if is_gold_symbol(p.get("symbol", ""))]
            login = int(acct.get("login") or 0)

            broker_sym = self.risk_calculator.resolve_symbol("XAUUSD") or "XAUUSD"
            tick = self.connector.get_symbol_tick(broker_sym)
            if not tick and broker_sym != "XAUUSD":
                tick = self.connector.get_symbol_tick("XAUUSD")
                if tick:
                    broker_sym = "XAUUSD"
            if not tick:
                return {"success": False, "status": "NO_TICK", "error": f"Sin cotización para {broker_sym}."}

            if tick.get("time_utc") and quote_freshness(tick["time_utc"])[0] != "Reciente":
                return {
                    "success": False,
                    "status": "STALE",
                    "symbol": broker_sym,
                    "error": "Mercado cerrado o cotización de Oro en pausa.",
                }

            df_m1 = self.connector.get_ohlcv(broker_sym, timeframe="M1", count=140)
            recent_ticks = self.connector.get_recent_ticks(broker_sym, count=150, lookback_sec=90)
            flow = self.flow_analyzer.analyze_ticks(broker_sym, tick, recent_ticks=recent_ticks, df_m1=df_m1)
            liq = self.liquidity_mapper.map_microstructure(
                self.connector,
                broker_sym,
                tick,
                tick_flow=flow,
                preloaded_frames={"m1": df_m1},
                account_login=login,
            )
            lead_lag = self.lead_lag_radar.compute_lead_lag(
                self.connector,
                broker_sym,
                df_m1,
                macro_snapshot=self.macro_snapshot,
                account_login=login,
            )

            # Detección instantánea (0ms) si una posición nuestra acaba de cerrarse por TP o SL entre dos pulsos
            cur_owned_tickets = {
                int(p.get("ticket", 0))
                for p in gold_positions
                if int(p.get("magic") or 0) == MAGIC_NUMBER_MACRO_SNIPER or str(p.get("comment") or "").startswith("MSN-")
            }
            prev_owned = self._prev_open_tickets_by_login.get(login, set())
            if prev_owned - cur_owned_tickets:
                closed_now = self._refresh_journal_locked(acct, sync_history=True)
                if closed_now:
                    last_tr = closed_now[-1]
                    self._last_exit_by_login[login] = {
                        "action": last_tr.get("action"),
                        "exit_price": last_tr.get("close_price"),
                        "mono": time.monotonic(),
                        "outcome": last_tr.get("outcome"),
                    }
            self._prev_open_tickets_by_login[login] = cur_owned_tickets

            event_ctx = self.event_reactor.evaluate_event_window(
                macro_snapshot=self.macro_snapshot,
                gold_m1=df_m1,
                tick=tick,
                tick_flow=flow,
                liq=liq,
                lead_lag=lead_lag,
            )

            # Si falta <= 3.5 min para el 2.º acto (ej. Conferencia de Prensa Fed 3:30 PM), proteger ganancias abiertas >= +0.55R
            if event_ctx.get("protect_open_profits_now") and gold_positions:
                for gp in gold_positions:
                    if int(gp.get("magic") or 0) == MAGIC_NUMBER_MACRO_SNIPER:
                        p_open = float(gp.get("price_open") or 0.0)
                        p_sl = float(gp.get("sl") or 0.0)
                        p_tp = float(gp.get("tp") or 0.0)
                        p_buy = str(gp.get("type", "")).upper() in ("BUY", "COMPRA", "0")
                        cur_px = float(tick.get("bid" if p_buy else "ask") or 0.0)
                        init_r = abs(p_open - p_sl) if (p_open > 0 and p_sl > 0) else 0.0
                        fav_r = (((cur_px - p_open) if p_buy else (p_open - cur_px)) / init_r) if init_r > 0 else 0.0
                        already_safe = (p_sl >= p_open) if p_buy else (0 < p_sl <= p_open)
                        if fav_r >= 0.55 and not already_safe:
                            safe_sl = round(p_open + (0.15 * init_r if p_buy else -0.15 * init_r), int(tick.get("digits", 2)))
                            if self.connector.modify_position(int(gp["ticket"]), sl=safe_sl, tp=p_tp):
                                self._push_event(
                                    "GUARDIAN",
                                    f"🛡️ [ESCUDO PRE-DISCURSO FED] #{gp['ticket']} asegurado en Break-Even ({safe_sl}) antes de {event_ctx.get('event_title')}.",
                                )

            raw_exit = self._last_exit_by_login.get(login)
            exec_m5_ts = int(self._last_exec_m5_ts_by_login.get(login, 0) or 0)
            last_exit_ctx = None
            if isinstance(raw_exit, dict) and raw_exit.get("mono"):
                last_exit_ctx = {
                    "action": raw_exit.get("action"),
                    "exit_price": raw_exit.get("exit_price"),
                    "age_sec": round(max(0.0, time.monotonic() - float(raw_exit["mono"])), 1),
                    "outcome": raw_exit.get("outcome"),
                    "m5_closed_ts": exec_m5_ts,
                }
            elif exec_m5_ts > 0:
                last_exit_ctx = {"m5_closed_ts": exec_m5_ts}

            from src.core.cfd_opus_coordinator import get_cfd_opus_coordinator
            from src.core.gold_l2_sensor import get_shared_gold_l2_snapshot

            l2_snap = get_shared_gold_l2_snapshot(allow_network=bool(self.auto_trade))
            opus_coord = get_cfd_opus_coordinator()
            opus_dir = opus_coord.get_active_directive(broker_sym)
            tick_enriched = {**tick, "gold_l2": l2_snap, "opus_directive": opus_dir}
            if self.auto_trade:
                opus_coord.maybe_enqueue_regime_audit(
                    symbol=broker_sym,
                    liq=liq,
                    dxy_context=lead_lag,
                    l2_snapshot=l2_snap,
                    account_mode=str(acct.get("mode") or "REAL"),
                )

            plan = self.architect.design_macro_entry(
                symbol=broker_sym,
                tick=tick_enriched,
                tick_flow=flow,
                liq=liq,
                lead_lag=lead_lag,
                account_summary=acct,
                action=forced_action,
                risk_pct=risk_pct if risk_pct is not None else self.risk_pct,
                profile=self.profile,
                last_exit_context=last_exit_ctx,
                event_context=event_ctx,
            )
            comm = self.committee.evaluate(
                symbol=broker_sym,
                tick=tick,
                lead_lag=lead_lag,
                liq_map=liq,
                entry_plan=plan,
                account=acct,
                open_positions=all_positions,
                realized_pnl_today=self._cached_realized_pnl_today,
                profile=self.profile,
            )

            self.last_tick = tick
            self.last_flow = flow
            self.last_microstructure = liq
            self.last_lead_lag = lead_lag
            self.last_event_context = event_ctx
            self.last_entry_plan = plan
            self.last_committee = comm
            self.scan_cycles += 1
            self.last_scan_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            should_auto = self.auto_trade if auto_execute is None else bool(auto_execute)
            execution = None
            if should_auto and forced_action is None and comm.get("approved") and plan.get("success"):
                can_fire, why_block = self._can_auto_fire(broker_sym, plan["action"], acct, all_positions)
                if can_fire:
                    execution = self._send_sniper_order_locked(broker_sym, plan["action"], plan, comm, acct)
                else:
                    self._push_event("SHIELD", why_block)

            self._persist_state_locked(account=acct, open_positions=gold_positions)
            return {
                "success": True,
                "broker_symbol": broker_sym,
                "tick": tick,
                "tick_flow": flow,
                "microstructure": liq,
                "lead_lag": lead_lag,
                "event_context": event_ctx,
                "entry_plan": plan,
                "committee": comm,
                "execution": execution,
                "scan_ms": self.last_scan_ms,
            }

    def _can_auto_fire(
        self,
        broker_sym: str,
        action: str,
        account: Dict[str, Any],
        all_positions: List[Dict[str, Any]],
    ) -> Tuple[bool, str]:
        ro_blk, ro_msg = _is_daily_rollover_blackout(broker_sym)
        if ro_blk:
            return False, ro_msg

        login = int(account.get("login") or 0)
        cd_key = (login, action.upper())
        now_mono = time.monotonic()
        until = self._entry_cooldowns.get(cd_key, 0.0)
        if now_mono < until:
            return False, f"Enfriamiento Francotirador activo ({int(until - now_mono)}s restantes)."

        # Doble Cupo VIP Oro (hasta 2 entradas especiales en XAUUSD en la misma dirección) + Escudo USD <= 2
        cap_msg = non_gold_capacity_veto("XAUUSD", all_positions, 4)
        if cap_msg:
            return False, cap_msg

        ref_px = float((self.last_tick or {}).get("ask" if action.upper() == "BUY" else "bid") or 0.0)
        is_real_acct = (
            str(account.get("mode", "")).upper() == "REAL"
            or str(account.get("currency", "")).upper() == "USC"
        )
        dup_msg = gold_or_duplicate_symbol_veto(
            "XAUUSD",
            action,
            all_positions,
            current_price=ref_px,
            caller_magic=MAGIC_NUMBER_MACRO_SNIPER,
            require_risk_free=is_real_acct,
        )
        if dup_msg:
            return False, dup_msg

        corr_msg = usd_correlation_veto("XAUUSD", action, all_positions)
        if corr_msg:
            return False, corr_msg

        ks_ok, ks_msg = self.committee.risk_guardian.check_daily_kill_switch(
            account, realized_pnl_today=self._cached_realized_pnl_today
        )
        if not ks_ok:
            return False, ks_msg
        return True, "OK"

    def _send_sniper_order_locked(
        self,
        broker_symbol: str,
        action: str,
        entry_plan: Dict[str, Any],
        committee_res: Dict[str, Any],
        account: Dict[str, Any],
    ) -> Dict[str, Any]:
        from src.core.cfd_gold_arbitrator import (
            confirm_gold_m5_fill,
            evaluate_opus_circuit_breaker,
            release_gold_m5_claim,
            try_claim_gold_m5_slot,
        )

        lot = float(committee_res.get("approved_lot") or entry_plan.get("recommended_lot") or 0.0)
        sl = float(entry_plan["optimal_sl"])
        tp = float(entry_plan["optimal_tp"])
        login_mac = int(account.get("login") or 0)
        m5_ts = int(entry_plan.get("m5_closed_ts") or 0)
        m5_age = float((self.last_microstructure or {}).get("m5_age_sec") or 1.0)

        cb = evaluate_opus_circuit_breaker(
            account=account,
            tick=self.last_tick or {"bid": float(entry_plan.get("entry_price") or 0.0), "ask": float(entry_plan.get("entry_price") or 0.0)},
            candidate_signal=entry_plan,
        )
        if cb.get("blocked"):
            self._push_event("SHIELD", cb["reason_es"])
            return {"success": False, "error": cb["reason_es"], "shadow_only": bool(cb.get("shadow_only"))}
        if float(cb.get("risk_multiplier", 1.0)) < 1.0:
            v_step = float((entry_plan.get("lot_details") or {}).get("volume_step", 0.01) or 0.01)
            v_min = float((entry_plan.get("lot_details") or {}).get("volume_min", 0.01) or 0.01)
            lot = round(max(v_min, int((lot * float(cb["risk_multiplier"])) / v_step) * v_step), 2)

        claim = try_claim_gold_m5_slot(
            account_login=login_mac,
            m5_closed_ts=m5_ts,
            bot_id="MACRO_8030",
            m5_age_sec=m5_age,
        )
        if not claim.get("allowed"):
            self._push_event("SHIELD", claim["reason_es"])
            return {"success": False, "error": claim["reason_es"]}

        is_runner = bool(entry_plan.get("runner_potential", False))
        score = int(committee_res.get("macro_score", 82) or 82)
        comment = f"{'MSN-R' if is_runner else 'MSN-D'}-{score}"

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
                magic=MAGIC_NUMBER_MACRO_SNIPER,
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
            release_gold_m5_claim(login_mac, m5_ts, "MACRO_8030")
            err = order_res.get("error", "Error enviando orden Macro Sniper a MT5.")
            self._push_event("ERROR", f"{broker_symbol} {action} falló: {err}")
            return {"success": False, "error": err}
        confirm_gold_m5_fill(login_mac, m5_ts, "MACRO_8030")

        ticket = int(order_res["ticket"])
        login = int(account.get("login") or 0)
        if int(entry_plan.get("m5_closed_ts") or 0) > 0:
            self._last_exec_m5_ts_by_login[login] = int(entry_plan["m5_closed_ts"])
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
            self.journal.record_entry_snapshot(
                position_id=ticket,
                account_login=login,
                account_mode=str(account.get("mode", self.connector.active_mode)),
                currency=str(account.get("currency", "USD")),
                symbol=broker_symbol,
                action=action,
                volume=float(order_res.get("volume", lot)),
                entry_price=float(order_res.get("price", entry_plan["entry_price"])),
                executor_tag=comment,
                regime=str(entry_plan.get("divergence_state", "MACRO_LEAD_LAG")),
                session=detect_market_session().get("session", "DESCONOCIDA"),
                context={
                    "setup": entry_plan.get("setup_name"),
                    "lead_lag_gap_sigma": entry_plan.get("lead_lag_gap_sigma"),
                    "macro_fair_pressure": entry_plan.get("macro_fair_pressure"),
                },
            )
        except Exception:
            pass

        # Solo micro-seguro técnico de 12s anti-duplicado de tick (el desbloqueo post-TP / post-SL es 100% por confirmación real)
        self._entry_cooldowns[(login, action.upper())] = time.monotonic() + 12.0
        msg = (
            f"🎯 [MACRO SNIPE #{ticket}] {broker_symbol} {action} {order_res.get('volume', lot)} lotes "
            f"(<= {self.risk_pct:.2f}%) | Setup {entry_plan.get('setup_name')} | SL {sl} | TP {tp}."
        )
        self._push_event("EXECUTION", msg)
        append_sniper_chat("Francotirador Macro", msg)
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
            "comment": comment,
        }

    def execute_sniper(self, action: str = "AUTO", risk_pct: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            if not self.connector.is_connected:
                return {"success": False, "error": "Conecta primero MetaTrader 5."}
            req_act = action.upper() if action and action.upper() in ("BUY", "SELL") else None
            scan = self.scan_lead_lag(
                forced_action=req_act,
                risk_pct=risk_pct if risk_pct is not None else self.risk_pct,
                auto_execute=False,
            )
            if not scan.get("success"):
                return scan
            plan = scan["entry_plan"]
            comm = scan["committee"]
            if not plan.get("success"):
                return {"success": False, "error": plan.get("error", "Sin divergencia macro válida.")}
            if not comm.get("risk_approved"):
                return {"success": False, "error": comm.get("risk_reason", "Rechazado por RiskGuardian.")}
            if comm.get("veto_reasons"):
                return {"success": False, "error": comm["veto_reasons"][0]}
            if req_act is None and not comm.get("approved"):
                return {"success": False, "error": comm.get("executive_summary", "Score insuficiente.")}

            acct = self.connector.get_account_summary() or {}
            all_pos = self.connector.get_open_positions()
            can_fire, why = self._can_auto_fire(scan["broker_symbol"], plan["action"], acct, all_pos)
            if not can_fire:
                return {"success": False, "error": why}
            return self._send_sniper_order_locked(scan["broker_symbol"], plan["action"], plan, comm, acct)

    def close_gold_positions(self, ticket: Optional[int] = None) -> Dict[str, Any]:
        with self._lock:
            if not self.connector.is_connected:
                return {"success": False, "message": "MT5 no conectado."}
            positions = self.connector.get_open_positions()
            if ticket is not None:
                match = next((p for p in positions if int(p.get("ticket", 0)) == int(ticket)), None)
                if not match:
                    return {"success": False, "message": f"Posición #{ticket} no encontrada."}
                if not is_gold_symbol(match.get("symbol", "")):
                    return {"success": False, "message": GOLD_SNIPER_ONLY_MSG}
                try:
                    ok = self.connector.close_position(int(ticket), magic=MAGIC_NUMBER_MACRO_SNIPER)
                except TypeError:
                    ok = self.connector.close_position(int(ticket))
                return {"success": ok, "ticket": ticket, "message": f"Posición #{ticket} cerrada." if ok else "No se pudo cerrar."}

            gold_pos = [p for p in positions if is_gold_symbol(p.get("symbol", ""))]
            closed = 0
            for p in gold_pos:
                try:
                    ok = self.connector.close_position(int(p["ticket"]), magic=MAGIC_NUMBER_MACRO_SNIPER)
                except TypeError:
                    ok = self.connector.close_position(int(p["ticket"]))
                if ok:
                    closed += 1
            return {"success": True, "closed": closed, "message": f"Cerradas {closed} posiciones de Oro."}

    def get_chart_payload(self, timeframe: str = "M5") -> Dict[str, Any]:
        with self._lock:
            if not self.connector.is_connected:
                return {"connected": False, "candles": [], "levels": {}, "lead_lag_curve": self.last_lead_lag.get("lead_lag_curve", {})}
            broker_sym = self.risk_calculator.resolve_symbol("XAUUSD") or "XAUUSD"
            tf = timeframe.upper() if timeframe.upper() in ("M1", "M5", "M15", "H1") else "M5"
            df = self.connector.get_ohlcv(broker_sym, timeframe=tf, count=100)
            if df is None or len(df) == 0:
                return {"connected": True, "symbol": broker_sym, "candles": [], "levels": {}, "lead_lag_curve": {}}
            c = df["close"].astype(float)
            h = df["high"].astype(float)
            l = df["low"].astype(float)
            v_col = "volume" if "volume" in df.columns else ("tick_volume" if "tick_volume" in df.columns else None)
            vol = df[v_col].astype(float).clip(lower=1.0) if v_col else c * 0 + 1.0
            out = df.copy()
            out["ema9"] = ta.trend.ema_indicator(c, window=9)
            out["ema21"] = ta.trend.ema_indicator(c, window=21)
            typ = (h + l + c) / 3.0
            out["vwap"] = (typ * vol).cumsum() / vol.cumsum()
            ev_box = (self.last_event_context or {}).get("box") or {}
            levels = {
                "entry_price": self.last_entry_plan.get("entry_price"),
                "optimal_sl": self.last_entry_plan.get("optimal_sl"),
                "target_1_to_2": self.last_entry_plan.get("target_1_to_2"),
                "optimal_tp": self.last_entry_plan.get("optimal_tp"),
                "pdh": self.last_microstructure.get("pdh"),
                "pdl": self.last_microstructure.get("pdl"),
                "pre_news_high": ev_box.get("high"),
                "pre_news_low": ev_box.get("low"),
            }
            return {
                "connected": True,
                "symbol": broker_sym,
                "timeframe": tf,
                "candles": out.to_dict(orient="records"),
                "levels": levels,
                "lead_lag_curve": self.last_lead_lag.get("lead_lag_curve", {}),
            }

    def _persist_state_locked(
        self,
        *,
        account: Optional[Dict[str, Any]] = None,
        open_positions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        acct = account if account is not None else (self.connector.get_account_summary() if self.connector.is_connected else {})
        raw_pos = open_positions if open_positions is not None else (
            [p for p in self.connector.get_open_positions() if is_gold_symbol(p.get("symbol", ""))]
            if self.connector.is_connected
            else []
        )
        state = {
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "connected": bool(self.connector.is_connected and acct),
            "mode": acct.get("mode", self.connector.active_mode),
            "profile": self.profile,
            "auto_trade": self.auto_trade,
            "risk_pct": self.risk_pct,
            "account": acct,
            "open_positions": raw_pos,
            "managed_positions": self.trade_manager.load_managed_positions(),
            "telemetry": {
                "scan_cycles": self.scan_cycles,
                "fast_cycles": self.fast_cycles,
                "last_scan_ms": self.last_scan_ms,
                "last_pulse_ms": self.last_pulse_ms,
            },
            "session": detect_market_session(),
            "lead_lag": self.last_lead_lag,
            "event_context": self.last_event_context,
            "microstructure": self.last_microstructure,
            "entry_plan": self.last_entry_plan,
            "committee": self.last_committee,
            "guardian_actions": self.guardian_actions[:20],
            "recent_events": self.recent_events[:30],
            "learning_summary": self._cached_learning_summary,
        }
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(_json_clean(state), indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_file)
        except Exception:
            pass
        return state

    def get_snapshot(self, timeframe: str = "M5") -> Dict[str, Any]:
        with self._lock:
            snap = self._persist_state_locked()
            snap["chart"] = self.get_chart_payload(timeframe=timeframe)
            snap["chat_history"] = load_sniper_chat(limit=30)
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
                        self.set_risk_pct(float(prev["risk_pct"]))
                    if prev.get("profile") in SNIPER_PROFILES:
                        self.profile = str(prev["profile"])
                        self.architect.profile = self.profile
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
                            f"[SEGURIDAD MACRO] Auto-Trade guardado en {prev_mode} pero el terminal visible es "
                            f"{self.connector.active_mode}: se acopla en modo observación (Auto-Trade OFF).",
                            flush=True,
                        )
                    try:
                        self.scan_lead_lag(auto_execute=False)
                    except Exception:
                        pass
                    return True
        return False

    def _guardian_loop(self) -> None:
        while not self._stop_event.wait(0.30):
            try:
                if self.connector.is_connected:
                    self.pulse_guardian()
            except Exception:
                logging.exception("Error en guardián Macro Sniper")

    def _radar_loop(self) -> None:
        while not self._stop_event.wait(2.0):
            try:
                if not self.connector.is_connected and not self._manual_disconnect:
                    now_m = time.monotonic()
                    if now_m - self._last_auto_attach_mono >= 4.0:
                        self._last_auto_attach_mono = now_m
                        self.try_auto_connect_visible_terminal()
                if self.connector.is_connected:
                    self.scan_lead_lag()
            except Exception:
                logging.exception("Error en radar Lead-Lag 2s")

    def _macro_feed_loop(self) -> None:
        macro_eng = MacroNewsEngine(cache_ttl_seconds=45) if MacroNewsEngine is not None else None
        while not self._stop_event.wait(30.0):
            try:
                if macro_eng is not None:
                    snap = macro_eng.get_macro_snapshot("XAUUSD")
                    if isinstance(snap, dict):
                        self.macro_snapshot = snap
                if self.connector.is_connected:
                    with self._lock:
                        acct = self.connector.get_account_summary() or {}
                        closed = self._refresh_journal_locked(acct, sync_history=True)
                        if closed:
                            last_tr = closed[-1]
                            self._last_exit_by_login[int(acct.get("login") or 0)] = {
                                "action": last_tr.get("action"),
                                "exit_price": last_tr.get("close_price"),
                                "mono": time.monotonic(),
                                "outcome": last_tr.get("outcome"),
                            }
            except Exception:
                logging.exception("Error actualizando feed macro / DuckDB en Macro Sniper")

    def start_background_threads(self) -> None:
        if self._threads:
            return
        self._stop_event.clear()
        for name, fn in (
            ("sniper-guardian", self._guardian_loop),
            ("sniper-lead-lag-radar", self._radar_loop),
            ("sniper-macro-feed", self._macro_feed_loop),
        ):
            th = threading.Thread(target=fn, name=name, daemon=True)
            th.start()
            self._threads.append(th)

    def stop_background_threads(self) -> None:
        self._stop_event.set()
        self._threads.clear()
