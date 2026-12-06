"""
Gold Macro Engine — Radiografía profunda DXY + US10Y + VIX + Noticias para XAUUSD,
cruzada con la estructura técnica de data/live_state.json sin prohibiciones rígidas por noticias.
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
from typing import Any, Dict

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

from src.core.macro_news_engine import MacroNewsEngine
from src.core.market_heatmap import detect_market_session

LIVE_STATE_PATH = ROOT / "data" / "live_state.json"


def load_live_state() -> Dict[str, Any]:
    try:
        if LIVE_STATE_PATH.exists():
            data = json.loads(LIVE_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _has_live_macro_prices(snap: Dict[str, Any]) -> bool:
    if not isinstance(snap, dict):
        return False
    dxy_p = float((snap.get("dxy") or {}).get("price", 0.0) or 0.0)
    tnx_p = float((snap.get("us10y") or {}).get("yield_pct", 0.0) or 0.0)
    vix_p = float((snap.get("vix") or {}).get("level", 0.0) or 0.0)
    return (dxy_p > 0) or (tnx_p > 0) or (vix_p > 0)


def analyze_gold_macro(symbol: str = "XAUUSD", offline: bool = False) -> Dict[str, Any]:
    sym = (symbol or "XAUUSD").upper().strip()
    state = load_live_state()
    session = detect_market_session()

    cached_macro = state.get("macro_snapshot") if isinstance(state.get("macro_snapshot"), dict) else {}
    macro_snap: Dict[str, Any] = {}
    data_source = "live_state.json (offline)"

    if not offline:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                engine = MacroNewsEngine()
                live_snap = engine.get_macro_snapshot(sym)
            if _has_live_macro_prices(live_snap):
                macro_snap = live_snap
                data_source = "MacroNewsEngine (en vivo) + live_state.json"
            elif cached_macro:
                macro_snap = dict(cached_macro)
                data_source = "live_state.json (fallback: feed en vivo sin cotizaciones)"
            else:
                macro_snap = live_snap
                data_source = "MacroNewsEngine (parcial)"
        except Exception as exc:
            macro_snap = dict(cached_macro)
            data_source = f"live_state.json (fallback por error de red: {exc})"
    else:
        macro_snap = dict(cached_macro)

    # Extraer estado técnico de XAUUSD desde live_state.json
    entry_plan = (state.get("entry_plans") or {}).get("XAUUSD") or {}
    scanned_gold = next(
        (
            m
            for m in (state.get("scanned_markets") or [])
            if str(m.get("symbol", "")).upper().startswith("XAU")
        ),
        {},
    )

    dxy = macro_snap.get("dxy") or {}
    us10y = macro_snap.get("us10y") or {}
    vix = macro_snap.get("vix") or {}
    news = macro_snap.get("news") or {}

    macro_bias = str(macro_snap.get("macro_bias_for_gold", "NEUTRAL")).upper()
    macro_score = int(macro_snap.get("macro_score_for_gold", 0) or 0)
    tech_bias = str(entry_plan.get("macro_bias") or scanned_gold.get("macro_trend") or "DESCONOCIDO").upper()
    plan_action = str(entry_plan.get("action") or scanned_gold.get("signal") or "HOLD").upper()

    # Diagnóstico de alineación y divergencia (sin prohibiciones rígidas)
    if macro_bias in ("BULLISH", "BEARISH") and tech_bias in ("BULLISH", "BEARISH"):
        if macro_bias == tech_bias:
            alignment_status = "CONFLUENTE_MACRO_PRECIO"
            alignment_note = (
                f"Alineación limpia: la macro ({macro_bias}, score {macro_score:+d}) respalda "
                f"la estructura técnica H1 ({tech_bias}) de {sym}."
            )
        else:
            alignment_status = "DIVERGENCIA_MACRO_VS_PRECIO"
            alignment_note = (
                f"Divergencia activa: macro sugiere {macro_bias} ({macro_score:+d}) pero la estructura técnica "
                f"H1 marca {tech_bias}. Priorizar lectura real de flujo Precio A -> Precio B y liquidez antes de decidir."
            )
    else:
        alignment_status = "NEUTRAL_O_INCOMPLETO"
        alignment_note = (
            f"Macro en {macro_bias} ({macro_score:+d}) frente a estructura técnica {tech_bias}. "
            "Buscar gatillo claro en estructura intradía y liquidez."
        )

    safe_haven_active = str(vix.get("regime", "")).upper() == "FEAR_SAFE_HAVEN"
    news_status = str(news.get("status", "CLEAR")).upper()
    news_guidance = (
        "Regla Oro Nexus: las noticias y picos de volatilidad NO vetan automáticamente XAUUSD. "
        "Evaluar spread actual, absorción post-dato y dirección real del impulso."
    )

    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "live_state_last_update": state.get("last_update"),
        "data_source": data_source,
        "symbol": sym,
        "session": session,
        "macro_drivers": {
            "dxy": dxy,
            "us10y": us10y,
            "vix": vix,
            "safe_haven_regime_active": safe_haven_active,
        },
        "news_context": {
            "calendar_status": news_status,
            "headline_summary": news.get("headline_summary", ""),
            "high_impact_events": news.get("high_impact_events", []),
            "gold_news_policy": "NO_AUTO_VETO",
            "guidance": news_guidance,
        },
        "macro_score_for_gold": macro_score,
        "macro_bias_for_gold": macro_bias,
        "symbol_macro_alignment": macro_snap.get("symbol_macro_alignment", ""),
        "gold_market_state": {
            "broker_symbol": entry_plan.get("symbol") or scanned_gold.get("broker_symbol"),
            "current_price": scanned_gold.get("current_price") or entry_plan.get("entry_price"),
            "tech_macro_bias_h1": tech_bias,
            "entry_plan_action": plan_action,
            "price_a": entry_plan.get("price_a"),
            "price_b": entry_plan.get("price_b"),
            "optimal_sl": entry_plan.get("optimal_sl") or scanned_gold.get("sl_price"),
            "target_1_to_2": entry_plan.get("target_1_to_2"),
            "optimal_tp": entry_plan.get("optimal_tp") or scanned_gold.get("tp_price"),
            "atr_m15": entry_plan.get("atr_m15") or scanned_gold.get("atr"),
            "rsi_m15": entry_plan.get("rsi_m15") or scanned_gold.get("rsi"),
            "spread_pips": scanned_gold.get("spread_pips"),
            "entry_quality_score": entry_plan.get("entry_quality_score") or scanned_gold.get("score"),
        },
        "divergence_diagnostics": {
            "price_vs_macro_alignment": alignment_status,
            "interpretation": alignment_note,
            "dxy_vs_us10y_agreement": (
                dxy.get("gold_effect") == us10y.get("gold_effect")
                and dxy.get("gold_effect") in ("BULLISH", "BEARISH")
            ),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Gold Macro Engine — Radiografía DXY + US10Y + VIX + Noticias para XAUUSD.")
    parser.add_argument("--symbol", default="XAUUSD", help="Símbolo de metal/Oro a consultar (por defecto XAUUSD).")
    parser.add_argument("--offline", action="store_true", help="Usar únicamente data/live_state.json sin llamadas de red.")
    args = parser.parse_args()

    result = analyze_gold_macro(symbol=args.symbol, offline=args.offline)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
