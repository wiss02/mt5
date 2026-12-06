"""Replay offline del primer retesteo confirmado en velas M5 de un solo símbolo."""

import argparse
import json
import math
import sys
from pathlib import Path
from statistics import mean

import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.structure_change import analyze_structure


M5 = pd.Timedelta(minutes=5)
M15 = 3 * M5
HOLD_BARS = 6
PRICE_COLUMNS = ["open", "high", "low", "close"]
CSV_COLUMNS = ["time", *PRICE_COLUMNS, "spread"]


def load_bars(path):
    frame = pd.read_csv(path, usecols=CSV_COLUMNS)
    if frame.empty:
        raise ValueError("El CSV no contiene velas M5.")
    if pd.api.types.is_numeric_dtype(frame["time"]):
        timestamps = pd.to_datetime(frame["time"], unit="s", utc=True, errors="coerce")
    else:
        timestamps = pd.to_datetime(frame["time"], utc=True, errors="coerce")
    if (timestamps.isna().any() or not timestamps.is_monotonic_increasing
            or timestamps.duplicated().any() or (timestamps != timestamps.dt.floor("5min")).any()):
        raise ValueError("Las aperturas M5 deben estar ordenadas, alineadas a 5 minutos y sin duplicados.")
    for column in [*PRICE_COLUMNS, "spread"]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if not frame[column].map(math.isfinite).all():
            raise ValueError(f"La columna {column} contiene valores inválidos.")
    prices = frame[PRICE_COLUMNS]
    if ((prices <= 0).any().any() or (frame["spread"] < 0).any()
            or (prices.min(axis=1) != frame["low"]).any()
            or (prices.max(axis=1) != frame["high"]).any()):
        raise ValueError("Se requieren velas OHLC coherentes, precios positivos y spreads no negativos.")
    return frame.assign(time=timestamps)


def aggregate_m15(bars):
    grouped = bars.groupby(bars["time"].dt.floor("15min"))
    aggregated = grouped.agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
        count=("time", "size"),
    )
    # Con aperturas únicas alineadas a M5, tres velas en el mismo bloque son contiguas.
    return aggregated.loc[aggregated["count"] == 3, PRICE_COLUMNS].reset_index()


def replay(bars, point, extra_cost_bps=0.0):
    if not math.isfinite(point) or point <= 0:
        raise ValueError("--point debe ser positivo y finito.")
    if not math.isfinite(extra_cost_bps) or extra_cost_bps < 0:
        raise ValueError("--extra-cost-bps debe ser no negativo y finito.")

    m15 = aggregate_m15(bars)
    times = pd.DatetimeIndex(bars["time"])
    m15_ends = pd.DatetimeIndex(m15["time"]) + M15
    m15_counts = m15_ends.searchsorted(times + M5, side="right")
    # El detector trabaja con un máximo de 80 velas cerradas por temporalidad.
    seen = set()
    active_until = None
    signals = []
    for i, end in enumerate(m15_counts):
        if end < 16:
            continue
        signal_time = times[i] + M5
        signal_spread = float(bars.iloc[i]["spread"]) * point
        result = analyze_structure(
            m15.iloc[max(0, end - 80):end],
            bars.iloc[max(0, i - 79):i + 1],
            signal_time.to_pydatetime(),
            signal_spread,
        )
        structure = result["structure"]
        if structure["state"] != "CONFIRMADO":
            continue
        break_time = structure.get("break_time")
        if not break_time:
            raise ValueError("El detector no proporcionó la fecha de la ruptura confirmada.")
        if break_time in seen:
            continue
        seen.add(break_time)

        signal = {
            "break_time": break_time,
            "signal_time": signal_time.isoformat(),
            "direction": structure["direction"],
            "level": structure["level"],
            "spread_atr_pct": result["spread_atr_pct"],
        }
        signals.append(signal)
        first = i + 1
        stop = first + HOLD_BARS
        if active_until is not None and signal_time < active_until:
            signal["status"] = "SOLAPADA"
            continue
        if first >= len(times):
            signal["status"] = "SIN_ENTRADA"
            continue
        if times[first] != signal_time:
            signal["status"] = "HUECO_ENTRADA"
            continue

        active_until = signal_time + HOLD_BARS * M5
        signal["entry_time"] = signal_time.isoformat()
        window = times[first:stop]
        if window[-1] != signal_time + (len(window) - 1) * M5:
            signal["status"] = "HUECO_HORIZONTE"
            continue
        if stop > len(times):
            signal["status"] = "SIN_HORIZONTE"
            continue

        entry_bar, exit_bar = bars.iloc[first], bars.iloc[stop - 1]
        # MT5 construye las velas del CSV con Bid. El spread registrado
        # aproxima Ask en el extremo de la vela que usa la simulación.
        buying = signal["direction"] == "BULLISH"
        entry = float(entry_bar["open"] + (entry_bar["spread"] * point if buying else 0))
        exit_price = float(exit_bar["close"] + (0 if buying else exit_bar["spread"] * point))
        pnl = exit_price - entry if buying else entry - exit_price
        signal.update(
            status="MEDIDA", exit_time=active_until.isoformat(),
            entry_price=entry, exit_price=exit_price,
            net_bps=round(10_000 * pnl / entry - extra_cost_bps, 6),
        )

    returns = [signal["net_bps"] for signal in signals if signal["status"] == "MEDIDA"]
    statuses = ("MEDIDA", "SOLAPADA", "SIN_ENTRADA", "HUECO_ENTRADA", "SIN_HORIZONTE", "HUECO_HORIZONTE")
    return {
        "bars_m5": len(bars),
        "first_m5": times[0].isoformat(),
        "last_m5": times[-1].isoformat(),
        "horizon_minutes": 30,
        "point": point,
        "extra_cost_bps": extra_cost_bps,
        "confirmations": len(signals),
        "counts": {status: sum(s["status"] == status for s in signals) for status in statuses},
        "mean_net_bps": round(mean(returns), 6) if returns else None,
        "signals": signals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Mide el retorno de las rupturas confirmadas del detector a 30 min con velas M5 históricas.",
        epilog="Se usa el spread de la vela para aproximar Ask a la compra. El resultado mide una señal de estructura.",
    )
    parser.add_argument(
        "csv", type=Path,
        help="CSV de un único símbolo con columnas time,open,high,low,close,spread. "
             "time es la apertura en ISO-8601 UTC o segundos Unix. OHLC es Bid y spread se expresa en puntos.",
    )
    parser.add_argument("--point", required=True, type=float, help="Tamaño en precio de un punto del bróker.")
    parser.add_argument("--extra-cost-bps", type=float, default=0.0, help="Coste adicional fijo de ida y vuelta en pb.")
    args = parser.parse_args(argv)
    try:
        report = replay(load_bars(args.csv), args.point, args.extra_cost_bps)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Error: {error}\n")
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
