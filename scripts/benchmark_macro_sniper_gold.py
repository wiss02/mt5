"""
Laboratorio Multi-Evento Macro Lead-Lag (48h = 2,880 velas M1):
Evalúa el Bot Francotirador Macro Oro (`Nexus Gold Macro Sniper` · `conservative` / `balanced` / `aggressive`)
en 4 escenarios institucionales con dinámicas reales entre XAUUSD, EURUSD, USDJPY, GBPUSD, US10Y y VIX:
  1. 1_CPI_Desplome_DXY_LeadLag    (Dólar y rendimientos caen 2-4 min antes de que el Oro despegue)
  2. 2_Fed_Hawkish_Subida_Bonos    (USDJPY/US10Y y DXY rompen al alza adelantando caídas en Oro)
  3. 3_Trampas_NY_StopHunt_Macro   (Picos falsos en XAUUSD desmentidos por dirección opuesta de DXY+Tasas)
  4. 4_Refugio_VIX_Desacople       (VIX=26.5 en miedo + caída US10Y con DXY firme y Oro alcista)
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

from src.hft.microstructure_engine import MicroLiquidityMapper
from src.macro_sniper.lead_lag_engine import (
    CrossAssetLeadLagRadar,
    MacroSniperArchitect,
    MacroSniperCommittee,
)


class _CrossAssetReplayConnector:
    def __init__(self, frames: Dict[Tuple[str, str], pd.DataFrame]):
        self.frames = frames
        self.is_connected = True

    def get_ohlcv(self, symbol: str, timeframe: str = "M1", count: int = 90) -> Optional[pd.DataFrame]:
        df = self.frames.get((symbol.upper(), timeframe.upper()))
        if df is None or len(df) == 0:
            return None
        return df.tail(count).reset_index(drop=True)


def _resample(df_m1: pd.DataFrame, minutes: int) -> pd.DataFrame:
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


def _make_ohlcv_from_close(closes: np.ndarray, t0: int, wick_sd: float, rng: np.random.Generator, decimals: int = 2) -> pd.DataFrame:
    rows = []
    for i, cl in enumerate(closes):
        op = closes[i - 1] if i > 0 else cl
        wu = abs(rng.normal(wick_sd, wick_sd * 0.45))
        wd = abs(rng.normal(wick_sd, wick_sd * 0.45))
        rows.append({
            "time": t0 + i * 60,
            "open": round(float(op), decimals),
            "high": round(float(max(op, cl) + wu), decimals),
            "low": round(float(min(op, cl) - wd), decimals),
            "close": round(float(cl), decimals),
            "volume": float(int(150 + abs(cl - op) * (80 if decimals == 2 else 18000))),
        })
    return pd.DataFrame(rows)


def _build_scenario(
    macro_wp: List[Tuple[int, float]],
    gold_lag_bars: int,
    gold_base: float,
    gold_scale: float,
    seed: int,
    *,
    trap_pulses: Optional[List[Tuple[int, float]]] = None,
    dxy_decouple_bias: float = 0.0,
    macro_snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Construye series sincronizadas de 1,440 velas M1 (720 pre-historia + 720 evaluación):
    `macro_driver` representa el impulso alcista fundamental del Oro (-DXY / -Tasas).
    `EURUSD`, `GBPUSD` y `USDJPY` reaccionan en tiempo `t`, mientras que `XAUUSD` reacciona
    con un rezago realista de `gold_lag_bars` minutos (y picos de trampa opcionales).
    """
    rng = np.random.default_rng(seed)
    pre = 720
    bars = 720
    total = pre + bars
    t0 = int(datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc).timestamp())

    driver = np.zeros(total)
    for i in range(1, pre):
        driver[i] = driver[i - 1] + 0.015 * np.sin(i / 35.0) + rng.normal(0, 0.04)

    wx = [w[0] for w in macro_wp]
    wy = [w[1] for w in macro_wp]
    interp_drv = np.interp(np.arange(bars), wx, wy)
    for k in range(bars):
        driver[pre + k] = interp_drv[k] + rng.normal(0, 0.045)

    # EURUSD sube cuando el driver alcista de Oro sube (a menos que haya desacople VIX donde DXY se mantiene firme)
    eur_drv = driver - dxy_decouple_bias * np.linspace(0, 1.0, total)
    eur_cl = 1.0550 * np.exp(0.0022 * eur_drv + rng.normal(0, 0.00018, total))
    gbp_cl = 1.2720 * np.exp(0.0020 * eur_drv + rng.normal(0, 0.00020, total))
    # USDJPY cae cuando caen los rendimientos US10Y (driver positivo = rendimientos cayendo)
    jpy_cl = 150.20 * np.exp(-0.0028 * driver + rng.normal(0, 0.00022, total))

    # XAUUSD sigue al driver con rezago `gold_lag_bars` + ruido propio + trampas de liquidez
    lagged_drv = np.roll(driver, gold_lag_bars)
    lagged_drv[:gold_lag_bars] = driver[0]
    gold_cl = gold_base + gold_scale * lagged_drv + rng.normal(0, 0.42, total)

    for t_idx, spike_pts in (trap_pulses or []):
        center = pre + t_idx
        for offset in range(-5, 5):
            pos = center + offset
            if 0 <= pos < total:
                # Sube/baja en punta para barrer stops y luego revierte hacia el driver macro real
                shape = max(0.0, 1.0 - abs(offset) / 5.0)
                gold_cl[pos] += spike_pts * shape

    return {
        "XAUUSD": _make_ohlcv_from_close(gold_cl, t0, 0.55, rng, decimals=2),
        "EURUSD": _make_ohlcv_from_close(eur_cl, t0, 0.00018, rng, decimals=5),
        "GBPUSD": _make_ohlcv_from_close(gbp_cl, t0, 0.00022, rng, decimals=5),
        "USDJPY": _make_ohlcv_from_close(jpy_cl, t0, 0.025, rng, decimals=3),
        "macro_snapshot": macro_snapshot or {
            "dxy": {"price": 105.8, "change_pct": 0.0},
            "us10y": {"yield_pct": 4.28, "change_pct": 0.0},
            "vix": {"level": 16.8, "change_pct": 0.5, "regime": "NORMAL"},
        },
    }


def build_macro_scenarios() -> Dict[str, Dict[str, Any]]:
    return {
        "1_CPI_Desplome_DXY_LeadLag": _build_scenario(
            [(0, 0.0), (25, 1.4), (55, 0.8), (110, 3.1), (155, 2.3), (225, 4.8), (275, 4.0), (360, 6.5), (420, 5.7), (520, 8.2), (580, 7.4), (719, 9.6)],
            gold_lag_bars=3,
            gold_base=3720.0,
            gold_scale=9.5,
            seed=11,
            macro_snapshot={
                "dxy": {"price": 104.9, "change_pct": -0.45},
                "us10y": {"yield_pct": 4.15, "change_pct": -0.65},
                "vix": {"level": 17.5, "change_pct": 1.2, "regime": "NORMAL"},
            },
        ),
        "2_Fed_Hawkish_Subida_Bonos": _build_scenario(
            [(0, 0.0), (30, -1.5), (65, -0.8), (130, -3.3), (175, -2.5), (255, -5.1), (305, -4.2), (395, -6.8), (450, -5.9), (555, -8.5), (615, -7.7), (719, -9.8)],
            gold_lag_bars=3,
            gold_base=3810.0,
            gold_scale=9.5,
            seed=22,
            macro_snapshot={
                "dxy": {"price": 106.7, "change_pct": 0.52},
                "us10y": {"yield_pct": 4.44, "change_pct": 0.78},
                "vix": {"level": 16.2, "change_pct": -1.5, "regime": "NORMAL"},
            },
        ),
        "3_Trampas_NY_StopHunt_Macro": _build_scenario(
            [(0, 0.0), (70, -1.8), (140, 1.9), (220, -2.2), (310, 2.4), (400, -2.1), (495, 2.5), (590, -1.9), (719, 2.1)],
            gold_lag_bars=3,
            gold_base=3755.0,
            gold_scale=9.0,
            seed=33,
            trap_pulses=[(45, 8.5), (115, -8.5), (195, 9.0), (280, -9.0), (370, 8.8), (465, -8.8), (560, 8.5)],
            macro_snapshot={
                "dxy": {"price": 105.6, "change_pct": 0.05},
                "us10y": {"yield_pct": 4.30, "change_pct": 0.08},
                "vix": {"level": 18.4, "change_pct": 2.0, "regime": "NORMAL"},
            },
        ),
        "4_Refugio_VIX_Desacople": _build_scenario(
            [(0, 0.0), (55, 1.8), (95, 1.2), (175, 3.6), (225, 2.9), (320, 5.4), (375, 4.6), (480, 7.2), (540, 6.4), (719, 8.9)],
            gold_lag_bars=2,
            gold_base=3740.0,
            gold_scale=9.2,
            seed=44,
            dxy_decouple_bias=6.5,  # Mantiene EURUSD/GBPUSD planos o ligeramente bajistas (DXY firme) mientras USDJPY cae y VIX=26.8
            macro_snapshot={
                "dxy": {"price": 106.1, "change_pct": 0.14},
                "us10y": {"yield_pct": 4.08, "change_pct": -0.72},
                "vix": {"level": 26.8, "change_pct": 14.5, "regime": "FEAR_SAFE_HAVEN"},
            },
        ),
    }


def simulate_sniper(scenario: Dict[str, Any], profile: str = "balanced", start_idx: int = 720, spread: float = 0.22) -> Dict[str, Any]:
    df_gold = scenario["XAUUSD"]
    df_eur = scenario["EURUSD"]
    df_gbp = scenario["GBPUSD"]
    df_jpy = scenario["USDJPY"]
    macro_snap = scenario["macro_snapshot"]

    df_m5_full = _resample(df_gold, 5)
    df_m15_full = _resample(df_gold, 15)
    df_h1_full = _resample(df_gold, 60)
    df_h4_full = _resample(df_gold, 240)
    m5_t = df_m5_full["time"].values
    m15_t = df_m15_full["time"].values
    h1_t = df_h1_full["time"].values
    h4_t = df_h4_full["time"].values

    mapper = MicroLiquidityMapper(m15_ttl_sec=0.0, h1_ttl_sec=0.0, h4_ttl_sec=0.0)
    radar = CrossAssetLeadLagRadar()
    arch = MacroSniperArchitect(risk_pct=2.0, profile=profile)
    comm_engine = MacroSniperCommittee(risk_pct=2.0)

    balance = 5600.0
    initial_balance = balance
    open_trade: Optional[Dict[str, Any]] = None
    last_exit_ctx: Optional[Dict[str, Any]] = None
    trades: List[Dict[str, Any]] = []
    cooldown_until = -1

    for i in range(start_idx, len(df_gold)):
        bar = df_gold.iloc[i]
        hi = float(bar["high"])
        lo = float(bar["low"])
        cl = float(bar["close"])
        cur_time = int(bar["time"])

        if open_trade is not None:
            side = open_trade["action"]
            entry = open_trade["entry"]
            risk = open_trade["risk"]
            cur_sl = open_trade["sl"]
            tp = open_trade["tp"]

            hit_sl = (lo <= cur_sl) if side == "BUY" else (hi >= cur_sl)
            hit_tp = (hi >= tp) if side == "BUY" else (lo <= tp)
            best_r = ((hi - entry) / risk) if side == "BUY" else ((entry - lo) / risk)

            if hit_sl:
                r_mult = ((cur_sl - entry) / risk) if side == "BUY" else ((entry - cur_sl) / risk)
                pnl = round(open_trade["risk_usd"] * r_mult, 2)
                balance = round(balance + pnl, 2)
                trades.append({**open_trade, "exit": cur_sl, "r": round(r_mult, 2), "pnl": pnl})
                last_exit_ctx = {"action": side, "exit_price": cur_sl, "exit_time": cur_time, "outcome": "WIN" if pnl > 0 else "LOSS"}
                open_trade = None
                cooldown_until = i + 2
                continue
            if hit_tp:
                r_mult = ((tp - entry) / risk) if side == "BUY" else ((entry - tp) / risk)
                pnl = round(open_trade["risk_usd"] * r_mult, 2)
                balance = round(balance + pnl, 2)
                trades.append({**open_trade, "exit": tp, "r": round(r_mult, 2), "pnl": pnl})
                last_exit_ctx = {"action": side, "exit_price": tp, "exit_time": cur_time, "outcome": "WIN"}
                open_trade = None
                cooldown_until = i + 2
                continue

            open_trade["peak_r"] = max(open_trade["peak_r"], best_r)
            pk = open_trade["peak_r"]
            be_trig = 1.15 if open_trade["is_ct"] else 1.35
            if open_trade["is_runner"] and pk >= 2.35:
                new_sl = entry + 2.00 * risk if side == "BUY" else entry - 2.00 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            elif pk >= 2.0:
                new_sl = entry + 1.65 * risk if side == "BUY" else entry - 1.65 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            elif pk >= be_trig:
                new_sl = entry + 0.12 * risk if side == "BUY" else entry - 0.12 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            continue

        if i < cooldown_until:
            continue

        g_m1 = df_gold.iloc[max(0, i - 89) : i + 1].reset_index(drop=True)
        eur_m1 = df_eur.iloc[max(0, i - 89) : i + 1].reset_index(drop=True)
        gbp_m1 = df_gbp.iloc[max(0, i - 89) : i + 1].reset_index(drop=True)
        jpy_m1 = df_jpy.iloc[max(0, i - 89) : i + 1].reset_index(drop=True)

        i5 = int(np.searchsorted(m5_t, cur_time, side="right"))
        i15 = int(np.searchsorted(m15_t, cur_time, side="right"))
        ih1 = int(np.searchsorted(h1_t, cur_time, side="right"))
        ih4 = int(np.searchsorted(h4_t, cur_time, side="right"))
        g_m5 = df_m5_full.iloc[max(0, i5 - 70) : i5].reset_index(drop=True)
        g_m15 = df_m15_full.iloc[max(0, i15 - 55) : i15].reset_index(drop=True)
        g_h1 = df_h1_full.iloc[max(0, ih1 - 55) : ih1].reset_index(drop=True)
        g_h4 = df_h4_full.iloc[max(0, ih4 - 55) : ih4].reset_index(drop=True)

        conn = _CrossAssetReplayConnector({
            ("XAUUSD", "M1"): g_m1,
            ("XAUUSD", "M5"): g_m5,
            ("XAUUSD", "M15"): g_m15,
            ("XAUUSD", "H1"): g_h1,
            ("XAUUSD", "H4"): g_h4,
        })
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

        last3 = g_m1.tail(3)
        net3 = float(last3["close"].iloc[-1] - last3["open"].iloc[0])
        rng3 = max(0.25, float((last3["high"] - last3["low"]).sum()))
        delta_pct = round(max(-45.0, min(45.0, (net3 / rng3) * 85.0)), 1)
        flow = {
            "symbol": "XAUUSD",
            "ticks_per_sec": 4.0,
            "velocity_ratio": 1.15,
            "tick_delta_pct": delta_pct,
            "current_spread_pips": round(spread * 10.0, 1),
            "sustained_bull_pulses": 2 if delta_pct >= 8 else 0,
            "sustained_bear_pulses": 2 if delta_pct <= -8 else 0,
            "sustained_delta_pct": delta_pct,
        }

        liq = mapper.map_microstructure(
            conn, "XAUUSD", tick, tick_flow=flow, preloaded_frames={"m1": g_m1, "m5": g_m5, "m15": g_m15, "h1": g_h1, "h4": g_h4}
        )
        lead_lag = radar.compute_lead_lag(
            conn,
            "XAUUSD",
            g_m1,
            macro_snapshot=macro_snap,
            preloaded_basket_m1={"EURUSD": eur_m1, "GBPUSD": gbp_m1, "USDJPY": jpy_m1},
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

        plan = arch.design_macro_entry(
            "XAUUSD", tick, flow, liq, lead_lag, acct, profile=profile, last_exit_context=exit_arg
        )
        if not plan.get("success"):
            continue
        comm = comm_engine.evaluate("XAUUSD", tick, lead_lag, liq, plan, acct, [], profile=profile)
        if not comm.get("approved"):
            continue

        entry_px = float(plan["entry_price"])
        sl_px = float(plan["optimal_sl"])
        tp_px = float(plan["optimal_tp"])
        open_trade = {
            "idx": i,
            "action": plan["action"],
            "setup": plan["setup_name"],
            "entry": entry_px,
            "sl": sl_px,
            "tp": tp_px,
            "risk": abs(entry_px - sl_px),
            "risk_usd": float(plan["lot_details"]["actual_risk_amount"]),
            "is_ct": bool(plan.get("is_counter_trend", False)),
            "is_runner": bool(plan.get("runner_potential", False)),
            "peak_r": 0.0,
        }

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gw = sum(t["pnl"] for t in wins)
    gl = abs(sum(t["pnl"] for t in losses))
    return {
        "profile": profile,
        "trades_count": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round((len(wins) / len(trades)) * 100.0, 1) if trades else 0.0,
        "profit_factor": round(gw / gl, 2) if gl > 0 else (99.9 if gw > 0 else 0.0),
        "net_r": round(sum(t["r"] for t in trades), 2),
        "net_pnl_usd": round(balance - initial_balance, 2),
        "trades": trades,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spread", default=0.22, type=float)
    args = parser.parse_args()

    scenarios = build_macro_scenarios()
    profiles = ("conservative", "balanced", "aggressive")
    totals = {p: {"n": 0, "w": 0, "l": 0, "r": 0.0, "usd": 0.0, "gw": 0.0, "gl": 0.0} for p in profiles}

    print("=" * 90)
    print(f" LABORATORIO FRANCOTIRADOR MACRO ORO (48h · 4 Eventos Lead-Lag · Spread ${args.spread:.2f})")
    print("=" * 90)
    for s_name, sc in scenarios.items():
        print(f"\n--- {s_name} (720m) ---")
        for prof in profiles:
            res = simulate_sniper(sc, profile=prof, spread=args.spread)
            print(
                f"  [{prof.upper():12s}] Tiros: {res['trades_count']:2d} | {res['wins']:2d}W/{res['losses']:2d}L "
                f"(WR {res['win_rate_pct']:5.1f}%) | PF {res['profit_factor']:5.2f} | Neto: {res['net_r']:+6.2f}R ({res['net_pnl_usd']:+8.2f} USD)"
            )
            t = totals[prof]
            t["n"] += res["trades_count"]
            t["w"] += res["wins"]
            t["l"] += res["losses"]
            t["r"] += res["net_r"]
            t["usd"] += res["net_pnl_usd"]
            t["gw"] += sum(x["pnl"] for x in res["trades"] if x["pnl"] > 0)
            t["gl"] += abs(sum(x["pnl"] for x in res["trades"] if x["pnl"] <= 0))

    print("\n" + "=" * 90)
    print(" RESUMEN GLOBAL FRANCOTIRADOR MACRO (48 HORAS · 4 ESCENARIOS INSTITUCIONALES)")
    print("=" * 90)
    for prof in profiles:
        t = totals[prof]
        wr = (t["w"] / t["n"] * 100.0) if t["n"] > 0 else 0.0
        pf = (t["gw"] / t["gl"]) if t["gl"] > 0 else 99.9
        print(
            f"  [{prof.upper():12s}] TOTAL TIROS: {int(t['n']):3d} | {int(t['w']):2d}W / {int(t['l']):2d}L "
            f"(WR {wr:5.1f}%) | PF {pf:5.2f} | NETO: {t['r']:+6.2f}R ({t['usd']:+9.2f} USD)"
        )
    print("=" * 90)


if __name__ == "__main__":
    main()
