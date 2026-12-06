"""
Módulo de la Sala de Mando y Chat Interactivo (Command Chat · Antigravity CLI Real).

Conecta la Sala de Mando Web (`http://127.0.0.1:8000/#chat`) directamente con:
1. Antigravity CLI (`agy.exe`) usando los modelos reales del perfil activo (`Gemini 4 Neon`,
   `Gemini 4 Argon`, `Gemini 3.8 Flash`, `Claude 5.5` con fallback automático).
2. El motor determinista de ejecución al 2.0% (`RiskCalculator` + `ManualTrader`).
3. Auditorías reales por gatillo y Post-Mortems reales de `QuantCoach` (DuckDB).
"""

from __future__ import annotations

from contextlib import nullcontext
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.agy_bridge import get_agy_bridge

ROOT = Path(__file__).resolve().parents[2]
CHAT_FILE = ROOT / "data" / "command_chat.json"
STATE_FILE = ROOT / "data" / "live_state.json"

DEFAULT_WELCOME_MESSAGES = [
    {
        "id": "welcome-1",
        "timestamp": datetime.now().strftime("%H:%M:%S"),
        "sender": "Antigravity CLI",
        "role": "Director Supremo · Motor Real agy.exe",
        "avatar": "👑",
        "type": "director",
        "text": (
            "Sala de Mando conectada directamente a Antigravity CLI (agy.exe). "
            "El motor cuantitativo Python vigila tus 7 mercados cada 12s (0 tokens) y el Candado 1:2 cada 3s; "
            "los modelos reales intervienen cuando tú preguntas aquí, cuando salta un gatillo real o cuando cierra un trade."
        ),
    }
]


def load_chat_history(limit: int = 60) -> List[Dict[str, Any]]:
    try:
        if CHAT_FILE.exists():
            data = json.loads(CHAT_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data[-limit:]
    except Exception:
        pass
    return list(DEFAULT_WELCOME_MESSAGES)


def save_chat_history(messages: List[Dict[str, Any]]) -> None:
    try:
        CHAT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CHAT_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(messages[-100:], indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CHAT_FILE)
    except Exception:
        pass


def append_chat_message(
    sender: str,
    role: str,
    avatar: str,
    text: str,
    msg_type: str = "agent",
    symbol: Optional[str] = None,
    plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    history = load_chat_history(limit=100)
    msg_id = f"msg-{int(datetime.now().timestamp() * 1000)}"
    new_msg = {
        "id": msg_id,
        "timestamp": datetime.now().strftime("%H:%M:%S"),
        "sender": sender,
        "role": role,
        "avatar": avatar,
        "type": msg_type,
        "text": text,
    }
    if symbol:
        new_msg["symbol"] = symbol
    if plan:
        new_msg["plan"] = plan

    if history and history[-1].get("text") == text and history[-1].get("sender") == sender:
        return history[-1]

    history.append(new_msg)
    save_chat_history(history)
    return new_msg


def feed_agent_context(
    symbol: str,
    market_scan: Dict[str, Any],
    macro_snap: Dict[str, Any],
    debate_res: Dict[str, Any],
    entry_plan: Dict[str, Any],
) -> None:
    """
    Desactivado intencionalmente para eliminar spam de plantillas simuladas en la Sala de Mando.
    Ahora únicamente los veredictos reales de Antigravity CLI (`agy.exe`), las ejecuciones reales
    y los Post-Mortems de `QuantCoach` escriben en el chat.
    """
    return


def _detect_mentioned_symbol(text_upper: str) -> Optional[str]:
    if any(k in text_upper for k in ("NAS", "USTEC", "US100", "NDX", "NASDAQ")):
        return "NAS100"
    if any(k in text_upper for k in ("OIL", "PETROLEO", "PETRÓLEO", "XTI", "WTI", "USO")):
        return "USOIL"
    if "EURUSD" in text_upper or "EURO" in text_upper:
        return "EURUSD"
    if "GBPUSD" in text_upper or "LIBRA" in text_upper:
        return "GBPUSD"
    if "USDJPY" in text_upper or "YEN" in text_upper:
        return "USDJPY"
    if "BTC" in text_upper or "BITCOIN" in text_upper:
        return "BTCUSD"
    if "XAU" in text_upper or "ORO" in text_upper or "GOLD" in text_upper:
        return "XAUUSD"
    return None


def _load_compact_live_context(connector, focused_symbol: Optional[str], entry_plan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Construye un resumen compacto y veraz del estado en vivo de MT5, Heatmap y DuckDB para Antigravity CLI."""
    account = connector.get_account_summary() if connector.is_connected else {}
    positions = connector.get_open_positions() if connector.is_connected else []

    live_state: Dict[str, Any] = {}
    try:
        if STATE_FILE.exists():
            live_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        live_state = {}

    macro = live_state.get("macro_snapshot") or {}
    heatmap = live_state.get("heatmap") or {}
    learning = live_state.get("learning_summary") or {}

    assets_compact = []
    for a in (heatmap.get("assets") or [])[:7]:
        assets_compact.append({
            "symbol": a.get("symbol"),
            "price": a.get("price"),
            "regime": a.get("regime"),
            "adx": a.get("adx"),
            "pdh": a.get("pdh"),
            "pdl": a.get("pdl"),
            "poc": a.get("poc"),
            "fvg": a.get("fvg") or a.get("nearest_fvg"),
        })

    pos_compact = [
        {
            "ticket": p.get("ticket"),
            "symbol": p.get("symbol"),
            "type": "BUY" if p.get("type") in (0, "BUY") else "SELL",
            "volume": p.get("volume"),
            "open": p.get("price_open"),
            "current": p.get("current_price"),
            "sl": p.get("sl"),
            "tp": p.get("tp"),
            "profit": round(float(p.get("profit", 0.0) or 0.0), 2),
        }
        for p in positions
    ]

    return {
        "connected": bool(connector.is_connected),
        "account": {
            "mode": account.get("mode"),
            "currency": account.get("currency"),
            "balance": account.get("balance"),
            "equity": account.get("equity"),
            "floating_profit": account.get("floating_profit"),
        },
        "open_positions": pos_compact,
        "macro": {
            "dxy": macro.get("dxy"),
            "us10y": macro.get("us10y"),
            "vix": macro.get("vix"),
            "news_status": (macro.get("news") or {}).get("status"),
            "macro_score_for_gold": macro.get("macro_score_for_gold"),
        },
        "nasdaq_leaders_bias": ((heatmap.get("nasdaq_tech") or heatmap.get("nasdaq_leaders") or {}).get("bias")),
        "assets_liquidity_and_regime": assets_compact,
        "journal_stats": learning.get("stats") or {
            "account_mode": learning.get("account_mode"),
            "currency": learning.get("currency"),
            "total_closed": learning.get("total_closed"),
            "win_rate_pct": learning.get("win_rate_pct"),
            "net_closed_profit": learning.get("net_closed_profit"),
        },
        "recent_lessons": [
            (l.get("text") or l.get("lesson_text"))
            for l in (learning.get("coach_lessons") or learning.get("lessons") or [])[:4]
            if isinstance(l, dict)
        ],
        "focused_symbol": focused_symbol,
        "deterministic_2pct_plan": (
            {
                "symbol": entry_plan.get("symbol"),
                "action": entry_plan.get("action"),
                "entry_price": entry_plan.get("entry_price"),
                "optimal_sl": entry_plan.get("optimal_sl"),
                "target_1_to_2": entry_plan.get("target_1_to_2"),
                "locked_sl_at_1_2": entry_plan.get("locked_profit_sl_at_1_2"),
                "optimal_tp": entry_plan.get("optimal_tp"),
                "recommended_lot_2pct": entry_plan.get("recommended_lot"),
                "quality_score": entry_plan.get("entry_quality_score"),
                "notes": entry_plan.get("quality_notes", [])[:4],
            }
            if isinstance(entry_plan, dict) and entry_plan.get("success")
            else None
        ),
    }


def handle_user_chat_command(
    connector,
    user_text: str,
    risk_calc: Any,
    manual_trader: Any,
    service_lock: Any = None,
) -> Dict[str, Any]:
    """
    Procesa un mensaje del operador en la Sala de Mando Web:
    - Si pide ejecutar una orden directa, valida y ejecuta con Python determinista al 2.0%.
    - Para cualquier consulta, auditoría o conversación, libera el lock de MT5 y consulta
      a Antigravity CLI (`agy.exe`) real sin bloquear el bucle de 3s/12s.
    """
    clean_text = user_text.strip()
    if not clean_text:
        return {"success": False, "error": "Mensaje vacío."}

    append_chat_message(
        sender="Tú",
        role="Operador",
        avatar="👤",
        msg_type="user",
        text=clean_text,
    )

    lock_ctx = service_lock if service_lock is not None else nullcontext()
    t_upper = clean_text.upper()
    mentioned_sym = _detect_mentioned_symbol(t_upper)

    # 1. Detectar si el usuario pide EJECUTAR una orden directamente en MT5
    is_exec_request = any(
        k in t_upper
        for k in ("EJECUTA", "EJECUTAR", "METER ORDEN", "ABRE ", "ABRIR ", "DISPARA ", "LANZA ")
    )
    forced_dir = (
        "SELL"
        if any(k in t_upper for k in ("VENTA", "VENDE", "VENDER", "SELL"))
        else ("BUY" if any(k in t_upper for k in ("COMPRA", "COMPRE", "COMPRAR", "BUY")) else None)
    )

    if is_exec_request:
        with lock_ctx:
            if not connector.is_connected:
                return append_chat_message(
                    sender="Motor de Ejecución 2%",
                    role="Doble Cerradura Python",
                    avatar="🛡️",
                    msg_type="director",
                    text="MetaTrader 5 no está conectado. Conecta primero DEMO o REAL antes de enviar órdenes.",
                )
            target_sym = mentioned_sym or "XAUUSD"
            action_to_run = "SELL" if target_sym == "USOIL" else (forced_dir or "AUTO")
            # Verificar Escudo de Correlación USD antes de enviar orden por chat
            from src.agents.risk_guardian import RiskGuardian, usd_exposure_direction
            from src.core.ai_profiles import load_profile_config

            open_pos = connector.get_open_positions()
            check_dir = action_to_run if action_to_run in ("BUY", "SELL") else None
            if check_dir:
                usd_dir = usd_exposure_direction(RiskGuardian._clean_base_symbol(target_sym), check_dir)
                max_corr = int(load_profile_config().get("max_usd_correlated_positions", 2))
                if usd_dir:
                    same_dir = [
                        p.get("symbol", "")
                        for p in open_pos
                        if usd_exposure_direction(RiskGuardian._clean_base_symbol(p.get("symbol", "")), p.get("type", "")) == usd_dir
                    ]
                    if len(same_dir) >= max_corr:
                        return append_chat_message(
                            sender="Escudo de Correlación USD",
                            role="Veto Determinista (Máx. 2 USD)",
                            avatar="🛡️",
                            msg_type="director",
                            symbol=target_sym,
                            text=f"Orden bloqueada en {target_sym}: ya tienes {len(same_dir)}/{max_corr} posiciones abiertas en dirección {usd_dir} ({', '.join(same_dir)}).",
                        )

            trade_res = manual_trader.execute_order(
                symbol=target_sym,
                action=action_to_run,
                risk_pct=2.0,
                comment="Chat-Antigravity",
            )
        if trade_res.get("success"):
            reply_txt = (
                f"⚡ [ORDEN EJECUTADA EN MT5] Ticket #{trade_res['ticket']} en {trade_res['symbol']}:\n"
                f"• Operación: {trade_res['action']} | Volumen exacto 2.0%: {trade_res['volume']} lotes\n"
                f"• Entrada: {trade_res['entry_price']} | SL Estructural: {trade_res['sl']}\n"
                f"• Candado 1:2: {trade_res['target_1_to_2']} (asegura +1.2R en {trade_res.get('locked_sl_at_1_2')})\n"
                f"• Take Profit (1:3): {trade_res['tp']}\n"
                f"Posición registrada bajo vigilancia cada 3 segundos."
            )
            return append_chat_message(
                sender="Ejecución Protegida 2%",
                role="Doble Cerradura Python · MT5",
                avatar="⚡",
                msg_type="execution",
                symbol=trade_res["symbol"],
                text=reply_txt,
                plan=trade_res,
            )
        err = trade_res.get("error", "Error desconocido al ejecutar.")
        return append_chat_message(
            sender="Escudo de Riesgo 2%",
            role="Veto Determinista",
            avatar="⛔",
            msg_type="director",
            symbol=target_sym,
            text=f"Orden bloqueada en {target_sym}: {err}",
        )

    # 2. Leer estado vivo de MT5 bajo lock rápido y liberarlo inmediatamente antes de llamar a agy.exe
    entry_plan: Optional[Dict[str, Any]] = None
    with lock_ctx:
        if connector.is_connected and mentioned_sym:
            try:
                account = connector.get_account_summary()
                entry_plan = risk_calc.analyze_optimal_entry(
                    connector=connector,
                    symbol=mentioned_sym,
                    action=forced_dir,
                    account_balance=float(account.get("balance", 0.0) or 0.0),
                    risk_pct=2.0,
                    tp_ratio=3.0,
                )
            except Exception:
                entry_plan = None
        live_ctx = _load_compact_live_context(connector, mentioned_sym, entry_plan)

    plan_card = None
    if isinstance(entry_plan, dict) and entry_plan.get("success"):
        plan_card = {
            "symbol": entry_plan["symbol"],
            "action": entry_plan["action"],
            "entry_price": entry_plan["entry_price"],
            "sl": entry_plan["optimal_sl"],
            "target_1_to_2": entry_plan["target_1_to_2"],
            "locked_profit_sl_at_1_2": entry_plan["locked_profit_sl_at_1_2"],
            "tp": entry_plan["optimal_tp"],
            "lot": entry_plan["recommended_lot"],
            "score": entry_plan.get("entry_quality_score", 50),
        }

    # 3. Consultar a Antigravity CLI (`agy.exe`) REAL sin bloquear MT5
    bridge = get_agy_bridge()
    if bridge.is_available():
        cli_res = bridge.chat_as_director(
            user_text=clean_text,
            live_context=live_ctx,
            recent_history=load_chat_history(limit=8),
        )
        if cli_res.get("success") and cli_res.get("text"):
            model_lbl = cli_res.get("model_label", "Antigravity CLI")
            sec = cli_res.get("elapsed_sec", 0.0)
            toks = cli_res.get("tokens", 0)
            fb_tag = " · Fallback Gemini" if cli_res.get("used_fallback") else ""
            return append_chat_message(
                sender=f"Director Supremo · {model_lbl}",
                role=f"Antigravity CLI Real ({sec}s · {toks} tok{fb_tag})",
                avatar="👑",
                msg_type="director",
                symbol=mentioned_sym,
                text=cli_res["text"].strip(),
                plan=plan_card,
            )

    # 4. Respaldo honesto determinista únicamente si `agy.exe` falló o no está instalado
    if isinstance(entry_plan, dict) and entry_plan.get("success"):
        reply_txt = (
            f"[Modo Local Determinista — CLI no respondió]\n"
            f"• {entry_plan['symbol']} @ {entry_plan['entry_price']} | Dirección: {entry_plan.get('action_label', entry_plan['action'])} "
            f"(Score {entry_plan.get('entry_quality_score', 0)}/100)\n"
            f"• SL: {entry_plan['optimal_sl']} | Candado 1:2: {entry_plan['target_1_to_2']} | TP: {entry_plan['optimal_tp']} | Lote 2%: {entry_plan['recommended_lot']}"
        )
    else:
        reply_txt = (
            "[Modo Local Determinista] Antigravity CLI no pudo responder en este intento. "
            "Verifica la conexión o vuelve a enviar tu pregunta."
        )
    return append_chat_message(
        sender="Motor Cuantitativo Local",
        role="Respaldo Determinista Python",
        avatar="🛡️",
        msg_type="director",
        symbol=mentioned_sym,
        text=reply_txt,
        plan=plan_card,
    )
