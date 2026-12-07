"""
Agente Guardián de Riesgo (Risk Guardian).
Filtro matemático de protección de capital:
- Riesgo estricto del 2.0% por operación (usando trade_tick_size y trade_tick_value reales).
- Kill-Switch de pérdida diaria máxima (3.0%).
- Regla institucional Petróleo (USOIL/WTI): SOLO EN VENTA (SELL).
- Límites de spread adaptados a Forex, Oro, Nasdaq, Petróleo y Bitcoin (soportando sufijos .sc / m).
"""

import math
from typing import Dict, Any, Tuple
from datetime import datetime
from src.core.risk_calculator import RiskCalculator
from src.core.ai_profiles import load_profile_config


def is_gold_vip_symbol(symbol: str) -> bool:
    """Identifica al Oro (XAUUSD / GOLD) como Activo VIP Prioritario del sistema."""
    s = (symbol or "").strip().upper()
    for suf in (".SC", ".R", ".M", ".PRO", ".ECN", "+", "M"):
        if len(s) > 6 and s.endswith(suf):
            s = s[: -len(suf)]
            break
    return s == "GOLD" or s.startswith(("XAUUSD", "XAU"))


def usd_exposure_direction(symbol: str, action: str) -> str | None:
    """Devuelve 'LONG_USD' o 'SHORT_USD' si el activo depende directamente del USD; None en caso contrario."""
    s = (symbol or "").strip().upper()
    act = str(action if action is not None else "").upper()
    is_buy = act in ("BUY", "COMPRA", "0")
    is_sell = act in ("SELL", "VENTA", "1")
    if not (is_buy or is_sell):
        return None
    if s.startswith(("XAU", "GOLD", "EURUSD", "GBPUSD", "AUDUSD", "NZDUSD")):
        return "SHORT_USD" if is_buy else "LONG_USD"
    if any(s.startswith(p) for p in ("USDJPY", "USDCAD", "USDCHF")):
        return "LONG_USD" if is_buy else "SHORT_USD"
    return None


def usd_correlation_veto(symbol: str, action: str, open_positions: list) -> str | None:
    """
    Escudo de Correlación USD con Reserva VIP para el Oro (XAUUSD):
    - Techo duro global: máx `limit` (2) posiciones en la misma dirección del USD.
    - Reserva VIP Oro: las divisas FX (EURUSD, GBPUSD, USDJPY, etc.) solo pueden ocupar
      máximo 1 cupo por dirección USD (limit - 1), dejando siempre el 2.º cupo reservado
      exclusivamente para el Oro (XAUUSD). Si no hay FX abierta, el Oro puede usar los 2 cupos.
    """
    direction = usd_exposure_direction(symbol, action)
    if direction is None:
        return None
    limit = int(load_profile_config().get("max_usd_correlated_positions", 2))
    same_direction = [
        position.get("symbol", "")
        for position in open_positions
        if usd_exposure_direction(position.get("symbol", ""), position.get("type", "")) == direction
    ]
    if len(same_direction) >= limit:
        return f"Escudo de Correlación USD: {len(same_direction)}/{limit} posiciones en {direction} ({', '.join(same_direction)})."

    if not is_gold_vip_symbol(symbol) and limit >= 2:
        fx_same_dir = [sym for sym in same_direction if not is_gold_vip_symbol(sym)]
        max_fx_slots = max(1, limit - 1)
        if len(fx_same_dir) >= max_fx_slots:
            return (
                f"Escudo de Correlación USD (Reserva VIP Oro): divisas FX limitadas a "
                f"{len(fx_same_dir)}/{max_fx_slots} cupo en {direction} ({', '.join(fx_same_dir)}); "
                f"2.º cupo reservado exclusivamente para XAUUSD."
            )
    return None


def non_gold_capacity_veto(symbol: str, open_positions: list, max_open_positions: int = 4) -> str | None:
    """
    Reserva Global VIP de Cupos para el Oro:
    - Tope global de cuenta: `max_open_positions` (4).
    - Los activos secundarios (FX, Índices, Petróleo, Cripto) solo pueden ocupar hasta `max_open_positions - 2` (2)
      posiciones simultáneas, garantizando siempre al menos 2 cupos libres exclusivos para XAUUSD.
    """
    if len(open_positions) >= max_open_positions:
        return f"Límite de posiciones abiertas alcanzado ({len(open_positions)}/{max_open_positions})."
    if not is_gold_vip_symbol(symbol) and max_open_positions >= 4:
        non_gold_open = [
            p.get("symbol", "")
            for p in open_positions
            if not is_gold_vip_symbol(p.get("symbol", ""))
        ]
        max_non_gold = max(1, max_open_positions - 2)
        if len(non_gold_open) >= max_non_gold:
            return (
                f"Prioridad VIP Oro: activos secundarios limitados a {len(non_gold_open)}/{max_non_gold} "
                f"posiciones ({', '.join(non_gold_open)}); 2 cupos globales reservados para XAUUSD."
            )
    return None


def gold_or_duplicate_symbol_veto(
    symbol: str,
    action: str,
    open_positions: list,
    *,
    current_price: float = 0.0,
    caller_magic: int | None = None,
    allow_same_magic_layer2: bool = False,
    max_gold_positions: int = 2,
) -> str | None:
    """
    Control de duplicidad por activo con Doble Cupo VIP Especial para el Oro (XAUUSD):
    - Activos secundarios: máximo 1 posición abierta por símbolo.
    - Oro (XAUUSD): permite hasta 2 entradas especiales simultáneas en la MISMA dirección
      (respetando <= 2 posiciones USD totales) cuando la 1.ª posición ya aseguró Break-Even
      o lleva >= $1.20 de avance en ganancia flotante positiva, evitando doble disparo ciego.
    """
    clean_target = RiskGuardian._clean_base_symbol(symbol)
    same_sym = [
        p for p in open_positions
        if RiskGuardian._clean_base_symbol(p.get("symbol", "")) == clean_target
    ]
    if not same_sym:
        return None

    if not is_gold_vip_symbol(clean_target):
        return f"Ya existe una posición activa en {same_sym[0].get('symbol')}."

    if len(same_sym) >= max_gold_positions:
        return f"Cupo VIP Oro completo: ya existen {len(same_sym)}/{max_gold_positions} posiciones activas en XAUUSD."

    p0 = same_sym[0]
    p0_is_buy = str(p0.get("type", "")).upper() in ("BUY", "COMPRA", "0")
    req_is_buy = str(action if action is not None else "").upper() in ("BUY", "COMPRA", "0")
    p0_dir = "BUY" if p0_is_buy else "SELL"
    req_dir = "BUY" if req_is_buy else "SELL"
    if p0_is_buy != req_is_buy:
        return (
            f"Conflicto direccional en Oro: ya existe {p0.get('symbol')} {p0_dir} abierta; "
            f"prohibido abrir {req_dir} en dirección opuesta."
        )

    p0_magic = int(p0.get("magic") or 0)
    if caller_magic and p0_magic and int(caller_magic) == p0_magic and not allow_same_magic_layer2:
        return (
            f"Este motor (#{caller_magic}) ya mantiene una posición activa en {p0.get('symbol')}; "
            f"el 2.º cupo VIP Oro queda reservado para otro especialista o Capa 2."
        )

    if is_position_risk_free(p0):
        return None

    p0_open = float(p0.get("price_open") or 0.0)
    ref_px = float(current_price or p0.get("current_price") or 0.0)
    fav_move = ((ref_px - p0_open) if req_is_buy else (p0_open - ref_px)) if (p0_open > 0 and ref_px > 0) else 0.0
    p0_profit = float(p0.get("profit") or 0.0)
    if fav_move >= 1.20 and p0_profit >= 0.0:
        return None

    return (
        f"2.º Cupo VIP Oro en espera: la 1.ª entrada en {p0.get('symbol')} debe asegurar Break-Even "
        f"o avanzar >= $1.20 a favor (avance actual ${fav_move:+.2f}) antes de sumar la 2.ª entrada."
    )


def beta_risk_direction(symbol: str, action: str) -> str | None:
    """Devuelve 'RISK_ON_BETA' o 'RISK_OFF_BETA' para índices Tech (NAS100/USTEC) y Cripto (BTCUSD)."""
    s = (symbol or "").upper()
    act = str(action if action is not None else "").upper()
    is_buy = act in ("BUY", "COMPRA", "0")
    is_sell = act in ("SELL", "VENTA", "1")
    if not (is_buy or is_sell):
        return None
    if any(k in s for k in ("NAS", "USTEC", "US100", "NDX", "US30", "SPX", "US500", "BTC", "ETH")):
        return "RISK_ON_BETA" if is_buy else "RISK_OFF_BETA"
    return None


def is_position_risk_free(pos: Dict[str, Any]) -> bool:
    """Indica si una posición abierta ya tiene su Stop Loss asegurado en Break-Even o ganancia."""
    p_type = str(pos.get("type", "") or "").upper()
    p_open = float(pos.get("price_open") or 0.0)
    p_sl = float(pos.get("sl") or 0.0)
    if p_open <= 0 or p_sl <= 0:
        return False
    if p_type in ("BUY", "0"):
        return p_sl >= p_open
    if p_type in ("SELL", "1"):
        return p_sl <= p_open
    return False


class RiskGuardian:
    def __init__(
        self,
        risk_per_trade_pct: float = 2.0,
        max_daily_loss_pct: float = 6.0,
        min_risk_reward_ratio: float = 2.0,
        max_open_positions: int = 4,
    ):
        self.risk_per_trade_pct = risk_per_trade_pct
        self.max_daily_loss_pct = max_daily_loss_pct
        self.min_risk_reward_ratio = min_risk_reward_ratio
        self.max_open_positions = max_open_positions

        self.max_spread_rules = {
            "EURUSD": 2.8,
            "GBPUSD": 3.2,
            "USDJPY": 2.8,
            "AUDUSD": 3.0,
            "USDCAD": 3.0,
            "XAUUSD": 6.0,     # En Oro: 1 pip = $0.10 -> 6.0 pips = $0.60 de spread máx
            "NAS100": 4.5,     # En Nasdaq: 4.5 puntos de spread máx
            "USTEC": 4.5,
            "US100": 4.5,
            "USOIL": 6.0,      # En Petróleo: 1 pip = $0.01 -> 6.0 pips = $0.06 de spread máx
            "XTIUSD": 6.0,
            "USOUSD": 6.0,
            "CL-OIL": 6.0,
            "BTCUSD": 95.0,
        }

        self.daily_start_equity = None
        self.daily_date = None
        self._baseline_by_login: Dict[tuple, float] = {}

    @staticmethod
    def _clean_base_symbol(symbol: str) -> str:
        s = (symbol or "").upper().strip()
        for suf in (".SC", ".R", ".M", ".PRO", ".ECN", "+", "M"):
            if len(s) > 6 and s.endswith(suf):
                s = s[: -len(suf)]
                break
        if any(k in s for k in ("NAS100", "USTEC", "US100", "NDX100")):
            return "NAS100"
        if any(k in s for k in ("USOIL", "XTIUSD", "USOUSD", "CL-OIL", "WTI")):
            return "USOIL"
        if s == "GOLD" or s.startswith("XAUUSD"):
            return "XAUUSD"
        return s

    def _max_spread_for(self, symbol: str) -> float:
        base = self._clean_base_symbol(symbol)
        if base in self.max_spread_rules:
            return self.max_spread_rules[base]
        for k, v in self.max_spread_rules.items():
            if base.startswith(k):
                return v
        return 5.0

    def update_daily_baseline(
        self,
        current_equity: float,
        current_balance: float = 0.0,
        realized_pnl_today: float = 0.0,
        account_login: Any = None,
    ) -> float:
        """
        Actualiza el balance base real de apertura del día (no un pico intradía en RAM)
        para medir el drawdown diario con exactitud institucional.
        """
        today = datetime.now().date()
        estimated_start = (
            (current_balance - realized_pnl_today)
            if (current_balance > 0 and abs(realized_pnl_today) > 1e-6)
            else (current_balance if current_balance > 0 else current_equity)
        )
        if estimated_start <= 0:
            estimated_start = current_equity

        if account_login:
            key = (int(account_login), today)
            if key not in self._baseline_by_login or abs(realized_pnl_today) > 1e-6:
                self._baseline_by_login[key] = estimated_start
            self.daily_date = today
            self.daily_start_equity = self._baseline_by_login[key]
            return self.daily_start_equity

        if self.daily_date != today or self.daily_start_equity is None or self.daily_start_equity <= 0:
            self.daily_date = today
            self.daily_start_equity = estimated_start
        return self.daily_start_equity

    def check_daily_kill_switch(
        self,
        account_summary: Dict[str, Any],
        realized_pnl_today: float = 0.0,
    ) -> Tuple[bool, str]:
        """Verifica si la cuenta superó el límite de pérdida diaria respecto al inicio real del día."""
        balance = float(account_summary.get("balance", 0.0) or 0.0)
        equity = float(account_summary.get("equity", balance) or balance)
        if balance <= 0 or equity <= 0:
            return True, "OK"
        base = self.update_daily_baseline(
            current_equity=equity,
            current_balance=balance,
            realized_pnl_today=realized_pnl_today,
            account_login=account_summary.get("login"),
        )
        if base > 0:
            dd_pct = ((base - equity) / base) * 100.0
            if dd_pct >= self.max_daily_loss_pct:
                return (
                    False,
                    f"KILL-SWITCH ACTIVO: Drawdown diario alcanzó {dd_pct:.2f}% respecto al inicio del día (Máx: {self.max_daily_loss_pct}%).",
                )
        return True, "OK"

    def validate_opportunity(
        self,
        symbol: str,
        signal_type: str,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        account_summary: Dict[str, Any],
        open_positions: list,
        current_spread_pips: float,
        tick_info: Dict[str, Any],
        realized_pnl_today: float = 0.0,
        *,
        caller_magic: int | None = None,
        allow_same_magic_layer2: bool = False,
    ) -> Tuple[bool, str, float]:
        """
        Valida una oportunidad generada por los agentes.
        Retorna: (aprobado: bool, razon: str, lotaje_aprobado: float)
        """
        balance = float(account_summary.get("balance", 0.0) or 0.0)
        equity = float(account_summary.get("equity", 0.0) or 0.0)

        if balance <= 0 or equity <= 0:
            return False, "Balance o equidad insuficiente o nula.", 0.0

        # Regla institucional Petróleo: SOLO VENTA
        if RiskCalculator.is_oil_symbol(symbol) and str(signal_type).upper() == "BUY":
            return False, "🛢️ Regla Petróleo: Prohibido COMPRAR en Petróleo (configurado SOLO EN VENTA).", 0.0

        # 1. Kill-Switch de Pérdida Diaria (anclado al inicio real del día)
        ks_ok, ks_msg = self.check_daily_kill_switch(account_summary, realized_pnl_today=realized_pnl_today)
        if not ks_ok:
            return False, ks_msg, 0.0

        # 2. Límite Global + Reserva VIP de 2 Cupos para el Oro (XAUUSD)
        cap_veto = non_gold_capacity_veto(symbol, open_positions, self.max_open_positions)
        if cap_veto:
            return False, cap_veto, 0.0

        # 3. Duplicidad por Activo (máx 1 en secundarios, hasta 2 entradas especiales VIP en XAUUSD)
        dup_veto = gold_or_duplicate_symbol_veto(
            symbol,
            signal_type,
            open_positions,
            current_price=entry_price,
            caller_magic=caller_magic,
            allow_same_magic_layer2=allow_same_magic_layer2,
        )
        if dup_veto:
            return False, dup_veto, 0.0

        # 3b. Escudo de Correlación USD con Reserva VIP Oro (máx 2 USD totales, máx 1 FX por dirección)
        correlation_veto = usd_correlation_veto(symbol, signal_type, open_positions)
        if correlation_veto:
            return False, correlation_veto, 0.0

        # 4. Filtro de Spread
        max_allowed_spread = self._max_spread_for(symbol)
        if current_spread_pips > max_allowed_spread:
            return (
                False,
                f"Spread elevado ({current_spread_pips:.1f} pips > límite {max_allowed_spread} pips en {symbol}).",
                0.0,
            )

        # 5. Validación del Ratio Riesgo / Beneficio (Mínimo 1:2)
        action = signal_type.upper()
        if not all(math.isfinite(price) for price in (entry_price, sl_price, tp_price)):
            return False, "Entrada, Stop Loss o Take Profit inválido.", 0.0
        if action == "BUY" and sl_price < entry_price < tp_price:
            risk_distance = entry_price - sl_price
            reward_distance = tp_price - entry_price
        elif action == "SELL" and tp_price < entry_price < sl_price:
            risk_distance = sl_price - entry_price
            reward_distance = entry_price - tp_price
        else:
            return False, "Stop Loss o Take Profit incompatible con la dirección de la orden.", 0.0

        rr_ratio = reward_distance / risk_distance
        if rr_ratio < (self.min_risk_reward_ratio - 0.05):
            return False, f"Ratio R/B insuficiente ({rr_ratio:.2f} < mínimo {self.min_risk_reward_ratio}).", 0.0

        try:
            lot, details = RiskCalculator.size_from_tick(
                symbol, entry_price, sl_price, balance, self.risk_per_trade_pct, tick_info
            )
        except ValueError as error:
            return False, str(error), 0.0
        currency_label = account_summary.get("currency", "")
        return (
            True,
            f"Riesgo validado al {details['target_risk_pct']:.2f}%. Lote {lot} "
            f"(pérdida estimada al SL antes de comisiones: {details['actual_risk_amount']:.2f} {currency_label}, "
            f"{details['actual_risk_pct']:.2f}%, RR 1:{rr_ratio:.1f}).",
            lot,
        )
