"""
Aislamiento Total SOLO ORO (XAUUSD) para Nexus HFT Gold Turbo:
- Diario DuckDB propio (`data/hft_gold_journal.duckdb`) filtrado exclusivamente a XAUUSD + Magic 998899 / tag HFT-*.
- Sala de Mando y Chat propio (`data/hft_gold_chat.json`) sin mensajes heredados ni órdenes ajenas al Oro.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.agy_bridge import get_agy_bridge
from src.core.ai_profiles import load_bridge_status
from src.core.mt5_connector import MAGIC_NUMBER_HFT
from src.core.trade_journal import TradeJournal
from src.hft.microstructure_engine import is_gold_symbol

ROOT = Path(__file__).resolve().parents[2]
HFT_JOURNAL_DB_PATH = ROOT / "data" / "hft_gold_journal.duckdb"
HFT_LESSONS_PATH = ROOT / "data" / "hft_gold_lessons.md"
HFT_CHAT_FILE = ROOT / "data" / "hft_gold_chat.json"

NON_GOLD_MENTION_RE = re.compile(
    r"\b(BTCUSD|BTC|ETHUSD|ETH|SOLUSD|XRPUSD|USOIL|XTIUSD|USOUSD|WTI|UKOIL|BRENT|"
    r"NAS100|USTEC|US100|NDX100|US30|SPX500|US500|EURUSD|GBPUSD|USDJPY|AUDUSD|NZDUSD|USDCAD|USDCHF|"
    r"EURJPY|GBPJPY|EURGBP|PETROLEO|PETRÓLEO|BITCOIN|NASDAQ)\b",
    re.IGNORECASE,
)

HFT_GOLD_ONLY_CHAT_MSG = (
    "🥇 Sala de Mando Exclusiva ORO (XAUUSD): Este bot de alta frecuencia solo analiza y ejecuta Oro (XAUUSD). "
    "No opera ningún otro activo."
)

DEFAULT_HFT_WELCOME = [
    {
        "id": "hft-gold-welcome-1",
        "timestamp": datetime.now().strftime("%H:%M:%S"),
        "sender": "Nexus HFT Gold",
        "role": "Sala de Mando Exclusiva Oro (XAUUSD)",
        "avatar": "🥇",
        "type": "director",
        "symbol": "XAUUSD",
        "text": (
            "Sala HFT aislada 100% para el Oro (XAUUSD · Magic #998899). "
            "Vigila cinta tick-by-tick cada 200ms y microestructura cada 800ms con Doble Cerradura <= 2.0%."
        ),
    }
]


class HFTGoldJournal(TradeJournal):
    """Diario DuckDB aislado exclusivamente para operaciones HFT de Oro (XAUUSD)."""

    def __init__(
        self,
        db_path: Path = HFT_JOURNAL_DB_PATH,
        lessons_path: Path = HFT_LESSONS_PATH,
    ):
        super().__init__(db_path=db_path, lessons_path=lessons_path)

    def sync_mt5_history(self, connector: Any, days: int = 14) -> List[Dict[str, Any]]:
        import MetaTrader5 as mt5

        if not connector or not getattr(connector, "is_connected", False):
            return []

        acct = connector.get_account_summary() or {}
        login = int(acct.get("login", 0) or 0)
        mode_clean = str(acct.get("mode") or getattr(connector, "active_mode", "DEMO") or "DEMO").upper()
        ccy_clean = str(acct.get("currency") or ("USC" if mode_clean == "REAL" else "USD")).upper()
        if ccy_clean == "USC":
            mode_clean = "REAL"

        deals = mt5.history_deals_get(datetime.now() - timedelta(days=days), datetime.now() + timedelta(hours=2)) or []

        by_pos: Dict[int, List[Any]] = {}
        hft_gold_pids = set()
        for d in deals:
            pid = int(getattr(d, "position_id", 0) or 0)
            if pid <= 0:
                continue
            by_pos.setdefault(pid, []).append(d)
            d_sym = str(getattr(d, "symbol", "") or "")
            d_magic = int(getattr(d, "magic", 0) or 0)
            d_cmt = str(getattr(d, "comment", "") or "")
            if is_gold_symbol(d_sym) and (d_magic == MAGIC_NUMBER_HFT or d_cmt.startswith("HFT-")):
                hft_gold_pids.add(pid)

        newly_closed: List[Dict[str, Any]] = []
        now = datetime.now()
        db_changed = False
        be_threshold = 25.0 if ccy_clean == "USC" else 5.0

        with self._connect() as con:
            existing_rows = {
                row[0]: (row[1], row[2])
                for row in con.execute("SELECT position_id, outcome, profit FROM trade_episodes").fetchall()
            }

            for pid in sorted(hft_gold_pids):
                p_deals = sorted(by_pos.get(pid, []), key=lambda x: x.time)
                in_deals = [d for d in p_deals if d.entry == 0]
                out_deals = [d for d in p_deals if d.entry != 0]
                if not in_deals:
                    continue

                d_in = in_deals[0]
                sym = str(d_in.symbol)
                if not is_gold_symbol(sym):
                    continue
                action = "BUY" if d_in.type == 0 else "SELL"
                vol = float(d_in.volume)
                entry_p = float(d_in.price)
                open_dt = datetime.fromtimestamp(d_in.time)
                tag = str(d_in.comment or "HFT-Gold")

                if out_deals:
                    d_out = out_deals[-1]
                    exit_p = float(d_out.price)
                    close_dt = datetime.fromtimestamp(d_out.time)
                    total_profit = round(sum(float(d.profit) + float(d.swap) + float(d.commission) for d in out_deals), 2)
                    out_cmt = str(d_out.comment or "").lower()
                    if total_profit > be_threshold:
                        outcome = "WIN_TP" if "tp" in out_cmt else "WIN_LOCK"
                    elif total_profit < -be_threshold:
                        outcome = "LOSS_SL"
                    else:
                        outcome = "BREAKEVEN"
                else:
                    exit_p = None
                    close_dt = None
                    total_profit = 0.0
                    outcome = "OPEN"

                prev_info = existing_rows.get(pid)
                prev_outcome = prev_info[0] if prev_info else None
                prev_profit = prev_info[1] if prev_info else None
                if prev_info is not None and prev_outcome == outcome and (prev_profit or 0.0) == total_profit:
                    continue

                db_changed = True
                auto_note = self._build_auto_postmortem(sym, action, outcome, total_profit, tag, ccy_clean)
                con.execute("""
                    INSERT INTO trade_episodes (
                        position_id, account_login, account_mode, currency, symbol, action, volume, entry_price,
                        exit_price, profit, outcome, regime, session, executor_tag,
                        open_time, close_time, entry_context_json, post_mortem_note, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'HFT_GOLD', ?, ?, ?, ?, '{}', ?, ?)
                    ON CONFLICT (position_id) DO UPDATE SET
                        account_login = excluded.account_login,
                        account_mode = excluded.account_mode,
                        currency = excluded.currency,
                        exit_price = excluded.exit_price,
                        profit = excluded.profit,
                        outcome = excluded.outcome,
                        close_time = excluded.close_time,
                        post_mortem_note = CASE
                            WHEN trade_episodes.outcome = 'OPEN' AND excluded.outcome != 'OPEN' THEN excluded.post_mortem_note
                            ELSE COALESCE(trade_episodes.post_mortem_note, excluded.post_mortem_note)
                        END,
                        updated_at = excluded.updated_at
                """, [
                    pid, login, mode_clean, ccy_clean, sym, action, vol, entry_p, exit_p, total_profit,
                    outcome, self._hour_to_session(open_dt.hour), tag, open_dt, close_dt, auto_note, now,
                ])

                if outcome != "OPEN" and prev_outcome in (None, "OPEN"):
                    newly_closed.append({
                        "position_id": pid,
                        "account_login": login,
                        "account_mode": mode_clean,
                        "currency": ccy_clean,
                        "symbol": sym,
                        "action": action,
                        "profit": total_profit,
                        "outcome": outcome,
                        "note": auto_note,
                    })

        if db_changed or not self.lessons_path.exists():
            try:
                self.refresh_learned_lessons_markdown()
            except Exception:
                pass
        return newly_closed


def load_hft_chat_history(limit: int = 40, chat_file: Path = HFT_CHAT_FILE) -> List[Dict[str, Any]]:
    try:
        if chat_file.exists():
            data = json.loads(chat_file.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data[-limit:]
    except Exception:
        pass
    return list(DEFAULT_HFT_WELCOME)


def _save_hft_chat_history(messages: List[Dict[str, Any]], chat_file: Path = HFT_CHAT_FILE) -> None:
    try:
        chat_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = chat_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(messages[-80:], indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, chat_file)
    except Exception:
        pass


def append_hft_chat_message(
    *,
    sender: str,
    role: str,
    avatar: str,
    text: str,
    msg_type: str = "agent",
    symbol: str = "XAUUSD",
    plan: Optional[Dict[str, Any]] = None,
    chat_file: Path = HFT_CHAT_FILE,
) -> Dict[str, Any]:
    history = load_hft_chat_history(limit=80, chat_file=chat_file)
    if history and history[-1].get("text") == text and history[-1].get("sender") == sender:
        return history[-1]
    msg = {
        "id": f"hft-msg-{int(datetime.now().timestamp() * 1000)}",
        "timestamp": datetime.now().strftime("%H:%M:%S"),
        "sender": sender,
        "role": role,
        "avatar": avatar,
        "type": msg_type,
        "symbol": symbol,
        "text": text,
    }
    if plan:
        msg["plan"] = plan
    history.append(msg)
    _save_hft_chat_history(history, chat_file=chat_file)
    return msg


def handle_hft_gold_chat(engine: Any, user_text: str, chat_file: Path = HFT_CHAT_FILE) -> str:
    clean = (user_text or "").strip()
    if not clean:
        return "Escribe una consulta sobre Oro (XAUUSD)."

    append_hft_chat_message(
        sender="Operador",
        role="Mesa HFT Oro",
        avatar="👤",
        msg_type="user",
        symbol="XAUUSD",
        text=clean,
        chat_file=chat_file,
    )

    if NON_GOLD_MENTION_RE.search(clean):
        append_hft_chat_message(
            sender="Guardián HFT Oro",
            role="Exclusividad XAUUSD",
            avatar="🥇",
            msg_type="director",
            symbol="XAUUSD",
            text=HFT_GOLD_ONLY_CHAT_MSG,
            chat_file=chat_file,
        )
        return HFT_GOLD_ONLY_CHAT_MSG

    asset = (engine.last_assets[0] if getattr(engine, "last_assets", None) else None) or {}
    flow = asset.get("tick_flow", {})
    micro = asset.get("microstructure", {})
    comm = asset.get("committee", {})

    summary = (
        f"🥇 XAUUSD en vivo: {asset.get('current_price', '—')} (spread {asset.get('spread_pips', '—')} pips) | "
        f"Cinta: {flow.get('ticks_per_sec', 0)}/s, Tick Delta {flow.get('tick_delta_pct', 0):+.1f}% ({flow.get('absorption_state', 'NEUTRAL')}) | "
        f"Precio A ({asset.get('price_a', '—')}) -> Precio B ({asset.get('price_b', '—')}, {asset.get('magnet_label', '—')}) | "
        f"Rango 6h: {micro.get('range_pos_pct', '—')}% | Veredicto: {comm.get('verdict', 'HOLD')} ({comm.get('hft_score', 0)}/100)."
    )

    try:
        bridge = get_agy_bridge()
        if load_bridge_status().get("enabled") and bridge.is_available():
            ctx = {
                "symbol": "XAUUSD",
                "price": asset.get("current_price"),
                "tick_flow": flow,
                "microstructure": {
                    "vwap_m1": micro.get("vwap_m1"),
                    "micro_poc": micro.get("micro_poc"),
                    "pdh": micro.get("pdh"),
                    "pdl": micro.get("pdl"),
                    "range_pos_pct": micro.get("range_pos_pct"),
                    "price_a": asset.get("price_a"),
                    "price_b": asset.get("price_b"),
                },
                "committee_summary": comm.get("executive_summary"),
            }
            res = bridge.chat_as_director(clean, ctx)
            if res.get("success") and res.get("reply"):
                reply = res["reply"]
                append_hft_chat_message(
                    sender=f"Director Oro · {res.get('model_label', 'CLI')}",
                    role="Respuesta HFT Exclusiva XAUUSD",
                    avatar="👑",
                    msg_type="director",
                    symbol="XAUUSD",
                    text=reply,
                    chat_file=chat_file,
                )
                return reply
    except Exception:
        pass

    append_hft_chat_message(
        sender="Director HFT Oro",
        role="Lectura en Tiempo Real (XAUUSD)",
        avatar="🥇",
        msg_type="director",
        symbol="XAUUSD",
        text=summary,
        chat_file=chat_file,
    )
    return summary
