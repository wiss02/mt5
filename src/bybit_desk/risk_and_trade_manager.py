"""
Guardián Determinista de Riesgo `<= 2.0%` + Gestor Limpio `1:2` para Bybit Futuros Perpetuos (`AGENTS.md`).
- Incluye comisión ida-y-vuelta real de Bybit (0.055% + 0.055%) DENTRO del tope estricto del 2.0%.
- Soporta Modo Espejo de Capital (`mirror_capital_usdt`: $40, $100 o Saldo Real Completo).
- Limita apalancamiento efectivo a <= 4x para proteger cuentas pequeñas frente a comisiones y liquidaciones.
- Escudo Beta Cripto: máximo 2 operaciones simultáneas en la misma dirección (LONG o SHORT).
- Gestión Limpia Sin Parciales:
  * Fase 0 (< +1.35R / +1.15R CT): deja respirar el SL estructural inicial.
  * Fase 1 (>= +1.35R / +1.15R CT): mueve SL en servidor Bybit a Break-Even limpio (+0.16R cubriendo comisión).
  * Fase 2 (>= 2.00R): cobro 100% directo en 1:2.08 o Candado Real 1:2 (+1.65R -> +2.00R) + Runner M5.
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.bybit_desk.connector_v5 import BybitV5Connector, quantize_step
from src.bybit_desk.quantum_orderbook_engine import BYBIT_TAKER_FEE_RATE

ROOT = Path(__file__).resolve().parents[2]
BYBIT_MANAGED_FILE = ROOT / "data" / "bybit_managed_positions.json"


class BybitRiskGuardian:
    """Doble Cerradura Determinista Python para contratos lineales USDT en Bybit V5."""

    def __init__(
        self,
        *,
        max_risk_pct: float = 2.0,
        max_daily_loss_pct: float = 6.0,
        max_leverage: float = 4.0,
        max_open_positions: int = 3,
        max_same_direction: int = 2,
    ):
        self.max_risk_pct = min(2.0, max(0.25, float(max_risk_pct)))
        self.max_daily_loss_pct = float(max_daily_loss_pct)
        self.max_leverage = max(1.0, min(10.0, float(max_leverage)))
        self.max_open_positions = int(max_open_positions)
        self.max_same_direction = int(max_same_direction)

    def resolve_effective_capital(
        self,
        wallet_equity: float,
        mirror_capital_usdt: Optional[float] = None,
    ) -> float:
        eq = max(0.0, float(wallet_equity or 0.0))
        if mirror_capital_usdt is not None and float(mirror_capital_usdt) > 0:
            return min(eq, float(mirror_capital_usdt)) if eq > 0 else 0.0
        return eq

    def check_daily_kill_switch(
        self,
        effective_capital: float,
        realized_pnl_today: float = 0.0,
    ) -> Tuple[bool, str]:
        if effective_capital <= 0:
            return False, "Capital disponible en 0.00 USDT."
        start_est = max(effective_capital - realized_pnl_today, effective_capital)
        if realized_pnl_today < 0 and start_est > 0:
            dd_pct = (abs(realized_pnl_today) / start_est) * 100.0
            if dd_pct >= self.max_daily_loss_pct:
                return (
                    False,
                    f"Kill-Switch Diario Activo en Bybit: pérdida hoy {dd_pct:.2f}% >= máx {self.max_daily_loss_pct:.1f}%.",
                )
        return True, "OK"

    def size_and_validate(
        self,
        *,
        symbol: str,
        action: str,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        spec: Dict[str, Any],
        wallet_equity: float,
        open_positions: List[Dict[str, Any]],
        requested_risk_pct: float = 2.0,
        mirror_capital_usdt: Optional[float] = None,
        realized_pnl_today: float = 0.0,
    ) -> Dict[str, Any]:
        sym = (symbol or "").strip().upper()
        act = str(action or "").upper()
        if act not in ("LONG", "SHORT"):
            return {"approved": False, "reason": f"Dirección inválida ({act}).", "qty": 0.0}

        eff_cap = self.resolve_effective_capital(wallet_equity, mirror_capital_usdt)
        ks_ok, ks_msg = self.check_daily_kill_switch(eff_cap, realized_pnl_today=realized_pnl_today)
        if not ks_ok:
            return {"approved": False, "reason": ks_msg, "qty": 0.0}

        if len(open_positions) >= self.max_open_positions:
            return {
                "approved": False,
                "reason": f"Tope global Bybit alcanzado ({len(open_positions)}/{self.max_open_positions} posiciones).",
                "qty": 0.0,
            }

        # Evitar duplicar símbolo (salvo Oro XAUTUSDT si la 1.ª ya está en Break-Even y va en la misma dirección)
        same_sym = [p for p in open_positions if str(p.get("symbol", "")).upper() == sym]
        if same_sym:
            is_gold_perp = sym.startswith(("XAUT", "PAXG"))
            p0 = same_sym[0]
            p0_act = str(p0.get("action") or "")
            p0_ep = float(p0.get("entry_price") or 0.0)
            p0_sl = float(p0.get("sl") or 0.0)
            p0_be = (p0_act == "LONG" and p0_sl >= p0_ep > 0) or (p0_act == "SHORT" and 0 < p0_sl <= p0_ep)
            if (not is_gold_perp) or len(same_sym) >= 2 or p0_act != act or (not p0_be):
                return {
                    "approved": False,
                    "reason": f"Ya existe posición activa en {sym}.",
                    "qty": 0.0,
                }

        # Escudo Beta Cripto (máximo 2 posiciones simultáneas en la misma dirección LONG o SHORT)
        same_dir = [p.get("symbol", "") for p in open_positions if str(p.get("action") or "") == act]
        if len(same_dir) >= self.max_same_direction:
            return {
                "approved": False,
                "reason": (
                    f"Escudo Correlación Beta Cripto: {len(same_dir)}/{self.max_same_direction} "
                    f"posiciones abiertas en {act} ({', '.join(same_dir)})."
                ),
                "qty": 0.0,
            }

        if not all(math.isfinite(v) and v > 0 for v in (entry_price, sl_price, tp_price)):
            return {"approved": False, "reason": "Precios de Entrada / SL / TP inválidos.", "qty": 0.0}

        is_long = act == "LONG"
        if is_long and not (sl_price < entry_price < tp_price):
            return {"approved": False, "reason": "Geometría LONG inválida (exige SL < Entrada < TP).", "qty": 0.0}
        if (not is_long) and not (tp_price < entry_price < sl_price):
            return {"approved": False, "reason": "Geometría SHORT inválida (exige TP < Entrada < SL).", "qty": 0.0}

        sl_dist = abs(entry_price - sl_price)
        tp_dist = abs(tp_price - entry_price)
        rr_ratio = tp_dist / max(sl_dist, 1e-12)
        if rr_ratio < 1.95:
            return {
                "approved": False,
                "reason": f"Ratio R:B insuficiente ({rr_ratio:.2f} < mínimo 1:2.0).",
                "qty": 0.0,
            }

        risk_pct = min(2.0, self.max_risk_pct, max(0.25, float(requested_risk_pct)))
        max_risk_usdt = eff_cap * (risk_pct / 100.0)

        # Pérdida total por unidad = distancia al SL + comisión apertura + comisión cierre
        fee_per_unit = (entry_price + sl_price) * BYBIT_TAKER_FEE_RATE
        loss_per_unit = sl_dist + fee_per_unit
        if loss_per_unit <= 0:
            return {"approved": False, "reason": "Distancia de riesgo nula.", "qty": 0.0}

        raw_qty_by_risk = max_risk_usdt / loss_per_unit
        max_notional_by_lev = eff_cap * self.max_leverage
        raw_qty_by_lev = max_notional_by_lev / entry_price
        raw_qty = min(raw_qty_by_risk, raw_qty_by_lev)

        qty_step = str(spec.get("qty_step") or "0.01")
        min_qty = float(spec.get("min_qty") or 0.01)
        min_notional = float(spec.get("min_notional") or 5.0)
        tick_size = str(spec.get("tick_size") or "0.01")

        qty_val, qty_str = quantize_step(raw_qty, qty_step, rounding=ROUND_DOWN)
        notional_usd = qty_val * entry_price

        if qty_val < min_qty or notional_usd < min_notional:
            req_min_q = max(min_qty, min_notional / entry_price)
            min_q_quant, _ = quantize_step(req_min_q + float(spec.get("qty_step_f") or 0.0), qty_step, rounding=ROUND_DOWN)
            min_risk_needed = max(min_qty, min_q_quant) * loss_per_unit
            return {
                "approved": False,
                "reason": (
                    f"Lote mínimo de {sym} (${max(min_qty * entry_price, min_notional):.2f} nocional) "
                    f"exigiría arriesgar ${min_risk_needed:.2f} USDT (> tope ${max_risk_usdt:.2f} USDT al {risk_pct:.1f}% "
                    f"con apalancamiento <= {self.max_leverage:.0f}x)."
                ),
                "qty": 0.0,
            }

        actual_fee_usdt = qty_val * fee_per_unit
        actual_total_risk_usdt = qty_val * loss_per_unit
        actual_risk_pct = (actual_total_risk_usdt / eff_cap) * 100.0
        if actual_total_risk_usdt > max_risk_usdt + 1e-6 or actual_risk_pct > 2.0001:
            return {
                "approved": False,
                "reason": f"Exceso de riesgo detectado ({actual_risk_pct:.2f}% > 2.00%).",
                "qty": 0.0,
            }

        sl_q, _ = quantize_step(sl_price, tick_size, rounding=ROUND_HALF_UP)
        tp_q, _ = quantize_step(tp_price, tick_size, rounding=ROUND_HALF_UP)
        eff_lev = notional_usd / eff_cap

        return {
            "approved": True,
            "symbol": sym,
            "action": act,
            "qty": qty_val,
            "qty_str": qty_str,
            "sl_price": sl_q,
            "tp_price": tp_q,
            "notional_usd": round(notional_usd, 2),
            "effective_capital_usdt": round(eff_cap, 2),
            "effective_leverage": round(eff_lev, 2),
            "est_roundtrip_fee_usdt": round(actual_fee_usdt, 4),
            "actual_risk_usdt": round(actual_total_risk_usdt, 4),
            "actual_risk_pct": round(actual_risk_pct, 3),
            "rr_ratio": round(rr_ratio, 2),
            "reason": (
                f"Aprobado <= 2%: {qty_str} {sym} (${notional_usd:.2f} · {eff_lev:.2f}x) | "
                f"Riesgo total c/comisión ${actual_total_risk_usdt:.2f} USDT ({actual_risk_pct:.2f}%, 1:{rr_ratio:.2f})."
            ),
        }


class BybitCleanTradeManager:
    """
    Gestor en vivo de posiciones abiertas en Bybit fiel a la Regla #3 de AGENTS.md:
    - CERO cierres parciales prematuros.
    - Break-Even limpio en >= +1.35R (+1.15R en contra-tendencia), asegurando +0.16R para cubrir comisión.
    - En DIRECT_1_TO_2: cobro del 100% en efectivo al tocar >= +2.06R.
    - En TREND_RUNNER: Candado Real 1:2 (+1.65R al tocar +2.00R -> +2.00R clavado al pasar +2.35R) + expansión TP.
    """

    def __init__(self, managed_file: Path = BYBIT_MANAGED_FILE):
        self.managed_file = Path(managed_file)
        self.state: Dict[str, Dict[str, Any]] = self._load()

    def _load(self) -> Dict[str, Dict[str, Any]]:
        try:
            if self.managed_file.exists():
                raw = json.loads(self.managed_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
        except Exception:
            pass
        return {}

    def _save(self) -> None:
        try:
            self.managed_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.managed_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.state, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.managed_file)
        except Exception:
            pass

    def register_entry(
        self,
        *,
        mode: str,
        symbol: str,
        action: str,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        trade_style: str = "DIRECT_1_TO_2",
        is_counter_trend: bool = False,
    ) -> None:
        key = f"{mode.upper()}:{symbol.upper()}"
        self.state[key] = {
            "mode": mode.upper(),
            "symbol": symbol.upper(),
            "action": action.upper(),
            "entry_price": float(entry_price),
            "initial_sl": float(sl_price),
            "initial_tp": float(tp_price),
            "trade_style": trade_style,
            "is_counter_trend": bool(is_counter_trend),
            "be_locked": False,
            "lock_165": False,
            "lock_200": False,
            "peak_r": 0.0,
            "updated_at": datetime.now().strftime("%H:%M:%S"),
        }
        self._save()

    def monitor_and_manage(
        self,
        connector: BybitV5Connector,
        open_positions: List[Dict[str, Any]],
        tickers: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> List[str]:
        actions: List[str] = []
        mode = connector.active_mode.upper()
        active_keys = {f"{mode}:{p['symbol']}" for p in open_positions}

        dirty = False
        for k in list(self.state.keys()):
            if k.startswith(f"{mode}:") and k not in active_keys:
                del self.state[k]
                dirty = True

        for pos in open_positions:
            sym = pos["symbol"]
            act = pos["action"]
            is_long = act == "LONG"
            direction = 1.0 if is_long else -1.0
            entry_px = float(pos.get("entry_price") or 0.0)
            cur_sl = float(pos.get("sl") or 0.0)
            cur_tp = float(pos.get("tp") or 0.0)
            pos_idx = int(pos.get("position_idx") or 0)

            tk = (tickers or {}).get(sym) or {}
            cur_px = float(
                (tk.get("bid") if is_long else tk.get("ask"))
                or pos.get("mark_price")
                or entry_px
            )
            if entry_px <= 0 or cur_px <= 0:
                continue

            key = f"{mode}:{sym}"
            if key not in self.state:
                if cur_sl <= 0:
                    continue
                self.state[key] = {
                    "mode": mode,
                    "symbol": sym,
                    "action": act,
                    "entry_price": entry_px,
                    "initial_sl": cur_sl,
                    "initial_tp": cur_tp,
                    "trade_style": "DIRECT_1_TO_2",
                    "is_counter_trend": False,
                    "be_locked": False,
                    "lock_165": False,
                    "lock_200": False,
                    "peak_r": 0.0,
                }
                dirty = True

            meta = self.state[key]
            init_sl = float(meta.get("initial_sl") or cur_sl)
            init_risk = direction * (entry_px - init_sl)
            if init_risk <= 0:
                continue

            gain_r = (direction * (cur_px - entry_px)) / init_risk
            peak_r = max(float(meta.get("peak_r") or 0.0), gain_r)
            meta["peak_r"] = round(peak_r, 3)

            is_runner = meta.get("trade_style") == "TREND_RUNNER"
            be_trigger = 1.15 if meta.get("is_counter_trend") else 1.35

            # Fase 2A: Cobro directo 100% en 1:2.06 cuando NO es Runner
            if (not is_runner) and gain_r >= 2.06:
                ok, msg = connector.close_position_market(
                    symbol=sym,
                    action=act,
                    qty=float(pos["size"]),
                    position_idx=pos_idx,
                )
                if ok:
                    actions.append(
                        f"💰 [COBRO DIRECTO 1:2 BYBIT] {sym} {act} cerrado al 100% en +{gain_r:.2f}R."
                    )
                    del self.state[key]
                    dirty = True
                    continue

            spec = connector.get_symbol_spec(sym) or {"tick_size": "0.0001", "tick_size_f": 0.0001}
            tick_f = float(spec.get("tick_size_f") or 0.0001)

            target_sl: Optional[float] = None
            target_tp: Optional[float] = None
            stage_label = ""

            # Fase 2B: Candado Real 1:2 (+2.00R clavado al superar +2.35R, o +1.65R al tocar +2.00R)
            if is_runner and peak_r >= 2.35:
                cand_sl = entry_px + direction * (2.00 * init_risk)
                if direction * (cur_px - cand_sl) > 2.0 * tick_f:
                    target_sl = cand_sl
                    stage_label = "CANDADO_2_00R"
                    if cur_tp > 0 and direction * (cur_tp - cur_px) <= 0.35 * init_risk:
                        target_tp = cur_tp + direction * (1.15 * init_risk)
            elif peak_r >= 2.00:
                cand_sl = entry_px + direction * (1.65 * init_risk)
                if direction * (cur_px - cand_sl) > 2.0 * tick_f:
                    target_sl = cand_sl
                    stage_label = "CANDADO_1_65R"
            elif peak_r >= be_trigger:
                # Fase 1: Break-Even limpio (+0.16R para cubrir 0.11% comisión ida y vuelta + spread)
                fee_cover_r = max(0.16, ((entry_px * 2.4 * BYBIT_TAKER_FEE_RATE) / init_risk))
                cand_sl = entry_px + direction * (min(0.30, fee_cover_r) * init_risk)
                if direction * (cur_px - cand_sl) > 2.0 * tick_f:
                    target_sl = cand_sl
                    stage_label = "BREAKEVEN"

            if target_sl is not None:
                sl_q, _ = quantize_step(target_sl, spec["tick_size"], rounding=ROUND_HALF_UP)
                improves_sl = (cur_sl <= 0) or (direction * (sl_q - cur_sl) >= tick_f * 0.95)
                if improves_sl or target_tp is not None:
                    ok, _ = connector.modify_position_stops(
                        symbol=sym,
                        sl_price=sl_q if improves_sl else None,
                        tp_price=target_tp,
                        position_idx=pos_idx,
                    )
                    if ok:
                        dirty = True
                        locked_r = (direction * (sl_q - entry_px)) / init_risk
                        if stage_label == "BREAKEVEN" and not meta.get("be_locked"):
                            meta["be_locked"] = True
                            actions.append(
                                f"🛡️ [BREAK-EVEN LIMPIO BYBIT] {sym} {act} alcanzó +{gain_r:.2f}R -> SL asegurado en {sl_q} (+{locked_r:.2f}R)."
                            )
                        elif stage_label == "CANDADO_1_65R" and not meta.get("lock_165"):
                            meta["be_locked"] = True
                            meta["lock_165"] = True
                            actions.append(
                                f"🎯 [CANDADO 1:2 ACTIVO] {sym} {act} tocó +{gain_r:.2f}R -> ganancia blindada en +{locked_r:.2f}R ({sl_q})."
                            )
                        elif stage_label == "CANDADO_2_00R" and not meta.get("lock_200"):
                            meta["be_locked"] = True
                            meta["lock_165"] = True
                            meta["lock_200"] = True
                            tp_txt = f" | 🚀 TP Runner expandido" if target_tp else ""
                            actions.append(
                                f"👑 [1:2 EXACTO CLAVADO + RUNNER] {sym} {act} en +{gain_r:.2f}R -> SL clavado en +2.00R ({sl_q}){tp_txt}."
                            )

        if dirty:
            self._save()
        return actions
