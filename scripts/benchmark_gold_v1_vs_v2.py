"""
Comparador Cuantitativo Cara a Cara: Motor HFT Oro `v1 (Base Viernes)` vs `v2 (Oro Optimizado H4)`.
- Si MetaTrader 5 está abierto, carga las velas reales M1/M5/M15/H1/H4 de XAUUSD.
- Si MT5 está cerrado (ej. fin de semana), reproduce un escenario realista multi-régimen de Oro
  modelado sobre la sesión post-NFP (tendencia H4 bajista + rally intradía M15 + techos de reacción y pisos agotados).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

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
    rule = f"{minutes}min"
    agg = df.resample(rule).agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }).dropna()
    agg["time"] = (agg.index.astype("int64") // 10**9).astype(int)
    return agg.reset_index(drop=True)


def _build_realistic_gold_session(bars: int = 720) -> pd.DataFrame:
    """
    Genera 12 horas (720 velas M1) de XAUUSD con estructura institucional realista:
    1) Bajada previa (estableciendo H4 bajista desde 3795 -> 3735)
    2) Rally post-NFP (3735 -> 3768 -> caída rápida a 3751 -> rebote fuerte a 3789)
    reproduciendo zonas de reacción, re-entradas en piso agotado y techos pegados a la media.
    """
    rng = np.random.default_rng(42)
    t0 = int(datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc).timestamp())
    # Pre-historia de 24h (1440 velas M1) bajando de 3810 a 3740 para poblar H4/H1 realistas
    total = 1440 + bars
    prices = np.zeros(total)
    prices[0] = 3810.0

    # Tramo 0..1440: descenso H4 suave hacia 3740
    for i in range(1, 1440):
        drift = -0.048 + 0.35 * np.sin(i / 45.0)
        prices[i] = prices[i - 1] + drift + rng.normal(0, 0.55)

    # Tramo activo (720 min = 12h Londres/NY):
    # - 0..120: subida impulsiva 3740 -> 3760 y caída limpia 3760 -> 3751 (Trade 1 ganador + piso 3751)
    # - 120..260: rebote 3751 -> 3769, techo estirado lejos de media y caída limpia 3769 -> 3755 (Trade ganador)
    # - 260..420: falso suelo 3755 -> subida sostenida 3755 -> 3789 con micro-pullbacks alcistas y falsos techos pegados a EMA21 M5
    # - 420..720: rotación institucional NY tarde 3789 -> 3774 -> 3786
    waypoints = [
        (0, 3742.0),
        (55, 3760.5),
        (85, 3751.4),
        (145, 3769.2),
        (195, 3754.8),
        (235, 3766.5),
        (290, 3778.5),
        (315, 3775.8),
        (375, 3789.0),
        (410, 3785.2),
        (465, 3793.5),
        (560, 3776.0),
        (650, 3786.5),
        (719, 3781.0),
    ]
    wp_x = [w[0] for w in waypoints]
    wp_y = [w[1] for w in waypoints]
    base_curve = np.interp(np.arange(bars), wp_x, wp_y)
    for k in range(bars):
        idx = 1440 + k
        noise = rng.normal(0, 0.42)
        prices[idx] = base_curve[k] + noise

    rows = []
    for i in range(total):
        op = prices[i - 1] if i > 0 else prices[i]
        cl = prices[i]
        wick_up = abs(rng.normal(0.55, 0.35))
        wick_dn = abs(rng.normal(0.55, 0.35))
        # Añadir mechas de barrido en extremos locales
        if i > 1445 and abs(cl - op) > 0.7:
            if cl < op:
                wick_up += 0.9
            else:
                wick_dn += 0.9
        hi = max(op, cl) + wick_up
        lo = min(op, cl) - wick_dn
        rows.append({
            "time": t0 + i * 60,
            "open": round(op, 2),
            "high": round(hi, 2),
            "low": round(lo, 2),
            "close": round(cl, 2),
            "volume": float(int(120 + abs(cl - op) * 95)),
        })
    return pd.DataFrame(rows)


def _try_load_mt5_gold_m1(mode: str = "DEMO", bars: int = 2200) -> Optional[pd.DataFrame]:
    t_path = TERMINAL_CONFIGS.get(mode, {}).get("path")
    if not (t_path and _is_terminal_process_running(t_path)):
        return None
    conn = MT5Connector(active_mode=mode)
    if not conn.connect(mode):
        return None
    try:
        df = conn.get_ohlcv("XAUUSD", timeframe="M1", count=bars)
        if df is not None and len(df) >= 600:
            out = df.copy()
            if "time" in out.columns and np.issubdtype(out["time"].dtype, np.datetime64):
                out["time"] = (pd.to_datetime(out["time"], utc=True).astype("int64") // 10**9).astype(int)
            if "volume" not in out.columns and "tick_volume" in out.columns:
                out["volume"] = out["tick_volume"]
            return out.reset_index(drop=True)
    finally:
        conn.disconnect()
    return None


def simulate_version(df_m1_all: pd.DataFrame, version: str, start_idx: int = 1440, initial_balance: float = 5600.0) -> Dict[str, Any]:
    mapper = MicroLiquidityMapper(m15_ttl_sec=0.0, h1_ttl_sec=0.0, h4_ttl_sec=0.0)
    arch = HFTEntryArchitect(risk_pct=2.0, strategy_version=version)
    committee = HFTCommittee(risk_pct=2.0, min_approve_score=80)

    balance = initial_balance
    open_trade: Optional[Dict[str, Any]] = None
    last_exit_ctx: Optional[Dict[str, Any]] = None
    trades: List[Dict[str, Any]] = []
    cooldown_until_idx = -1

    for i in range(start_idx, len(df_m1_all)):
        bar = df_m1_all.iloc[i]
        hi = float(bar["high"])
        lo = float(bar["low"])
        cl = float(bar["close"])
        op = float(bar["open"])
        cur_time = int(bar["time"])

        # 1) Gestionar posición abierta con reglas exactas HFTTradeManager (BE +1.35R, Escudo +1.65R->+1.0R, Cobro 1:2.05)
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
                cooldown_until_idx = i + 1
                continue
            if hit_tp:
                r_mult = ((tp - entry) / risk) if side == "BUY" else ((entry - tp) / risk)
                pnl = round(open_trade["risk_usd"] * r_mult, 2)
                balance = round(balance + pnl, 2)
                trades.append({**open_trade, "exit": tp, "r": round(r_mult, 2), "pnl": pnl, "reason": "TP 1:2"})
                last_exit_ctx = {"action": side, "exit_price": tp, "exit_time": cur_time, "outcome": "WIN"}
                open_trade = None
                cooldown_until_idx = i + 1
                continue

            # Actualizar protecciones progresivas (Opción A)
            open_trade["peak_r"] = max(open_trade["peak_r"], best_r)
            pk = open_trade["peak_r"]
            be_trig = 1.15 if open_trade["is_ct"] else 1.35
            if pk >= 2.0:
                new_sl = entry + 1.65 * risk if side == "BUY" else entry - 1.65 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            elif pk >= 1.65:
                new_sl = entry + 1.00 * risk if side == "BUY" else entry - 1.00 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            elif pk >= be_trig:
                new_sl = entry + 0.12 * risk if side == "BUY" else entry - 0.12 * risk
                open_trade["sl"] = max(cur_sl, new_sl) if side == "BUY" else min(cur_sl, new_sl)
            continue

        if i < cooldown_until_idx or (i % 2 != 0):
            continue

        sub_m1 = df_m1_all.iloc[max(0, i - 1439) : i + 1]
        df_m1 = sub_m1.tail(120).reset_index(drop=True)
        df_m5 = _resample_ohlcv(sub_m1.tail(450), 5)
        df_m15 = _resample_ohlcv(sub_m1.tail(960), 15)
        df_h1 = _resample_ohlcv(sub_m1, 60)
        df_h4 = _resample_ohlcv(df_m1_all.iloc[: i + 1], 240)

        conn = _ReplayConnector({"M1": df_m1, "M5": df_m5, "M15": df_m15, "H1": df_h1, "H4": df_h4})
        spread = 0.22
        tick = {
            "symbol": "XAUUSD",
            "bid": round(cl - spread * 0.5, 2),
            "ask": round(cl + spread * 0.5, 2),
            "spread_pips": 2.2,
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

        # Estimar presión de cinta coherente con las últimas 3 velas M1
        last3 = df_m1.tail(3)
        net_move = float(last3["close"].iloc[-1] - last3["open"].iloc[0])
        rng3 = max(0.20, float((last3["high"] - last3["low"]).sum()))
        delta_pct = round(max(-45.0, min(45.0, (net_move / rng3) * 85.0)), 1)
        vel_ratio = round(min(2.2, max(0.85, abs(cl - op) / 0.55)), 2)
        abs_state = (
            "BULLISH_IGNITION" if delta_pct >= 20 else
            ("BEARISH_IGNITION" if delta_pct <= -20 else ("BULLISH_FLOW" if delta_pct >= 12 else ("BEARISH_FLOW" if delta_pct <= -12 else "NEUTRAL")))
        )
        flow = {
            "symbol": "XAUUSD",
            "ticks_per_sec": 3.5,
            "velocity_ratio": vel_ratio,
            "tick_delta_pct": delta_pct,
            "absorption_state": abs_state,
            "current_spread_pips": 2.2,
            "spread_spike_ratio": 1.0,
            "sustained_bull_pulses": 2 if delta_pct >= 10 else 0,
            "sustained_bear_pulses": 2 if delta_pct <= -10 else 0,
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
    parser.add_argument("--mode", default="DEMO", choices=["DEMO", "REAL"])
    args = parser.parse_args()

    mt5_df = _try_load_mt5_gold_m1(mode=args.mode, bars=2200)
    if mt5_df is not None:
        source_lbl = f"Velas M1 REALES de MetaTrader 5 ({args.mode}, {len(mt5_df)} barras)"
        df_all = mt5_df
        start_idx = max(400, len(df_all) - 720)
    else:
        source_lbl = "Simulación Institucional Multi-Régimen XAUUSD (H4 Bajista + Rally NFP + Rotaciones, 720m)"
        df_all = _build_realistic_gold_session(bars=720)
        start_idx = 1440

    r_v1 = simulate_version(df_all, "v1", start_idx=start_idx)
    r_v2 = simulate_version(df_all, "v2", start_idx=start_idx)

    print("=" * 78)
    print(f" COMPARATIVA CARA A CARA HFT SOLO ORO: v1 (Base) vs v2 (Optimizado)")
    print(f" Fuente: {source_lbl}")
    print("=" * 78)
    for res in (r_v1, r_v2):
        print(
            f" [{res['version'].upper()}] Trades: {res['trades_count']:2d} | "
            f"Ganadas: {res['wins']:2d} / Perdidas: {res['losses']:2d} (WR: {res['win_rate_pct']:5.1f}%) | "
            f"PF: {res['profit_factor']:4.2f} | Neto: {res['net_r']:+5.2f}R ({res['net_pnl_usd']:+7.2f} USD)"
        )
    print("=" * 78)


if __name__ == "__main__":
    main()
