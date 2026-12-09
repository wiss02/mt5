"""
Gestor Ultrarrápido de Operaciones HFT (lazo 200ms) fiel al 100% a AGENTS.md:
- Cero cierres parciales prematuros (+0.55R eliminado).
- Fase 0 (< +1.35R tendencia / < +1.15R contra-tendencia): deja respirar el SL estructural.
- Fase 1 (>= +1.35R / >= +1.15R): Break-Even limpio (+0.12R cubriendo spread).
- (Escudo opcional 1:1 en +1.65R desactivado por defecto, igual que en TradeManager.)
- Fase 2 (>= +2.00R / 1:2):
  * En DIRECT_1_TO_2 (mercado normal ADX < 28): cobra el 100% a mercado al tocar >= 2.05R.
  * En TREND_RUNNER (ADX >= 28): activa Candado Real 1:2 (+1.65R en 2.0R -> +2.00R clavado en +2.35R),
    expande TP dinámicamente y protege ganancias si el Order Flow muestra absorción violenta contraria.
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import MetaTrader5 as mt5

from src.agents.trade_manager import TradeManager
from src.hft.microstructure_engine import is_gold_symbol

ROOT = Path(__file__).resolve().parents[2]
HFT_MANAGED_POS_FILE = ROOT / "data" / "hft_managed_positions.json"


class HFTTradeManager(TradeManager):
    def __init__(self, managed_file: Path = HFT_MANAGED_POS_FILE, magic_filter: Optional[int] = None):
        self.managed_file = Path(managed_file)
        self.magic_filter = int(magic_filter) if magic_filter is not None else None
        super().__init__(
            target_rr_trigger=2.0,
            secure_profit_ratio=1.65,
            breakeven_rr_trigger=1.35,
        )

    def load_managed_positions(self) -> Dict[str, Any]:
        try:
            if self.managed_file.exists():
                import json
                data = json.loads(self.managed_file.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    def save_managed_positions(self) -> None:
        try:
            import json
            import os
            self.managed_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.managed_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.managed_positions, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.managed_file)
        except Exception:
            pass

    def register_position(
        self,
        *,
        ticket: int,
        account_login: Any,
        symbol: str,
        pos_type: str,
        price_open: float,
        sl: float,
        tp: float,
        trade_style: str = "DIRECT_1_TO_2",
        is_counter_trend: bool = False,
        runner_potential: bool = False,
        breakeven_trigger_r: Optional[float] = None,
    ) -> None:
        self.managed_positions = self.load_managed_positions()
        key = f"{account_login}:{ticket}" if account_login else str(ticket)
        self.managed_positions[key] = {
            "account_login": account_login,
            "symbol": symbol,
            "type": pos_type,
            "initial_sl": float(sl),
            "initial_tp": float(tp),
            "price_open": float(price_open),
            "trade_style": trade_style,
            "is_counter_trend": bool(is_counter_trend),
            "runner_potential": bool(runner_potential),
            "breakeven_trigger_r": float(
                breakeven_trigger_r if breakeven_trigger_r is not None else (1.15 if is_counter_trend else 1.35)
            ),
            "breakeven_locked": False,
            "near_1_2_locked": False,
            "protected_at_1_to_2": False,
            "trailing_active": False,
            "tp_expansions": 0,
            "max_rr_reached": 0.0,
            "last_update": datetime.now().strftime("%H:%M:%S"),
        }
        self.save_managed_positions()

    def monitor_and_manage(
        self,
        connector: Any,
        flow_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> List[str]:
        actions: List[str] = []
        if not connector or not getattr(connector, "is_connected", False):
            return actions

        disk_state = self.load_managed_positions()
        for k, v in disk_state.items():
            if k not in self.managed_positions:
                self.managed_positions[k] = v

        acc_info = mt5.account_info()
        current_login = getattr(acc_info, "login", None) if acc_info else None
        if current_login is None:
            return actions

        all_positions = connector.get_open_positions()
        positions = []
        for p in all_positions:
            if not is_gold_symbol(p.get("symbol", "")):
                continue
            if self.magic_filter is not None:
                p_magic = p.get("magic")
                t_str = str(p.get("ticket", ""))
                owned_key = f"{current_login}:{t_str}" in self.managed_positions or t_str in self.managed_positions
                if p_magic not in (None, self.magic_filter) and not owned_key:
                    continue
            positions.append(p)
        active_tickets = {str(p["ticket"]) for p in positions}

        dirty = False
        for old_ticket, old_meta in list(self.managed_positions.items()):
            meta_login = old_meta.get("account_login")
            if old_ticket.rsplit(":", 1)[-1] not in active_tickets and (meta_login is None or meta_login == current_login):
                del self.managed_positions[old_ticket]
                dirty = True

        if not positions:
            if dirty:
                self.save_managed_positions()
            return actions

        flow_map = {str(k).upper(): v for k, v in (flow_by_symbol or {}).items()}

        for pos in positions:
            ticket = str(pos["ticket"])
            symbol = pos["symbol"]
            pos_type = str(pos["type"]).upper()
            price_open = float(pos["price_open"])
            current_sl = float(pos.get("sl") or 0.0)
            current_tp = float(pos.get("tp") or 0.0)
            comment = str(pos.get("comment") or "")

            tick_info = connector.get_symbol_tick(symbol)
            if not tick_info:
                continue
            point = float(tick_info["point"])
            tick_size = float(tick_info.get("trade_tick_size") or point)
            direction = 1 if pos_type == "BUY" else -1
            current_price = float(tick_info["bid"] if direction == 1 else tick_info["ask"])
            if not 0 < float(tick_info["bid"]) <= float(tick_info["ask"]) < math.inf:
                continue

            # No intervenir órdenes manuales sin SL ni TP a menos que ya estén registradas en HFT
            acct_key = f"{current_login}:{ticket}"
            state_key = acct_key if acct_key in self.managed_positions else (
                ticket if ticket in self.managed_positions else acct_key
            )
            if (
                state_key not in self.managed_positions
                and pos.get("magic") == 0
                and current_sl <= 0
                and current_tp <= 0
            ):
                continue

            if state_key not in self.managed_positions:
                is_runner_comment = comment.startswith(("HFT-R", "MSN-R"))
                self.managed_positions[state_key] = {
                    "account_login": current_login,
                    "symbol": symbol,
                    "type": pos_type,
                    "initial_sl": current_sl,
                    "initial_tp": current_tp,
                    "price_open": price_open,
                    "trade_style": "TREND_RUNNER" if is_runner_comment else "DIRECT_1_TO_2",
                    "is_counter_trend": False,
                    "runner_potential": is_runner_comment,
                    "breakeven_trigger_r": self.breakeven_rr_trigger,
                    "breakeven_locked": False,
                    "near_1_2_locked": False,
                    "protected_at_1_to_2": False,
                    "trailing_active": False,
                    "tp_expansions": 0,
                    "max_rr_reached": 0.0,
                    "last_update": datetime.now().strftime("%H:%M:%S"),
                }

            meta = self.managed_positions[state_key]
            initial_sl = float(meta.get("initial_sl") or current_sl)
            initial_risk = direction * (price_open - initial_sl)
            if initial_sl <= 0 or initial_risk <= 0:
                continue
            meta["initial_sl"] = initial_sl

            gain_rr = round(direction * (current_price - price_open) / initial_risk, 10)
            peak_rr = max(float(meta.get("max_rr_reached", 0.0) or 0.0), gain_rr)
            meta["max_rr_reached"] = round(peak_rr, 2)
            meta["current_rr"] = round(gain_rr, 2)
            meta["last_update"] = datetime.now().strftime("%H:%M:%S")

            if self._is_pre_ny_rollover_harvest_window(symbol, connector):
                sl_locked_r = (direction * (current_sl - price_open) / initial_risk) if current_sl > 0 else -1.0
                if ((0.0 <= sl_locked_r < 0.50 and gain_rr > 0.05) or (0.45 <= gain_rr < 1.65 and sl_locked_r < 0.50)) and hasattr(connector, "close_position"):
                    if connector.close_position(int(ticket)):
                        actions.append(
                            f"🛡️ [COSECHA PRE-ROLLOVER NY] #{ticket} ({symbol} {pos_type}) cerrada en +{gain_rr:.2f}R antes de las 17:00 NY."
                        )
                        continue

            is_ct = bool(meta.get("is_counter_trend", False))
            eff_be = float(meta.get("breakeven_trigger_r", 1.15 if is_ct else self.breakeven_rr_trigger))
            if peak_rr < min(eff_be, 1.15):
                continue

            m5 = self._read_m5_structure(connector, symbol)
            if m5 is not None and direction * (m5["ema9_m5"] - m5["ema21_m5"]) < 0:
                is_ct = True
                eff_be = min(eff_be, 1.15)
            if peak_rr < eff_be:
                continue

            is_runner = bool(meta.get("runner_potential", False) or meta.get("trade_style") == "TREND_RUNNER")

            # Cobro directo instantáneo en 1:2.05 para entradas DIRECT_1_TO_2 ("entra y sale limpio")
            if (not is_runner) and gain_rr >= 2.05:
                if connector.close_position(int(ticket)):
                    actions.append(
                        f"💰 [COBRO HFT 1:2 COMPLETO] #{ticket} ({symbol} {pos_type}) cerrado al 100% en +{gain_rr:.2f}R."
                    )
                    del self.managed_positions[state_key]
                    continue

            # Lectura opcional de agotamiento Order Flow para Runner >= +2.15R
            sym_flow = flow_map.get(symbol.upper(), {})
            opp_delta = float(sym_flow.get("tick_delta_pct", 0.0) or 0.0) * (-direction)
            opp_abs = str(sym_flow.get("absorption_state", ""))
            flow_exhaustion = (
                is_runner
                and gain_rr >= 2.15
                and opp_delta >= 45.0
                and (
                    (direction == 1 and opp_abs in ("BEARISH_ABSORPTION", "BEARISH_IGNITION"))
                    or (direction == -1 and opp_abs in ("BULLISH_ABSORPTION", "BULLISH_IGNITION"))
                )
            )
            if flow_exhaustion and m5 is not None:
                broke_ema9 = direction * (m5["last_closed_close"] - m5["ema9_m5"]) < 0
                if broke_ema9 and connector.close_position(int(ticket)):
                    actions.append(
                        f"⚡ [SALIDA ORDER FLOW RUNNER] #{ticket} ({symbol} {pos_type}) cobrado en +{gain_rr:.2f}R "
                        f"por absorción contraria ({opp_abs}, delta opuesto {opp_delta:.1f}%)."
                    )
                    del self.managed_positions[state_key]
                    continue

            new_sl, stage = self._compute_progressive_sl(
                pos_type=pos_type,
                price_open=price_open,
                current_price=current_price,
                initial_risk=initial_risk,
                gain_rr=gain_rr,
                tick_info=tick_info,
                m5=m5,
                is_counter_trend=is_ct,
                breakeven_trigger=eff_be,
                peak_rr=peak_rr,
            )
            if new_sl is None:
                continue

            should_modify_sl = (
                current_sl <= 0 or direction * (new_sl - current_sl) >= tick_size - point * 1e-6
            )
            target_sl = new_sl if should_modify_sl else current_sl
            locked_rr = round(direction * (target_sl - price_open) / initial_risk, 10)

            new_tp = current_tp
            if (
                stage == "LOCK_1_2"
                and locked_rr >= self.secure_profit_ratio
                and is_runner
                and current_tp > 0
                and m5 is not None
            ):
                m5_aligned = (
                    direction * (m5["last_closed_close"] - m5["ema9_m5"]) >= 0
                    and direction * (m5["ema9_m5"] - m5["ema21_m5"]) > 0
                )
                dist_to_tp = direction * (current_tp - current_price)
                if m5_aligned and 0 < dist_to_tp <= 0.35 * initial_risk:
                    extended_tp = self._round_protective_price(
                        current_tp + direction * 1.25 * initial_risk, direction, tick_info
                    )
                    if extended_tp > 0 and direction * (extended_tp - current_price) >= self._minimum_order_gap(tick_info):
                        new_tp = extended_tp

            tp_expanded = new_tp != current_tp
            if should_modify_sl or tp_expanded:
                if connector.modify_position(int(ticket), sl=target_sl, tp=new_tp):
                    if tp_expanded:
                        meta["tp_expansions"] = int(meta.get("tp_expansions", 0) or 0) + 1
                    tp_note = f" | 🚀 TP Runner a {new_tp}" if tp_expanded else ""
                    if stage == "BREAKEVEN":
                        meta["breakeven_locked"] = True
                        actions.append(
                            f"🛡️ [HFT BREAK-EVEN] #{ticket} ({symbol} {pos_type}) en +{gain_rr:.2f}R -> SL {target_sl} (+{locked_rr:.2f}R)."
                        )
                    elif stage == "NEAR_1_2_SHIELD":
                        meta["breakeven_locked"] = True
                        meta["near_1_2_locked"] = True
                        actions.append(
                            f"🔐 [HFT ESCUDO 1:1] #{ticket} ({symbol} {pos_type}) en +{gain_rr:.2f}R -> SL {target_sl} (+{locked_rr:.2f}R)."
                        )
                    elif not meta.get("protected_at_1_to_2"):
                        meta["breakeven_locked"] = True
                        meta["protected_at_1_to_2"] = True
                        meta["trailing_active"] = True
                        actions.append(
                            f"🎯 [HFT CANDADO 1:2] #{ticket} ({symbol} {pos_type}) alcanzó +{gain_rr:.2f}R -> SL {target_sl} (+{locked_rr:.2f}R).{tp_note}"
                        )
                    else:
                        actions.append(
                            f"📈 [HFT RUNNER] #{ticket} ({symbol} {pos_type}) en +{gain_rr:.2f}R -> SL {target_sl} (+{locked_rr:.2f}R).{tp_note}"
                        )
                    meta.pop("last_sl_error", None)
                else:
                    err_detail = getattr(connector, "last_modify_error", None) or "rechazo MT5"
                    if meta.get("last_sl_error") != err_detail:
                        meta["last_sl_error"] = err_detail
                        actions.append(
                            f"⚠️ [ALERTA SL HFT] MT5 rechazó modificar #{ticket} ({symbol}): {err_detail}."
                        )

        self.save_managed_positions()
        return actions
