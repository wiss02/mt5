"""
Orquestador Central 24/7 de Nexus Bybit v5 (`BybitQuantumOrchestrator`).
Une:
- Lazo rápido de gestión de posiciones (`Break-Even +1.35R` y `Candado Real 1:2`) cada 1.5 s.
- Escáner paralelo de las 10 monedas líquidas (`ThreadPoolExecutor`) con Libro Nivel 2, Cinta y Klines.
- Encolado asíncrono al Enjambre de Agentes IA (`AmbushSwarmAI`) para pre-armar emboscadas.
- Disparo instantáneo `< 50 ms` con Doble Cerradura `<= 2.0%` (comisiones Bybit incluidas y Modo Espejo).
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.bybit_desk.ambush_swarm_ai import AmbushSwarmAI
from src.bybit_desk.connector_v5 import BybitV5Connector, DEFAULT_BYBIT_UNIVERSE
from src.bybit_desk.quantum_orderbook_engine import QuantumOrderBookEngine
from src.bybit_desk.risk_and_trade_manager import BybitCleanTradeManager, BybitRiskGuardian

ROOT = Path(__file__).resolve().parents[2]
BYBIT_STATE_FILE = ROOT / "data" / "bybit_desk_state.json"


def _json_clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _json_clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_clean(v) for v in value]
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class BybitQuantumOrchestrator:
    """Coordinador autónomo 24/7 para Futuros Perpetuos USDT en Bybit V5."""

    def __init__(
        self,
        *,
        connector: Optional[BybitV5Connector] = None,
        symbols: Optional[List[str]] = None,
        risk_pct: float = 2.0,
        auto_trade: bool = False,
        mirror_capital_usdt: Optional[float] = 100.0,
        max_leverage: float = 4.0,
        state_file: Path = BYBIT_STATE_FILE,
    ):
        self._lock = threading.RLock()
        self.connector = connector or BybitV5Connector()
        self.core_symbols: List[str] = list(symbols or DEFAULT_BYBIT_UNIVERSE)
        self.symbols: List[str] = list(self.core_symbols)
        self.dynamic_discovery: bool = (symbols is None)
        self.total_exchange_markets: int = 0
        self._last_universe_refresh_mono: float = 0.0
        self.risk_pct: float = min(2.0, max(0.25, float(risk_pct)))
        self.auto_trade: bool = bool(auto_trade)
        self.mirror_capital_usdt: Optional[float] = mirror_capital_usdt
        self.max_leverage: float = max(1.0, min(10.0, float(max_leverage)))
        self.state_file = Path(state_file)

        self.quantum_engine = QuantumOrderBookEngine()
        self.risk_guardian = BybitRiskGuardian(
            max_risk_pct=self.risk_pct,
            max_leverage=self.max_leverage,
        )
        self.trade_manager = BybitCleanTradeManager()
        self.ambush_swarm = AmbushSwarmAI()
        # Por defecto opera en Modo Matemático Cuántico Puro v5+ (estilo 8040 Oro: 0 ms, 0 tokens, Libro L2 en vivo)
        self.ambush_swarm.enabled = False

        # Caché ligero para velas M15 y H1 (refrescadas cada 35s para no saturar API pública)
        self._htf_cache: Dict[Tuple[str, str], Tuple[float, pd.DataFrame]] = {}
        self._symbol_cooldown_until: Dict[str, float] = {}
        self._notif_seq: int = int(time.time() * 10) % 1_000_000
        self._notif_cooldown: Dict[Tuple[str, str], float] = {}

        self.last_wallet: Dict[str, Any] = {}
        self.last_positions: List[Dict[str, Any]] = []
        self.last_closed_pnl: List[Dict[str, Any]] = []
        self.last_radar: List[Dict[str, Any]] = []
        self.recent_events: List[Dict[str, Any]] = []
        self.live_notifications: List[Dict[str, Any]] = []
        self.guardian_actions: List[Dict[str, Any]] = []
        self.scan_cycles: int = 0
        self.fast_cycles: int = 0
        self.last_scan_ms: float = 0.0
        self.last_error: str = ""

        self._stop_event = threading.Event()
        self._threads: List[threading.Thread] = []

    def push_event(self, level: str, message: str, symbol: str = "") -> None:
        with self._lock:
            self.recent_events.insert(0, {
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "symbol": symbol,
                "message": message,
            })
            del self.recent_events[60:]

    def push_notification(
        self,
        *,
        notif_type: str,
        severity: str,
        symbol: str,
        title: str,
        message: str,
        cooldown_sec: float = 95.0,
    ) -> None:
        """Emite una notificación en tiempo real (con ID único incremental para Toast + Audio + Desktop Notification)."""
        now_m = time.monotonic()
        cd_key = (symbol.upper(), notif_type.upper())
        with self._lock:
            if cooldown_sec > 0 and now_m < self._notif_cooldown.get(cd_key, 0.0):
                return
            self._notif_cooldown[cd_key] = now_m + cooldown_sec
            self._notif_seq += 1
            item = {
                "id": self._notif_seq,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "type": notif_type,
                "severity": severity,
                "symbol": symbol.upper(),
                "title": title,
                "message": message,
            }
            self.live_notifications.insert(0, item)
            del self.live_notifications[35:]

    def connect(self, mode: Optional[str] = None) -> bool:
        with self._lock:
            ok = self.connector.connect(mode)
            if ok:
                self.last_error = ""
                self.last_wallet = self.connector.get_wallet_summary()
                self.last_positions = self.connector.get_open_positions()
                self.last_closed_pnl = self.connector.get_closed_pnl(limit=30)
                self.push_event(
                    "SYSTEM",
                    f"Conectado a Bybit V5 ({self.connector.active_mode}) | Saldo: {self.last_wallet.get('equity', 0):.2f} USDT.",
                )
            else:
                self.last_error = self.connector.last_error_message
            self._persist_state_locked()
            return ok

    def set_controls(
        self,
        *,
        auto_trade: Optional[bool] = None,
        risk_pct: Optional[float] = None,
        mirror_capital_usdt: Optional[float] = -1.0,
        ai_ambush_enabled: Optional[bool] = None,
        ai_provider_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if auto_trade is not None:
                self.auto_trade = bool(auto_trade)
            if risk_pct is not None:
                self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
                self.risk_guardian.max_risk_pct = self.risk_pct
            if mirror_capital_usdt != -1.0:
                val = float(mirror_capital_usdt or 0.0)
                self.mirror_capital_usdt = val if val > 0 else None
            if ai_ambush_enabled is not None:
                self.ambush_swarm.enabled = bool(ai_ambush_enabled)
            if ai_provider_mode in ("GEMINI_ONLY", "HYBRID_CLAUDE"):
                self.ambush_swarm.ai_provider_mode = ai_provider_mode
            self._persist_state_locked()
            return {
                "auto_trade": self.auto_trade,
                "risk_pct": self.risk_pct,
                "mirror_capital_usdt": self.mirror_capital_usdt,
                "ai_ambush_enabled": self.ambush_swarm.enabled,
                "ai_provider_mode": self.ambush_swarm.ai_provider_mode,
            }

    def _get_cached_klines(self, symbol: str, tf: str, ttl_sec: float = 35.0) -> Optional[pd.DataFrame]:
        now = time.monotonic()
        key = (symbol, tf)
        cached = self._htf_cache.get(key)
        if cached and (now - cached[0]) < ttl_sec:
            return cached[1]
        df = self.connector.get_klines_df(symbol, tf, limit=110)
        if df is not None and not df.empty:
            self._htf_cache[key] = (now, df)
        return df

    def _scan_single_symbol(self, sym: str, ticker: Dict[str, Any]) -> Dict[str, Any]:
        df_m5 = self.connector.get_klines_df(sym, "M5", limit=110)
        df_m15 = self._get_cached_klines(sym, "M15", ttl_sec=35.0)
        df_h1 = self._get_cached_klines(sym, "H1", ttl_sec=90.0)
        ob = self.connector.get_orderbook_l2(sym, limit=50)
        tf = self.connector.get_recent_trade_flow(sym, limit=70)
        return self.quantum_engine.analyze_market(
            symbol=sym,
            ticker=ticker,
            df_m5=df_m5,
            df_m15=df_m15,
            df_h1=df_h1,
            orderbook=ob,
            trade_flow=tf,
            max_leverage=self.max_leverage,
        )

    def _compute_today_realized_pnl(self, closed_rows: List[Dict[str, Any]]) -> float:
        today_utc = datetime.now(timezone.utc).date()
        tot = 0.0
        for r in closed_rows:
            ts_ms = int(r.get("updated_time_ms") or r.get("created_time_ms") or 0)
            if ts_ms > 0:
                dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).date()
                if dt == today_utc:
                    tot += float(r.get("closed_pnl") or 0.0)
        return round(tot, 4)

    def pulse_fast_guardian(self) -> Dict[str, Any]:
        """Lazo rápido (1.5 s): vigila posiciones abiertas y aplica Break-Even + Candado 1:2."""
        if not self.connector.is_connected:
            return {"connected": False, "actions": []}
        positions = self.connector.get_open_positions()
        tickers = self.connector.get_batch_tickers(self.symbols) if positions else {}
        acts = self.trade_manager.monitor_and_manage(self.connector, positions, tickers=tickers)
        with self._lock:
            self.last_positions = positions
            self.fast_cycles += 1
            for a in acts:
                self.guardian_actions.insert(0, {"timestamp": datetime.now().strftime("%H:%M:%S"), "message": a})
                self.push_event("GUARDIAN", a)
                self.push_notification(
                    notif_type="GUARDIAN",
                    severity="EXECUTION",
                    symbol="BYBIT",
                    title="🛡️ Candado Cuántico 1:2 / Break-Even",
                    message=a,
                    cooldown_sec=5.0,
                )
            del self.guardian_actions[40:]
        return {"connected": True, "open_count": len(positions), "actions": acts}

    def scan_universe(self) -> Dict[str, Any]:
        """Escanea en paralelo las 10 monedas, alimenta Emboscadas IA y ejecuta gatillos autorizados."""
        t0 = time.perf_counter()
        if not self.connector.is_connected:
            self.connect()

        wallet = self.connector.get_wallet_summary() if self.connector.is_connected else {}
        positions = self.connector.get_open_positions() if self.connector.is_connected else []
        closed_pnl = self.connector.get_closed_pnl(limit=35) if self.connector.is_connected else []
        today_pnl = self._compute_today_realized_pnl(closed_pnl)

        # Leer TODOS los ~450+ contratos perpetuos USDT de Bybit en 1 sola petición para cazar explosiones en vivo
        all_tickers = self.connector.get_batch_tickers(None)
        if all_tickers:
            self.total_exchange_markets = len(all_tickers)
            if self.dynamic_discovery and (time.monotonic() - self._last_universe_refresh_mono) >= 45.0:
                specs = self.connector.load_instrument_specs(force=False)
                open_syms = [p["symbol"] for p in positions]
                base_set = list(dict.fromkeys(open_syms + self.core_symbols))
                # Buscar las 8 monedas extra con mayor actividad explosiva (Volumen 24h >= $22M y spread <= 8.5 bps)
                hot_candidates = []
                for s_k, tk_v in all_tickers.items():
                    if s_k in base_set or not s_k.endswith("USDT"):
                        continue
                    if specs and s_k not in specs:
                        continue
                    vol24 = float(tk_v.get("turnover_24h_usd") or 0.0)
                    sp_bps = float(tk_v.get("spread_bps") or 99.0)
                    chg = abs(float(tk_v.get("change_24h_pct") or 0.0))
                    if vol24 >= 22_000_000.0 and sp_bps <= 8.5:
                        heat_rank = chg * math.log10(max(10.0, vol24 / 1_000_000.0))
                        hot_candidates.append((heat_rank, s_k))
                hot_candidates.sort(reverse=True)
                extra_hot = [s_k for _, s_k in hot_candidates[:8]]
                self.symbols = (base_set + extra_hot)[:18]
                self._last_universe_refresh_mono = time.monotonic()

        tickers = {s: all_tickers[s] for s in self.symbols if s in all_tickers} if all_tickers else self.connector.get_batch_tickers(self.symbols)

        dossiers: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = {
                pool.submit(self._scan_single_symbol, sym, tickers.get(sym, {})): sym
                for sym in self.symbols
                if sym in tickers
            }
            for fut in concurrent.futures.as_completed(futs):
                try:
                    res = fut.result()
                    if res.get("success"):
                        dossiers.append(res)
                except Exception:
                    pass

        dossiers.sort(key=lambda r: (-int(r.get("quant_score") or 0), r.get("symbol", "")))

        wallet_eq = float(wallet.get("equity") or 0.0)
        eff_cap = self.risk_guardian.resolve_effective_capital(wallet_eq, self.mirror_capital_usdt)

        # Evaluar dimensionamiento real <= 2.0% y estado de emboscada IA para cada moneda
        executions: List[Dict[str, Any]] = []
        top_for_ai: List[Dict[str, Any]] = []

        for d in dossiers:
            sym = d["symbol"]
            act = d["candidate_action"]
            spec = self.connector.get_symbol_spec(sym) or {}
            eff_kelly_risk = min(self.risk_pct, float(d.get("kelly_risk_pct") or self.risk_pct)) if float(d.get("kelly_risk_pct") or 0) > 0 else self.risk_pct

            for al in (d.get("realtime_alerts") or []):
                self.push_notification(
                    notif_type=str(al.get("type") or "L2_ALERT"),
                    severity=str(al.get("severity") or "INFO"),
                    symbol=sym,
                    title=str(al.get("title") or sym),
                    message=str(al.get("message") or ""),
                    cooldown_sec=95.0,
                )

            if act in ("LONG", "SHORT") and spec and wallet_eq > 0:
                sizing = self.risk_guardian.size_and_validate(
                    symbol=sym,
                    action=act,
                    entry_price=float(d["entry_price"]),
                    sl_price=float(d["sl_price"]),
                    tp_price=float(d["tp_price"]),
                    spec=spec,
                    wallet_equity=wallet_eq,
                    open_positions=positions,
                    requested_risk_pct=eff_kelly_risk,
                    mirror_capital_usdt=self.mirror_capital_usdt,
                    realized_pnl_today=today_pnl,
                )
            else:
                sizing = {"approved": False, "reason": d.get("veto_es") or "En espera.", "qty": 0.0}

            d["risk_sizing"] = sizing
            auth = self.ambush_swarm.check_instant_execution_authorization(d)
            d["ambush_auth"] = auth

            if d.get("math_approved") and sizing.get("approved") and not d.get("is_accumulation_chop"):
                top_for_ai.append(d)

            # Disparo instantáneo si Auto-Trade está encendido, riesgo <= 2% aprobado y Emboscada IA autorizada
            if (
                self.auto_trade
                and self.connector.is_connected
                and d.get("math_approved")
                and sizing.get("approved")
                and auth.get("authorized")
                and time.monotonic() >= self._symbol_cooldown_until.get(sym, 0.0)
            ):
                exec_res = self._execute_dossier(
                    dossier=d,
                    tp_ratio_override=auth.get("tp_ratio"),
                    tag_source=f"{auth.get('source', 'AMBUSH')}-{auth.get('confidence', d['quant_score'])}",
                    wallet_eq=wallet_eq,
                    open_positions=positions,
                    today_pnl=today_pnl,
                )
                if exec_res.get("success"):
                    executions.append(exec_res)
                    positions = self.connector.get_open_positions()
                    self.ambush_swarm.consume_ambush(sym)

        # Enviar la mejor candidata limpia al hilo asíncrono del Enjambre IA para armar Emboscada
        for cand in top_for_ai[:2]:
            def _on_card(card: Dict[str, Any]) -> None:
                st = card.get("status")
                icon = "🎯" if st == "AMBUSH_ARMED" else "🛡️"
                self.push_event(
                    "AMBUSH" if st == "AMBUSH_ARMED" else "VETO",
                    f"{icon} [{st} · {card.get('symbol')} {card.get('action')} · {card.get('confidence')}%] "
                    f"Zona [{card.get('ambush_zone_low')} – {card.get('ambush_zone_high')}] | {card.get('commander_thesis')}",
                    symbol=str(card.get("symbol") or ""),
                )

            if self.ambush_swarm.enqueue_ambush_audit(cand, on_done=_on_card):
                break

        if not self.ambush_swarm.busy_symbol and dossiers:
            lead = dossiers[0]
            chop_cnt = sum(1 for x in dossiers if x.get("is_accumulation_chop"))
            self.ambush_swarm.push_thought(
                "Motor Cuántico L2 v5+",
                "🧮",
                lead["symbol"],
                f"Pulso #{self.scan_cycles + 1}: líder {lead['symbol']} ({lead['candidate_action']} · Score {lead['quant_score']}) "
                f"| Stoikov OFI {lead.get('ofi_pct', 0):+.1f}% · VPIN {lead.get('vpin', 0):.2f} · Hawkes {lead.get('hawkes_intensity', 1):.1f}x "
                f"· Hurst {lead['hurst']} · Kolmogorov {(lead.get('win_prob', 0)*100):.1f}% ({lead.get('expected_net_r', 0):+.2f}R) | {chop_cnt} cajón(es) filtrado(s).",
            )

        with self._lock:
            self.last_wallet = wallet
            self.last_positions = positions
            self.last_closed_pnl = closed_pnl
            self.last_radar = dossiers
            self.scan_cycles += 1
            self.last_scan_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            snap = self._persist_state_locked(effective_capital=eff_cap, today_pnl=today_pnl)
            snap["executions"] = executions
            return snap

    def _execute_dossier(
        self,
        *,
        dossier: Dict[str, Any],
        tp_ratio_override: Optional[float],
        tag_source: str,
        wallet_eq: float,
        open_positions: List[Dict[str, Any]],
        today_pnl: float,
    ) -> Dict[str, Any]:
        sym = dossier["symbol"]
        act = dossier["candidate_action"]
        entry_px = float(dossier["entry_price"])
        sl_px = float(dossier["sl_price"])
        sl_dist = abs(entry_px - sl_px)
        tp_r = float(tp_ratio_override or dossier.get("tp_ratio") or 2.08)
        tp_px = (entry_px + sl_dist * tp_r) if act == "LONG" else (entry_px - sl_dist * tp_r)

        spec = self.connector.get_symbol_spec(sym)
        if not spec:
            return {"success": False, "error": f"Sin especificación de contrato para {sym}."}

        eff_kelly_risk = min(self.risk_pct, float(dossier.get("kelly_risk_pct") or self.risk_pct)) if float(dossier.get("kelly_risk_pct") or 0) > 0 else self.risk_pct
        sizing = self.risk_guardian.size_and_validate(
            symbol=sym,
            action=act,
            entry_price=entry_px,
            sl_price=sl_px,
            tp_price=tp_px,
            spec=spec,
            wallet_equity=wallet_eq,
            open_positions=open_positions,
            requested_risk_pct=eff_kelly_risk,
            mirror_capital_usdt=self.mirror_capital_usdt,
            realized_pnl_today=today_pnl,
        )
        if not sizing.get("approved"):
            return {"success": False, "error": sizing.get("reason", "Bloqueado por Guardián <= 2%.")}

        link_id = f"NX5-{sym[:6]}-{int(time.time() * 1000) % 10_000_000}"
        res = self.connector.place_linear_order(
            symbol=sym,
            action=act,
            qty=float(sizing["qty"]),
            sl_price=float(sizing["sl_price"]),
            tp_price=float(sizing["tp_price"]),
            order_link_id=link_id,
            max_leverage=int(self.max_leverage),
        )
        if res.get("success"):
            self._symbol_cooldown_until[sym] = time.monotonic() + 90.0
            self.trade_manager.register_entry(
                mode=self.connector.active_mode,
                symbol=sym,
                action=act,
                entry_price=entry_px,
                sl_price=float(res["sl"]),
                tp_price=float(res["tp"]),
                trade_style=str(dossier.get("trade_style") or "DIRECT_1_TO_2"),
                is_counter_trend=bool(dossier.get("is_counter_trend")),
            )
            exec_msg = (
                f"🚀 [{tag_source}] {sym} {act} {sizing['qty_str']} (${sizing['notional_usd']} · {sizing['effective_leverage']}x) "
                f"| SL {res['sl']} | TP {res['tp']} | Kelly {sizing['actual_risk_pct']}% (${sizing['actual_risk_usdt']} c/comisión)."
            )
            self.push_event("EXECUTION", exec_msg, symbol=sym)
            self.push_notification(
                notif_type="EXECUTION",
                severity="EXECUTION",
                symbol=sym,
                title=f"🚀 ORDEN EJECUTADA EN BYBIT · {sym} {act}",
                message=exec_msg,
                cooldown_sec=2.0,
            )
        else:
            self.push_event("ERROR", f"Rechazo Bybit en {sym}: {res.get('error')}", symbol=sym)
        return res

    def execute_manual_order(self, symbol: str, action: Optional[str] = None) -> Dict[str, Any]:
        """Ejecuta una orden manual desde la Sala Web 8050 pasando por la Doble Cerradura <= 2.0%."""
        with self._lock:
            sym = (symbol or "").strip().upper()
            target = next((d for d in self.last_radar if d.get("symbol") == sym), None)
            if not target:
                tickers = self.connector.get_batch_tickers([sym])
                if sym not in tickers:
                    return {"success": False, "error": f"Símbolo {sym} no disponible."}
                target = self._scan_single_symbol(sym, tickers[sym])
            if not target or not target.get("success"):
                return {"success": False, "error": f"No hay lectura válida para {sym}."}

            chosen_act = (action or target.get("candidate_action") or "").upper()
            if chosen_act not in ("LONG", "SHORT"):
                return {"success": False, "error": f"{sym} no tiene dirección activa; elige LONG o SHORT."}

            d_copy = dict(target)
            if chosen_act != d_copy.get("candidate_action"):
                px = float(d_copy["live_price"])
                dist = max(abs(px - float(d_copy["sl_price"])), px * 0.008)
                d_copy["candidate_action"] = chosen_act
                d_copy["entry_price"] = px
                d_copy["sl_price"] = (px - dist) if chosen_act == "LONG" else (px + dist)
                d_copy["tp_price"] = (px + dist * 2.08) if chosen_act == "LONG" else (px - dist * 2.08)

            wallet = self.connector.get_wallet_summary()
            positions = self.connector.get_open_positions()
            today_pnl = self._compute_today_realized_pnl(self.last_closed_pnl)
            return self._execute_dossier(
                dossier=d_copy,
                tp_ratio_override=2.08,
                tag_source="MANUAL-2PCT",
                wallet_eq=float(wallet.get("equity") or 0.0),
                open_positions=positions,
                today_pnl=today_pnl,
            )

    def close_symbol_position(self, symbol: str) -> Dict[str, Any]:
        with self._lock:
            sym = (symbol or "").strip().upper()
            positions = self.connector.get_open_positions()
            for p in positions:
                if p["symbol"] == sym:
                    ok, msg = self.connector.close_position_market(
                        symbol=sym,
                        action=p["action"],
                        qty=float(p["size"]),
                        position_idx=int(p.get("position_idx") or 0),
                    )
                    if ok:
                        self.push_event("EXECUTION", f"🛑 Posición cerrada manualmente en {sym} ({p['action']}).", symbol=sym)
                    return {"success": ok, "message": msg}
            return {"success": False, "error": f"No hay posición abierta en {sym}."}

    def get_symbol_focus_inspect(self, symbol: Optional[str] = None, timeframe: str = "M5") -> Dict[str, Any]:
        """Devuelve velas (M1/M5/M15/H1) con EMAs/VWAP, escalera real Nivel 2, cinta y tarjeta IA de la moneda en foco."""
        tf_clean = (timeframe or "M5").strip().upper()
        if tf_clean not in ("M1", "M5", "M15", "H1"):
            tf_clean = "M5"
        with self._lock:
            radar_copy = list(self.last_radar)
            ai_target = self.ambush_swarm.ai_target_symbol if self.ambush_swarm.busy_symbol else ""
            chosen = (symbol or ai_target or (radar_copy[0]["symbol"] if radar_copy else "XAUTUSDT")).strip().upper()
            dossier = next((d for d in radar_copy if d.get("symbol") == chosen), None)
            card = self.ambush_swarm.ambushes.get(chosen)
            open_pos = next((p for p in self.last_positions if p.get("symbol") == chosen), None)

        df = self.connector.get_klines_df(chosen, tf_clean, limit=85)
        candles_out: List[Dict[str, Any]] = []
        if df is not None and len(df) >= 15:
            import ta
            e9 = ta.trend.ema_indicator(df["close"], window=9)
            e21 = ta.trend.ema_indicator(df["close"], window=21)
            tp_s = (df["high"] + df["low"] + df["close"]) / 3.0
            vol_s = df["turnover"].clip(lower=1.0)
            vwap_s = (tp_s * vol_s).cumsum() / vol_s.cumsum()
            tail = df.iloc[-68:].copy()
            for idx in tail.index:
                candles_out.append({
                    "t": int(df.loc[idx, "ts_ms"]),
                    "iso": pd.Timestamp(df.loc[idx, "time"]).strftime("%Y-%m-%d %H:%M"),
                    "o": float(df.loc[idx, "open"]),
                    "h": float(df.loc[idx, "high"]),
                    "l": float(df.loc[idx, "low"]),
                    "c": float(df.loc[idx, "close"]),
                    "v": float(df.loc[idx, "turnover"]),
                    "ema9": float(e9.loc[idx]) if pd.notna(e9.loc[idx]) else float(df.loc[idx, "close"]),
                    "ema21": float(e21.loc[idx]) if pd.notna(e21.loc[idx]) else float(df.loc[idx, "close"]),
                    "vwap": float(vwap_s.loc[idx]) if pd.notna(vwap_s.loc[idx]) else float(df.loc[idx, "close"]),
                })

        ob = self.connector.get_orderbook_l2(chosen, limit=25)
        tf = self.connector.get_recent_trade_flow(chosen, limit=60)
        return _json_clean({
            "success": True,
            "symbol": chosen,
            "timeframe": tf_clean,
            "candles": candles_out,
            "orderbook": ob,
            "trade_flow": tf,
            "dossier": dossier,
            "ambush_card": card,
            "open_position": open_pos,
        })

    def build_state_snapshot(
        self,
        *,
        effective_capital: Optional[float] = None,
        today_pnl: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            w_eq = float(self.last_wallet.get("equity") or 0.0)
            eff_cap = (
                effective_capital
                if effective_capital is not None
                else self.risk_guardian.resolve_effective_capital(w_eq, self.mirror_capital_usdt)
            )
            t_pnl = (
                today_pnl
                if today_pnl is not None
                else self._compute_today_realized_pnl(self.last_closed_pnl)
            )
            wins = sum(1 for r in self.last_closed_pnl if float(r.get("closed_pnl") or 0) > 0)
            losses = sum(1 for r in self.last_closed_pnl if float(r.get("closed_pnl") or 0) < 0)
            net_closed = round(sum(float(r.get("closed_pnl") or 0) for r in self.last_closed_pnl), 4)

            return _json_clean({
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "connected": self.connector.is_connected,
                "mode": self.connector.active_mode,
                "last_error": self.last_error,
                "auto_trade": self.auto_trade,
                "risk_pct": self.risk_pct,
                "max_leverage": self.max_leverage,
                "mirror_capital_usdt": self.mirror_capital_usdt,
                "effective_capital_usdt": round(eff_cap, 2),
                "max_risk_per_trade_usdt": round(eff_cap * (self.risk_pct / 100.0), 2),
                "ai_ambush_enabled": self.ambush_swarm.enabled,
                "ai_provider_mode": self.ambush_swarm.ai_provider_mode,
                "ai_busy_symbol": self.ambush_swarm.busy_symbol,
                "ai_telemetry": self.ambush_swarm.get_live_brain_telemetry(),
                "wallet": self.last_wallet,
                "today_realized_pnl": t_pnl,
                "stats": {
                    "closed_count": len(self.last_closed_pnl),
                    "wins": wins,
                    "losses": losses,
                    "win_rate_pct": round((wins / len(self.last_closed_pnl)) * 100.0, 1) if self.last_closed_pnl else 0.0,
                    "net_closed_pnl_usdt": net_closed,
                },
                "open_positions": self.last_positions,
                "active_ambushes": self.ambush_swarm.get_active_ambushes(),
                "ambush_audit_log": self.ambush_swarm.audit_log[:15],
                "radar": self.last_radar,
                "guardian_actions": self.guardian_actions[:20],
                "live_notifications": self.live_notifications[:25],
                "recent_events": self.recent_events[:35],
                "closed_pnl": self.last_closed_pnl[:25],
                "telemetry": {
                    "scan_cycles": self.scan_cycles,
                    "fast_cycles": self.fast_cycles,
                    "last_scan_ms": self.last_scan_ms,
                    "active_universe_count": len(self.symbols),
                    "total_exchange_markets": self.total_exchange_markets,
                },
            })

    def _persist_state_locked(
        self,
        *,
        effective_capital: Optional[float] = None,
        today_pnl: Optional[float] = None,
    ) -> Dict[str, Any]:
        snap = self.build_state_snapshot(effective_capital=effective_capital, today_pnl=today_pnl)
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_file)
        except Exception:
            pass
        return snap

    def start_background_loops(self) -> None:
        if self._threads:
            return
        self._stop_event.clear()

        def _fast_loop() -> None:
            while not self._stop_event.is_set():
                try:
                    self.pulse_fast_guardian()
                except Exception:
                    pass
                self._stop_event.wait(1.5)

        def _scan_loop() -> None:
            while not self._stop_event.is_set():
                try:
                    self.scan_universe()
                except Exception as exc:
                    self.last_error = str(exc)
                self._stop_event.wait(4.5)

        t_fast = threading.Thread(target=_fast_loop, daemon=True, name="BybitFast1_5s")
        t_scan = threading.Thread(target=_scan_loop, daemon=True, name="BybitScan4_5s")
        self._threads = [t_fast, t_scan]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop_event.set()
