"""
News Volatility Reactor — Consulta eventos macroeconómicos de alto impacto en
MacroNewsEngine y audita el spread actual de data/live_state.json para guiar el
protocolo de absorción post-noticia.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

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

from src.core.macro_news_engine import MacroNewsEngine
from src.core.market_heatmap import detect_market_session

LIVE_STATE_PATH = ROOT / "data" / "live_state.json"

# Referencia sincronizada con src/agents/risk_guardian.py
REFERENCE_MAX_SPREAD_PIPS: Dict[str, float] = {
    "EURUSD": 2.8,
    "GBPUSD": 3.2,
    "USDJPY": 2.8,
    "AUDUSD": 3.0,
    "USDCAD": 3.0,
    "XAUUSD": 6.0,
    "NAS100": 4.5,
    "USTEC": 4.5,
    "US100": 4.5,
    "USOIL": 6.0,
    "XTIUSD": 6.0,
    "USOUSD": 6.0,
    "CL-OIL": 6.0,
    "BTCUSD": 95.0,
}

PIP_SIZE_BY_BASE: Dict[str, float] = {
    "XAUUSD": 0.10,
    "USOIL": 0.01,
    "NAS100": 1.0,
    "BTCUSD": 1.0,
    "USDJPY": 0.01,
    "EURUSD": 0.0001,
    "GBPUSD": 0.0001,
}


def load_live_state() -> Dict[str, Any]:
    try:
        if LIVE_STATE_PATH.exists():
            data = json.loads(LIVE_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _clean_base(symbol: str) -> str:
    s = (symbol or "").upper().strip()
    for suf in (".SC", ".R", ".M", ".PRO", ".ECN", "+"):
        if len(s) > 5 and s.endswith(suf):
            s = s[: -len(suf)]
            break
    if len(s) > 6 and s.endswith("M"):
        s = s[:-1]
    alias = {"USOUSD": "USOIL", "XTIUSD": "USOIL", "WTI": "USOIL", "USTEC": "NAS100", "GOLD": "XAUUSD"}
    return alias.get(s, s)


def _classify_event_window(minutes_to_event: int) -> str:
    if -15 <= minutes_to_event <= 0:
        return "CHOQUE_INICIAL_WHIPSAW"
    if -60 <= minutes_to_event < -15:
        return "ABSORCION_POST_NOTICIA"
    if -120 <= minutes_to_event < -60:
        return "CONTINUACION_POST_NOTICIA"
    if 0 < minutes_to_event <= 30:
        return "PRE_NOTICIA_INMINENTE"
    if 30 < minutes_to_event <= 180:
        return "PRE_NOTICIA_CERCANA"
    return "EVENTO_PROXIMO_24H"


def run_news_radar(symbol: str = "ALL", offline: bool = False) -> Dict[str, Any]:
    target = (symbol or "ALL").upper().strip()
    target_base = "ALL" if target == "ALL" else _clean_base(target)
    state = load_live_state()
    session = detect_market_session()

    cached_macro = state.get("macro_snapshot") if isinstance(state.get("macro_snapshot"), dict) else {}
    macro_snap: Dict[str, Any] = dict(cached_macro)
    data_source = "live_state.json (offline)"

    if not offline:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                live_snap = MacroNewsEngine().get_macro_snapshot("XAUUSD" if target_base == "ALL" else target_base)
            if isinstance(live_snap, dict) and live_snap.get("news"):
                macro_snap = live_snap
                data_source = "MacroNewsEngine (en vivo) + live_state.json"
        except Exception as exc:
            data_source = f"live_state.json (fallback por error de red: {exc})"

    news = macro_snap.get("news") or {}
    raw_events = news.get("high_impact_events") or []
    enriched_events: List[Dict[str, Any]] = []
    phases_seen: List[str] = []

    for ev in raw_events:
        mins = int(ev.get("minutes_to_event", 9999) or 9999)
        phase = _classify_event_window(mins)
        phases_seen.append(phase)
        item = dict(ev)
        item["phase"] = phase
        enriched_events.append(item)

    if "CHOQUE_INICIAL_WHIPSAW" in phases_seen:
        protocol_phase = "CHOQUE_INICIAL_WHIPSAW"
        protocol_guidance = (
            "Noticia recién publicada (-15..0m): vigilar barridos de liquidez en ambos lados y "
            "esperar confirmación de absorción + normalización de spread antes de entrar."
        )
    elif "PRE_NOTICIA_INMINENTE" in phases_seen:
        protocol_phase = "PRE_NOTICIA_INMINENTE"
        protocol_guidance = (
            "Evento de alto impacto en <= 30 min: anticipar ensanchamiento de spread y slippage. "
            "Para XAUUSD no hay veto automático, pero priorizar lectura de absorción post-dato."
        )
    elif "ABSORCION_POST_NOTICIA" in phases_seen:
        protocol_phase = "ABSORCION_POST_NOTICIA"
        protocol_guidance = (
            "Ventana ideal de absorción (-60..-15m): verificar que el spread volvió a rango normal y "
            "evaluar retesteo de FVG/EMA21 a favor del impulso real generado por el dato."
        )
    elif "PRE_NOTICIA_CERCANA" in phases_seen:
        protocol_phase = "PRE_NOTICIA_CERCANA"
        protocol_guidance = "Evento macro en las próximas 3 horas: planificar objetivos realistas y gestionar riesgo."
    else:
        protocol_phase = "MERCADO_NORMAL_SIN_CHOQUE"
        protocol_guidance = "Sin choque macro inmediato: operar estructura técnica y liquidez con auditoría habitual de spread."

    spread_audit: List[Dict[str, Any]] = []
    elevated_symbols: List[str] = []
    for market in state.get("scanned_markets") or []:
        base = _clean_base(market.get("symbol") or market.get("broker_symbol") or "")
        if target_base != "ALL" and base != target_base:
            continue
        spread_pips = float(market.get("spread_pips", 0.0) or 0.0)
        max_ref = REFERENCE_MAX_SPREAD_PIPS.get(base, 5.0)
        atr = float(market.get("atr", 0.0) or 0.0)
        pip_sz = PIP_SIZE_BY_BASE.get(base, 0.0001)
        spread_price = spread_pips * pip_sz
        spread_to_atr_pct = round((spread_price / atr) * 100.0, 2) if atr > 0 else None
        ratio = round(spread_pips / max_ref, 2) if max_ref > 0 else 0.0

        if spread_pips > max_ref:
            sp_status = "ELEVADO"
            elevated_symbols.append(base)
        elif ratio >= 0.75:
            sp_status = "AJUSTADO_VIGILAR"
        else:
            sp_status = "NORMAL"

        spread_audit.append(
            {
                "symbol": base,
                "broker_symbol": market.get("broker_symbol"),
                "spread_pips": spread_pips,
                "max_reference_spread_pips": max_ref,
                "spread_vs_limit_ratio": ratio,
                "atr_m15": atr,
                "spread_to_atr_pct": spread_to_atr_pct,
                "spread_status": sp_status,
            }
        )

    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "live_state_last_update": state.get("last_update"),
        "data_source": data_source,
        "symbol_filter": target_base,
        "session": session,
        "calendar_radar": {
            "status": news.get("status", "CLEAR"),
            "headline_summary": news.get("headline_summary", ""),
            "high_impact_events_count": len(enriched_events),
            "high_impact_events": enriched_events,
            "protocol_phase": protocol_phase,
            "protocol_guidance": protocol_guidance,
        },
        "vix_volatility": macro_snap.get("vix", {}),
        "gold_policy_note": (
            "Regla Oro Nexus: nunca vetar XAUUSD automáticamente por noticias; evaluar absorción real, "
            "spread efectivo y dirección Precio A -> Precio B."
        ),
        "spread_audit": spread_audit,
        "elevated_spread_symbols": elevated_symbols,
        "absorption_checklist": [
            "1. Confirmar que spread_pips esté por debajo de max_reference_spread_pips tras el pico inicial.",
            "2. Verificar cierre de vela M5/M15 sin mecha extrema de rechazo en contra de la dirección.",
            "3. Confirmar estructura Precio A -> Precio B y que el SL quede fuera del barrido inicial + colchón ATR.",
            "4. Revisar Escudo de Correlación USD si el evento impacta simultáneamente a EURUSD, GBPUSD, USDJPY y XAUUSD.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="News Volatility Reactor — Radar de noticias macro y auditoría de spread.")
    parser.add_argument("--symbol", default="ALL", help="Símbolo específico o ALL para auditar toda la cesta.")
    parser.add_argument("--offline", action="store_true", help="Usar únicamente data/live_state.json sin llamadas externas.")
    args = parser.parse_args()

    result = run_news_radar(symbol=args.symbol, offline=args.offline)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
