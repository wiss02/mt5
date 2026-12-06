"""
Script ejecutable de la Skill `dynamic-sl-tp-architect`:
Calcula en vivo sobre MT5 el Stop Loss estructural, el Take Profit adaptativo basado en
imanes de liquidez (PDH/PDL, POC, FVG, Swings H1/M15/M5), el lotaje exacto al 2.0%
y la escalera completa de protección y alargamiento de ganancias.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.mt5_connector import MT5Connector
from src.core.risk_calculator import RiskCalculator
from src.core.market_heatmap import compute_liquidity_and_regime


def main() -> None:
    parser = argparse.ArgumentParser(description="Arquitecto Dinámico de SL, TP y Runner 2%")
    parser.add_argument("--symbol", default="XAUUSD", help="Símbolo a evaluar (ej. XAUUSD, NAS100, USOIL)")
    parser.add_argument("--action", default="AUTO", help="BUY, SELL o AUTO")
    parser.add_argument("--mode", default=None, help="DEMO o REAL (opcional)")
    args = parser.parse_args()

    conn = MT5Connector(active_mode=args.mode or "DEMO")
    if not conn.connect():
        print(json.dumps({"success": False, "error": conn.last_error_message or "MT5 desconectado"}, ensure_ascii=False))
        return

    try:
        rc = RiskCalculator(risk_pct=2.0)
        resolved = rc.resolve_symbol(args.symbol) or args.symbol
        acct = conn.get_account_summary()
        tick = conn.get_symbol_tick(resolved)
        df_h1 = conn.get_ohlcv(resolved, "H1", 100)
        df_m15 = conn.get_ohlcv(resolved, "M15", 100)
        df_m5 = conn.get_ohlcv(resolved, "M5", 100)
        digits = int(tick.get("digits", 2)) if tick else 2
        liq = compute_liquidity_and_regime(args.symbol, df_h1, df_m15, digits=digits)

        req_action = None if args.action.upper() == "AUTO" else args.action.upper()
        plan = rc.analyze_optimal_entry(
            connector=conn,
            symbol=resolved,
            action=req_action,
            account_balance=float(acct.get("balance", 0.0) or 0.0),
            risk_pct=2.0,
            tp_ratio=3.0,
            liquidity_context=liq,
            preloaded_frames={"h1": df_h1, "m15": df_m15, "m5": df_m5},
            preloaded_tick=tick,
        )
        output = {
            "account": {
                "mode": acct.get("mode"),
                "currency": acct.get("currency"),
                "balance": acct.get("balance"),
            },
            "liquidity_map": liq,
            "architect_plan": plan,
        }
        print(json.dumps(output, indent=2, ensure_ascii=False))
    finally:
        conn.disconnect()


if __name__ == "__main__":
    main()
