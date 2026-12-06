"""
Nasdaq & Oil Desk — Mapa de calor de los 7 Magníficos (NAS100) + contexto de
NAS100 y USOIL desde data/live_state.json reforzando la regla Petróleo SOLO VENTA.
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

from src.core.market_heatmap import MarketHeatmapEngine, detect_market_session
from src.core.risk_calculator import RiskCalculator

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


def _extract_asset(state: Dict[str, Any], canonical: str, aliases: tuple[str, ...]) -> Dict[str, Any]:
    entry_plans = state.get("entry_plans") or {}
    plan = entry_plans.get(canonical) or {}
    if not plan:
        for k, v in entry_plans.items():
            if any(a in str(k).upper() for a in aliases):
                plan = v
                break

    scanned = next(
        (
            m
            for m in (state.get("scanned_markets") or [])
            if any(
                a in str(m.get("symbol", "")).upper() or a in str(m.get("broker_symbol", "")).upper()
                for a in aliases
            )
        ),
        {},
    )
    return {"entry_plan": plan, "scanned": scanned}


def build_nasdaq_oil_context(asset: str = "ALL", offline: bool = False) -> Dict[str, Any]:
    target = (asset or "ALL").upper().strip()
    state = load_live_state()
    session = detect_market_session()
    macro_ctx = state.get("macro_snapshot") if isinstance(state.get("macro_snapshot"), dict) else {}

    nasdaq_heatmap: Optional[Dict[str, Any]] = None
    heatmap_source = "omitido"

    if target in ("ALL", "NAS100"):
        cached_tech = (state.get("heatmap") or {}).get("nasdaq_tech")
        if offline:
            nasdaq_heatmap = cached_tech or {
                "bias": "OFFLINE",
                "bias_es": "Modo offline: ejecuta sin --offline para consultar los 7 Magníficos en vivo",
                "weighted_change_pct": 0.0,
                "advancers": 0,
                "decliners": 0,
                "tiles": [],
            }
            heatmap_source = "live_state.json (offline)"
        else:
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    nasdaq_heatmap = MarketHeatmapEngine().get_nasdaq_tech_heatmap()
                heatmap_source = "MarketHeatmapEngine (yfinance en vivo)"
            except Exception as exc:
                nasdaq_heatmap = cached_tech or {"error": str(exc), "tiles": []}
                heatmap_source = f"fallback por error: {exc}"

    output: Dict[str, Any] = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "live_state_last_update": state.get("last_update"),
        "asset_filter": target,
        "session": session,
        "macro_backdrop": {
            "vix": macro_ctx.get("vix"),
            "us10y": macro_ctx.get("us10y"),
            "dxy": macro_ctx.get("dxy"),
            "news_status": (macro_ctx.get("news") or {}).get("status"),
            "headline_summary": (macro_ctx.get("news") or {}).get("headline_summary"),
        },
    }

    if target in ("ALL", "NAS100"):
        nas_raw = _extract_asset(state, "NAS100", ("NAS100", "USTEC", "US100", "NDX"))
        plan = nas_raw["entry_plan"]
        scanned = nas_raw["scanned"]

        tech_bias = str((nasdaq_heatmap or {}).get("bias", "DESCONOCIDO")).upper()
        nas_macro = str(plan.get("macro_bias") or scanned.get("macro_trend") or "DESCONOCIDO").upper()
        if (tech_bias == "ALCISTA_TECH" and nas_macro == "BULLISH") or (
            tech_bias == "BAJISTA_TECH" and nas_macro == "BEARISH"
        ):
            nas_alignment = "CONFLUENTE_BIG_TECH_Y_PRECIO"
        elif tech_bias in ("ALCISTA_TECH", "BAJISTA_TECH") and nas_macro in ("BULLISH", "BEARISH"):
            nas_alignment = "DIVERGENCIA_BIG_TECH_VS_PRECIO"
        else:
            nas_alignment = "ROTACION_O_NEUTRAL"

        output["nasdaq_tech_heatmap_source"] = heatmap_source
        output["nasdaq_tech_heatmap"] = nasdaq_heatmap
        output["nas100_desk"] = {
            "symbol": "NAS100",
            "broker_symbol": plan.get("symbol") or scanned.get("broker_symbol"),
            "current_price": scanned.get("current_price") or plan.get("entry_price"),
            "macro_bias_h1": nas_macro,
            "plan_action": plan.get("action") or scanned.get("signal"),
            "price_a": plan.get("price_a"),
            "price_b": plan.get("price_b"),
            "optimal_sl": plan.get("optimal_sl") or scanned.get("sl_price"),
            "target_1_to_2": plan.get("target_1_to_2"),
            "locked_profit_sl_at_1_2": plan.get("locked_profit_sl_at_1_2"),
            "optimal_tp": plan.get("optimal_tp") or scanned.get("tp_price"),
            "atr_m15": plan.get("atr_m15") or scanned.get("atr"),
            "rsi_m15": plan.get("rsi_m15") or scanned.get("rsi"),
            "spread_pips": scanned.get("spread_pips"),
            "entry_quality_score": plan.get("entry_quality_score") or scanned.get("score"),
            "backtest": plan.get("backtest"),
            "heatmap_vs_price_alignment": nas_alignment,
            "quality_notes": plan.get("quality_notes") or scanned.get("reasons") or [],
        }

    if target in ("ALL", "USOIL"):
        oil_raw = _extract_asset(state, "USOIL", ("USOIL", "USOUSD", "XTIUSD", "WTI", "CL-OIL"))
        plan = oil_raw["entry_plan"]
        scanned = oil_raw["scanned"]
        oil_macro = str(plan.get("macro_bias") or scanned.get("macro_trend") or "DESCONOCIDO").upper()
        broker_sym = plan.get("symbol") or scanned.get("broker_symbol") or "USOIL"

        sell_timing_note = (
            "H1 sigue ALCISTA: NO comprar bajo ninguna circunstancia; esperar rechazo de techo (Upthrust/resistencia) "
            "y confirmación bajista bajo EMA 21 antes de ejecutar SELL."
            if oil_macro == "BULLISH"
            else "Estructura compatible con seguimiento bajista: validar rechazo en zona de oferta y ratio >= 1:2 para SELL."
        )

        oil_range_pct = plan.get("range_pos_pct") if plan.get("range_pos_pct") is not None else scanned.get("range_pos_pct")
        oil_dist_ema = plan.get("dist_ema21_atr") if plan.get("dist_ema21_atr") is not None else scanned.get("dist_ema21_atr")
        anti_floor_ok = True if oil_range_pct is None else (float(oil_range_pct) >= 45.0)

        output["usoil_desk"] = {
            "symbol": "USOIL",
            "broker_symbol": broker_sym,
            "verified_oil_instrument": RiskCalculator.is_oil_symbol(broker_sym),
            "policy": {
                "mode": "SELL_ONLY",
                "buy_prohibited": True,
                "allowed_actions": ["SELL"],
                "min_range_pos_pct_for_sell": 45.0,
                "anti_floor_passed": anti_floor_ok,
                "rule_summary": "REGLA INQUEBRANTABLE NEXUS: Petróleo = SOLO VENTA en zona alta (range_6h >= 45%) con rechazo de techo.",
            },
            "current_price": scanned.get("current_price") or plan.get("entry_price"),
            "range_pos_pct": oil_range_pct,
            "dist_ema21_atr": oil_dist_ema,
            "macro_bias_h1": oil_macro,
            "plan_action": "SELL",
            "price_a": plan.get("price_a"),
            "price_b": plan.get("price_b"),
            "optimal_sl": plan.get("optimal_sl") or scanned.get("sl_price"),
            "target_1_to_2": plan.get("target_1_to_2"),
            "locked_profit_sl_at_1_2": plan.get("locked_profit_sl_at_1_2"),
            "optimal_tp": plan.get("optimal_tp") or scanned.get("tp_price"),
            "atr_m15": plan.get("atr_m15") or scanned.get("atr"),
            "rsi_m15": plan.get("rsi_m15") or scanned.get("rsi"),
            "spread_pips": scanned.get("spread_pips"),
            "entry_quality_score": plan.get("entry_quality_score") or scanned.get("score"),
            "backtest": plan.get("backtest"),
            "sell_timing_assessment": sell_timing_note,
            "quality_notes": plan.get("quality_notes") or scanned.get("reasons") or [],
        }

    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Nasdaq & Oil Desk — 7 Magníficos + contexto NAS100 y USOIL (Solo Venta).")
    parser.add_argument("--asset", default="ALL", choices=["ALL", "NAS100", "USOIL"], help="Activo a consultar.")
    parser.add_argument("--offline", action="store_true", help="Evitar llamadas externas de red y leer solo live_state.json.")
    args = parser.parse_args()

    result = build_nasdaq_oil_context(asset=args.asset, offline=args.offline)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
