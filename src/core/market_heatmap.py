"""
Motor Dual de Mapa de Calor Institucional y Detección de Cambio de Régimen:
1. Mapa de Calor Sectorial del Nasdaq (Los 7 Magníficos + QQQ vía yfinance):
   NVDA, AAPL, MSFT, AMZN, META, GOOGL, TSLA + QQQ (~45% del peso de NAS100).
2. Mapa de Calor de Liquidez Institucional y Régimen para los 7 activos MT5:
   - PDH / PDL (Máximo y Mínimo del día anterior)
   - Rango de Sesión de Asia (imanes de liquidez para Londres/NY)
   - Volume Profile POC (Punto de Control con mayor volumen tick)
   - Fair Value Gaps (FVG alcistas y bajistas recientes en M15)
   - Régimen de Mercado (TENDENCIA_LIMPIA, RANGO_SUCIO, EXPANSION_VOLATIL, GIRO_EN_ZONA)
"""

from __future__ import annotations

import threading
import time
import warnings
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import ta

warnings.filterwarnings("ignore", message=".*inplace keyword in DataFrame.*")

NASDAQ_LEADERS = [
    {"ticker": "NVDA", "name": "NVIDIA", "weight": 0.18},
    {"ticker": "AAPL", "name": "Apple", "weight": 0.17},
    {"ticker": "MSFT", "name": "Microsoft", "weight": 0.16},
    {"ticker": "AMZN", "name": "Amazon", "weight": 0.12},
    {"ticker": "META", "name": "Meta", "weight": 0.10},
    {"ticker": "GOOGL", "name": "Alphabet", "weight": 0.10},
    {"ticker": "TSLA", "name": "Tesla", "weight": 0.08},
    {"ticker": "QQQ", "name": "ETF Nasdaq 100", "weight": 0.09},
]


def detect_market_session(now_utc: Optional[datetime] = None) -> Dict[str, Any]:
    """Identifica la sesión institucional actual (Asia, Londres, Nueva York o Solapamiento)."""
    dt = now_utc or datetime.now(timezone.utc)
    hour = dt.hour
    weekday = dt.weekday()  # 0=Lun .. 6=Dom

    if weekday == 5 or (weekday == 6 and hour < 21):
        return {"session": "FIN_DE_SEMANA", "label": "Fin de Semana (Solo Cripto 24/7)", "is_prime_fx_gold": False}
    if 12 <= hour < 17:
        return {"session": "SOLAPAMIENTO_LON_NY", "label": "Solapamiento Londres + Nueva York (Máxima Liquidez)", "is_prime_fx_gold": True}
    if 7 <= hour < 12:
        return {"session": "LONDRES", "label": "Sesión de Londres (Killzone Europea)", "is_prime_fx_gold": True}
    if 17 <= hour < 21:
        return {"session": "NUEVA_YORK_PM", "label": "Sesión de Nueva York (Tarde)", "is_prime_fx_gold": True}
    return {"session": "ASIA", "label": "Sesión Asiática (Acumulación / Rango)", "is_prime_fx_gold": False}


def compute_liquidity_and_regime(
    symbol: str,
    df_h1: Optional[pd.DataFrame],
    df_m15: Optional[pd.DataFrame],
    digits: int = 2,
) -> Dict[str, Any]:
    """
    Calcula el Mapa de Calor de Liquidez Institucional (PDH/PDL, Asia Range, Volume POC, FVG)
    y detecta el Régimen de Mercado actual (para detectar cambios de comportamiento del mercado).
    """
    if df_m15 is None or len(df_m15) < 35:
        return {
            "symbol": symbol,
            "regime": "SIN_DATOS",
            "regime_es": "Sin suficientes velas",
            "heat_score": 0,
            "pdh": None,
            "pdl": None,
            "poc": None,
            "fvg": [],
        }

    close = df_m15["close"].astype(float)
    high = df_m15["high"].astype(float)
    low = df_m15["low"].astype(float)
    vol = df_m15["tick_volume"].astype(float) if "tick_volume" in df_m15.columns else pd.Series(np.ones(len(df_m15)))
    curr_price = float(close.iloc[-1])

    # 1. PDH / PDL aproximado desde H1 (últimas 24 velas previas a las últimas 4)
    pdh = float(high.iloc[-48:].max())
    pdl = float(low.iloc[-48:].min())
    asia_high = float(high.iloc[-24:-8].max()) if len(df_m15) >= 24 else pdh
    asia_low = float(low.iloc[-24:-8].min()) if len(df_m15) >= 24 else pdl
    if df_h1 is not None and len(df_h1) >= 30:
        pdh = float(df_h1["high"].iloc[-28:-4].max())
        pdl = float(df_h1["low"].iloc[-28:-4].min())

    # 2. Volume Profile POC (Nivel de precio con máxima concentración de volumen tick)
    poc_price = curr_price
    try:
        p_min, p_max = float(low.iloc[-60:].min()), float(high.iloc[-60:].max())
        if p_max > p_min:
            bins = np.linspace(p_min, p_max, 17)
            typical = ((high.iloc[-60:] + low.iloc[-60:] + close.iloc[-60:]) / 3.0).values
            weights = vol.iloc[-60:].values
            hist, edges = np.histogram(typical, bins=bins, weights=weights)
            max_idx = int(np.argmax(hist))
            poc_price = float((edges[max_idx] + edges[max_idx + 1]) / 2.0)
    except Exception:
        poc_price = curr_price

    # 3. Fair Value Gaps (FVG) recientes en las últimas 20 velas M15
    fvgs: List[Dict[str, Any]] = []
    start_idx = max(2, len(df_m15) - 20)
    for i in range(start_idx, len(df_m15)):
        h_prev2 = float(high.iloc[i - 2])
        l_prev2 = float(low.iloc[i - 2])
        h_curr = float(high.iloc[i])
        l_curr = float(low.iloc[i])
        if l_curr > h_prev2:
            fvgs.append({"type": "FVG_ALCISTA", "bottom": round(h_prev2, digits), "top": round(l_curr, digits)})
        elif h_curr < l_prev2:
            fvgs.append({"type": "FVG_BAJISTA", "bottom": round(h_curr, digits), "top": round(l_prev2, digits)})
    recent_fvgs = fvgs[-3:]

    # 4. Detección de Régimen de Mercado (ADX + Relación ATR actual vs ATR medio + Abanico EMAs)
    ema9 = float(ta.trend.ema_indicator(close, window=9).iloc[-1])
    ema21 = float(ta.trend.ema_indicator(close, window=21).iloc[-1])
    ema50 = float(ta.trend.ema_indicator(close, window=50).iloc[-1]) if len(close) >= 50 else ema21
    atr_series = ta.volatility.average_true_range(high, low, close, window=14)
    atr_now = float(atr_series.iloc[-1]) if not pd.isna(atr_series.iloc[-1]) else 0.0
    atr_avg = float(atr_series.iloc[-30:].mean()) if len(atr_series) >= 30 else atr_now
    vol_ratio = round(atr_now / atr_avg, 2) if atr_avg > 0 else 1.0

    try:
        adx_val = float(ta.trend.adx(high, low, close, window=14).iloc[-1])
        if pd.isna(adx_val):
            adx_val = 20.0
    except Exception:
        adx_val = 20.0

    bull_fan = ema9 > ema21 > ema50
    bear_fan = ema9 < ema21 < ema50
    change_12 = ((curr_price - float(close.iloc[-12])) / float(close.iloc[-12]) * 100.0) if float(close.iloc[-12]) > 0 else 0.0

    if vol_ratio >= 1.45:
        regime = "EXPANSION_VOLATIL"
        regime_es = "Expansión Volátil (Impulso / Noticia)"
    elif adx_val >= 25.0 and (bull_fan or bear_fan):
        regime = "TENDENCIA_ALCISTA_LIMPIA" if bull_fan else "TENDENCIA_BAJISTA_LIMPIA"
        regime_es = "Tendencia Alcista Limpia" if bull_fan else "Tendencia Bajista Limpia"
    elif adx_val < 18.0:
        regime = "RANGO_LATERAL"
        regime_es = "Rango Lateral / Acumulación (Peligro de Trampas)"
    else:
        regime = "TRANSICION_ESTRUCTURAL"
        regime_es = "Transición / Cambio de Estructura"

    # Distancia en ATR hacia imanes de liquidez PDH/PDL y POC
    dist_pdh_atr = round(abs(pdh - curr_price) / atr_now, 2) if atr_now > 0 else 99.0
    dist_pdl_atr = round(abs(curr_price - pdl) / atr_now, 2) if atr_now > 0 else 99.0
    nearest_magnet = f"PDH ({round(pdh, digits)})" if dist_pdh_atr < dist_pdl_atr else f"PDL ({round(pdl, digits)})"

    # Puntaje de calor direccional (-100 bajista extremo a +100 alcista extremo)
    heat = int(max(-100, min(100, round(change_12 * 85 + (25 if bull_fan else (-25 if bear_fan else 0))))))

    return {
        "symbol": symbol,
        "price": round(curr_price, digits),
        "change_3h_pct": round(change_12, 3),
        "regime": regime,
        "regime_es": regime_es,
        "adx": round(adx_val, 1),
        "volatility_ratio": vol_ratio,
        "heat_score": heat,
        "pdh": round(pdh, digits),
        "pdl": round(pdl, digits),
        "asia_high": round(asia_high, digits),
        "asia_low": round(asia_low, digits),
        "poc": round(poc_price, digits),
        "nearest_liquidity_magnet": nearest_magnet,
        "dist_pdh_atr": dist_pdh_atr,
        "dist_pdl_atr": dist_pdl_atr,
        "fvg": recent_fvgs,
    }


class MarketHeatmapEngine:
    """Proveedor cacheado (60s) del Mapa de Calor del Nasdaq Big-Tech + Liquidez Multi-Activo."""

    def __init__(self, ttl_seconds: int = 60):
        self.ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._cached_nasdaq: Optional[Dict[str, Any]] = None
        self._cached_at: float = 0.0

    def get_nasdaq_tech_heatmap(self) -> Dict[str, Any]:
        with self._lock:
            if self._cached_nasdaq and (time.monotonic() - self._cached_at) < self.ttl_seconds:
                return self._cached_nasdaq

        tiles: List[Dict[str, Any]] = []
        weighted_sum = 0.0
        total_weight = 0.0
        advancers = 0
        decliners = 0

        try:
            import yfinance as yf

            tickers_str = " ".join(item["ticker"] for item in NASDAQ_LEADERS)
            data = yf.download(tickers_str, period="5d", interval="1d", progress=False, group_by="ticker", threads=True)

            for item in NASDAQ_LEADERS:
                tk = item["ticker"]
                pct = 0.0
                last_p = 0.0
                try:
                    sub = data[tk] if isinstance(data.columns, pd.MultiIndex) and tk in data.columns.get_level_values(0) else data
                    closes = sub["Close"].dropna()
                    if len(closes) >= 2:
                        last_p = float(closes.iloc[-1])
                        prev_p = float(closes.iloc[-2])
                        pct = ((last_p - prev_p) / prev_p * 100.0) if prev_p > 0 else 0.0
                    elif len(closes) == 1:
                        last_p = float(closes.iloc[-1])
                except Exception:
                    pass

                if pct > 0.05:
                    advancers += 1
                elif pct < -0.05:
                    decliners += 1

                weighted_sum += pct * item["weight"]
                total_weight += item["weight"]
                tiles.append({
                    "ticker": tk,
                    "name": item["name"],
                    "price": round(last_p, 2),
                    "change_pct": round(pct, 2),
                    "tone": "bull" if pct > 0.2 else ("bear" if pct < -0.2 else "flat"),
                })
        except Exception:
            for item in NASDAQ_LEADERS:
                tiles.append({"ticker": item["ticker"], "name": item["name"], "price": 0.0, "change_pct": 0.0, "tone": "flat"})

        weighted_pct = round(weighted_sum / total_weight, 2) if total_weight > 0 else 0.0
        if weighted_pct >= 0.45 and advancers >= 5:
            bias = "ALCISTA_TECH"
            bias_es = "Mapa de Calor Nasdaq ALCISTA (Big-Tech impulsando compras)"
        elif weighted_pct <= -0.45 and decliners >= 5:
            bias = "BAJISTA_TECH"
            bias_es = "Mapa de Calor Nasdaq BAJISTA (Big-Tech liderando ventas)"
        else:
            bias = "MIXTO_ROTACION"
            bias_es = "Mapa de Calor Nasdaq MIXTO (Rotación sectorial)"

        result = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "weighted_change_pct": weighted_pct,
            "advancers": advancers,
            "decliners": decliners,
            "bias": bias,
            "bias_es": bias_es,
            "tiles": tiles,
        }
        with self._lock:
            self._cached_nasdaq = result
            self._cached_at = time.monotonic()
        return result

    def build_full_heatmap(
        self,
        connector: Any,
        symbols: Optional[List[str]] = None,
        preloaded_scans: Optional[Dict[str, Dict[str, Any]]] = None,
        preloaded_nasdaq: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Construye el Mapa de Calor completo reutilizando velas ya cargadas cuando están disponibles."""
        from src.core.risk_calculator import RiskCalculator

        session = detect_market_session()
        nasdaq = preloaded_nasdaq if isinstance(preloaded_nasdaq, dict) else self.get_nasdaq_tech_heatmap()
        target_syms = symbols or ["XAUUSD", "NAS100", "USOIL", "EURUSD", "GBPUSD", "USDJPY", "BTCUSD"]
        rc = RiskCalculator()
        assets: List[Dict[str, Any]] = []
        scans_map = preloaded_scans or {}

        if connector and getattr(connector, "is_connected", False):
            for base_sym in target_syms:
                try:
                    pre = scans_map.get(base_sym) or scans_map.get(base_sym.upper())
                    if pre and isinstance(pre.get("_frames"), dict):
                        resolved = pre.get("broker_symbol") or base_sym
                        tick = pre.get("tick_info")
                        digits = int(tick.get("digits", 2)) if tick else 2
                        df_h1 = pre["_frames"].get("h1")
                        df_m15 = pre["_frames"].get("m15")
                    else:
                        resolved = rc.resolve_symbol(base_sym) or base_sym
                        tick = connector.get_symbol_tick(resolved)
                        digits = int(tick.get("digits", 2)) if tick else 2
                        df_h1 = connector.get_ohlcv(resolved, timeframe="H1", count=60)
                        df_m15 = connector.get_ohlcv(resolved, timeframe="M15", count=80)
                    info = compute_liquidity_and_regime(base_sym, df_h1, df_m15, digits=digits)
                    info["broker_symbol"] = resolved
                    assets.append(info)
                except Exception:
                    assets.append({"symbol": base_sym, "regime": "ERROR", "regime_es": "Sin conexión", "heat_score": 0})

        return {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "session": session,
            "nasdaq_tech": nasdaq,
            "nasdaq_leaders": nasdaq,
            "assets": assets,
        }
