"""Lectura de cambios de estructura con velas MT5 en el reloj del propio feed."""

import math
from datetime import datetime, timedelta

import pandas as pd
from src.core.market_clock import quote_freshness


def analyze_quote_structure(m15, m5, tick) -> dict:
    """Usa el reloj bruto para alinear las barras y el reloj UTC para fechar el giro."""
    tick = tick or {}
    clock = tick.get("time")
    corrected = tick.get("time_utc")
    offset = timedelta()
    if corrected and clock:
        offset = timedelta(seconds=round(clock.timestamp() - corrected.timestamp()))
        if quote_freshness(corrected)[0] != "Reciente":
            clock = None
    bid, ask = tick.get("bid"), tick.get("ask")
    if bid is None or ask is None or not (0 < bid <= ask and math.isfinite(ask)):
        return analyze_structure(m15, m5, None, math.nan)
    spread = ask - bid
    return analyze_structure(m15, m5, clock, spread, clock_offset=offset)


def _closed_bars(frame, minutes, as_of):
    if frame is None or not {"time", "open", "high", "low", "close"} <= set(frame):
        return None
    bars = frame.tail(80)
    times = pd.DatetimeIndex(pd.to_datetime(bars["time"], utc=True, errors="coerce"))
    if times.isna().any() or not times.is_monotonic_increasing or times.duplicated().any():
        return None
    period = pd.Timedelta(minutes=minutes)
    bars = bars.set_axis(times).loc[times + period <= as_of]
    if bars.empty or as_of - (bars.index[-1] + period) >= period + pd.Timedelta(seconds=5):
        return None
    prices = bars[["open", "high", "low", "close"]]
    if (prices.isna().any().any() or (prices <= 0).any().any()
            or (prices == math.inf).any().any() or (bars.low > prices.min(axis=1)).any()
            or (bars.high < prices.max(axis=1)).any()):
        return None
    return bars


def _pivots(series, high):
    # El extremo debe superar a las dos velas de cada lado. Solo recibe barras
    # anteriores a la posible ruptura, también al reproducir una sesión pasada.
    neighbors = pd.concat([series.shift(n) for n in (-2, -1, 1, 2)], axis=1)
    extremes = neighbors.max(axis=1) if high else neighbors.min(axis=1)
    mask = series.gt(extremes) if high else series.lt(extremes)
    return series[mask & neighbors.notna().all(axis=1)].tail(2)


def analyze_structure(m15, m5, tick_time: datetime, spread_price: float, *, clock_offset=timedelta()) -> dict:
    """Evalúa ruptura M15 contra la secuencia previa de swings y retesteo M5 posterior."""
    result = {"state": "SIN_DATOS", "direction": "NEUTRAL", "level": None,
              "summary": "Faltan velas M15/M5 cerradas y recientes para evaluar el giro."}
    output = {"structure": result, "spread_atr_pct": None}
    if not isinstance(tick_time, datetime):
        return output
    # get_symbol_tick usa datetime.fromtimestamp; get_ohlcv decodifica el mismo
    # epoch con pd.to_datetime(unit='s'). Comparar en la misma escala del bróker.
    as_of = pd.Timestamp(tick_time.timestamp(), unit="s", tz="UTC")
    bars = _closed_bars(m15, 15, as_of)
    micro = _closed_bars(m5, 5, as_of)
    if bars is None or len(bars) < 16:
        return output
    prev_close = bars["close"].shift()
    tr = pd.concat([bars.high - bars.low, (bars.high - prev_close).abs(),
                    (bars.low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.tail(14).mean()
    if math.isfinite(atr) and atr > 0 and math.isfinite(spread_price) and spread_price >= 0:
        output["spread_atr_pct"] = round(100 * spread_price / atr, 2)
    if micro is None or len(micro) < 3:
        return output
    result.update(state="SIN_CAMBIO", summary="Sin ruptura reciente contra la secuencia de swings M15.")
    for i in range(len(bars) - 1, len(bars) - 5, -1):
        history = bars.iloc[:i]
        tops = _pivots(history.high, high=True)
        bottoms = _pivots(history.low, high=False)
        if len(tops) < 2 or len(bottoms) < 2:
            continue
        if tops.iloc[-1] < tops.iloc[-2] and bottoms.iloc[-1] < bottoms.iloc[-2]:
            side, label, pivot = 1, "alcista", tops
        elif tops.iloc[-1] > tops.iloc[-2] and bottoms.iloc[-1] > bottoms.iloc[-2]:
            side, label, pivot = -1, "bajista", bottoms
        else:
            continue
        level = float(pivot.iloc[-1])
        if side * (bars.close.iloc[i] - level) <= 0:
            continue
        if ((history.loc[pivot.index[-1]:, "close"] - level) * side > 0).any():
            continue
        # No interpretar el salto entre dos sesiones como ruptura intradía.
        if bars.index[i] - bars.index[i-1] != pd.Timedelta(minutes=15):
            continue
        break_end = bars.index[i] + pd.Timedelta(minutes=15)
        after = micro.loc[micro.index >= break_end]
        expected = pd.date_range(break_end, as_of - pd.Timedelta(minutes=5), freq="5min")
        max_missing = 1 if len(expected) >= 3 else 0
        if not after.index.isin(expected).all() or (len(expected) - len(after)) > max_missing:
            result.update(state="SIN_DATOS", summary="Faltan cierres M5 posteriores a la ruptura M15.")
            return output
        if ((after.close - level) * side <= 0).any() or ((bars.close.iloc[i+1:] - level) * side <= 0).any():
            result.update(summary=f"Ruptura {label} invalidada al perder el nivel {level:g}.")
            return output
        touch = after.low <= level if side == 1 else after.high >= level
        retest = (touch & ((after.close - after.open) * side > 0)).any()
        detail = "Retesteo confirmado al cierre M5" if retest else "Esperando retesteo en M5"
        result.update(state="CONFIRMADO" if retest else "RUPTURA",
                      direction="BULLISH" if side == 1 else "BEARISH",
                      level=level, break_time=(break_end - clock_offset).isoformat(),
                      summary=f"Ruptura {label} de {level:g} al cierre M15. {detail}.")
        return output
    return output
