"""
Duelo Cara a Cara (48h · 4 Regímenes de Oro):
Compara el desempeño real de `v4+ Institutional Pro (Reconstruido Nexus · Puerto 8040)`
incluyendo su Pirámide de Riesgo Cero (Capa 1 -> Capa 2 cuando Capa 1 aseguró ganancia)
tanto en spread estándar ($0.22) como en spread Cent ($0.29).
"""

from __future__ import annotations

import argparse
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.benchmark_gold_v1_vs_v2 import _ReplayConnector, _resample_ohlcv, build_four_gold_regimes
from src.hft.microstructure_engine import MicroLiquidityMapper
from src.v4_pro.smart_v4_engine import SmartV4Architect, SmartV4OrderFlowSensor, V4MicroTick, V4PlusConfig


def simulate_v4_plus(df_m1_all, spread: float = 0.22, start_idx: int = 960, initial_balance: float = 5600.0) -> Dict[str, Any]:
    cfg = V4PlusConfig()
    sensor = SmartV4OrderFlowSensor(cfg)
    mapper = MicroLiquidityMapper(m15_ttl_sec=0.0, h1_ttl_sec=0.0, h4_ttl_sec=0.0)
    arch = SmartV4Architect(risk_pct=2.0, cfg=cfg)

    df_m5_full = _resample_ohlcv(df_m1_all, 5)
    df_m15_full = _resample_ohlcv(df_m1_all, 15)
    df_h1_full = _resample_ohlcv(df_m1_all, 60)
    df_h4_full = _resample_ohlcv(df_m1_all, 240)
    m5_t = df_m5_full["time"].values
    m15_t = df_m15_full["time"].values
    h1_t = df_h1_full["time"].values
    h4_t = df_h4_full["time"].values

    balance = initial_balance
    hwm = initial_balance
    layers: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    last_exit_ctx = None
    cooldown_until = -1

    for i in range(start_idx, len(df_m1_all)):
        bar = df_m1_all.iloc[i]
        hi = float(bar["high"])
        lo = float(bar["low"])
        cl = float(bar["close"])
        cur_time = int(bar["time"])

        # Gestionar capas abiertas (Capa 1 y posible Capa 2 Free-Roll)
        for pos in list(layers):
            side = pos["action"]
            entry = pos["entry"]
            risk = pos["risk"]
            cur_sl = pos["sl"]
            tp = pos["tp"]

            hit_sl = (lo <= cur_sl) if side == "BUY" else (hi >= cur_sl)
            hit_tp = (hi >= tp) if side == "BUY" else (lo <= tp)
            best_r = ((hi - entry) / risk) if side == "BUY" else ((entry - lo) / risk)

            if hit_sl:
                r_mult = ((cur_sl - entry) / risk) if side == "BUY" else ((entry - cur_sl) / risk)
                pnl = round(pos["risk_usd"] * r_mult, 2)
                balance = round(balance + pnl, 2)
                closed_trades.append({**pos, "r": round(r_mult, 2), "pnl": pnl})
                last_exit_ctx = {"action": side, "exit_price": cur_sl, "exit_time": cur_time}
                layers.remove(pos)
                cooldown_until = i + 1
                continue
            if hit_tp:
                r_mult = ((tp - entry) / risk) if side == "BUY" else ((entry - tp) / risk)
                pnl = round(pos["risk_usd"] * r_mult, 2)
                balance = round(balance + pnl, 2)
                closed_trades.append({**pos, "r": round(r_mult, 2), "pnl": pnl})
                last_exit_ctx = {"action": side, "exit_price": tp, "exit_time": cur_time}
                layers.remove(pos)
                cooldown_until = i + 1
                continue

            pos["peak_r"] = max(pos["peak_r"], best_r)
            pk = pos["peak_r"]
            be_trig = 1.15 if pos["is_ct"] else 1.35
            if pos["is_runner"] and pk >= 2.35:
                new_sl = entry + 2.00 * risk if side == "BUY" else entry - 2.00 * risk
                pos["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
                pos["locked_profit"] = True
            elif pk >= 2.0:
                new_sl = entry + 1.65 * risk if side == "BUY" else entry - 1.65 * risk
                pos["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
                pos["locked_profit"] = True
            elif pk >= be_trig:
                new_sl = entry + 0.12 * risk if side == "BUY" else entry - 0.12 * risk
                pos["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
                pos["locked_profit"] = True

        hwm = max(hwm, balance)
        if i < cooldown_until:
            continue

        # Si hay 1 capa, solo evaluar si YA aseguró ganancia (Free-Roll Pyramid L2); si hay 2 capas, esperar
        if len(layers) >= 2:
            continue
        if len(layers) == 1 and not (layers[0].get("is_runner") and layers[0].get("peak_r", 0.0) >= 2.0):
            continue

        df_m1 = df_m1_all.iloc[max(0, i - 99) : i + 1].reset_index(drop=True)
        i5 = int(np.searchsorted(m5_t, cur_time, side="right"))
        i15 = int(np.searchsorted(m15_t, cur_time, side="right"))
        ih1 = int(np.searchsorted(h1_t, cur_time, side="right"))
        ih4 = int(np.searchsorted(h4_t, cur_time, side="right"))
        df_m5 = df_m5_full.iloc[max(0, i5 - 75) : i5].reset_index(drop=True)
        df_m15 = df_m15_full.iloc[max(0, i15 - 55) : i15].reset_index(drop=True)
        df_h1 = df_h1_full.iloc[max(0, ih1 - 55) : ih1].reset_index(drop=True)
        df_h4 = df_h4_full.iloc[max(0, ih4 - 55) : ih4].reset_index(drop=True)

        conn = _ReplayConnector({"M1": df_m1, "M5": df_m5, "M15": df_m15, "H1": df_h1, "H4": df_h4})
        tick = {
            "symbol": "XAUUSD",
            "bid": round(cl - spread * 0.5, 2),
            "ask": round(cl + spread * 0.5, 2),
            "spread_pips": round(spread * 10.0, 1),
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "time": datetime.fromtimestamp(cur_time, tz=timezone.utc),
            "time_utc": datetime.fromtimestamp(cur_time, tz=timezone.utc),
            "trade_tick_size": 0.01,
            "trade_tick_value": 1.0,
            "trade_tick_value_loss": 1.0,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
        }
        ring: deque[V4MicroTick] = deque()
        orderflow = sensor.analyze(ring, tick, df_m1=df_m1)
        if orderflow["direction"] == 0:
            continue

        liq = mapper.map_microstructure(
            conn, "XAUUSD", tick, tick_flow={"tick_delta_pct": 16.0 * orderflow["direction"]},
            preloaded_frames={"m1": df_m1, "m5": df_m5, "m15": df_m15, "h1": df_h1, "h4": df_h4},
        )
        acct = {"login": 83132842, "mode": "DEMO", "currency": "USD", "balance": balance, "equity": balance, "free_margin": balance, "leverage": 2000}
        hwm_dd = ((hwm - balance) / hwm * 100.0) if hwm > 0 else 0.0
        layer_idx = len(layers)
        exit_arg = (
            {"action": last_exit_ctx["action"], "exit_price": last_exit_ctx["exit_price"], "age_sec": float(cur_time - last_exit_ctx["exit_time"])}
            if last_exit_ctx is not None
            else None
        )

        dec = arch.evaluate_v4_opportunity(
            "XAUUSD",
            tick,
            orderflow,
            liq,
            acct,
            [],
            df_m1=df_m1,
            hwm_drawdown_pct=hwm_dd,
            layer_index=layer_idx,
            last_exit_context=exit_arg,
        )
        if not dec.get("approved"):
            continue
        if layer_idx == 1 and dec["action"] != layers[0]["action"]:
            continue

        layers.append({
            "action": dec["action"],
            "setup": dec["setup_name"],
            "layer": layer_idx + 1,
            "entry": float(dec["entry_price"]),
            "sl": float(dec["optimal_sl"]),
            "tp": float(dec["optimal_tp"]),
            "risk": float(dec["sl_usd"]),
            "risk_usd": float(dec["lot_details"]["actual_risk_amount"]),
            "is_ct": bool(dec["is_counter_trend"]),
            "is_runner": bool(dec["runner_potential"]),
            "peak_r": 0.0,
            "locked_profit": False,
        })

    wins = [t for t in closed_trades if t["pnl"] > 0]
    losses = [t for t in closed_trades if t["pnl"] <= 0]
    l2_count = sum(1 for t in closed_trades if t["layer"] == 2)
    gw = sum(t["pnl"] for t in wins)
    gl = abs(sum(t["pnl"] for t in losses))
    return {
        "trades": len(closed_trades),
        "l2_pyramids": l2_count,
        "wins": len(wins),
        "losses": len(losses),
        "wr": round(len(wins) / len(closed_trades) * 100.0, 1) if closed_trades else 0.0,
        "pf": round(gw / gl, 2) if gl > 0 else 99.9,
        "net_r": round(sum(t["r"] * (0.75 if t["layer"] == 2 else 1.0) for t in closed_trades), 2),
        "net_usd": round(balance - initial_balance, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spread", default=0.22, type=float)
    args = parser.parse_args()

    regimes = build_four_gold_regimes()
    tot = {"n": 0, "l2": 0, "w": 0, "l": 0, "r": 0.0, "usd": 0.0}
    print("=" * 88)
    print(f" BENCHMARK NEXUS v4+ INSTITUTIONAL PRO MEJORADO (48h · Spread ${args.spread:.2f})")
    print("=" * 88)
    for nm, df in regimes.items():
        r = simulate_v4_plus(df, spread=args.spread)
        print(
            f"  {nm:24s} | Tiros: {r['trades']:2d} (Pirámides L2: {r['l2_pyramids']}) | "
            f"{r['wins']:2d}W/{r['losses']:2d}L (WR {r['wr']:5.1f}%) | PF {r['pf']:5.2f} | Neto: {r['net_r']:+6.2f}R ({r['net_usd']:+8.2f} USD)"
        )
        tot["n"] += r["trades"]
        tot["l2"] += r["l2_pyramids"]
        tot["w"] += r["wins"]
        tot["l"] += r["losses"]
        tot["r"] += r["net_r"]
        tot["usd"] += r["net_usd"]

    wr = (tot["w"] / tot["n"] * 100.0) if tot["n"] else 0.0
    print("-" * 88)
    print(
        f"  TOTAL 48h v4+ MEJORADO   | Tiros: {tot['n']:2d} (Pirámides L2: {tot['l2']}) | "
        f"{tot['w']:2d}W/{tot['l']:2d}L (WR {wr:5.1f}%) | NETO: {tot['r']:+6.2f}R ({tot['usd']:+9.2f} USD)"
    )
    print("=" * 88)


if __name__ == "__main__":
    main()
