"""
Agente Scout (Explorador de Mercado Cuantitativo Multi-Temporal H1 + M15 + M5).
Prioriza el Oro (XAUUSD) y activos principales, resolviendo automáticamente el símbolo
exacto del broker mediante RiskCalculator().resolve_symbol(symbol).
Calcula confluencias técnicas e institucionales (SMC, barridos de liquidez, Swings,
EMA21/50, RSI, ATR, MACD) y niveles estructurales de Stop Loss y Take Profit.
"""

from typing import Dict, Any, List, Optional
import pandas as pd
import ta
from src.core.risk_calculator import RiskCalculator
from src.core.structure_change import analyze_quote_structure
from src.core.market_clock import quote_freshness


DEFAULT_WATCHLIST = ["XAUUSD", "NAS100", "USOIL", "EURUSD", "GBPUSD", "USDJPY", "BTCUSD"]


class ScoutAgent:
    def __init__(self, symbols: Optional[List[str]] = None, min_confluence_score: int = 75):
        raw_symbols = list(symbols) if symbols else list(DEFAULT_WATCHLIST)
        # Priorizar siempre el Oro (XAUUSD) en la primera posición
        gold_variants = [s for s in raw_symbols if "XAU" in s.upper() or "GOLD" in s.upper()]
        others = [s for s in raw_symbols if s not in gold_variants]
        if gold_variants:
            self.symbols = gold_variants + others
        else:
            self.symbols = ["XAUUSD"] + others

        self.min_confluence_score = min_confluence_score
        self.risk_calculator = RiskCalculator()

    def _detect_liquidity_structure(
        self,
        df_m15: pd.DataFrame,
        df_m5: Optional[pd.DataFrame],
        current_price: float,
        ema21_m15: float,
        ema21_m5: float,
        atr_m15: float,
        swing_low: float,
        swing_high: float,
        h1_swing_low: float,
        h1_swing_high: float,
        digits: int,
    ) -> Dict[str, Any]:
        """
        Analiza la micro-estructura de liquidez en M15 y M5 (Smart Money Concepts / SMC):
        - Barridos de liquidez (Liquidity Sweeps) de mínimos o máximos recientes.
        - Absorción institucional (mechas de rechazo en zonas de Swing).
        - Ruptura de estructura (BOS) en M5/M15 y cercanía a resistencias/soportes H1.
        """
        sweep_type = "NONE"
        sweep_direction = "NEUTRAL"
        notes: List[str] = []

        # Evaluar barrido de mínimos/máximos en M15
        if len(df_m15) >= 20:
            prev_low_pool = float(df_m15["low"].iloc[-20:-3].min())
            prev_high_pool = float(df_m15["high"].iloc[-20:-3].max())
            recent_min_low = float(df_m15["low"].iloc[-3:].min())
            recent_max_high = float(df_m15["high"].iloc[-3:].max())
            last_close_m15 = float(df_m15["close"].iloc[-1])
            last_open_m15 = float(df_m15["open"].iloc[-1])
            last_low_m15 = float(df_m15["low"].iloc[-1])
            last_high_m15 = float(df_m15["high"].iloc[-1])

            lower_wick = min(last_open_m15, last_close_m15) - last_low_m15
            upper_wick = last_high_m15 - max(last_open_m15, last_close_m15)

            if recent_min_low <= prev_low_pool + (0.15 * atr_m15) and last_close_m15 > prev_low_pool:
                sweep_type = "BULLISH_LIQUIDITY_SWEEP"
                sweep_direction = "BULLISH"
                notes.append(
                    f"Barrido de liquidez alcista (Stop Hunt bajo {round(prev_low_pool, digits)}) con absorción compradora en M15"
                )
            elif recent_max_high >= prev_high_pool - (0.15 * atr_m15) and last_close_m15 < prev_high_pool:
                sweep_type = "BEARISH_LIQUIDITY_SWEEP"
                sweep_direction = "BEARISH"
                notes.append(
                    f"Barrido de liquidez bajista (Upthrust sobre {round(prev_high_pool, digits)}) con rechazo vendedor en M15"
                )
            elif lower_wick >= 0.45 * atr_m15 and last_close_m15 >= last_open_m15:
                sweep_type = "BULLISH_ORDER_BLOCK_ABSORPTION"
                sweep_direction = "BULLISH"
                notes.append("Mecha de absorción institucional compradora en soporte M15")
            elif upper_wick >= 0.45 * atr_m15 and last_close_m15 <= last_open_m15:
                sweep_type = "BEARISH_SUPPLY_REJECTION"
                sweep_direction = "BEARISH"
                notes.append("Mecha de rechazo institucional vendedora en zona de oferta M15")

        # Evaluar flujo en M5 (micro-estructura inmediata)
        m5_trend = "NEUTRAL"
        if df_m5 is not None and len(df_m5) >= 20:
            last_close_m5 = float(df_m5["close"].iloc[-1])
            prev_m5_low = float(df_m5["low"].iloc[-12:-2].min())
            prev_m5_high = float(df_m5["high"].iloc[-12:-2].max())
            recent_m5_low = float(df_m5["low"].iloc[-2:].min())
            recent_m5_high = float(df_m5["high"].iloc[-2:].max())

            if last_close_m5 > ema21_m5:
                m5_trend = "BULLISH"
                if recent_m5_low <= prev_m5_low and last_close_m5 > prev_m5_low and sweep_type == "NONE":
                    sweep_type = "M5_BULLISH_SWEEP"
                    sweep_direction = "BULLISH"
                    notes.append(
                        f"Micro-barrido de mínimos en M5 ({round(prev_m5_low, digits)}) y recuperación sobre EMA21 M5"
                    )
            elif last_close_m5 < ema21_m5:
                m5_trend = "BEARISH"
                if recent_m5_high >= prev_m5_high and last_close_m5 < prev_m5_high and sweep_type == "NONE":
                    sweep_type = "M5_BEARISH_SWEEP"
                    sweep_direction = "BEARISH"
                    notes.append(
                        f"Micro-barrido de máximos en M5 ({round(prev_m5_high, digits)}) y caída bajo EMA21 M5"
                    )

        # Evaluar distancia a techo/piso H1
        dist_to_h1_high_atr = abs(h1_swing_high - current_price) / atr_m15 if atr_m15 > 0 else 99.0
        dist_to_h1_low_atr = abs(current_price - h1_swing_low) / atr_m15 if atr_m15 > 0 else 99.0

        near_h1_resistance = dist_to_h1_high_atr <= 0.85
        near_h1_support = dist_to_h1_low_atr <= 0.85

        if near_h1_resistance:
            notes.append(f"Precio cerca de resistencia mayor H1 ({round(h1_swing_high, digits)})")
        if near_h1_support:
            notes.append(f"Precio en soporte mayor H1 ({round(h1_swing_low, digits)})")

        if not notes:
            if current_price > ema21_m15 and m5_trend == "BULLISH":
                notes.append(
                    f"Flujo institucional alcista sostenido sobre soporte {round(swing_low, digits)} (M15/M5)"
                )
            elif current_price < ema21_m15 and m5_trend == "BEARISH":
                notes.append(
                    f"Flujo institucional bajista bajo resistencia {round(swing_high, digits)} (M15/M5)"
                )
            else:
                notes.append(
                    f"Rango de equilibrio entre liquidez inferior {round(swing_low, digits)} y superior {round(swing_high, digits)}"
                )

        return {
            "type": sweep_type,
            "direction": sweep_direction,
            "m5_trend": m5_trend,
            "near_h1_resistance": near_h1_resistance,
            "near_h1_support": near_h1_support,
            "dist_to_h1_high_atr": round(dist_to_h1_high_atr, 2),
            "dist_to_h1_low_atr": round(dist_to_h1_low_atr, 2),
            "summary": " | ".join(notes),
        }

    def analyze_symbol(self, connector, symbol: str) -> Dict[str, Any]:
        """
        Realiza un análisis multi-temporal completo (H1 + M15 + M5) de un símbolo.
        Resuelve primero el símbolo real del broker con RiskCalculator().resolve_symbol(symbol).
        """
        resolved_symbol = self.risk_calculator.resolve_symbol(symbol) or symbol

        tick = connector.get_symbol_tick(resolved_symbol)
        if not tick and resolved_symbol != symbol:
            tick = connector.get_symbol_tick(symbol)
            if tick:
                resolved_symbol = symbol

        if not tick:
            return {
                "symbol": symbol,
                "broker_symbol": resolved_symbol,
                "status": "ERROR",
                "reason": f"No se pudo obtener tick en vivo para {resolved_symbol}",
            }

        if tick.get("time_utc") and quote_freshness(tick["time_utc"])[0] != "Reciente":
            return {"symbol": symbol, "broker_symbol": resolved_symbol, "status": "WAITING_DATA",
                    "reason": "La cotización del bróker está desactualizada."}

        digits = tick.get("digits", 5)
        point = tick.get("point", 0.00001)
        divisor = 10 if digits in [3, 5] else 1
        spread_price = abs(tick["ask"] - tick["bid"])

        # 1. Análisis Macro (H1) para determinar la dirección y estructura institucional
        df_h1 = connector.get_ohlcv(resolved_symbol, timeframe="H1", count=201)
        if df_h1 is None or len(df_h1) < 50:
            return {
                "symbol": symbol,
                "broker_symbol": resolved_symbol,
                "status": "WAITING_DATA",
                "reason": "Datos insuficientes en H1",
            }

        ema50_h1 = float(ta.trend.ema_indicator(df_h1["close"], window=50).iloc[-1])
        ema200_h1 = (float(ta.trend.ema_indicator(df_h1["close"], window=200).iloc[-1])
                     if len(df_h1) >= 200 else None)
        rsi_h1 = float(ta.momentum.rsi(df_h1["close"], window=14).iloc[-1])
        last_h1_close = float(df_h1["close"].iloc[-1])
        h1_swing_high = float(df_h1["high"].iloc[-24:].max())
        h1_swing_low = float(df_h1["low"].iloc[-24:].min())

        macro_trend = "NEUTRAL"
        if ema200_h1 is not None and last_h1_close > ema50_h1 and ema50_h1 >= ema200_h1:
            macro_trend = "BULLISH"
        elif ema200_h1 is not None and last_h1_close < ema50_h1 and ema50_h1 <= ema200_h1:
            macro_trend = "BEARISH"
        elif last_h1_close > ema50_h1 and rsi_h1 >= 53.0:
            macro_trend = "BULLISH"
        elif last_h1_close < ema50_h1 and rsi_h1 <= 47.0:
            macro_trend = "BEARISH"

        # 2. Análisis Táctico (M15) para estructura intermedia y momentum
        df_m15 = connector.get_ohlcv(resolved_symbol, timeframe="M15", count=100)
        if df_m15 is None or len(df_m15) < 35:
            return {
                "symbol": symbol,
                "broker_symbol": resolved_symbol,
                "status": "WAITING_DATA",
                "reason": "Datos insuficientes en M15",
            }

        close_m15 = df_m15["close"]
        high_m15 = df_m15["high"]
        low_m15 = df_m15["low"]

        ema9 = float(ta.trend.ema_indicator(close_m15, window=9).iloc[-1])
        ema21_series = ta.trend.ema_indicator(close_m15, window=21)
        ema21 = float(ema21_series.iloc[-1])
        ema50 = float(ta.trend.ema_indicator(close_m15, window=50).iloc[-1])
        rsi = float(ta.momentum.rsi(close_m15, window=14).iloc[-1])
        macd_line = float(ta.trend.macd(close_m15).iloc[-1])
        macd_signal = float(ta.trend.macd_signal(close_m15).iloc[-1])
        macd_diff = float(ta.trend.macd_diff(close_m15).iloc[-1])
        atr = float(ta.volatility.average_true_range(high_m15, low_m15, close_m15, window=14).iloc[-1])

        # Métrica Matemática v4+ en M15: Eficiencia de Camino de Kaufman (ER) + Conteo de Latigazos sobre EMA21
        er_win = min(10, len(close_m15) - 1)
        if er_win >= 4:
            c_tail = close_m15.iloc[-(er_win + 1):].astype(float)
            net_disp_m15 = abs(float(c_tail.iloc[-1]) - float(c_tail.iloc[0]))
            tot_path_m15 = float(c_tail.diff().abs().sum())
            kaufman_er_m15 = round(net_disp_m15 / tot_path_m15, 3) if tot_path_m15 > 0 else 0.35
        else:
            kaufman_er_m15 = 0.35
        whip_win = min(12, len(close_m15) - 1)
        if whip_win >= 4:
            above_e21 = close_m15.iloc[-(whip_win + 1):].astype(float) > ema21_series.iloc[-(whip_win + 1):].astype(float)
            ema21_whipsaws_12 = int((above_e21 != above_e21.shift(1)).iloc[1:].sum())
        else:
            ema21_whipsaws_12 = 0

        swing_low_m15 = float(low_m15.iloc[-12:].min())
        swing_high_m15 = float(high_m15.iloc[-12:].max())

        # 3. Análisis Micro de Precisión (M5) para gatillo, swings, EMAs y aceleración
        df_m5 = connector.get_ohlcv(resolved_symbol, timeframe="M5", count=100)
        observation = analyze_quote_structure(df_m15, df_m5, tick)
        if df_m5 is not None and len(df_m5) >= 30:
            close_m5 = df_m5["close"]
            high_m5 = df_m5["high"]
            low_m5 = df_m5["low"]
            ema9_m5 = float(ta.trend.ema_indicator(close_m5, window=9).iloc[-1])
            ema21_m5 = float(ta.trend.ema_indicator(close_m5, window=21).iloc[-1])
            ema50_m5 = float(ta.trend.ema_indicator(close_m5, window=50).iloc[-1])
            rsi_m5 = float(ta.momentum.rsi(close_m5, window=14).iloc[-1])
            atr_m5 = float(ta.volatility.average_true_range(high_m5, low_m5, close_m5, window=14).iloc[-1])
            macd_diff_m5 = float(ta.trend.macd_diff(close_m5).iloc[-1])
            swing_low_m5 = float(low_m5.iloc[-12:].min())
            swing_high_m5 = float(high_m5.iloc[-12:].max())
            m5_bull_candle = float(close_m5.iloc[-1]) >= float(df_m5["open"].iloc[-1])
            last_3_bodies = (close_m5.iloc[-3:] - df_m5["open"].iloc[-3:]).abs().mean()
            acceleration_ratio = round(float(last_3_bodies / atr_m5), 2) if atr_m5 > 0 else 1.0
        else:
            ema9_m5 = ema9
            ema21_m5 = ema21
            ema50_m5 = ema50
            rsi_m5 = rsi
            atr_m5 = atr * 0.6
            macd_diff_m5 = macd_diff
            swing_low_m5 = float(low_m15.iloc[-6:].min())
            swing_high_m5 = float(high_m15.iloc[-6:].max())
            m5_bull_candle = float(close_m15.iloc[-1]) >= float(df_m15["open"].iloc[-1])
            acceleration_ratio = 1.0

        # Geometría Precio A -> Precio B + Respeto de EMAs (9, 21, 50)
        is_bull_geometry = (ema9_m5 >= ema21_m5) or (ema9 >= ema21 and float(close_m15.iloc[-1]) >= ema21)
        if is_bull_geometry:
            price_a = round(swing_low_m5 if swing_low_m5 > 0 else swing_low_m15, digits)
            price_b = round(max(swing_high_m15, h1_swing_high), digits)
            ema_respect = float(close_m15.iloc[-1]) >= ema21 or float(low_m15.iloc[-1]) >= ema50
        else:
            price_a = round(swing_high_m5 if swing_high_m5 > 0 else swing_high_m15, digits)
            price_b = round(min(swing_low_m15, h1_swing_low), digits)
            ema_respect = float(close_m15.iloc[-1]) <= ema21 or float(high_m15.iloc[-1]) <= ema50

        swing_low = min(swing_low_m15, swing_low_m5)
        swing_high = max(swing_high_m15, swing_high_m5)
        range_low_6h = float(low_m15.iloc[-24:].min())
        range_high_6h = float(high_m15.iloc[-24:].max())
        if df_h1 is not None and len(df_h1) >= 6:
            range_low_24h = float(df_h1["low"].iloc[-24:].min())
            range_high_24h = float(df_h1["high"].iloc[-24:].max())
        else:
            range_low_24h = float(low_m15.min())
            range_high_24h = float(high_m15.max())

        current_price = tick["bid"] if macro_trend == "BEARISH" else tick["ask"]
        range_span_6h = max(range_high_6h - range_low_6h, point)
        range_pos_pct = round(((current_price - range_low_6h) / range_span_6h) * 100.0, 1)
        range_span_24h = max(range_high_24h - range_low_24h, point)
        range_pos_pct_24h = round(((current_price - range_low_24h) / range_span_24h) * 100.0, 1)
        dist_ema21_atr = round((current_price - ema21) / max(atr, point), 2)
        last_6_m15_candles = [
            {
                "o": round(float(row["open"]), digits),
                "h": round(float(row["high"]), digits),
                "l": round(float(row["low"]), digits),
                "c": round(float(row["close"]), digits),
            }
            for _, row in df_m15.iloc[-6:].iterrows()
        ]

        liquidity_info = self._detect_liquidity_structure(
            df_m15=df_m15,
            df_m5=df_m5,
            current_price=current_price,
            ema21_m15=ema21,
            ema21_m5=ema21_m5,
            atr_m15=atr,
            swing_low=swing_low,
            swing_high=swing_high,
            h1_swing_low=h1_swing_low,
            h1_swing_high=h1_swing_high,
            digits=digits,
        )

        score = 0
        reasons: List[str] = []
        signal = "HOLD"
        entry_price = current_price
        sl_price = 0.0
        tp_price = 0.0
        target_1_to_2 = 0.0
        locked_sl_at_1_to_2 = 0.0

        is_oil = self.risk_calculator.is_oil_symbol(resolved_symbol) or self.risk_calculator.is_oil_symbol(symbol)
        is_gold = ("XAU" in resolved_symbol.upper()) or ("GOLD" in resolved_symbol.upper()) or ("XAU" in symbol.upper())
        micro_swing_low_m5 = float(df_m5["low"].iloc[-6:].min()) if (df_m5 is not None and len(df_m5) >= 6) else swing_low_m5
        micro_swing_high_m5 = float(df_m5["high"].iloc[-6:].max()) if (df_m5 is not None and len(df_m5) >= 6) else swing_high_m5
        spread_atr_ratio = (spread_price / atr) if atr > 0 else 0.0

        # Detección de tren en contra / Short Squeeze o Cuchillo Cayendo en M15 + M5 + H1
        closed_m15_slice = df_m15.iloc[-4:-1] if len(df_m15) >= 4 else df_m15
        bull_m15_streak = int((closed_m15_slice["close"] > closed_m15_slice["open"]).sum())
        bear_m15_streak = int((closed_m15_slice["close"] < closed_m15_slice["open"]).sum())
        curr_m15_bull = float(close_m15.iloc[-1]) >= float(df_m15["open"].iloc[-1])
        h1_body_atr = round((float(df_h1["close"].iloc[-1]) - float(df_h1["open"].iloc[-1])) / max(atr, point), 2)

        m15_bull_squeeze = (
            float(close_m15.iloc[-1]) > (ema50 + 0.15 * atr)
            and ema9 > ema21
            and liquidity_info["m5_trend"] == "BULLISH"
        )
        m15_bear_collapse = (
            float(close_m15.iloc[-1]) < (ema50 - 0.15 * atr)
            and ema9 < ema21
            and liquidity_info["m5_trend"] == "BEARISH"
        )

        struct_obs = observation.get("structure") if isinstance(observation.get("structure"), dict) else {}
        struct_state = str(struct_obs.get("state", ""))
        struct_dir = str(struct_obs.get("direction", "NEUTRAL"))

        sell_into_train = (
            m15_bull_squeeze
            or (bull_m15_streak >= 3 and curr_m15_bull and liquidity_info["m5_trend"] != "BEARISH")
            or (h1_body_atr >= 1.35 and liquidity_info["m5_trend"] == "BULLISH")
            or (struct_state == "CONFIRMADO" and struct_dir == "BULLISH")
        )
        buy_into_knife = (
            m15_bear_collapse
            or (bear_m15_streak >= 3 and (not curr_m15_bull) and liquidity_info["m5_trend"] != "BULLISH")
            or (h1_body_atr <= -1.35 and liquidity_info["m5_trend"] == "BEARISH")
            or (struct_state == "CONFIRMADO" and struct_dir == "BEARISH")
        )
        counter_momentum_trap: Optional[str] = None

        tactical_bear_reversal = (
            m15_bear_collapse
            and ema9 < ema21
            and liquidity_info["m5_trend"] == "BEARISH"
        ) or (
            struct_state == "CONFIRMADO" and struct_dir == "BEARISH"
        )
        tactical_bull_reversal = (
            m15_bull_squeeze
            and ema9 > ema21
            and liquidity_info["m5_trend"] == "BULLISH"
        ) or (
            struct_state == "CONFIRMADO" and struct_dir == "BULLISH"
        )

        # Modo Táctico Ágil M5 exclusivo para Oro (XAUUSD): captura retrocesos y continuaciones limpias de M5
        # sin esperar el rezago de EMA50 H1, respetando siempre Anti-Piso/Anti-Techo y filtros anti-cuchillo/squeeze.
        gold_m5_bull_wave = bool(
            is_gold
            and not buy_into_knife
            and ema9_m5 > ema21_m5 >= (ema50_m5 - 0.15 * atr_m5)
            and float(close_m15.iloc[-1]) >= (ema21 - 0.35 * atr)
            and m5_bull_candle
            and 36.0 <= rsi_m5 <= 68.0
            and abs(current_price - ema21_m5) <= 1.40 * atr_m5
        )
        gold_m5_bear_wave = bool(
            is_gold
            and not sell_into_train
            and ema9_m5 < ema21_m5 <= (ema50_m5 + 0.15 * atr_m5)
            and float(close_m15.iloc[-1]) <= (ema21 + 0.35 * atr)
            and (not m5_bull_candle)
            and 32.0 <= rsi_m5 <= 64.0
            and abs(current_price - ema21_m5) <= 1.40 * atr_m5
        )

        # Walk-Forward M15 6H Institutional Upthrust / Liquidity Sweep (validado en USOUSD.pc SOLO VENTA PF=1.71-2.12 y XAUUSD.pc PF=2.08)
        walkforward_m15_sweep = False
        wf_m15_bull = False
        wf_m15_bear = False
        wf_m15_sl_raw = 0.0
        wf_m15_opp_lvl = 0.0
        if len(df_m15) >= 28:
            c15_idx = -2 if len(df_m15) >= 3 else -1
            if "time" in df_m15.columns and tick.get("broker_time"):
                try:
                    t15_last = int(pd.Timestamp(df_m15["time"].iloc[-1]).timestamp()) if not isinstance(df_m15["time"].iloc[-1], (int, float)) else int(df_m15["time"].iloc[-1])
                    if (t15_last + 900) <= int(tick["broker_time"]):
                        c15_idx = -1
                except Exception:
                    pass
            pos15 = (len(df_m15) + c15_idx) if c15_idx < 0 else c15_idx
            pos15 = max(2, min(len(df_m15) - 1, pos15))
            c15_cl = float(close_m15.iloc[pos15])
            o15_cl = float(df_m15["open"].iloc[pos15])
            h15_cl = float(high_m15.iloc[pos15])
            l15_cl = float(low_m15.iloc[pos15])
            rng15_cl = max(h15_cl - l15_cl, point)
            atr15_s = ta.volatility.average_true_range(high_m15, low_m15, close_m15, window=14)
            rsi15_s = ta.momentum.rsi(close_m15, window=14)
            atr15_cl = max(float(atr15_s.iloc[pos15]) if not pd.isna(atr15_s.iloc[pos15]) else atr, point * 4.0)
            rsi15_cl = float(rsi15_s.iloc[pos15]) if not pd.isna(rsi15_s.iloc[pos15]) else rsi
            hi24_cl = float(high_m15.iloc[max(0, pos15 - 24):pos15].max())
            lo24_cl = float(low_m15.iloc[max(0, pos15 - 24):pos15].min())
            sw15_lo = min(l15_cl, float(low_m15.iloc[pos15 - 1]))
            sw15_hi = max(h15_cl, float(high_m15.iloc[pos15 - 1]))
            bull_disp15 = c15_cl > o15_cl and (c15_cl - o15_cl) >= 0.45 * rng15_cl and (h15_cl - c15_cl) <= 0.28 * rng15_cl
            bear_disp15 = c15_cl < o15_cl and (o15_cl - c15_cl) >= 0.45 * rng15_cl and (c15_cl - l15_cl) <= 0.28 * rng15_cl
            vol15_col = "volume" if "volume" in df_m15.columns else ("tick_volume" if "tick_volume" in df_m15.columns else None)
            vol15_rel = 1.0
            if vol15_col is not None and pos15 >= 5:
                v15_ser = df_m15[vol15_col].astype(float)
                v15_ma20 = float(v15_ser.iloc[max(0, pos15 - 20):pos15].mean())
                if v15_ma20 > 0:
                    vol15_rel = float(v15_ser.iloc[pos15]) / v15_ma20
            r1_m15_ok = (vol15_rel >= 0.80) and (rng15_cl <= 1.42 * atr15_cl)
            box24_ok = (hi24_cl - lo24_cl) >= (2.2 * atr15_cl)
            near_m15_close = abs(current_price - c15_cl) <= (0.45 * atr15_cl)

            if r1_m15_ok and (not is_oil) and macro_trend == "BULLISH" and box24_ok and near_m15_close and sw15_lo <= lo24_cl and ((lo24_cl - sw15_lo) <= 0.85 * atr15_cl) and c15_cl > (lo24_cl + 0.10 * atr15_cl) and bull_disp15 and rsi15_cl <= 46.0:
                cand_sl_d = max(1.05 * atr15_cl, min(2.2 * atr15_cl, abs(tick["ask"] - (sw15_lo - 0.25 * atr15_cl))))
                if ((hi24_cl - tick["ask"]) / max(cand_sl_d, point)) >= 1.90:
                    wf_m15_bull = True
                    wf_m15_sl_raw = sw15_lo - 0.25 * atr15_cl
                    wf_m15_opp_lvl = hi24_cl
            elif r1_m15_ok and macro_trend == "BEARISH" and box24_ok and near_m15_close and sw15_hi >= hi24_cl and ((sw15_hi - hi24_cl) <= 0.85 * atr15_cl) and c15_cl < (hi24_cl - 0.10 * atr15_cl) and bear_disp15 and rsi15_cl >= 54.0 and range_pos_pct >= 45.0:
                cand_sl_d = max(1.05 * atr15_cl, min(2.2 * atr15_cl, abs((sw15_hi + 0.25 * atr15_cl) - tick["bid"])))
                if ((tick["bid"] - lo24_cl) / max(cand_sl_d, point)) >= 1.90:
                    wf_m15_bear = True
                    wf_m15_sl_raw = sw15_hi + 0.25 * atr15_cl
                    wf_m15_opp_lvl = lo24_cl

        if wf_m15_bear:
            sell_into_train = False
        if wf_m15_bull:
            buy_into_knife = False

        # Higiene de Spread vs ATR: no proponer entradas en pares Cent cuyo spread devora > 12% del ATR M15
        if spread_atr_ratio > 0.12:
            score = 25
            signal = "HOLD"
            reasons.append(
                f"Spread antieconómico ({spread_atr_ratio * 100:.1f}% del ATR M15 > 12% máx): descartado a favor de activos limpios como XAUUSD"
            )
        elif wf_m15_bear:
            walkforward_m15_sweep = True
            signal = "SELL"
            score = 89
            entry_price = tick["bid"]
            sl_dist = max(1.05 * atr, min(2.2 * atr, abs(wf_m15_sl_raw - entry_price)))
            sl_price = entry_price + sl_dist
            target_1_to_2 = entry_price - (2.0 * sl_dist)
            locked_sl_at_1_to_2 = entry_price - (1.65 * sl_dist)
            tp_price = entry_price - (2.08 * sl_dist)
            reasons.append(
                f"Barrido Institucional Walk-Forward M15 de Techo 6H (Upthrust rechazado hacia {round(wf_m15_opp_lvl, digits)}, pista >= 1.90R) (+89)"
            )
        elif wf_m15_bull and not is_oil:
            walkforward_m15_sweep = True
            signal = "BUY"
            score = 89
            entry_price = tick["ask"]
            sl_dist = max(1.05 * atr, min(2.2 * atr, abs(entry_price - wf_m15_sl_raw)))
            sl_price = entry_price - sl_dist
            target_1_to_2 = entry_price + (2.0 * sl_dist)
            locked_sl_at_1_to_2 = entry_price + (1.65 * sl_dist)
            tp_price = entry_price + (2.08 * sl_dist)
            reasons.append(
                f"Barrido Institucional Walk-Forward M15 de Soporte 6H (Stop-Hunt absorbido hacia {round(wf_m15_opp_lvl, digits)}, pista >= 1.90R) (+89)"
            )
        # === EVALUACIÓN DE COMPRA (BUY) (Desactivada para Petróleo: Petróleo es SOLO VENTA) ===
        elif not is_oil and not tactical_bear_reversal and (
            (macro_trend == "BULLISH" and not buy_into_knife)
            or tactical_bull_reversal
            or gold_m5_bull_wave
            or (
                macro_trend == "NEUTRAL"
                and liquidity_info["direction"] == "BULLISH"
                and float(close_m15.iloc[-1]) > ema21
            )
        ):
            if macro_trend == "BULLISH":
                score += 30
                reasons.append("Tendencia Macro H1 Alcista (+30)")
            elif struct_state == "CONFIRMADO" and struct_dir == "BULLISH":
                score += 28
                reasons.append(f"Giro Estructural M15+M5 Confirmado ({struct_obs.get('summary')}) (+28)")
            elif gold_m5_bull_wave:
                score += 28
                reasons.append("Ola Táctica M5 Oro: abanico EMA 9/21/50 M5 alcista con absorción compradora (+28)")
            else:
                score += 20
                reasons.append("Giro de estructura alcista M15/M5 sobre EMA21 (+20)")

            if struct_state == "CONFIRMADO" and struct_dir == "BULLISH" and macro_trend == "BULLISH":
                score += 12
                reasons.append(f"Retesteo M5 confirmado sobre ruptura M15 ({struct_obs.get('level')}) (+12)")
            elif struct_state == "RUPTURA" and struct_dir == "BULLISH":
                score -= 8
                reasons.append("Ruptura M15 alcista reciente: esperando cierre de retesteo en M5 (-8)")

            dist_to_ema21 = abs(current_price - ema21)
            if buy_into_knife:
                score -= 35
                counter_momentum_trap = (
                    f"Desplome bajista activo en M15/M5 (bajo EMA50 {round(ema50, digits)} o {bear_m15_streak} velas M15 bajistas sin freno)"
                )
                reasons.append(f"Filtro Anti-Cuchillo: {counter_momentum_trap} (-35)")
            elif (dist_to_ema21 <= (1.25 * atr) or (is_gold and abs(current_price - ema21_m5) <= 1.35 * atr_m5)) and range_pos_pct <= 72.0:
                score += 20
                reasons.append(f"Precio en pullback/zona de valor EMA21 (Rango 6h: {range_pos_pct:.0f}%) (+20)")
            elif dist_ema21_atr > 1.55 or range_pos_pct >= 80.0:
                score -= 25
                reasons.append(f"Sobreextendido en techo (Rango 6h: {range_pos_pct:.0f}%, +{dist_ema21_atr} ATR) (-25)")

            if 36 <= rsi <= 66:
                score += 15
                reasons.append(f"RSI M15 saludable ({rsi:.1f}) con espacio de expansión (+15)")

            if macd_diff > 0 or macd_diff_m5 > 0:
                score += 15
                reasons.append("MACD histograma positivo en M15/M5 (+15)")

            if liquidity_info["direction"] == "BULLISH":
                score += 15
                reasons.append(f"SMC Liquidez: {liquidity_info['summary']} (+15)")
            elif liquidity_info["m5_trend"] == "BULLISH" and m5_bull_candle:
                score += 10
                reasons.append("Micro-estructura M5 alcista sobre EMA21 (+10)")

            if curr_m15_bull:
                score += 10
                reasons.append("Vela de confirmación compradora M15 (+10)")

            if ema_respect and ema9_m5 >= ema21_m5:
                score += 15
                reasons.append(f"Estructura Precio A ({price_a}) -> Precio B ({price_b}) respetando abanico EMA 9/21/50 (+15)")
            if acceleration_ratio >= 0.55 and not buy_into_knife:
                score += 10
                reasons.append(f"Aceleración de impulso activa ({acceleration_ratio}x ATR M5) (+10)")

            score = max(0, min(100, score))
            if score >= self.min_confluence_score and range_pos_pct <= 75.0 and not buy_into_knife:
                signal = "BUY"
                entry_price = tick["ask"]
                if is_gold:
                    protection_buffer = (0.22 * atr_m5) + spread_price
                    raw_sl = (micro_swing_low_m5 if micro_swing_low_m5 < entry_price else swing_low_m5) - protection_buffer
                    sl_dist = max(0.80 * atr_m5, min(1.45 * atr, entry_price - raw_sl))
                else:
                    protection_buffer = (0.30 * atr) + spread_price
                    raw_sl = swing_low - protection_buffer
                    sl_dist = max(0.95 * atr, min(1.70 * atr, entry_price - raw_sl))
                sl_price = entry_price - sl_dist
                target_1_to_2 = entry_price + (2.0 * sl_dist)
                locked_sl_at_1_to_2 = entry_price + (1.2 * sl_dist)
                tp_price = entry_price + (2.08 * sl_dist)

        # === EVALUACIÓN DE VENTA (SELL) ===
        elif (
            macro_trend == "BEARISH"
            or tactical_bear_reversal
            or gold_m5_bear_wave
            or (is_oil and float(close_m15.iloc[-1]) < ema21 and not sell_into_train)
            or (
                macro_trend == "NEUTRAL"
                and (liquidity_info["direction"] == "BEARISH" or liquidity_info["m5_trend"] == "BEARISH")
                and float(close_m15.iloc[-1]) < ema21
            )
        ):
            if macro_trend == "BEARISH":
                score += 30
                reasons.append("Tendencia Macro H1 Bajista (+30)")
            elif struct_state == "CONFIRMADO" and struct_dir == "BEARISH":
                score += 28
                reasons.append(f"Giro Estructural M15+M5 Confirmado ({struct_obs.get('summary')}) (+28)")
            elif gold_m5_bear_wave:
                score += 28
                reasons.append("Ola Táctica M5 Oro: abanico EMA 9/21/50 M5 bajista con presión vendedora (+28)")
            elif tactical_bear_reversal:
                score += 26
                reasons.append("Ruptura bajista táctica M15+M5 bajo EMA 21/50 (+26)")
            else:
                score += 20
                reasons.append("Giro de estructura bajista M15/M5 bajo EMA21 (+20)")

            if struct_state == "CONFIRMADO" and struct_dir == "BEARISH" and macro_trend == "BEARISH":
                score += 12
                reasons.append(f"Retesteo M5 confirmado bajo ruptura M15 ({struct_obs.get('level')}) (+12)")
            elif struct_state == "RUPTURA" and struct_dir == "BEARISH":
                score -= 8
                reasons.append("Ruptura M15 bajista reciente: esperando cierre de retesteo en M5 (-8)")

            dist_to_ema21 = abs(current_price - ema21)
            min_sell_zone = 45.0 if is_oil else 35.0
            if sell_into_train:
                score -= 35
                counter_momentum_trap = (
                    f"Short Squeeze / impulso alcista activo en M15/M5 (sobre EMA50 {round(ema50, digits)} o {bull_m15_streak} velas M15 alcistas sin rechazo)"
                )
                reasons.append(f"Filtro Anti-Squeeze: {counter_momentum_trap} (-35)")
            elif (dist_to_ema21 <= (1.25 * atr) or (is_gold and abs(current_price - ema21_m5) <= 1.35 * atr_m5)) and range_pos_pct >= min_sell_zone:
                score += 20
                reasons.append(f"Precio en pullback/oferta dinámica EMA21 (Rango 6h: {range_pos_pct:.0f}%) (+20)")
            elif dist_ema21_atr < -1.45 or range_pos_pct < (45.0 if is_oil else 35.0):
                score -= 25
                reasons.append(f"Sobreextendido en piso (Rango 6h: {range_pos_pct:.0f}%, {dist_ema21_atr} ATR — prohibido vender en suelo) (-25)")

            if 34 <= rsi <= 64:
                score += 15
                reasons.append(f"RSI M15 saludable ({rsi:.1f}) con margen de caída (+15)")

            if macd_diff < 0 or macd_diff_m5 < 0:
                score += 15
                reasons.append("MACD histograma negativo en M15/M5 (+15)")

            if liquidity_info["direction"] == "BEARISH":
                score += 15
                reasons.append(f"SMC Liquidez: {liquidity_info['summary']} (+15)")
            elif liquidity_info["m5_trend"] == "BEARISH" and not m5_bull_candle:
                score += 10
                reasons.append("Micro-estructura M5 bajista bajo EMA21 (+10)")

            if not curr_m15_bull:
                score += 10
                reasons.append("Vela de confirmación vendedora M15 (+10)")

            if ema_respect and ema9_m5 <= ema21_m5:
                score += 15
                reasons.append(f"Estructura Precio A ({price_a}) -> Precio B ({price_b}) respetando abanico bajista EMA 9/21/50 (+15)")
            if acceleration_ratio >= 0.55 and not sell_into_train:
                score += 10
                reasons.append(f"Aceleración de caída activa ({acceleration_ratio}x ATR M5) (+10)")

            score = max(0, min(100, score))
            if score >= self.min_confluence_score and range_pos_pct >= (45.0 if is_oil else 35.0) and not sell_into_train:
                signal = "SELL"
                entry_price = tick["bid"]
                if is_gold:
                    protection_buffer = (0.22 * atr_m5) + spread_price
                    raw_sl = (micro_swing_high_m5 if micro_swing_high_m5 > entry_price else swing_high_m5) + protection_buffer
                    sl_dist = max(0.80 * atr_m5, min(1.45 * atr, raw_sl - entry_price))
                else:
                    protection_buffer = (0.30 * atr) + spread_price
                    raw_sl = swing_high + protection_buffer
                    sl_dist = max(0.95 * atr, min(1.70 * atr, raw_sl - entry_price))
                sl_price = entry_price + sl_dist
                target_1_to_2 = entry_price - (2.0 * sl_dist)
                locked_sl_at_1_to_2 = entry_price - (1.2 * sl_dist)
                tp_price = entry_price - (2.08 * sl_dist)

        else:
            score = 45 if is_oil else 40
            if is_oil:
                reasons.append(
                    f"🛢️ Regla Petróleo (SOLO VENTA): Esperando rechazo en techo Precio A ({price_a}) + confirmación de noticias para VENDER hacia Precio B ({price_b})"
                )
            else:
                reasons.append(
                    f"Mercado H1 en equilibrio ({liquidity_info['summary']}); esperando barrido claro de liquidez"
                )

        # Garantizar niveles orientativos aún en HOLD para que el debate y el Gestor de Riesgo tengan referencia
        if sl_price <= 0:
            is_bull_ref = (macro_trend == "BULLISH") or (
                macro_trend == "NEUTRAL" and current_price >= ema21
            )
            entry_price = tick["ask"] if is_bull_ref else tick["bid"]
            protection_buffer = (0.4 * atr) + spread_price
            if is_bull_ref:
                sl_dist = max(1.1 * atr, min(2.8 * atr, (entry_price - (swing_low - protection_buffer))))
                sl_price = entry_price - sl_dist
                target_1_to_2 = entry_price + (2.0 * sl_dist)
                locked_sl_at_1_to_2 = entry_price + (1.2 * sl_dist)
                tp_price = entry_price + (3.0 * sl_dist)
            else:
                sl_dist = max(1.1 * atr, min(2.8 * atr, ((swing_high + protection_buffer) - entry_price)))
                sl_price = entry_price + sl_dist
                target_1_to_2 = entry_price - (2.0 * sl_dist)
                locked_sl_at_1_to_2 = entry_price - (1.2 * sl_dist)
                tp_price = entry_price - (3.0 * sl_dist)

        # Re-alinear Precio A -> Precio B estrictamente con la dirección operativa real (nunca invertido en SELL/BUY)
        effective_bull_dir = (not is_oil) and (
            signal == "BUY"
            or (signal == "HOLD" and ((macro_trend == "BULLISH") or (macro_trend == "NEUTRAL" and current_price >= ema21)))
        )
        if effective_bull_dir:
            price_a = round(swing_low_m5 if swing_low_m5 > 0 else swing_low_m15, digits)
            price_b = round(max(tp_price, swing_high_m15, h1_swing_high), digits)
            ema_respect = float(close_m15.iloc[-1]) >= ema21 or float(low_m15.iloc[-1]) >= ema50
        else:
            price_a = round(swing_high_m5 if swing_high_m5 > 0 else swing_high_m15, digits)
            valid_lows = [x for x in (tp_price, swing_low_m15, h1_swing_low) if x and x > 0]
            price_b = round(min(valid_lows) if valid_lows else swing_low_m15, digits)
            ema_respect = float(close_m15.iloc[-1]) <= ema21 or float(high_m15.iloc[-1]) <= ema50

        return {
            "symbol": symbol,
            "broker_symbol": resolved_symbol,
            "status": "SCANNED",
            "signal": signal,
            "score": score,
            "macro_trend": macro_trend,
            "current_price": round(current_price, digits),
            "entry_price": round(entry_price, digits),
            "sl_price": round(sl_price, digits) if sl_price > 0 else None,
            "target_1_to_2": round(target_1_to_2, digits) if target_1_to_2 > 0 else None,
            "locked_sl_at_1_to_2": round(locked_sl_at_1_to_2, digits) if locked_sl_at_1_to_2 > 0 else None,
            "tp_price": round(tp_price, digits) if tp_price > 0 else None,
            "swing_low": round(swing_low, digits),
            "swing_high": round(swing_high, digits),
            "swing_low_m15": round(swing_low_m15, digits),
            "swing_high_m15": round(swing_high_m15, digits),
            "swing_low_m5": round(swing_low_m5, digits),
            "swing_high_m5": round(swing_high_m5, digits),
            "h1_swing_low": round(h1_swing_low, digits),
            "h1_swing_high": round(h1_swing_high, digits),
            "price_a": price_a,
            "price_b": price_b,
            "ema_respect": ema_respect,
            "acceleration_ratio": acceleration_ratio,
            "ema9": round(ema9, digits),
            "ema21": round(ema21, digits),
            "ema50": round(ema50, digits),
            "ema9_m5": round(ema9_m5, digits),
            "ema21_m5": round(ema21_m5, digits),
            "ema50_m5": round(ema50_m5, digits),
            "ema50_h1": round(ema50_h1, digits),
            "ema200_h1": round(ema200_h1, digits) if ema200_h1 is not None else None,
            "structure_change": observation["structure"],
            "spread_atr_pct": observation["spread_atr_pct"],
            "rsi": round(rsi, 1),
            "rsi_m5": round(rsi_m5, 1),
            "rsi_h1": round(rsi_h1, 1),
            "atr": round(atr, digits),
            "atr_m5": round(atr_m5, digits),
            "macd_line": round(macd_line, digits),
            "macd_signal": round(macd_signal, digits),
            "macd_diff": round(macd_diff, digits),
            "macd_diff_m5": round(macd_diff_m5, digits),
            "liquidity_sweep": liquidity_info["type"],
            "liquidity_direction": liquidity_info["direction"],
            "liquidity_note": liquidity_info["summary"],
            "liquidity_structure": liquidity_info,
            "sell_into_train": sell_into_train,
            "buy_into_knife": buy_into_knife,
            "counter_momentum_trap": counter_momentum_trap,
            "bull_m15_streak": bull_m15_streak,
            "bear_m15_streak": bear_m15_streak,
            "h1_body_atr": h1_body_atr,
            "spread_pips": tick["spread_pips"],
            "range_low_6h": round(range_low_6h, digits),
            "range_high_6h": round(range_high_6h, digits),
            "range_pos_pct": range_pos_pct,
            "range_low_24h": round(range_low_24h, digits),
            "range_high_24h": round(range_high_24h, digits),
            "range_pos_pct_24h": range_pos_pct_24h,
            "kaufman_er_m15": kaufman_er_m15,
            "ema21_whipsaws_12": ema21_whipsaws_12,
            "dist_ema21_atr": dist_ema21_atr,
            "last_6_m15_candles": last_6_m15_candles,
            "walkforward_m15_sweep": walkforward_m15_sweep,
            "reasons": reasons,
            "tick_info": tick,
            "_frames": {"h1": df_h1, "m15": df_m15, "m5": df_m5},
        }

    def scan_all(self, connector, on_step=None) -> List[Dict[str, Any]]:
        """Escanea todos los símbolos de la lista de vigilancia (con XAUUSD primero)."""
        results = []
        for symbol in self.symbols:
            if callable(on_step):
                try:
                    on_step()
                except Exception:
                    pass
            res = self.analyze_symbol(connector, symbol)
            results.append(res)
        return results
