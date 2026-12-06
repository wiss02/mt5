"""
SMC Liquidity Lens — Radiografía cuantitativa de liquidez institucional,
régimen de mercado, abanico EMA 9/21/50 y trayectoria Precio A -> Precio B.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[4]
if not (ROOT / "src").exists():
    for parent in Path(__file__).resolve().parents:
        if (parent / "src").exists():
            ROOT = parent
            break
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import pandas as pd
import ta

from src.core.market_heatmap import compute_liquidity_and_regime, detect_market_session
from src.core.mt5_connector import MT5Connector
from src.core.risk_calculator import RiskCalculator
from src.core.structure_change import analyze_quote_structure

LIVE_STATE_PATH = ROOT / "data" / "live_state.json"

CANONICAL_ALIASES = {
    "GOLD": "XAUUSD",
    "XAUUSD": "XAUUSD",
    "USTEC": "NAS100",
    "US100": "NAS100",
    "NDX100": "NAS100",
    "NAS100": "NAS100",
    "XTIUSD": "USOIL",
    "USOUSD": "USOIL",
    "WTI": "USOIL",
    "CL-OIL": "USOIL",
    "USOIL": "USOIL",
}

YF_SYMBOL_MAP = {
    "XAUUSD": ("GC=F", 2),
    "NAS100": ("NQ=F", 2),
    "USOIL": ("CL=F", 3),
    "EURUSD": ("EURUSD=X", 5),
    "GBPUSD": ("GBPUSD=X", 5),
    "USDJPY": ("JPY=X", 3),
    "BTCUSD": ("BTC-USD", 2),
}


def normalize_symbol(raw: str) -> str:
    s = (raw or "").upper().strip()
    for suf in (".SC", ".R", ".M", ".PRO", ".ECN", "+"):
        if len(s) > 5 and s.endswith(suf):
            s = s[: -len(suf)]
            break
    if len(s) > 6 and s.endswith("M"):
        s = s[:-1]
    return CANONICAL_ALIASES.get(s, s)


def load_live_state() -> Dict[str, Any]:
    try:
        if LIVE_STATE_PATH.exists():
            data = json.loads(LIVE_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def compute_ema_fan(df_m15: Optional[pd.DataFrame], df_h1: Optional[pd.DataFrame], digits: int) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ema9_m15": None,
        "ema21_m15": None,
        "ema50_m15": None,
        "fan_alignment_m15": "DESCONOCIDO",
        "price_vs_ema50_h1": "DESCONOCIDO",
        "ema50_h1": None,
    }
    if df_m15 is not None and len(df_m15) >= 25:
        close = df_m15["close"].astype(float)
        ema9 = float(ta.trend.ema_indicator(close, window=9).iloc[-1])
        ema21 = float(ta.trend.ema_indicator(close, window=21).iloc[-1])
        ema50 = float(ta.trend.ema_indicator(close, window=50).iloc[-1]) if len(close) >= 50 else ema21
        curr = float(close.iloc[-1])
        if ema9 > ema21 > ema50 and curr >= ema9:
            align = "ABANICO_ALCISTA_FUERTE"
        elif ema9 > ema21 > ema50:
            align = "ABANICO_ALCISTA"
        elif ema9 < ema21 < ema50 and curr <= ema9:
            align = "ABANICO_BAJISTA_FUERTE"
        elif ema9 < ema21 < ema50:
            align = "ABANICO_BAJISTA"
        else:
            align = "ABANICO_CRUZADO_TRANSICION"
        out.update(
            {
                "ema9_m15": round(ema9, digits),
                "ema21_m15": round(ema21, digits),
                "ema50_m15": round(ema50, digits),
                "fan_alignment_m15": align,
            }
        )

    if df_h1 is not None and len(df_h1) >= 50:
        close_h1 = df_h1["close"].astype(float)
        ema50_h1 = float(ta.trend.ema_indicator(close_h1, window=50).iloc[-1])
        curr_h1 = float(close_h1.iloc[-1])
        out["ema50_h1"] = round(ema50_h1, digits)
        out["price_vs_ema50_h1"] = "ENCIMA_ALCISTA" if curr_h1 > ema50_h1 else ("DEBAJO_BAJISTA" if curr_h1 < ema50_h1 else "NEUTRAL")

    return out


def fetch_yf_ohlcv(base_sym: str) -> tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], int]:
    yf_meta = YF_SYMBOL_MAP.get(base_sym)
    if not yf_meta:
        return None, None, 2
    ticker, digits = yf_meta
    try:
        import yfinance as yf

        with contextlib.redirect_stdout(io.StringIO()):
            tk = yf.Ticker(ticker)
            h1 = tk.history(period="5d", interval="60m", auto_adjust=False)
            m15 = tk.history(period="5d", interval="15m", auto_adjust=False)

        def _norm(df: pd.DataFrame) -> Optional[pd.DataFrame]:
            if df is None or df.empty:
                return None
            out = df.rename(
                columns={
                    "Open": "open",
                    "High": "high",
                    "Low": "low",
                    "Close": "close",
                    "Volume": "tick_volume",
                }
            ).copy()
            if "tick_volume" not in out.columns:
                out["tick_volume"] = 1.0
            out["tick_volume"] = out["tick_volume"].fillna(1.0).replace(0, 1.0)
            return out[["open", "high", "low", "close", "tick_volume"]].dropna()

        return _norm(h1), _norm(m15), digits
    except Exception:
        return None, None, digits


def run_market_lens(symbol: str, live: bool = False, use_yf: bool = False, mode: Optional[str] = None) -> Dict[str, Any]:
    base_sym = normalize_symbol(symbol)
    state = load_live_state()
    snapshot_mode = str(state.get("mode") or (state.get("account") or {}).get("mode") or "").upper()
    target_mode = (mode or snapshot_mode or "DEMO").upper()
    if snapshot_mode != target_mode:
        state = {}
    session = detect_market_session()

    entry_plans = state.get("entry_plans") or {}
    plan = entry_plans.get(base_sym) or entry_plans.get(symbol.upper()) or {}
    if str(plan.get("account_mode") or target_mode).upper() != target_mode:
        plan = {}
    scanned = next(
        (
            item
            for item in (state.get("scanned_markets") or [])
            if str(item.get("account_mode") or target_mode).upper() == target_mode
            and base_sym in (normalize_symbol(item.get("symbol")), normalize_symbol(item.get("broker_symbol")))
        ),
        {},
    )
    heatmap_asset = next(
        (
            item
            for item in ((state.get("heatmap") or {}).get("assets") or [])
            if normalize_symbol(item.get("symbol", "")) == base_sym
        ),
        {},
    )

    data_source = "live_state.json" if state else "SIN_INSTANTANEA"
    structure_change = scanned.get("structure_change") or plan.get("structure_change")
    spread_atr_pct = scanned.get("spread_atr_pct")
    if spread_atr_pct is None:
        spread_atr_pct = plan.get("spread_atr_pct")
    broker_symbol = plan.get("symbol") or scanned.get("broker_symbol") or symbol
    live_error: Optional[str] = None
    liquidity_info: Dict[str, Any] = dict(heatmap_asset) if heatmap_asset else {}
    ema_fan: Dict[str, Any] = {
        "ema9_m15": None,
        "ema21_m15": None,
        "ema50_m15": None,
        "fan_alignment_m15": "SIN_VELAS_OHLCV_EN_LIVE_STATE",
        "ema50_h1": None,
        "price_vs_ema50_h1": plan.get("macro_bias") or scanned.get("macro_trend") or "DESCONOCIDO",
    }

    df_h1: Optional[pd.DataFrame] = None
    df_m15: Optional[pd.DataFrame] = None
    digits = 2

    if live:
        connector = MT5Connector(active_mode=target_mode)
        buf = io.StringIO()
        connected = False
        try:
            with contextlib.redirect_stdout(buf):
                connected = connector.connect(mode=target_mode)
            if connected:
                rc = RiskCalculator()
                resolved = rc.resolve_symbol(symbol) or rc.resolve_symbol(base_sym) or symbol
                broker_symbol = resolved
                tick = connector.get_symbol_tick(resolved)
                digits = int(tick.get("digits", 2)) if tick else 2
                df_h1 = connector.get_ohlcv(resolved, timeframe="H1", count=80)
                df_m15 = connector.get_ohlcv(resolved, timeframe="M15", count=100)
                df_m5 = connector.get_ohlcv(resolved, timeframe="M5", count=100)
                observation = analyze_quote_structure(df_m15, df_m5, tick)
                structure_change = observation["structure"]
                spread_atr_pct = observation["spread_atr_pct"]
                data_source = f"MT5_LIVE ({target_mode})"
                if df_m15 is not None and "volume" in df_m15.columns and "tick_volume" not in df_m15.columns:
                    df_m15 = df_m15.copy()
                    df_m15["tick_volume"] = df_m15["volume"]
                if df_m15 is not None and len(df_m15) >= 35:
                    liquidity_info = compute_liquidity_and_regime(base_sym, df_h1, df_m15, digits=digits)
                    ema_fan = compute_ema_fan(df_m15, df_h1, digits=digits)
                    if not plan:
                        acct = connector.get_account_summary()
                        live_plan = rc.analyze_optimal_entry(
                            connector,
                            resolved,
                            account_balance=float(acct.get("balance", 0.0) or 0.0),
                        )
                        if live_plan.get("success"):
                            plan = live_plan
                else:
                    live_error = f"MT5 conectado ({target_mode}), pero velas M15 insuficientes para {resolved}."
            else:
                live_error = connector.last_error_message or f"No se pudo conectar a MT5 ({target_mode})."
        except Exception as exc:
            live_error = f"Excepción conectando a MT5: {exc}"
        finally:
            if connected:
                with contextlib.redirect_stdout(io.StringIO()):
                    connector.disconnect()

    if use_yf and df_m15 is None:
        df_h1, df_m15, digits = fetch_yf_ohlcv(base_sym)
        if df_m15 is not None and len(df_m15) >= 35:
            liquidity_info = compute_liquidity_and_regime(base_sym, df_h1, df_m15, digits=digits)
            ema_fan = compute_ema_fan(df_m15, df_h1, digits=digits)
            data_source = f"yfinance ({YF_SYMBOL_MAP[base_sym][0]})" + (" + live_state.json" if state else "")

    price_a = plan.get("price_a")
    price_b = plan.get("price_b")
    curr_price = liquidity_info.get("price") or scanned.get("current_price") or plan.get("entry_price")
    if (price_a is None or price_b is None) and df_m15 is not None and len(df_m15) >= 12:
        swing_low = round(float(df_m15["low"].iloc[-12:].min()), digits)
        swing_high = round(float(df_m15["high"].iloc[-12:].max()), digits)
        is_bear = ema_fan.get("fan_alignment_m15", "").startswith("ABANICO_BAJISTA")
        price_a = swing_high if is_bear else swing_low
        price_b = swing_low if is_bear else swing_high

    liquidity_map = {
        "pdh": liquidity_info.get("pdh"),
        "pdl": liquidity_info.get("pdl"),
        "asia_high": liquidity_info.get("asia_high"),
        "asia_low": liquidity_info.get("asia_low"),
        "poc": liquidity_info.get("poc"),
        "nearest_liquidity_magnet": liquidity_info.get("nearest_liquidity_magnet"),
        "dist_pdh_atr": liquidity_info.get("dist_pdh_atr"),
        "dist_pdl_atr": liquidity_info.get("dist_pdl_atr"),
        "fvg": liquidity_info.get("fvg", []),
        "ohlcv_computed": bool(liquidity_info.get("pdh") is not None),
    }

    market_regime = {
        "regime": liquidity_info.get("regime", "SOLO_LIVE_STATE"),
        "regime_es": liquidity_info.get(
            "regime_es",
            f"Sesgo H1 {plan.get('macro_bias_es') or scanned.get('macro_trend') or 'N/D'} (usa --live o --yf para cálculo de ADX/POC/FVG en velas)",
        ),
        "adx": liquidity_info.get("adx"),
        "volatility_ratio": liquidity_info.get("volatility_ratio"),
        "heat_score": liquidity_info.get("heat_score"),
        "change_3h_pct": liquidity_info.get("change_3h_pct"),
    }

    notes = list(plan.get("quality_notes") or [])
    for reason in scanned.get("reasons") or []:
        if reason not in notes:
            notes.append(reason)
    if live_error:
        notes.append(f"Aviso conexión en vivo: {live_error}")
    if not liquidity_map["ohlcv_computed"]:
        notes.append(
            "Los niveles PDH/PDL, Asia Range, Volume POC, FVG y EMA 9/21/50 requieren velas OHLCV: "
            "ejecuta con --live (MT5) o --yf (yfinance) cuando necesites el cálculo intradía completo."
        )

    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "live_state_last_update": state.get("last_update"),
        "data_source": data_source,
        "account_mode": target_mode,
        "symbol": base_sym,
        "broker_symbol": broker_symbol,
        "is_oil_sell_only": RiskCalculator.is_oil_symbol(base_sym),
        "session": session,
        "structure_change": structure_change,
        "spread_atr_pct": spread_atr_pct,
        "price_structure": {
            "current_price": curr_price,
            "price_a": price_a,
            "price_b": price_b,
            "trajectory": f"Precio A ({price_a}) -> Precio B ({price_b})" if price_a is not None and price_b is not None else "N/D",
            "suggested_action": plan.get("action") or scanned.get("signal"),
            "trade_style": plan.get("trade_style", "WITH_TREND_SWING"),
            "range_pos_pct": plan.get("range_pos_pct") if plan.get("range_pos_pct") is not None else scanned.get("range_pos_pct"),
            "range_low_6h": plan.get("range_low_6h") or scanned.get("range_low_6h"),
            "range_high_6h": plan.get("range_high_6h") or scanned.get("range_high_6h"),
            "dist_ema21_atr": plan.get("dist_ema21_atr") if plan.get("dist_ema21_atr") is not None else scanned.get("dist_ema21_atr"),
            "optimal_sl": plan.get("optimal_sl") or scanned.get("sl_price"),
            "target_1_to_2": plan.get("target_1_to_2"),
            "locked_profit_sl_at_1_2": plan.get("locked_profit_sl_at_1_2"),
            "optimal_tp": plan.get("optimal_tp") or scanned.get("tp_price"),
            "atr_m15": plan.get("atr_m15") or scanned.get("atr"),
            "atr_m5": plan.get("atr_m5"),
            "rsi_m15": plan.get("rsi_m15") or scanned.get("rsi"),
            "spread_pips": scanned.get("spread_pips"),
            "entry_quality_score": plan.get("entry_quality_score") or scanned.get("score"),
        },
        "ema_fan": ema_fan,
        "liquidity_map": liquidity_map,
        "market_regime": market_regime,
        "analytical_notes": notes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="SMC Liquidity Lens — Mapa de liquidez y régimen institucional.")
    parser.add_argument("--symbol", default="XAUUSD", help="Símbolo a analizar (ej. XAUUSD, NAS100, USOIL, EURUSD).")
    parser.add_argument("--live", action="store_true", help="Conectar limpiamente a MT5 para velas OHLCV en vivo.")
    parser.add_argument("--yf", action="store_true", help="Usar velas OHLCV de yfinance como respaldo si MT5 no está conectado.")
    parser.add_argument("--mode", default=None, choices=["DEMO", "REAL"], help="Cuenta objetivo para la instantánea y para --live.")
    args = parser.parse_args()

    result = run_market_lens(symbol=args.symbol, live=args.live, use_yf=args.yf, mode=args.mode)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
