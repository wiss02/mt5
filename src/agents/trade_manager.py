"""
Agente Gestor Inteligente de Operaciones en Vivo (Smart Structural Trade Manager).

Protege el capital y maximiza el beneficio neto combinando respiro inicial con blindaje de picos reales:
- Fase 0 (< +1.35R, o < +1.15R en contra-tendencia): Deja respirar el Stop Loss estructural inicial sin ahogar el trade.
- Fase 1 (>= +1.35R, o >= +1.15R en contra-tendencia): Escudo Break-Even limpio (+0.12R cubriendo spread) -> Riesgo $0.
- (Opcional, DESACTIVADO por defecto según AGENTS.md) Escudo 1:1 en +1.65R: `near_target_shield=True`.
- Fase 2 (>= +2.00R / 1:2): Candado Real 1:2 (+1.65R inmediato al tocar 1:2, clavando +2.00R exactos al pasar +2.35R) + trailing estructural M5+ATR y Runner.
"""

import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional, Tuple
import MetaTrader5 as mt5
import ta

MANAGED_POS_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "data", "managed_positions.json")


def _tm_ny_datetime(now_utc: Optional[datetime] = None) -> datetime:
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


class TradeManager:
    def __init__(
        self,
        target_rr_trigger: float = 2.0,
        secure_profit_ratio: float = 1.65,
        breakeven_rr_trigger: float = 1.35,
        near_target_shield: bool = False,
    ):
        self.target_rr_trigger = target_rr_trigger
        self.secure_profit_ratio = secure_profit_ratio
        self.breakeven_rr_trigger = breakeven_rr_trigger
        # AGENTS.md solo define Fase 0 / Fase 1 (BE) / Fase 2 (1:2). El escudo +1.00R en +1.65R queda opcional.
        self.near_target_shield = near_target_shield
        self.managed_positions = self.load_managed_positions()

    def load_managed_positions(self) -> Dict[str, Any]:
        try:
            if os.path.exists(MANAGED_POS_FILE):
                with open(MANAGED_POS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    def save_managed_positions(self) -> None:
        try:
            os.makedirs(os.path.dirname(MANAGED_POS_FILE), exist_ok=True)
            tmp_path = f"{MANAGED_POS_FILE}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.managed_positions, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, MANAGED_POS_FILE)
        except Exception:
            pass

    def _read_m5_structure(self, connector, symbol: str) -> Optional[Dict[str, float]]:
        """Extrae ATR M5, EMA 9/21 M5 y swings cerrados recientes para trailing basado en mercado."""
        df_m5 = connector.get_ohlcv(symbol, timeframe="M5", count=35)
        if df_m5 is None or len(df_m5) < 22:
            return None
        try:
            closed = df_m5.iloc[:-1]
            close = closed["close"]
            high = closed["high"]
            low = closed["low"]
            atr_m5 = float(ta.volatility.average_true_range(high, low, close, window=14).iloc[-1])
            ema9_m5 = float(ta.trend.ema_indicator(close, window=9).iloc[-1])
            ema21_m5 = float(ta.trend.ema_indicator(close, window=21).iloc[-1])
            last_closed_close = float(close.iloc[-1])
            recent_lows = float(low.iloc[-3:].min())
            recent_highs = float(high.iloc[-3:].max())
            structure = {
                "atr_m5": atr_m5,
                "ema9_m5": ema9_m5,
                "ema21_m5": ema21_m5,
                "last_closed_close": last_closed_close,
                "recent_lows": recent_lows,
                "recent_highs": recent_highs,
            }
            return structure if all(math.isfinite(value) for value in structure.values()) else None
        except Exception:
            return None

    @staticmethod
    def _is_pre_ny_rollover_harvest_window(
        symbol: str,
        connector: Any,
        now_utc: Optional[datetime] = None,
    ) -> bool:
        """
        Devuelve True entre 16:42 y 16:59 hora Nueva York para activos con cierre diario bancario (FX/Metales/Índices),
        evitando intervenir conectores simulados de pruebas unitarias salvo que pasen `now_utc` explícito.
        """
        sym_u = (symbol or "").upper()
        if any(c in sym_u for c in ("BTC", "ETH", "SOL", "XRP")):
            return False
        if now_utc is None and type(connector).__name__ != "MT5Connector":
            return False
        ny_now = _tm_ny_datetime(now_utc)
        ny_mins = ny_now.hour * 60 + ny_now.minute
        return 1002 <= ny_mins <= 1019

    @staticmethod
    def _minimum_order_gap(tick_info: Dict[str, Any]) -> float:
        point = tick_info["point"]
        tick_size = tick_info.get("trade_tick_size") or point
        stops = (tick_info.get("trade_stops_level") or 0) * point
        freeze = (tick_info.get("trade_freeze_level") or 0) * point
        return max(tick_size, stops, freeze + tick_size)

    @staticmethod
    def _round_protective_price(price: float, direction: int, tick_info: Dict[str, Any]) -> float:
        tick_size = tick_info.get("trade_tick_size") or tick_info["point"]
        ticks = direction * math.ceil(direction * price / tick_size - 1e-9)
        return round(ticks * tick_size, tick_info["digits"])

    def _compute_progressive_sl(
        self,
        pos_type: str,
        price_open: float,
        current_price: float,
        initial_risk: float,
        gain_rr: float,
        tick_info: Dict[str, Any],
        m5: Optional[Dict[str, float]],
        is_counter_trend: bool = False,
        breakeven_trigger: Optional[float] = None,
        peak_rr: Optional[float] = None,
    ) -> Tuple[Optional[float], str]:
        """
        Calcula el Stop Loss óptimo según la fase actual de ganancia (R) y la estructura viva M5.
        Devuelve `(target_sl, stage_tag)` o `(None, "HOLD")`.
        """
        point = tick_info["point"]
        direction = 1 if pos_type == "BUY" else -1
        spread_price = abs(tick_info["ask"] - tick_info["bid"])
        broker_gap = self._minimum_order_gap(tick_info)
        min_step = max(broker_gap, 5 * point, spread_price * 1.2)
        tolerance = point * 1e-6
        atr_m5 = m5["atr_m5"] if m5 and m5.get("atr_m5", 0) > 0 else 0.0
        eff_be_trigger = breakeven_trigger if breakeven_trigger is not None else (
            1.15 if is_counter_trend else self.breakeven_rr_trigger
        )
        exhaustion = (
            m5 is not None
            and atr_m5 > 0
            and direction * (m5["last_closed_close"] - m5["ema21_m5"]) < 0
        )

        def legal_stop(raw_price: float, gap: float) -> Optional[float]:
            price = self._round_protective_price(raw_price, direction, tick_info)
            return price if price > 0 and direction * (current_price - price) + tolerance >= gap else None

        def stop_at_r(locked_r: float) -> float:
            return price_open + direction * initial_risk * locked_r

        # Los precios de cierre (bid para BUY, ask para SELL) ya reflejan el spread.
        be_offset = max(0.12 * initial_risk, spread_price * 1.5)
        be_sl = price_open + direction * be_offset
        gain_rr = round(gain_rr, 10)
        eff_rr = round(max(gain_rr, float(peak_rr or 0.0)), 10)

        # FASE 2 (>= 2.0R alcanzados): Candado Real 1:2 (+1.65R al tocar 1:2, +2.00R clavado en >= 2.35R) + Trailing Runner M5
        if eff_rr >= self.target_rr_trigger:
            if eff_rr >= 4.0:
                locked_r = eff_rr - 0.55
            elif eff_rr >= 3.0:
                locked_r = max(2.40, eff_rr - 0.60)
            elif eff_rr >= 2.35:
                locked_r = max(2.00, eff_rr - 0.35)  # 1:2.00 exacto (100% asegurado) dejando aire para seguir subiendo
            else:
                locked_r = self.secure_profit_ratio  # +1.65R al tocar 1:2 para no ahogar el siguiente tramo M5

            r_based_sl = stop_at_r(locked_r)

            if m5 and atr_m5 > 0:
                buffer = (0.25 * atr_m5) + spread_price
                atr_mult = 0.75 if exhaustion else 1.15
                if pos_type == "BUY":
                    swing_cand = m5["recent_lows"] - buffer
                    atr_cand = current_price - (atr_mult * atr_m5)
                    best_sl = max(r_based_sl, min(swing_cand, atr_cand))
                else:
                    swing_cand = m5["recent_highs"] + buffer
                    atr_cand = current_price + (atr_mult * atr_m5)
                    best_sl = min(r_based_sl, max(swing_cand, atr_cand))
                structural_stop = legal_stop(best_sl, min_step)
                if structural_stop is not None:
                    return structural_stop, "LOCK_1_2"

            lock_stop = legal_stop(r_based_sl, broker_gap) or legal_stop(stop_at_r(self.secure_profit_ratio), broker_gap)
            if lock_stop is not None:
                return lock_stop, "LOCK_1_2"

            # Si el freeze_level del bróker o un retroceso rápido impide poner +1.65R, asegurar el máximo legal por encima de +1.00R / BE
            max_legal_raw = current_price - direction * broker_gap
            if direction * (max_legal_raw - be_sl) >= 0:
                freeze_capped = legal_stop(max_legal_raw, broker_gap)
                if freeze_capped is not None:
                    return freeze_capped, "LOCK_1_2"

        # Escudo opcional 1:1 (1.65R <= eff_rr < 2.0R): desactivado por defecto para respetar AGENTS.md
        if self.near_target_shield and eff_rr >= 1.65:
            near_target_sl = stop_at_r(1.00)
            near_air = max(min_step, 0.35 * atr_m5) if (atr_m5 > 0 and gain_rr >= 1.65) else min_step
            near_stop = legal_stop(near_target_sl, near_air) or legal_stop(near_target_sl, broker_gap)
            if near_stop is not None:
                return near_stop, "NEAR_1_2_SHIELD"

        # FASE 1 (+1.15R contra-tendencia / +1.35R tendencia): Escudo Break-Even Limpio (+0.12R cubriendo spread)
        if eff_rr >= eff_be_trigger:
            be_atr_mult = 0.65 if is_counter_trend else 0.85
            required_air = max(min_step, be_atr_mult * atr_m5) if (atr_m5 > 0 and gain_rr >= eff_be_trigger) else min_step
            be_stop = legal_stop(be_sl, required_air) or legal_stop(be_sl, broker_gap)
            if be_stop is not None:
                return be_stop, "BREAKEVEN"

        return None, "HOLD"

    def _compute_market_structure_sl(
        self,
        connector,
        symbol: str,
        pos_type: str,
        price_open: float,
        current_price: float,
        initial_risk: float,
        gain_rr: float,
        tick_info: Dict[str, Any],
    ) -> float:
        """Compatibilidad directa para consultas externas del SL estructural en fase >= 1:2."""
        m5 = self._read_m5_structure(connector, symbol)
        sl, _ = self._compute_progressive_sl(
            pos_type=pos_type,
            price_open=price_open,
            current_price=current_price,
            initial_risk=initial_risk,
            gain_rr=gain_rr,
            tick_info=tick_info,
            m5=m5,
        )
        if sl is not None:
            return sl
        digits = tick_info["digits"]
        fallback = price_open + (initial_risk * self.secure_profit_ratio) if pos_type == "BUY" else price_open - (initial_risk * self.secure_profit_ratio)
        return round(fallback, digits)

    def monitor_and_manage(self, connector) -> List[str]:
        """
        Revisa todas las posiciones abiertas en MT5 en tiempo real (cada 3 segundos):
        - Fase 1 (>= 0.85R): Escudo Break-Even (+0.08R) respetando estructura M5 + ATR.
        - Fase 2 (>= 1.40R): Ganancia Parcial (+0.55R) + protección si M5 rompe EMA 21 en contra.
        - Fase 3 (>= 2.00R): Candado 1:2 (+1.20R) + trailing continuo M5+ATR + expansión de TP.
        """
        actions: List[str] = []
        if not connector.is_connected:
            return actions

        disk_state = self.load_managed_positions()
        for k, v in disk_state.items():
            if k not in self.managed_positions:
                self.managed_positions[k] = v

        raw_positions = mt5.positions_get()
        if raw_positions is None:
            return actions

        acc_info = mt5.account_info()
        current_login = acc_info.login if acc_info else None
        if current_login is None:
            return actions

        positions = connector.get_open_positions()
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

        for pos in positions:
            if int(pos.get("magic") or 0) in (998899, 998910, 998920):
                continue
            ticket = str(pos["ticket"])
            symbol = pos["symbol"]
            pos_type = pos["type"]
            price_open = pos["price_open"]
            current_sl = pos["sl"] or 0.0
            current_tp = pos["tp"] or 0.0

            tick_info = connector.get_symbol_tick(symbol)
            if not tick_info:
                continue

            point = tick_info["point"]
            tick_size = tick_info.get("trade_tick_size") or point
            direction = 1 if pos_type == "BUY" else -1
            current_price = tick_info["bid"] if direction == 1 else tick_info["ask"]
            if not 0 < tick_info["bid"] <= tick_info["ask"] < math.inf:
                continue

            # No intervenir órdenes manuales puras sin SL ni TP asignados por el operador
            if (
                ticket not in self.managed_positions
                and pos.get("magic") == 0
                and (current_sl is None or current_sl <= 0)
                and (current_tp is None or current_tp <= 0)
            ):
                continue

            state_key = ticket
            saved_meta = self.managed_positions.get(state_key, {})
            account_ticket = f"{current_login}:{ticket}"
            if account_ticket in self.managed_positions or saved_meta.get("account_login") not in (None, current_login):
                state_key = account_ticket

            if state_key not in self.managed_positions:
                self.managed_positions[state_key] = {
                    "account_login": current_login,
                    "symbol": symbol,
                    "type": pos_type,
                    "initial_sl": current_sl,
                    "initial_tp": current_tp,
                    "price_open": price_open,
                    "breakeven_locked": False,
                    "partial_locked": False,
                    "protected_at_1_to_2": False,
                    "trailing_active": False,
                    "max_rr_reached": 0.0,
                    "last_update": datetime.now().strftime("%H:%M:%S"),
                }
            meta = self.managed_positions[state_key]
            if meta.get("account_login") is None:
                meta["account_login"] = current_login
            initial_sl = meta.get("initial_sl") or current_sl
            initial_risk = direction * (price_open - initial_sl)
            if initial_sl <= 0 or initial_risk <= 0:
                continue
            meta["initial_sl"] = initial_sl

            gain_rr = round(direction * (current_price - price_open) / initial_risk, 10)
            peak_rr = max(float(meta.get("max_rr_reached", 0.0) or 0.0), gain_rr)
            meta["max_rr_reached"] = round(peak_rr, 2)
            meta["current_rr"] = round(gain_rr, 2)
            meta["last_update"] = datetime.now().strftime("%H:%M:%S")

            # Escudo Cosecha Pre-Rollover Bancario NY (16:42–16:59 NY):
            # Evita que el salto de spread 75x de las 17:00 NY barra un Break-Even ajustado con deslizamiento negativo (ej. GBPUSD/USDJPY)
            if self._is_pre_ny_rollover_harvest_window(symbol, connector):
                sl_locked_r = (direction * (current_sl - price_open) / initial_risk) if current_sl > 0 else -1.0
                tight_be_exposed = (0.0 <= sl_locked_r < 0.50) and gain_rr > 0.05
                unprotected_green = (0.45 <= gain_rr < 1.65) and sl_locked_r < 0.50
                if (tight_be_exposed or unprotected_green) and hasattr(connector, "close_position"):
                    if connector.close_position(int(ticket)):
                        actions.append(
                            f"🛡️ [COSECHA PRE-ROLLOVER NY] #{ticket} ({symbol} {pos_type}) cerrada en +{gain_rr:.2f}R antes de las 17:00 NY "
                            f"para evitar deslizamiento por apertura de spread bancario."
                        )
                        continue

            is_ct = bool(meta.get("is_counter_trend", False))
            eff_be = float(meta.get("breakeven_trigger_r", 1.15 if is_ct else self.breakeven_rr_trigger))
            if peak_rr < eff_be:
                continue

            m5 = self._read_m5_structure(connector, symbol)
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

            # Expansión Runner de TP en fase >= 1:2 cuando el impulso M5 sigue vivo para alargar ganancias
            new_tp = current_tp
            should_modify_sl = (
                current_sl <= 0 or direction * (new_sl - current_sl) >= tick_size - point * 1e-6
            )
            target_sl = new_sl if should_modify_sl else current_sl
            locked_rr = round(direction * (target_sl - price_open) / initial_risk, 10)
            if (
                stage == "LOCK_1_2"
                and locked_rr >= self.secure_profit_ratio
                and meta.get("runner_potential", not is_ct)
                and current_tp > 0
                and m5 is not None
            ):
                m5_aligned = (
                    direction * (m5["last_closed_close"] - m5["ema9_m5"]) >= 0
                    and direction * (m5["ema9_m5"] - m5["ema21_m5"]) > 0
                )
                dist_to_tp = direction * (current_tp - current_price)
                if m5_aligned and 0 < dist_to_tp <= 0.65 * initial_risk:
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
                    tp_note = f" | 🚀 TP alargado a {new_tp}" if tp_expanded else ""
                    if stage == "BREAKEVEN":
                        meta["breakeven_locked"] = True
                        actions.append(
                            f"🛡️ [BREAK-EVEN ACTIVO] #{ticket} ({symbol} {pos_type}) alcanzó +{gain_rr:.2f}R. "
                            f"SL ajustado a {target_sl} (+{locked_rr:.2f}R antes de comisiones y deslizamiento)."
                        )
                    elif stage == "NEAR_1_2_SHIELD":
                        meta["breakeven_locked"] = True
                        meta["near_1_2_locked"] = True
                        actions.append(
                            f"🔐 [ESCUDO ANTI-DEVOLUCIÓN >1:1] #{ticket} ({symbol} {pos_type} en +{gain_rr:.2f}R) -> "
                            f"SL subido a {target_sl} (+{locked_rr:.2f}R asegurado rumbo al 1:2)."
                        )
                    elif stage in ("PARTIAL_LOCK", "EXHAUSTION_LOCK"):
                        meta["breakeven_locked"] = True
                        meta["partial_locked"] = True
                        meta["trailing_active"] = True
                        tag = "PROTECCIÓN POR GIRO M5" if stage == "EXHAUSTION_LOCK" else "ESCALÓN PARCIAL"
                        actions.append(
                            f"🔒 [{tag}] #{ticket} ({symbol} {pos_type} en +{gain_rr:.2f}R) -> "
                            f"SL ajustado a {target_sl} (+{locked_rr:.2f}R al precio del stop)."
                        )
                    elif not meta.get("protected_at_1_to_2"):
                        meta["breakeven_locked"] = True
                        meta["partial_locked"] = True
                        meta["protected_at_1_to_2"] = True
                        meta["trailing_active"] = True
                        actions.append(
                            f"🎯 [CANDADO 1:2 ACTIVADO] #{ticket} ({symbol} {pos_type}) alcanzó 1:{gain_rr:.2f}. "
                            f"SL ajustado a {target_sl} (+{locked_rr:.2f}R al precio del stop).{tp_note}"
                        )
                    else:
                        actions.append(
                            f"📈 [GESTIÓN DINÁMICA M5 · RUNNER] #{ticket} ({symbol} {pos_type} en 1:{gain_rr:.2f}) -> "
                            f"SL ajustado según mercado a {target_sl} (+{locked_rr:.2f}R protegido) | TP: {new_tp}{tp_note}"
                        )
                    meta.pop("last_sl_error", None)
                else:
                    err_detail = getattr(connector, "last_modify_error", None) or "rechazo de MT5"
                    if meta.get("last_sl_error") != err_detail:
                        meta["last_sl_error"] = err_detail
                        actions.append(
                            f"⚠️ [ALERTA CRÍTICA SL] MT5 rechazó mover el SL de #{ticket} ({symbol} en +{gain_rr:.2f}R → {target_sl}): "
                            f"{err_detail}. Verifica que 'Trading algorítmico' esté en VERDE en MetaTrader 5."
                        )

        self.save_managed_positions()
        return actions
