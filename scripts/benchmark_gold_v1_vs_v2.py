"""
Laboratorio Multi-Régimen Cara a Cara (48h = 2,880 velas M1):
Compara `v1 (Base Viernes · 5 Hz)` vs `v2 (Oro Optimizado H4 · 5 Hz)` vs `v3 (Apex Quantum · 20 Hz)`
en 4 escenarios exigentes de XAUUSD (o sobre velas reales de MetaTrader 5 si está abierto).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.mt5_connector import MT5Connector, TERMINAL_CONFIGS, _is_terminal_process_running
from src.hft.hft_committee import HFTCommittee
from src.hft.microstructure_engine import HFTEntryArchitect, MicroLiquidityMapper


class _ReplayConnector:
    def __init__(self, frames: Dict[str, pd.DataFrame]):
        self.frames = frames
        self.is_connected = True

    def get_ohlcv(self, symbol: str, timeframe: str = "M1", count: int = 120) -> Optional[pd.DataFrame]:
        df = self.frames.get(timeframe.upper())
        if df is None or len(df) == 0:
            return None
        return df.tail(count).reset_index(drop=True)


def _resample_ohlcv(df_m1: pd.DataFrame, minutes: int) -> pd.DataFrame:
    df = df_m1.copy()
    df["dt"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.set_index("dt")
    agg = df.resample(f"{minutes}min").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }).dropna()
    agg["time"] = (agg.index.astype("int64") // 10**9).astype(int)
    return agg.reset_index(drop=True)


def _from_waypoints(waypoints: List[Tuple[int, float]], pre_drift: float, pre_start: float, seed: int, bars: int = 720, noise_sd: float = 0.42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    t0 = int(datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc).timestamp())
    pre_len = 960  # 16h pre-historia suficiente para H4/H1/M15 rápidos
    total = pre_len + bars
    prices = np.zeros(total)
    prices[0] = pre_start
    for i in range(1, pre_len):
        prices[i] = prices[i - 1] + pre_drift + 0.30 * np.sin(i / 40.0) + rng.normal(0, 0.45)

    wp_x = [w[0] for w in waypoints]
    wp_y = [w[1] for w in waypoints]
    base_curve = np.interp(np.arange(bars), wp_x, wp_y)
    for k in range(bars):
        # Insertar micro-cajas de compresión de 6 velas antes de giros/rupturas para realismo de Order Flow
        in_squeeze = any(abs(k - wx) <= 6 and idx_w > 0 for idx_w, wx in enumerate(wp_x))
        sd = noise_sd * 0.35 if in_squeeze else noise_sd
        prices[pre_len + k] = base_curve[k] + rng.normal(0, sd)

    rows = []
    for i in range(total):
        op = prices[i - 1] if i > 0 else prices[i]
        cl = prices[i]
        wick_up = abs(rng.normal(0.50, 0.30))
        wick_dn = abs(rng.normal(0.50, 0.30))
        if i > pre_len and abs(cl - op) > 0.65:
            if cl < op:
                wick_up += 0.85
            else:
                wick_dn += 0.85
        rows.append({
            "time": t0 + i * 60,
            "open": round(op, 2),
            "high": round(max(op, cl) + wick_up, 2),
            "low": round(min(op, cl) - wick_dn, 2),
            "close": round(cl, 2),
            "volume": float(int(120 + abs(cl - op) * 95)),
        })
    return pd.DataFrame(rows)


def build_four_gold_regimes() -> Dict[str, pd.DataFrame]:
    return {
        "1_NFP_Choque_H4": _from_waypoints(
            [(0, 3742.0), (55, 3760.5), (85, 3751.4), (145, 3769.2), (195, 3754.8), (235, 3766.5), (290, 3778.5), (315, 3775.8), (375, 3789.0), (410, 3785.2), (465, 3793.5), (560, 3776.0), (650, 3786.5), (719, 3781.0)],
            pre_drift=-0.055, pre_start=3796.0, seed=42,
        ),
        "2_Tendencia_Alcista": _from_waypoints(
            [(0, 3700.0), (50, 3714.0), (75, 3708.5), (140, 3726.0), (170, 3720.0), (245, 3739.0), (280, 3733.5), (360, 3752.0), (395, 3745.5), (480, 3766.0), (520, 3760.0), (615, 3779.0), (655, 3773.0), (719, 3788.0)],
            pre_drift=0.035, pre_start=3666.0, seed=101,
        ),
        "3_Cascada_Bajista": _from_waypoints(
            [(0, 3780.0), (60, 3762.0), (90, 3768.5), (160, 3746.0), (195, 3753.0), (275, 3731.0), (310, 3738.0), (395, 3716.0), (435, 3723.5), (525, 3701.0), (565, 3708.0), (650, 3689.0), (685, 3695.0), (719, 3682.0)],
            pre_drift=-0.040, pre_start=3818.0, seed=202,
        ),
        "4_Rango_Rotacional": _from_waypoints(
            [(0, 3740.0), (55, 3751.5), (115, 3736.5), (175, 3752.0), (240, 3735.5), (305, 3750.5), (370, 3737.0), (435, 3753.0), (500, 3736.0), (565, 3751.0), (635, 3737.5), (719, 3748.5)],
            pre_drift=0.002, pre_start=3738.0, seed=303, noise_sd=0.46,
        ),
    }


def simulate_version(df_m1_all: pd.DataFrame, version: str, start_idx: int = 960, initial_balance: float = 5600.0, spread: float = 0.22) -> Dict[str, Any]:
    mapper = MicroLiquidityMapper(m15_ttl_sec=0.0, h1_ttl_sec=0.0, h4_ttl_sec=0.0)
    arch = HFTEntryArchitect(risk_pct=2.0, strategy_version=version)
    committee = HFTCommittee(risk_pct=2.0, min_approve_score=80)

    balance = initial_balance
    open_trade: Optional[Dict[str, Any]] = None
    last_exit_ctx: Optional[Dict[str, Any]] = None
    trades: List[Dict[str, Any]] = []
    cooldown_until_idx = -1
    step_stride = 1 if version == "v3" else 2

    # Pre-calcular resamples para velocidad (evita re-samplear miles de veces desde cero)
    df_m5_full = _resample_ohlcv(df_m1_all, 5)
    df_m15_full = _resample_ohlcv(df_m1_all, 15)
    df_h1_full = _resample_ohlcv(df_m1_all, 60)
    df_h4_full = _resample_ohlcv(df_m1_all, 240)
    m5_times = df_m5_full["time"].values
    m15_times = df_m15_full["time"].values
    h1_times = df_h1_full["time"].values
    h4_times = df_h4_full["time"].values

    for i in range(start_idx, len(df_m1_all)):
        bar = df_m1_all.iloc[i]
        hi = float(bar["high"])
        lo = float(bar["low"])
        cl = float(bar["close"])
        op = float(bar["open"])
        cur_time = int(bar["time"])

        if open_trade is not None:
            side = open_trade["action"]
            entry = open_trade["entry"]
            risk = open_trade["risk"]
            cur_sl = open_trade["sl"]
            tp = open_trade["tp"]

            if side == "BUY":
                hit_sl = lo <= cur_sl
                hit_tp = hi >= tp
                best_r = (hi - entry) / risk
            else:
                hit_sl = hi >= cur_sl
                hit_tp = lo <= tp
                best_r = (entry - lo) / risk

            if hit_sl:
                r_mult = ((cur_sl - entry) / risk) if side == "BUY" else ((entry - cur_sl) / risk)
                pnl = round(open_trade["risk_usd"] * r_mult, 2)
                balance = round(balance + pnl, 2)
                trades.append({**open_trade, "exit": cur_sl, "r": round(r_mult, 2), "pnl": pnl, "reason": "SL/Lock"})
                last_exit_ctx = {"action": side, "exit_price": cur_sl, "exit_time": cur_time, "outcome": "WIN" if pnl > 0 else "LOSS"}
                open_trade = None
                cooldown_until_idx = i + (0 if version == "v3" else 1)
                continue
            if hit_tp:
                r_mult = ((tp - entry) / risk) if side == "BUY" else ((entry - tp) / risk)
                pnl = round(open_trade["risk_usd"] * r_mult, 2)
                balance = round(balance + pnl, 2)
                trades.append({**open_trade, "exit": tp, "r": round(r_mult, 2), "pnl": pnl, "reason": "TP 1:2"})
                last_exit_ctx = {"action": side, "exit_price": tp, "exit_time": cur_time, "outcome": "WIN"}
                open_trade = None
                cooldown_until_idx = i + (0 if version == "v3" else 1)
                continue

            open_trade["peak_r"] = max(open_trade["peak_r"], best_r)
            pk = open_trade["peak_r"]
            be_trig = 1.15 if open_trade["is_ct"] else 1.35
            is_runner = open_trade.get("is_runner", False)
            if is_runner and pk >= 2.35:
                new_sl = entry + 2.00 * risk if side == "BUY" else entry - 2.00 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            elif pk >= 2.0:
                new_sl = entry + 1.65 * risk if side == "BUY" else entry - 1.65 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            elif pk >= be_trig:
                new_sl = entry + 0.12 * risk if side == "BUY" else entry - 0.12 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            continue

        if i < cooldown_until_idx or (i % step_stride != 0):
            continue

        df_m1 = df_m1_all.iloc[max(0, i - 119) : i + 1].reset_index(drop=True)
        i5 = int(np.searchsorted(m5_times, cur_time, side="right"))
        i15 = int(np.searchsorted(m15_times, cur_time, side="right"))
        ih1 = int(np.searchsorted(h1_times, cur_time, side="right"))
        ih4 = int(np.searchsorted(h4_times, cur_time, side="right"))
        df_m5 = df_m5_full.iloc[max(0, i5 - 80) : i5].reset_index(drop=True)
        df_m15 = df_m15_full.iloc[max(0, i15 - 60) : i15].reset_index(drop=True)
        df_h1 = df_h1_full.iloc[max(0, ih1 - 60) : ih1].reset_index(drop=True)
        df_h4 = df_h4_full.iloc[max(0, ih4 - 60) : ih4].reset_index(drop=True)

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

        last3 = df_m1.tail(3)
        net_move = float(last3["close"].iloc[-1] - last3["open"].iloc[0])
        rng3 = max(0.20, float((last3["high"] - last3["low"]).sum()))
        delta_pct = round(max(-45.0, min(45.0, (net_move / rng3) * 85.0)), 1)
        vel_ratio = round(min(2.2, max(0.85, abs(cl - op) / 0.55)), 2)
        abs_state = (
            "BULLISH_IGNITION" if delta_pct >= 20 else
            ("BEARISH_IGNITION" if delta_pct <= -20 else ("BULLISH_FLOW" if delta_pct >= 10 else ("BEARISH_FLOW" if delta_pct <= -10 else "NEUTRAL")))
        )
        flow = {
            "symbol": "XAUUSD",
            "ticks_per_sec": 4.2,
            "velocity_ratio": vel_ratio,
            "tick_delta_pct": delta_pct,
            "absorption_state": abs_state,
            "current_spread_pips": round(spread * 10.0, 1),
            "spread_spike_ratio": 1.0,
            "sustained_bull_pulses": 2 if delta_pct >= 8 else 0,
            "sustained_bear_pulses": 2 if delta_pct <= -8 else 0,
            "sustained_delta_pct": delta_pct,
        }

        liq = mapper.map_microstructure(
            conn, "XAUUSD", tick, tick_flow=flow, preloaded_frames={"m1": df_m1, "m5": df_m5, "m15": df_m15, "h1": df_h1, "h4": df_h4}
        )
        acct = {"login": 83132842, "mode": "DEMO", "currency": "USD", "balance": balance, "equity": balance, "free_margin": balance, "leverage": 2000}

        exit_arg = None
        if last_exit_ctx is not None:
            exit_arg = {
                "action": last_exit_ctx["action"],
                "exit_price": last_exit_ctx["exit_price"],
                "age_sec": float(cur_time - last_exit_ctx["exit_time"]),
                "outcome": last_exit_ctx["outcome"],
            }

        plan = arch.design_entry(
            "XAUUSD", tick, flow, liq, acct, strategy_version=version, last_exit_context=exit_arg
        )
        if not plan.get("success"):
            continue
        comm = committee.evaluate("XAUUSD", tick, flow, liq, plan, acct, [], session_info={"session": "LONDRES_NY"})
        if not comm.get("approved"):
            continue

        entry_px = float(plan["entry_price"])
        sl_px = float(plan["optimal_sl"])
        tp_px = float(plan["optimal_tp"])
        risk_pts = abs(entry_px - sl_px)
        risk_usd = float(plan["lot_details"]["actual_risk_amount"])
        open_trade = {
            "idx": i,
            "action": plan["action"],
            "setup": plan["setup_name"],
            "entry": entry_px,
            "sl": sl_px,
            "tp": tp_px,
            "risk": risk_pts,
            "risk_usd": risk_usd,
            "is_ct": bool(plan.get("is_counter_trend", False)),
            "is_runner": bool(plan.get("runner_potential", False)),
            "peak_r": 0.0,
        }

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gross_win = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.9 if gross_win > 0 else 0.0)
    net_pnl = round(balance - initial_balance, 2)
    net_r = round(sum(t["r"] for t in trades), 2)
    win_rate = round((len(wins) / len(trades)) * 100.0, 1) if trades else 0.0
    return {
        "version": version,
        "trades_count": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": win_rate,
        "profit_factor": pf,
        "net_r": net_r,
        "net_pnl_usd": net_pnl,
        "final_balance": balance,
        "trades": trades,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spread", default=0.22, type=float)
    args = parser.parse_args()

    regimes = build_four_gold_regimes()
    totals: Dict[str, Dict[str, float]] = {
        v: {"trades": 0, "wins": 0, "losses": 0, "net_r": 0.0, "net_usd": 0.0, "g_win": 0.0, "g_loss": 0.0}
        for v in ("v1", "v2", "v3")
    }

    print("=" * 88)
    print(f" LABORATORIO MULTI-RÉGIMEN ORO (48h = 2,880m · Spread ${args.spread:.2f}): v1 vs v2 vs v3")
    print("=" * 88)
    for reg_name, df_reg in regimes.items():
        print(f"\n--- {reg_name} (720m) ---")
        for ver in ("v1", "v2", "v3"):
            res = simulate_version(df_reg, ver, start_idx=960, spread=args.spread)
            print(
                f"  [{ver.upper()}] Tiros: {res['trades_count']:2d} | {res['wins']:2d}W/{res['losses']:2d}L "
                f"(WR {res['win_rate_pct']:5.1f}%) | PF {res['profit_factor']:5.2f} | Neto: {res['net_r']:+6.2f}R ({res['net_pnl_usd']:+8.2f} USD)"
            )
            t = totals[ver]
            t["trades"] += res["trades_count"]
            t["wins"] += res["wins"]
            t["losses"] += res["losses"]
            t["net_r"] += res["net_r"]
            t["net_usd"] += res["net_pnl_usd"]
            t["g_win"] += sum(x["pnl"] for x in res["trades"] if x["pnl"] > 0)
            t["g_loss"] += abs(sum(x["pnl"] for x in res["trades"] if x["pnl"] <= 0))

    print("\n" + "=" * 88)
    print(" RESUMEN GLOBAL ACUMULADO (48 HORAS · 4 REGÍMENES COMPLETOS)")
    print("=" * 88)
    for ver in ("v1", "v2", "v3"):
        t = totals[ver]
        wr = (t["wins"] / t["trades"] * 100.0) if t["trades"] > 0 else 0.0
        pf = (t["g_win"] / t["g_loss"]) if t["g_loss"] > 0 else 99.9
        print(
            f"  [{ver.upper()}] TOTAL TIROS: {int(t['trades']):3d} | {int(t['wins']):2d}W / {int(t['losses']):2d}L "
            f"(WR {wr:5.1f}%) | PF {pf:5.2f} | NETO: {t['net_r']:+6.2f}R ({t['net_usd']:+9.2f} USD)"
        )
    print("=" * 88)


if __name__ == "__main__":
    main()
