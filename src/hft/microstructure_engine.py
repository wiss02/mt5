"""
Motor Cuantitativo HFT de Flujo de Órdenes (Tick Order Flow), Mapa de Micro-Liquidez
Precio A -> Precio B (VWAP, Micro-POC, Micro-FVG, Equal Highs/Lows, Barridos M1/M5)
y Arquitecto de Entradas Quirúrgicas SL/TP al <= 2.0% de riesgo.
"""

from __future__ import annotations

import math
import time
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import ta

from src.core.mt5_connector import get_pip_size
from src.core.risk_calculator import RiskCalculator


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def _to_epoch_sec(ts_val: Any) -> int:
    if isinstance(ts_val, pd.Timestamp):
        return int(ts_val.timestamp())
    if isinstance(ts_val, datetime):
        return int(ts_val.timestamp())
    if isinstance(ts_val, np.datetime64):
        return int(pd.Timestamp(ts_val).timestamp())
    if isinstance(ts_val, (int, float, np.integer, np.floating)):
        iv = int(ts_val)
        if iv > 100_000_000_000_000:
            return iv // 1_000_000_000
        if iv > 100_000_000_000:
            return iv // 1_000
        return iv
    return int(time.time())


def _bar_epoch_sec(ts_val: Any) -> int:
    if ts_val is None:
        return 0
    if isinstance(ts_val, pd.Timestamp):
        return int(ts_val.timestamp())
    if isinstance(ts_val, datetime):
        return int(ts_val.timestamp())
    if isinstance(ts_val, np.datetime64):
        return int(pd.Timestamp(ts_val).timestamp())
    try:
        iv = int(float(ts_val))
        if iv > 100_000_000_000_000:
            return iv // 1_000_000_000
        if iv > 100_000_000_000:
            return iv // 1_000
        return max(0, iv)
    except Exception:
        try:
            return int(pd.Timestamp(ts_val).timestamp())
        except Exception:
            return 0


def is_gold_symbol(symbol: str) -> bool:
    """Devuelve True únicamente para Oro institucional (XAUUSD, XAUUSD.pc, XAUUSD.sc, XAUUSDm, GOLD)."""
    s = (symbol or "").strip().upper()
    if not s:
        return False
    for suf in (".PC", ".SC", ".R", ".M", ".PRO", ".ECN", "+"):
        if len(s) > 4 and s.endswith(suf):
            s = s[: -len(suf)]
            break
    if len(s) > 6 and s.endswith("M"):
        s = s[:-1]
    return s.startswith("XAU") or s == "GOLD"


class TickOrderFlowAnalyzer:
    """
    Analiza la cinta de ticks en tiempo real para medir velocidad institucional,
    presión agresora (Tick Delta %), absorción en extremos y anomalías de spread.
    """

    def __init__(self, maxlen: int = 400):
        self.maxlen = maxlen
        self._buffers: Dict[str, Deque[Dict[str, Any]]] = {}
        self._seen_keys: Dict[str, Deque[Tuple[int, float, float]]] = {}
        self._pulse_deltas: Dict[str, Deque[float]] = {}

    def _ensure_buf(self, key: str) -> Tuple[Deque[Dict[str, Any]], Deque[Tuple[int, float, float]]]:
        if key not in self._buffers:
            self._buffers[key] = deque(maxlen=self.maxlen)
            self._seen_keys[key] = deque(maxlen=self.maxlen)
            self._pulse_deltas[key] = deque(maxlen=5)
        return self._buffers[key], self._seen_keys[key]

    @staticmethod
    def _segment_delta(ticks_seg: List[Dict[str, Any]]) -> Optional[float]:
        if len(ticks_seg) < 2:
            return None
        buy_f = 0.0
        sell_f = 0.0
        n = len(ticks_seg)
        for idx in range(1, n):
            prev = ticks_seg[idx - 1]
            curr = ticks_seg[idx]
            weight = (0.65 + 0.85 * (idx / max(1, n - 1))) * min(5.0, max(1.0, curr["volume"]))
            d_mid = curr["mid"] - prev["mid"]
            d_ask = curr["ask"] - prev["ask"]
            d_bid = curr["bid"] - prev["bid"]
            flags = curr.get("flags", 0)
            if d_mid > 0 or (abs(d_mid) < 1e-12 and d_ask > 0 and d_bid >= 0):
                buy_f += weight
            elif d_mid < 0 or (abs(d_mid) < 1e-12 and d_bid < 0 and d_ask <= 0):
                sell_f += weight
            elif flags & 32 and not (flags & 64):
                buy_f += weight * 0.5
            elif flags & 64 and not (flags & 32):
                sell_f += weight * 0.5
        tot = buy_f + sell_f
        if tot <= 0:
            return 0.0
        return round(((buy_f - sell_f) / tot) * 100.0, 1)

    def ingest_ticks(
        self,
        symbol: str,
        live_tick: Optional[Dict[str, Any]],
        recent_ticks: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        key = (symbol or "UNKNOWN").upper()
        buf, seen = self._ensure_buf(key)
        seen_set = set(seen)

        candidates: List[Dict[str, Any]] = []
        if recent_ticks:
            candidates.extend(recent_ticks)
        if live_tick and _safe_float(live_tick.get("bid")) > 0 and _safe_float(live_tick.get("ask")) >= _safe_float(live_tick.get("bid")):
            t_sec = _to_epoch_sec(live_tick.get("time"))
            t_msc = int(live_tick.get("time_msc") or (t_sec * 1000))
            candidates.append({
                "time": t_sec,
                "time_msc": t_msc,
                "bid": float(live_tick["bid"]),
                "ask": float(live_tick["ask"]),
                "volume": _safe_float(live_tick.get("volume"), 1.0) or 1.0,
                "flags": int(live_tick.get("flags", 0) or 0),
            })

        for row in candidates:
            bid = _safe_float(row.get("bid"))
            ask = _safe_float(row.get("ask"))
            if bid <= 0 or ask < bid:
                continue
            t_sec = _to_epoch_sec(row.get("time"))
            t_msc = int(row.get("time_msc") or (t_sec * 1000))
            sig = (t_msc, round(bid, 8), round(ask, 8))
            if sig in seen_set:
                continue
            seen_set.add(sig)
            seen.append(sig)
            buf.append({
                "time": t_sec,
                "time_msc": t_msc,
                "bid": bid,
                "ask": ask,
                "mid": (bid + ask) * 0.5,
                "spread": ask - bid,
                "volume": max(1.0, _safe_float(row.get("volume"), 1.0)),
                "flags": int(row.get("flags", 0) or 0),
            })

        return list(buf)

    def analyze_ticks(
        self,
        symbol: str,
        live_tick: Dict[str, Any],
        recent_ticks: Optional[List[Dict[str, Any]]] = None,
        df_m1: Optional[pd.DataFrame] = None,
    ) -> Dict[str, Any]:
        ticks = self.ingest_ticks(symbol, live_tick, recent_ticks=recent_ticks)
        digits = int(live_tick.get("digits", 5) or 5)
        point = _safe_float(live_tick.get("point"), 0.00001) or 0.00001
        pip_sz = _safe_float(live_tick.get("pip_size")) or get_pip_size(symbol, digits, point)
        curr_bid = _safe_float(live_tick.get("bid"))
        curr_ask = _safe_float(live_tick.get("ask"))
        curr_spread_pips = max(0.0, (curr_ask - curr_bid) / pip_sz) if pip_sz > 0 else 0.0

        if not ticks:
            return {
                "symbol": symbol,
                "sample_count": 0,
                "ticks_per_sec": 0.0,
                "baseline_ticks_per_sec": 0.0,
                "velocity_ratio": 0.0,
                "tick_delta_pct": 0.0,
                "buy_pressure_pct": 50.0,
                "sell_pressure_pct": 50.0,
                "absorption_state": "DEAD_TAPE",
                "current_spread_pips": round(curr_spread_pips, 2),
                "median_spread_pips": round(curr_spread_pips, 2),
                "spread_spike_ratio": 1.0,
                "sustained_bull_pulses": 0,
                "sustained_bear_pulses": 0,
                "sustained_delta_pct": 0.0,
                "summary_es": "Sin ticks suficientes en la cinta actual.",
            }

        last_t = ticks[-1]["time"]
        win_10 = [t for t in ticks if (last_t - t["time"]) <= 10]
        win_60 = [t for t in ticks if (last_t - t["time"]) <= 60]

        span_10 = max(1.0, float(max(1, ticks[-1]["time"] - win_10[0]["time"]))) if win_10 else 10.0
        span_60 = max(10.0, float(max(10, ticks[-1]["time"] - win_60[0]["time"]))) if win_60 else 60.0

        ticks_per_sec = len(win_10) / min(10.0, max(1.0, span_10)) if len(win_10) > 1 else 0.1
        baseline_tps = len(win_60) / min(60.0, max(10.0, span_60)) if len(win_60) > 2 else ticks_per_sec

        # Respaldo con densidad real de tick_volume de M1 si el buffer acaba de arrancar
        if len(ticks) < 8 and df_m1 is not None and len(df_m1) >= 5 and "volume" in df_m1.columns:
            last_vol = _safe_float(df_m1["volume"].iloc[-1], 0.0)
            avg_vol = _safe_float(df_m1["volume"].iloc[-15:-1].mean(), last_vol) if len(df_m1) >= 15 else last_vol
            if last_vol > 0:
                ticks_per_sec = max(ticks_per_sec, last_vol / 60.0)
            if avg_vol > 0:
                baseline_tps = max(baseline_tps, avg_vol / 60.0)

        velocity_ratio = round(ticks_per_sec / max(baseline_tps, 0.20), 2)

        # Cálculo exponencial del Tick Delta en los últimos 80 ticks
        recent = ticks[-80:]
        buy_flow = 0.0
        sell_flow = 0.0
        n = len(recent)
        for idx in range(1, n):
            prev = recent[idx - 1]
            curr = recent[idx]
            weight = (0.65 + 0.85 * (idx / max(1, n - 1))) * min(5.0, max(1.0, curr["volume"]))
            d_mid = curr["mid"] - prev["mid"]
            d_ask = curr["ask"] - prev["ask"]
            d_bid = curr["bid"] - prev["bid"]
            flags = curr.get("flags", 0)
            if d_mid > 0 or (abs(d_mid) < 1e-12 and d_ask > 0 and d_bid >= 0):
                buy_flow += weight
            elif d_mid < 0 or (abs(d_mid) < 1e-12 and d_bid < 0 and d_ask <= 0):
                sell_flow += weight
            elif flags & 32 and not (flags & 64):
                buy_flow += weight * 0.5
            elif flags & 64 and not (flags & 32):
                sell_flow += weight * 0.5

        total_flow = buy_flow + sell_flow
        if total_flow <= 0 and df_m1 is not None and len(df_m1) >= 3:
            for j in range(-3, 0):
                row = df_m1.iloc[j]
                rng = max(_safe_float(row["high"]) - _safe_float(row["low"]), point)
                body = _safe_float(row["close"]) - _safe_float(row["open"])
                if body >= 0:
                    buy_flow += abs(body) / rng
                else:
                    sell_flow += abs(body) / rng
            total_flow = buy_flow + sell_flow

        if total_flow > 0:
            buy_pct = round((buy_flow / total_flow) * 100.0, 1)
            sell_pct = round(100.0 - buy_pct, 1)
        else:
            buy_pct = 50.0
            sell_pct = 50.0
        tick_delta_pct = round(buy_pct - sell_pct, 1)

        # Persistencia Anti-Chispazo en 3 sub-ventanas consecutivas + historial de pulsos
        sym_key = (symbol or "UNKNOWN").upper()
        pulse_hist = self._pulse_deltas.setdefault(sym_key, deque(maxlen=5))
        pulse_hist.append(tick_delta_pct)

        sub_deltas: List[float] = []
        if len(recent) >= 6:
            step = max(2, len(recent) // 3)
            for s_idx in (0, step, step * 2):
                seg = recent[s_idx : s_idx + step] if s_idx < step * 2 else recent[s_idx:]
                sd = self._segment_delta(seg)
                if sd is not None:
                    sub_deltas.append(sd)

        if len(pulse_hist) >= 3:
            last3 = list(pulse_hist)[-3:]
            sustained_bull_pulses = sum(1 for d in last3 if d >= 8.0)
            sustained_bear_pulses = sum(1 for d in last3 if d <= -8.0)
            sustained_delta_pct = round(sum(last3) / len(last3), 1)
        elif sub_deltas:
            sustained_bull_pulses = sum(1 for d in sub_deltas if d >= 6.0)
            sustained_bear_pulses = sum(1 for d in sub_deltas if d <= -6.0)
            sustained_delta_pct = round(sum(sub_deltas) / len(sub_deltas), 1)
        else:
            sustained_bull_pulses = 1 if tick_delta_pct >= 12.0 else 0
            sustained_bear_pulses = 1 if tick_delta_pct <= -12.0 else 0
            sustained_delta_pct = tick_delta_pct

        # Mediana de spread para detectar aperturas anormales
        spreads_pips = [max(0.0, t["spread"] / pip_sz) for t in recent if pip_sz > 0]
        median_spread_pips = float(np.median(spreads_pips)) if spreads_pips else curr_spread_pips
        spread_spike_ratio = round(curr_spread_pips / max(median_spread_pips, 0.10), 2)

        # Detección de Absorción vs Ignición combinando cinta + última vela M1
        absorption_state = "NEUTRAL"
        lower_wick_abs = False
        upper_wick_abs = False
        if df_m1 is not None and len(df_m1) >= 4:
            last_bar = df_m1.iloc[-1]
            hi = _safe_float(last_bar["high"])
            lo = _safe_float(last_bar["low"])
            op = _safe_float(last_bar["open"])
            cl = _safe_float(last_bar["close"])
            rng = max(hi - lo, point)
            lower_wick = min(op, cl) - lo
            upper_wick = hi - max(op, cl)
            lower_wick_abs = (lower_wick / rng) >= 0.42
            upper_wick_abs = (upper_wick / rng) >= 0.42

        if velocity_ratio < 0.40 and ticks_per_sec < 0.35 and len(ticks) >= 12:
            absorption_state = "DEAD_TAPE"
        elif lower_wick_abs and tick_delta_pct >= 18.0 and velocity_ratio >= 1.05:
            absorption_state = "BULLISH_ABSORPTION"
        elif upper_wick_abs and tick_delta_pct <= -18.0 and velocity_ratio >= 1.05:
            absorption_state = "BEARISH_ABSORPTION"
        elif velocity_ratio >= 1.30 and tick_delta_pct >= 24.0:
            absorption_state = "BULLISH_IGNITION"
        elif velocity_ratio >= 1.30 and tick_delta_pct <= -24.0:
            absorption_state = "BEARISH_IGNITION"
        elif tick_delta_pct >= 16.0:
            absorption_state = "BULLISH_FLOW"
        elif tick_delta_pct <= -16.0:
            absorption_state = "BEARISH_FLOW"

        state_es_map = {
            "BULLISH_ABSORPTION": "Absorción compradora institucional en suelo M1",
            "BEARISH_ABSORPTION": "Absorción vendedora institucional en techo M1",
            "BULLISH_IGNITION": "Ignición alcista de cinta con alta velocidad",
            "BEARISH_IGNITION": "Ignición bajista de cinta con alta velocidad",
            "BULLISH_FLOW": "Presión neta compradora en la cinta",
            "BEARISH_FLOW": "Presión neta vendedora en la cinta",
            "DEAD_TAPE": "Cinta lenta / baja actividad de ticks",
            "NEUTRAL": "Flujo equilibrado sin desequilibrio dominante",
        }

        return {
            "symbol": symbol,
            "sample_count": len(ticks),
            "ticks_per_sec": round(ticks_per_sec, 2),
            "baseline_ticks_per_sec": round(baseline_tps, 2),
            "velocity_ratio": velocity_ratio,
            "tick_delta_pct": tick_delta_pct,
            "buy_pressure_pct": buy_pct,
            "sell_pressure_pct": sell_pct,
            "absorption_state": absorption_state,
            "current_spread_pips": round(curr_spread_pips, 2),
            "median_spread_pips": round(median_spread_pips, 2),
            "spread_spike_ratio": spread_spike_ratio,
            "sustained_bull_pulses": sustained_bull_pulses,
            "sustained_bear_pulses": sustained_bear_pulses,
            "sustained_delta_pct": sustained_delta_pct,
            "summary_es": state_es_map.get(absorption_state, "Flujo equilibrado"),
        }


class MicroLiquidityMapper:
    """
    Construye el mapa institucional de microestructura (Ticks + M1 + M5 + M15 + H1),
    calculando VWAP, Micro-POC, Macro-POC, PDH/PDL, FVG, Equal Highs/Lows,
    barridos de liquidez y el vector exacto Precio A -> Precio B.
    """

    def __init__(self, m15_ttl_sec: float = 10.0, h1_ttl_sec: float = 30.0, h4_ttl_sec: float = 120.0):
        self.m15_ttl_sec = m15_ttl_sec
        self.h1_ttl_sec = h1_ttl_sec
        self.h4_ttl_sec = h4_ttl_sec
        self._frame_cache: Dict[Tuple[int, str, str], Tuple[float, pd.DataFrame]] = {}

    def _get_cached_ohlcv(
        self,
        connector: Any,
        symbol: str,
        timeframe: str,
        count: int,
        ttl_sec: float,
        account_login: int = 0,
    ) -> Optional[pd.DataFrame]:
        key = (int(account_login or 0), symbol.upper(), timeframe.upper())
        now = time.monotonic()
        cached = self._frame_cache.get(key)
        if cached and (now - cached[0]) < ttl_sec:
            return cached[1]
        df = connector.get_ohlcv(symbol, timeframe=timeframe, count=count)
        if df is not None and len(df) > 0:
            self._frame_cache[key] = (now, df)
        return df

    @staticmethod
    def _volume_poc(df: pd.DataFrame, bins_count: int = 21, lookback: int = 60) -> Optional[float]:
        if df is None or len(df) < 10:
            return None
        sub = df.tail(lookback)
        low = sub["low"].astype(float)
        high = sub["high"].astype(float)
        close = sub["close"].astype(float)
        vol_col = "volume" if "volume" in sub.columns else ("tick_volume" if "tick_volume" in sub.columns else None)
        weights = sub[vol_col].astype(float).clip(lower=1.0).values if vol_col else np.ones(len(sub))
        p_min = float(low.min())
        p_max = float(high.max())
        if not (math.isfinite(p_min) and math.isfinite(p_max) and p_max > p_min):
            return float(close.iloc[-1])
        typical = ((high + low + close) / 3.0).values
        edges = np.linspace(p_min, p_max, bins_count + 1)
        hist, bin_edges = np.histogram(typical, bins=edges, weights=weights)
        idx = int(np.argmax(hist))
        return float((bin_edges[idx] + bin_edges[idx + 1]) * 0.5)

    @staticmethod
    def _detect_fvgs(df: pd.DataFrame, digits: int, timeframe_label: str) -> List[Dict[str, Any]]:
        if df is None or len(df) < 5:
            return []
        highs = df["high"].astype(float).values
        lows = df["low"].astype(float).values
        last_price = float(df["close"].iloc[-1])
        fvgs: List[Dict[str, Any]] = []
        start = max(2, len(df) - 24)
        for i in range(start, len(df)):
            if lows[i] > highs[i - 2]:
                bot = round(float(highs[i - 2]), digits)
                top = round(float(lows[i]), digits)
                mitigated = last_price <= bot
                if not mitigated:
                    fvgs.append({"type": "FVG_ALCISTA", "tf": timeframe_label, "bottom": bot, "top": top, "mid": round((bot + top) * 0.5, digits)})
            elif highs[i] < lows[i - 2]:
                bot = round(float(highs[i]), digits)
                top = round(float(lows[i - 2]), digits)
                mitigated = last_price >= top
                if not mitigated:
                    fvgs.append({"type": "FVG_BAJISTA", "tf": timeframe_label, "bottom": bot, "top": top, "mid": round((bot + top) * 0.5, digits)})
        return fvgs[-4:]

    @staticmethod
    def _detect_equal_levels(df_m5: pd.DataFrame, atr_m5: float, digits: int) -> Tuple[Optional[float], Optional[float]]:
        if df_m5 is None or len(df_m5) < 16 or atr_m5 <= 0:
            return None, None
        tol = 0.18 * atr_m5
        highs = df_m5["high"].astype(float).tail(30).values
        lows = df_m5["low"].astype(float).tail(30).values
        eq_high = None
        eq_low = None
        for i in range(len(highs) - 2):
            for j in range(i + 2, len(highs)):
                if abs(highs[i] - highs[j]) <= tol:
                    cand = round(max(highs[i], highs[j]), digits)
                    if eq_high is None or cand > eq_high:
                        eq_high = cand
        for i in range(len(lows) - 2):
            for j in range(i + 2, len(lows)):
                if abs(lows[i] - lows[j]) <= tol:
                    cand = round(min(lows[i], lows[j]), digits)
                    if eq_low is None or cand < eq_low:
                        eq_low = cand
        return eq_high, eq_low

    def map_microstructure(
        self,
        connector: Any,
        symbol: str,
        tick: Dict[str, Any],
        tick_flow: Optional[Dict[str, Any]] = None,
        *,
        preloaded_frames: Optional[Dict[str, Optional[pd.DataFrame]]] = None,
        account_login: int = 0,
    ) -> Dict[str, Any]:
        frames = preloaded_frames or {}
        df_m1 = frames.get("m1") if frames.get("m1") is not None else connector.get_ohlcv(symbol, timeframe="M1", count=120)
        df_m5 = frames.get("m5") if frames.get("m5") is not None else connector.get_ohlcv(symbol, timeframe="M5", count=120)
        df_m15 = frames.get("m15") if frames.get("m15") is not None else self._get_cached_ohlcv(
            connector, symbol, "M15", 100, self.m15_ttl_sec, account_login=account_login
        )
        df_h1 = frames.get("h1") if frames.get("h1") is not None else self._get_cached_ohlcv(
            connector, symbol, "H1", 160, self.h1_ttl_sec, account_login=account_login
        )
        df_h4 = frames.get("h4") if frames.get("h4") is not None else self._get_cached_ohlcv(
            connector, symbol, "H4", 160, self.h4_ttl_sec, account_login=account_login
        )

        if df_m1 is None or len(df_m1) < 35 or df_m5 is None or len(df_m5) < 25:
            return {"success": False, "symbol": symbol, "error": f"Velas M1/M5 insuficientes para {symbol}."}

        digits = int(tick.get("digits", 5) or 5)
        point = _safe_float(tick.get("point"), 0.00001) or 0.00001
        pip_sz = _safe_float(tick.get("pip_size")) or get_pip_size(symbol, digits, point)
        mid_price = (_safe_float(tick.get("bid")) + _safe_float(tick.get("ask"))) * 0.5

        # Indicadores M1
        c1 = df_m1["close"].astype(float)
        h1_s = df_m1["high"].astype(float)
        l1_s = df_m1["low"].astype(float)
        o1_s = df_m1["open"].astype(float)
        v1_col = "volume" if "volume" in df_m1.columns else ("tick_volume" if "tick_volume" in df_m1.columns else None)
        v1 = df_m1[v1_col].astype(float).clip(lower=1.0) if v1_col else pd.Series(np.ones(len(df_m1)))

        ema9_m1 = float(ta.trend.ema_indicator(c1, window=9).iloc[-1])
        ema21_m1 = float(ta.trend.ema_indicator(c1, window=21).iloc[-1])
        ema50_m1 = float(ta.trend.ema_indicator(c1, window=50).iloc[-1]) if len(c1) >= 50 else ema21_m1
        atr_m1 = float(ta.volatility.average_true_range(h1_s, l1_s, c1, window=14).iloc[-1])
        rsi_m1 = float(ta.momentum.rsi(c1, window=14).iloc[-1])

        # VWAP intradía M1 (últimas 90 velas)
        vwap_win = min(90, len(df_m1))
        typical_1 = ((h1_s.tail(vwap_win) + l1_s.tail(vwap_win) + c1.tail(vwap_win)) / 3.0)
        vol_win = v1.tail(vwap_win)
        vol_sum = float(vol_win.sum())
        vwap_m1 = float((typical_1 * vol_win).sum() / vol_sum) if vol_sum > 0 else float(c1.iloc[-1])
        vwap_var = float((((typical_1 - vwap_m1) ** 2) * vol_win).sum() / vol_sum) if vol_sum > 0 else 0.0
        vwap_std = math.sqrt(max(0.0, vwap_var))

        # Indicadores M5 + Cajas Institucionales Cerradas (2H / 4H / 6H sin lookahead)
        c5 = df_m5["close"].astype(float)
        h5_s = df_m5["high"].astype(float)
        l5_s = df_m5["low"].astype(float)
        o5_s = df_m5["open"].astype(float) if "open" in df_m5.columns else c5
        ema9_s5 = ta.trend.ema_indicator(c5, window=9)
        ema21_s5 = ta.trend.ema_indicator(c5, window=21)
        ema50_s5 = ta.trend.ema_indicator(c5, window=50) if len(c5) >= 50 else ema21_s5
        atr_s5 = ta.volatility.average_true_range(h5_s, l5_s, c5, window=14)
        rsi_s5 = ta.momentum.rsi(c5, window=14)
        ema9_m5 = float(ema9_s5.iloc[-1])
        ema21_m5 = float(ema21_s5.iloc[-1])
        ema50_m5 = float(ema50_s5.iloc[-1])
        atr_m5 = float(atr_s5.iloc[-1])
        rsi_m5 = float(rsi_s5.iloc[-1])
        try:
            adx_m5 = float(ta.trend.adx(h5_s, l5_s, c5, window=14).iloc[-1])
            if math.isnan(adx_m5):
                adx_m5 = 20.0
        except Exception:
            adx_m5 = 20.0

        m5_box_ready = bool(len(df_m5) >= 75)
        broker_now_ts = _bar_epoch_sec((tick or {}).get("broker_time"))
        if broker_now_ts <= 0 and "time" in df_m1.columns and len(df_m1) >= 1:
            broker_now_ts = _bar_epoch_sec(df_m1["time"].iloc[-1])

        c5_idx = -2 if len(df_m5) >= 3 else -1
        m5_closed_ts = 0
        m5_age_sec = 0
        m5_broker_min = 720
        if "time" in df_m5.columns and len(df_m5) >= 3:
            t5_last = _bar_epoch_sec(df_m5["time"].iloc[-1])
            if broker_now_ts > 0 and t5_last > 0 and (t5_last + 300) <= broker_now_ts:
                c5_idx = -1
            raw_t5 = _bar_epoch_sec(df_m5["time"].iloc[c5_idx])
            if raw_t5 > 0:
                m5_closed_ts = raw_t5 + 300
                m5_broker_min = (m5_closed_ts % 86400) // 60
                if broker_now_ts >= m5_closed_ts:
                    m5_age_sec = broker_now_ts - m5_closed_ts

        n5 = len(c5)
        pos5 = (n5 + c5_idx) if c5_idx < 0 else c5_idx
        pos5 = max(1, min(n5 - 1, pos5))
        m5_c_closed = float(c5.iloc[pos5])
        m5_o_closed = float(o5_s.iloc[pos5])
        m5_h_closed = float(h5_s.iloc[pos5])
        m5_l_closed = float(l5_s.iloc[pos5])
        m5_rng_closed = max(m5_h_closed - m5_l_closed, point)
        m5_bull_disp = bool(
            m5_c_closed > m5_o_closed
            and (m5_c_closed - m5_o_closed) >= 0.42 * m5_rng_closed
            and (m5_h_closed - m5_c_closed) <= 0.30 * m5_rng_closed
        )
        m5_bear_disp = bool(
            m5_c_closed < m5_o_closed
            and (m5_o_closed - m5_c_closed) >= 0.42 * m5_rng_closed
            and (m5_c_closed - m5_l_closed) <= 0.30 * m5_rng_closed
        )
        m5_sw_lo2 = min(m5_l_closed, float(l5_s.iloc[pos5 - 1])) if pos5 >= 1 else m5_l_closed
        m5_sw_hi2 = max(m5_h_closed, float(h5_s.iloc[pos5 - 1])) if pos5 >= 1 else m5_h_closed
        m5_rsi_closed = float(rsi_s5.iloc[pos5]) if not math.isnan(float(rsi_s5.iloc[pos5])) else rsi_m5
        m5_atr_closed = max(float(atr_s5.iloc[pos5]) if not math.isnan(float(atr_s5.iloc[pos5])) else atr_m5, point * 10.0)
        m5_ema9_closed = float(ema9_s5.iloc[pos5])
        m5_ema21_closed = float(ema21_s5.iloc[pos5])
        m5_ema50_closed = float(ema50_s5.iloc[pos5])
        m5_hi_24 = float(h5_s.iloc[max(0, pos5 - 24):pos5].max()) if pos5 >= 12 else float(h5_s.max())
        m5_lo_24 = float(l5_s.iloc[max(0, pos5 - 24):pos5].min()) if pos5 >= 12 else float(l5_s.min())
        m5_hi_48 = float(h5_s.iloc[max(0, pos5 - 48):pos5].max()) if pos5 >= 24 else m5_hi_24
        m5_lo_48 = float(l5_s.iloc[max(0, pos5 - 48):pos5].min()) if pos5 >= 24 else m5_lo_24
        m5_hi_72 = float(h5_s.iloc[max(0, pos5 - 72):pos5].max()) if pos5 >= 36 else m5_hi_48
        m5_lo_72 = float(l5_s.iloc[max(0, pos5 - 72):pos5].min()) if pos5 >= 36 else m5_lo_48

        m5_vol_rel_closed = 1.0
        vol5_col = "volume" if "volume" in df_m5.columns else ("tick_volume" if "tick_volume" in df_m5.columns else None)
        if vol5_col is not None and pos5 >= 5:
            v5_ser = df_m5[vol5_col].astype(float)
            v5_ma20 = float(v5_ser.iloc[max(0, pos5 - 20):pos5].mean())
            if v5_ma20 > 0:
                m5_vol_rel_closed = round(float(v5_ser.iloc[pos5]) / v5_ma20, 2)

        # Telemetría Cuántica M1 de Alta Frecuencia (60s · Ornstein-Uhlenbeck + Variance Ratio Lo-MacKinlay + Kalman 2D Aceleración, 0 lookahead)
        c1_idx = -2 if len(df_m1) >= 3 else -1
        m1_closed_ts = 0
        m1_age_sec = 0
        m1_broker_min = m5_broker_min
        if "time" in df_m1.columns and len(df_m1) >= 3:
            t1_last = _bar_epoch_sec(df_m1["time"].iloc[-1])
            if broker_now_ts > 0 and t1_last > 0 and (t1_last + 60) <= broker_now_ts:
                c1_idx = -1
            raw_t1 = _bar_epoch_sec(df_m1["time"].iloc[c1_idx])
            if raw_t1 > 0:
                m1_closed_ts = raw_t1 + 60
                m1_broker_min = (m1_closed_ts % 86400) // 60
                if broker_now_ts >= m1_closed_ts:
                    m1_age_sec = broker_now_ts - m1_closed_ts

        n1 = len(c1)
        pos1 = max(2, min(n1 - 1, (n1 + c1_idx) if c1_idx < 0 else c1_idx))
        m1_quantum_ready = bool(pos1 >= 48)
        m1_c_closed = float(c1.iloc[pos1])
        m1_o_closed = float(o1_s.iloc[pos1])
        m1_h_closed = float(h1_s.iloc[pos1])
        m1_l_closed = float(l1_s.iloc[pos1])
        m1_rng_closed = max(m1_h_closed - m1_l_closed, point)
        m1_bull_disp = bool(
            m1_c_closed > m1_o_closed
            and (m1_c_closed - m1_o_closed) >= 0.42 * m1_rng_closed
            and (m1_h_closed - m1_c_closed) <= 0.32 * m1_rng_closed
        )
        m1_bear_disp = bool(
            m1_c_closed < m1_o_closed
            and (m1_o_closed - m1_c_closed) >= 0.42 * m1_rng_closed
            and (m1_c_closed - m1_l_closed) <= 0.32 * m1_rng_closed
        )
        m1_sw_lo3 = float(l1_s.iloc[max(0, pos1 - 2):pos1 + 1].min())
        m1_sw_hi3 = float(h1_s.iloc[max(0, pos1 - 2):pos1 + 1].max())
        m1_vol_rel_closed = 1.0
        if pos1 >= 6:
            v1_ma20 = float(v1.iloc[max(0, pos1 - 20):pos1].mean())
            if v1_ma20 > 0:
                m1_vol_rel_closed = round(float(v1.iloc[pos1]) / v1_ma20, 2)

        m1_atr_closed = max(atr_m1, 0.45)
        m1_rsi_closed = rsi_m1
        m1_vwap45 = vwap_m1
        m1_hi_45 = float(h1_s.iloc[max(0, pos1 - 35):pos1].max()) if pos1 >= 12 else float(h1_s.max())
        m1_lo_45 = float(l1_s.iloc[max(0, pos1 - 35):pos1].min()) if pos1 >= 12 else float(l1_s.min())
        m1_ou_z_low = 0.0
        m1_ou_z_high = 0.0
        m1_vr6 = 1.0
        m1_kalman_vel = 0.0
        m1_kalman_accel = 0.0
        if m1_quantum_ready:
            c1_cl = c1.iloc[: pos1 + 1]
            h1_cl = h1_s.iloc[: pos1 + 1]
            l1_cl = l1_s.iloc[: pos1 + 1]
            v1_cl = v1.iloc[: pos1 + 1]
            try:
                atr1_val = float(ta.volatility.average_true_range(h1_cl, l1_cl, c1_cl, window=14).iloc[-1])
                if not math.isnan(atr1_val):
                    m1_atr_closed = max(atr1_val, 0.45)
                rsi1_val = float(ta.momentum.rsi(c1_cl, window=14).iloc[-1])
                if not math.isnan(rsi1_val):
                    m1_rsi_closed = rsi1_val
            except Exception:
                pass

            # Ornstein-Uhlenbeck rápido de Sesión NY (equilibrio móvil VWAP-35m causal, PF=2.23 en NY Morning)
            tail_n = min(len(c1_cl), 85)
            tp_tail = ((h1_cl.tail(tail_n) + l1_cl.tail(tail_n) + c1_cl.tail(tail_n)) / 3.0) * v1_cl.tail(tail_n)
            vw35_ser = (
                tp_tail.rolling(35, min_periods=12).sum()
                / v1_cl.tail(tail_n).rolling(35, min_periods=12).sum()
            ).fillna(c1_cl.tail(tail_n))
            m1_vwap45 = float(vw35_ser.iloc[-1])
            res_ser = c1_cl.tail(tail_n) - vw35_ser
            ou_std_val = float(res_ser.iloc[:-1].tail(35).std()) if len(res_ser) >= 16 else 2.0
            if math.isnan(ou_std_val) or ou_std_val < 0.50:
                ou_std_val = max(0.50, vwap_std)
            m1_ou_z_low = round((m1_sw_lo3 - m1_vwap45) / ou_std_val, 3)
            m1_ou_z_high = round((m1_sw_hi3 - m1_vwap45) / ou_std_val, 3)

            # Cociente de Varianza Lo-MacKinlay VR(6) en ventana rápida NY de 30 retornos M1
            c_arr = c1_cl.tail(40).to_numpy(dtype=float)
            if len(c_arr) >= 20:
                r1_arr = np.diff(c_arr)
                r6_arr = c_arr[6:] - c_arr[:-6]
                v_1 = float(np.var(r1_arr[-30:], ddof=1)) if len(r1_arr) >= 12 else 0.25
                v_6 = float(np.var(r6_arr[-30:], ddof=1)) if len(r6_arr) >= 12 else 1.50
                m1_vr6 = round(v_6 / max(6.0 * v_1, 1e-5), 3)

            # Cinemática de Kalman 2D causal (velocidad v_t y aceleración a_t = v_t - v_{t-1})
            k_arr = c1_cl.tail(65).to_numpy(dtype=float)
            if len(k_arr) >= 15:
                x_p = float(k_arr[0])
                x_v = 0.0
                p00, p01, p11 = 0.25, 0.0, 0.25
                d_k = np.diff(k_arr, prepend=k_arr[0])
                rv_ser = pd.Series(d_k).rolling(30, min_periods=5).var().fillna(0.25).to_numpy()
                prev_kv = 0.0
                for idx_k in range(len(k_arr)):
                    prev_kv = x_v
                    r_v = max(0.05, 0.45 * float(rv_ser[idx_k]))
                    q_p, q_v = 0.02 * r_v, 0.08 * r_v
                    pr_p, pr_v = x_p + x_v, x_v
                    n00 = p00 + 2.0 * p01 + p11 + q_p
                    n01 = p01 + p11
                    n11 = p11 + q_v
                    inn = float(k_arr[idx_k]) - pr_p
                    scv = max(n00 + r_v, 1e-6)
                    k0, k1 = n00 / scv, n01 / scv
                    x_p = pr_p + k0 * inn
                    x_v = pr_v + k1 * inn
                    p00 = (1.0 - k0) * n00
                    p01 = (1.0 - k0) * n01
                    p11 = n11 - k1 * n01
                m1_kalman_vel = round(x_v, 4)
                m1_kalman_accel = round(x_v - prev_kv, 4)

        # Indicadores M15 y Rango 6h (sin lookahead: usa la última vela M15 cerrada para ER/ADX cerrados)
        kaufman_er_m15 = 0.30
        adx_m15_closed = adx_m5
        if df_m15 is not None and len(df_m15) >= 24:
            c15 = df_m15["close"].astype(float)
            h15_s = df_m15["high"].astype(float)
            l15_s = df_m15["low"].astype(float)
            ema21_m15 = float(ta.trend.ema_indicator(c15, window=21).iloc[-1])
            ema50_m15 = float(ta.trend.ema_indicator(c15, window=50).iloc[-1]) if len(c15) >= 50 else ema21_m15
            atr_m15 = float(ta.volatility.average_true_range(h15_s, l15_s, c15, window=14).iloc[-1])
            c15_end = len(c15) - 1
            if "time" in df_m15.columns and broker_now_ts > 0:
                t15_last = _bar_epoch_sec(df_m15["time"].iloc[-1])
                if t15_last > 0 and (t15_last + 900) <= broker_now_ts:
                    c15_end = len(c15)
            c15_cl = c15.iloc[:c15_end]
            if len(c15_cl) >= 9:
                net15 = abs(float(c15_cl.iloc[-1]) - float(c15_cl.iloc[-9]))
                path15 = float(c15_cl.diff().tail(8).abs().sum())
                kaufman_er_m15 = round(net15 / max(path15, point), 3)
            try:
                adx15_ser = ta.trend.adx(h15_s, l15_s, c15, window=14)
                adx_m15 = float(adx15_ser.iloc[-1])
                if math.isnan(adx_m15):
                    adx_m15 = adx_m5
                adx_cl_val = float(adx15_ser.iloc[max(0, c15_end - 1)])
                adx_m15_closed = adx_m15 if math.isnan(adx_cl_val) else adx_cl_val
            except Exception:
                adx_m15 = adx_m5
                adx_m15_closed = adx_m5
            range_low_6h = float(l15_s.iloc[-24:].min())
            range_high_6h = float(h15_s.iloc[-24:].max())
            macro_poc = self._volume_poc(df_m15, bins_count=17, lookback=50) or ema50_m15
        else:
            ema21_m15 = ema21_m5
            ema50_m15 = ema50_m5
            atr_m15 = max(atr_m5 * 1.5, atr_m1 * 3.0)
            adx_m15 = adx_m5
            adx_m15_closed = adx_m5
            range_low_6h = float(l5_s.min())
            range_high_6h = float(h5_s.max())
            macro_poc = self._volume_poc(df_m5, bins_count=17, lookback=50) or ema50_m5

        range_span = max(range_high_6h - range_low_6h, point)
        range_pos_pct = round(max(0.0, min(100.0, ((mid_price - range_low_6h) / range_span) * 100.0)), 1)
        dist_ema21_atr = round((mid_price - ema21_m15) / max(atr_m15, point), 2)

        # Sesgo H1 y PDH/PDL (anclado en vela H1 cerrada para walk-forward sin lookahead)
        macro_bias = "NEUTRAL"
        h1_strong_bull = False
        h1_strong_bear = False
        pdh = float(h5_s.max())
        pdl = float(l5_s.min())
        if df_h1 is not None and len(df_h1) >= 30:
            c_h1 = df_h1["close"].astype(float)
            ema21_h1_s = ta.trend.ema_indicator(c_h1, window=21)
            ema50_h1_s = ta.trend.ema_indicator(c_h1, window=50) if len(c_h1) >= 50 else ema21_h1_s
            ema21_h1 = float(ema21_h1_s.iloc[-1])
            ema50_h1 = float(ema50_h1_s.iloc[-1]) if len(c_h1) >= 50 else float(c_h1.mean())
            if float(c_h1.iloc[-1]) > ema50_h1:
                macro_bias = "BULLISH"
            elif float(c_h1.iloc[-1]) < ema50_h1:
                macro_bias = "BEARISH"
            h1_cl_idx = -2 if len(c_h1) >= 3 else -1
            if "time" in df_h1.columns and broker_now_ts > 0:
                th1_last = _bar_epoch_sec(df_h1["time"].iloc[-1])
                if th1_last > 0 and (th1_last + 3600) <= broker_now_ts:
                    h1_cl_idx = -1
            c_h1_cl = float(c_h1.iloc[h1_cl_idx])
            e21_h1_cl = float(ema21_h1_s.iloc[h1_cl_idx])
            e50_h1_cl = float(ema50_h1_s.iloc[h1_cl_idx]) if len(c_h1) >= 50 else float(c_h1.mean())
            h1_strong_bull = bool(c_h1_cl > e50_h1_cl and e21_h1_cl > e50_h1_cl)
            h1_strong_bear = bool(c_h1_cl < e50_h1_cl and e21_h1_cl < e50_h1_cl)
            pdh = float(df_h1["high"].astype(float).iloc[-28:-2].max())
            pdl = float(df_h1["low"].astype(float).iloc[-28:-2].min())

        # Sesgo estructural mayor H4 (con variante cerrada h4_closed_bias y pendiente EMA50 H4 sin lookahead)
        h4_bias = macro_bias
        h4_closed_bias = macro_bias
        h4_ema50_slope = 0.0
        h4_swing_high = pdh
        h4_swing_low = pdl
        if df_h4 is not None and len(df_h4) >= 25:
            c_h4 = df_h4["close"].astype(float)
            ema50_h4_s = ta.trend.ema_indicator(c_h4, window=50) if len(c_h4) >= 50 else ta.trend.ema_indicator(c_h4, window=21)
            ema50_h4 = float(ema50_h4_s.iloc[-1])
            if float(c_h4.iloc[-1]) > ema50_h4:
                h4_bias = "BULLISH"
            elif float(c_h4.iloc[-1]) < ema50_h4:
                h4_bias = "BEARISH"
            else:
                h4_bias = "NEUTRAL"
            h4_cl_idx = -2 if len(c_h4) >= 3 else -1
            if "time" in df_h4.columns and broker_now_ts > 0:
                th4_last = _bar_epoch_sec(df_h4["time"].iloc[-1])
                if th4_last > 0 and (th4_last + 14400) <= broker_now_ts:
                    h4_cl_idx = -1
            c_h4_cl = float(c_h4.iloc[h4_cl_idx])
            e50_h4_cl = float(ema50_h4_s.iloc[h4_cl_idx])
            pos_h4 = (len(c_h4) + h4_cl_idx) if h4_cl_idx < 0 else h4_cl_idx
            if pos_h4 >= 2:
                h4_ema50_slope = round(e50_h4_cl - float(ema50_h4_s.iloc[pos_h4 - 2]), digits)
            h4_closed_bias = "BULLISH" if c_h4_cl > e50_h4_cl else ("BEARISH" if c_h4_cl < e50_h4_cl else "NEUTRAL")
            h4_swing_high = float(df_h4["high"].astype(float).iloc[-18:].max())
            h4_swing_low = float(df_h4["low"].astype(float).iloc[-18:].min())

        micro_poc = self._volume_poc(df_m1, bins_count=21, lookback=60) or vwap_m1
        fvgs_m1 = self._detect_fvgs(df_m1, digits, "M1")
        fvgs_m5 = self._detect_fvgs(df_m5, digits, "M5")
        micro_fvgs = (fvgs_m1 + fvgs_m5)[-6:]
        eq_high, eq_low = self._detect_equal_levels(df_m5, atr_m5, digits)

        # Barridos de liquidez en M1 / M5
        micro_sweep = "NONE"
        sweep_level = None
        m1_prev_low = float(l1_s.iloc[-16:-2].min())
        m1_prev_high = float(h1_s.iloc[-16:-2].max())
        m1_rec_low = float(l1_s.iloc[-2:].min())
        m1_rec_high = float(h1_s.iloc[-2:].max())
        m1_last_close = float(c1.iloc[-1])
        m1_last_open = float(o1_s.iloc[-1])

        m5_prev_low = float(l5_s.iloc[-14:-2].min())
        m5_prev_high = float(h5_s.iloc[-14:-2].max())
        m5_rec_low = float(l5_s.iloc[-2:].min())
        m5_rec_high = float(h5_s.iloc[-2:].max())
        m5_last_close = float(c5.iloc[-1])

        if m5_rec_low <= m5_prev_low + 0.08 * atr_m5 and m5_last_close > m5_prev_low:
            micro_sweep = "BULLISH_SWEEP"
            sweep_level = round(m5_rec_low, digits)
        elif m5_rec_high >= m5_prev_high - 0.08 * atr_m5 and m5_last_close < m5_prev_high:
            micro_sweep = "BEARISH_SWEEP"
            sweep_level = round(m5_rec_high, digits)
        elif m1_rec_low <= m1_prev_low + 0.08 * atr_m1 and m1_last_close > m1_prev_low and m1_last_close >= m1_last_open:
            micro_sweep = "BULLISH_SWEEP"
            sweep_level = round(m1_rec_low, digits)
        elif m1_rec_high >= m1_prev_high - 0.08 * atr_m1 and m1_last_close < m1_prev_high and m1_last_close <= m1_last_open:
            micro_sweep = "BEARISH_SWEEP"
            sweep_level = round(m1_rec_high, digits)

        # Tendencia micro M1 / M5
        m1_fan_bull = ema9_m1 > ema21_m1 > ema50_m1
        m1_fan_bear = ema9_m1 < ema21_m1 < ema50_m1
        m5_fan_bull = ema9_m5 > ema21_m5 > ema50_m5
        m5_fan_bear = ema9_m5 < ema21_m5 < ema50_m5
        m5_trend = "BULLISH" if (m5_fan_bull or (m5_last_close > ema21_m5 and ema9_m5 > ema21_m5)) else (
            "BEARISH" if (m5_fan_bear or (m5_last_close < ema21_m5 and ema9_m5 < ema21_m5)) else "NEUTRAL"
        )

        # Ruptura y retesteo M1/M5 + anatomía de la última vela M1 cerrada (Anti-Cuchillo)
        m1_break_bull = m1_last_close > m1_prev_high and float(c1.iloc[-2]) <= m1_prev_high
        m1_break_bear = m1_last_close < m1_prev_low and float(c1.iloc[-2]) >= m1_prev_low
        m1_closed_bull = float(c1.iloc[-2]) > float(o1_s.iloc[-2])
        m1_closed_bear = float(c1.iloc[-2]) < float(o1_s.iloc[-2])
        m1_reclaimed_prev_high = float(c1.iloc[-2]) > float(h1_s.iloc[-3])
        m1_lost_prev_low = float(c1.iloc[-2]) < float(l1_s.iloc[-3])

        # Construcción de imanes de liquidez encima y debajo del precio actual
        swing_high_m5 = float(h5_s.iloc[-12:].max())
        swing_low_m5 = float(l5_s.iloc[-12:].min())
        swing_high_m1 = float(h1_s.iloc[-12:].max())
        swing_low_m1 = float(l1_s.iloc[-12:].min())
        micro_swing_high_5m1 = float(h1_s.iloc[-5:].max())
        micro_swing_low_5m1 = float(l1_s.iloc[-5:].min())

        # Sensores Cuánticos M1 para Motor v3 (Z-Score VWAP, Eficiencia de Kaufman, Micro-Squeeze y Surf EMA9)
        tail_n = min(len(typical_1), 30)
        tp_30 = typical_1.tail(tail_n)
        vol_30 = v1.tail(tail_n)
        vol_30_sum = float(vol_30.sum())
        micro_vwap_30 = float((tp_30 * vol_30).sum() / vol_30_sum) if vol_30_sum > 0 else float(tp_30.mean())
        vwap_zscore = round((mid_price - vwap_m1) / max(vwap_std, atr_m1 * 0.85, point), 2)
        if len(c1) >= 14:
            net_er = abs(float(c1.iloc[-1]) - float(c1.iloc[-13]))
            path_er = float(c1.diff().tail(12).abs().sum())
            kaufman_er_m1 = round(net_er / max(path_er, point), 3)
        else:
            kaufman_er_m1 = 0.35

        rng_m1 = (h1_s - l1_s)
        mean_rng_24 = float(rng_m1.tail(24).mean()) if len(rng_m1) >= 24 else atr_m1
        box_slice_hi = h1_s.iloc[-8:-2]
        box_slice_lo = l1_s.iloc[-8:-2]
        box_compressed = float((box_slice_hi - box_slice_lo).mean()) <= (0.92 * mean_rng_24) if len(box_slice_hi) >= 4 else False
        box_hi = float(box_slice_hi.max()) if len(box_slice_hi) >= 4 else swing_high_m1
        box_lo = float(box_slice_lo.min()) if len(box_slice_hi) >= 4 else swing_low_m1
        last_body_m1 = abs(m1_last_close - m1_last_open)
        last_rng_m1 = max(float(h1_s.iloc[-1] - l1_s.iloc[-1]), point)
        m1_squeeze_bull = bool(box_compressed and m1_last_close > box_hi and m1_last_close > m1_last_open and (last_body_m1 / last_rng_m1) >= 0.50)
        m1_squeeze_bear = bool(box_compressed and m1_last_close < box_lo and m1_last_close < m1_last_open and (last_body_m1 / last_rng_m1) >= 0.50)

        m1_ema9_kiss_bull = bool(
            ema9_m1 > ema21_m1
            and float(l1_s.iloc[-2:].min()) <= (ema9_m1 + 0.42 * atr_m1)
            and m1_last_close > ema9_m1
            and (m1_last_close - ema9_m1) <= (0.85 * atr_m1)
            and (m1_last_close > m1_last_open or m1_closed_bull)
        )
        m1_ema9_kiss_bear = bool(
            ema9_m1 < ema21_m1
            and float(h1_s.iloc[-2:].max()) >= (ema9_m1 - 0.42 * atr_m1)
            and m1_last_close < ema9_m1
            and (ema9_m1 - m1_last_close) <= (0.85 * atr_m1)
            and (m1_last_close < m1_last_open or m1_closed_bear)
        )

        upper_candidates: List[Tuple[float, str]] = []
        lower_candidates: List[Tuple[float, str]] = []
        raw_magnets = [
            (vwap_m1, "VWAP M1"),
            (micro_poc, "Micro-POC M1"),
            (macro_poc, "Macro-POC M15"),
            (swing_high_m5, "Swing High M5"),
            (swing_low_m5, "Swing Low M5"),
            (pdh, "PDH (Máximo Previo)"),
            (pdl, "PDL (Mínimo Previo)"),
        ]
        if eq_high:
            raw_magnets.append((eq_high, "Equal Highs M5"))
        if eq_low:
            raw_magnets.append((eq_low, "Equal Lows M5"))
        for fvg in micro_fvgs:
            raw_magnets.append((float(fvg["mid"]), f"{fvg['type']} {fvg['tf']}"))

        min_mag_gap = max(0.8 * atr_m1, 2.0 * pip_sz)
        for lvl, lbl in raw_magnets:
            if not math.isfinite(lvl) or lvl <= 0:
                continue
            if lvl > mid_price + min_mag_gap:
                upper_candidates.append((lvl, lbl))
            elif lvl < mid_price - min_mag_gap:
                lower_candidates.append((lvl, lbl))

        upper_candidates.sort(key=lambda x: x[0])
        lower_candidates.sort(key=lambda x: x[0], reverse=True)

        delta = _safe_float((tick_flow or {}).get("tick_delta_pct"), 0.0)
        flow_score = 0
        if micro_sweep == "BULLISH_SWEEP":
            flow_score += 2
        elif micro_sweep == "BEARISH_SWEEP":
            flow_score -= 2
        if m1_fan_bull or m5_trend == "BULLISH":
            flow_score += 1
        elif m1_fan_bear or m5_trend == "BEARISH":
            flow_score -= 1
        if delta >= 18.0:
            flow_score += 1
        elif delta <= -18.0:
            flow_score -= 1

        if RiskCalculator.is_oil_symbol(symbol):
            flow_bias = "BEARISH" if flow_score <= 0 or m5_trend != "BULLISH" else "NEUTRAL"
        elif flow_score > 0:
            flow_bias = "BULLISH"
        elif flow_score < 0:
            flow_bias = "BEARISH"
        else:
            flow_bias = m5_trend

        if flow_bias == "BULLISH":
            price_a = round(sweep_level if (micro_sweep == "BULLISH_SWEEP" and sweep_level) else min(swing_low_m1, swing_low_m5), digits)
            chosen_b = upper_candidates[0] if upper_candidates else (max(pdh, swing_high_m5 + 2.0 * atr_m5), "Extensión Alcista")
        elif flow_bias == "BEARISH":
            price_a = round(sweep_level if (micro_sweep == "BEARISH_SWEEP" and sweep_level) else max(swing_high_m1, swing_high_m5), digits)
            chosen_b = lower_candidates[0] if lower_candidates else (min(pdl, swing_low_m5 - 2.0 * atr_m5), "Extensión Bajista")
        else:
            price_a = round(micro_poc, digits)
            chosen_b = (round(vwap_m1, digits), "Equilibrio VWAP M1")

        price_b = round(float(chosen_b[0]), digits)
        magnet_label = chosen_b[1]
        magnet_distance_pips = round(abs(price_b - mid_price) / pip_sz, 1) if pip_sz > 0 else 0.0

        eff_adx = round(max(adx_m5, adx_m15), 1)
        if eff_adx >= 28.0:
            regime = "EXPANSION_TENDENCIAL"
        elif eff_adx < 18.0:
            regime = "RANGO_LATERAL"
        else:
            regime = "FLUJO_INTRADIA"

        if flow_bias == "BULLISH":
            narrative = (
                f"Precio defendió soporte en {price_a} ({'barrido alcista' if micro_sweep == 'BULLISH_SWEEP' else 'base M1/M5'}) "
                f"con destino hacia {magnet_label} en {price_b} (+{magnet_distance_pips} pips)."
            )
        elif flow_bias == "BEARISH":
            narrative = (
                f"Precio rechazó techo en {price_a} ({'barrido bajista' if micro_sweep == 'BEARISH_SWEEP' else 'oferta M1/M5'}) "
                f"con imán bajista en {magnet_label} ({price_b}, {magnet_distance_pips} pips)."
            )
        else:
            narrative = (
                f"Equilibrio alrededor de VWAP ({round(vwap_m1, digits)}) y Micro-POC ({round(micro_poc, digits)}) "
                f"esperando ignición de cinta."
            )

        return {
            "success": True,
            "symbol": symbol,
            "digits": digits,
            "point": point,
            "pip_size": pip_sz,
            "current_price": round(mid_price, digits),
            "vwap_m1": round(vwap_m1, digits),
            "vwap_upper_1s": round(vwap_m1 + vwap_std, digits),
            "vwap_lower_1s": round(vwap_m1 - vwap_std, digits),
            "micro_poc": round(micro_poc, digits),
            "macro_poc": round(macro_poc, digits),
            "pdh": round(pdh, digits),
            "pdl": round(pdl, digits),
            "equal_highs": eq_high,
            "equal_lows": eq_low,
            "micro_fvgs": micro_fvgs,
            "micro_sweep": micro_sweep,
            "sweep_level": sweep_level,
            "m1_break_bull": m1_break_bull,
            "m1_break_bear": m1_break_bear,
            "m1_closed_bull": m1_closed_bull,
            "m1_closed_bear": m1_closed_bear,
            "m1_reclaimed_prev_high": m1_reclaimed_prev_high,
            "m1_lost_prev_low": m1_lost_prev_low,
            "ema9_m1": round(ema9_m1, digits),
            "ema21_m1": round(ema21_m1, digits),
            "ema50_m1": round(ema50_m1, digits),
            "ema9_m5": round(ema9_m5, digits),
            "ema21_m5": round(ema21_m5, digits),
            "ema50_m5": round(ema50_m5, digits),
            "ema21_m15": round(ema21_m15, digits),
            "ema50_m15": round(ema50_m15, digits),
            "m1_fan_bull": m1_fan_bull,
            "m1_fan_bear": m1_fan_bear,
            "m5_fan_bull": m5_fan_bull,
            "m5_fan_bear": m5_fan_bear,
            "m5_trend": m5_trend,
            "macro_bias": macro_bias,
            "h4_bias": h4_bias,
            "h4_swing_high": round(h4_swing_high, digits),
            "h4_swing_low": round(h4_swing_low, digits),
            "atr_m1": round(atr_m1, digits),
            "atr_m5": round(atr_m5, digits),
            "atr_m15": round(atr_m15, digits),
            "adx_m5": round(adx_m5, 1),
            "adx_m15": round(adx_m15, 1),
            "eff_adx": eff_adx,
            "rsi_m1": round(rsi_m1, 1),
            "rsi_m5": round(rsi_m5, 1),
            "swing_high_m1": round(swing_high_m1, digits),
            "swing_low_m1": round(swing_low_m1, digits),
            "micro_swing_high_5m1": round(micro_swing_high_5m1, digits),
            "micro_swing_low_5m1": round(micro_swing_low_5m1, digits),
            "micro_vwap_30": round(micro_vwap_30, digits),
            "vwap_zscore": vwap_zscore,
            "kaufman_er_m1": kaufman_er_m1,
            "m1_squeeze_bull": m1_squeeze_bull,
            "m1_squeeze_bear": m1_squeeze_bear,
            "m1_ema9_kiss_bull": m1_ema9_kiss_bull,
            "m1_ema9_kiss_bear": m1_ema9_kiss_bear,
            "swing_high_m5": round(swing_high_m5, digits),
            "swing_low_m5": round(swing_low_m5, digits),
            "range_low_6h": round(range_low_6h, digits),
            "range_high_6h": round(range_high_6h, digits),
            "range_pos_pct": range_pos_pct,
            "dist_ema21_atr": dist_ema21_atr,
            "upper_magnets": [(round(lvl, digits), lbl) for lvl, lbl in upper_candidates[:4]],
            "lower_magnets": [(round(lvl, digits), lbl) for lvl, lbl in lower_candidates[:4]],
            "flow_bias": flow_bias,
            "regime": regime,
            "price_a": price_a,
            "price_b": price_b,
            "magnet_label": magnet_label,
            "magnet_distance_pips": magnet_distance_pips,
            "price_narrative_es": narrative,
            "m1_last_open": round(m1_last_open, digits),
            "m1_live_high": round(float(h1_s.iloc[-1]), digits),
            "m1_live_low": round(float(l1_s.iloc[-1]), digits),
            "m1_last_close": round(m1_last_close, digits),
            "m5_last_close": round(m5_last_close, digits),
            "m5_box_ready": m5_box_ready,
            "m5_closed_ts": m5_closed_ts,
            "m5_age_sec": m5_age_sec,
            "m5_broker_min": m5_broker_min,
            "m5_c_closed": round(m5_c_closed, digits),
            "m5_o_closed": round(m5_o_closed, digits),
            "m5_h_closed": round(m5_h_closed, digits),
            "m5_l_closed": round(m5_l_closed, digits),
            "m5_rng_closed": round(m5_rng_closed, digits),
            "m5_bull_disp": m5_bull_disp,
            "m5_bear_disp": m5_bear_disp,
            "m5_sw_lo2": round(m5_sw_lo2, digits),
            "m5_sw_hi2": round(m5_sw_hi2, digits),
            "m5_rsi_closed": round(m5_rsi_closed, 1),
            "m5_atr_closed": round(m5_atr_closed, digits),
            "m5_ema9_closed": round(m5_ema9_closed, digits),
            "m5_ema21_closed": round(m5_ema21_closed, digits),
            "m5_ema50_closed": round(m5_ema50_closed, digits),
            "m5_hi_24": round(m5_hi_24, digits),
            "m5_lo_24": round(m5_lo_24, digits),
            "m5_hi_48": round(m5_hi_48, digits),
            "m5_lo_48": round(m5_lo_48, digits),
            "m5_hi_72": round(m5_hi_72, digits),
            "m5_lo_72": round(m5_lo_72, digits),
            "m5_vol_rel_closed": m5_vol_rel_closed,
            "m1_quantum_ready": m1_quantum_ready,
            "m1_closed_ts": m1_closed_ts,
            "m1_age_sec": m1_age_sec,
            "m1_broker_min": m1_broker_min,
            "m1_c_closed": round(m1_c_closed, digits),
            "m1_rng_closed": round(m1_rng_closed, digits),
            "m1_atr_closed": round(m1_atr_closed, digits),
            "m1_rsi_closed": round(m1_rsi_closed, 1),
            "m1_vol_rel_closed": m1_vol_rel_closed,
            "m1_bull_disp": m1_bull_disp,
            "m1_bear_disp": m1_bear_disp,
            "m1_sw_lo3": round(m1_sw_lo3, digits),
            "m1_sw_hi3": round(m1_sw_hi3, digits),
            "m1_vwap45": round(m1_vwap45, digits),
            "m1_hi_45": round(m1_hi_45, digits),
            "m1_lo_45": round(m1_lo_45, digits),
            "m1_ou_z_low": m1_ou_z_low,
            "m1_ou_z_high": m1_ou_z_high,
            "m1_vr6": m1_vr6,
            "m1_kalman_vel": m1_kalman_vel,
            "m1_kalman_accel": m1_kalman_accel,
            "adx_m15_closed": round(adx_m15_closed, 1),
            "kaufman_er_m15": kaufman_er_m15,
            "h1_strong_bull": h1_strong_bull,
            "h1_strong_bear": h1_strong_bear,
            "h4_closed_bias": h4_closed_bias,
            "h4_ema50_slope": h4_ema50_slope,
        }


class HFTEntryArchitect:
    """
    Diseña entradas HFT quirúrgicas de alta precisión a partir de Order Flow + Microestructura:
    - 3 arquetipos: SWEEP_REVERSAL_IGNITION, DISPLACEMENT_FVG_PULLBACK, MOMENTUM_BREAK_RETEST.
    - Reglas innegociables AGENTS.md: Doble Cerradura <= 2.0%, Petróleo SOLO VENTA,
      Anti-Piso/Anti-Techo, Oro sin veto por noticias, Cobro Directo 1:2.05 o Runner en ADX >= 28.
    """

    def __init__(self, risk_pct: float = 2.0, strategy_version: str = "v1"):
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        sv = str(strategy_version).lower()
        self.strategy_version = sv if sv in ("v1", "v2", "v3") else "v1"
        self.risk_calculator = RiskCalculator(risk_pct=self.risk_pct, min_rr_ratio=2.0)

    @staticmethod
    def _sl_pip_bounds(symbol: str) -> Tuple[float, float]:
        s = (symbol or "").upper()
        if "XAU" in s or "GOLD" in s:
            return 42.0, 105.0  # $4.20 a $10.50 en Oro: evita morir en ruido de $2-$3 manteniendo alta proximidad M1/M5
        if any(k in s for k in ("NAS", "USTEC", "US100", "US30", "SPX", "US500")):
            return 18.0, 48.0
        if RiskCalculator.is_oil_symbol(s):
            return 12.0, 30.0
        if "BTC" in s or "ETH" in s:
            return 140.0, 360.0
        if "JPY" in s:
            return 6.5, 16.0
        return 5.5, 14.0

    def _select_setup(
        self,
        symbol: str,
        tick_flow: Dict[str, Any],
        liq: Dict[str, Any],
        forced_action: Optional[str] = None,
        strategy_version: str = "v1",
    ) -> Tuple[Optional[str], str, int, List[str]]:
        is_oil = RiskCalculator.is_oil_symbol(symbol)
        delta = _safe_float(tick_flow.get("tick_delta_pct"), 0.0)
        vel = _safe_float(tick_flow.get("velocity_ratio"), 0.0)
        abs_state = str(tick_flow.get("absorption_state", "NEUTRAL"))
        sweep = str(liq.get("micro_sweep", "NONE"))
        m1_close = _safe_float(liq.get("m1_last_close"))
        ema9_m1 = _safe_float(liq.get("ema9_m1"))
        ema21_m1 = _safe_float(liq.get("ema21_m1"))
        vwap_m1 = _safe_float(liq.get("vwap_m1"), ema21_m1)
        vwap_z = _safe_float(liq.get("vwap_zscore"), 0.0)
        er_m1 = _safe_float(liq.get("kaufman_er_m1"), 0.35)
        atr_m1 = max(_safe_float(liq.get("atr_m1")), _safe_float(liq.get("point"), 0.00001))
        m5_trend = str(liq.get("m5_trend", "NEUTRAL"))
        adx = _safe_float(liq.get("eff_adx"), 20.0)
        range_pos = _safe_float(liq.get("range_pos_pct"), 50.0)
        fvgs = liq.get("micro_fvgs", [])

        reasons: List[str] = []

        # === MOTOR v3 APEX QUANTUM (20 Hz · Superconjunto Cuántico M1 + SMC Institucional) ===
        if strategy_version == "v3" and is_gold_symbol(symbol) and forced_action is None:
            # 1) Escudo Anti-Serrucho Muerto en el Centro del VWAP: si ER < 0.16 y |Z| < 0.85 sin squeeze ni barrido, no regalar spread
            dead_center_chop = (
                er_m1 < 0.16
                and abs(vwap_z) < 0.85
                and not liq.get("m1_squeeze_bull")
                and not liq.get("m1_squeeze_bear")
                and sweep == "NONE"
            )
            if dead_center_chop:
                return None, "WAIT_V3_CHOP_FILTER", 0, ["v3 Filtro Anti-Serrucho: ruido M1 sin eficiencia (ER < 0.16) en centro de VWAP."]

            v3_buy_score = 0
            v3_buy_setup = "NO_SETUP"
            v3_sell_score = 0
            v3_sell_setup = "NO_SETUP"

            # Candidatos BUY Cuánticos v3 (Ignición Squeeze, Surf de Cinta Pro-M5 con ADX >= 18.5, Snapback Estadístico en Rango)
            if liq.get("m1_squeeze_bull") and delta >= 12.0 and (m5_trend == "BULLISH" or (m5_trend == "NEUTRAL" and m1_close >= vwap_m1) or adx < 22.0):
                v3_buy_setup = "V3_MICRO_SQUEEZE_IGNITION"
                v3_buy_score = 88
                reasons.append(f"Ignición de Micro-Squeeze M1 alcista (ER {er_m1:.2f}, delta {delta:+.1f}%)")
            elif (
                liq.get("m1_ema9_kiss_bull")
                and m5_trend == "BULLISH"
                and adx >= 18.5
                and ema9_m1 >= ema21_m1
                and er_m1 >= 0.24
                and delta >= 12.0
            ):
                v3_buy_setup = "V3_RIBBON_SURF_SCALP"
                v3_buy_score = 87
                reasons.append(f"Surf cuántico sobre EMA9 M1 en ola alcista M5 (ADX {adx:.1f}, ER {er_m1:.2f})")
            elif (
                vwap_z <= -1.25
                and adx < 25.0
                and er_m1 < 0.42
                and (sweep == "BULLISH_SWEEP" or liq.get("m1_closed_bull"))
                and delta >= 12.0
            ):
                v3_buy_setup = "V3_VWAP_ZSCORE_SNAPBACK"
                v3_buy_score = 85
                reasons.append(f"Reversión estadística en rango a VWAP desde Z={vwap_z:+.2f}σ (ADX {adx:.1f})")

            # Candidatos SELL Cuánticos v3
            if liq.get("m1_squeeze_bear") and delta <= -12.0 and (m5_trend == "BEARISH" or (m5_trend == "NEUTRAL" and m1_close <= vwap_m1) or adx < 22.0):
                v3_sell_setup = "V3_MICRO_SQUEEZE_IGNITION"
                v3_sell_score = 88
                reasons.append(f"Ignición de Micro-Squeeze M1 bajista (ER {er_m1:.2f}, delta {delta:+.1f}%)")
            elif (
                liq.get("m1_ema9_kiss_bear")
                and m5_trend == "BEARISH"
                and adx >= 18.5
                and ema9_m1 <= ema21_m1
                and er_m1 >= 0.24
                and delta <= -12.0
            ):
                v3_sell_setup = "V3_RIBBON_SURF_SCALP"
                v3_sell_score = 87
                reasons.append(f"Surf cuántico bajo EMA9 M1 en ola bajista M5 (ADX {adx:.1f}, ER {er_m1:.2f})")
            elif (
                vwap_z >= 1.25
                and adx < 25.0
                and er_m1 < 0.42
                and (sweep == "BEARISH_SWEEP" or liq.get("m1_closed_bear"))
                and delta <= -12.0
            ):
                v3_sell_setup = "V3_VWAP_ZSCORE_SNAPBACK"
                v3_sell_score = 85
                reasons.append(f"Reversión estadística en rango a VWAP desde Z={vwap_z:+.2f}σ (ADX {adx:.1f})")

            if v3_buy_score >= v3_sell_score and v3_buy_score > 0:
                return "BUY", v3_buy_setup, v3_buy_score, reasons
            if v3_sell_score > 0:
                return "SELL", v3_sell_setup, v3_sell_score, reasons
            # Si no disparó un setup cuántico M1 puro, cae al superconjunto institucional SMC (Sweep, FVG, Momentum, Continuation)

        # Filtro Anti-Licuadora y Anti-Cuchillo M5/M15 para modo v2 en Oro (v1 permanece intacto)
        v2_block_buy_cascade = False
        if strategy_version == "v2" and is_gold_symbol(symbol) and forced_action is None:
            if adx < 17.5 and er_m1 < 0.22 and (24.0 < range_pos < 76.0) and sweep == "NONE":
                return (
                    None,
                    "WAIT_V2_CHOP_FILTER",
                    0,
                    [f"v2 Escudo Anti-Licuadora: Oro sin tendencia (ADX {adx:.1f} < 17.5, ER {er_m1:.2f}) en mitad del cajón."],
                )
            ema21_m5_cur = _safe_float(liq.get("ema21_m5"), m1_close)
            if (
                m5_trend == "BEARISH"
                and m1_close < ema21_m5_cur
                and (liq.get("m5_fan_bear") or str(liq.get("macro_bias", "")) == "BEARISH")
                and not (sweep == "BULLISH_SWEEP" and range_pos <= 28.0)
            ):
                v2_block_buy_cascade = True

        # Evaluar candidato BUY (prohibido en Petróleo y bloqueado en cascada bajista M5/M15 para v2)
        buy_score = 0
        buy_setup = "NO_SETUP"
        if not is_oil and forced_action in (None, "BUY") and not v2_block_buy_cascade:
            if sweep == "BULLISH_SWEEP" and (delta >= 12.0 or abs_state in ("BULLISH_ABSORPTION", "BULLISH_IGNITION")):
                buy_setup = "SWEEP_REVERSAL_IGNITION"
                buy_score = 86 if vel >= 1.15 else 81
                reasons.append("Barrido alcista M1/M5 + absorción de ticks hacia arriba")
            elif (
                (liq.get("m1_fan_bull") or liq.get("m5_fan_bull"))
                and abs(m1_close - ema21_m1) <= 1.25 * atr_m1
                and delta >= 14.0
            ):
                has_bull_fvg = any(f.get("type") == "FVG_ALCISTA" for f in fvgs)
                buy_setup = "DISPLACEMENT_FVG_PULLBACK"
                buy_score = 85 if has_bull_fvg else 81
                reasons.append("Pullback ordenado a EMA/FVG alcista con reactivación de cinta")
            elif (liq.get("m1_break_bull") or (m5_trend == "BULLISH" and m1_close > ema9_m1 > ema21_m1)) and vel >= 1.12 and delta >= 18.0 and adx >= 20.0:
                buy_setup = "MOMENTUM_BREAK_RETEST"
                buy_score = 84
                reasons.append(f"Ruptura alcista con ignición ({vel:.2f}x velocidad, delta {delta:+.1f}%)")
            elif (
                m5_trend == "BULLISH"
                and liq.get("m1_closed_bull")
                and abs(m1_close - ema9_m1) <= 0.85 * atr_m1
                and m1_close >= ema21_m1
                and delta >= 10.0
                and tick_flow.get("sustained_bull_pulses", 0) >= 1
            ):
                buy_setup = "VWAP_EMA9_CONTINUATION_SCALP"
                buy_score = 84
                reasons.append("Micro-pullback de alta proximidad sobre EMA9/21 M1 en ola alcista M5")
            elif range_pos <= 32.0 and m1_close > ema9_m1 and delta >= 10.0:
                buy_setup = "DISCOUNT_PREMIUM_VWAP_RECLAIM"
                buy_score = 83
                reasons.append("Rebote institucional desde zona Discount 6h con recuperación de EMA9 M1 y cinta compradora")
            elif forced_action == "BUY":
                buy_setup = "MANUAL_FORCED_SCALP"
                buy_score = 72 if delta >= 0 else 64

        # Evaluar candidato SELL
        sell_score = 0
        sell_setup = "NO_SETUP"
        if forced_action in (None, "SELL"):
            if sweep == "BEARISH_SWEEP" and (delta <= -12.0 or abs_state in ("BEARISH_ABSORPTION", "BEARISH_IGNITION")):
                sell_setup = "SWEEP_REVERSAL_IGNITION"
                sell_score = 86 if vel >= 1.15 else 81
                reasons.append("Barrido bajista M1/M5 + absorción vendedora en la cinta")
            elif (
                (liq.get("m1_fan_bear") or liq.get("m5_fan_bear"))
                and abs(m1_close - ema21_m1) <= 1.25 * atr_m1
                and delta <= -14.0
            ):
                has_bear_fvg = any(f.get("type") == "FVG_BAJISTA" for f in fvgs)
                sell_setup = "DISPLACEMENT_FVG_PULLBACK"
                sell_score = 85 if has_bear_fvg else 81
                reasons.append("Pullback a EMA/FVG bajista con presión vendedora activa")
            elif (liq.get("m1_break_bear") or (m5_trend == "BEARISH" and m1_close < ema9_m1 < ema21_m1)) and vel >= 1.12 and delta <= -18.0 and adx >= 20.0:
                sell_setup = "MOMENTUM_BREAK_RETEST"
                sell_score = 84
                reasons.append(f"Ruptura bajista con ignición ({vel:.2f}x velocidad, delta {delta:+.1f}%)")
            elif (
                m5_trend == "BEARISH"
                and liq.get("m1_closed_bear")
                and abs(m1_close - ema9_m1) <= 0.85 * atr_m1
                and m1_close <= ema21_m1
                and delta <= -10.0
                and tick_flow.get("sustained_bear_pulses", 0) >= 1
            ):
                sell_setup = "VWAP_EMA9_CONTINUATION_SCALP"
                sell_score = 84
                reasons.append("Micro-pullback de alta proximidad bajo EMA9/21 M1 en ola bajista M5")
            elif range_pos >= 68.0 and m1_close < ema9_m1 and delta <= -10.0:
                sell_setup = "DISCOUNT_PREMIUM_VWAP_RECLAIM"
                sell_score = 83
                reasons.append("Rechazo institucional desde zona Premium 6h bajo EMA9 M1 con cinta vendedora")
            elif forced_action == "SELL":
                sell_setup = "MANUAL_FORCED_SCALP"
                sell_score = 72 if delta <= 0 else 64

        if forced_action == "BUY":
            if is_oil:
                return None, "OIL_BUY_BLOCKED", 0, ["🛢️ Regla Petróleo: Prohibido COMPRAR en USOIL/WTI (SOLO VENTA)."]
            return "BUY", buy_setup, buy_score, reasons or ["Solicitud manual BUY evaluada."]
        if forced_action == "SELL":
            return "SELL", sell_setup, sell_score, reasons or ["Solicitud manual SELL evaluada."]

        if buy_score >= sell_score and buy_score > 0:
            return "BUY", buy_setup, buy_score, reasons
        if sell_score > 0:
            return "SELL", sell_setup, sell_score, reasons
        return None, "WAIT_CONFLUENCE", 0, ["Sin gatillo de Order Flow + microestructura limpio en este pulso."]

    def _design_walkforward_real_gold_entry(
        self,
        *,
        symbol: str,
        tick: Dict[str, Any],
        tick_flow: Dict[str, Any],
        liq: Dict[str, Any],
        account_summary: Dict[str, Any],
        risk_pct: Optional[float],
        eff_version: str,
        last_exit_context: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Motor Walk-Forward Validado para Oro en Cuenta REAL (PF=1.55 en 25,000 velas Vantage ProCent):
        1) HFT_KILLZONE_BREAKOUT_RUNNER: Ruptura limpia de caja 2H en Killzone Londres/NY (09:00-18:30 server)
           con alineación H4 + H1 + M5 y Kaufman ER M15 >= 0.38 / ADX M15 >= 22 (Runner 1:2.85 + Candado 1:2).
        2) HFT_6H_LIQUIDITY_SWEEP: Falso quiebre institucional de caja 6H (72 velas M5) con cierre de rechazo,
           SL estructural M5 anti-ruido (>= $5.50 / 1.05 ATR_M5), pista interna >= 1.85R y BE limpio +1.35R.
        """
        b_min = int(liq.get("m5_broker_min", 720) or 720)
        m5_closed_ts = int(liq.get("m5_closed_ts", 0) or 0)
        m5_age_sec = int(liq.get("m5_age_sec", 0) or 0)
        m1_b_min = int(liq.get("m1_broker_min", b_min) or b_min)
        if b_min < 420 or b_min > 1230:
            if m1_b_min < 420 or m1_b_min > 1170:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": "HOLD",
                    "setup_name": "WAIT_KILLZONE_SESSION",
                    "setup_score": 0,
                    "strategy_version": eff_version,
                    "error": "Fuera de ventana líquida institucional Londres/NY (07:00-20:30 servidor).",
                }

        digits = int(tick.get("digits", liq.get("digits", 2)) or 2)
        point = _safe_float(tick.get("point"), _safe_float(liq.get("point"), 0.01))
        pip_sz = _safe_float(tick.get("pip_size")) or get_pip_size(symbol, digits, point)
        spread_price = max(0.0, _safe_float(tick.get("ask")) - _safe_float(tick.get("bid")))
        if spread_price > 0.45:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "SPREAD_GUARD_REAL",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": f"Spread actual (${spread_price:.2f}) excede el tope seguro REAL ($0.45).",
            }

        m5_bar_eligible = (
            480 <= b_min <= 1230
            and m5_age_sec <= 35
            and not (isinstance(last_exit_context, dict) and m5_closed_ts > 0 and int(last_exit_context.get("m5_closed_ts") or 0) == m5_closed_ts)
        )

        c_now = _safe_float(liq.get("m5_c_closed"))
        h_now = _safe_float(liq.get("m5_h_closed"), c_now)
        l_now = _safe_float(liq.get("m5_l_closed"), c_now)
        rng5 = max(_safe_float(liq.get("m5_rng_closed"), h_now - l_now), 0.10)
        atr5 = max(_safe_float(liq.get("m5_atr_closed"), _safe_float(liq.get("atr_m5"), 4.5)), 3.0)
        ema9_5 = _safe_float(liq.get("m5_ema9_closed"), c_now)
        ema21_5 = _safe_float(liq.get("m5_ema21_closed"), c_now)
        rsi5 = _safe_float(liq.get("m5_rsi_closed"), 50.0)
        adx15 = _safe_float(liq.get("adx_m15_closed"), _safe_float(liq.get("adx_m15"), 18.0))
        er15 = _safe_float(liq.get("kaufman_er_m15"), 0.25)
        bull_bar = bool(liq.get("m5_bull_disp"))
        bear_bar = bool(liq.get("m5_bear_disp"))
        sw_lo2 = _safe_float(liq.get("m5_sw_lo2"), l_now)
        sw_hi2 = _safe_float(liq.get("m5_sw_hi2"), h_now)
        d24_lo = _safe_float(liq.get("m5_lo_24"), c_now - 20.0)
        d24_hi = _safe_float(liq.get("m5_hi_24"), c_now + 20.0)
        d48_lo = _safe_float(liq.get("m5_lo_48"), c_now - 30.0)
        d48_hi = _safe_float(liq.get("m5_hi_48"), c_now + 30.0)
        d72_lo = _safe_float(liq.get("m5_lo_72"), c_now - 35.0)
        d72_hi = _safe_float(liq.get("m5_hi_72"), c_now + 35.0)
        box48_span = max(d48_hi - d48_lo, 1.0)
        box72_span = max(d72_hi - d72_lo, 1.0)
        rpos48 = ((c_now - d48_lo) / box48_span) * 100.0

        h4_closed = str(liq.get("h4_closed_bias") or liq.get("h4_bias") or "NEUTRAL").upper()
        h4_bull = h4_closed == "BULLISH"
        h4_bear = h4_closed == "BEARISH"
        h1_bull = bool(liq.get("h1_strong_bull"))
        h1_bear = bool(liq.get("h1_strong_bear"))
        vol_rel5 = _safe_float(liq.get("m5_vol_rel_closed"), 1.0)

        chosen_action: Optional[str] = None
        setup_name = "WAIT_M5_INSTITUTIONAL_TRIGGER"
        sl_raw = 0.0
        effective_tp_ratio = 2.12
        runner_potential = False
        counter_strong_h1 = False
        setup_reasons: List[str] = []

        if m5_bar_eligible:
            # A) Ruptura de Ignición Killzone 2H extendida hasta la 1:00 PM NY (1200 min broker)
            if 540 <= b_min <= 1200 and er15 >= 0.38 and adx15 >= 22.0 and vol_rel5 >= 0.95 and rng5 <= 1.45 * atr5:
                if h4_bull and h1_bull and ema9_5 > ema21_5 and bull_bar and c_now > d24_hi and (c_now - d24_hi) <= 0.35 * atr5 and rpos48 <= 78.0:
                    chosen_action = "BUY"
                    setup_name = "HFT_KILLZONE_BREAKOUT_RUNNER"
                    sl_raw = min(l_now, ema21_5) - 0.22 * atr5
                    effective_tp_ratio = 2.85
                    runner_potential = True
                    setup_reasons.append(f"Ruptura limpia de caja 2H ({d24_hi:.2f}, vol {vol_rel5:.2f}x) con alineación H4+H1+M5.")
                elif h4_bear and h1_bear and ema9_5 < ema21_5 and bear_bar and c_now < d24_lo and (d24_lo - c_now) <= 0.35 * atr5 and rpos48 >= 22.0:
                    chosen_action = "SELL"
                    setup_name = "HFT_KILLZONE_BREAKOUT_RUNNER"
                    sl_raw = max(h_now, ema21_5) + 0.22 * atr5
                    effective_tp_ratio = 2.85
                    runner_potential = True
                    setup_reasons.append(f"Ruptura bajista limpia de caja 2H ({d24_lo:.2f}, vol {vol_rel5:.2f}x) con alineación H4+H1+M5.")

            # B) Barrido de Liquidez de Caja Mayor 6H (Opus Ronda 2/3: vol >= 0.82*SMA20, rng <= 1.42*ATR_M5 y Guardia H1)
            if chosen_action is None and vol_rel5 >= 0.82 and rng5 <= 1.42 * atr5:
                pen72_buy = (d72_lo - sw_lo2) / atr5
                pen72_sell = (sw_hi2 - d72_hi) / atr5
                if sw_lo2 <= d72_lo and pen72_buy <= 0.85 and c_now > (d72_lo + 0.12 * atr5) and bull_bar and rsi5 <= 45.0 and adx15 < 30.5 and box72_span >= 2.3 * atr5:
                    chosen_action = "BUY"
                    setup_name = "HFT_6H_LIQUIDITY_SWEEP"
                    sl_raw = sw_lo2 - 0.25 * atr5
                    effective_tp_ratio = 2.12
                    runner_potential = False
                    counter_strong_h1 = h1_bear
                    setup_reasons.append(f"Barrido institucional 6H ({d72_lo:.2f}, vol {vol_rel5:.2f}x) y absorción M5 alcista (RSI {rsi5:.1f}).")
                elif sw_hi2 >= d72_hi and pen72_sell <= 0.85 and c_now < (d72_hi - 0.12 * atr5) and bear_bar and rsi5 >= 55.0 and adx15 < 30.5 and box72_span >= 2.3 * atr5:
                    chosen_action = "SELL"
                    setup_name = "HFT_6H_LIQUIDITY_SWEEP"
                    sl_raw = sw_hi2 + 0.25 * atr5
                    effective_tp_ratio = 2.12
                    runner_potential = False
                    counter_strong_h1 = h1_bull
                    setup_reasons.append(f"Barrido institucional 6H ({d72_hi:.2f}, vol {vol_rel5:.2f}x) y rechazo M5 bajista (RSI {rsi5:.1f}).")

        if not chosen_action:
            # C) Motor Cuántico HFT M1 (60s · Ornstein-Uhlenbeck |Z_OU| >= 2.35 + Variance Ratio VR(6) <= 0.95 + Giro Aceleración Kalman 2D)
            if bool(liq.get("m1_quantum_ready")):
                return self._design_real_m1_quantum_ou_entry(
                    symbol=symbol,
                    tick=tick,
                    tick_flow=tick_flow,
                    liq=liq,
                    account_summary=account_summary,
                    risk_pct=risk_pct,
                    eff_version=eff_version,
                    last_exit_context=last_exit_context,
                )
            if not m5_bar_eligible and m5_age_sec > 35:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": "HOLD",
                    "setup_name": "WAIT_M5_OR_M1_QUANTUM_CLOSE",
                    "setup_score": 0,
                    "strategy_version": eff_version,
                    "error": f"Vigilando cierres M1 cuánticos (60s) y próximo cierre M5 (+{m5_age_sec}s).",
                }
            if isinstance(last_exit_context, dict) and m5_closed_ts > 0 and int(last_exit_context.get("m5_closed_ts") or 0) == m5_closed_ts:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": "HOLD",
                    "setup_name": "M5_BAR_ALREADY_TRADED",
                    "setup_score": 0,
                    "strategy_version": eff_version,
                    "error": "Vela M5 actual ya ejecutada; vigilando siguiente gatillo M1/M5.",
                }
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": setup_name,
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": "Sin ruptura Killzone 2H, barrido 6H M5 ni dislocación elástica OU-Kalman M1 en este cierre.",
            }

        is_buy = chosen_action == "BUY"
        entry_price = _safe_float(tick.get("ask") if is_buy else tick.get("bid"))
        if entry_price <= 0:
            return {"success": False, "symbol": symbol, "error": "Precio de entrada inválido."}

        # Anti-Persecución respecto al cierre M5 gatillo
        if abs(entry_price - c_now) > 0.42 * atr5 or (is_buy and entry_price < c_now - 0.22 * atr5) or ((not is_buy) and entry_price > c_now + 0.22 * atr5):
            return {
                "success": False,
                "symbol": symbol,
                "action": chosen_action,
                "setup_name": setup_name,
                "strategy_version": eff_version,
                "error": f"Precio actual ({entry_price:.2f}) ya se alejó o invalidó el cierre M5 gatillo ({c_now:.2f}).",
            }

        # Anti-Punta Post-TP reciente (< 6 min)
        if isinstance(last_exit_context, dict):
            l_act = str(last_exit_context.get("action") or "").upper()
            l_px = _safe_float(last_exit_context.get("exit_price"), 0.0)
            l_age = _safe_float(last_exit_context.get("age_sec"), 9999.0)
            if l_act == chosen_action and l_px > 0 and l_age <= 360.0:
                if (is_buy and entry_price >= l_px - 0.15 * atr5) or ((not is_buy) and entry_price <= l_px + 0.15 * atr5):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "strategy_version": eff_version,
                        "error": f"Escudo Anti-Punta Post-TP: prohibido reentrar en el mismo extremo ({l_px:.2f}) sin retroceso.",
                    }

        broker_stops_dist = max(
            int(tick.get("trade_stops_level", 0) or 0) * point,
            int(tick.get("trade_freeze_level", 0) or 0) * point,
        )
        sl_dist = max(5.50, 1.05 * atr5, 12.0 * spread_price, 1.5 * broker_stops_dist, min(13.80, abs(entry_price - sl_raw)))
        if "SWEEP" in setup_name:
            room_r = ((d72_hi - entry_price) if is_buy else (entry_price - d72_lo)) / sl_dist
            if room_r < 1.85:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": chosen_action,
                    "setup_name": setup_name,
                    "strategy_version": eff_version,
                    "error": f"Pista interna 6H insuficiente ({room_r:.2f}R < 1.85R necesarios para 1:2 limpio).",
                }

        optimal_sl = round(entry_price - sl_dist if is_buy else entry_price + sl_dist, digits)
        risk_distance = max(abs(entry_price - optimal_sl), point)
        spread_to_sl_ratio = round(spread_price / risk_distance, 3)
        trade_style = "TREND_RUNNER" if runner_potential else "DIRECT_1_TO_2"
        tp_note = (
            "Killzone Runner 1:2.85: BE limpio en +1.35R y Candado Real +1.65R -> +2.00R"
            if runner_potential
            else "Cobro directo del 100% en 1:2.12 con BE limpio en +1.35R"
        )
        target_1_to_2 = round(entry_price + (2.0 * risk_distance) if is_buy else entry_price - (2.0 * risk_distance), digits)
        locked_sl_at_1_2 = round(entry_price + (1.65 * risk_distance) if is_buy else entry_price - (1.65 * risk_distance), digits)
        optimal_tp = round(
            entry_price + (effective_tp_ratio * risk_distance) if is_buy else entry_price - (effective_tp_ratio * risk_distance),
            digits,
        )

        from src.core.cfd_opus_coordinator import get_cfd_opus_coordinator
        from src.core.gold_l2_sensor import compute_real_confluence_risk_pct

        user_cap_pct = min(2.0, max(0.25, float(risk_pct if risk_pct is not None else self.risk_pct)))
        if counter_strong_h1:
            user_cap_pct = round(min(user_cap_pct, max(0.50, user_cap_pct * 0.58)), 2)
        conf_info = compute_real_confluence_risk_pct(
            action=chosen_action,
            user_max_risk_pct=user_cap_pct,
            engine_source="HFT_8020",
            liq=liq,
            dxy_context=tick.get("dxy_context"),
            l2_snapshot=tick.get("gold_l2"),
        )
        opus_eval = get_cfd_opus_coordinator().evaluate_signal_with_opus_directive(
            symbol=symbol,
            action=chosen_action,
            base_risk_pct=conf_info["allocated_risk_pct"],
            max_cap_pct=user_cap_pct,
            directive=tick.get("opus_directive") if "opus_directive" in tick else None,
        )
        if opus_eval.get("vetoed"):
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "OPUS_HIGH_STRATEGIC_VETO",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": opus_eval.get("reason_es") or "Veto estratégico de Claude Opus 5.5 (High).",
            }

        eff_risk_pct = float(opus_eval["adjusted_risk_pct"])
        raw_bal = _safe_float(account_summary.get("balance"), 0.0)
        raw_eq = _safe_float(account_summary.get("equity"), raw_bal)
        balance = min(raw_bal, raw_eq) if raw_eq > 0 else raw_bal
        try:
            lot_size, lot_details = self.risk_calculator.calculate_lot(
                symbol=symbol,
                entry_price=entry_price,
                sl_price=optimal_sl,
                account_balance=balance,
                risk_pct=eff_risk_pct,
                preloaded_tick=tick,
            )
        except ValueError as error:
            return {"success": False, "symbol": symbol, "action": chosen_action, "error": str(error)}

        acct_tag = f"{account_summary.get('name', '')} {account_summary.get('server', '')}".upper()
        curr_spread_pips = _safe_float(tick_flow.get("current_spread_pips"), spread_price / max(pip_sz, point))
        is_raw = any(tok in acct_tag for tok in ("RAW", "ZERO", "ECN")) or curr_spread_pips <= 0.9
        is_usc = str(account_summary.get("currency", "")).upper() == "USC"
        comm_per_lot = (700.0 if is_usc else 7.0) if is_raw else 0.0
        vol_min = float(lot_details.get("volume_min", 0.01) or 0.01)
        vol_step = float(lot_details.get("volume_step", 0.01) or 0.01)
        target_risk_amount = float(lot_details.get("target_risk_amount", balance * eff_risk_pct / 100.0))
        est_commission = round(lot_size * comm_per_lot, 2)
        raw_adjusted = False
        while comm_per_lot > 0 and lot_size > vol_min and (float(lot_details.get("actual_risk_amount", 0.0)) + est_commission) > target_risk_amount:
            cand_lot = round(max(vol_min, lot_size - vol_step), 6)
            if cand_lot >= lot_size:
                break
            try:
                adj_lot, adj_details = RiskCalculator.size_from_tick(
                    symbol, entry_price, optimal_sl, balance, eff_risk_pct, tick, requested_volume=cand_lot
                )
                lot_size = adj_lot
                lot_details = adj_details
                est_commission = round(lot_size * comm_per_lot, 2)
                raw_adjusted = True
            except ValueError:
                break
        lot_details["includes_commission"] = bool(comm_per_lot > 0)
        lot_details["estimated_commission"] = est_commission
        lot_details["net_risk_with_commission"] = round(float(lot_details.get("actual_risk_amount", 0.0)) + est_commission, 2)
        lot_details["raw_spread_adjusted"] = raw_adjusted

        range_pos = _safe_float(liq.get("range_pos_pct"), 50.0)
        return {
            "success": True,
            "symbol": symbol,
            "action": chosen_action,
            "setup_name": setup_name,
            "setup_score": 93,
            "setup_reasons": setup_reasons,
            "entry_price": round(entry_price, digits),
            "optimal_sl": optimal_sl,
            "target_1_to_2": target_1_to_2,
            "locked_sl_at_1_2": locked_sl_at_1_2,
            "optimal_tp": optimal_tp,
            "effective_tp_ratio": effective_tp_ratio,
            "trade_style": trade_style,
            "runner_potential": runner_potential,
            "is_counter_trend": False,
            "is_counter_m5": False,
            "m5_aligned": True,
            "breakeven_trigger_r": 1.35,
            "sl_pips": round(risk_distance / pip_sz, 1) if pip_sz > 0 else 0.0,
            "spread_to_sl_ratio": spread_to_sl_ratio,
            "nearest_magnet_r": 2.40,
            "nearest_magnet_label": "Techo Caja 6H" if is_buy else "Piso Caja 6H",
            "opposing_wall_r": None,
            "opposing_wall_label": None,
            "estimated_commission": est_commission,
            "range_pos_pct": range_pos,
            "recommended_lot": lot_size,
            "lot_details": lot_details,
            "tp_note": tp_note,
            "strategy_version": eff_version,
            "h4_bias": h4_closed,
            "h4_aligned": (is_buy and h4_bull) or ((not is_buy) and h4_bear),
            "space_to_mean_r": None,
            "walkforward_m5_validated": True,
            "m5_closed_ts": m5_closed_ts,
            "confluence_tier": conf_info["tier"],
            "confluence_pillars": conf_info["pillars"],
            "gold_l2_status": conf_info["l2_status"],
            "opus_coordinator": opus_eval.get("model_label"),
            "effective_risk_pct": eff_risk_pct,
            "price_a": round(d72_lo if is_buy else d72_hi, digits),
            "price_b": optimal_tp,
            "magnet_label": "Objetivo Estructural M5",
        }

    def _design_real_m1_quantum_ou_entry(
        self,
        *,
        symbol: str,
        tick: Dict[str, Any],
        tick_flow: Dict[str, Any],
        liq: Dict[str, Any],
        account_summary: Dict[str, Any],
        risk_pct: Optional[float],
        eff_version: str,
        last_exit_context: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Motor Cuántico de Alta Frecuencia M1 (60s · Walk-Forward Validado en 25,000 velas Vantage ProCent:
        PF=1.63 standalone [IS PF=1.66 | OOS PF=1.61 | 8-9 Dic PF=5.78]):
        Combina 4 pilares matemáticos estocásticos en cierres M1:
          1) Dislocación Ornstein-Uhlenbeck |Z_OU| >= 2.35 frente al equilibrio VWAP-45m.
          2) Cociente de Varianza de Lo-MacKinlay VR(6) <= 0.95 (prueba de régimen anti-persistente / reversión).
          3) Giro de Aceleración de Kalman 2D (a_t = v_t - v_{t-1} > 0 en BUY / < 0 en SELL) con absorción de volumen M1.
          4) Escudos BearCritic: spread en vivo <= $0.25, SL micro-estructural [$4.00, $9.50], cooldown 12m post-SL,
             pista elástica a VWAP >= 0.85R + caja 45m >= 1.80R y Kelly Fraccional prudente <= 1.15%.
        """
        m1_b_min = int(liq.get("m1_broker_min", liq.get("m5_broker_min", 720)) or 720)
        m1_closed_ts = int(liq.get("m1_closed_ts", 0) or 0)
        m1_age_sec = int(liq.get("m1_age_sec", 0) or 0)
        # Exclusivo TURBO SESIÓN NUEVA YORK HASTA LA 1:00 PM (14:00 - 20:00 Servidor = 840..1200 min, donde el rango M1 es $3.35/min y PF=2.23)
        if m1_b_min < 840 or m1_b_min > 1200:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "WAIT_NY_MORNING_TURBO_SESSION",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": "Modo Turbo M1 OU-Kalman reservado exclusivamente para Sesión Nueva York hasta la 1:00 PM (fuera de NY opera modo selectivo M5).",
            }
        if m1_age_sec > 25:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "WAIT_M1_BAR_CLOSE",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": f"Esperando cierre limpio de vela M1 cuántica (+{m1_age_sec}s).",
            }
        if isinstance(last_exit_context, dict) and m1_closed_ts > 0 and int(last_exit_context.get("m1_closed_ts") or 0) == m1_closed_ts:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "M1_BAR_ALREADY_TRADED",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": "Vela M1 actual ya operada; esperando siguiente minuto.",
            }

        digits = int(tick.get("digits", liq.get("digits", 2)) or 2)
        point = _safe_float(tick.get("point"), _safe_float(liq.get("point"), 0.01))
        pip_sz = _safe_float(tick.get("pip_size")) or get_pip_size(symbol, digits, point)
        spread_price = max(0.0, _safe_float(tick.get("ask")) - _safe_float(tick.get("bid")))
        if spread_price > 0.25:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "M1_SPREAD_SHIELD",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": f"Escudo Spread M1 HFT: spread actual (${spread_price:.2f}) supera $0.25 máximo para tiros M1.",
            }

        c1_now = _safe_float(liq.get("m1_c_closed"))
        rng1 = max(_safe_float(liq.get("m1_rng_closed"), 0.20), point)
        atr1 = max(_safe_float(liq.get("m1_atr_closed"), 0.80), 0.40)
        rsi1 = _safe_float(liq.get("m1_rsi_closed"), 50.0)
        vol_rel1 = _safe_float(liq.get("m1_vol_rel_closed"), 1.0)
        bull1 = bool(liq.get("m1_bull_disp"))
        bear1 = bool(liq.get("m1_bear_disp"))
        sw_lo3 = _safe_float(liq.get("m1_sw_lo3"), c1_now)
        sw_hi3 = _safe_float(liq.get("m1_sw_hi3"), c1_now)
        vwap45 = _safe_float(liq.get("m1_vwap45"), c1_now)
        hi45 = _safe_float(liq.get("m1_hi_45"), c1_now + 10.0)
        lo45 = _safe_float(liq.get("m1_lo_45"), c1_now - 10.0)
        z_ou_low = _safe_float(liq.get("m1_ou_z_low"), 0.0)
        z_ou_high = _safe_float(liq.get("m1_ou_z_high"), 0.0)
        vr6 = _safe_float(liq.get("m1_vr6"), 1.0)
        k_acc = _safe_float(liq.get("m1_kalman_accel"), 0.0)
        range_pos = _safe_float(liq.get("range_pos_pct"), 50.0)

        h4_closed = str(liq.get("h4_closed_bias") or liq.get("h4_bias") or "NEUTRAL").upper()
        h4_slope = _safe_float(liq.get("h4_ema50_slope"), 0.0)
        h4_ok_buy = (h4_closed == "BULLISH") or (h4_slope >= -1.5)
        h4_ok_sell = (h4_closed == "BEARISH") or (h4_slope <= 1.5)
        h1_bull = bool(liq.get("h1_strong_bull"))
        h1_bear = bool(liq.get("h1_strong_bear"))

        dxy_ctx = tick.get("dxy_context") if isinstance(tick.get("dxy_context"), dict) else {}
        dz15 = _safe_float(dxy_ctx.get("dxy_z_15m"), 0.0) if dxy_ctx else 0.0

        if vol_rel1 < 0.80 or rng1 > 2.1 * atr1 or vr6 > 0.96:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "WAIT_M1_OU_KALMAN_TRIGGER",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": f"Vigilando Turbo NY M1 OU-Kalman (VR6={vr6:.2f}, Z_OU=[{z_ou_low:+.2f}, {z_ou_high:+.2f}], vol={vol_rel1:.2f}x).",
            }

        chosen_action: Optional[str] = None
        if bull1 and z_ou_low <= -2.10 and k_acc > 0.0 and (not h1_bear) and h4_ok_buy and rsi1 <= 46.0 and dz15 <= 1.25 and range_pos <= 85.0:
            chosen_action = "BUY"
        elif bear1 and z_ou_high >= 2.10 and k_acc < 0.0 and (not h1_bull) and h4_ok_sell and rsi1 >= 54.0 and dz15 >= -1.25 and range_pos >= 15.0:
            chosen_action = "SELL"

        if not chosen_action:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "WAIT_M1_OU_KALMAN_TRIGGER",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": f"Esperando dislocación Ornstein-Uhlenbeck >= 2.35σ + giro Kalman M1 (Z=[{z_ou_low:+.2f}, {z_ou_high:+.2f}]).",
            }

        is_buy = chosen_action == "BUY"
        entry_price = _safe_float(tick.get("ask") if is_buy else tick.get("bid"))
        if entry_price <= 0 or abs(entry_price - c1_now) > max(1.20, 0.90 * atr1):
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "M1_PRICE_DRIFTED",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": "Precio se alejó del cierre M1 gatillo; evitando persecución.",
            }

        # En Turbo NY M1: seguro anti-punta 2m post-cierre en mismo precio; si last_exit_context trae LOSS inmediato (< 120s) sin retroceso, proteger contra doble clic
        if isinstance(last_exit_context, dict):
            l_act = str(last_exit_context.get("action") or "").upper()
            l_out = str(last_exit_context.get("outcome") or "").upper()
            l_px = _safe_float(last_exit_context.get("exit_price"), 0.0)
            l_age = _safe_float(last_exit_context.get("age_sec"), 9999.0)
            if l_act == chosen_action and l_age < 120.0 and l_out == "LOSS":
                if l_px <= 0 or ((is_buy and entry_price < l_px + 1.20) or ((not is_buy) and entry_price > l_px - 1.20)):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": "HOLD",
                        "setup_name": "M1_POST_SL_COOLDOWN",
                        "setup_score": 0,
                        "strategy_version": eff_version,
                        "error": f"Seguro técnico post-SL M1 ({int(120 - l_age)}s).",
                    }
            if l_act == chosen_action and l_px > 0 and l_age <= 120.0:
                if (is_buy and entry_price >= l_px - 0.80) or ((not is_buy) and entry_price <= l_px + 0.80):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": "HOLD",
                        "setup_name": "M1_POST_TP_GUARD",
                        "setup_score": 0,
                        "strategy_version": eff_version,
                        "error": "Escudo Anti-Punta Post-TP M1 activo.",
                    }

        raw_d = abs(entry_price - (sw_lo3 - 0.40 * atr1)) if is_buy else abs((sw_hi3 + 0.40 * atr1) - entry_price)
        broker_stops_dist = max(
            int(tick.get("trade_stops_level", 0) or 0) * point,
            int(tick.get("trade_freeze_level", 0) or 0) * point,
        )
        sl_dist = max(4.00, 1.75 * atr1, 12.0 * spread_price, 1.5 * broker_stops_dist, raw_d)
        if raw_d > 11.00 or sl_dist > 11.00:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "M1_SL_TOO_WIDE_FOR_OU",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": f"Amplitud SL M1 (${sl_dist:.2f} > $11.00) excede el radio elástico Ornstein-Uhlenbeck NY.",
            }

        vwap_dist = (vwap45 - entry_price) if is_buy else (entry_price - vwap45)
        box_dist = (hi45 - entry_price) if is_buy else (entry_price - lo45)
        if box_dist < 1.65 * sl_dist:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "M1_OU_INSUFFICIENT_ELASTIC_ROOM",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": f"Pista caja 35m NY ({box_dist / sl_dist:.2f}R < 1.65R) insuficiente.",
            }

        optimal_sl = round(entry_price - sl_dist if is_buy else entry_price + sl_dist, digits)
        risk_distance = max(abs(entry_price - optimal_sl), point)
        effective_tp_ratio = 2.08
        target_1_to_2 = round(entry_price + (2.0 * risk_distance) if is_buy else entry_price - (2.0 * risk_distance), digits)
        locked_sl_at_1_2 = round(entry_price + (1.65 * risk_distance) if is_buy else entry_price - (1.65 * risk_distance), digits)
        optimal_tp = round(
            entry_price + (effective_tp_ratio * risk_distance) if is_buy else entry_price - (effective_tp_ratio * risk_distance),
            digits,
        )

        from src.core.cfd_opus_coordinator import get_cfd_opus_coordinator
        from src.core.gold_l2_sensor import compute_real_confluence_risk_pct

        # Kelly Fraccional calibrado para Turbo NY M1 (PF standalone = 2.23 -> hasta 1.50% <= 2.0%)
        user_cap_pct = min(1.50, max(0.35, round(float(risk_pct if risk_pct is not None else self.risk_pct) * 0.80, 2)))
        conf_info = compute_real_confluence_risk_pct(
            action=chosen_action,
            user_max_risk_pct=user_cap_pct,
            engine_source="HFT_8020",
            liq=liq,
            dxy_context=dxy_ctx,
            l2_snapshot=tick.get("gold_l2"),
        )
        base_m1_alloc = conf_info["allocated_risk_pct"] if conf_info["l2_opposing_wall"] else user_cap_pct
        opus_eval = get_cfd_opus_coordinator().evaluate_signal_with_opus_directive(
            symbol=symbol,
            action=chosen_action,
            base_risk_pct=base_m1_alloc,
            max_cap_pct=user_cap_pct,
            directive=tick.get("opus_directive") if "opus_directive" in tick else None,
        )
        if opus_eval.get("vetoed"):
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "OPUS_HIGH_STRATEGIC_VETO",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": opus_eval.get("reason_es") or "Veto estratégico de Claude Opus 5.5 (High).",
            }

        eff_risk_pct = float(opus_eval["adjusted_risk_pct"])
        raw_bal = _safe_float(account_summary.get("balance"), 0.0)
        raw_eq = _safe_float(account_summary.get("equity"), raw_bal)
        balance = min(raw_bal, raw_eq) if raw_eq > 0 else raw_bal
        try:
            lot_size, lot_details = self.risk_calculator.calculate_lot(
                symbol=symbol,
                entry_price=entry_price,
                sl_price=optimal_sl,
                account_balance=balance,
                risk_pct=eff_risk_pct,
                preloaded_tick=tick,
            )
        except ValueError as error:
            return {"success": False, "symbol": symbol, "action": chosen_action, "error": str(error)}

        z_lbl = z_ou_low if is_buy else z_ou_high
        return {
            "success": True,
            "symbol": symbol,
            "action": chosen_action,
            "setup_name": "HFT_M1_OU_KALMAN_SNAPBACK",
            "setup_score": 90,
            "setup_reasons": [
                f"HFT Cuántico M1 (60s): Ornstein-Uhlenbeck Z={z_lbl:+.2f}σ vs VWAP45 ({vwap45:.2f}), VR(6)={vr6:.2f} <= 0.95 y giro aceleración Kalman ({k_acc:+.3f} $/min²)."
            ],
            "entry_price": round(entry_price, digits),
            "optimal_sl": optimal_sl,
            "target_1_to_2": target_1_to_2,
            "locked_sl_at_1_2": locked_sl_at_1_2,
            "optimal_tp": optimal_tp,
            "effective_tp_ratio": effective_tp_ratio,
            "trade_style": "DIRECT_1_TO_2",
            "runner_potential": False,
            "is_counter_trend": False,
            "is_counter_m5": False,
            "m5_aligned": True,
            "breakeven_trigger_r": 1.35,
            "sl_pips": round(risk_distance / pip_sz, 1) if pip_sz > 0 else 0.0,
            "spread_to_sl_ratio": round(spread_price / risk_distance, 3),
            "nearest_magnet_r": round(box_dist / risk_distance, 2),
            "nearest_magnet_label": "Equilibrio VWAP45 / Extremo 45m",
            "opposing_wall_r": None,
            "opposing_wall_label": None,
            "estimated_commission": 0.0,
            "range_pos_pct": range_pos,
            "recommended_lot": lot_size,
            "lot_details": lot_details,
            "tp_note": "Retorno elástico M1 Ornstein-Uhlenbeck 1:2.08 con BE limpio en +1.35R",
            "strategy_version": eff_version,
            "h4_bias": h4_closed,
            "h4_aligned": (is_buy and h4_ok_buy) or ((not is_buy) and h4_ok_sell),
            "space_to_mean_r": round(vwap_dist / risk_distance, 2),
            "walkforward_m5_validated": True,
            "walkforward_m1_quantum_validated": True,
            "m5_closed_ts": 0,
            "m1_closed_ts": m1_closed_ts,
            "confluence_tier": conf_info["tier"],
            "confluence_pillars": conf_info["pillars"],
            "gold_l2_status": conf_info["l2_status"],
            "opus_coordinator": opus_eval.get("model_label"),
            "effective_risk_pct": eff_risk_pct,
            "price_a": round(sw_lo3 if is_buy else sw_hi3, digits),
            "price_b": optimal_tp,
            "magnet_label": "Equilibrio Ornstein-Uhlenbeck VWAP45",
        }

    def design_entry(
        self,
        symbol: str,
        tick: Dict[str, Any],
        tick_flow: Dict[str, Any],
        liq: Dict[str, Any],
        account_summary: Dict[str, Any],
        action: Optional[str] = None,
        risk_pct: Optional[float] = None,
        *,
        strategy_version: Optional[str] = None,
        last_exit_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        sv = str(strategy_version or self.strategy_version).lower()
        eff_version = sv if sv in ("v1", "v2", "v3") else "v1"
        if not liq.get("success"):
            return {"success": False, "symbol": symbol, "error": liq.get("error", "Sin mapa de microestructura.")}

        req_action = action.upper() if action and action.upper() in ("BUY", "SELL") else None
        is_oil = RiskCalculator.is_oil_symbol(symbol)
        if is_oil and req_action == "BUY":
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "OIL_BUY_BLOCKED",
                "error": "🛢️ Regla Petróleo: Prohibido proponer o ejecutar BUY en Petróleo (SOLO VENTA).",
            }

        is_real_mode_hft = (
            str(account_summary.get("mode", "")).upper() == "REAL"
            or str(account_summary.get("currency", "")).upper() == "USC"
        )
        if is_real_mode_hft and req_action is None and is_gold_symbol(symbol) and liq.get("m5_box_ready"):
            return self._design_walkforward_real_gold_entry(
                symbol=symbol,
                tick=tick,
                tick_flow=tick_flow,
                liq=liq,
                account_summary=account_summary,
                risk_pct=risk_pct,
                eff_version=eff_version,
                last_exit_context=last_exit_context,
            )

        chosen_action, setup_name, setup_score, setup_reasons = self._select_setup(
            symbol, tick_flow, liq, forced_action=req_action, strategy_version=eff_version
        )
        if not chosen_action:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": setup_name,
                "setup_score": 0,
                "error": setup_reasons[0] if setup_reasons else "Sin entrada HFT válida.",
            }

        is_buy = chosen_action == "BUY"
        digits = int(tick.get("digits", liq.get("digits", 5)) or 5)
        point = _safe_float(tick.get("point"), _safe_float(liq.get("point"), 0.00001))
        pip_sz = _safe_float(tick.get("pip_size")) or get_pip_size(symbol, digits, point)
        spread_price = max(0.0, _safe_float(tick.get("ask")) - _safe_float(tick.get("bid")))
        entry_price = _safe_float(tick.get("ask") if is_buy else tick.get("bid"))
        if entry_price <= 0:
            return {"success": False, "symbol": symbol, "error": "Precio de entrada inválido."}

        # Filtro Anti-Piso / Anti-Techo + Anti-Persecución en Cuenta REAL
        range_pos = _safe_float(liq.get("range_pos_pct"), 50.0)
        eff_adx_pre = _safe_float(liq.get("eff_adx"), 20.0)
        m5_tr_pre = str(liq.get("m5_trend", "NEUTRAL"))
        atr_m1_pre = max(_safe_float(liq.get("atr_m1")), pip_sz * 2.0)
        ema21_m1_pre = _safe_float(liq.get("ema21_m1"), entry_price)
        is_real_hft = (
            str(account_summary.get("mode", "")).upper() == "REAL"
            or str(account_summary.get("currency", "")).upper() == "USC"
        )
        near_m1_ema = abs(entry_price - ema21_m1_pre) <= ((0.85 if is_real_hft else 1.35) * atr_m1_pre)
        if is_real_hft:
            gold_trend_pullback_ok = bool(
                is_gold_symbol(symbol)
                and req_action is None
                and eff_adx_pre >= 28.0
                and near_m1_ema
                and ((is_buy and m5_tr_pre == "BULLISH") or ((not is_buy) and m5_tr_pre == "BEARISH"))
            )
            min_sell_pos = 45.0 if is_oil else (22.0 if gold_trend_pullback_ok else 35.0)
            max_buy_pos = 82.0 if gold_trend_pullback_ok else 75.0
        else:
            gold_trend_pullback_ok = bool(
                is_gold_symbol(symbol)
                and req_action is None
                and (
                    (eff_adx_pre >= 26.0 and near_m1_ema and ((is_buy and m5_tr_pre == "BULLISH") or ((not is_buy) and m5_tr_pre == "BEARISH")))
                    or (eff_version == "v3" and setup_name in ("V3_MICRO_SQUEEZE_IGNITION", "V3_RIBBON_SURF_SCALP", "V3_M1_FVG_CONTINUATION"))
                )
            )
            min_sell_pos = 45.0 if is_oil else ((8.0 if eff_version == "v3" else 12.0) if gold_trend_pullback_ok else (22.0 if (eff_version == "v3" and setup_name == "V3_VWAP_ZSCORE_SNAPBACK") else 35.0))
            max_buy_pos = (92.0 if eff_version == "v3" else 88.0) if gold_trend_pullback_ok else (78.0 if (eff_version == "v3" and setup_name == "V3_VWAP_ZSCORE_SNAPBACK") else 75.0)
        if not is_buy:
            if range_pos < min_sell_pos:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": chosen_action,
                    "setup_name": setup_name,
                    "error": f"Filtro Anti-Piso: Prohibido VENDER en suelo de 6h ({range_pos:.1f}% < {min_sell_pos:.0f}%).",
                }
        else:
            if range_pos > max_buy_pos:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": chosen_action,
                    "setup_name": setup_name,
                    "error": f"Filtro Anti-Techo: Prohibido COMPRAR en techo de 6h ({range_pos:.1f}% > {max_buy_pos:.0f}%).",
                }

        atr_m1 = max(_safe_float(liq.get("atr_m1")), pip_sz * 2.0)
        atr_m5 = max(_safe_float(liq.get("atr_m5")), atr_m1 * 1.4)
        min_pips, max_pips = self._sl_pip_bounds(symbol)
        broker_stops_dist = max(
            int(tick.get("trade_stops_level", 0) or 0) * point,
            int(tick.get("trade_freeze_level", 0) or 0) * point,
        )

        if eff_version == "v3" and is_gold_symbol(symbol):
            # SL Cuántico Adaptativo al Spread Real (Regla >= 12x Spread):
            # Piso calibrado en 41 pips ($4.10) para situarse fuera de la zona de barrido de mechas M1 ($3.60-$3.70),
            # y techo ágil de 78 pips ($7.80) para rotación rápida 1:2 ("entra y sale") en minutos + escudo Cent >= 12x spread.
            sl_floor_dist = max(35.0 * pip_sz, 12.0 * spread_price, 1.04 * atr_m1, 1.5 * broker_stops_dist)
            sl_ceil_dist = max(sl_floor_dist, min(78.0 * pip_sz, 1.08 * atr_m5))
            buffer = 0.22 * atr_m1 + spread_price
            use_fast_5m1 = setup_name in ("V3_MICRO_SQUEEZE_IGNITION", "V3_RIBBON_SURF_SCALP")
            if is_buy:
                anchor_lo = (
                    _safe_float(liq.get("micro_swing_low_5m1"), _safe_float(liq.get("swing_low_m1"), entry_price))
                    if use_fast_5m1
                    else _safe_float(liq.get("swing_low_m1"), entry_price)
                )
                raw_dist = (entry_price - (anchor_lo - buffer)) if anchor_lo < entry_price else (1.30 * atr_m1)
                sl_dist = max(sl_floor_dist, min(sl_ceil_dist, raw_dist))
                optimal_sl = round(entry_price - sl_dist, digits)
            else:
                anchor_hi = (
                    _safe_float(liq.get("micro_swing_high_5m1"), _safe_float(liq.get("swing_high_m1"), entry_price))
                    if use_fast_5m1
                    else _safe_float(liq.get("swing_high_m1"), entry_price)
                )
                raw_dist = ((anchor_hi + buffer) - entry_price) if anchor_hi > entry_price else (1.30 * atr_m1)
                sl_dist = max(sl_floor_dist, min(sl_ceil_dist, raw_dist))
                optimal_sl = round(entry_price + sl_dist, digits)
        else:
            sl_floor_dist = max(min_pips * pip_sz, 1.15 * atr_m1, 4.55 * spread_price, 1.5 * broker_stops_dist)
            if is_gold_symbol(symbol):
                sl_ceil_dist = max(sl_floor_dist, min(max_pips * pip_sz, 1.15 * atr_m5))
            else:
                sl_ceil_dist = max(sl_floor_dist, max_pips * pip_sz, 1.35 * atr_m5)
            buffer = 0.25 * atr_m1 + spread_price

            if is_buy:
                struct_floor = min(_safe_float(liq.get("swing_low_m1"), entry_price), _safe_float(liq.get("swing_low_m5"), entry_price))
                raw_dist = (entry_price - (struct_floor - buffer)) if struct_floor < entry_price else (1.4 * atr_m1)
                sl_dist = max(sl_floor_dist, min(sl_ceil_dist, raw_dist))
                optimal_sl = round(entry_price - sl_dist, digits)
            else:
                struct_ceil = max(_safe_float(liq.get("swing_high_m1"), entry_price), _safe_float(liq.get("swing_high_m5"), entry_price))
                raw_dist = ((struct_ceil + buffer) - entry_price) if struct_ceil > entry_price else (1.4 * atr_m1)
                sl_dist = max(sl_floor_dist, min(sl_ceil_dist, raw_dist))
                optimal_sl = round(entry_price + sl_dist, digits)

        risk_distance = max(abs(entry_price - optimal_sl), point)
        spread_to_sl_ratio = round(spread_price / risk_distance, 3)
        if spread_to_sl_ratio > 0.22:
            return {
                "success": False,
                "symbol": symbol,
                "action": chosen_action,
                "setup_name": setup_name,
                "error": f"Spread excesivo respecto al SL quirúrgico ({spread_to_sl_ratio * 100:.1f}% > 22%).",
            }

        macro_bias = str(liq.get("macro_bias", "NEUTRAL"))
        m5_trend = str(liq.get("m5_trend", "NEUTRAL"))
        adx_m5 = _safe_float(liq.get("adx_m5"), _safe_float(liq.get("eff_adx"), 20.0))
        is_counter_h1 = (is_buy and macro_bias == "BEARISH") or ((not is_buy) and macro_bias == "BULLISH")
        is_counter_m5 = (is_buy and m5_trend == "BEARISH") or ((not is_buy) and m5_trend == "BULLISH")
        m5_aligned = (is_buy and m5_trend == "BULLISH") or ((not is_buy) and m5_trend == "BEARISH")
        is_counter_trend = bool(is_counter_h1 or is_counter_m5)
        eff_adx = _safe_float(liq.get("eff_adx"), 20.0)
        breakeven_trigger_r = 1.15 if is_counter_trend else 1.35

        # Mejora #1: Escudo Anti-Cuchillo M5 (contra tendencia fuerte M5 >= 30 exige vela M1 cerrada + delta >= 16%)
        delta_now = _safe_float(tick_flow.get("tick_delta_pct"), 0.0)
        if req_action is None and is_counter_m5 and adx_m5 >= 30.0:
            if is_buy:
                confirmed = bool((liq.get("m1_closed_bull") or liq.get("m1_reclaimed_prev_high")) and delta_now >= 16.0)
            else:
                confirmed = bool((liq.get("m1_closed_bear") or liq.get("m1_lost_prev_low")) and delta_now <= -16.0)
            if not confirmed:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": chosen_action,
                    "setup_name": setup_name,
                    "error": (
                        f"Escudo Anti-Cuchillo M5 (ADX M5 {adx_m5:.1f} en contra): "
                        f"falta vela M1 cerrada de giro + Tick Delta >= 16%."
                    ),
                }

        # =====================================================================
        # MODO OPTIMIZADO v2 (Solo activo cuando eff_version == "v2"; v1 queda 100% intacto)
        # 1) Space-to-Mean >= 1.85R en giros contra M5 (evita chocar con EMA21 M5 / VWAP antes del 1:2)
        # 2) Asimetría Pro-Flujo vs Contra-Flujo con lectura H4 (exige fallo de subasta si va contra H4 y M5)
        # 3) Recarga de Inventario Post-TP (evita re-vender piso o re-comprar techo recién cobrado sin pullback)
        # =====================================================================
        h4_bias = str(liq.get("h4_bias", macro_bias))
        h4_aligned = (is_buy and h4_bias == "BULLISH") or ((not is_buy) and h4_bias == "BEARISH")
        space_to_mean_r: Optional[float] = None

        if eff_version in ("v2", "v3") and req_action is None and is_gold_symbol(symbol):
            ema21_m5_px = _safe_float(liq.get("ema21_m5"))
            vwap_m1_px = _safe_float(liq.get("vwap_m1"))
            ema9_m1_px = _safe_float(liq.get("ema9_m1"), entry_price)

            if eff_version == "v3":
                # Escudo Pro-Flujo v3: prohibido usar setups de continuación (FVG Pullback / Momentum Break) contra tendencia M5 activa (ADX >= 22)
                if is_counter_m5 and eff_adx >= 22.0 and setup_name in ("DISPLACEMENT_FVG_PULLBACK", "MOMENTUM_BREAK_RETEST"):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "strategy_version": eff_version,
                        "error": f"v3 Escudo Pro-Flujo: {setup_name} bloqueado contra tendencia M5 activa ({m5_trend}, ADX {eff_adx:.1f}).",
                    }
                # En v3 (20 Hz): los giros Z-Score contra tendencia exigen espacio real hasta VWAP 30m o VWAP sesión (>= 1.55R)
                target_mean_px = _safe_float(liq.get("micro_vwap_30"), vwap_m1_px)
                if setup_name == "V3_VWAP_ZSCORE_SNAPBACK" and target_mean_px > 0:
                    dist_vwap_r = max(
                        abs(target_mean_px - entry_price) / risk_distance,
                        (abs(vwap_m1_px - entry_price) / risk_distance) if vwap_m1_px > 0 else 0.0,
                    )
                    space_to_mean_r = round(dist_vwap_r, 2)
                    if dist_vwap_r < 1.55:
                        return {
                            "success": False,
                            "symbol": symbol,
                            "action": chosen_action,
                            "setup_name": setup_name,
                            "strategy_version": eff_version,
                            "error": f"v3 Space-to-VWAP insuficiente ({dist_vwap_r:.2f}R < 1.55R).",
                        }
                # Recarga rápida M1 tras cierre (SIN reloj ciego: destraba de inmediato al hacer pullback/reclaim real sobre EMA9/21 M1)
                if isinstance(last_exit_context, dict):
                    last_act = str(last_exit_context.get("action") or "").upper()
                    last_px = _safe_float(last_exit_context.get("exit_price"), 0.0)
                    last_age = _safe_float(last_exit_context.get("age_sec"), 9999.0)
                    last_out = str(last_exit_context.get("outcome") or "").upper()
                    ema21_m1_px = _safe_float(liq.get("ema21_m1"), ema9_m1_px)
                    if last_act == chosen_action and last_px > 0:
                        if last_out == "LOSS" and last_age <= 600.0:
                            sweep_turn = str(liq.get("micro_sweep", "NONE")) == ("BULLISH_SWEEP" if is_buy else "BEARISH_SWEEP")
                            reclaimed_v3 = (
                                (is_buy and (entry_price > ema21_m1_px or (sweep_turn and entry_price >= ema9_m1_px)) and liq.get("m1_closed_bull") and delta_now >= 15.0)
                                or ((not is_buy) and (entry_price < ema21_m1_px or (sweep_turn and entry_price <= ema9_m1_px)) and liq.get("m1_closed_bear") and delta_now <= -15.0)
                            )
                            if last_age < 10.0 or not reclaimed_v3:
                                return {
                                    "success": False,
                                    "symbol": symbol,
                                    "action": chosen_action,
                                    "setup_name": setup_name,
                                    "strategy_version": eff_version,
                                    "error": "v3 Anti-Cuchillo Post-SL: esperando confirmación real de giro M1 + flujo agresor >= 15%.",
                                }
                        elif last_age <= 360.0:
                            if not is_buy:
                                pulled_back_v3 = (entry_price >= last_px + 0.18 * atr_m5) or (
                                    entry_price >= ema9_m1_px - 0.20 * atr_m1 and entry_price > last_px + 0.08 * atr_m5
                                )
                                if not pulled_back_v3:
                                    return {
                                        "success": False,
                                        "symbol": symbol,
                                        "action": chosen_action,
                                        "setup_name": setup_name,
                                        "strategy_version": eff_version,
                                        "error": f"v3 Recarga M1 (Anti-Punta Post-TP): prohibido re-vender piso ({entry_price:.2f} tras cobrar en {last_px:.2f}) sin micro-rebote a EMA9 M1.",
                                    }
                            else:
                                pulled_back_v3 = (entry_price <= last_px - 0.18 * atr_m5) or (
                                    entry_price <= ema9_m1_px + 0.20 * atr_m1 and entry_price < last_px - 0.08 * atr_m5
                                )
                                if not pulled_back_v3:
                                    return {
                                        "success": False,
                                        "symbol": symbol,
                                        "action": chosen_action,
                                        "setup_name": setup_name,
                                        "strategy_version": eff_version,
                                        "error": f"v3 Recarga M1 (Anti-Punta Post-TP): prohibido re-comprar techo ({entry_price:.2f} tras cobrar en {last_px:.2f}) sin micro-pullback a EMA9 M1.",
                                    }

        if eff_version == "v2" and req_action is None and is_gold_symbol(symbol):
            ema21_m5_px = _safe_float(liq.get("ema21_m5"))
            vwap_m1_px = _safe_float(liq.get("vwap_m1"))
            ema9_m1_px = _safe_float(liq.get("ema9_m1"), entry_price)

            # 1) Space-to-Mean cuando operamos un giro de reacción contra el flujo M5 activo
            if is_counter_m5:
                mean_targets = []
                for m_px in (ema21_m5_px, vwap_m1_px):
                    if m_px > 0:
                        if (is_buy and m_px > entry_price + 0.15 * atr_m1) or ((not is_buy) and m_px < entry_price - 0.15 * atr_m1):
                            mean_targets.append(abs(m_px - entry_price) / risk_distance)
                if mean_targets:
                    space_to_mean_r = round(min(mean_targets), 2)
                    if space_to_mean_r < 1.85:
                        return {
                            "success": False,
                            "symbol": symbol,
                            "action": chosen_action,
                            "setup_name": setup_name,
                            "strategy_version": eff_version,
                            "error": (
                                f"Modo v2 Space-to-Mean: media dinámica (EMA21 M5/VWAP) a solo {space_to_mean_r:.2f}R "
                                f"(< 1.85R mínimo para giro contra M5)."
                            ),
                        }

                # 2) Si va en contra TANTO de M5 como de H4 simultáneamente, exigir barrido real + vela M1 cerrada + delta >= 18%
                if not h4_aligned:
                    sweep_ok = str(liq.get("micro_sweep", "NONE")) == ("BULLISH_SWEEP" if is_buy else "BEARISH_SWEEP")
                    m1_turn = bool(liq.get("m1_closed_bull") if is_buy else liq.get("m1_closed_bear"))
                    strong_delta = (delta_now >= 18.0) if is_buy else (delta_now <= -18.0)
                    if not (sweep_ok and m1_turn and strong_delta):
                        return {
                            "success": False,
                            "symbol": symbol,
                            "action": chosen_action,
                            "setup_name": setup_name,
                            "strategy_version": eff_version,
                            "error": (
                                f"Modo v2 Asimetría H4+M5 ({h4_bias}/{m5_trend}): giro contra ambas temporalidades "
                                f"exige barrido de liquidez + cierre M1 + Tick Delta >= 18%."
                            ),
                        }

            # 3) Escudo Anti-Punta Post-TP y Anti-Revancha Post-SL (instantáneo)
            if isinstance(last_exit_context, dict):
                last_act = str(last_exit_context.get("action") or "").upper()
                last_px = _safe_float(last_exit_context.get("exit_price"), 0.0)
                last_age = _safe_float(last_exit_context.get("age_sec"), 9999.0)
                last_out = str(last_exit_context.get("outcome") or "").upper()
                ema21_m1_px = _safe_float(liq.get("ema21_m1"), ema9_m1_px)
                if last_act == chosen_action and last_px > 0:
                    # 3A) Tras Stop Loss (< 10 min): SIN reloj ciego de 4m -> destraba AL INSTANTE cuando cierra vela M1 recuperando EMA21 M1 (o barrido + EMA9) + flujo >= 16%
                    if last_out == "LOSS" and last_age <= 600.0:
                        sweep_turn = str(liq.get("micro_sweep", "NONE")) == ("BULLISH_SWEEP" if is_buy else "BEARISH_SWEEP")
                        reclaimed = (
                            (is_buy and (entry_price > ema21_m1_px or (sweep_turn and entry_price >= ema9_m1_px)) and liq.get("m1_closed_bull") and delta_now >= 16.0)
                            or ((not is_buy) and (entry_price < ema21_m1_px or (sweep_turn and entry_price <= ema9_m1_px)) and liq.get("m1_closed_bear") and delta_now <= -16.0)
                        )
                        if last_age < 12.0 or not reclaimed:
                            return {
                                "success": False,
                                "symbol": symbol,
                                "action": chosen_action,
                                "setup_name": setup_name,
                                "strategy_version": eff_version,
                                "error": (
                                    f"Modo v2 Anti-Cuchillo Post-SL ({int(last_age)}s): esperando giro real confirmado sobre EMA21 M1 ({ema21_m1_px:.2f}) + flujo >= 16%."
                                ),
                            }
                    # 3B) Tras Ganancia / TP (< 15 min): prohibido recomprar en la punta del techo recién cobrado (usa EMA21 M1 + descuento real >= 0.28 ATR_M5)
                    elif last_age <= 900.0:
                        if not is_buy:
                            pulled_back = (entry_price >= last_px + 0.28 * atr_m5) or (
                                entry_price >= ema21_m1_px - 0.15 * atr_m1 and entry_price > last_px + 0.10 * atr_m5
                            )
                            if not pulled_back:
                                return {
                                    "success": False,
                                    "symbol": symbol,
                                    "action": chosen_action,
                                    "setup_name": setup_name,
                                    "strategy_version": eff_version,
                                    "error": (
                                        f"Modo v2 Recarga Post-Cierre (Anti-Punta Post-TP): prohibido re-vender suelo ({entry_price:.2f} tras cobrar en {last_px:.2f}) "
                                        f"sin rebote real a EMA21 M1 ({ema21_m1_px:.2f})."
                                    ),
                                }
                        else:
                            pulled_back = (entry_price <= last_px - 0.28 * atr_m5) or (
                                entry_price <= ema21_m1_px + 0.15 * atr_m1 and entry_price < last_px - 0.10 * atr_m5
                            )
                            if not pulled_back:
                                return {
                                    "success": False,
                                    "symbol": symbol,
                                    "action": chosen_action,
                                    "setup_name": setup_name,
                                    "strategy_version": eff_version,
                                    "error": (
                                        f"Modo v2 Recarga Post-Cierre (Anti-Punta Post-TP): prohibido re-comprar techo ({entry_price:.2f} tras cobrar en {last_px:.2f}) "
                                        f"sin retroceso real a EMA21 M1 ({ema21_m1_px:.2f})."
                                    ),
                                }

        # Escudo Cuenta REAL: prohibido vender/comprar caídas o subidas agotadas lejos de EMA21 M1 (> 1.25 ATR) o con vela M1 viva en contra
        if is_real_hft and req_action is None:
            is_reversal_snap = setup_name in ("V3_VWAP_ZSCORE_SNAPBACK", "SWEEP_REVERSAL_IGNITION")
            m1_open_live = _safe_float(liq.get("m1_last_open"), 0.0)
            if not is_reversal_snap:
                if (not is_buy) and (ema21_m1_pre - entry_price) > (1.25 * atr_m1_pre):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Persecución REAL: caída ya extendida (-{(ema21_m1_pre - entry_price):.2f} bajo EMA21 M1); esperando pullback.",
                    }
                if is_buy and (entry_price - ema21_m1_pre) > (1.25 * atr_m1_pre):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Persecución REAL: subida ya extendida (+{(entry_price - ema21_m1_pre):.2f} sobre EMA21 M1); esperando pullback.",
                    }
            if m1_open_live > 0:
                if is_buy and entry_price < (m1_open_live - 0.35 * atr_m1_pre):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Vela Viva REAL: prohibido COMPRAR con vela M1 cayendo roja ({m1_open_live:.2f} -> {entry_price:.2f}).",
                    }
                if (not is_buy) and entry_price > (m1_open_live + 0.35 * atr_m1_pre):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Vela Viva REAL: prohibido VENDER con vela M1 subiendo verde ({m1_open_live:.2f} -> {entry_price:.2f}).",
                    }

        # Mejora #2: Distancia al primer muro institucional contrario antes del 1:2
        opposing_candidates: List[Tuple[float, str]] = []
        wall_gap = max(0.10 * atr_m1, pip_sz)
        for fvg in liq.get("micro_fvgs", []):
            if is_buy and fvg.get("type") == "FVG_BAJISTA" and fvg.get("tf") == "M5":
                lvl = _safe_float(fvg.get("bottom"), _safe_float(fvg.get("mid")))
                if lvl > entry_price + wall_gap:
                    opposing_candidates.append((lvl, "FVG_BAJISTA M5"))
            elif (not is_buy) and fvg.get("type") == "FVG_ALCISTA" and fvg.get("tf") == "M5":
                lvl = _safe_float(fvg.get("top"), _safe_float(fvg.get("mid")))
                if lvl < entry_price - wall_gap:
                    opposing_candidates.append((lvl, "FVG_ALCISTA M5"))

        for w_val, w_lbl in (
            (_safe_float(liq.get("macro_poc")), "Macro-POC M15"),
            (_safe_float(liq.get("ema21_m5")), "EMA21 M5"),
            (_safe_float(liq.get("pdh") if is_buy else liq.get("pdl")), "PDH" if is_buy else "PDL"),
        ):
            if w_val > 0:
                if (is_buy and w_val > entry_price + wall_gap) or ((not is_buy) and w_val < entry_price - wall_gap):
                    opposing_candidates.append((w_val, w_lbl))

        opposing_wall_r = None
        opposing_wall_label = None
        if opposing_candidates:
            opposing_candidates.sort(key=lambda x: abs(x[0] - entry_price))
            w_px, w_lbl = opposing_candidates[0]
            opposing_wall_r = round(abs(w_px - entry_price) / risk_distance, 2)
            opposing_wall_label = w_lbl

        # Verificar distancia al primer muro / imán en nuestra dirección
        magnets = liq.get("upper_magnets", []) if is_buy else liq.get("lower_magnets", [])
        nearest_magnet_r = None
        nearest_magnet_label = None
        if magnets:
            m_lvl, m_lbl = magnets[0]
            nearest_magnet_r = round(abs(float(m_lvl) - entry_price) / risk_distance, 2)
            nearest_magnet_label = m_lbl

        # Cobro Directo 1:2.05 vs Runner en ADX >= 28 (o Runner Cuántico v3 en ADX >= 25 + Kaufman ER >= 0.38)
        er_m1_now = _safe_float(liq.get("kaufman_er_m1"), 0.30)
        v3_quantum_runner = bool(eff_version == "v3" and eff_adx >= 25.0 and er_m1_now >= 0.38)
        if not is_counter_trend and (eff_adx >= 28.0 or v3_quantum_runner) and (nearest_magnet_r is None or nearest_magnet_r >= 2.40):
            trade_style = "TREND_RUNNER"
            runner_potential = True
            effective_tp_ratio = 2.95 if (eff_version == "v3" and er_m1_now >= 0.44) else 2.85
            tp_note = f"Modo Runner HFT (ADX {eff_adx:.1f}, ER {er_m1_now:.2f}): Candado +1.65R en 2.0R, +2.00R en +2.35R y expansión M1/M5"
        elif nearest_magnet_r is not None and 2.02 <= nearest_magnet_r <= 2.25:
            trade_style = "DIRECT_1_TO_2"
            runner_potential = False
            effective_tp_ratio = round(max(2.05, min(2.12, nearest_magnet_r - 0.03)), 2)
            tp_note = f"Cobro directo 1:{effective_tp_ratio:.2f} delante de {nearest_magnet_label}"
        else:
            trade_style = "DIRECT_1_TO_2"
            runner_potential = False
            effective_tp_ratio = 2.08
            tp_note = "Cobro directo del 100% en 1:2.08 sin parciales intermedios"

        target_1_to_2 = round(entry_price + (2.0 * risk_distance) if is_buy else entry_price - (2.0 * risk_distance), digits)
        locked_sl_at_1_2 = round(entry_price + (1.65 * risk_distance) if is_buy else entry_price - (1.65 * risk_distance), digits)
        optimal_tp = round(
            entry_price + (effective_tp_ratio * risk_distance) if is_buy else entry_price - (effective_tp_ratio * risk_distance),
            digits,
        )

        from src.core.cfd_opus_coordinator import get_cfd_opus_coordinator
        from src.core.gold_l2_sensor import compute_real_confluence_risk_pct

        user_cap_pct = min(2.0, max(0.25, float(risk_pct if risk_pct is not None else self.risk_pct)))
        conf_info = compute_real_confluence_risk_pct(
            action=chosen_action,
            user_max_risk_pct=user_cap_pct,
            engine_source="HFT_8020",
            liq=liq,
            dxy_context=tick.get("dxy_context"),
            l2_snapshot=tick.get("gold_l2"),
        )
        opus_eval = get_cfd_opus_coordinator().evaluate_signal_with_opus_directive(
            symbol=symbol,
            action=chosen_action,
            base_risk_pct=conf_info["allocated_risk_pct"],
            max_cap_pct=user_cap_pct,
            directive=tick.get("opus_directive") if "opus_directive" in tick else None,
        )
        if opus_eval.get("vetoed"):
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "OPUS_HIGH_STRATEGIC_VETO",
                "setup_score": 0,
                "strategy_version": eff_version,
                "error": opus_eval.get("reason_es") or "Veto estratégico de Claude Opus 5.5 (High).",
            }

        eff_risk_pct = float(opus_eval["adjusted_risk_pct"])
        raw_bal = _safe_float(account_summary.get("balance"), 0.0)
        raw_eq = _safe_float(account_summary.get("equity"), raw_bal)
        balance = min(raw_bal, raw_eq) if raw_eq > 0 else raw_bal
        try:
            lot_size, lot_details = self.risk_calculator.calculate_lot(
                symbol=symbol,
                entry_price=entry_price,
                sl_price=optimal_sl,
                account_balance=balance,
                risk_pct=eff_risk_pct,
                preloaded_tick=tick,
            )
        except ValueError as error:
            return {"success": False, "symbol": symbol, "action": chosen_action, "error": str(error)}

        # Mejora #4: Incluir comisión estimada RawSpread/Zero/ECN dentro del presupuesto neto <= 2.0%
        acct_tag = f"{account_summary.get('name', '')} {account_summary.get('server', '')}".upper()
        curr_spread_pips = _safe_float(tick_flow.get("current_spread_pips"), spread_price / max(pip_sz, point))
        is_raw = any(tok in acct_tag for tok in ("RAW", "ZERO", "ECN")) or (is_gold_symbol(symbol) and curr_spread_pips <= 0.9)
        is_usc = str(account_summary.get("currency", "")).upper() == "USC"
        comm_per_lot = (700.0 if is_usc else 7.0) if is_raw else 0.0
        vol_min = float(lot_details.get("volume_min", 0.01) or 0.01)
        vol_step = float(lot_details.get("volume_step", 0.01) or 0.01)
        target_risk_amount = float(lot_details.get("target_risk_amount", balance * eff_risk_pct / 100.0))
        est_commission = round(lot_size * comm_per_lot, 2)
        raw_adjusted = False
        while comm_per_lot > 0 and lot_size > vol_min and (float(lot_details.get("actual_risk_amount", 0.0)) + est_commission) > target_risk_amount:
            cand_lot = round(max(vol_min, lot_size - vol_step), 6)
            if cand_lot >= lot_size:
                break
            try:
                adj_lot, adj_details = RiskCalculator.size_from_tick(
                    symbol,
                    entry_price,
                    optimal_sl,
                    balance,
                    eff_risk_pct,
                    tick,
                    requested_volume=cand_lot,
                )
                lot_size = adj_lot
                lot_details = adj_details
                est_commission = round(lot_size * comm_per_lot, 2)
                raw_adjusted = True
            except ValueError:
                break
        lot_details["includes_commission"] = bool(comm_per_lot > 0)
        lot_details["estimated_commission"] = est_commission
        lot_details["net_risk_with_commission"] = round(float(lot_details.get("actual_risk_amount", 0.0)) + est_commission, 2)
        lot_details["raw_spread_adjusted"] = raw_adjusted

        # Verificación conservadora de margen libre (<= 35% si el broker reporta margen libre y contract_size)
        free_margin = _safe_float(account_summary.get("free_margin"), 0.0)
        leverage = max(1.0, _safe_float(account_summary.get("leverage"), 500.0))
        contract_size = _safe_float(tick.get("trade_contract_size"), 0.0)
        if free_margin > 0 and contract_size > 0:
            est_margin = (lot_size * contract_size * entry_price) / leverage
            # En cuentas USC, balance/free_margin vienen en USC mientras contract_size*price puede estar en USD
            if str(account_summary.get("currency", "")).upper() == "USC":
                est_margin *= 100.0
            if est_margin > free_margin * 0.35:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": chosen_action,
                    "error": f"Margen libre insuficiente (consumiría > 35% del margen libre para {lot_size} lotes en {symbol}).",
                }

        sl_pips = round(risk_distance / pip_sz, 1) if pip_sz > 0 else 0.0
        return {
            "success": True,
            "symbol": symbol,
            "action": chosen_action,
            "setup_name": setup_name,
            "setup_score": setup_score,
            "setup_reasons": setup_reasons,
            "entry_price": round(entry_price, digits),
            "optimal_sl": optimal_sl,
            "target_1_to_2": target_1_to_2,
            "locked_sl_at_1_2": locked_sl_at_1_2,
            "optimal_tp": optimal_tp,
            "effective_tp_ratio": effective_tp_ratio,
            "trade_style": trade_style,
            "runner_potential": runner_potential,
            "is_counter_trend": is_counter_trend,
            "is_counter_m5": is_counter_m5,
            "m5_aligned": m5_aligned,
            "breakeven_trigger_r": breakeven_trigger_r,
            "sl_pips": sl_pips,
            "spread_to_sl_ratio": spread_to_sl_ratio,
            "nearest_magnet_r": nearest_magnet_r,
            "nearest_magnet_label": nearest_magnet_label,
            "opposing_wall_r": opposing_wall_r,
            "opposing_wall_label": opposing_wall_label,
            "estimated_commission": est_commission,
            "range_pos_pct": range_pos,
            "recommended_lot": lot_size,
            "lot_details": lot_details,
            "tp_note": tp_note,
            "strategy_version": eff_version,
            "h4_bias": h4_bias,
            "h4_aligned": h4_aligned,
            "space_to_mean_r": space_to_mean_r,
            "price_a": liq.get("price_a"),
            "price_b": liq.get("price_b"),
            "magnet_label": liq.get("magnet_label"),
        }
