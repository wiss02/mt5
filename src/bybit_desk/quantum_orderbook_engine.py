"""
Motor Cuántico de Libro de Órdenes Nivel 2 & Microestructura Cripto 24/7 (`QuantumOrderBookEngine`).
Integra:
1. Detector Matemático Anti-Acumulación: Exponente Fractal de Hurst H(t) + Eficiencia de Kaufman (ER) + ADX.
2. Filtro de Kalman Cinemático 2D (precio filtrado y velocidad porcentual firmada).
3. Microestructura Real Bybit L2: Order-Book Imbalance (OBI 5/25), Micro-Price de Stoikov, Muros de Ballenas,
   Cinta de Aggressor Trades y Combustible de Liquidaciones (Funding Rate).
4. Probabilidad de Primera Pasada de Kolmogorov P(tau_TP < tau_SL) neta de spread y comisión ida-y-vuelta Bybit.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import ta


BYBIT_TAKER_FEE_RATE = 0.00055  # 0.055% por lado -> 0.11% ida y vuelta


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def compute_hurst_and_efficiency(closes: np.ndarray) -> Tuple[float, float]:
    """
    Calcula:
    - Exponente de Hurst local H(t) en lags [1, 2, 3, 5, 8] (0.5 = ruido browniano, >0.55 = persistencia, <0.45 = reversión).
    - Kaufman Efficiency Ratio ER en las últimas 16 velas (0.0 = serrucho puro, 1.0 = línea recta).
    """
    n = len(closes)
    if n < 22:
        return 0.50, 0.30

    log_p = np.log(np.maximum(closes[-45:], 1e-9))
    lags = [1, 2, 3, 5, 8]
    xs: List[float] = []
    ys: List[float] = []
    for lag in lags:
        if len(log_p) <= lag + 2:
            continue
        diffs = log_p[lag:] - log_p[:-lag]
        std = float(np.std(diffs))
        if std > 1e-12:
            xs.append(math.log(lag))
            ys.append(math.log(std))

    hurst = 0.50
    if len(xs) >= 3:
        slope = float(np.polyfit(xs, ys, 1)[0])
        hurst = max(0.25, min(0.82, slope))

    win = closes[-17:]
    net_move = abs(float(win[-1] - win[0]))
    path_move = float(np.sum(np.abs(np.diff(win))))
    er = (net_move / path_move) if path_move > 1e-12 else 0.0
    return round(hurst, 3), round(max(0.0, min(1.0, er)), 3)


def run_kalman_2d_bps(closes: np.ndarray) -> Dict[str, float]:
    """
    Filtro de Kalman Cinemático 2D sobre log-precios:
    Retorna precio suavizado, velocidad firmada en bps/vela y Z-Score de velocidad.
    """
    if len(closes) < 10:
        px = float(closes[-1]) if len(closes) else 0.0
        return {"kalman_price": px, "vel_bps": 0.0, "vel_z": 0.0, "sigma_bps": 15.0}

    arr = closes[-50:].astype(float)
    log_y = np.log(np.maximum(arr, 1e-9))
    rets = np.diff(log_y)
    obs_var = max(float(np.var(rets)) * 0.55, 1e-8)
    q_pos = obs_var * 0.18
    q_vel = obs_var * 0.06

    x = np.array([log_y[0], 0.0], dtype=float)
    p_mat = np.array([[obs_var, 0.0], [0.0, obs_var]], dtype=float)
    f_mat = np.array([[1.0, 1.0], [0.0, 1.0]], dtype=float)
    q_mat = np.array([[q_pos, 0.0], [0.0, q_vel]], dtype=float)
    h_vec = np.array([1.0, 0.0], dtype=float)

    for z in log_y[1:]:
        x_pred = f_mat @ x
        p_pred = f_mat @ p_mat @ f_mat.T + q_mat
        innov = z - (h_vec @ x_pred)
        s_val = float(h_vec @ p_pred @ h_vec.T + obs_var)
        k_gain = (p_pred @ h_vec.T) / max(s_val, 1e-12)
        x = x_pred + k_gain * innov
        p_mat = (np.eye(2) - np.outer(k_gain, h_vec)) @ p_pred

    vel_bps = float(x[1]) * 10_000.0
    vel_std_bps = math.sqrt(max(float(p_mat[1, 1]), 1e-10)) * 10_000.0
    sigma_bps = max(float(np.std(rets[-20:])) * 10_000.0, 4.0)
    return {
        "kalman_price": float(math.exp(x[0])),
        "vel_bps": round(vel_bps, 2),
        "vel_z": round(vel_bps / max(vel_std_bps, 1.0), 2),
        "sigma_bps": round(sigma_bps, 2),
    }


def kolmogorov_barrier_win_prob(
    *,
    drift_bps_per_bar: float,
    sigma_bps_per_bar: float,
    sl_dist_bps: float,
    tp_dist_bps: float,
) -> float:
    """
    Solución analítica de la ecuación backward de Kolmogorov con amortiguamiento realista
    de deriva por horizonte multi-vela (Ornstein-Uhlenbeck velocity decay):
    Evita saturaciones irreales (94%) cuando las barreras SL/TP están a varias velas M5.
    """
    a = max(float(sl_dist_bps), 1.0)
    b = max(float(tp_dist_bps), 1.0)
    sigma = max(float(sigma_bps_per_bar), 3.0)
    # Número estimado de velas M5 hasta resolver la barrera -> amortigua persistencia de la deriva
    est_bars = max(1.5, ((a * b) / max(sigma ** 2, 4.0)) ** 0.5)
    eff_mu = float(drift_bps_per_bar) / (1.0 + 0.55 * est_bars)
    var = max(sigma ** 2, 4.0)

    base_neutral = a / (a + b)
    gamma = (2.0 * eff_mu) / var
    if abs(gamma * (a + b)) < 1e-4:
        return round(max(0.08, min(0.84, base_neutral)), 4)

    arg_a = max(-12.0, min(12.0, -gamma * a))
    arg_ab = max(-12.0, min(12.0, -gamma * (a + b)))
    denom = 1.0 - math.exp(arg_ab)
    if abs(denom) < 1e-9:
        return round(max(0.08, min(0.84, base_neutral)), 4)

    prob = (1.0 - math.exp(arg_a)) / denom
    return round(max(0.08, min(0.84, prob)), 4)


def compute_ou_reversion_speed(closes: np.ndarray) -> float:
    """Estima la velocidad de reversión a la media theta de Ornstein-Uhlenbeck dX = theta*(mu - X)dt + sigma dW."""
    if len(closes) < 20:
        return 0.05
    log_p = np.log(np.maximum(closes[-40:], 1e-9))
    x_prev = log_p[:-1] - np.mean(log_p)
    dx = np.diff(log_p)
    denom = float(np.dot(x_prev, x_prev))
    if denom <= 1e-12:
        return 0.05
    beta = -float(np.dot(x_prev, dx)) / denom
    return round(max(0.005, min(0.85, beta)), 4)


def fractional_kelly_bybit_pct(win_prob: float, net_reward_r: float, max_risk_pct: float = 2.0) -> Tuple[float, float]:
    """
    Criterio de Kelly Fraccional (0.35x Kelly institucional) acotado estrictamente a <= 2.0%:
    f* = (p * b - q) / b.
    Retorna (allocated_risk_pct, pure_kelly_pct).
    """
    b = max(0.5, float(net_reward_r))
    p = max(0.01, min(0.95, float(win_prob)))
    q = 1.0 - p
    pure = max(0.0, (p * b - q) / b) * 100.0
    if pure <= 0.0:
        return 0.0, 0.0
    alloc = min(float(max_risk_pct), 2.0, max(0.65, round(pure * 0.35, 2)))
    return alloc, round(pure, 2)


class QuantumOrderBookEngine:
    """Analizador cuantitativo avanzado en milisegundos para Futuros Perpetuos USDT de Bybit."""

    def __init__(self) -> None:
        # Memoria con estado entre snapshots para calcular OFI (Cont-Kukanov-Stoikov), Hawkes y retiros de muros
        self._prev_ob_state: Dict[str, Dict[str, Any]] = {}

    def analyze_market(
        self,
        *,
        symbol: str,
        ticker: Dict[str, Any],
        df_m5: pd.DataFrame,
        df_m15: Optional[pd.DataFrame] = None,
        df_h1: Optional[pd.DataFrame] = None,
        orderbook: Optional[Dict[str, Any]] = None,
        trade_flow: Optional[Dict[str, Any]] = None,
        max_leverage: float = 4.0,
    ) -> Dict[str, Any]:
        sym = (symbol or "").upper()
        if df_m5 is None or len(df_m5) < 40:
            return {"success": False, "symbol": sym, "status": "INSUFFICIENT_DATA"}

        closes_m5 = df_m5["close"].to_numpy(dtype=float)
        highs_m5 = df_m5["high"].to_numpy(dtype=float)
        lows_m5 = df_m5["low"].to_numpy(dtype=float)
        vols_m5 = df_m5["turnover"].to_numpy(dtype=float)

        live_px = _safe_float(
            (orderbook or {}).get("mid_price") or ticker.get("last_price"),
            float(closes_m5[-1]),
        )
        if live_px <= 0:
            return {"success": False, "symbol": sym, "status": "NO_PRICE"}

        # 1) Indicadores M5 + Rango de 6h (72 velas M5) + VWAP Intradía
        ema9_s = ta.trend.ema_indicator(df_m5["close"], window=9)
        ema21_s = ta.trend.ema_indicator(df_m5["close"], window=21)
        ema50_s = ta.trend.ema_indicator(df_m5["close"], window=50)
        atr_s = ta.volatility.average_true_range(df_m5["high"], df_m5["low"], df_m5["close"], window=14)
        adx_ind = ta.trend.ADXIndicator(df_m5["high"], df_m5["low"], df_m5["close"], window=14)

        ema9 = _safe_float(ema9_s.iloc[-1], live_px)
        ema21 = _safe_float(ema21_s.iloc[-1], live_px)
        ema50 = _safe_float(ema50_s.iloc[-1], live_px)
        atr_m5 = max(_safe_float(atr_s.iloc[-1], live_px * 0.003), live_px * 0.0006)
        adx_m5 = _safe_float(adx_ind.adx().iloc[-1], 18.0)

        # Sesgo H1 y M15
        h1_bias = "NEUTRAL"
        if df_h1 is not None and len(df_h1) >= 25:
            h1_e21 = _safe_float(ta.trend.ema_indicator(df_h1["close"], window=21).iloc[-1], live_px)
            h1_e50 = _safe_float(ta.trend.ema_indicator(df_h1["close"], window=min(50, len(df_h1) - 1)).iloc[-1], h1_e21)
            if live_px > h1_e21 >= h1_e50 * 0.9995:
                h1_bias = "BULLISH"
            elif live_px < h1_e21 <= h1_e50 * 1.0005:
                h1_bias = "BEARISH"

        m15_bias = "NEUTRAL"
        atr_m15 = atr_m5 * 1.85
        fvg_bull: Optional[Tuple[float, float]] = None
        fvg_bear: Optional[Tuple[float, float]] = None
        if df_m15 is not None and len(df_m15) >= 25:
            m15_e21 = _safe_float(ta.trend.ema_indicator(df_m15["close"], window=21).iloc[-1], live_px)
            m15_e50 = _safe_float(ta.trend.ema_indicator(df_m15["close"], window=min(50, len(df_m15) - 1)).iloc[-1], m15_e21)
            atr_m15 = max(_safe_float(ta.volatility.average_true_range(df_m15["high"], df_m15["low"], df_m15["close"], window=14).iloc[-1], atr_m15), atr_m5)
            if live_px >= m15_e21 and m15_e21 >= m15_e50 * 0.9995:
                m15_bias = "BULLISH"
            elif live_px <= m15_e21 and m15_e21 <= m15_e50 * 1.0005:
                m15_bias = "BEARISH"
            # Detectar FVG reciente en M15
            for idx in range(len(df_m15) - 2, max(2, len(df_m15) - 14), -1):
                h_prev = float(df_m15["high"].iloc[idx - 2])
                l_curr = float(df_m15["low"].iloc[idx])
                l_prev = float(df_m15["low"].iloc[idx - 2])
                h_curr = float(df_m15["high"].iloc[idx])
                if fvg_bull is None and l_curr > h_prev:
                    fvg_bull = (h_prev, l_curr)
                if fvg_bear is None and h_curr < l_prev:
                    fvg_bear = (h_curr, l_prev)

        # Rango de 6h (Anti-Piso / Anti-Techo) y VWAP de 6h
        w_6h = min(len(df_m5), 72)
        high_6h = float(np.max(highs_m5[-w_6h:]))
        low_6h = float(np.min(lows_m5[-w_6h:]))
        span_6h = max(high_6h - low_6h, atr_m5 * 2.0)
        range_pos_pct = max(0.0, min(100.0, ((live_px - low_6h) / span_6h) * 100.0))

        tp_arr = (highs_m5[-w_6h:] + lows_m5[-w_6h:] + closes_m5[-w_6h:]) / 3.0
        w_arr = np.maximum(vols_m5[-w_6h:], 1.0)
        vwap_6h = float(np.sum(tp_arr * w_arr) / np.sum(w_arr))
        vwap_std = max(float(np.sqrt(np.sum(w_arr * (tp_arr - vwap_6h) ** 2) / np.sum(w_arr))), atr_m5 * 0.6)
        vwap_z = (live_px - vwap_6h) / vwap_std

        # Swings locales M5 (últimas 18 velas sin contar la actual) para Precio A y barridos
        recent_swing_low = float(np.min(lows_m5[-18:-1]))
        recent_swing_high = float(np.max(highs_m5[-18:-1]))
        swept_low_reclaimed = bool(float(lows_m5[-2]) <= recent_swing_low * 1.0004 and live_px > recent_swing_low)
        swept_high_rejected = bool(float(highs_m5[-2]) >= recent_swing_high * 0.9996 and live_px < recent_swing_high)

        # 2) Matemática Cuántica: Hurst + Eficiencia + Ornstein-Uhlenbeck + Kalman 2D
        hurst, eff_er = compute_hurst_and_efficiency(closes_m5)
        ou_theta = compute_ou_reversion_speed(closes_m5)
        kalman = run_kalman_2d_bps(closes_m5)

        # 3) Telemetría Avanzada Libro de Órdenes L2: Stoikov OFI + VPIN + Kyle's Lambda + Hawkes Burst
        ob = orderbook or {}
        tf = trade_flow or {}
        obi_5 = _safe_float(ob.get("obi_5_pct"), 0.0)
        obi_25 = _safe_float(ob.get("obi_25_pct"), 0.0)
        micro_shift_bps = _safe_float(ob.get("micro_shift_bps"), 0.0)
        agg_delta_pct = _safe_float(tf.get("aggressor_delta_pct"), 0.0)
        funding_bps = _safe_float(ticker.get("funding_rate_bps"), 0.0)
        spread_bps = _safe_float(ob.get("spread_bps", ticker.get("spread_bps")), 1.0)

        top_bids = ob.get("top_bids") or []
        top_asks = ob.get("top_asks") or []
        b0_px = _safe_float(ob.get("best_bid"), live_px)
        a0_px = _safe_float(ob.get("best_ask"), live_px)
        b0_usd = _safe_float(top_bids[0].get("usdt"), 0.0) if top_bids else _safe_float(ob.get("bid_depth_25_usd"), 0.0) * 0.1
        a0_usd = _safe_float(top_asks[0].get("usdt"), 0.0) if top_asks else _safe_float(ob.get("ask_depth_25_usd"), 0.0) * 0.1
        b25_usd = max(1.0, _safe_float(ob.get("bid_depth_25_usd"), 1.0))
        a25_usd = max(1.0, _safe_float(ob.get("ask_depth_25_usd"), 1.0))
        usdt_per_sec = _safe_float(tf.get("usdt_per_sec"), 0.0)

        prev = self._prev_ob_state.get(sym)
        ofi_pct = obi_5 * 0.5
        hawkes_intensity = 1.0
        wall_event = ""
        if prev:
            # Ecuación de Cont-Kukanov-Stoikov (OFI sobre colas Bid/Ask + delta de profundidad L2)
            eb = (b0_usd if b0_px >= prev["b0_px"] else 0.0) - (prev["b0_usd"] if b0_px <= prev["b0_px"] else 0.0)
            ea = (a0_usd if a0_px <= prev["a0_px"] else 0.0) - (prev["a0_usd"] if a0_px >= prev["a0_px"] else 0.0)
            ofi_raw = (eb - ea) + 0.35 * ((b25_usd - prev["b25_usd"]) - (a25_usd - prev["a25_usd"]))
            norm_scale = max(100.0, 0.25 * (b25_usd + a25_usd))
            ofi_pct = max(-100.0, min(100.0, (ofi_raw / norm_scale) * 100.0))

            base_rate = max(50.0, prev["ema_usdt_s"])
            hawkes_intensity = round(max(0.2, min(9.9, usdt_per_sec / base_rate)), 2)

            cur_bw = _safe_float((ob.get("whale_bid_wall") or {}).get("usdt"), 0.0)
            cur_aw = _safe_float((ob.get("whale_ask_wall") or {}).get("usdt"), 0.0)
            if cur_bw >= prev["bw_usd"] * 1.85 and cur_bw >= 80_000.0 and cur_bw >= b25_usd * 0.38:
                wall_event = f"MURO_COMPRA_PLANTADO:${cur_bw:,.0f}@{(ob.get('whale_bid_wall') or {}).get('price')}"
            elif cur_aw >= prev["aw_usd"] * 1.85 and cur_aw >= 80_000.0 and cur_aw >= a25_usd * 0.38:
                wall_event = f"MURO_VENTA_PLANTADO:${cur_aw:,.0f}@{(ob.get('whale_ask_wall') or {}).get('price')}"
            elif prev["aw_usd"] >= 120_000.0 and cur_aw <= prev["aw_usd"] * 0.42 and ofi_pct > 18.0:
                wall_event = f"ABSORCION_ASK_BALLENA:retirado muro vendedor previo (${prev['aw_usd']:,.0f})"
            elif prev["bw_usd"] >= 120_000.0 and cur_bw <= prev["bw_usd"] * 0.42 and ofi_pct < -18.0:
                wall_event = f"ABSORCION_BID_BALLENA:retirado muro comprador previo (${prev['bw_usd']:,.0f})"

        ema_rate = (0.82 * prev["ema_usdt_s"] + 0.18 * max(50.0, usdt_per_sec)) if prev else max(150.0, usdt_per_sec)
        self._prev_ob_state[sym] = {
            "b0_px": b0_px,
            "a0_px": a0_px,
            "b0_usd": b0_usd,
            "a0_usd": a0_usd,
            "b25_usd": b25_usd,
            "a25_usd": a25_usd,
            "bw_usd": _safe_float((ob.get("whale_bid_wall") or {}).get("usdt"), 0.0),
            "aw_usd": _safe_float((ob.get("whale_ask_wall") or {}).get("usdt"), 0.0),
            "ema_usdt_s": ema_rate,
        }

        # VPIN (Probabilidad de Trading Informado sincronizado por volumen, 0..1)
        buy_agg = _safe_float(tf.get("buy_aggressor_usd"), 0.0)
        sell_agg = _safe_float(tf.get("sell_aggressor_usd"), 0.0)
        tape_imb = abs(buy_agg - sell_agg) / max(1.0, buy_agg + sell_agg) if (buy_agg + sell_agg) > 0 else abs(agg_delta_pct) / 100.0
        vpin = round(max(0.05, min(0.98, 0.62 * tape_imb + 0.38 * (abs(obi_25) / 100.0))), 3)

        # Kyle's Lambda normalizado (impacto de precio / delgadez del libro opuesto, 0..100)
        book_liq = b25_usd + a25_usd
        kyle_lambda = round(min(99.0, (kalman["sigma_bps"] / max(1.0, math.log10(max(1000.0, book_liq)))) * 3.2), 2)

        # Detector Anti-Acumulación (Cajón Muerto: ADX débil + baja eficiencia direccional de Kaufman)
        is_accumulation_chop = bool(
            adx_m5 < 19.0
            and eff_er < 0.22
            and not (swept_low_reclaimed or swept_high_rejected)
            and abs(obi_25) < 35.0
        )

        # 4) Determinar Dirección Candidata y Régimen Cuántico
        bull_ribbon = ema9 >= ema21 >= ema50 * 0.9995
        bear_ribbon = ema9 <= ema21 <= ema50 * 1.0005

        long_points = 0.0
        short_points = 0.0

        if bull_ribbon:
            long_points += 24.0
        if bear_ribbon:
            short_points += 24.0
        if h1_bias == "BULLISH":
            long_points += 15.0
        elif h1_bias == "BEARISH":
            short_points += 15.0
        if m15_bias == "BULLISH":
            long_points += 12.0
        elif m15_bias == "BEARISH":
            short_points += 12.0

        if kalman["vel_bps"] > 1.5:
            long_points += min(18.0, kalman["vel_bps"] * 1.5)
        elif kalman["vel_bps"] < -1.5:
            short_points += min(18.0, abs(kalman["vel_bps"]) * 1.5)

        # Presión real de Ballenas en Libro L2 + Stoikov OFI + Cinta
        whale_pressure = 0.42 * obi_25 + 0.22 * obi_5 + 0.20 * ofi_pct + 0.16 * agg_delta_pct
        if whale_pressure >= 10.0:
            long_points += min(24.0, whale_pressure * 0.58)
        elif whale_pressure <= -10.0:
            short_points += min(24.0, abs(whale_pressure) * 0.58)

        # Impulso extra por Flujo Informado (VPIN alto + Ráfaga de Hawkes)
        if vpin >= 0.58 and hawkes_intensity >= 1.7:
            if agg_delta_pct > 15.0 and ofi_pct > 8.0:
                long_points += 10.0
            elif agg_delta_pct < -15.0 and ofi_pct < -8.0:
                short_points += 10.0

        if swept_low_reclaimed:
            long_points += 16.0
        if swept_high_rejected:
            short_points += 16.0

        # Combustible de liquidación contraria por Funding Rate extremo
        if funding_bps <= -0.8 and kalman["vel_bps"] > 0:
            long_points += 8.0  # Shorts atrapados pagando funding
        elif funding_bps >= 1.5 and kalman["vel_bps"] < 0:
            short_points += 8.0  # Longs sobrecargados

        # Reversión Ornstein-Uhlenbeck en extremos de VWAP cuando Hurst <= 0.47
        is_ou_snap = False
        if hurst <= 0.47 and adx_m5 < 24.0:
            if vwap_z <= -1.55 and whale_pressure > 6.0 and float(closes_m5[-1]) > float(df_m5["open"].iloc[-1]):
                long_points += 20.0
                is_ou_snap = True
            elif vwap_z >= 1.55 and whale_pressure < -6.0 and float(closes_m5[-1]) < float(df_m5["open"].iloc[-1]):
                short_points += 20.0
                is_ou_snap = True

        action = "HOLD"
        raw_dir_score = max(long_points, short_points)
        if not is_accumulation_chop and abs(long_points - short_points) >= 14.0 and raw_dir_score >= 46.0:
            action = "LONG" if long_points > short_points else "SHORT"

        if is_accumulation_chop:
            regime = "CHOP_ACCUMULATION"
            regime_es = "Cajón de Acumulación (Bloqueado)"
        elif adx_m5 >= 26.0 and hurst >= 0.54:
            regime = "TREND_IMPULSE"
            regime_es = "Tendencia Fuerte Persistente"
        elif swept_low_reclaimed or swept_high_rejected:
            regime = "LIQUIDITY_SWEEP"
            regime_es = "Barrida Institucional SMC"
        elif is_ou_snap:
            regime = "OU_MEAN_REVERSION"
            regime_es = "Reversión Cuántica VWAP"
        else:
            regime = "ROTATIONAL_FLOW"
            regime_es = "Flujo Rotacional"

        is_gold_perp = sym.startswith(("XAUT", "PAXG"))

        # 5) Filtros Anti-Techo / Anti-Piso (Regla #3 AGENTS.md)
        veto_code = ""
        veto_es = ""
        if is_accumulation_chop:
            veto_code = "bloqueado_acumulacion"
            veto_es = f"Filtro Anti-Acumulación activo (ADX {adx_m5:.1f}, Eficiencia {eff_er:.2f}, Hurst {hurst:.2f})."
        elif action == "HOLD":
            veto_code = "esperando_confluencia"
            veto_es = "Sin desequilibrio suficiente entre estructura M5/H1 y Libro de Órdenes L2."
        else:
            strong_breakout = bool(adx_m5 >= 28.0 and hurst >= 0.56 and abs(whale_pressure) >= 18.0)
            max_buy_pos = 88.0 if strong_breakout else 75.0
            min_sell_pos = 12.0 if strong_breakout else 32.0
            if action == "LONG" and range_pos_pct > max_buy_pos:
                veto_code = "anti_techo_6h"
                veto_es = f"Anti-Techo: COMPRA bloqueada en techo del rango 6h ({range_pos_pct:.1f}% > {max_buy_pos:.0f}%)."
            elif action == "SHORT" and range_pos_pct < min_sell_pos:
                veto_code = "anti_piso_6h"
                veto_es = f"Anti-Piso: VENTA bloqueada en piso del rango 6h ({range_pos_pct:.1f}% < {min_sell_pos:.0f}%)."
            elif (action == "LONG" and whale_pressure <= -24.0) or (action == "SHORT" and whale_pressure >= 24.0):
                veto_code = "ballenas_en_contra_l2"
                veto_es = f"Libro de Órdenes Nivel 2 en contra (presión ballenas {whale_pressure:+.1f}%)."

        # 6) Arquitectura Científica SL / TP (Precio A -> Precio B + Protección Anti-Comisiones <= 4x)
        is_long = action == "LONG"
        min_sl_pct = 0.0028 if is_gold_perp else 0.0068  # >= 0.68% en cripto para que comisión Bybit sea < 15% de 1R
        # Si limitamos apalancamiento a max_leverage (4x) con riesgo 2%, SL mínimo = 2% / max_leverage = 0.50%
        lev_floor_pct = 0.02 / max(1.0, float(max_leverage)) * 1.05
        min_sl_dist = live_px * max(min_sl_pct, lev_floor_pct)
        max_sl_dist = live_px * (0.014 if is_gold_perp else 0.032)

        if is_long:
            struct_anchor = min(recent_swing_low, ema21 - 0.8 * atr_m5) - 0.35 * atr_m5
            raw_sl_dist = max(min_sl_dist, min(max_sl_dist, live_px - struct_anchor))
            sl_price = live_px - raw_sl_dist
            price_a = round(recent_swing_low, 6)
            natural_magnet = max(high_6h, vwap_6h + 1.8 * vwap_std)
        else:
            struct_anchor = max(recent_swing_high, ema21 + 0.8 * atr_m5) + 0.35 * atr_m5
            raw_sl_dist = max(min_sl_dist, min(max_sl_dist, struct_anchor - live_px))
            sl_price = live_px + raw_sl_dist
            price_a = round(recent_swing_high, 6)
            natural_magnet = min(low_6h, vwap_6h - 1.8 * vwap_std)

        is_counter_h1 = (is_long and h1_bias == "BEARISH") or ((not is_long) and h1_bias == "BULLISH")
        is_runner_regime = bool(adx_m5 >= 28.0 and hurst >= 0.55 and not is_counter_h1)
        tp_ratio = 2.95 if is_runner_regime else 2.08
        trade_style = "TREND_RUNNER" if is_runner_regime else "DIRECT_1_TO_2"

        tp_dist = raw_sl_dist * tp_ratio
        tp_price = (live_px + tp_dist) if is_long else (live_px - tp_dist)
        target_1_to_2 = (live_px + 2.0 * raw_sl_dist) if is_long else (live_px - 2.0 * raw_sl_dist)
        price_b = round(natural_magnet if abs(natural_magnet - live_px) >= 1.8 * raw_sl_dist else tp_price, 6)

        # Verificar que un Muro Real de Ballenas en L2 no bloquee la entrada a < 1.15R
        ask_wall = (ob.get("whale_ask_wall") or {})
        bid_wall = (ob.get("whale_bid_wall") or {})
        opposing_wall_r: Optional[float] = None
        if action in ("LONG", "SHORT") and not veto_code:
            if is_long and ask_wall.get("price") and ask_wall.get("usdt", 0) > max(1.0, ob.get("bid_depth_25_usd", 0) * 0.45):
                w_dist = float(ask_wall["price"]) - live_px
                if w_dist > 0:
                    opposing_wall_r = round(w_dist / raw_sl_dist, 2)
            elif (not is_long) and bid_wall.get("price") and bid_wall.get("usdt", 0) > max(1.0, ob.get("ask_depth_25_usd", 0) * 0.45):
                w_dist = live_px - float(bid_wall["price"])
                if w_dist > 0:
                    opposing_wall_r = round(w_dist / raw_sl_dist, 2)
            if opposing_wall_r is not None and 0.15 <= opposing_wall_r < 1.15 and abs(whale_pressure) < 25.0:
                veto_code = "muro_ballena_contrario"
                veto_es = f"Muro real de ballena en Libro L2 a solo {opposing_wall_r:.2f}R antes del 1:2."

        # 7) Probabilidad Primera Pasada de Kolmogorov + Esperanza Matemática Neta de Comisiones
        sl_bps = (raw_sl_dist / live_px) * 10_000.0
        tp_bps = (tp_dist / live_px) * 10_000.0
        signed_kalman = kalman["vel_bps"] if is_long else -kalman["vel_bps"]
        ob_drift_bps = (whale_pressure * 0.14) + (micro_shift_bps * (1.0 if is_long else -1.0) * 1.8)
        ou_bonus_bps = (abs(vwap_z) * 3.5) if is_ou_snap else 0.0
        eff_drift_bps = 0.55 * signed_kalman + 0.45 * ob_drift_bps + ou_bonus_bps

        win_prob = kolmogorov_barrier_win_prob(
            drift_bps_per_bar=eff_drift_bps,
            sigma_bps_per_bar=kalman["sigma_bps"],
            sl_dist_bps=sl_bps,
            tp_dist_bps=tp_bps,
        )

        round_trip_fee_bps = (2.0 * BYBIT_TAKER_FEE_RATE * 10_000.0) + spread_bps  # ~11 bps + spread
        friction_r = round_trip_fee_bps / max(sl_bps, 1.0)
        expected_net_r = round(
            win_prob * (tp_ratio - friction_r) - (1.0 - win_prob) * (1.0 + friction_r),
            3,
        )

        if action in ("LONG", "SHORT") and not veto_code:
            if win_prob < 0.43 or expected_net_r < 0.30:
                veto_code = "kolmogorov_insuficiente"
                veto_es = (
                    f"Esperanza matemática neta baja ({expected_net_r:+.2f}R, prob {win_prob*100:.1f}%, "
                    f"fricción comisión+spread {friction_r:.2f}R)."
                )

        quant_score = int(
            max(
                0,
                min(
                    99,
                    round(
                        raw_dir_score * 0.62
                        + max(0.0, expected_net_r) * 28.0
                        + (10.0 if h1_bias != "NEUTRAL" and not is_counter_h1 else 0.0)
                    ),
                ),
            )
        )
        if veto_code:
            quant_score = min(quant_score, 68 if veto_code != "bloqueado_acumulacion" else 28)

        math_approved = bool(action in ("LONG", "SHORT") and not veto_code and quant_score >= 72)
        kelly_risk_pct, pure_kelly_pct = fractional_kelly_bybit_pct(
            win_prob=win_prob,
            net_reward_r=max(1.2, tp_ratio - friction_r),
            max_risk_pct=2.0,
        )

        # Generar alertas cuantitativas en tiempo real sobre anomalías del Libro Nivel 2 o ventaja matemática
        rt_alerts: List[Dict[str, str]] = []
        if wall_event:
            kind, detail = wall_event.split(":", 1)
            rt_alerts.append({
                "type": "WHALE_WALL",
                "severity": "HIGH",
                "title": f"🐋 {sym} · {kind.replace('_', ' ')}",
                "message": f"Libro Nivel 2 en vivo: {detail} | OBI25 {obi_25:+.1f}% · OFI {ofi_pct:+.1f}%.",
            })
        if vpin >= 0.64 and hawkes_intensity >= 2.1:
            flow_dir_lbl = "COMPRADOR" if agg_delta_pct >= 0 else "VENDEDOR"
            rt_alerts.append({
                "type": "VPIN_HAWKES",
                "severity": "HIGH",
                "title": f"⚡ {sym} · Ráfaga Institucional {flow_dir_lbl}",
                "message": f"VPIN {vpin:.2f} (flujo informado) + Intensidad Hawkes {hawkes_intensity:.1f}x ({usdt_per_sec:,.0f} USDT/s).",
            })
        if math_approved and quant_score >= 78:
            rt_alerts.append({
                "type": "QUANT_SIGNAL",
                "severity": "SIGNAL",
                "title": f"🧮 {sym} {action} · Ventaja Matemática Demostrada ({quant_score}/100)",
                "message": (
                    f"Kolmogorov {win_prob*100:.1f}% · E[R]={expected_net_r:+.2f}R · Hurst={hurst} · "
                    f"OFI={ofi_pct:+.1f}% · Kelly asigna {kelly_risk_pct:.2f}%."
                ),
            })

        return {
            "success": True,
            "symbol": sym,
            "live_price": live_px,
            "spread_bps": round(spread_bps, 2),
            "funding_rate_bps": funding_bps,
            "open_interest_usd": _safe_float(ticker.get("open_interest_usd"), 0.0),
            "turnover_24h_usd": _safe_float(ticker.get("turnover_24h_usd"), 0.0),
            "change_24h_pct": _safe_float(ticker.get("change_24h_pct"), 0.0),
            "regime": regime,
            "regime_es": regime_es,
            "is_accumulation_chop": is_accumulation_chop,
            "h1_bias": h1_bias,
            "m15_bias": m15_bias,
            "adx_m5": round(adx_m5, 1),
            "hurst": hurst,
            "ou_theta": ou_theta,
            "efficiency_er": eff_er,
            "range_pos_pct": round(range_pos_pct, 1),
            "high_6h": high_6h,
            "low_6h": low_6h,
            "vwap_6h": vwap_6h,
            "vwap_z": round(vwap_z, 2),
            "ema9_m5": ema9,
            "ema21_m5": ema21,
            "ema50_m5": ema50,
            "atr_m5": atr_m5,
            "fvg_bull_m15": fvg_bull,
            "fvg_bear_m15": fvg_bear,
            "kalman_price": round(kalman["kalman_price"], 6),
            "kalman_vel_bps": kalman["vel_bps"],
            "kalman_vel_z": kalman["vel_z"],
            "sigma_bps": kalman["sigma_bps"],
            "obi_5_pct": obi_5,
            "obi_25_pct": obi_25,
            "ofi_pct": round(ofi_pct, 2),
            "vpin": vpin,
            "kyle_lambda": kyle_lambda,
            "hawkes_intensity": hawkes_intensity,
            "usdt_per_sec": round(usdt_per_sec, 1),
            "micro_shift_bps": micro_shift_bps,
            "aggressor_delta_pct": agg_delta_pct,
            "whale_pressure_pct": round(whale_pressure, 1),
            "whale_bid_wall": bid_wall,
            "whale_ask_wall": ask_wall,
            "candidate_action": action,
            "math_approved": math_approved,
            "quant_score": quant_score,
            "veto_code": veto_code,
            "veto_es": veto_es,
            "trade_style": trade_style,
            "is_counter_trend": is_counter_h1,
            "entry_price": live_px,
            "sl_price": sl_price,
            "target_1_to_2": target_1_to_2,
            "tp_price": tp_price,
            "tp_ratio": tp_ratio,
            "sl_dist_pct": round((raw_sl_dist / live_px) * 100.0, 3),
            "price_a": price_a,
            "price_b": price_b,
            "win_prob": win_prob,
            "friction_r": round(friction_r, 3),
            "expected_net_r": expected_net_r,
            "kelly_risk_pct": kelly_risk_pct,
            "pure_kelly_pct": pure_kelly_pct,
            "realtime_alerts": rt_alerts,
        }
