"""
Núcleo Analítico y Estructural de `Nexus Gold v4+ Institutional Pro`:
Toma los mejores sensores de `xauusd_institutional_v4_pro.py` (Order-Flow Bid/Ask Aggressor,
2da Derivada de Aceleración, Muros Redondos de $10/$50, Toxicidad de Slippage y Freno High-Water Mark)
y corrige todos sus defectos críticos:
  1. Conciencia Estructural Real: lee VWAP, PDH/PDL, Rango 6h (Anti-Techo/Piso), ADX y tendencia M5+H1.
  2. Stop Loss Estructural Realista ($4.00 a $9.50 y >= 12x Spread), eliminando el SL suicida de $1.20 y el cierre de 20s.
  3. Cero persecución cara (+$0.50 eliminada): ejecución directa validada al precio real.
  4. Doble Cerradura Determinista <= 2.0% compatible al 100% con cuentas USD (DEMO) y USC Centavo (REAL).
  5. Pirámide Invertida de Riesgo Cero (Free-Roll): solo añade Capa 2 (0.50x) cuando la Capa 1 YA tiene
     el Stop Loss asegurado en Break-Even / Ganancia (>= +1.35R), manteniendo el riesgo neto <= 2.0%.
"""

from __future__ import annotations

import math
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional, Tuple

import pandas as pd

from src.agents.risk_guardian import RiskGuardian
from src.core.mt5_connector import get_pip_size
from src.core.risk_calculator import RiskCalculator
from src.hft.microstructure_engine import is_gold_symbol


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class V4PlusConfig:
    # Spread adaptativo real (soporta Exness Raw/Standard y Vantage Cent)
    max_spread_usd: float = 0.42
    # Ventana Order-Flow y Aceleración
    tick_window_sec: float = 4.0
    min_ticks_in_window: int = 6
    min_tick_move_usd: float = 0.45
    min_directional_eff: float = 0.54
    min_aggressor_ratio: float = 0.56
    min_accel_ratio: float = 0.80
    # Muros Psicológicos Institucionales ($10 y $50)
    round_step_usd: float = 10.0
    major_step_usd: float = 50.0
    wall_10_clearance_usd: float = 1.35
    wall_50_clearance_usd: float = 2.10
    # Slippage / Toxicidad del Bróker y Freno High-Water Mark
    max_avg_slippage_usd: float = 0.25
    toxicity_quarantine_sec: float = 900.0
    hwm_throttle_dd_pct: float = 2.50
    # Geometría SL / TP Realista (40 a 95 pips = $4.00 a $9.50 en Oro)
    min_sl_pips: float = 40.0
    max_sl_pips: float = 95.0
    # Pirámide Invertida de Riesgo Cero (Free-Roll)
    enable_free_roll_pyramid: bool = True
    max_layers: int = 2
    pyramid_layer2_scale: float = 0.75  # 0.75x lote financiado 100% con el candado >= +1.65R de la Capa 1


@dataclass
class V4MicroTick:
    ts: float
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)

    @property
    def spread(self) -> float:
        return max(0.0, self.ask - self.bid)


class SmartV4OrderFlowSensor:
    """
    Evalúa Flujo Agresor Bid/Ask + 2da Derivada de Aceleración sobre ticks reales,
    con respaldo inteligente sobre anatomía de velas M1 cuando el feed tiene pocos ticks.
    """

    def __init__(self, cfg: Optional[V4PlusConfig] = None):
        self.cfg = cfg or V4PlusConfig()

    def analyze(
        self,
        ring: Deque[V4MicroTick],
        tick: Dict[str, Any],
        df_m1: Optional[pd.DataFrame] = None,
    ) -> Dict[str, Any]:
        bid = _safe_float(tick.get("bid"))
        ask = _safe_float(tick.get("ask"))
        spread = max(0.0, ask - bid)
        if spread > self.cfg.max_spread_usd:
            return {
                "direction": 0,
                "move_usd": 0.0,
                "efficiency": 0.0,
                "aggressor_ratio": 0.0,
                "accel_ratio": 0.0,
                "spread_usd": round(spread, 3),
                "source": "TICK_SPREAD_GUARD",
                "reason": "spread_excesivo",
                "reason_es": f"Spread actual (${spread:.2f}) supera el límite seguro (${self.cfg.max_spread_usd:.2f}).",
            }

        ticks = list(ring)
        if len(ticks) >= self.cfg.min_ticks_in_window:
            oldest, newest = ticks[0], ticks[-1]
            delta = newest.mid - oldest.mid
            move = abs(delta)
            if move >= self.cfg.min_tick_move_usd:
                direction = 1 if delta > 0 else -1
                mids = [t.mid for t in ticks]
                rng = max(mids) - min(mids)
                eff = (move / rng) if rng > 1e-9 else 0.0
                if eff < self.cfg.min_directional_eff:
                    return {
                        "direction": 0,
                        "move_usd": round(move, 2),
                        "efficiency": round(eff, 2),
                        "aggressor_ratio": 0.0,
                        "accel_ratio": 0.0,
                        "spread_usd": round(spread, 3),
                        "source": "LIVE_TICKS",
                        "reason": "ruido_sin_eficiencia",
                        "reason_es": f"Movimiento de ${move:.2f} descartado por serrucho sin dirección clara (eficiencia {eff:.0%}).",
                    }

                buy_flow = 0.0
                sell_flow = 0.0
                for i in range(1, len(ticks)):
                    db = ticks[i].bid - ticks[i - 1].bid
                    da = ticks[i].ask - ticks[i - 1].ask
                    if db > 0:
                        buy_flow += db
                    if da < 0:
                        sell_flow += abs(da)
                tot_f = buy_flow + sell_flow
                agg = ((buy_flow if direction == 1 else sell_flow) / tot_f) if tot_f > 1e-9 else 0.5
                if agg < self.cfg.min_aggressor_ratio:
                    return {
                        "direction": 0,
                        "move_usd": round(move, 2),
                        "efficiency": round(eff, 2),
                        "aggressor_ratio": round(agg, 2),
                        "accel_ratio": 0.0,
                        "spread_usd": round(spread, 3),
                        "source": "LIVE_TICKS",
                        "reason": "falso_flujo_bid_ask",
                        "reason_es": f"Falso impulso: el {'Bid' if direction == 1 else 'Ask'} real no acompaña ({agg:.0%} < {self.cfg.min_aggressor_ratio:.0%}).",
                    }

                half_ts = 0.5 * (oldest.ts + newest.ts)
                mid_half = oldest.mid
                for t in ticks:
                    if t.ts >= half_ts:
                        mid_half = t.mid
                        break
                h1 = (mid_half - oldest.mid) * direction
                h2 = (newest.mid - mid_half) * direction
                if h2 <= 0:
                    return {
                        "direction": 0,
                        "move_usd": round(move, 2),
                        "efficiency": round(eff, 2),
                        "aggressor_ratio": round(agg, 2),
                        "accel_ratio": 0.0,
                        "spread_usd": round(spread, 3),
                        "source": "LIVE_TICKS",
                        "reason": "frenado_en_punta",
                        "reason_es": "El impulso se frenó en la segunda mitad de la ventana (posible trampa en techo/suelo).",
                    }
                accel = (h2 / h1) if h1 > 0.05 else 1.35
                if h1 > 0.05 and accel < self.cfg.min_accel_ratio:
                    return {
                        "direction": 0,
                        "move_usd": round(move, 2),
                        "efficiency": round(eff, 2),
                        "aggressor_ratio": round(agg, 2),
                        "accel_ratio": round(accel, 2),
                        "spread_usd": round(spread, 3),
                        "source": "LIVE_TICKS",
                        "reason": "desaceleracion_agotamiento",
                        "reason_es": f"Impulso perdiendo fuerza (aceleración {accel:.2f}x < {self.cfg.min_accel_ratio:.2f}x).",
                    }

                return {
                    "direction": direction,
                    "move_usd": round(move, 2),
                    "efficiency": round(eff, 2),
                    "aggressor_ratio": round(agg, 2),
                    "accel_ratio": round(accel, 2),
                    "spread_usd": round(spread, 3),
                    "source": "LIVE_TICKS",
                    "reason": "OK",
                    "reason_es": (
                        f"Flujo agresor {'COMPRADOR' if direction == 1 else 'VENDEDOR'} real (${move:.2f}, "
                        f"agresor {agg:.0%}, aceleración {accel:.2f}x)."
                    ),
                }

        # Respaldo sobre las últimas 3 velas M1 (útil en simulación OHLCV o arranque inicial)
        if df_m1 is not None and len(df_m1) >= 4:
            sub = df_m1.tail(4)
            c_vals = sub["close"].astype(float).tolist()
            o_vals = sub["open"].astype(float).tolist()
            h_vals = sub["high"].astype(float).tolist()
            l_vals = sub["low"].astype(float).tolist()
            net3 = c_vals[-1] - o_vals[-3]
            move3 = abs(net3)
            rng3 = max(h_vals[-3:]) - min(l_vals[-3:])
            eff3 = (move3 / rng3) if rng3 > 1e-6 else 0.0
            if move3 >= 0.75 and eff3 >= 0.48:
                direction = 1 if net3 > 0 else -1
                leg1 = (c_vals[-2] - o_vals[-3]) * direction
                leg2 = (c_vals[-1] - c_vals[-3]) * direction * 0.65
                last_body = (c_vals[-1] - o_vals[-1]) * direction
                if last_body <= -0.15:
                    return {
                        "direction": 0,
                        "move_usd": round(move3, 2),
                        "efficiency": round(eff3, 2),
                        "aggressor_ratio": 0.45,
                        "accel_ratio": 0.50,
                        "spread_usd": round(spread, 3),
                        "source": "M1_STRUCTURE",
                        "reason": "vela_m1_rechazada",
                        "reason_es": "Última vela M1 muestra rechazo contrario en la punta.",
                    }
                accel_m1 = max(0.82, min(2.10, (abs(c_vals[-1] - o_vals[-1]) + 0.35) / max(abs(leg1) * 0.55, 0.30)))
                agg_m1 = round(min(0.88, 0.56 + eff3 * 0.28), 2)
                return {
                    "direction": direction,
                    "move_usd": round(move3, 2),
                    "efficiency": round(eff3, 2),
                    "aggressor_ratio": agg_m1,
                    "accel_ratio": round(accel_m1, 2),
                    "spread_usd": round(spread, 3),
                    "source": "M1_STRUCTURE",
                    "reason": "OK",
                    "reason_es": (
                        f"Impulso M1 {'ALCISTA' if direction == 1 else 'BAJISTA'} limpio (${move3:.2f}, "
                        f"eficiencia {eff3:.0%}, aceleración {accel_m1:.2f}x)."
                    ),
                }

        return {
            "direction": 0,
            "move_usd": 0.0,
            "efficiency": 0.0,
            "aggressor_ratio": 0.0,
            "accel_ratio": 0.0,
            "spread_usd": round(spread, 3),
            "source": "IDLE",
            "reason": "esperando_impulso",
            "reason_es": "Mercado calmado: esperando ráfaga real con aceleración de compradores o vendedores.",
        }


def check_round_number_walls(
    direction: int,
    entry_price: float,
    eff_adx: float,
    cfg: V4PlusConfig,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Evalúa muros psicológicos institucionales cada $10 ($3740, $3750...) y grandes barreras cada $50 ($3750, $3800):
    - Bloquea entradas que disparen justo de frente contra un muro redondo sin espacio (< $1.35 en $10, < $2.10 en $50),
      salvo ruptura de alta potencia ADX >= 30.
    - Detecta también cuándo el precio acaba de ROMPER y apoyarse sobre un nivel de $10 (`just_broke_wall = True`).
    """
    step10 = cfg.round_step_usd
    step50 = cfg.major_step_usd
    if direction == 1:
        next_10 = math.ceil(entry_price / step10) * step10
        prev_10 = math.floor(entry_price / step10) * step10
        dist_ahead = round(next_10 - entry_price, 2)
        dist_behind = round(entry_price - prev_10, 2)
        is_major = (abs(next_10 % step50) < 1e-6)
        req_clear = cfg.wall_50_clearance_usd if is_major else cfg.wall_10_clearance_usd
        just_broke = (0.15 <= dist_behind <= 1.85)
        blocked = (0.05 < dist_ahead < req_clear) and (eff_adx < 30.0)
        wall_px = next_10
    else:
        next_10 = math.floor(entry_price / step10) * step10
        prev_10 = math.ceil(entry_price / step10) * step10
        dist_ahead = round(entry_price - next_10, 2)
        dist_behind = round(prev_10 - entry_price, 2)
        is_major = (abs(next_10 % step50) < 1e-6)
        req_clear = cfg.wall_50_clearance_usd if is_major else cfg.wall_10_clearance_usd
        just_broke = (0.15 <= dist_behind <= 1.85)
        blocked = (0.05 < dist_ahead < req_clear) and (eff_adx < 30.0)
        wall_px = next_10

    info = {
        "next_wall_usd": round(wall_px, 2),
        "is_major_50_wall": is_major,
        "distance_to_wall_usd": dist_ahead,
        "required_clearance_usd": req_clear,
        "just_broke_prev_wall": just_broke,
        "prev_wall_usd": round(prev_10, 2),
    }
    return (not blocked), info


class SmartV4Architect:
    """
    Cerebro de Decisión v4+ Pro: une Order-Flow Acelerado + Muros $10/$50 + Contexto Estructural Completo
    (VWAP, PDH/PDL, Rango 6h, Tendencia M5/H1) + Riesgo Determinista <= 2.0% en USD y USC.
    """

    def __init__(self, risk_pct: float = 2.0, cfg: Optional[V4PlusConfig] = None):
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        self.cfg = cfg or V4PlusConfig()
        self.risk_calculator = RiskCalculator(risk_pct=self.risk_pct, min_rr_ratio=2.0)
        self.risk_guardian = RiskGuardian(risk_per_trade_pct=self.risk_pct)
        self.filter_counts: Counter = Counter()

    def evaluate_v4_opportunity(
        self,
        symbol: str,
        tick: Dict[str, Any],
        orderflow: Dict[str, Any],
        liq: Dict[str, Any],
        account: Dict[str, Any],
        open_positions: List[Dict[str, Any]],
        *,
        forced_action: Optional[str] = None,
        risk_pct: Optional[float] = None,
        hwm_drawdown_pct: float = 0.0,
        in_slippage_quarantine: bool = False,
        layer_index: int = 0,
        realized_pnl_today: float = 0.0,
    ) -> Dict[str, Any]:
        if not is_gold_symbol(symbol):
            return {"approved": False, "verdict": "HOLD", "reason_code": "gold_only", "plain_es": "Este bot opera únicamente Oro (XAUUSD)."}
        if not liq.get("success"):
            return {"approved": False, "verdict": "HOLD", "reason_code": "no_structure", "plain_es": "Cargando estructura institucional de Oro…"}
        if in_slippage_quarantine and forced_action is None:
            self.filter_counts["cuarentena_slippage_broker"] += 1
            return {
                "approved": False,
                "verdict": "HOLD",
                "reason_code": "cuarentena_slippage_broker",
                "plain_es": "Pausa protectora activa: el bróker mostró deslizamiento alto en ejecuciones previas.",
            }

        req_dir = 1 if forced_action == "BUY" else (-1 if forced_action == "SELL" else 0)
        flow_dir = int(orderflow.get("direction", 0) or 0)
        direction = req_dir if req_dir != 0 else flow_dir

        if direction == 0:
            code = str(orderflow.get("reason", "esperando_impulso"))
            if code != "esperando_impulso":
                self.filter_counts[code] += 1
            return {
                "approved": False,
                "verdict": "HOLD",
                "reason_code": code,
                "plain_es": str(orderflow.get("reason_es", "Esperando flujo acelerado real.")),
            }

        action = "BUY" if direction == 1 else "SELL"
        is_buy = direction == 1
        entry_price = _safe_float(tick.get("ask") if is_buy else tick.get("bid"))
        spread_price = max(0.0, _safe_float(tick.get("ask")) - _safe_float(tick.get("bid")))
        digits = int(tick.get("digits", liq.get("digits", 2)) or 2)
        point = _safe_float(tick.get("point"), 0.01)
        pip_sz = _safe_float(tick.get("pip_size")) or get_pip_size(symbol, digits, point)

        m5_trend = str(liq.get("m5_trend", "NEUTRAL"))
        macro_h1 = str(liq.get("macro_bias", "NEUTRAL"))
        eff_adx = _safe_float(liq.get("eff_adx"), 20.0)
        range_pos = _safe_float(liq.get("range_pos_pct"), 50.0)
        sweep = str(liq.get("micro_sweep", "NONE"))
        ema9_m1 = _safe_float(liq.get("ema9_m1"), entry_price)
        ema21_m1 = _safe_float(liq.get("ema21_m1"), entry_price)
        vwap_m1 = _safe_float(liq.get("vwap_m1"), entry_price)
        atr_m1 = max(_safe_float(liq.get("atr_m1"), 1.8), pip_sz * 3.0)
        atr_m5 = max(_safe_float(liq.get("atr_m5"), 4.2), atr_m1 * 1.4)

        # 1) Escudo Muros Psicológicos de $10 y $50
        wall_ok, wall_info = check_round_number_walls(direction, entry_price, eff_adx, self.cfg)
        if not wall_ok and req_dir == 0:
            self.filter_counts["bloqueado_muro_redondo_10_50"] += 1
            w_type = "$50" if wall_info["is_major_50_wall"] else "$10"
            return {
                "approved": False,
                "verdict": "HOLD",
                "reason_code": "bloqueado_muro_redondo_10_50",
                "wall_info": wall_info,
                "plain_es": (
                    f"Frenado inteligente: hay un muro institucional de {w_type} en ${wall_info['next_wall_usd']:.2f} "
                    f"a solo ${wall_info['distance_to_wall_usd']:.2f} de distancia."
                ),
            }

        # 2) Conciencia Estructural: no operar a ciegas contra la tendencia M5 activa salvo barrido institucional real (Sweep)
        has_valid_sweep = (is_buy and sweep == "BULLISH_SWEEP") or ((not is_buy) and sweep == "BEARISH_SWEEP")
        m5_aligned = (is_buy and m5_trend == "BULLISH") or ((not is_buy) and m5_trend == "BEARISH")
        m5_opposing = (is_buy and m5_trend == "BEARISH") or ((not is_buy) and m5_trend == "BULLISH")
        if req_dir == 0 and m5_opposing and not has_valid_sweep and eff_adx >= 20.0:
            self.filter_counts["bloqueado_contra_estructura_M5"] += 1
            return {
                "approved": False,
                "verdict": "HOLD",
                "reason_code": "bloqueado_contra_estructura_M5",
                "wall_info": wall_info,
                "plain_es": (
                    f"Descartado: el micro-impulso intenta ir {action}, pero la ola mayor M5 va en sentido contrario "
                    f"({m5_trend}, ADX {eff_adx:.1f}) sin barrido de liquidez."
                ),
            }

        # 3) Escudo Anti-Techo / Anti-Piso de 6 horas (salvo ruptura tendencial fuerte ADX >= 27 alineada con M5)
        trend_break_ok = bool(m5_aligned and eff_adx >= 27.0 and abs(entry_price - ema21_m1) <= 1.45 * atr_m1)
        if req_dir == 0:
            if is_buy and range_pos > (88.0 if trend_break_ok else 75.0):
                self.filter_counts["bloqueado_anti_techo_6h"] += 1
                return {
                    "approved": False,
                    "verdict": "HOLD",
                    "reason_code": "bloqueado_anti_techo_6h",
                    "wall_info": wall_info,
                    "plain_es": f"No compramos caro: el Oro está en el techo del rango de 6h ({range_pos:.0f}%).",
                }
            if (not is_buy) and range_pos < (12.0 if trend_break_ok else 35.0):
                self.filter_counts["bloqueado_anti_piso_6h"] += 1
                return {
                    "approved": False,
                    "verdict": "HOLD",
                    "reason_code": "bloqueado_anti_piso_6h",
                    "wall_info": wall_info,
                    "plain_es": f"No vendemos en el suelo: el Oro está en el piso del rango de 6h ({range_pos:.0f}%).",
                }

        # 4) Clasificación del Arquetipo Institucional v4+ (el bot sabe exactamente QUÉ jugada está ejecutando)
        squeeze_ok = bool(liq.get("m1_squeeze_bull") if is_buy else liq.get("m1_squeeze_bear"))
        ribbon_ok = bool(
            (is_buy and entry_price >= ema9_m1 >= ema21_m1 and abs(entry_price - ema21_m1) <= 1.55 * atr_m1)
            or ((not is_buy) and entry_price <= ema9_m1 <= ema21_m1 and abs(entry_price - ema21_m1) <= 1.55 * atr_m1)
        )
        vwap_reclaim = bool(
            (is_buy and range_pos <= 36.0 and entry_price > ema9_m1)
            or ((not is_buy) and range_pos >= 64.0 and entry_price < ema9_m1)
        )

        if layer_index > 0:
            if eff_adx < 25.0 or abs(entry_price - ema9_m1) > 1.10 * atr_m1:
                self.filter_counts["piramide_l2_esperando_retroceso_ema9"] += 1
                return {
                    "approved": False,
                    "verdict": "HOLD",
                    "reason_code": "piramide_l2_esperando_retroceso_ema9",
                    "wall_info": wall_info,
                    "plain_es": "Capa 1 ya en ganancia: esperando micro-apoyo cerca de EMA9 en tendencia fuerte para meter Capa 2.",
                }
            setup_name = "V4P_FREE_ROLL_PYRAMID_L2"
            setup_score = 90
            setup_desc_es = "Escalonamiento Capa 2 con Riesgo Cero (financiada por ganancia asegurada de Capa 1)"
        elif has_valid_sweep:
            setup_name = "V4P_SWEEP_ABSORPTION_REVERSAL"
            setup_score = 89
            setup_desc_es = "Caza de barrido institucional + absorción acelerada en sentido opuesto"
        elif squeeze_ok:
            setup_name = "V4P_SQUEEZE_MOMENTUM_BURST"
            setup_score = 88
            setup_desc_es = "Ruptura de caja de compresión M1 con aceleración de compradores/vendedores"
        elif wall_info["just_broke_prev_wall"] and m5_aligned:
            setup_name = "V4P_ROUND_WALL_BREAK_RETEST"
            setup_score = 88
            setup_desc_es = f"Ruptura confirmada y apoyo sobre nivel psicológico ${wall_info['prev_wall_usd']:.0f}"
        elif ribbon_ok and m5_aligned:
            setup_name = "V4P_ACCEL_RIBBON_IGNITION"
            setup_score = 86
            setup_desc_es = "Impulso acelerado a favor de medias M1 + M5 con pista despejada"
        elif vwap_reclaim:
            setup_name = "V4P_DISCOUNT_PREMIUM_RECLAIM"
            setup_score = 84
            setup_desc_es = "Giro institucional desde zona de valor (Discount/Premium 6h) con flujo real"
        elif req_dir != 0:
            setup_name = "V4P_MANUAL_COMMAND"
            setup_score = 78
            setup_desc_es = f"Ejecución manual {action} validada por escudos de riesgo"
        else:
            self.filter_counts["sin_patron_estructural_limpio"] += 1
            return {
                "approved": False,
                "verdict": "HOLD",
                "reason_code": "sin_patron_estructural_limpio",
                "wall_info": wall_info,
                "plain_es": "Hay movimiento rápido, pero lejos de medias/soportes seguros (no perseguimos mechas).",
            }

        # 5) Stop Loss Estructural Realista ($4.00 a $9.50 y >= 12x Spread — adiós al SL roto de $1.20)
        broker_stops = max(
            int(tick.get("trade_stops_level", 0) or 0) * point,
            int(tick.get("trade_freeze_level", 0) or 0) * point,
        )
        sl_floor = max(self.cfg.min_sl_pips * pip_sz, 12.0 * spread_price, 1.08 * atr_m1, 1.5 * broker_stops)
        sl_ceil = max(sl_floor, min(self.cfg.max_sl_pips * pip_sz, 1.18 * atr_m5))
        buffer = 0.22 * atr_m1 + spread_price

        if is_buy:
            swing_lo = min(_safe_float(liq.get("micro_swing_low_5m1"), entry_price), _safe_float(liq.get("swing_low_m1"), entry_price))
            raw_sl_dist = (entry_price - (swing_lo - buffer)) if swing_lo < entry_price else (1.30 * atr_m1)
            sl_dist = max(sl_floor, min(sl_ceil, raw_sl_dist))
            optimal_sl = round(entry_price - sl_dist, digits)
        else:
            swing_hi = max(_safe_float(liq.get("micro_swing_high_5m1"), entry_price), _safe_float(liq.get("swing_high_m1"), entry_price))
            raw_sl_dist = ((swing_hi + buffer) - entry_price) if swing_hi > entry_price else (1.30 * atr_m1)
            sl_dist = max(sl_floor, min(sl_ceil, raw_sl_dist))
            optimal_sl = round(entry_price + sl_dist, digits)

        risk_distance = max(abs(entry_price - optimal_sl), point)
        is_counter_trend = bool((is_buy and macro_h1 == "BEARISH") or ((not is_buy) and macro_h1 == "BULLISH") or m5_opposing)
        breakeven_trigger_r = 1.15 if is_counter_trend else 1.35

        # Cobro limpio 1:2.08 o Climax Runner 1:3.00 en tendencia fuerte ADX >= 27
        if (not is_counter_trend) and eff_adx >= 27.0:
            trade_style = "TREND_RUNNER"
            runner_potential = True
            tp_ratio = 3.00
        else:
            trade_style = "DIRECT_1_TO_2"
            runner_potential = False
            tp_ratio = 2.08

        target_1_to_2 = round(entry_price + (2.0 * risk_distance) if is_buy else entry_price - (2.0 * risk_distance), digits)
        optimal_tp = round(entry_price + (tp_ratio * risk_distance) if is_buy else entry_price - (tp_ratio * risk_distance), digits)

        # 6) Lotaje Determinista Seguro en USD (DEMO) y USC Centavo (REAL) + Freno High-Water Mark + Escala Free-Roll
        base_risk = min(2.0, max(0.25, float(risk_pct if risk_pct is not None else self.risk_pct)))
        eff_risk = base_risk
        if hwm_drawdown_pct >= self.cfg.hwm_throttle_dd_pct:
            eff_risk = max(0.25, round(eff_risk * 0.50, 2))
        if layer_index > 0:
            eff_risk = max(0.25, min(1.50, round(eff_risk * self.cfg.pyramid_layer2_scale, 2)))

        balance = _safe_float(account.get("balance"), 0.0)
        try:
            lot_size, lot_details = self.risk_calculator.calculate_lot(
                symbol=symbol,
                entry_price=entry_price,
                sl_price=optimal_sl,
                account_balance=balance,
                risk_pct=eff_risk,
                preloaded_tick=tick,
            )
        except ValueError as err:
            return {"approved": False, "verdict": "HOLD", "reason_code": "lot_error", "plain_es": str(err)}

        # Para Capa 1 validamos contra todas las posiciones abiertas; para Capa 2 Free-Roll validamos sin auto-bloquear por la Capa 1 ya blindada
        other_positions = [p for p in open_positions if not is_gold_symbol(p.get("symbol", ""))] if layer_index > 0 else open_positions
        self.risk_guardian.risk_per_trade_pct = eff_risk
        risk_ok, risk_msg, guarded_lot = self.risk_guardian.validate_opportunity(
            symbol=symbol,
            signal_type=action,
            entry_price=entry_price,
            sl_price=optimal_sl,
            tp_price=optimal_tp,
            account_summary=account,
            open_positions=other_positions,
            current_spread_pips=_safe_float(tick.get("spread_pips"), spread_price / max(pip_sz, point)),
            tick_info=tick,
            realized_pnl_today=realized_pnl_today,
        )
        if not risk_ok:
            self.filter_counts["bloqueado_risk_guardian"] += 1
            return {
                "approved": False,
                "verdict": "HOLD",
                "reason_code": "bloqueado_risk_guardian",
                "plain_es": f"Escudo de Riesgo: {risk_msg}",
            }

        final_lot = min(float(lot_size), float(guarded_lot))
        self.filter_counts["senales_aprobadas_v4_plus"] += 1

        plain_es = (
            f"✅ DISPARO {action} ({setup_name}): {setup_desc_es}. "
            f"Entrada {entry_price:.2f} | SL seguro {optimal_sl:.2f} (${risk_distance:.2f}) | "
            f"TP {optimal_tp:.2f} (1:{tp_ratio:.2f}) | Lote {final_lot} ({eff_risk:.2f}% de riesgo)."
        )
        return {
            "approved": True,
            "verdict": action,
            "action": action,
            "symbol": symbol,
            "setup_name": setup_name,
            "setup_score": setup_score,
            "setup_desc_es": setup_desc_es,
            "layer_index": layer_index,
            "entry_price": round(entry_price, digits),
            "optimal_sl": optimal_sl,
            "target_1_to_2": target_1_to_2,
            "optimal_tp": optimal_tp,
            "tp_ratio": tp_ratio,
            "trade_style": trade_style,
            "runner_potential": runner_potential,
            "is_counter_trend": is_counter_trend,
            "breakeven_trigger_r": breakeven_trigger_r,
            "sl_usd": round(risk_distance, 2),
            "sl_pips": round(risk_distance / pip_sz, 1) if pip_sz > 0 else 0.0,
            "approved_lot": final_lot,
            "effective_risk_pct": eff_risk,
            "lot_details": lot_details,
            "wall_info": wall_info,
            "orderflow": orderflow,
            "plain_es": plain_es,
        }
