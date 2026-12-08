"""
Calculadora Avanzada de Riesgo, Dimensionamiento de Lotaje al 2% y Analizador Profundo de Entrada.
Diseñada para precisión absoluta en cuentas Estándar (USD) y cuentas Centavo (USC).
Incluye análisis estructural Multi-Temporal (H1, M15, M5) para ubicar el Stop Loss detrás de
la estructura real del mercado + colchón de ATR y spread, proyectando salidas mínimas de 1:2 a 1:3+.
"""

from typing import Dict, Any, Optional, Tuple
from decimal import Decimal, InvalidOperation
import math
import time
import MetaTrader5 as mt5
import pandas as pd
import ta
from src.core.mt5_connector import get_pip_size

_RESOLVED_SYMBOL_CACHE: Dict[Tuple[int, str, str], Tuple[float, str]] = {}
_SYMBOL_CACHE_TTL_SEC = 90.0

SYMBOL_ALIASES = {
    "NAS100": ["NAS100", "USTEC", "US100", "NDX100"],
    "USTEC": ["USTEC", "NAS100", "US100", "NDX100"],
    "USOIL": ["USOIL", "XTIUSD", "USOUSD", "CL-OIL", "WTI"],
    "XTIUSD": ["XTIUSD", "USOIL", "USOUSD", "CL-OIL", "WTI"],
    "USOUSD": ["USOUSD", "USOIL", "XTIUSD", "CL-OIL"],
    "XAUUSD": ["XAUUSD", "GOLD"],
}


def _is_valid_broker_variant(name: str, prefix: str) -> bool:
    up = name.upper()
    pref = prefix.upper()
    if up == pref:
        return True
    if not up.startswith(pref):
        return False
    rem = up[len(pref):]
    if rem[0] in (".", "_", "+", "-", "#"):
        return True
    if rem in ("M", "C", "R", "PRO", "ECN", "RAW", "MINI", "MICRO"):
        return True
    return False


class RiskCalculator:
    MAX_RISK_PCT = 2.0

    def __init__(self, risk_pct: float = 2.0, min_rr_ratio: float = 2.0):
        self.risk_pct = risk_pct
        self.min_rr_ratio = min_rr_ratio

    @staticmethod
    def is_oil_symbol(symbol: str) -> bool:
        s = (symbol or "").strip().upper()
        aliases = ("USOIL", "USOUSD", "XTIUSD", "XTI", "WTIUSD", "WTI", "UKOIL", "BRENT", "BRENTUSD", "XBRUSD")
        return s.startswith("CL-") or any(_is_valid_broker_variant(s, alias) for alias in aliases)

    def resolve_symbol(self, base_symbol: str) -> Optional[str]:
        """
        Encuentra el nombre exacto y operable del símbolo en el broker activo:
        - En cuentas Centavo (USC), prioriza automáticamente sufijos .sc operables (ej. EURUSD.sc, XAUUSD.sc, USOUSD.sc).
        - Descarta símbolos deshabilitados (trade_mode == 0) cuando existe una variante operable.
        - Soporta alias de Nasdaq (NAS100 / USTEC / NAS100.r) y Petróleo (USOIL / XTIUSD / USOUSD / CL-OIL).
        """
        raw = (base_symbol or "").strip()
        if not raw:
            return None

        acct = mt5.account_info()
        acct_login = int(getattr(acct, "login", 0) or 0) if acct else 0
        acct_ccy = str(getattr(acct, "currency", "") or "").upper() if acct else ""
        prefer_cent = acct_ccy == "USC"

        cache_key = (acct_login, acct_ccy, raw.upper())
        if acct_login > 0:
            cached_entry = _RESOLVED_SYMBOL_CACHE.get(cache_key)
            if cached_entry and (time.monotonic() - cached_entry[0]) < _SYMBOL_CACHE_TTL_SEC:
                return cached_entry[1]

        base_clean = raw.upper()
        for suf in (".SC", ".PC", ".R", ".M", ".PRO", ".ECN", "+"):
            if len(base_clean) > 5 and base_clean.endswith(suf):
                base_clean = base_clean[: -len(suf)]
                break

        # Si el usuario pidió explícitamente un símbolo exacto con sufijo y es operable, respetarlo
        mt5.symbol_select(raw, True)
        explicit_info = mt5.symbol_info(raw)
        if explicit_info and getattr(explicit_info, "trade_mode", 1) != 0:
            if not (prefer_cent and not raw.lower().endswith((".sc", ".pc"))):
                if acct_login > 0:
                    _RESOLVED_SYMBOL_CACHE[cache_key] = (time.monotonic(), explicit_info.name)
                return explicit_info.name

        search_prefixes = SYMBOL_ALIASES.get(base_clean, [base_clean])
        # Intentar variantes directas antes de descargar el catálogo completo de MT5
        if not prefer_cent:
            for prefix in search_prefixes:
                mt5.symbol_select(prefix, True)
                p_info = mt5.symbol_info(prefix)
                if p_info and getattr(p_info, "trade_mode", 1) != 0 and not p_info.name.lower().endswith((".sc", ".pc")):
                    if acct_login > 0:
                        _RESOLVED_SYMBOL_CACHE[cache_key] = (time.monotonic(), p_info.name)
                    return p_info.name

        all_symbols = mt5.symbols_get()
        if not all_symbols:
            time.sleep(0.05)
            all_symbols = mt5.symbols_get()
        if not all_symbols:
            return explicit_info.name if explicit_info else None

        search_prefixes = SYMBOL_ALIASES.get(base_clean, [base_clean])
        matched = []
        for idx, prefix in enumerate(search_prefixes):
            for s in all_symbols:
                if _is_valid_broker_variant(s.name, prefix):
                    tradable = getattr(s, "trade_mode", 1) != 0
                    is_cent = s.name.lower().endswith((".sc", ".pc"))
                    exact = s.name.upper() == prefix.upper()
                    cent_rank = (0 if is_cent else 1) if prefer_cent else (0 if exact else (1 if not is_cent else 2))
                    matched.append((0 if tradable else 1, cent_rank, idx, len(s.name), s.name))

        if matched:
            matched.sort()
            chosen_name = matched[0][4]
            if acct_login > 0:
                _RESOLVED_SYMBOL_CACHE[cache_key] = (time.monotonic(), chosen_name)
            return chosen_name

        return explicit_info.name if explicit_info else None

    def calculate_lot(
        self,
        symbol: str,
        entry_price: float,
        sl_price: float,
        account_balance: float,
        risk_pct: Optional[float] = None,
        *,
        preloaded_tick: Optional[Dict[str, Any]] = None,
    ) -> Tuple[float, Dict[str, Any]]:
        """Calcula el mayor lote permitido por el presupuesto de riesgo."""
        target_risk_pct = risk_pct if risk_pct is not None else self.risk_pct
        if (
            preloaded_tick
            and preloaded_tick.get("symbol")
            and (preloaded_tick.get("trade_tick_value_loss") or 0) > 0
            and (preloaded_tick.get("trade_tick_size") or 0) > 0
        ):
            return self.size_from_tick(
                preloaded_tick["symbol"],
                entry_price,
                sl_price,
                account_balance,
                target_risk_pct,
                preloaded_tick,
            )

        resolved_sym = self.resolve_symbol(symbol)
        if not resolved_sym:
            raise ValueError(f"Símbolo {symbol} no encontrado en el broker.")

        mt5.symbol_select(resolved_sym, True)
        info = mt5.symbol_info(resolved_sym)
        if not info:
            raise ValueError(f"No se pudo obtener información de {resolved_sym}")

        return self.size_from_tick(resolved_sym, entry_price, sl_price, account_balance, target_risk_pct, self.broker_tick_specs(info))

    @staticmethod
    def broker_tick_specs(info: Any) -> Dict[str, Any]:
        specs = {
            key: getattr(info, key, None)
            for key in ("digits", "point", "trade_tick_size", "trade_tick_value_loss", "volume_min", "volume_max", "volume_step")
        }
        return specs

    @staticmethod
    def _positive_decimal(value: Any, label: str) -> Decimal:
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            raise ValueError(f"{label} inválido o no disponible.") from None
        if not number.is_finite() or number <= 0:
            raise ValueError(f"{label} inválido o no disponible.")
        return number

    @classmethod
    def size_from_tick(
        cls,
        symbol: str,
        entry_price: float,
        sl_price: float,
        account_balance: float,
        risk_pct: float,
        tick_info: Dict[str, Any],
        *,
        requested_volume: Optional[float] = None,
    ) -> Tuple[float, Dict[str, Any]]:
        """Dimensiona o verifica un lote en la moneda de depósito que informa MT5."""
        positive = cls._positive_decimal
        balance = positive(account_balance, "Balance")
        target_risk_pct = min(positive(risk_pct, "Porcentaje de riesgo"), Decimal(str(cls.MAX_RISK_PCT)))
        entry = positive(entry_price, "Precio de entrada")
        sl = positive(sl_price, "Stop Loss")
        sl_distance = positive(abs(entry - sl), "Distancia del Stop Loss")
        tick_size = positive(tick_info.get("trade_tick_size"), "Tamaño de tick del bróker")
        tick_value = positive(tick_info.get("trade_tick_value_loss"), "Valor de tick en pérdida del bróker")
        vol_min = positive(tick_info.get("volume_min"), "Volumen mínimo del bróker")
        vol_max = positive(tick_info.get("volume_max"), "Volumen máximo del bróker")
        vol_step = positive(tick_info.get("volume_step"), "Paso de volumen del bróker")
        if vol_max < vol_min:
            raise ValueError("Límites de volumen del bróker inválidos.")

        risk_amount = balance * target_risk_pct / 100
        loss_numerator = sl_distance * tick_value
        budget_numerator = risk_amount * tick_size
        if vol_min * loss_numerator > budget_numerator:
            min_risk_pct = vol_min * loss_numerator / tick_size / balance * 100
            raise ValueError(f"El lote mínimo ({vol_min}) arriesga {min_risk_pct:.4f}% y supera el límite de {target_risk_pct:.2f}%.")

        if requested_volume is None:
            volume_limit = min(vol_max, budget_numerator / loss_numerator)
        else:
            volume_limit = min(vol_max, positive(requested_volume, "Volumen solicitado"))
            if volume_limit < vol_min:
                raise ValueError(f"El volumen solicitado está por debajo del mínimo ({vol_min}).")

        steps = (volume_limit - vol_min) // vol_step
        final_lot = vol_min + steps * vol_step
        if final_lot * loss_numerator > budget_numerator:
            if requested_volume is not None:
                raise ValueError(f"El volumen solicitado supera el límite de riesgo de {target_risk_pct:.2f}% con la cotización actual.")
            final_lot -= vol_step

        actual_risk_amount = final_lot * loss_numerator / tick_size
        point = float(tick_info.get("point") or tick_size)
        if point <= 0 or not math.isfinite(point):
            point = float(tick_size)
        pip_size = get_pip_size(symbol, tick_info.get("digits"), point)
        return float(final_lot), {
            "symbol": symbol,
            "balance": float(balance),
            "target_risk_pct": float(target_risk_pct),
            "target_risk_amount": round(float(risk_amount), 2),
            "actual_risk_amount": round(float(actual_risk_amount), 2),
            "actual_risk_pct": round(float(actual_risk_amount / balance * 100), 2),
            "includes_commission": False,
            "sl_distance_points": round(float(sl_distance) / point, 1),
            "sl_distance_pips": round(float(sl_distance) / pip_size, 1),
            "tick_value": float(tick_value),
            "tick_size": float(tick_size),
            "volume_min": float(vol_min),
            "volume_max": float(vol_max),
            "volume_step": float(vol_step),
            "final_lot": float(final_lot),
        }

    @classmethod
    def validate_broker_loss(cls, profit_at_sl: Optional[float], details: Dict[str, Any]) -> None:
        """Comprueba también el cálculo de MT5 expresado en la moneda de la cuenta."""
        loss = cls._positive_decimal(-profit_at_sl if profit_at_sl is not None else None, "Pérdida al SL calculada por MT5")
        balance = Decimal(str(details["balance"]))
        limit = Decimal(str(details["target_risk_pct"]))
        if loss * 100 > balance * limit:
            raise ValueError(f"La pérdida al SL calculada por MT5 supera el límite de riesgo de {limit:.2f}%.")
        details["actual_risk_amount"] = max(details["actual_risk_amount"], round(float(loss), 2))
        details["actual_risk_pct"] = max(details["actual_risk_pct"], round(float(loss / balance * 100), 2))

    def analyze_optimal_entry(
        self,
        connector,
        symbol: str,
        action: Optional[str] = None,
        account_balance: float = 0.0,
        risk_pct: Optional[float] = None,
        tp_ratio: float = 3.0,
        liquidity_context: Optional[Dict[str, Any]] = None,
        preloaded_frames: Optional[Dict[str, Optional[pd.DataFrame]]] = None,
        preloaded_tick: Optional[Dict[str, Any]] = None,
        *,
        size_position: bool = True,
    ) -> Dict[str, Any]:
        """
        Analiza profundamente la estructura del mercado (H1, M15 y M5) e imanes de liquidez
        (Skill `dynamic-sl-tp-architect`) para diseñar científicamente la entrada:
        1. Determina dirección óptima (si no se forzó BUY/SELL) evaluando tendencia H1, M15 y M5.
        2. Calcula el Stop Loss estructural exacto detrás del último Swing High/Low / FVG + colchón ATR y Spread.
        3. Adapta el Take Profit a los imanes reales de liquidez (PDH/PDL, POC, Swing H1) evitando TPs irreales,
           y marca modo Runner para alargar ganancias cuando la pista está despejada.
        4. Dimensiona el lotaje exacto al 2% del balance.
        """
        resolved_sym = (
            preloaded_tick["symbol"]
            if (preloaded_tick and preloaded_tick.get("symbol"))
            else (self.resolve_symbol(symbol) or symbol)
        )
        tick = preloaded_tick if (preloaded_tick and preloaded_tick.get("symbol") == resolved_sym) else connector.get_symbol_tick(resolved_sym)
        if not tick:
            return {"success": False, "error": f"No se pudo obtener cotización en vivo para {resolved_sym}."}

        frames = preloaded_frames or {}
        df_h1 = frames.get("h1") if frames.get("h1") is not None else connector.get_ohlcv(resolved_sym, timeframe="H1", count=100)
        df_m15 = frames.get("m15") if frames.get("m15") is not None else connector.get_ohlcv(resolved_sym, timeframe="M15", count=100)
        df_m5 = frames.get("m5") if frames.get("m5") is not None else connector.get_ohlcv(resolved_sym, timeframe="M5", count=100)

        if df_m15 is None or len(df_m15) < 30:
            return {"success": False, "error": f"Datos históricos M15 insuficientes para {resolved_sym}."}

        digits = tick["digits"]
        point = tick["point"]
        divisor = 10 if digits in [3, 5] else 1
        spread_price = abs(tick["ask"] - tick["bid"])

        # Indicadores M15
        close_m15 = df_m15["close"]
        high_m15 = df_m15["high"]
        low_m15 = df_m15["low"]
        ema21_m15 = float(ta.trend.ema_indicator(close_m15, window=21).iloc[-1])
        ema50_m15 = float(ta.trend.ema_indicator(close_m15, window=50).iloc[-1])
        rsi_m15 = float(ta.momentum.rsi(close_m15, window=14).iloc[-1])
        atr_m15 = float(ta.volatility.average_true_range(high_m15, low_m15, close_m15, window=14).iloc[-1])
        try:
            adx_m15 = float(ta.trend.adx(high_m15, low_m15, close_m15, window=14).iloc[-1])
            if math.isnan(adx_m15):
                adx_m15 = 22.0
        except Exception:
            adx_m15 = 22.0

        # Indicadores H1 y Swings Mayores
        macro_bias = "NEUTRAL"
        h1_swing_high = float(high_m15.iloc[-48:].max()) if len(high_m15) >= 48 else float(high_m15.max())
        h1_swing_low = float(low_m15.iloc[-48:].min()) if len(low_m15) >= 48 else float(low_m15.min())
        if df_h1 is not None and len(df_h1) >= 50:
            ema50_h1 = float(ta.trend.ema_indicator(df_h1["close"], window=50).iloc[-1])
            if float(df_h1["close"].iloc[-1]) > ema50_h1:
                macro_bias = "BULLISH"
            elif float(df_h1["close"].iloc[-1]) < ema50_h1:
                macro_bias = "BEARISH"
            h1_swing_high = float(df_h1["high"].iloc[-28:].max())
            h1_swing_low = float(df_h1["low"].iloc[-28:].min())

        # Indicadores M5 para precisión quirúrgica de entrada
        if df_m5 is not None and len(df_m5) >= 25:
            atr_m5 = float(ta.volatility.average_true_range(df_m5["high"], df_m5["low"], df_m5["close"], window=14).iloc[-1])
            swing_low_m5 = float(df_m5["low"].iloc[-12:].min())
            swing_high_m5 = float(df_m5["high"].iloc[-12:].max())
            micro_swing_low_m5 = float(df_m5["low"].iloc[-6:].min())
            micro_swing_high_m5 = float(df_m5["high"].iloc[-6:].max())
        else:
            atr_m5 = atr_m15 * 0.6
            swing_low_m5 = float(low_m15.iloc[-6:].min())
            swing_high_m5 = float(high_m15.iloc[-6:].max())
            micro_swing_low_m5 = float(low_m15.iloc[-3:].min())
            micro_swing_high_m5 = float(high_m15.iloc[-3:].max())

        swing_low_m15 = float(low_m15.iloc[-8:].min())
        swing_high_m15 = float(high_m15.iloc[-8:].max())
        range_low_6h = float(low_m15.iloc[-24:].min())
        range_high_6h = float(high_m15.iloc[-24:].max())

        # Determinar dirección (Regla Especial: Petróleo SOLO EN VENTA / SELL ONLY)
        is_oil = self.is_oil_symbol(resolved_sym) or self.is_oil_symbol(symbol)
        if is_oil:
            chosen_action = "SELL"
        else:
            chosen_action = action.upper() if action and action.upper() in ["BUY", "SELL"] else None
            if not chosen_action:
                if macro_bias == "BULLISH" or (macro_bias == "NEUTRAL" and float(close_m15.iloc[-1]) >= ema21_m15):
                    chosen_action = "BUY"
                else:
                    chosen_action = "SELL"

        is_buy = chosen_action == "BUY"
        entry_price = tick["ask"] if is_buy else tick["bid"]
        is_counter_trend = (is_buy and macro_bias == "BEARISH") or ((not is_buy) and macro_bias == "BULLISH")

        range_span = max(range_high_6h - range_low_6h, point)
        range_pos_pct = round(((entry_price - range_low_6h) / range_span) * 100.0, 1)
        dist_ema21_atr = round((entry_price - ema21_m15) / max(atr_m15, point), 2)

        # Extraer imanes institucionales reales (PDH/PDL, POC, ADX) si están disponibles
        liq = liquidity_context or {}
        pdh_lvl = float(liq.get("pdh") or h1_swing_high)
        pdl_lvl = float(liq.get("pdl") or h1_swing_low)
        poc_lvl = float(liq.get("poc") or ema50_m15)
        eff_adx = float(liq.get("adx") or adx_m15)

        # -------------------------------------------------------------------------
        # 1. CÁLCULO QUIRÚRGICO DEL STOP LOSS ESTRUCTURAL (Anti-MicroSL & Anti-SL Gigante)
        # -------------------------------------------------------------------------
        pip_sz = get_pip_size(resolved_sym, digits, point)
        sym_up = resolved_sym.upper()
        is_gold = ("XAU" in sym_up) or ("GOLD" in sym_up)

        # Filtro Institucional de Higiene de Spread vs ATR:
        # En cuentas Cent (ej. GBPUSD.sc / USDJPY.sc / EURUSD.sc), el spread llega al 22-33% del ATR y destruye la esperanza matemática.
        spread_atr_ratio = (spread_price / atr_m15) if atr_m15 > 0 else 0.0
        if spread_atr_ratio > 0.12:
            return {
                "success": False,
                "error": (
                    f"Spread antieconómico en {resolved_sym}: representa {spread_atr_ratio * 100:.1f}% del ATR M15 "
                    f"(máx institucional permitido: 12.0%). Priorizando activos de spread limpio como XAUUSD."
                ),
            }

        if is_gold:
            min_struct_pips = 45.0   # $4.50 mínimo en Oro para no morir en ruido de M1/M5
        elif any(k in sym_up for k in ("NAS", "USTEC", "US100", "US30")):
            min_struct_pips = 48.0   # 48 pts mínimo en Nasdaq
        elif "BTC" in sym_up:
            min_struct_pips = 340.0  # $340 mínimo en Bitcoin para absorber barridos normales de M5 sin saltar prematuramente
        elif self.is_oil_symbol(sym_up):
            min_struct_pips = 28.0   # $0.28 mínimo en Petróleo
        elif "JPY" in sym_up:
            min_struct_pips = 14.0   # 14 pips mínimo en pares JPY (evita micro-SL de 8-9 pips)
        else:
            min_struct_pips = 12.0   # 12 pips mínimo en Forex Majors (EURUSD, GBPUSD, etc.)

        if is_gold:
            # En Oro usamos estructura táctica M5 real (swing 30m + colchón M5) para lograr entradas más ágiles,
            # TPs 1:2 alcanzables intradía y compatibilidad limpia con cuentas Cent de ~1,000 USC sin inventar SLs en el aire.
            protection_buffer = (0.22 * atr_m5) + spread_price
            min_dist = max(0.80 * atr_m5, min_struct_pips * pip_sz, 4.5 * spread_price)
            max_dist = max(min_dist, (1.20 if is_counter_trend else 1.45) * atr_m15)
            if is_buy:
                structural_floor = micro_swing_low_m5 if micro_swing_low_m5 < entry_price else swing_low_m5
                raw_sl = structural_floor - protection_buffer
                sl_dist = entry_price - raw_sl if entry_price > raw_sl else (1.10 * atr_m5)
            else:
                structural_ceiling = micro_swing_high_m5 if micro_swing_high_m5 > entry_price else swing_high_m5
                raw_sl = structural_ceiling + protection_buffer
                sl_dist = raw_sl - entry_price if raw_sl > entry_price else (1.10 * atr_m5)

            # Si en cuenta pequeña el lote mínimo excedería 2.0% con el colchón estándar, verificar si el micro-swing M5 real
            # cabe limpiamente bajo el presupuesto del 2.0% sin violar la estructura real (cero SLs ciegos).
            if size_position and account_balance > 0:
                t_val = float(tick.get("trade_tick_value_loss") or tick.get("trade_tick_value") or 0.0)
                t_sz = float(tick.get("trade_tick_size") or point or 0.0)
                v_min = float(tick.get("volume_min") or 0.01)
                eff_rpct = float(risk_pct if risk_pct is not None else self.max_risk_pct)
                if t_val > 0 and t_sz > 0 and v_min > 0:
                    max_budget_dist = ((account_balance * (eff_rpct / 100.0)) * t_sz / (v_min * t_val)) * 0.98
                    if sl_dist > max_budget_dist >= (min_struct_pips * pip_sz):
                        tight_buf = (0.12 * atr_m5) + spread_price
                        raw_micro_dist = (
                            (entry_price - (micro_swing_low_m5 - tight_buf))
                            if is_buy
                            else ((micro_swing_high_m5 + tight_buf) - entry_price)
                        )
                        if (min_struct_pips * pip_sz) <= raw_micro_dist <= max_budget_dist:
                            sl_dist = raw_micro_dist
                            min_dist = min(min_dist, sl_dist)

            sl_dist = max(min_dist, min(max_dist, sl_dist))
            optimal_sl = round(entry_price - sl_dist if is_buy else entry_price + sl_dist, digits)
        else:
            protection_buffer = (0.30 * atr_m15) + spread_price
            min_dist = max(0.95 * atr_m15, 1.55 * atr_m5, min_struct_pips * pip_sz)
            max_dist = max(min_dist, (1.35 if is_counter_trend else 1.75) * atr_m15)

            if is_buy:
                structural_floor = max(swing_low_m5, swing_low_m15) if is_counter_trend else min(swing_low_m5, swing_low_m15)
                raw_sl = structural_floor - protection_buffer
                sl_dist = entry_price - raw_sl if entry_price > raw_sl else (1.20 * atr_m15)
                sl_dist = max(min_dist, min(max_dist, sl_dist))
                optimal_sl = round(entry_price - sl_dist, digits)
            else:
                structural_ceiling = min(swing_high_m5, swing_high_m15) if is_counter_trend else max(swing_high_m5, swing_high_m15)
                raw_sl = structural_ceiling + protection_buffer
                sl_dist = raw_sl - entry_price if raw_sl > entry_price else (1.20 * atr_m15)
                sl_dist = max(min_dist, min(max_dist, sl_dist))
                optimal_sl = round(entry_price + sl_dist, digits)

        risk_distance = max(abs(entry_price - optimal_sl), point)

        # -------------------------------------------------------------------------
        # 2. TAKE PROFIT SIN PARCIALES: COBRO DIRECTO 1:2.05 EN MERCADO NORMAL O RUNNER EN ADX >= 28
        # -------------------------------------------------------------------------
        target_1_to_2 = round(entry_price + (2.0 * risk_distance) if is_buy else entry_price - (2.0 * risk_distance), digits)
        locked_profit_sl_at_1_2 = round(entry_price + (1.65 * risk_distance) if is_buy else entry_price - (1.65 * risk_distance), digits)
        breakeven_trigger_r = 1.15 if is_counter_trend else 1.35

        tp_magnet_note = ""
        runner_potential = False

        if is_counter_trend:
            trade_style = "COUNTER_TREND_SCALP"
            magnet_px = poc_lvl if ((is_buy and poc_lvl > entry_price) or ((not is_buy) and poc_lvl < entry_price)) else None
            if magnet_px is not None:
                mag_r = abs(magnet_px - entry_price) / risk_distance
                if 2.00 <= mag_r <= 2.20:
                    effective_tp_ratio = round(max(2.0, min(2.15, mag_r - 0.03)), 2)
                    tp_magnet_note = f"Cobro directo 1:{effective_tp_ratio:.2f} delante de Volume POC ({round(magnet_px, digits)}) sin parciales"
                else:
                    effective_tp_ratio = 2.05
                    tp_magnet_note = "Cobro directo en 1:2.05 (100% de la posición) con Break-Even recién en +1.15R"
            else:
                effective_tp_ratio = 2.05
                tp_magnet_note = "Cobro directo en 1:2.05 (100% de la posición) con Break-Even recién en +1.15R"
        else:
            primary_magnet = max(pdh_lvl, h1_swing_high) if is_buy else min(pdl_lvl, h1_swing_low)
            near_magnet = min(pdh_lvl, h1_swing_high) if is_buy else max(pdl_lvl, h1_swing_low)
            front_pad = 0.12 * atr_m15

            candidates_r = []
            for m_lbl, m_val in (("PDH/PDL", near_magnet), ("Swing H1", primary_magnet)):
                if m_val and ((is_buy and m_val > entry_price + front_pad) or ((not is_buy) and m_val < entry_price - front_pad)):
                    r_reach = (abs(m_val - entry_price) - front_pad) / risk_distance
                    if r_reach >= 2.00:
                        candidates_r.append((r_reach, m_lbl, m_val))
            candidates_r.sort(key=lambda x: x[0])

            if eff_adx >= 28.0 and (not candidates_r or candidates_r[0][0] >= 2.40):
                # Tendencia fuerte y limpia (ADX >= 28) -> Modo Runner: asegura +1.65R en 1:2, clava +2.00R en +2.35R y corre a 1:3+
                effective_tp_ratio = round(min(max(2.85, tp_ratio), 3.2), 2)
                trade_style = "TREND_RUNNER"
                runner_potential = True
                tp_magnet_note = (
                    f"Modo Runner Sin Parciales (ADX {eff_adx:.1f} >= 28): en 1:2 asegura +1.65R, en +2.35R clava 1:2.00 exacto y expande TP (+1.25R)"
                )
            elif candidates_r and candidates_r[0][0] <= 2.25:
                effective_tp_ratio = round(max(2.0, min(2.15, candidates_r[0][0])), 2)
                trade_style = "DIRECT_1_TO_2"
                runner_potential = False
                tp_magnet_note = (
                    f"Cobro completo 1:{effective_tp_ratio:.2f} delante de {candidates_r[0][1]} ({round(candidates_r[0][2], digits)}) sin parciales"
                )
            else:
                # Mercado normal (ADX < 28): asegurar el 1:2 completo en efectivo sin arriesgar devolución
                effective_tp_ratio = 2.08
                trade_style = "DIRECT_1_TO_2"
                runner_potential = False
                tp_magnet_note = f"Mercado normal (ADX {eff_adx:.1f} < 28): cobro directo 1:2.08 al 100% sin parciales"

        optimal_tp = round(
            entry_price + (effective_tp_ratio * risk_distance) if is_buy else entry_price - (effective_tp_ratio * risk_distance),
            digits,
        )

        # Puntaje de calidad de entrada y notas en español claro (Precio A -> Precio B siempre coherente con la acción)
        macro_es = {"BULLISH": "ALCISTA (Subiendo 📈)", "BEARISH": "BAJISTA (Cayendo 📉)"}.get(macro_bias, "LATERAL (En Rango)")
        action_es = "COMPRA (Sube 📈)" if is_buy else "VENTA (Baja 📉)"
        if is_buy:
            price_a = round(min(swing_low_m5, swing_low_m15), digits)
            price_b = round(max(optimal_tp, swing_high_m15, h1_swing_high), digits)
        else:
            price_a = round(max(swing_high_m5, swing_high_m15), digits)
            price_b = round(min(optimal_tp, swing_low_m15, h1_swing_low), digits)

        entry_quality = 50
        quality_notes = [f"Estructura Precio A ({price_a}) -> Precio B ({price_b})"]
        if tp_magnet_note:
            quality_notes.append(tp_magnet_note)
        if is_oil:
            quality_notes.insert(0, "🛢️ Regla Petróleo: SOLO VENTA (SELL) con noticias y rechazo en techo")
        if (is_buy and macro_bias == "BULLISH") or (not is_buy and macro_bias == "BEARISH"):
            entry_quality += 25
            quality_notes.append(f"Tendencia Mayor H1 {macro_es}")
        if (is_buy and float(close_m15.iloc[-1]) > ema21_m15 >= ema50_m15) or (not is_buy and float(close_m15.iloc[-1]) < ema21_m15 <= ema50_m15):
            entry_quality += 15
            quality_notes.append("Respetando medias móviles EMA 21 y EMA 50")
        if 35 <= rsi_m15 <= 65:
            entry_quality += 10
            quality_notes.append(f"Fuerza RSI M15 ({rsi_m15:.1f}) con espacio para correr")

        bt = self._simulate_recent_profitability(df_m15, sell_only=is_oil)

        lot_size = None
        lot_details = {}
        if size_position:
            try:
                lot_size, lot_details = self.calculate_lot(
                    symbol=resolved_sym,
                    entry_price=entry_price,
                    sl_price=optimal_sl,
                    account_balance=account_balance,
                    risk_pct=risk_pct,
                    preloaded_tick=tick,
                )
                # Doble cerradura temprana contra tick_value mal escalado por el bróker (ej. NAS100.r en cuentas USC Cent):
                # evita gastar llamadas CLI en símbolos donde MT5 arriesgaría > 2.0% real.
                if type(connector).__name__ == "MT5Connector" and getattr(connector, "is_connected", False):
                    mt5_order_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
                    broker_profit_sl = mt5.order_calc_profit(
                        mt5_order_type, resolved_sym, float(lot_size), float(entry_price), float(optimal_sl)
                    )
                    if broker_profit_sl is not None:
                        try:
                            self.validate_broker_loss(broker_profit_sl, lot_details)
                        except ValueError:
                            v_step = float(lot_details.get("volume_step") or 0.01)
                            v_min = float(lot_details.get("volume_min") or 0.01)
                            trimmed = round(float(lot_size) - v_step, 4)
                            if trimmed >= v_min - 1e-9:
                                lot_size, lot_details = self.size_from_tick(
                                    resolved_sym, entry_price, optimal_sl, account_balance,
                                    risk_pct if risk_pct is not None else self.risk_pct,
                                    tick, requested_volume=trimmed,
                                )
                                self.validate_broker_loss(
                                    mt5.order_calc_profit(
                                        mt5_order_type, resolved_sym, float(lot_size), float(entry_price), float(optimal_sl)
                                    ),
                                    lot_details,
                                )
                            else:
                                raise
            except ValueError as error:
                return {"success": False, "error": str(error)}

        pip_sz = get_pip_size(resolved_sym, digits, point)
        sl_pips_display = round(risk_distance / pip_sz, 1) if pip_sz > 0 else round(risk_distance / point, 1)

        return {
            "success": True,
            "symbol": resolved_sym,
            "requested_symbol": symbol,
            "action": chosen_action,
            "action_label": "SOLO VENTA (Bajista)" if is_oil else action_es,
            "sell_only_mode": is_oil,
            "is_counter_trend": is_counter_trend,
            "trade_style": trade_style,
            "runner_potential": runner_potential,
            "breakeven_trigger_r": breakeven_trigger_r,
            "effective_tp_ratio": effective_tp_ratio,
            "sl_tp_rationale": tp_magnet_note,
            "range_pos_pct": range_pos_pct,
            "range_low_6h": round(range_low_6h, digits),
            "range_high_6h": round(range_high_6h, digits),
            "dist_ema21_atr": dist_ema21_atr,
            "balance_warning": None,
            "price_a": price_a,
            "price_b": price_b,
            "entry_price": round(entry_price, digits),
            "optimal_sl": optimal_sl,
            "target_1_to_2": target_1_to_2,
            "locked_profit_sl_at_1_2": locked_profit_sl_at_1_2,
            "optimal_tp": optimal_tp,
            "tp_ratio": f"1:{effective_tp_ratio:.2f}".rstrip("0").rstrip(".") if "." in f"{effective_tp_ratio:.2f}" else f"1:{effective_tp_ratio:.1f}",
            "sl_pips": sl_pips_display,
            "atr_m15": round(atr_m15, digits),
            "atr_m5": round(atr_m5, digits),
            "adx_m15": round(eff_adx, 1),
            "macro_bias": macro_bias,
            "macro_bias_es": macro_es,
            "rsi_m15": round(rsi_m15, 1),
            "entry_quality_score": min(100, entry_quality),
            "quality_notes": quality_notes,
            "backtest": bt,
            "recommended_lot": lot_size,
            "lot_details": lot_details
        }

    def _simulate_recent_profitability(self, df_m15: pd.DataFrame, sell_only: bool = False) -> Dict[str, Any]:
        """
        Comprueba la rentabilidad histórica reciente sobre las velas reales de MT5
        aplicando la regla: Precio A -> Precio B + EMAs 21/50 + Candado 1:2 (+1.2R asegurado) + TP 1:3.
        """
        if df_m15 is None or len(df_m15) < 55:
            return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": 0.0, "net_r": 0.0, "net_pct_2risk": 0.0}

        closes = df_m15["close"].reset_index(drop=True)
        highs = df_m15["high"].reset_index(drop=True)
        lows = df_m15["low"].reset_index(drop=True)
        opens = df_m15["open"].reset_index(drop=True)
        ema21 = ta.trend.ema_indicator(closes, window=21)
        ema50 = ta.trend.ema_indicator(closes, window=50)
        atr = ta.volatility.average_true_range(highs, lows, closes, window=14)

        wins = 0
        losses = 0
        net_r = 0.0
        i = 50
        n = len(df_m15)

        while i < n - 8:
            c = float(closes.iloc[i])
            o = float(opens.iloc[i])
            e21 = float(ema21.iloc[i])
            e50 = float(ema50.iloc[i])
            a = float(atr.iloc[i])
            if a <= 0:
                i += 1
                continue

            sig = None
            if not sell_only and c > e21 >= e50 and c > o and abs(c - e21) <= 1.2 * a:
                sig = "BUY"
            elif c < e21 <= e50 and c < o and abs(c - e21) <= 1.2 * a:
                sig = "SELL"

            if not sig:
                i += 1
                continue

            risk = 1.4 * a
            locked_1_2 = False
            outcome_r = None
            for j in range(i + 1, min(i + 24, n)):
                hj = float(highs.iloc[j])
                lj = float(lows.iloc[j])
                if sig == "BUY":
                    if not locked_1_2 and lj <= c - risk:
                        outcome_r = -1.0
                        break
                    if hj >= c + 3.0 * risk:
                        outcome_r = 3.0
                        break
                    if hj >= c + 2.0 * risk:
                        locked_1_2 = True
                    if locked_1_2 and lj <= c + 1.2 * risk:
                        outcome_r = 1.2
                        break
                else:
                    if not locked_1_2 and hj >= c + risk:
                        outcome_r = -1.0
                        break
                    if lj <= c - 3.0 * risk:
                        outcome_r = 3.0
                        break
                    if lj <= c - 2.0 * risk:
                        locked_1_2 = True
                    if locked_1_2 and hj >= c - 1.2 * risk:
                        outcome_r = 1.2
                        break

            if outcome_r is not None:
                if outcome_r > 0:
                    wins += 1
                else:
                    losses += 1
                net_r += outcome_r
                i += 4
            else:
                i += 1

        total = wins + losses
        win_rate = round((wins / total) * 100.0, 1) if total > 0 else 0.0
        return {
            "trades": total,
            "wins": wins,
            "losses": losses,
            "win_rate_pct": win_rate,
            "net_r": round(net_r, 2),
            "net_pct_2risk": round(net_r * 2.0, 1),
        }

    def compute_sl_tp(
        self,
        symbol: str,
        action: str,
        entry_price: float,
        sl_points_or_price: Optional[float] = None,
        rr_ratio: float = 2.0
    ) -> Tuple[float, float]:
        """
        Calcula niveles de SL y TP garantizando el ratio R/B solicitado (ej. 1:2 o 1:3).
        """
        resolved_sym = self.resolve_symbol(symbol) or symbol
        info = mt5.symbol_info(resolved_sym)
        point = info.point if info else 0.00001
        digits = info.digits if info else 5
        divisor = 10 if digits in [3, 5] else 1

        is_buy = action.upper() == "BUY"

        if sl_points_or_price is not None and sl_points_or_price > 0:
            if sl_points_or_price > 10.0 and abs(sl_points_or_price - entry_price) < entry_price * 0.2:
                sl = sl_points_or_price
                risk_dist = abs(entry_price - sl)
            else:
                risk_dist = sl_points_or_price * point * divisor
                sl = entry_price - risk_dist if is_buy else entry_price + risk_dist
        else:
            risk_dist = 20 * point * divisor
            sl = entry_price - risk_dist if is_buy else entry_price + risk_dist

        reward_dist = max(self.min_rr_ratio, rr_ratio) * risk_dist
        tp = entry_price + reward_dist if is_buy else entry_price - reward_dist

        return round(sl, digits), round(tp, digits)
