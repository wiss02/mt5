"""
Risk & Correlation Shield — Auditoría determinista de correlación USD,
Doble Cerradura de Riesgo <= 2.0% (USD / USC), regla Petróleo SOLO VENTA
y geometría del Candado 1:2 (+1.2R).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import sys
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[4]
if not (ROOT / "src").exists():
    for parent in Path(__file__).resolve().parents:
        if (parent / "src").exists():
            ROOT = parent
            break
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from src.core.ai_profiles import load_profile_config
from src.core.mt5_connector import MT5Connector
from src.core.risk_calculator import RiskCalculator

LIVE_STATE_PATH = ROOT / "data" / "live_state.json"
MANAGED_POSITIONS_PATH = ROOT / "data" / "managed_positions.json"

CANONICAL_ALIASES = {
    "GOLD": "XAUUSD",
    "XAUUSD": "XAUUSD",
    "USTEC": "NAS100",
    "US100": "NAS100",
    "NDX100": "NAS100",
    "NAS100": "NAS100",
    "XTIUSD": "USOIL",
    "USOUSD": "USOIL",
    "WTI": "USOIL",
    "CL-OIL": "USOIL",
    "USOIL": "USOIL",
}


def clean_base_symbol(symbol: str) -> str:
    s = (symbol or "").upper().strip()
    for suf in (".SC", ".R", ".M", ".PRO", ".ECN", "+"):
        if len(s) > 5 and s.endswith(suf):
            s = s[: -len(suf)]
            break
    if len(s) > 6 and s.endswith("M"):
        s = s[:-1]
    return CANONICAL_ALIASES.get(s, s)


def usd_exposure_direction(symbol: str, action: str) -> Optional[str]:
    """Clasifica exposición directa al dólar estadounidense: LONG_USD, SHORT_USD o None."""
    s = clean_base_symbol(symbol)
    act = str(action or "").upper().strip()
    is_buy = act in ("BUY", "COMPRA", "0")
    is_sell = act in ("SELL", "VENTA", "1")
    if not (is_buy or is_sell):
        return None
    if any(s.startswith(p) for p in ("XAU", "EURUSD", "GBPUSD", "AUDUSD", "NZDUSD")):
        return "SHORT_USD" if is_buy else "LONG_USD"
    if any(s.startswith(p) for p in ("USDJPY", "USDCAD", "USDCHF")):
        return "LONG_USD" if is_buy else "SHORT_USD"
    return None


def _load_json(path: Path) -> Dict[str, Any]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def audit_risk_and_correlation(
    symbol: str,
    action: Optional[str] = None,
    entry: Optional[float] = None,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    risk_pct: float = 2.0,
    live: bool = False,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    base_sym = clean_base_symbol(symbol)
    profile_cfg = load_profile_config()
    max_corr = int(profile_cfg.get("max_usd_correlated_positions", 2))
    state = _load_json(LIVE_STATE_PATH)
    snapshot_mode = str(state.get("mode") or (state.get("account") or {}).get("mode") or "").upper()
    target_mode = (mode or snapshot_mode or "DEMO").upper()
    if snapshot_mode != target_mode:
        state = {}
    managed_raw = _load_json(MANAGED_POSITIONS_PATH)

    account: Dict[str, Any] = dict(state.get("account") or {})
    open_positions: List[Dict[str, Any]] = list(state.get("open_positions") or [])
    entry_plans = state.get("entry_plans") or {}
    plan: Dict[str, Any] = dict(entry_plans.get(base_sym) or entry_plans.get(symbol.upper()) or {})
    if str(plan.get("account_mode") or target_mode).upper() != target_mode:
        plan = {}
    scanned = next(
        (
            m
            for m in (state.get("scanned_markets") or [])
            if str(m.get("account_mode") or target_mode).upper() == target_mode
            and base_sym in (clean_base_symbol(m.get("symbol")), clean_base_symbol(m.get("broker_symbol")))
        ),
        {},
    )

    data_source = "live_state.json" if state else "SIN_INSTANTANEA"
    live_lot_details: Optional[Dict[str, Any]] = None
    live_warning: Optional[str] = None

    resolved_action = (action or plan.get("action") or scanned.get("signal") or "").upper().strip()
    if resolved_action not in ("BUY", "SELL"):
        resolved_action = "SELL" if RiskCalculator.is_oil_symbol(base_sym) else "BUY"

    if live:
        connector = MT5Connector(active_mode=target_mode)
        connected = False
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                connected = connector.connect(mode=target_mode)
            if connected:
                data_source = f"MT5_LIVE ({target_mode})"
                account = connector.get_account_summary()
                open_positions = connector.get_open_positions()
                rc = RiskCalculator(risk_pct=min(2.0, float(risk_pct)))
                bal = float(account.get("balance", 0.0) or 0.0)
                if (entry is None or sl is None) and bal > 0:
                    live_plan = rc.analyze_optimal_entry(
                        connector,
                        symbol,
                        action=resolved_action,
                        account_balance=bal,
                        risk_pct=min(2.0, float(risk_pct)),
                        size_position=False,
                    )
                    if live_plan.get("success"):
                        plan = live_plan
                    else:
                        plan = {}
                if str(plan.get("action", "")).upper() == resolved_action:
                    sized_entry = entry if entry is not None else plan.get("entry_price")
                    sized_sl = sl if sl is not None else plan.get("optimal_sl")
                else:
                    sized_entry, sized_sl = entry, sl
                if bal > 0 and sized_entry is not None and sized_sl is not None:
                    _, live_lot_details = rc.calculate_lot(symbol, sized_entry, sized_sl, bal, risk_pct=risk_pct)
            else:
                live_warning = connector.last_error_message or f"No se pudo conectar a MT5 ({target_mode})."
        except Exception as exc:
            live_warning = f"Error conectando a MT5: {exc}"
        finally:
            if connected:
                with contextlib.redirect_stdout(io.StringIO()):
                    connector.disconnect()

    blocking_reasons: List[str] = []
    warnings_list: List[str] = []
    if live_warning:
        warnings_list.append(f"Consulta MT5: {live_warning}")

    # 1. Auditoría Regla Petróleo SOLO VENTA
    is_oil = RiskCalculator.is_oil_symbol(symbol) or RiskCalculator.is_oil_symbol(base_sym)
    oil_passed = not (is_oil and resolved_action == "BUY")
    if not oil_passed:
        blocking_reasons.append(
            f"REGLA PETRÓLEO SOLO VENTA: Prohibido ejecutar BUY en {base_sym}. Solo se permiten ventas (SELL)."
        )

    # 2. Auditoría Escudo de Correlación USD y duplicados
    target_usd_dir = usd_exposure_direction(base_sym, resolved_action)
    long_usd_positions: List[Dict[str, Any]] = []
    short_usd_positions: List[Dict[str, Any]] = []
    non_usd_positions: List[Dict[str, Any]] = []
    duplicate_open = False

    for pos in open_positions:
        p_sym_raw = str(pos.get("symbol", ""))
        p_base = clean_base_symbol(p_sym_raw)
        p_type = str(pos.get("type", "")).upper()
        p_dir = usd_exposure_direction(p_base, p_type)
        summary_item = {
            "ticket": pos.get("ticket"),
            "symbol": p_sym_raw,
            "base_symbol": p_base,
            "type": p_type,
            "volume": pos.get("volume"),
            "profit": pos.get("profit"),
            "usd_direction": p_dir or "NON_USD",
        }
        if p_base == base_sym:
            duplicate_open = True
        if p_dir == "LONG_USD":
            long_usd_positions.append(summary_item)
        elif p_dir == "SHORT_USD":
            short_usd_positions.append(summary_item)
        else:
            non_usd_positions.append(summary_item)

    same_dir_list = (
        long_usd_positions if target_usd_dir == "LONG_USD" else (short_usd_positions if target_usd_dir == "SHORT_USD" else [])
    )
    opposite_dir_list = (
        short_usd_positions if target_usd_dir == "LONG_USD" else (long_usd_positions if target_usd_dir == "SHORT_USD" else [])
    )

    correlation_passed = True
    if duplicate_open:
        correlation_passed = False
        blocking_reasons.append(f"Duplicación de activo: ya existe una posición abierta en {base_sym}.")

    if target_usd_dir and len(same_dir_list) >= max_corr:
        correlation_passed = False
        syms_str = ", ".join(p["symbol"] for p in same_dir_list)
        blocking_reasons.append(
            f"Escudo de Correlación USD superado: ya hay {len(same_dir_list)}/{max_corr} posiciones en {target_usd_dir} ({syms_str})."
        )
    elif target_usd_dir and opposite_dir_list:
        opp_str = ", ".join(p["symbol"] for p in opposite_dir_list)
        warnings_list.append(
            f"Exposición cruzada al USD: la propuesta ({target_usd_dir}) va opuesta a posiciones activas ({opp_str})."
        )

    # 3. Auditoría de Doble Cerradura de Riesgo <= 2.0% (Determinista Python)
    enforced_max_risk_pct = 2.0
    requested_risk_pct = float(risk_pct)
    risk_cap_ok = 0 < requested_risk_pct <= enforced_max_risk_pct
    if not risk_cap_ok:
        blocking_reasons.append(
            f"Riesgo solicitado inválido: {requested_risk_pct:.2f}%. Debe ser positivo y de hasta {enforced_max_risk_pct:.1f}%."
        )

    balance = float(account.get("balance", 0.0) or 0.0)
    equity = float(account.get("equity", 0.0) or 0.0)
    currency = str(account.get("currency", "USD") or "USD")
    max_risk_amount = round(balance * requested_risk_pct / 100.0, 4) if risk_cap_ok else None

    lot_details = live_lot_details or {}
    cached_lot = plan.get("lot_details")
    if (not live and isinstance(cached_lot, dict)
            and str(plan.get("action", "")).upper() == resolved_action
            and (entry is None or entry == plan.get("entry_price"))
            and (sl is None or sl == plan.get("optimal_sl"))
            and cached_lot.get("balance") == balance
            and cached_lot.get("target_risk_pct") == requested_risk_pct):
        lot_details = cached_lot
    actual_risk_pct = lot_details.get("actual_risk_pct")
    actual_risk_amount = lot_details.get("actual_risk_amount")
    recommended_lot = lot_details.get("final_lot")
    sizing_known = all(isinstance(value, (int, float)) and math.isfinite(value) and value >= 0
                       for value in (actual_risk_pct, actual_risk_amount, recommended_lot)) and recommended_lot > 0

    risk_2pct_passed = risk_cap_ok and balance > 0 and sizing_known
    risk_note = "Dimensionamiento de RiskCalculator disponible." if sizing_known else "Dimensionamiento pendiente."
    if balance <= 0:
        risk_2pct_passed = False
        blocking_reasons.append("Balance nulo o no disponible para calcular riesgo del 2.0%.")
    elif sizing_known and risk_cap_ok and actual_risk_pct > requested_risk_pct:
        risk_2pct_passed = False
        risk_note = (
            f"El lote mínimo ({recommended_lot}) implica {actual_risk_pct:.2f}% de riesgo "
            f"({actual_risk_amount:.2f} {currency}) sobre balance de {balance:.2f} {currency}, "
            f"superando el límite solicitado de {requested_risk_pct:.2f}%."
        )
        blocking_reasons.append(f"Doble Cerradura 2.0%: {risk_note}")
    elif not sizing_known:
        warnings_list.append(
            "Falta un dimensionamiento de RiskCalculator para la cuenta, dirección, entrada, SL y riesgo solicitados."
        )

    # 4. Auditoría de Geometría Candado 1:2 (+1.2R) y Trailing M5
    plan_matches_action = str(plan.get("action", "")).upper() == resolved_action
    geometry_source = "custom_args"
    eff_entry = entry
    eff_sl = sl
    eff_tp = tp

    if eff_entry is None or eff_sl is None or eff_tp is None:
        if plan and plan_matches_action:
            geometry_source = "entry_plan_exact"
            eff_entry = eff_entry if eff_entry is not None else plan.get("entry_price")
            eff_sl = eff_sl if eff_sl is not None else plan.get("optimal_sl")
            eff_tp = eff_tp if eff_tp is not None else plan.get("optimal_tp")
        else:
            geometry_source = "estimated_from_atr_opposite_plan"
            curr_p = scanned.get("current_price") or plan.get("entry_price")
            atr_val = float(plan.get("atr_m15") or scanned.get("atr") or 0.0)
            if curr_p is not None and atr_val > 0:
                eff_entry = float(curr_p) if eff_entry is None else eff_entry
                r_dist = 1.4 * atr_val
                if resolved_action == "BUY":
                    eff_sl = round(eff_entry - r_dist, 5) if eff_sl is None else eff_sl
                    eff_tp = round(eff_entry + 3.0 * r_dist, 5) if eff_tp is None else eff_tp
                else:
                    eff_sl = round(eff_entry + r_dist, 5) if eff_sl is None else eff_sl
                    eff_tp = round(eff_entry - 3.0 * r_dist, 5) if eff_tp is None else eff_tp
                warnings_list.append(
                    f"El entry_plan guardado en live_state.json es para {plan.get('action')}, distinto a {resolved_action}; "
                    "se estimó geometría 1:3 con 1.4*ATR. Pasa --entry/--sl/--tp o --live para niveles exactos."
                )

    lock_passed = False
    rr_ratio: Optional[float] = None
    target_1_to_2: Optional[float] = None
    locked_sl_1_2: Optional[float] = None
    direction_geometry_valid = False

    if eff_entry is not None and eff_sl is not None and eff_tp is not None:
        eff_entry_f = float(eff_entry)
        eff_sl_f = float(eff_sl)
        eff_tp_f = float(eff_tp)
        is_buy = resolved_action == "BUY"
        direction_geometry_valid = (
            (eff_sl_f < eff_entry_f < eff_tp_f) if is_buy else (eff_tp_f < eff_entry_f < eff_sl_f)
        )
        risk_dist = abs(eff_entry_f - eff_sl_f)
        reward_dist = abs(eff_tp_f - eff_entry_f)
        if direction_geometry_valid and risk_dist > 0:
            rr_ratio = round(reward_dist / risk_dist, 2)
            target_1_to_2 = round(eff_entry_f + 2.0 * risk_dist if is_buy else eff_entry_f - 2.0 * risk_dist, 5)
            locked_sl_1_2 = round(eff_entry_f + 1.2 * risk_dist if is_buy else eff_entry_f - 1.2 * risk_dist, 5)
            lock_passed = rr_ratio >= 1.95
            if not lock_passed:
                blocking_reasons.append(f"Ratio R/B insuficiente ({rr_ratio:.2f} < 2.00 requerido para Candado 1:2).")
        else:
            blocking_reasons.append(
                f"Geometría SL/TP inválida para {resolved_action}: entry={eff_entry_f}, sl={eff_sl_f}, tp={eff_tp_f}."
            )
    else:
        warnings_list.append("Sin niveles entry/sl/tp suficientes para validar geometría 1:2.")

    # Revisar estado de Candado 1:2 en managed_positions.json para la cuenta activa
    active_login = account.get("login")
    managed_active_account = []
    managed_other_accounts = 0
    for ticket, m_info in managed_raw.items():
        if not isinstance(m_info, dict):
            continue
        if active_login and m_info.get("account_login") == active_login:
            managed_active_account.append({"ticket": ticket, **m_info})
        else:
            managed_other_accounts += 1

    # 5. Auditoría de Trading Algorítmico MT5 y Zona Anti-Piso/Anti-Techo (6h)
    algo_trading_enabled = bool(account.get("algo_trading_enabled", account.get("trade_allowed", True)))
    if account and not algo_trading_enabled:
        blocking_reasons.append(
            "MT5 Trading Algorítmico APAGADO (trade_allowed=False / error 10027): activa el botón verde 'Trading algorítmico' en MetaTrader 5."
        )

    range_pos_pct = plan.get("range_pos_pct") if plan.get("range_pos_pct") is not None else scanned.get("range_pos_pct")
    range_zone_passed = True
    if range_pos_pct is not None:
        rp = float(range_pos_pct)
        min_sell_rp = 45.0 if is_oil else 35.0
        if resolved_action == "SELL" and rp < min_sell_rp:
            range_zone_passed = False
            blocking_reasons.append(
                f"Filtro Anti-Piso: {base_sym} en {rp:.1f}% del rango 6h (< {min_sell_rp:.0f}% requerido para SELL)."
            )
        elif resolved_action == "BUY" and rp > 75.0:
            range_zone_passed = False
            blocking_reasons.append(
                f"Filtro Anti-Techo: {base_sym} en {rp:.1f}% del rango 6h (> 75% máximo para BUY)."
            )

    if blocking_reasons:
        verdict = "BLOQUEADO"
    elif warnings_list:
        verdict = "ADVERTENCIA"
    else:
        verdict = "APROBADO"

    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "live_state_last_update": state.get("last_update"),
        "data_source": data_source,
        "proposal": {
            "symbol_requested": symbol,
            "base_symbol": base_sym,
            "action": resolved_action,
            "target_usd_direction": target_usd_dir or "NON_USD",
        },
        "overall_verdict": verdict,
        "blocking_reasons": blocking_reasons,
        "warnings": warnings_list,
        "account_context": {
            "mode": target_mode,
            "login": active_login,
            "server": account.get("server"),
            "currency": currency,
            "balance": balance,
            "equity": equity,
            "account_type": "CENTAVO (USC)" if currency.upper() == "USC" else f"ESTANDAR ({currency})",
        },
        "profile_config": {
            "active_profile": profile_cfg.get("active_profile"),
            "max_usd_correlated_positions": max_corr,
            "anthropic_quota_status": profile_cfg.get("anthropic_quota_status"),
        },
        "oil_rule_audit": {
            "is_oil_symbol": is_oil,
            "passed": oil_passed,
            "rule": "SOLO VENTA (SELL)" if is_oil else "No aplica (no es petróleo)",
        },
        "usd_correlation_audit": {
            "passed": correlation_passed,
            "duplicate_symbol_open": duplicate_open,
            "target_usd_direction": target_usd_dir or "NON_USD",
            "max_allowed_same_direction": max_corr,
            "current_same_direction_count": len(same_dir_list),
            "projected_same_direction_count": len(same_dir_list) + (1 if target_usd_dir else 0),
            "same_direction_positions": same_dir_list,
            "opposite_direction_positions": opposite_dir_list,
            "total_open_positions": len(open_positions),
        },
        "risk_2pct_audit": {
            "passed": risk_2pct_passed,
            "calculated_by": "deterministic_python",
            "max_allowed_risk_pct": enforced_max_risk_pct,
            "max_risk_amount_currency": max_risk_amount,
            "currency": currency,
            "recommended_lot": recommended_lot,
            "actual_risk_amount_currency": actual_risk_amount,
            "actual_risk_pct": actual_risk_pct,
            "note": risk_note,
        },
        "algo_trading_enabled": algo_trading_enabled,
        "range_zone_audit": {
            "passed": range_zone_passed,
            "range_pos_pct_6h": range_pos_pct,
        },
        "lock_1_to_2_audit": {
            "passed": lock_passed,
            "geometry_source": geometry_source,
            "entry_price": eff_entry,
            "stop_loss": eff_sl,
            "take_profit": eff_tp,
            "rr_ratio": rr_ratio,
            "target_1_to_2": target_1_to_2,
            "locked_profit_sl_at_1_2": locked_sl_1_2,
            "rule": "SL Progresivo M5+ATR: +0.85R Break-Even (+0.08R), +1.40R Parcial (+0.55R), >=2.0R Candado 1:2 (+1.20R) + Trailing continuo.",
            "managed_positions_active_account": managed_active_account,
            "managed_positions_other_accounts_ignored": managed_other_accounts,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Risk & Correlation Shield — Auditoría determinista USD/2%/1:2.")
    parser.add_argument("--symbol", default="XAUUSD", help="Símbolo propuesto (ej. XAUUSD, EURUSD, USOIL, USDJPY).")
    parser.add_argument("--action", default=None, choices=["BUY", "SELL", "buy", "sell"], help="Dirección propuesta (BUY o SELL).")
    parser.add_argument("--entry", type=float, default=None, help="Precio de entrada personalizado (opcional).")
    parser.add_argument("--sl", type=float, default=None, help="Precio de Stop Loss personalizado (opcional).")
    parser.add_argument("--tp", type=float, default=None, help="Precio de Take Profit personalizado (opcional).")
    parser.add_argument("--risk-pct", type=float, default=2.0, help="Porcentaje de riesgo objetivo (tope estricto 2.0%).")
    parser.add_argument("--live", action="store_true", help="Consultar posiciones y RiskCalculator directamente en MT5.")
    parser.add_argument("--mode", default=None, choices=["DEMO", "REAL"], help="Cuenta objetivo para la instantánea y para --live.")
    args = parser.parse_args()

    result = audit_risk_and_correlation(
        symbol=args.symbol,
        action=args.action,
        entry=args.entry,
        sl=args.sl,
        tp=args.tp,
        risk_pct=args.risk_pct,
        live=args.live,
        mode=args.mode,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
