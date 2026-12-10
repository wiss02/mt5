"""
Motor Cuantitativo Lead-Lag & Francotirador Macro para Oro (`XAUUSD`):
- `CrossAssetLeadLagRadar`:
  1. Construye en tiempo real (< 10ms) el Índice Dólar Sintético ICE (`DXY_SYNTH`) desde los pares
     de MetaTrader 5 (`EURUSD` -57.6%, `USDJPY` +13.6%, `GBPUSD` -11.9%, `USDCAD` +9.1%, `USDCHF` +3.6%)
     o usa `DXY`/`USDX` directo del bróker si existe.
  2. Mide el Pulso Instantáneo de Tasas/Bonos (`YIELD_PULSE`) combinando la velocidad `M1` de `USDJPY`
     (proxy institucional de arbitraje de bonos del Tesoro EE.UU.) con `US10Y (^TNX)` y `VIX (^VIX)`.
  3. Calcula la Presión Macro Teórica sobre el Oro (`-100` a `+100`) y la Brecha de Adelanto/Rezago
     (`lead_lag_gap_sigma` en desviaciones estándar `σ`) para anticipar explosiones o cazar falsos barridos.
- `MacroSniperArchitect` & `MacroSniperCommittee`:
  4 arquetipos tácticos exclusivos para `XAUUSD` con Doble Cerradura `<= 2.0%`, SL estructural `M5/M1`
  (`>= 12x Spread`), cero parciales prematuros y cobro `1:2.10` o `Macro Runner 1:3.10`.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import ta

from src.agents.risk_guardian import RiskGuardian
from src.core.ai_profiles import get_resolved_roster
from src.core.mt5_connector import get_pip_size
from src.core.risk_calculator import RiskCalculator
from src.hft.microstructure_engine import is_gold_symbol

# Pesos oficiales de la canasta ICE U.S. Dollar Index (exponente positivo = sube cuando USD se fortalece)
ICE_DXY_BASKET_WEIGHTS: Tuple[Tuple[str, float], ...] = (
    ("EURUSD", -0.576),
    ("USDJPY", 0.136),
    ("GBPUSD", -0.119),
    ("USDCAD", 0.091),
    ("USDCHF", 0.036),
)

DIRECT_DOLLAR_CANDIDATES: Tuple[str, ...] = ("DXY", "USDX", "DX")


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _rolling_zscore_return(series: pd.Series, horizon: int = 3, lookback: int = 36) -> Tuple[float, pd.Series]:
    """Devuelve el Z-Score actual y la serie completa de Z-Score del retorno logarítmico a `horizon` velas."""
    s = pd.to_numeric(series, errors="coerce").ffill().bfill()
    if len(s) < max(horizon + 4, 10):
        zeros = pd.Series(np.zeros(len(s)), index=s.index)
        return 0.0, zeros
    log_s = np.log(s.clip(lower=1e-8))
    ret = log_s.diff(horizon).fillna(0.0)
    win = min(lookback, max(8, len(ret) - 1))
    min_std = 2.5e-4 * math.sqrt(max(1.0, horizon / 3.0))
    roll_std = ret.rolling(win, min_periods=5).std().replace(0.0, np.nan)
    fallback_std = float(ret.tail(win).std() or min_std)
    roll_std = roll_std.fillna(max(fallback_std, min_std)).clip(lower=min_std)
    z_series = (ret / roll_std).clip(lower=-4.5, upper=4.5).fillna(0.0)
    return round(float(z_series.iloc[-1]), 2), z_series


class CrossAssetLeadLagRadar:
    """Radar institucional Lead-Lag que cruza XAUUSD contra DXY Sintético/Oficial, US10Y/USDJPY y VIX."""

    def __init__(self, risk_calculator: Optional[RiskCalculator] = None):
        self.risk_calculator = risk_calculator or RiskCalculator(risk_pct=2.0, min_rr_ratio=2.0)
        self._resolved_cache: Dict[Tuple[int, str], Optional[str]] = {}

    def _resolve_mt5_leg(self, connector: Any, canon_sym: str, login: int = 0) -> Optional[str]:
        key = (login, canon_sym.upper())
        if key in self._resolved_cache:
            return self._resolved_cache[key]
        resolved = None
        if hasattr(connector, "frames") and isinstance(getattr(connector, "frames"), dict):
            # Soporte directo para conectores de simulación/tests
            for k in connector.frames.keys():
                sym_k = k[0] if isinstance(k, tuple) else str(k)
                if sym_k.upper().startswith(canon_sym.upper()):
                    resolved = sym_k
                    break
        if resolved is None:
            try:
                cand = self.risk_calculator.resolve_symbol(canon_sym)
                if cand:
                    resolved = cand
            except Exception:
                resolved = None
        self._resolved_cache[key] = resolved
        return resolved

    def compute_lead_lag(
        self,
        connector: Any,
        gold_symbol: str,
        gold_m1: Optional[pd.DataFrame],
        macro_snapshot: Optional[Dict[str, Any]] = None,
        *,
        preloaded_basket_m1: Optional[Dict[str, pd.DataFrame]] = None,
        account_login: int = 0,
    ) -> Dict[str, Any]:
        if gold_m1 is None or len(gold_m1) < 25:
            return {"success": False, "error": "Historial M1 insuficiente en XAUUSD para radar Lead-Lag."}

        g_close = gold_m1["close"].astype(float).reset_index(drop=True)
        n_bars = len(g_close)
        gold_z_3m, gold_z3_series = _rolling_zscore_return(g_close, horizon=3, lookback=36)
        gold_z_5m, gold_z5_series = _rolling_zscore_return(g_close, horizon=5, lookback=42)
        gold_roc_5m_bps = round(((float(g_close.iloc[-1]) / max(float(g_close.iloc[-6]), 1e-6)) - 1.0) * 10000.0, 2)

        basket_frames: Dict[str, pd.DataFrame] = {}
        if preloaded_basket_m1:
            for k, df_leg in preloaded_basket_m1.items():
                if df_leg is not None and len(df_leg) >= 20:
                    ku = k.upper()
                    if ku in ("DXY_DIRECT", "DXY", "USDX", "DX") or any(ku.startswith(d) for d in DIRECT_DOLLAR_CANDIDATES):
                        basket_frames["DXY_DIRECT"] = df_leg
                    else:
                        basket_frames[ku] = df_leg
        elif connector is not None and getattr(connector, "is_connected", False):
            # 1) Intentar índice dólar directo si el bróker lo ofrece
            for d_sym in DIRECT_DOLLAR_CANDIDATES:
                b_dxy = self._resolve_mt5_leg(connector, d_sym, login=account_login)
                if b_dxy:
                    df_d = connector.get_ohlcv(b_dxy, timeframe="M1", count=n_bars)
                    if df_d is not None and len(df_d) >= 20:
                        basket_frames["DXY_DIRECT"] = df_d
                        break
            # 2) Cargar pares líquidos de la canasta ICE + USDJPY (proxy de tasas US10Y)
            for leg_sym, _ in ICE_DXY_BASKET_WEIGHTS:
                b_leg = self._resolve_mt5_leg(connector, leg_sym, login=account_login)
                if b_leg:
                    df_l = connector.get_ohlcv(b_leg, timeframe="M1", count=n_bars)
                    if df_l is not None and len(df_l) >= 20:
                        basket_frames[leg_sym] = df_l

        # Construir serie DXY Sintético o Directo alineada a las últimas `n_bars` velas M1
        active_legs: List[str] = []
        if "DXY_DIRECT" in basket_frames:
            raw_s = basket_frames["DXY_DIRECT"]["close"].astype(float).tail(n_bars).reset_index(drop=True)
            if len(raw_s) < n_bars:
                pad = pd.Series([float(raw_s.iloc[0])] * (n_bars - len(raw_s)))
                raw_s = pd.concat([pad, raw_s], ignore_index=True)
            dxy_series = 100.0 * (raw_s / max(float(raw_s.iloc[0]), 1e-6))
            dxy_source = "MT5_DIRECT_DXY"
            active_legs.append("DXY")
        else:
            synth_log = np.zeros(n_bars, dtype=float)
            weight_sum = 0.0
            for leg_sym, weight in ICE_DXY_BASKET_WEIGHTS:
                df_leg = basket_frames.get(leg_sym)
                if df_leg is None or len(df_leg) < 20:
                    continue
                s_leg = df_leg["close"].astype(float).tail(n_bars).reset_index(drop=True)
                if len(s_leg) < n_bars:
                    pad = pd.Series([float(s_leg.iloc[0])] * (n_bars - len(s_leg)))
                    s_leg = pd.concat([pad, s_leg], ignore_index=True)
                base_px = max(float(s_leg.iloc[0]), 1e-8)
                synth_log += weight * np.log((s_leg / base_px).clip(lower=1e-8).to_numpy())
                weight_sum += abs(weight)
                active_legs.append(leg_sym)

            if weight_sum > 0:
                norm_log = synth_log / weight_sum
                dxy_series = pd.Series(100.0 * np.exp(norm_log))
                dxy_source = f"MT5_ICE_SYNTH ({'+'.join(active_legs)})"
            else:
                dxy_series = pd.Series(np.full(n_bars, 100.0))
                dxy_source = "MACRO_SNAPSHOT_FALLBACK"

        has_mt5_dxy = dxy_source != "MACRO_SNAPSHOT_FALLBACK"
        dxy_z_3m, dxy_z3_series = _rolling_zscore_return(dxy_series, horizon=3, lookback=36) if has_mt5_dxy else (0.0, pd.Series(np.zeros(n_bars)))
        dxy_z_5m, dxy_z5_series = _rolling_zscore_return(dxy_series, horizon=5, lookback=42) if has_mt5_dxy else (0.0, pd.Series(np.zeros(n_bars)))
        dxy_z_15m, _ = (
            _rolling_zscore_return(dxy_series, horizon=15, lookback=max(30, min(120, n_bars - 16)))
            if (has_mt5_dxy and n_bars >= 32)
            else (dxy_z_5m, pd.Series(np.zeros(n_bars)))
        )
        if has_mt5_dxy and len(dxy_series) >= 10:
            dxy_ema20_val = float(ta.trend.ema_indicator(dxy_series, window=min(20, max(5, len(dxy_series) // 2))).iloc[-1])
            dxy_vs_ema20_bps = round(((float(dxy_series.iloc[-1]) / max(dxy_ema20_val, 1e-6)) - 1.0) * 10000.0, 2)
        else:
            dxy_vs_ema20_bps = 0.0
        dxy_roc_5m_bps = (
            round(((float(dxy_series.iloc[-1]) / max(float(dxy_series.iloc[-6]), 1e-6)) - 1.0) * 10000.0, 2)
            if has_mt5_dxy and len(dxy_series) >= 6
            else 0.0
        )

        # Pulso de Tasas / Rendimientos en Tiempo Real (USDJPY M1 + US10Y MacroNewsEngine)
        df_jpy = basket_frames.get("USDJPY")
        if df_jpy is not None and len(df_jpy) >= 20:
            s_jpy = df_jpy["close"].astype(float).tail(n_bars).reset_index(drop=True)
            if len(s_jpy) < n_bars:
                pad = pd.Series([float(s_jpy.iloc[0])] * (n_bars - len(s_jpy)))
                s_jpy = pd.concat([pad, s_jpy], ignore_index=True)
            yield_z_3m, yield_z3_series = _rolling_zscore_return(s_jpy, horizon=3, lookback=36)
            yield_z_5m, yield_z5_series = _rolling_zscore_return(s_jpy, horizon=5, lookback=42)
            yield_roc_5m_bps = round(((float(s_jpy.iloc[-1]) / max(float(s_jpy.iloc[-6]), 1e-6)) - 1.0) * 10000.0, 2)
            has_mt5_yield = True
        else:
            yield_z_3m = 0.0
            yield_z_5m = 0.0
            yield_roc_5m_bps = 0.0
            yield_z3_series = pd.Series(np.zeros(n_bars))
            yield_z5_series = pd.Series(np.zeros(n_bars))
            has_mt5_yield = False

        # Fusión con MacroNewsEngine (DXY oficial, US10Y ^TNX, VIX ^VIX y noticias)
        snap = macro_snapshot if isinstance(macro_snapshot, dict) else {}
        dxy_ext = snap.get("dxy") if isinstance(snap.get("dxy"), dict) else {}
        us10y_ext = snap.get("us10y") if isinstance(snap.get("us10y"), dict) else {}
        vix_ext = snap.get("vix") if isinstance(snap.get("vix"), dict) else {}

        dxy_ext_chg = _safe_float(dxy_ext.get("change_pct"), 0.0)
        us10y_yield = _safe_float(us10y_ext.get("yield_pct"), 0.0)
        us10y_chg = _safe_float(us10y_ext.get("change_pct"), 0.0)
        vix_level = _safe_float(vix_ext.get("level"), 16.5)
        vix_chg = _safe_float(vix_ext.get("change_pct"), 0.0)
        vix_regime = str(vix_ext.get("regime") or ("FEAR_SAFE_HAVEN" if vix_level >= 22.0 else ("CALM" if vix_level < 15.0 else "NORMAL")))

        # Si no hay canasta MT5 (ej. desconectado), sintetizar Z desde cambio % de MacroNewsEngine
        if not has_mt5_dxy and abs(dxy_ext_chg) > 0:
            dxy_z_3m = round(max(-3.5, min(3.5, dxy_ext_chg / 0.14)), 2)
            dxy_z_5m = dxy_z_3m
        if not has_mt5_yield and abs(us10y_chg) > 0:
            yield_z_3m = round(max(-3.5, min(3.5, us10y_chg / 0.45)), 2)
            yield_z_5m = yield_z_3m
        elif has_mt5_yield and abs(us10y_chg) >= 0.30:
            # Anclar dirección intradía de US10Y oficial (30%) con velocidad M1 de USDJPY (70%)
            ext_y_z = max(-3.0, min(3.0, us10y_chg / 0.45))
            yield_z_3m = round(0.70 * yield_z_3m + 0.30 * ext_y_z, 2)
            yield_z_5m = round(0.70 * yield_z_5m + 0.30 * ext_y_z, 2)

        # Jerarquía de Flujo Refugio vs Dólar (Skill gold-macro-engine):
        # Cuando VIX >= 22 (miedo/refugio) y rendimientos caen (yield_z_5m <= -0.25 o us10y_chg <= -0.30),
        # el flujo refugio impulsa al Oro al alza incluso si DXY está plano o ligeramente alcista.
        safe_haven_active = bool(
            vix_level >= 22.0
            or vix_regime == "FEAR_SAFE_HAVEN"
            or (vix_chg >= 5.0 and yield_z_5m <= -0.35)
        )
        safe_haven_boost_z = 0.0
        if safe_haven_active:
            safe_haven_boost_z = 0.95 if (yield_z_5m <= -0.20 or us10y_chg <= -0.25) else 0.55

        # Z-Score esperado para el Oro según impulso inverso de DXY + Tasas + Refugio VIX
        eff_dxy_z = 0.60 * dxy_z_3m + 0.40 * dxy_z_5m
        eff_yield_z = 0.55 * yield_z_3m + 0.45 * yield_z_5m
        if safe_haven_active and eff_dxy_z > 0 and eff_yield_z <= 0:
            # En refugio seguro con caída de bonos, amortiguar el freno de un DXY firme
            expected_gold_z = round((-0.25 * eff_dxy_z) + (-0.45 * eff_yield_z) + safe_haven_boost_z, 2)
        else:
            expected_gold_z = round((-0.62 * eff_dxy_z) + (-0.38 * eff_yield_z) + (0.35 * safe_haven_boost_z), 2)

        expected_gold_z = max(-4.0, min(4.0, expected_gold_z))
        # Brecha Lead-Lag: cuánto debería haberse movido el Oro menos cuánto se ha movido en 3m
        lead_lag_gap_sigma = round(expected_gold_z - gold_z_3m, 2)
        macro_fair_pressure = round(max(-100.0, min(100.0, expected_gold_z * 42.0)), 1)

        # Curva histórica de 45 velas M1 para graficar Oro Real vs Valor Justo Macro en el panel 8030
        fair_z_series = ((-0.62 * dxy_z3_series) + (-0.38 * yield_z3_series) + (0.35 * safe_haven_boost_z)).clip(-4.0, 4.0)
        tail_k = min(45, n_bars)
        times_tail = (
            gold_m1["time"].tail(tail_k).tolist()
            if "time" in gold_m1.columns
            else list(range(n_bars - tail_k, n_bars))
        )
        lead_lag_curve = {
            "times": times_tail,
            "gold_z": [round(float(x), 2) for x in gold_z3_series.tail(tail_k)],
            "fair_gold_z": [round(float(x), 2) for x in fair_z_series.tail(tail_k)],
            "gap_sigma": [round(float(f - g), 2) for f, g in zip(fair_z_series.tail(tail_k), gold_z3_series.tail(tail_k))],
        }

        # Clasificación del estado de divergencia / sincronía macro
        if gold_z_3m >= 0.85 and expected_gold_z <= -0.75:
            divergence_state = "BEARISH_TRAP_SPIKE"
            narrative_es = (
                f"Trampa alcista detectada: Oro subió ({gold_z_3m:+.2f}σ) pero DXY ({eff_dxy_z:+.2f}σ) y Tasas ({eff_yield_z:+.2f}σ) "
                f"suben en contra (Presión {macro_fair_pressure:+.1f}). Barrido sin respaldo macro."
            )
        elif gold_z_3m <= -0.85 and expected_gold_z >= 0.75:
            divergence_state = "BULLISH_TRAP_SWEEP"
            narrative_es = (
                f"Trampa bajista detectada: Oro cayó ({gold_z_3m:+.2f}σ) mientras DXY ({eff_dxy_z:+.2f}σ) y Tasas ({eff_yield_z:+.2f}σ) "
                f"caen a favor del Oro (Presión {macro_fair_pressure:+.1f}). Absorción compradora."
            )
        elif lead_lag_gap_sigma >= 1.05 and expected_gold_z >= 0.80:
            divergence_state = "BULLISH_LEAD_LAG"
            narrative_es = (
                f"Adelanto Macro Alcista (+{lead_lag_gap_sigma:.2f}σ): Dólar ({eff_dxy_z:+.2f}σ) y Tasas ({eff_yield_z:+.2f}σ) "
                f"ya cayeron primero; XAUUSD rezagado listo para despegar."
            )
        elif lead_lag_gap_sigma <= -1.05 and expected_gold_z <= -0.80:
            divergence_state = "BEARISH_LEAD_LAG"
            narrative_es = (
                f"Adelanto Macro Bajista ({lead_lag_gap_sigma:+.2f}σ): Dólar ({eff_dxy_z:+.2f}σ) y Tasas ({eff_yield_z:+.2f}σ) "
                f"ya rompieron al alza; XAUUSD rezagado listo para ceder."
            )
        elif safe_haven_active and macro_fair_pressure >= 25.0:
            divergence_state = "SAFE_HAVEN_BULL_FLOW"
            narrative_es = (
                f"Flujo Refugio Seguro activo (VIX {vix_level:.1f} · {vix_regime}): demanda institucional en Oro "
                f"domina sobre el dólar (Presión {macro_fair_pressure:+.1f})."
            )
        elif macro_fair_pressure >= 38.0 and gold_z_5m >= 0.35:
            divergence_state = "MACRO_LOCKSTEP_BULL"
            narrative_es = f"Sincronía Macro Alcista confirmada (Presión {macro_fair_pressure:+.1f}, DXY {eff_dxy_z:+.2f}σ, Tasas {eff_yield_z:+.2f}σ)."
        elif macro_fair_pressure <= -38.0 and gold_z_5m <= -0.35:
            divergence_state = "MACRO_LOCKSTEP_BEAR"
            narrative_es = f"Sincronía Macro Bajista confirmada (Presión {macro_fair_pressure:+.1f}, DXY {eff_dxy_z:+.2f}σ, Tasas {eff_yield_z:+.2f}σ)."
        else:
            divergence_state = "NEUTRAL_EQUILIBRIUM"
            narrative_es = (
                f"Equilibrio Macro (Presión {macro_fair_pressure:+.1f} | Brecha {lead_lag_gap_sigma:+.2f}σ). "
                f"Francotirador esperando divergencia DXY/Bonos."
            )

        return {
            "success": True,
            "symbol": gold_symbol,
            "dxy_source": dxy_source,
            "active_basket_legs": active_legs,
            "dxy_synth_index": round(float(dxy_series.iloc[-1]), 3),
            "dxy_official_price": _safe_float(dxy_ext.get("price"), 0.0),
            "dxy_official_change_pct": dxy_ext_chg,
            "dxy_z_3m": dxy_z_3m,
            "dxy_z_5m": dxy_z_5m,
            "dxy_z_15m": dxy_z_15m,
            "dxy_vs_ema20_bps": dxy_vs_ema20_bps,
            "dxy_roc_5m_bps": dxy_roc_5m_bps,
            "yield_z_3m": yield_z_3m,
            "yield_z_5m": yield_z_5m,
            "yield_roc_5m_bps": yield_roc_5m_bps,
            "us10y_yield_pct": us10y_yield,
            "us10y_change_pct": us10y_chg,
            "vix_level": vix_level,
            "vix_change_pct": vix_chg,
            "vix_regime": vix_regime,
            "safe_haven_active": safe_haven_active,
            "gold_z_3m": gold_z_3m,
            "gold_z_5m": gold_z_5m,
            "gold_roc_5m_bps": gold_roc_5m_bps,
            "expected_gold_z": expected_gold_z,
            "lead_lag_gap_sigma": lead_lag_gap_sigma,
            "macro_fair_pressure": macro_fair_pressure,
            "divergence_state": divergence_state,
            "narrative_es": narrative_es,
            "lead_lag_curve": lead_lag_curve,
        }


SNIPER_PROFILES: Dict[str, Dict[str, float]] = {
    "conservative": {"min_gap": 1.30, "min_pressure": 46.0, "min_trap_pressure": 42.0, "min_score": 84},
    "balanced": {"min_gap": 1.05, "min_pressure": 36.0, "min_trap_pressure": 34.0, "min_score": 80},
    "aggressive": {"min_gap": 0.85, "min_pressure": 28.0, "min_trap_pressure": 28.0, "min_score": 76},
}


class MacroSniperArchitect:
    """
    Diseña entradas tácticas Francotirador Macro para XAUUSD uniendo el Radar Lead-Lag
    con la estructura institucional M1/M5/M15/H1, SL >= 12x Spread y lotaje <= 2.0%.
    """

    def __init__(self, risk_pct: float = 2.0, profile: str = "balanced"):
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        self.profile = profile if profile in SNIPER_PROFILES else "balanced"
        self.risk_calculator = RiskCalculator(risk_pct=self.risk_pct, min_rr_ratio=2.0)

    def _select_macro_setup(
        self,
        lead_lag: Dict[str, Any],
        liq: Dict[str, Any],
        tick_flow: Dict[str, Any],
        *,
        forced_action: Optional[str] = None,
        profile: str = "balanced",
    ) -> Tuple[Optional[str], str, int, List[str]]:
        cfg = SNIPER_PROFILES.get(profile, SNIPER_PROFILES["balanced"])
        min_gap = cfg["min_gap"]
        min_press = cfg["min_pressure"]
        min_trap = cfg["min_trap_pressure"]

        gap = _safe_float(lead_lag.get("lead_lag_gap_sigma"), 0.0)
        pressure = _safe_float(lead_lag.get("macro_fair_pressure"), 0.0)
        div_state = str(lead_lag.get("divergence_state", "NEUTRAL_EQUILIBRIUM"))
        safe_haven = bool(lead_lag.get("safe_haven_active", False))

        delta = _safe_float(tick_flow.get("tick_delta_pct"), 0.0)
        m1_close = _safe_float(liq.get("m1_last_close"), _safe_float(liq.get("current_price")))
        ema9_m1 = _safe_float(liq.get("ema9_m1"), m1_close)
        ema21_m1 = _safe_float(liq.get("ema21_m1"), m1_close)
        ema21_m5 = _safe_float(liq.get("ema21_m5"), m1_close)
        atr_m1 = max(_safe_float(liq.get("atr_m1"), 1.5), 0.10)
        atr_m5 = max(_safe_float(liq.get("atr_m5"), 3.5), atr_m1 * 1.4)
        m5_trend = str(liq.get("m5_trend", "NEUTRAL"))
        macro_h1 = str(liq.get("macro_bias", "NEUTRAL"))
        adx = _safe_float(liq.get("eff_adx"), 20.0)
        sweep = str(liq.get("micro_sweep", "NONE"))
        range_pos = _safe_float(liq.get("range_pos_pct"), 50.0)

        m1_bull_trigger = bool(liq.get("m1_closed_bull") or m1_close >= ema9_m1 or sweep == "BULLISH_SWEEP")
        m1_bear_trigger = bool(liq.get("m1_closed_bear") or m1_close <= ema9_m1 or sweep == "BEARISH_SWEEP")
        near_m5_value = abs(m1_close - ema21_m5) <= (1.35 * atr_m5) or abs(m1_close - ema21_m1) <= (1.45 * atr_m1)

        reasons: List[str] = []
        buy_score = 0
        buy_setup = "NO_SETUP"
        sell_score = 0
        sell_setup = "NO_SETUP"

        # Filtro Anti-Licuadora (ej. rango muerto ADX < 17.5 o víspera FOMC/CPI):
        # Prohíbe disparar en mitad del cajón (24%..76%) sin eficiencia direccional ni barrido extremo
        er_m1 = _safe_float(liq.get("kaufman_er_m1"), 0.30)
        in_box_middle = 24.0 < range_pos < 76.0
        if forced_action is None and adx < 17.5 and er_m1 < 0.24 and in_box_middle and sweep == "NONE":
            return (
                None,
                "ANTI_CHOP_ADX_SHIELD",
                0,
                [f"Escudo Anti-Licuadora activo: Oro en rango lateral sin tendencia (ADX {adx:.1f} < 17.5, Eficiencia {er_m1 * 100:.0f}%). Esperando ruptura o extremo."],
            )

        # Bloqueo Anti-Cuchillo M5+M15: prohibido comprar por inercia de VIX mientras M5 cae con estructura bajista y sin barrido de piso
        m15_bear_cascade = bool(macro_h1 == "BEARISH" or (m5_trend == "BEARISH" and m1_close < ema21_m5 - 0.25 * atr_m5))
        block_buy_falling_knife = bool(
            forced_action is None
            and m5_trend == "BEARISH"
            and m15_bear_cascade
            and sweep != "BULLISH_SWEEP"
            and not (liq.get("m1_closed_bull") and m1_close > ema21_m1 and delta >= 16.0)
        )

        # === CANDIDATOS BUY (Impulso alcista de Oro por caída de DXY/Bonos o Refugio VIX) ===
        if forced_action in (None, "BUY") and not block_buy_falling_knife:
            # 1) Lead-Lag Catch-Up Snipe: DXY + Bonos ya cayeron fuerte y el Oro empieza a despertar
            if gap >= min_gap and pressure >= min_press and m1_bull_trigger and delta >= 6.0 and not (m5_trend == "BEARISH" and adx >= 32.0 and not liq.get("m1_closed_bull")):
                buy_setup = "LEAD_LAG_CATCHUP_SNIPE"
                buy_score = 90 if gap >= (min_gap + 0.35) else 86
                reasons.append(
                    f"Adelanto Lead-Lag Alcista (+{gap:.2f}σ | Presión {pressure:+.1f}): DXY/Tasas cayeron primero y Oro inicia ignición M1"
                )
            # 2) Caza de Falso Barrido Bajista Desmentido por Macro (Trap Sweep)
            elif (
                (div_state == "BULLISH_TRAP_SWEEP" or sweep == "BULLISH_SWEEP" or range_pos <= 32.0)
                and pressure >= min_trap
                and (liq.get("m1_closed_bull") or sweep == "BULLISH_SWEEP")
                and delta >= 8.0
            ):
                buy_setup = "MACRO_DIVERGENCE_TRAP_REVERSAL"
                buy_score = 89
                reasons.append(
                    f"Trampa Bajista Cazadora: barrido en Oro desmentido por caída de DXY/Bonos (Presión {pressure:+.1f})"
                )
            # 3) Desacople de Refugio Seguro (VIX alto + estructura M5 alcista en retroceso limpio)
            elif (
                safe_haven
                and pressure >= 24.0
                and m5_trend == "BULLISH"
                and adx >= 21.0
                and near_m5_value
                and m1_bull_trigger
                and delta >= 8.0
            ):
                buy_setup = "SAFE_HAVEN_FLOW_BREAKOUT"
                buy_score = 87
                reasons.append(
                    f"Flujo Refugio Seguro VIX ({lead_lag.get('vix_level', 0):.1f}) + retroceso institucional M5 alcista"
                )
            # 4) Sincronía Macro + Pullback Estructural Pro-Tendencia
            elif (
                pressure >= (min_press + 6.0)
                and m5_trend == "BULLISH"
                and macro_h1 != "BEARISH"
                and near_m5_value
                and m1_close >= ema21_m1 - 0.25 * atr_m1
                and liq.get("m1_closed_bull")
                and delta >= 10.0
            ):
                buy_setup = "MACRO_LOCKSTEP_PULLBACK"
                buy_score = 85
                reasons.append(
                    f"Sincronía Macro Alcista (Presión {pressure:+.1f}) en pullback controlado a media dinámica"
                )
            elif forced_action == "BUY":
                buy_setup = "MANUAL_MACRO_SNIPE"
                buy_score = 75 if pressure >= 0 else 65
                reasons.append("Disparo manual BUY solicitado por operador.")

        # === CANDIDATOS SELL (Presión bajista en Oro por subida de DXY + US10Y/USDJPY) ===
        # Regla 1 gold-macro-engine: si safe_haven está activo y M5 es alcista limpio (ADX >= 25), NO vender contra el refugio
        block_sell_safe_haven = bool(safe_haven and m5_trend == "BULLISH" and adx >= 25.0 and m1_close > ema21_m5)
        if forced_action in (None, "SELL") and not block_sell_safe_haven:
            # 1) Lead-Lag Catch-Up Snipe Bajista: DXY + Tasas ya rompieron arriba y el Oro empieza a quebrar
            if gap <= -min_gap and pressure <= -min_press and m1_bear_trigger and delta <= -6.0 and not (m5_trend == "BULLISH" and adx >= 32.0 and not liq.get("m1_closed_bear")):
                sell_setup = "LEAD_LAG_CATCHUP_SNIPE"
                sell_score = 90 if gap <= -(min_gap + 0.35) else 86
                reasons.append(
                    f"Adelanto Lead-Lag Bajista ({gap:+.2f}σ | Presión {pressure:+.1f}): DXY/Tasas subieron primero y Oro pierde soporte M1"
                )
            # 2) Caza de Falso Pico Alcista Desmentido por DXY + Bonos (Trap Spike)
            elif (
                (div_state == "BEARISH_TRAP_SPIKE" or sweep == "BEARISH_SWEEP" or range_pos >= 68.0)
                and pressure <= -min_trap
                and (liq.get("m1_closed_bear") or sweep == "BEARISH_SWEEP")
                and delta <= -8.0
            ):
                sell_setup = "MACRO_DIVERGENCE_TRAP_REVERSAL"
                sell_score = 89
                reasons.append(
                    f"Trampa Alcista Cazadora: pico en Oro desmentido por fortaleza de DXY + US10Y (Presión {pressure:+.1f})"
                )
            # 3) Sincronía Macro Bajista + Pullback a EMA M1/M5
            elif (
                pressure <= -(min_press + 6.0)
                and m5_trend == "BEARISH"
                and macro_h1 != "BULLISH"
                and near_m5_value
                and m1_close <= ema21_m1 + 0.25 * atr_m1
                and liq.get("m1_closed_bear")
                and delta <= -10.0
            ):
                sell_setup = "MACRO_LOCKSTEP_PULLBACK"
                sell_score = 85
                reasons.append(
                    f"Sincronía Macro Bajista (Presión {pressure:+.1f}) en rebote agotado bajo media dinámica"
                )
            elif forced_action == "SELL":
                sell_setup = "MANUAL_MACRO_SNIPE"
                sell_score = 75 if pressure <= 0 else 65
                reasons.append("Disparo manual SELL solicitado por operador.")

        if forced_action == "BUY":
            return "BUY", buy_setup, buy_score, reasons or ["Disparo manual BUY."]
        if forced_action == "SELL":
            if block_sell_safe_haven:
                return None, "SAFE_HAVEN_SHIELD", 0, ["Flujo Refugio VIX activo en tendencia alcista limpia: venta bloqueada."]
            return "SELL", sell_setup, sell_score, reasons or ["Disparo manual SELL."]

        if buy_score >= sell_score and buy_score > 0:
            return "BUY", buy_setup, buy_score, reasons
        if sell_score > 0:
            return "SELL", sell_setup, sell_score, reasons
        return None, "WAIT_MACRO_DIVERGENCE", 0, [lead_lag.get("narrative_es") or "Esperando divergencia Lead-Lag DXY + US10Y."]

    def _design_walkforward_real_macro_gold(
        self,
        *,
        symbol: str,
        tick: Dict[str, Any],
        tick_flow: Dict[str, Any],
        liq: Dict[str, Any],
        lead_lag: Dict[str, Any],
        account_summary: Dict[str, Any],
        risk_pct: Optional[float],
        eff_profile: str,
        last_exit_context: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Motor Walk-Forward Validado Francotirador Macro DXY en Cuenta REAL
        (PF=1.41 total, PF=1.82 Out-of-Sample, PF=2.88 en 8-9 Dic Pre-FOMC):
        Opera trampas institucionales de caja 4H (48 velas M5) en XAUUSD confirmadas por
        no-confirmación del dólar DXY (Z_15m y EMA20 DXY girando/frenando a favor del Oro),
        con SL M5 anti-ruido (>= $5.50 / 1.05 ATR_M5), pista interna >= 1.90R y BE limpio +1.35R.
        """
        b_min = int(liq.get("m5_broker_min", 720) or 720)
        m5_closed_ts = int(liq.get("m5_closed_ts", 0) or 0)
        m5_age_sec = int(liq.get("m5_age_sec", 0) or 0)

        if b_min <= 135 or b_min >= 1365:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "WAIT_ROLLOVER_MACRO",
                "setup_score": 0,
                "profile": eff_profile,
                "error": "Ventana asiática de rollover; Francotirador Macro esperando liquidez institucional.",
            }
        if m5_age_sec > 35:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "WAIT_M5_MACRO_CLOSE",
                "setup_score": 0,
                "profile": eff_profile,
                "error": f"Esperando cierre de nueva vela M5 estructural (+{m5_age_sec}s desde el último cierre M5).",
            }
        if isinstance(last_exit_context, dict) and m5_closed_ts > 0 and int(last_exit_context.get("m5_closed_ts") or 0) == m5_closed_ts:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": "M5_BAR_ALREADY_TRADED",
                "setup_score": 0,
                "profile": eff_profile,
                "error": "Vela M5 actual ya operada por Francotirador Macro.",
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
                "setup_name": "MACRO_SPREAD_GUARD",
                "setup_score": 0,
                "profile": eff_profile,
                "error": f"Spread actual (${spread_price:.2f}) excede límite seguro ($0.45).",
            }

        c_now = _safe_float(liq.get("m5_c_closed"))
        atr5 = max(_safe_float(liq.get("m5_atr_closed"), _safe_float(liq.get("atr_m5"), 4.5)), 3.0)
        rsi5 = _safe_float(liq.get("m5_rsi_closed"), 50.0)
        adx15 = _safe_float(liq.get("adx_m15_closed"), _safe_float(liq.get("adx_m15"), 18.0))
        bull_bar = bool(liq.get("m5_bull_disp"))
        bear_bar = bool(liq.get("m5_bear_disp"))
        sw_lo2 = _safe_float(liq.get("m5_sw_lo2"), c_now)
        sw_hi2 = _safe_float(liq.get("m5_sw_hi2"), c_now)
        d48_lo = _safe_float(liq.get("m5_lo_48"), c_now - 30.0)
        d48_hi = _safe_float(liq.get("m5_hi_48"), c_now + 30.0)
        d72_lo = _safe_float(liq.get("m5_lo_72"), d48_lo)
        d72_hi = _safe_float(liq.get("m5_hi_72"), d48_hi)
        box48_span = max(d48_hi - d48_lo, 1.0)
        box72_span = max(d72_hi - d72_lo, 1.0)
        rpos72 = ((c_now - d72_lo) / box72_span) * 100.0
        rng5 = max(_safe_float(liq.get("m5_rng_closed"), 0.0), 0.10)
        vol_rel5 = _safe_float(liq.get("m5_vol_rel_closed"), 1.0)
        r1_vol_climax_ok = (vol_rel5 >= 0.82) and (rng5 <= 1.40 * atr5)

        h4_closed = str(liq.get("h4_closed_bias") or liq.get("h4_bias") or "NEUTRAL").upper()
        h4_slope = _safe_float(liq.get("h4_ema50_slope"), 0.0)
        h1_bull = bool(liq.get("h1_strong_bull"))
        h1_bear = bool(liq.get("h1_strong_bear"))
        pen_buy = (d48_lo - sw_lo2) / atr5
        pen_sell = (sw_hi2 - d48_hi) / atr5
        h4_buy_ok = (h4_closed == "BULLISH") or (h4_slope >= -1.5) or (sw_lo2 <= d72_lo)
        h4_sell_ok = (h4_closed == "BEARISH") or (h4_slope <= 1.5) or (sw_hi2 >= d72_hi)

        dz15 = _safe_float(lead_lag.get("dxy_z_15m"), _safe_float(lead_lag.get("dxy_z_5m"), 0.0))
        d_ema_bps = _safe_float(lead_lag.get("dxy_vs_ema20_bps"), 0.0)
        dxy_turning_down = bool(dz15 <= 0.15 and d_ema_bps <= 5.0)
        dxy_turning_up = bool(dz15 >= -0.15 and d_ema_bps >= -5.0)

        chosen_action: Optional[str] = None
        setup_name = "WAIT_DXY_4H_TRAP"
        sl_raw = 0.0
        counter_strong_h1_exc = False
        setup_reasons: List[str] = []

        if r1_vol_climax_ok and sw_lo2 <= d48_lo and pen_buy <= 0.78 and h4_buy_ok and c_now > (d48_lo + 0.12 * atr5) and bull_bar and rsi5 <= 45.5 and dxy_turning_down and adx15 < 30.5 and box48_span >= 2.3 * atr5:
            if h1_bear:
                if sw_lo2 <= d72_lo or rpos72 <= 28.0:
                    chosen_action = "BUY"
                    counter_strong_h1_exc = True
            else:
                chosen_action = "BUY"
            if chosen_action == "BUY":
                setup_name = "MACRO_DXY_CONFIRMED_TRAP"
                sl_raw = sw_lo2 - 0.25 * atr5
                setup_reasons.append(
                    f"Trampa 4H acotada en Oro ({d48_lo:.2f}, vol {vol_rel5:.2f}x) + divergencia DXY (Z15={dz15:+.2f}σ)."
                )
        elif r1_vol_climax_ok and sw_hi2 >= d48_hi and pen_sell <= 0.78 and h4_sell_ok and c_now < (d48_hi - 0.12 * atr5) and bear_bar and rsi5 >= 54.5 and dxy_turning_up and adx15 < 30.5 and box48_span >= 2.3 * atr5:
            if h1_bull:
                if sw_hi2 >= d72_hi or rpos72 >= 72.0:
                    chosen_action = "SELL"
                    counter_strong_h1_exc = True
            else:
                chosen_action = "SELL"
            if chosen_action == "SELL":
                setup_name = "MACRO_DXY_CONFIRMED_TRAP"
                sl_raw = sw_hi2 + 0.25 * atr5
                setup_reasons.append(
                    f"Trampa 4H acotada en Oro ({d48_hi:.2f}, vol {vol_rel5:.2f}x) + divergencia DXY (Z15={dz15:+.2f}σ)."
                )

        if not chosen_action:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": setup_name,
                "setup_score": 0,
                "profile": eff_profile,
                "error": f"Esperando barrido de caja 4H [{d48_lo:.2f} - {d48_hi:.2f}] confirmado por divergencia DXY 15m.",
            }

        is_buy = chosen_action == "BUY"
        entry_price = _safe_float(tick.get("ask") if is_buy else tick.get("bid"))
        if entry_price <= 0:
            return {"success": False, "symbol": symbol, "error": "Precio de entrada inválido."}

        if abs(entry_price - c_now) > 0.42 * atr5 or (is_buy and entry_price < c_now - 0.22 * atr5) or ((not is_buy) and entry_price > c_now + 0.22 * atr5):
            return {
                "success": False,
                "symbol": symbol,
                "action": chosen_action,
                "setup_name": setup_name,
                "profile": eff_profile,
                "error": f"Precio actual ({entry_price:.2f}) ya se alejó del cierre M5 gatillo ({c_now:.2f}).",
            }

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
                        "profile": eff_profile,
                        "error": f"Escudo Anti-Punta Post-TP: prohibido reentrar en {l_px:.2f} sin retroceso.",
                    }

        broker_stops_dist = max(
            int(tick.get("trade_stops_level", 0) or 0) * point,
            int(tick.get("trade_freeze_level", 0) or 0) * point,
        )
        sl_dist = max(5.50, 1.05 * atr5, 12.0 * spread_price, 1.5 * broker_stops_dist, min(14.00, abs(entry_price - sl_raw)))
        opp_room_r = ((d48_hi - entry_price) if is_buy else (entry_price - d48_lo)) / sl_dist
        if opp_room_r < 1.90:
            return {
                "success": False,
                "symbol": symbol,
                "action": chosen_action,
                "setup_name": setup_name,
                "profile": eff_profile,
                "error": f"Pista interna 4H insuficiente ({opp_room_r:.2f}R < 1.90R necesarios).",
            }

        optimal_sl = round(entry_price - sl_dist if is_buy else entry_price + sl_dist, digits)
        risk_distance = max(abs(entry_price - optimal_sl), point)
        effective_tp_ratio = 2.12
        target_1_to_2 = round(entry_price + (2.0 * risk_distance) if is_buy else entry_price - (2.0 * risk_distance), digits)
        locked_sl_at_1_2 = round(entry_price + (1.65 * risk_distance) if is_buy else entry_price - (1.65 * risk_distance), digits)
        optimal_tp = round(
            entry_price + (effective_tp_ratio * risk_distance) if is_buy else entry_price - (effective_tp_ratio * risk_distance),
            digits,
        )

        from src.core.cfd_opus_coordinator import get_cfd_opus_coordinator
        from src.core.gold_l2_sensor import compute_real_confluence_risk_pct

        user_cap_pct = min(2.0, max(0.25, float(risk_pct if risk_pct is not None else self.risk_pct)))
        if counter_strong_h1_exc:
            user_cap_pct = round(min(user_cap_pct, max(0.50, user_cap_pct * 0.55)), 2)
        conf_info = compute_real_confluence_risk_pct(
            action=chosen_action,
            user_max_risk_pct=user_cap_pct,
            engine_source="MACRO_8030",
            liq=liq,
            dxy_context=lead_lag,
            l2_snapshot=tick.get("gold_l2"),
        )
        base_macro_alloc = conf_info["allocated_risk_pct"] if conf_info["l2_opposing_wall"] else user_cap_pct
        opus_eval = get_cfd_opus_coordinator().evaluate_signal_with_opus_directive(
            symbol=symbol,
            action=chosen_action,
            base_risk_pct=base_macro_alloc,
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
                "profile": eff_profile,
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
            except ValueError:
                break
        lot_details["estimated_commission"] = est_commission
        lot_details["net_risk_with_commission"] = round(float(lot_details.get("actual_risk_amount", 0.0)) + est_commission, 2)

        pressure = _safe_float(lead_lag.get("macro_fair_pressure"), 0.0)
        return {
            "success": True,
            "symbol": symbol,
            "action": chosen_action,
            "setup_name": setup_name,
            "setup_score": 92,
            "setup_reasons": setup_reasons,
            "profile": eff_profile,
            "entry_price": round(entry_price, digits),
            "optimal_sl": optimal_sl,
            "target_1_to_2": target_1_to_2,
            "locked_sl_at_1_2": locked_sl_at_1_2,
            "optimal_tp": optimal_tp,
            "effective_tp_ratio": effective_tp_ratio,
            "trade_style": "DIRECT_1_TO_2",
            "runner_potential": False,
            "is_counter_trend": False,
            "breakeven_trigger_r": 1.35,
            "sl_pips": round(risk_distance / pip_sz, 1) if pip_sz > 0 else 0.0,
            "spread_to_sl_ratio": round(spread_price / risk_distance, 3),
            "nearest_magnet_r": round(opp_room_r, 2),
            "nearest_magnet_label": "Extremo Opuesto Caja 4H",
            "range_pos_pct": _safe_float(liq.get("range_pos_pct"), 50.0),
            "recommended_lot": lot_size,
            "lot_details": lot_details,
            "tp_note": "Cobro directo del 100% en 1:2.12 con BE limpio en +1.35R confirmado por DXY",
            "lead_lag_gap_sigma": lead_lag.get("lead_lag_gap_sigma"),
            "macro_fair_pressure": pressure,
            "divergence_state": lead_lag.get("divergence_state"),
            "walkforward_m5_validated": True,
            "m5_closed_ts": m5_closed_ts,
            "confluence_tier": conf_info["tier"],
            "confluence_pillars": conf_info["pillars"],
            "gold_l2_status": conf_info["l2_status"],
            "opus_coordinator": opus_eval.get("model_label"),
            "effective_risk_pct": eff_risk_pct,
            "price_a": round(d48_lo if is_buy else d48_hi, digits),
            "price_b": optimal_tp,
            "magnet_label": "Objetivo Caja 4H",
        }

    def design_macro_entry(
        self,
        symbol: str,
        tick: Dict[str, Any],
        tick_flow: Dict[str, Any],
        liq: Dict[str, Any],
        lead_lag: Dict[str, Any],
        account_summary: Dict[str, Any],
        action: Optional[str] = None,
        risk_pct: Optional[float] = None,
        *,
        profile: Optional[str] = None,
        last_exit_context: Optional[Dict[str, Any]] = None,
        event_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not is_gold_symbol(symbol):
            return {"success": False, "symbol": symbol, "error": "Este Francotirador Macro opera exclusivamente Oro (XAUUSD)."}
        if not liq.get("success") or not lead_lag.get("success"):
            return {"success": False, "symbol": symbol, "error": liq.get("error") or lead_lag.get("error") or "Datos incompletos."}

        eff_profile = str(profile or self.profile).lower()
        if eff_profile not in SNIPER_PROFILES:
            eff_profile = "balanced"

        req_action = action.upper() if action and action.upper() in ("BUY", "SELL") else None
        ev_ctx = event_context if isinstance(event_context, dict) else {}
        ev_override_anchor: Optional[float] = None
        ev_override_tp_ratio: Optional[float] = None
        ev_force_runner = False

        # Gobernanza del Cazador de Eventos FOMC / CPI (cuando una noticia USD High está en ventana activa)
        if req_action is None and ev_ctx.get("active"):
            if ev_ctx.get("require_high_adx_pre_event") and not ev_ctx.get("block_standard_entries"):
                adx_now = _safe_float(liq.get("eff_adx"), 20.0)
                if adx_now < 20.0:
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": "HOLD",
                        "setup_name": "PRE_EVENT_CHOP_SHIELD",
                        "setup_score": 0,
                        "profile": eff_profile,
                        "error": f"{ev_ctx.get('phase_label_es')} (ADX actual {adx_now:.1f} < 20.0).",
                    }
            if ev_ctx.get("block_standard_entries"):
                ev_sig = ev_ctx.get("signal") if isinstance(ev_ctx.get("signal"), dict) else {}
                if ev_sig.get("approved") and ev_sig.get("action") in ("BUY", "SELL"):
                    chosen_action = str(ev_sig["action"]).upper()
                    setup_name = str(ev_sig.get("setup_name") or "FOMC_SECOND_WAVE_PULLBACK")
                    setup_score = int(ev_sig.get("certainty_score") or 90)
                    setup_reasons = [str(ev_sig.get("summary_es") or "Gatillo institucional post-noticia confirmado.")]
                    if ev_sig.get("structural_sl_anchor"):
                        ev_override_anchor = _safe_float(ev_sig.get("structural_sl_anchor"), 0.0)
                    if ev_sig.get("tp_ratio"):
                        ev_override_tp_ratio = _safe_float(ev_sig.get("tp_ratio"), 3.20)
                    ev_force_runner = bool(ev_sig.get("runner_mode", True))
                else:
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": "HOLD",
                        "setup_name": str(ev_ctx.get("phase") or "EVENT_SHIELD_WAIT"),
                        "setup_score": 0,
                        "profile": eff_profile,
                        "error": str(ev_ctx.get("phase_label_es") or "Esperando confirmación post-noticia con spread normalizado."),
                    }
            else:
                is_real_sniper = (
                    str(account_summary.get("mode", "")).upper() == "REAL"
                    or str(account_summary.get("currency", "")).upper() == "USC"
                )
                if is_real_sniper and req_action is None and liq.get("m5_box_ready"):
                    return self._design_walkforward_real_macro_gold(
                        symbol=symbol,
                        tick=tick,
                        tick_flow=tick_flow,
                        liq=liq,
                        lead_lag=lead_lag,
                        account_summary=account_summary,
                        risk_pct=risk_pct,
                        eff_profile=eff_profile,
                        last_exit_context=last_exit_context,
                    )
                chosen_action, setup_name, setup_score, setup_reasons = self._select_macro_setup(
                    lead_lag, liq, tick_flow, forced_action=req_action, profile=eff_profile
                )
        else:
            is_real_sniper = (
                str(account_summary.get("mode", "")).upper() == "REAL"
                or str(account_summary.get("currency", "")).upper() == "USC"
            )
            if is_real_sniper and req_action is None and liq.get("m5_box_ready"):
                return self._design_walkforward_real_macro_gold(
                    symbol=symbol,
                    tick=tick,
                    tick_flow=tick_flow,
                    liq=liq,
                    lead_lag=lead_lag,
                    account_summary=account_summary,
                    risk_pct=risk_pct,
                    eff_profile=eff_profile,
                    last_exit_context=last_exit_context,
                )
            chosen_action, setup_name, setup_score, setup_reasons = self._select_macro_setup(
                lead_lag, liq, tick_flow, forced_action=req_action, profile=eff_profile
            )
        if not chosen_action:
            return {
                "success": False,
                "symbol": symbol,
                "action": "HOLD",
                "setup_name": setup_name,
                "setup_score": 0,
                "profile": eff_profile,
                "error": setup_reasons[0] if setup_reasons else "Sin divergencia macro accionable.",
            }

        is_buy = chosen_action == "BUY"
        digits = int(tick.get("digits", liq.get("digits", 2)) or 2)
        point = _safe_float(tick.get("point"), _safe_float(liq.get("point"), 0.01))
        pip_sz = _safe_float(tick.get("pip_size")) or get_pip_size(symbol, digits, point)
        spread_price = max(0.0, _safe_float(tick.get("ask")) - _safe_float(tick.get("bid")))
        entry_price = _safe_float(tick.get("ask") if is_buy else tick.get("bid"))
        if entry_price <= 0:
            return {"success": False, "symbol": symbol, "error": "Precio de entrada inválido."}

        # Filtro Anti-Piso / Anti-Techo con excepción de Impulso Macro Fuerte (|Presión| >= 52 + alineación M5)
        range_pos = _safe_float(liq.get("range_pos_pct"), 50.0)
        pressure = _safe_float(lead_lag.get("macro_fair_pressure"), 0.0)
        m5_trend = str(liq.get("m5_trend", "NEUTRAL"))
        strong_macro_breakout = bool(
            req_action is None
            and (
                (is_buy and pressure >= 52.0 and m5_trend == "BULLISH")
                or ((not is_buy) and pressure <= -52.0 and m5_trend == "BEARISH")
            )
        )
        if not is_buy:
            min_sell_pos = 15.0 if strong_macro_breakout else 35.0
            if range_pos < min_sell_pos:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": chosen_action,
                    "setup_name": setup_name,
                    "error": f"Filtro Anti-Piso 6h ({range_pos:.1f}% < {min_sell_pos:.0f}%).",
                }
        else:
            max_buy_pos = 85.0 if strong_macro_breakout else 75.0
            if range_pos > max_buy_pos:
                return {
                    "success": False,
                    "symbol": symbol,
                    "action": chosen_action,
                    "setup_name": setup_name,
                    "error": f"Filtro Anti-Techo 6h ({range_pos:.1f}% > {max_buy_pos:.0f}%).",
                }

        # Escudo Anti-Vela Viva en Contra & Anti-Persecución en Cuenta REAL (impide comprar velas M1 desplomándose o vender pisos agotados)
        is_real_macro = (
            str(account_summary.get("mode", "")).upper() == "REAL"
            or str(account_summary.get("currency", "")).upper() == "USC"
        )
        if req_action is None and is_real_macro:
            atr_m1_chk = max(_safe_float(liq.get("atr_m1"), 1.6), pip_sz * 5.0)
            ema21_m1_chk = _safe_float(liq.get("ema21_m1"), entry_price)
            m1_open_chk = _safe_float(liq.get("m1_last_open"), 0.0)
            m1_hi_chk = _safe_float(liq.get("m1_live_high"), 0.0)
            m1_lo_chk = _safe_float(liq.get("m1_live_low"), 0.0)
            if is_buy:
                if m1_open_chk > 0 and entry_price < (m1_open_chk - 0.30 * atr_m1_chk):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Vela Viva REAL: prohibido COMPRAR mientras la vela M1 actual cae roja ({m1_open_chk:.2f} -> {entry_price:.2f}).",
                    }
                if m1_hi_chk > 0 and (m1_hi_chk - entry_price) >= (0.55 * atr_m1_chk):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Rechazo REAL: vela M1 rechazó techo ({m1_hi_chk:.2f} -> {entry_price:.2f}); esperando absorción.",
                    }
                if not str(setup_name).startswith("FOMC_") and (entry_price - ema21_m1_chk) > (1.25 * atr_m1_chk):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Punta REAL: precio sobreextendido sobre EMA21 M1 (+{(entry_price - ema21_m1_chk):.2f}); esperando pullback.",
                    }
            else:
                if m1_open_chk > 0 and entry_price > (m1_open_chk + 0.30 * atr_m1_chk):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Vela Viva REAL: prohibido VENDER mientras la vela M1 actual sube verde ({m1_open_chk:.2f} -> {entry_price:.2f}).",
                    }
                if m1_lo_chk > 0 and (entry_price - m1_lo_chk) >= (0.55 * atr_m1_chk):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Rebote REAL: vela M1 rebotó desde suelo ({m1_lo_chk:.2f} -> {entry_price:.2f}); esperando rechazo limpio.",
                    }
                if not str(setup_name).startswith("FOMC_") and (ema21_m1_chk - entry_price) > (1.25 * atr_m1_chk):
                    return {
                        "success": False,
                        "symbol": symbol,
                        "action": chosen_action,
                        "setup_name": setup_name,
                        "error": f"Escudo Anti-Piso Extendido REAL: caída ya agotada lejos de EMA21 M1 (-{(ema21_m1_chk - entry_price):.2f}); esperando retroceso.",
                    }

        # Recarga Post-Cierre Francotirador (instantánea: evita recomprar techo tras TP o re-entrar en cuchillo tras SL)
        if req_action is None and isinstance(last_exit_context, dict):
            last_act = str(last_exit_context.get("action") or "").upper()
            last_px = _safe_float(last_exit_context.get("exit_price"), 0.0)
            last_age = _safe_float(last_exit_context.get("age_sec"), 9999.0)
            last_out = str(last_exit_context.get("outcome") or "").upper()
            ema9_m1_px = _safe_float(liq.get("ema9_m1"), entry_price)
            ema21_m1_px = _safe_float(liq.get("ema21_m1"), ema9_m1_px)
            atr_m1_pre = max(_safe_float(liq.get("atr_m1")), pip_sz * 5.0)
            atr_m5_pre = max(_safe_float(liq.get("atr_m5")), atr_m1_pre * 1.5)
            if last_act == chosen_action and last_px > 0:
                # 1) Tras Stop Loss (< 10 min): SIN reloj ciego de 4m -> destraba AL INSTANTE cuando recupera EMA21 M1 + vela cerrada + presión macro / gatillo FOMC
                if last_out == "LOSS" and last_age <= 600.0:
                    fomc_confirmed = str(setup_name or "").startswith("FOMC_")
                    macro_aligned = (is_buy and pressure >= 22.0) or ((not is_buy) and pressure <= -22.0)
                    reclaimed = (
                        (is_buy and entry_price > ema21_m1_px and liq.get("m1_closed_bull") and (macro_aligned or fomc_confirmed))
                        or ((not is_buy) and entry_price < ema21_m1_px and liq.get("m1_closed_bear") and (macro_aligned or fomc_confirmed))
                    )
                    if last_age < 12.0 or not reclaimed:
                        return {
                            "success": False,
                            "symbol": symbol,
                            "action": chosen_action,
                            "setup_name": setup_name,
                            "error": f"Escudo Anti-Revancha post-SL ({int(last_age)}s): esperando giro confirmado sobre EMA21 M1 con respaldo macro.",
                        }
                # 2) Tras Ganancia / TP (< 15 min): prohibido volver a comprar en la punta del techo recién cobrado sin pullback real
                if last_age <= 900.0:
                    if is_buy and entry_price >= (last_px - 0.20 * atr_m5_pre) and entry_price > (ema21_m1_px + 0.25 * atr_m1_pre):
                        return {
                            "success": False,
                            "symbol": symbol,
                            "action": chosen_action,
                            "setup_name": setup_name,
                            "error": f"Escudo Anti-Punta Post-TP: prohibido recomprar techo ({last_px:.2f}) sin pullback a EMA21 M1.",
                        }
                    if (not is_buy) and entry_price <= (last_px + 0.20 * atr_m5_pre) and entry_price < (ema21_m1_px - 0.25 * atr_m1_pre):
                        return {
                            "success": False,
                            "symbol": symbol,
                            "action": chosen_action,
                            "setup_name": setup_name,
                            "error": f"Escudo Anti-Punta Post-TP: prohibido revender piso ({last_px:.2f}) sin rebote a EMA21 M1.",
                        }

        # Diseño Científico del Stop Loss Táctico M5/M1 (48 a 135 pips = $4.80 a $13.50, >= 12x Spread + Anti-StopHunt PDH/PDL)
        atr_m1 = max(_safe_float(liq.get("atr_m1")), pip_sz * 3.0)
        atr_m5 = max(_safe_float(liq.get("atr_m5")), atr_m1 * 1.5)
        broker_stops_dist = max(
            int(tick.get("trade_stops_level", 0) or 0) * point,
            int(tick.get("trade_freeze_level", 0) or 0) * point,
        )
        sl_floor_dist = max(48.0 * pip_sz, 12.0 * spread_price, 1.20 * atr_m1, 0.75 * atr_m5, 1.5 * broker_stops_dist)
        sl_ceil_max_pips = 145.0 if ev_force_runner else 125.0
        sl_ceil_dist = max(sl_floor_dist, min(sl_ceil_max_pips * pip_sz, (1.85 if ev_force_runner else 1.55) * atr_m5))
        buffer = 0.25 * atr_m5 + spread_price

        pdh = _safe_float(liq.get("pdh"), 0.0)
        pdl = _safe_float(liq.get("pdl"), 0.0)
        if is_buy:
            struct_lo = min(_safe_float(liq.get("swing_low_m1"), entry_price), _safe_float(liq.get("swing_low_m5"), entry_price))
            if ev_override_anchor and 0 < ev_override_anchor < entry_price:
                struct_lo = ev_override_anchor
            # Protección Anti-StopHunt (Skill gold-macro-engine #3): si PDL está muy cerca debajo, cubrir detrás de PDL
            if pdl > 0 and 0 < (entry_price - pdl) <= (0.55 * atr_m5):
                struct_lo = min(struct_lo, pdl)
            raw_dist = (entry_price - (struct_lo - buffer)) if struct_lo < entry_price else (1.05 * atr_m5)
            sl_dist = max(sl_floor_dist, min(sl_ceil_dist, raw_dist))
            optimal_sl = round(entry_price - sl_dist, digits)
        else:
            struct_hi = max(_safe_float(liq.get("swing_high_m1"), entry_price), _safe_float(liq.get("swing_high_m5"), entry_price))
            if ev_override_anchor and ev_override_anchor > entry_price:
                struct_hi = ev_override_anchor
            if pdh > 0 and 0 < (pdh - entry_price) <= (0.55 * atr_m5):
                struct_hi = max(struct_hi, pdh)
            raw_dist = ((struct_hi + buffer) - entry_price) if struct_hi > entry_price else (1.05 * atr_m5)
            sl_dist = max(sl_floor_dist, min(sl_ceil_dist, raw_dist))
            optimal_sl = round(entry_price + sl_dist, digits)

        risk_distance = max(abs(entry_price - optimal_sl), point)
        spread_to_sl_ratio = round(spread_price / risk_distance, 3)
        if spread_to_sl_ratio > 0.18:
            return {
                "success": False,
                "symbol": symbol,
                "action": chosen_action,
                "setup_name": setup_name,
                "error": f"Spread excesivo frente al SL táctico ({spread_to_sl_ratio * 100:.1f}% > 18%).",
            }

        macro_h1 = str(liq.get("macro_bias", "NEUTRAL"))
        is_counter_h1 = (is_buy and macro_h1 == "BEARISH") or ((not is_buy) and macro_h1 == "BULLISH")
        is_counter_m5 = (is_buy and m5_trend == "BEARISH") or ((not is_buy) and m5_trend == "BULLISH")
        is_counter_trend = bool((is_counter_h1 or is_counter_m5) and not ev_force_runner)
        eff_adx = _safe_float(liq.get("eff_adx"), 20.0)
        breakeven_trigger_r = 1.15 if is_counter_trend else 1.35

        magnets = liq.get("upper_magnets", []) if is_buy else liq.get("lower_magnets", [])
        nearest_magnet_r = None
        nearest_magnet_label = None
        if magnets:
            m_lvl, m_lbl = magnets[0]
            nearest_magnet_r = round(abs(float(m_lvl) - entry_price) / risk_distance, 2)
            nearest_magnet_label = m_lbl

        # Modo Evento FOMC/CPI Runner (1:3.20+) o Cobro Directo 1:2.10 vs Macro Runner 1:3.10
        if ev_force_runner:
            trade_style = "TREND_RUNNER"
            runner_potential = True
            effective_tp_ratio = round(float(ev_override_tp_ratio or 3.20), 2)
            tp_note = (
                f"Modo Evento FOMC/CPI Runner 1:{effective_tp_ratio:.2f}: "
                f"Break-Even +1.35R, Candado +1.65R en 2.0R -> +2.00R en +2.35R y surf de ola macro"
            )
        elif (not is_counter_trend) and abs(pressure) >= 52.0 and eff_adx >= 25.0 and (nearest_magnet_r is None or nearest_magnet_r >= 2.50):
            trade_style = "TREND_RUNNER"
            runner_potential = True
            effective_tp_ratio = 3.10
            tp_note = f"Macro Runner 1:3.10 (Presión {pressure:+.1f}, ADX {eff_adx:.1f}): Candado +1.65R en 2.0R y +2.00R en +2.35R"
        else:
            trade_style = "DIRECT_1_TO_2"
            runner_potential = False
            effective_tp_ratio = 2.10
            tp_note = "Cobro directo del 100% en 1:2.10 sin parciales intermedios"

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
            engine_source="MACRO_8030",
            liq=liq,
            dxy_context=lead_lag,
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
                "profile": eff_profile,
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

        # Ajuste por comisión RawSpread dentro del techo estricto <= 2.0%
        acct_tag = f"{account_summary.get('name', '')} {account_summary.get('server', '')}".upper()
        curr_spread_pips = _safe_float(tick_flow.get("current_spread_pips"), spread_price / max(pip_sz, point))
        is_raw = any(tok in acct_tag for tok in ("RAW", "ZERO", "ECN")) or curr_spread_pips <= 0.9
        is_usc = str(account_summary.get("currency", "")).upper() == "USC"
        comm_per_lot = (700.0 if is_usc else 7.0) if is_raw else 0.0
        vol_min = float(lot_details.get("volume_min", 0.01) or 0.01)
        vol_step = float(lot_details.get("volume_step", 0.01) or 0.01)
        target_risk_amount = float(lot_details.get("target_risk_amount", balance * eff_risk_pct / 100.0))
        est_commission = round(lot_size * comm_per_lot, 2)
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
            except ValueError:
                break

        lot_details["estimated_commission"] = est_commission
        lot_details["net_risk_with_commission"] = round(float(lot_details.get("actual_risk_amount", 0.0)) + est_commission, 2)

        sl_pips = round(risk_distance / pip_sz, 1) if pip_sz > 0 else 0.0
        return {
            "success": True,
            "symbol": symbol,
            "action": chosen_action,
            "setup_name": setup_name,
            "setup_score": setup_score,
            "setup_reasons": setup_reasons,
            "profile": eff_profile,
            "entry_price": round(entry_price, digits),
            "optimal_sl": optimal_sl,
            "target_1_to_2": target_1_to_2,
            "locked_sl_at_1_2": locked_sl_at_1_2,
            "optimal_tp": optimal_tp,
            "effective_tp_ratio": effective_tp_ratio,
            "trade_style": trade_style,
            "runner_potential": runner_potential,
            "is_counter_trend": is_counter_trend,
            "breakeven_trigger_r": breakeven_trigger_r,
            "sl_pips": sl_pips,
            "spread_to_sl_ratio": spread_to_sl_ratio,
            "nearest_magnet_r": nearest_magnet_r,
            "nearest_magnet_label": nearest_magnet_label,
            "range_pos_pct": range_pos,
            "recommended_lot": lot_size,
            "lot_details": lot_details,
            "tp_note": tp_note,
            "lead_lag_gap_sigma": lead_lag.get("lead_lag_gap_sigma"),
            "macro_fair_pressure": pressure,
            "divergence_state": lead_lag.get("divergence_state"),
            "price_a": liq.get("price_a"),
            "price_b": liq.get("price_b"),
            "magnet_label": liq.get("magnet_label"),
        }


class MacroSniperCommittee:
    """Comité Institucional de 5 Nodos especializado en Arbitraje Macro Lead-Lag de Oro."""

    def __init__(self, risk_pct: float = 2.0):
        self.risk_pct = min(2.0, max(0.25, float(risk_pct)))
        self.risk_guardian = RiskGuardian(risk_per_trade_pct=self.risk_pct)

    def evaluate(
        self,
        symbol: str,
        tick: Optional[Dict[str, Any]],
        lead_lag: Dict[str, Any],
        liq_map: Dict[str, Any],
        entry_plan: Dict[str, Any],
        account: Dict[str, Any],
        open_positions: List[Dict[str, Any]],
        realized_pnl_today: float = 0.0,
        profile: str = "balanced",
    ) -> Dict[str, Any]:
        self.risk_guardian.risk_per_trade_pct = self.risk_pct
        now_str = datetime.now().strftime("%H:%M:%S")
        cfg = SNIPER_PROFILES.get(profile, SNIPER_PROFILES["balanced"])
        min_score = int(cfg["min_score"])

        try:
            roster = get_resolved_roster()
            roles = roster.get("resolved_roles", {})
            bull_model = roles.get("bull_hunter", {}).get("model", "Motor Lead-Lag")
            bear_model = roles.get("bear_critic", {}).get("model", "Abogado Macro")
            risk_model = roles.get("risk_sentinel", {}).get("model", "Python RiskGuardian")
            dir_model = roles.get("supreme_director", {}).get("model", "Director Macro")
        except Exception:
            bull_model = bear_model = dir_model = "Motor Macro Lead-Lag"
            risk_model = "Python RiskGuardian"

        action = str(entry_plan.get("action") or "HOLD").upper()
        if action not in ("BUY", "SELL"):
            action = "HOLD"

        dxy_z3 = _safe_float(lead_lag.get("dxy_z_3m"), 0.0)
        dxy_z5 = _safe_float(lead_lag.get("dxy_z_5m"), 0.0)
        yield_z3 = _safe_float(lead_lag.get("yield_z_3m"), 0.0)
        vix_lvl = _safe_float(lead_lag.get("vix_level"), 16.5)
        vix_reg = str(lead_lag.get("vix_regime", "NORMAL"))
        gap = _safe_float(lead_lag.get("lead_lag_gap_sigma"), 0.0)
        pressure = _safe_float(lead_lag.get("macro_fair_pressure"), 0.0)

        debate_log: List[Dict[str, Any]] = []
        veto_reasons: List[str] = []

        # Nodo 1: DollarBasketNode (Canasta DXY Sintética MT5 + Oficial)
        debate_log.append({
            "timestamp": now_str,
            "agent": "DollarBasketNode",
            "model": bull_model,
            "role": "Canasta DXY Sintética ICE & Dólar",
            "avatar": "💵",
            "sentiment": "BULLISH" if dxy_z3 < -0.3 else ("BEARISH" if dxy_z3 > 0.3 else "NEUTRAL"),
            "text": (
                f"[{bull_model}] Fuente {lead_lag.get('dxy_source')}: DXY Z(3m)={dxy_z3:+.2f}σ, "
                f"Z(5m)={dxy_z5:+.2f}σ ({lead_lag.get('dxy_roc_5m_bps', 0):+.1f} bps/5m)."
            ),
        })

        # Nodo 2: TreasuryYieldNode (Pulso Tasas US10Y / USDJPY & Refugio VIX)
        debate_log.append({
            "timestamp": now_str,
            "agent": "TreasuryYieldNode",
            "model": bull_model,
            "role": "Bonos US10Y / USDJPY & Refugio VIX",
            "avatar": "🏛️",
            "sentiment": "BULLISH" if (yield_z3 < -0.3 or lead_lag.get("safe_haven_active")) else ("BEARISH" if yield_z3 > 0.3 else "NEUTRAL"),
            "text": (
                f"[{bull_model}] Pulso Tasas Z(3m)={yield_z3:+.2f}σ | US10Y {lead_lag.get('us10y_yield_pct', 0):.2f}% "
                f"({lead_lag.get('us10y_change_pct', 0):+.2f}%) | VIX {vix_lvl:.1f} ({vix_reg})."
            ),
        })

        # Nodo 3: LeadLagTrapCritic (Abogado del Diablo Macro)
        if not entry_plan.get("success"):
            veto_reasons.append(entry_plan.get("error") or "Sin ventaja Lead-Lag suficiente.")
        else:
            # Vetar si la presión macro contradice frontalmente la orden propuesta (salvo refugio seguro explícito)
            wf_macro_ok = bool(entry_plan.get("walkforward_m5_validated"))
            shock_lim = 48.0 if wf_macro_ok else 18.0
            if action == "BUY" and pressure <= -shock_lim and not lead_lag.get("safe_haven_active"):
                veto_reasons.append(f"Choque Macro: DXY+Bonos presionan a la baja ({pressure:+.1f}) contra compra en Oro.")
            if action == "SELL" and pressure >= shock_lim:
                veto_reasons.append(f"Choque Macro: DXY+Bonos presionan al alza ({pressure:+.1f}) contra venta en Oro.")
            if not wf_macro_ok and action == "SELL" and lead_lag.get("safe_haven_active") and str(liq_map.get("m5_trend")) == "BULLISH" and _safe_float(liq_map.get("eff_adx")) >= 25.0:
                veto_reasons.append("Escudo Refugio VIX: prohibido vender Oro contra tendencia alcista limpia con VIX en miedo.")

        debate_log.append({
            "timestamp": now_str,
            "agent": "LeadLagTrapCritic",
            "model": bear_model,
            "role": "Auditoría de Divergencia & Trampas",
            "avatar": "🎯",
            "sentiment": "VETO" if veto_reasons else "CLEAR",
            "text": (
                f"[{bear_model}] Brecha Lead-Lag {gap:+.2f}σ | Presión {pressure:+.1f} | Estado {lead_lag.get('divergence_state')}. "
                + ("Sin vetos macro." if not veto_reasons else f"VETO: {' | '.join(veto_reasons)}")
            ),
        })

        # Nodo 4: MacroRiskSentinel (Determinista Python <= 2.0% + Escudo Correlación USD)
        risk_approved = False
        risk_reason = "En espera de setup macro."
        approved_lot = 0.0
        curr_spread = _safe_float((tick or {}).get("spread_pips"), 0.0)
        if entry_plan.get("success") and action in ("BUY", "SELL") and tick:
            from src.core.mt5_connector import MAGIC_NUMBER_MACRO_SNIPER
            risk_approved, risk_reason, approved_lot = self.risk_guardian.validate_opportunity(
                symbol=symbol,
                signal_type=action,
                entry_price=float(entry_plan["entry_price"]),
                sl_price=float(entry_plan["optimal_sl"]),
                tp_price=float(entry_plan["optimal_tp"]),
                account_summary=account,
                open_positions=open_positions,
                current_spread_pips=curr_spread,
                tick_info=tick,
                realized_pnl_today=realized_pnl_today,
                caller_magic=MAGIC_NUMBER_MACRO_SNIPER,
            )
            if risk_approved and entry_plan.get("recommended_lot"):
                approved_lot = min(float(approved_lot), float(entry_plan["recommended_lot"]))
            if not risk_approved:
                veto_reasons.append(risk_reason)

        debate_log.append({
            "timestamp": now_str,
            "agent": "MacroRiskSentinel",
            "model": risk_model,
            "role": "Doble Cerradura <= 2.0% & Escudo USD",
            "avatar": "🛡️",
            "sentiment": "APPROVED" if risk_approved else "HOLD",
            "text": f"[{risk_model}] {risk_reason}",
        })

        # Nodo 5: MacroSniperDirector
        setup_score = int(entry_plan.get("setup_score", 0) or 0)
        macro_bonus = min(14, int(abs(pressure) * 0.16 + abs(gap) * 3.0))
        raw_score = min(100, setup_score + macro_bonus - 4) if entry_plan.get("success") else 40
        if veto_reasons:
            raw_score = min(raw_score, 56)

        approved = bool(
            action in ("BUY", "SELL")
            and entry_plan.get("success")
            and risk_approved
            and not veto_reasons
            and raw_score >= min_score
        )
        verdict = action if approved else "HOLD"
        if approved:
            summary = (
                f"[{dir_model}] DISPARO MACRO APROBADO: {action} {symbol} ({raw_score}/100 · Lote {approved_lot} <= {self.risk_pct:.2f}%). "
                f"Setup {entry_plan.get('setup_name')} | Brecha {gap:+.2f}σ | {entry_plan.get('tp_note')}."
            )
        else:
            why = veto_reasons[0] if veto_reasons else f"Score {raw_score}/100 < {min_score}."
            summary = f"[{dir_model}] EN ESPERA (HOLD): {why}"

        debate_log.append({
            "timestamp": now_str,
            "agent": "MacroSniperDirector",
            "model": dir_model,
            "role": "Decisión Ejecutiva Francotirador Macro",
            "avatar": "👑",
            "sentiment": "APPROVED" if approved else "HOLD",
            "text": summary,
        })

        return {
            "symbol": symbol,
            "verdict": verdict,
            "proposed_action": action,
            "approved": approved,
            "macro_score": raw_score,
            "risk_approved": risk_approved,
            "approved_lot": approved_lot,
            "risk_reason": risk_reason,
            "veto_reasons": veto_reasons,
            "executive_summary": summary,
            "debate": debate_log,
        }
