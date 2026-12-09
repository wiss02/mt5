"""
Diario Cuantitativo de Aprendizaje Continuo (DuckDB + Memoria Episódica Multi-Perfil DEMO/REAL).
Registra cada operación real de Nexus (Magic #998877 y etiquetas Director/CLI/SmartEntry),
mantiene contabilidad, ganancias, Win Rate y calendario 100% separados por perfil de cuenta
(DEMO en USD vs REAL en USC Centavo), y regenera el manual evolutivo
`.agents/skills/trade-memory-coach/references/learned_lessons.md`.
"""

from __future__ import annotations

import calendar
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import duckdb

MONTH_NAMES_ES = [
    "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
]

NEXUS_COMMENT_TAGS = ("Director", "SmartEntry", "Chat-Antigravity", "CLI-")

ROOT = Path(__file__).resolve().parents[2]
JOURNAL_DB_PATH = ROOT / "data" / "trade_journal.duckdb"
LEARNED_LESSONS_PATH = ROOT / ".agents" / "skills" / "trade-memory-coach" / "references" / "learned_lessons.md"


class TradeJournal:
    def __init__(self, db_path: Path = JOURNAL_DB_PATH, lessons_path: Path = LEARNED_LESSONS_PATH):
        self.db_path = Path(db_path)
        self.lessons_path = Path(lessons_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._init_schema()
        except duckdb.IOException:
            if not self.db_path.exists():
                raise

    def _connect(self):
        return duckdb.connect(str(self.db_path))

    def _init_schema(self) -> None:
        with self._connect() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS trade_episodes (
                    position_id BIGINT PRIMARY KEY,
                    account_login BIGINT,
                    account_mode VARCHAR DEFAULT 'DEMO',
                    currency VARCHAR DEFAULT 'USD',
                    symbol VARCHAR,
                    action VARCHAR,
                    volume DOUBLE,
                    entry_price DOUBLE,
                    exit_price DOUBLE,
                    profit DOUBLE,
                    outcome VARCHAR,
                    regime VARCHAR,
                    session VARCHAR,
                    executor_tag VARCHAR,
                    open_time TIMESTAMP,
                    close_time TIMESTAMP,
                    entry_context_json VARCHAR,
                    post_mortem_note VARCHAR,
                    updated_at TIMESTAMP
                )
            """)
            # Migración segura sin pérdida para bases DuckDB previas
            con.execute("ALTER TABLE trade_episodes ADD COLUMN IF NOT EXISTS account_mode VARCHAR DEFAULT 'DEMO'")
            con.execute("ALTER TABLE trade_episodes ADD COLUMN IF NOT EXISTS currency VARCHAR DEFAULT 'USD'")
            con.execute("""
                UPDATE trade_episodes
                SET account_mode = COALESCE(account_mode, 'DEMO'),
                    currency = COALESCE(currency, 'USD')
                WHERE account_mode IS NULL OR currency IS NULL
            """)

            con.execute("""
                CREATE TABLE IF NOT EXISTS learned_rules (
                    rule_id VARCHAR PRIMARY KEY,
                    symbol VARCHAR,
                    regime VARCHAR,
                    severity VARCHAR,
                    lesson_text VARCHAR,
                    source_trades INTEGER,
                    account_mode VARCHAR DEFAULT 'GLOBAL',
                    created_at TIMESTAMP
                )
            """)
            con.execute("ALTER TABLE learned_rules ADD COLUMN IF NOT EXISTS account_mode VARCHAR DEFAULT 'GLOBAL'")

    def record_entry_snapshot(
        self,
        position_id: int,
        account_login: int,
        symbol: str,
        action: str,
        volume: float,
        entry_price: float,
        executor_tag: str = "Nexus",
        regime: str = "DESCONOCIDO",
        session: str = "DESCONOCIDA",
        context: Optional[Dict[str, Any]] = None,
        account_mode: str = "DEMO",
        currency: str = "USD",
    ) -> None:
        now = datetime.now()
        ctx_json = json.dumps(context or {}, ensure_ascii=False)
        mode_clean = (account_mode or "DEMO").upper()
        ccy_clean = (currency or ("USC" if mode_clean == "REAL" else "USD")).upper()
        with self._connect() as con:
            con.execute("""
                INSERT INTO trade_episodes (
                    position_id, account_login, account_mode, currency, symbol, action, volume, entry_price,
                    exit_price, profit, outcome, regime, session, executor_tag,
                    open_time, close_time, entry_context_json, post_mortem_note, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 0.0, 'OPEN', ?, ?, ?, ?, NULL, ?, NULL, ?)
                ON CONFLICT (position_id) DO UPDATE SET
                    account_login = COALESCE(excluded.account_login, trade_episodes.account_login),
                    account_mode = COALESCE(excluded.account_mode, trade_episodes.account_mode),
                    currency = COALESCE(excluded.currency, trade_episodes.currency),
                    regime = COALESCE(excluded.regime, trade_episodes.regime),
                    entry_context_json = excluded.entry_context_json,
                    updated_at = excluded.updated_at
            """, [
                position_id, account_login, mode_clean, ccy_clean, symbol, action,
                volume, entry_price, regime, session, executor_tag, now, ctx_json, now,
            ])

    def sync_mt5_history(self, connector: Any, days: int = 14) -> List[Dict[str, Any]]:
        """
        Sincroniza el historial real de MetaTrader 5 (Magic #998877 o etiquetas Nexus) hacia DuckDB,
        etiquetando cada operación con su perfil exacto (DEMO/USD o REAL/USC).
        Devuelve las operaciones recién cerradas que requieren post-mortem de QuantCoach.
        """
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
        nexus_pids = set()
        for d in deals:
            pid = int(getattr(d, "position_id", 0) or 0)
            if pid <= 0:
                continue
            by_pos.setdefault(pid, []).append(d)
            cmt = str(getattr(d, "comment", "") or "")
            if int(getattr(d, "magic", 0) or 0) == 998877 or any(k in cmt for k in NEXUS_COMMENT_TAGS):
                nexus_pids.add(pid)

        newly_closed: List[Dict[str, Any]] = []
        now = datetime.now()
        db_changed = False

        # Umbral de breakeven adaptado a moneda (en USC centavos 50 USC = $0.50 USD)
        be_threshold = 25.0 if ccy_clean == "USC" else 5.0

        with self._connect() as con:
            existing_rows = {
                row[0]: (row[1], row[2])
                for row in con.execute("SELECT position_id, outcome, profit FROM trade_episodes").fetchall()
            }

            for pid in sorted(nexus_pids):
                p_deals = sorted(by_pos.get(pid, []), key=lambda x: x.time)
                in_deals = [d for d in p_deals if d.entry == 0]
                out_deals = [d for d in p_deals if d.entry != 0]
                if not in_deals:
                    continue

                d_in = in_deals[0]
                sym = str(d_in.symbol)
                action = "BUY" if d_in.type == 0 else "SELL"
                vol = float(d_in.volume)
                entry_p = float(d_in.price)
                open_dt = datetime.fromtimestamp(d_in.time)
                tag = str(d_in.comment or "Nexus")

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
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'AUTO_MT5', ?, ?, ?, ?, '{}', ?, ?)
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
                    outcome, self._hour_to_session(open_dt.hour), tag, open_dt, close_dt, auto_note, now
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
            self.refresh_learned_lessons_markdown()
        return newly_closed

    @staticmethod
    def _hour_to_session(hour_local: int) -> str:
        if 3 <= hour_local < 8:
            return "LONDRES"
        if 8 <= hour_local < 13:
            return "LONDRES_NY"
        if 13 <= hour_local < 17:
            return "NUEVA_YORK_PM"
        return "ASIA"

    @staticmethod
    def _build_auto_postmortem(symbol: str, action: str, outcome: str, profit: float, tag: str, currency: str = "USD") -> str:
        if outcome.startswith("WIN"):
            return f"Patrón ganador verificado en {symbol} ({action}, {tag}): alcanzó objetivo con {profit:+.2f} {currency}. Priorizar misma alineación EMA/ATR."
        if outcome == "LOSS_SL":
            return f"Stop 2% activado en {symbol} ({action}, {tag}, {profit:+.2f} {currency}): revisar si hubo correlación USD simultánea o entrada contra EMA50 H1."
        return f"Operación en seguimiento/BE en {symbol} ({action})."

    def save_coach_lesson(
        self,
        rule_id: str,
        symbol: str,
        regime: str,
        severity: str,
        lesson_text: str,
        source_trades: int = 1,
        account_mode: str = "GLOBAL",
    ) -> None:
        with self._connect() as con:
            con.execute("""
                INSERT INTO learned_rules (rule_id, symbol, regime, severity, lesson_text, source_trades, account_mode, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (rule_id) DO UPDATE SET
                    lesson_text = excluded.lesson_text,
                    severity = excluded.severity,
                    source_trades = excluded.source_trades,
                    account_mode = excluded.account_mode,
                    created_at = excluded.created_at
            """, [rule_id, symbol.upper(), regime, severity.upper(), lesson_text, source_trades, (account_mode or "GLOBAL").upper(), datetime.now()])
        self.refresh_learned_lessons_markdown()

    def get_summary(
        self,
        symbol: Optional[str] = None,
        account_login: Optional[int] = None,
        account_mode: Optional[str] = None,
        currency: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Devuelve el resumen cuantitativo estrictamente aislado por perfil de cuenta
        (DEMO USD vs REAL USC) para nunca mezclar ganancias de cuentas distintas,
        además de incluir `profiles_overview` con el desglose separado de cada perfil.
        """
        clean_mode = str(account_mode).upper() if account_mode else None
        clean_login = int(account_login) if account_login else None
        clean_ccy = str(currency).upper() if currency else None

        with self._connect() as con:
            # Resumen global separado por perfil de cuenta (DEMO vs REAL)
            profile_rows = con.execute("""
                SELECT COALESCE(account_mode, 'DEMO') as mode,
                       COALESCE(currency, 'USD') as ccy,
                       MAX(account_login) as login,
                       COUNT(*) as total,
                       SUM(CASE WHEN outcome LIKE 'WIN%' THEN 1 ELSE 0 END) as wins,
                       SUM(CASE WHEN outcome = 'LOSS_SL' THEN 1 ELSE 0 END) as losses,
                       ROUND(SUM(profit), 2) as net_profit
                FROM trade_episodes
                WHERE outcome != 'OPEN'
                GROUP BY COALESCE(account_mode, 'DEMO'), COALESCE(currency, 'USD')
                ORDER BY mode ASC
            """).fetchall()

            # Si no se especificó login ni modo, usar el perfil DEMO por defecto (o el primero con datos) para jamás mezclar monedas
            if not clean_login and not clean_mode:
                if profile_rows:
                    clean_mode = str(profile_rows[0][0])
                    clean_ccy = clean_ccy or str(profile_rows[0][1])
                else:
                    clean_mode = "DEMO"
                    clean_ccy = clean_ccy or "USD"

            where_clauses = ["outcome != 'OPEN'"]
            params: List[Any] = []
            if clean_login:
                where_clauses.append("account_login = ?")
                params.append(clean_login)
            elif clean_mode:
                where_clauses.append("COALESCE(account_mode, 'DEMO') = ?")
                params.append(clean_mode)

            where_sql = " AND ".join(where_clauses)

            closed = con.execute(f"""
                SELECT position_id, symbol, action, volume, entry_price, exit_price, profit,
                       outcome, session, executor_tag, post_mortem_note, open_time, close_time,
                       COALESCE(account_mode, 'DEMO'), COALESCE(currency, 'USD'), account_login
                FROM trade_episodes
                WHERE {where_sql}
                ORDER BY COALESCE(close_time, open_time) DESC
            """, params).fetchall()

            by_sym_rows = con.execute(f"""
                SELECT symbol,
                       COUNT(*) as total,
                       SUM(CASE WHEN outcome LIKE 'WIN%' THEN 1 ELSE 0 END) as wins,
                       SUM(CASE WHEN outcome = 'LOSS_SL' THEN 1 ELSE 0 END) as losses,
                       ROUND(SUM(profit), 2) as net_profit
                FROM trade_episodes
                WHERE {where_sql}
                GROUP BY symbol
                ORDER BY net_profit DESC
            """, params).fetchall()

            custom_lessons = con.execute("""
                SELECT rule_id, symbol, regime, severity, lesson_text, source_trades, COALESCE(account_mode, 'GLOBAL')
                FROM learned_rules
                ORDER BY created_at DESC
                LIMIT 15
            """).fetchall()

        resolved_mode = clean_mode or (str(closed[0][13]) if closed else "DEMO")
        resolved_ccy = clean_ccy or (str(closed[0][14]) if closed else ("USC" if resolved_mode == "REAL" else "USD"))
        resolved_login = clean_login or (int(closed[0][15]) if (closed and closed[0][15]) else None)

        total_closed = len(closed)
        wins = sum(1 for r in closed if str(r[7]).startswith("WIN"))
        losses = sum(1 for r in closed if r[7] == "LOSS_SL")
        net_profit = round(sum(float(r[6] or 0.0) for r in closed), 2)
        win_rate = round((wins / total_closed * 100.0), 1) if total_closed > 0 else 0.0

        by_symbol = [
            {
                "symbol": r[0],
                "total": int(r[1]),
                "wins": int(r[2]),
                "losses": int(r[3]),
                "win_rate_pct": round(int(r[2]) / int(r[1]) * 100.0, 1) if r[1] else 0.0,
                "net_profit": float(r[4] or 0.0),
                "currency": resolved_ccy,
            }
            for r in by_sym_rows
        ]

        recent_trades = [
            {
                "position_id": int(r[0]),
                "symbol": r[1],
                "action": r[2],
                "volume": float(r[3] or 0.0),
                "entry_price": float(r[4] or 0.0),
                "exit_price": float(r[5] or 0.0) if r[5] is not None else None,
                "profit": float(r[6] or 0.0),
                "outcome": r[7],
                "session": r[8],
                "executor_tag": r[9],
                "note": r[10],
                "account_mode": r[13],
                "currency": r[14],
            }
            for r in closed[:12]
        ]

        profiles_overview = [
            {
                "account_mode": str(pr[0]),
                "currency": str(pr[1]),
                "account_login": int(pr[2]) if pr[2] else None,
                "total_closed": int(pr[3]),
                "wins": int(pr[4]),
                "losses": int(pr[5]),
                "win_rate_pct": round(int(pr[4]) / int(pr[3]) * 100.0, 1) if pr[3] else 0.0,
                "net_closed_profit": float(pr[6] or 0.0),
            }
            for pr in profile_rows
        ]

        sym_focus = None
        if symbol:
            s_up = symbol.upper()
            sym_focus = next((x for x in by_symbol if x["symbol"].upper().startswith(s_up[:5])), None)

        coach_lessons_list = [
            {
                "rule_id": r[0],
                "symbol": r[1],
                "regime": r[2],
                "severity": r[3],
                "text": r[4],
                "lesson_text": r[4],
                "trades": int(r[5]),
                "account_mode": r[6],
            }
            for r in custom_lessons
        ]

        return {
            "account_mode": resolved_mode,
            "account_login": resolved_login,
            "currency": resolved_ccy,
            "total_closed": total_closed,
            "wins": wins,
            "losses": losses,
            "win_rate_pct": win_rate,
            "net_closed_profit": net_profit,
            "stats": {
                "account_mode": resolved_mode,
                "currency": resolved_ccy,
                "total_closed": total_closed,
                "wins": wins,
                "losses": losses,
                "win_rate_pct": win_rate,
                "net_closed_profit": net_profit,
            },
            "profiles_overview": profiles_overview,
            "by_symbol": by_symbol,
            "symbol_focus": sym_focus,
            "recent_trades": recent_trades,
            "coach_lessons": coach_lessons_list,
            "lessons": coach_lessons_list,
        }

    def refresh_learned_lessons_markdown(self) -> None:
        """Regenera el archivo vivo de lecciones separando explícitamente los perfiles DEMO (USD) y REAL (USC)."""
        demo_sum = self.get_summary(account_mode="DEMO", currency="USD")
        real_sum = self.get_summary(account_mode="REAL", currency="USC")
        lessons = demo_sum["coach_lessons"]

        lines = [
            "# Memoria Viva de Operaciones y Lecciones Aprendidas (Auto-Actualizado)",
            "",
            f"- **Última actualización:** `{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`",
            f"- **Perfil DEMO (`USD`):** `{demo_sum['total_closed']}` cerradas (`{demo_sum['wins']}G / {demo_sum['losses']}P`, Acierto `{demo_sum['win_rate_pct']}%`, Neto: **`{demo_sum['net_closed_profit']:+.2f} USD`**)",
            f"- **Perfil REAL (`USC` Centavo):** `{real_sum['total_closed']}` cerradas (`{real_sum['wins']}G / {real_sum['losses']}P`, Acierto `{real_sum['win_rate_pct']}%`, Neto: **`{real_sum['net_closed_profit']:+.2f} USC`**)",
            "",
            "## Rendimiento Histórico por Activo (Perfil DEMO · USD)",
            "",
            "| Activo | Trades | Ganadas | Perdidas | Win Rate | Beneficio Neto |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
        if demo_sum["by_symbol"]:
            for row in demo_sum["by_symbol"]:
                lines.append(
                    f"| `{row['symbol']}` | {row['total']} | {row['wins']} | {row['losses']} | {row['win_rate_pct']}% | `{row['net_profit']:+.2f} {demo_sum['currency']}` |"
                )
        else:
            lines.append("| *(Sin cierres aún)* | 0 | 0 | 0 | 0.0% | `0.00 USD` |")

        if real_sum["by_symbol"]:
            lines.extend([
                "",
                "## Rendimiento Histórico por Activo (Perfil REAL · USC)",
                "",
                "| Activo | Trades | Ganadas | Perdidas | Win Rate | Beneficio Neto |",
                "| :--- | :---: | :---: | :---: | :---: | :---: |",
            ])
            for row in real_sum["by_symbol"]:
                lines.append(
                    f"| `{row['symbol']}` | {row['total']} | {row['wins']} | {row['losses']} | {row['win_rate_pct']}% | `{row['net_profit']:+.2f} {real_sum['currency']}` |"
                )

        lines.extend(["", "## Lecciones Activas del Entrenador (`QuantCoach`)", ""])
        if lessons:
            for l in lessons:
                lines.append(f"- **[{l['severity']} · {l['symbol']} · {l['regime']}]** {l['text']}")
        else:
            lines.append("- **Patrón Ganador Verificado:** Las entradas con alineación limpia en `USTEC`, `BTCUSD` y `XAUUSD` compensan ampliamente stops estrictos del `2.0%`.")
            lines.append("- **Lección de Correlación USD:** Máximo 2 posiciones simultáneas en la misma dirección del dólar.")
            lines.append("- **Lección en `USOIL` (Solo Venta):** No vender prematuramente cuando H1 sigue firme sobre `EMA 50`; exigir rechazo de techo (*Upthrust*) y quiebre bajo `EMA 21`.")

        self.lessons_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.lessons_path.with_suffix(".md.tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, self.lessons_path)

    def _collect_all_mt5_month_trades(self, connector: Any, year: int, month: int) -> List[Dict[str, Any]]:
        """Lee todas las operaciones cerradas de la cuenta MT5 conectada dentro del mes solicitado."""
        import MetaTrader5 as mt5

        if not connector or not getattr(connector, "is_connected", False):
            return []
        first_day = datetime(year, month, 1)
        last_dom = calendar.monthrange(year, month)[1]
        end_dt = datetime(year, month, last_dom, 23, 59, 59) + timedelta(hours=4)
        deals = mt5.history_deals_get(first_day - timedelta(days=7), end_dt) or []

        by_pos: Dict[int, List[Any]] = {}
        for d in deals:
            pid = int(getattr(d, "position_id", 0) or 0)
            if pid > 0 and getattr(d, "symbol", ""):
                by_pos.setdefault(pid, []).append(d)

        items: List[Dict[str, Any]] = []
        for pid, p_deals in by_pos.items():
            p_deals.sort(key=lambda x: x.time)
            in_deals = [d for d in p_deals if d.entry == 0]
            out_deals = [d for d in p_deals if d.entry != 0]
            if not in_deals or not out_deals:
                continue
            d_in = in_deals[0]
            d_out = out_deals[-1]
            close_dt = datetime.fromtimestamp(d_out.time)
            if close_dt.year != year or close_dt.month != month:
                continue
            profit = round(sum(float(d.profit) + float(d.swap) + float(d.commission) for d in out_deals), 2)
            out_cmt = str(d_out.comment or "").lower()
            outcome = ("WIN_TP" if "tp" in out_cmt else "WIN_LOCK") if profit > 0.01 else ("LOSS_SL" if profit < -0.01 else "BREAKEVEN")
            items.append({
                "position_id": pid,
                "symbol": str(d_in.symbol),
                "action": "BUY" if d_in.type == 0 else "SELL",
                "volume": float(d_in.volume),
                "entry_price": float(d_in.price),
                "exit_price": float(d_out.price),
                "profit": profit,
                "outcome": outcome,
                "executor_tag": str(d_in.comment or ("Nexus" if int(getattr(d_in, "magic", 0) or 0) == 998877 else "Cuenta MT5")),
                "open_time": datetime.fromtimestamp(d_in.time).strftime("%Y-%m-%d %H:%M:%S"),
                "close_time": close_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "close_date": close_dt.strftime("%Y-%m-%d"),
                "note": str(d_out.comment or ""),
            })
        items.sort(key=lambda x: x["close_time"], reverse=True)
        return items

    def get_calendar_data(
        self,
        year: Optional[int] = None,
        month: Optional[int] = None,
        scope: str = "nexus",
        connector: Any = None,
        account_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Construye el Calendario Mensual de Rentabilidad Diaria (% y USD/USC) estrictamente
        aislado por la cuenta activa (DEMO USD vs REAL USC).
        """
        now = datetime.now()
        y = int(year or now.year)
        m = max(1, min(12, int(month or now.month)))
        clean_scope = "all" if str(scope).lower() == "all" else "nexus"

        balance = 0.0
        currency = "USD"
        active_login: Optional[int] = None
        active_mode = str(account_mode or "DEMO").upper()
        floating_profit = 0.0
        open_positions: List[Dict[str, Any]] = []

        if connector and getattr(connector, "is_connected", False):
            try:
                self.sync_mt5_history(connector, days=45)
                acct = connector.get_account_summary() or {}
                balance = float(acct.get("balance", 0.0) or 0.0)
                currency = str(acct.get("currency", "USD") or "USD")
                active_login = int(acct.get("login", 0) or 0) or None
                active_mode = str(acct.get("mode") or getattr(connector, "active_mode", active_mode) or "DEMO").upper()
                floating_profit = float(acct.get("floating_profit", 0.0) or 0.0)
                open_positions = connector.get_open_positions() or []
            except Exception:
                pass
        elif active_mode == "REAL":
            currency = "USC"

        # Obtener trades cerrados del perfil de cuenta activo únicamente
        if clean_scope == "all" and connector and getattr(connector, "is_connected", False):
            month_trades = self._collect_all_mt5_month_trades(connector, y, m)
        else:
            with self._connect() as con:
                if active_login:
                    rows = con.execute("""
                        SELECT position_id, symbol, action, volume, entry_price, exit_price,
                               profit, outcome, executor_tag, open_time, close_time, post_mortem_note
                        FROM trade_episodes
                        WHERE outcome != 'OPEN'
                          AND account_login = ?
                          AND EXTRACT(YEAR FROM COALESCE(close_time, open_time)) = ?
                          AND EXTRACT(MONTH FROM COALESCE(close_time, open_time)) = ?
                        ORDER BY COALESCE(close_time, open_time) DESC
                    """, [active_login, y, m]).fetchall()
                else:
                    rows = con.execute("""
                        SELECT position_id, symbol, action, volume, entry_price, exit_price,
                               profit, outcome, executor_tag, open_time, close_time, post_mortem_note
                        FROM trade_episodes
                        WHERE outcome != 'OPEN'
                          AND COALESCE(account_mode, 'DEMO') = ?
                          AND EXTRACT(YEAR FROM COALESCE(close_time, open_time)) = ?
                          AND EXTRACT(MONTH FROM COALESCE(close_time, open_time)) = ?
                        ORDER BY COALESCE(close_time, open_time) DESC
                    """, [active_mode, y, m]).fetchall()

            month_trades = []
            for r in rows:
                c_dt = r[10] or r[9]
                o_dt = r[9] or r[10]
                c_str = c_dt.strftime("%Y-%m-%d %H:%M:%S") if hasattr(c_dt, "strftime") else str(c_dt or "")
                o_str = o_dt.strftime("%Y-%m-%d %H:%M:%S") if hasattr(o_dt, "strftime") else str(o_dt or "")
                month_trades.append({
                    "position_id": int(r[0]),
                    "symbol": str(r[1]),
                    "action": str(r[2]),
                    "volume": float(r[3] or 0.0),
                    "entry_price": float(r[4] or 0.0),
                    "exit_price": float(r[5] or 0.0) if r[5] is not None else None,
                    "profit": round(float(r[6] or 0.0), 2),
                    "outcome": str(r[7] or ""),
                    "executor_tag": str(r[8] or "Nexus"),
                    "open_time": o_str,
                    "close_time": c_str,
                    "close_date": c_str[:10],
                    "note": str(r[11] or ""),
                })

        trades_by_day: Dict[str, List[Dict[str, Any]]] = {}
        for tr in month_trades:
            dkey = tr["close_date"]
            if dkey:
                trades_by_day.setdefault(dkey, []).append(tr)

        today_iso = now.strftime("%Y-%m-%d")
        day_start_balance: Dict[str, float] = {}
        running_bal = balance if balance > 0 else 5000.0
        sorted_dates_desc = sorted(trades_by_day.keys(), reverse=True)
        for dkey in sorted_dates_desc:
            day_sum = sum(t["profit"] for t in trades_by_day[dkey])
            start_b = max(1.0, running_bal - day_sum)
            day_start_balance[dkey] = start_b
            running_bal = start_b
        month_start_balance = running_bal if running_bal > 0 else (balance if balance > 0 else 5000.0)

        for dkey, tlist in trades_by_day.items():
            base_b = day_start_balance.get(dkey, month_start_balance)
            for tr in tlist:
                tr["pct"] = round((tr["profit"] / base_b) * 100.0, 2) if base_b > 0 else 0.0

        # Posiciones abiertas hoy (incluyendo CLI-*)
        open_items: List[Dict[str, Any]] = []
        for p in open_positions:
            cmt = str(p.get("comment", "") or "")
            is_nx = int(p.get("magic", 0) or 0) == 998877 or any(k in cmt for k in NEXUS_COMMENT_TAGS)
            if clean_scope == "nexus" and not is_nx:
                continue
            prof = round(float(p.get("profit", 0.0) or 0.0), 2)
            open_items.append({
                "position_id": int(p.get("ticket", 0)),
                "symbol": str(p.get("symbol", "")),
                "action": str(p.get("type", "")),
                "volume": float(p.get("volume", 0.0) or 0.0),
                "entry_price": float(p.get("price_open", 0.0) or 0.0),
                "exit_price": float(p.get("current_price", 0.0) or 0.0),
                "profit": prof,
                "pct": round((prof / balance) * 100.0, 2) if balance > 0 else 0.0,
                "outcome": "OPEN",
                "executor_tag": cmt or "Abierta MT5",
                "open_time": str(p.get("open_time", "")),
                "close_time": "EN VIVO",
                "close_date": today_iso,
                "note": f"SL: {p.get('sl')} · TP: {p.get('tp')}",
            })
        scoped_floating = round(sum(o["profit"] for o in open_items), 2) if open_items else (floating_profit if clean_scope == "all" else 0.0)

        cal = calendar.Calendar(firstweekday=0)
        weeks_out: List[Dict[str, Any]] = []
        days_map: Dict[str, Dict[str, Any]] = {}

        for w_idx, week_dates in enumerate(cal.monthdatescalendar(y, m), start=1):
            w_profit = 0.0
            w_trades = 0
            w_wins = 0
            w_losses = 0
            w_start_bal = None
            w_days: List[Dict[str, Any]] = []

            for dt_obj in week_dates:
                iso = dt_obj.strftime("%Y-%m-%d")
                in_month = (dt_obj.month == m and dt_obj.year == y)
                tlist = trades_by_day.get(iso, []) if in_month else []
                d_profit = round(sum(t["profit"] for t in tlist), 2)
                d_wins = sum(1 for t in tlist if t["profit"] > 0.01)
                d_losses = sum(1 for t in tlist if t["profit"] < -0.01)
                base_b = day_start_balance.get(iso, balance if balance > 0 else month_start_balance)
                d_pct = round((d_profit / base_b) * 100.0, 2) if (base_b > 0 and tlist) else 0.0

                is_today = (iso == today_iso)
                day_open_items = open_items if (is_today and in_month) else []
                day_open_profit = round(sum(o["profit"] for o in day_open_items), 2)
                day_open_pct = round((day_open_profit / balance) * 100.0, 2) if (balance > 0 and day_open_items) else 0.0

                if in_month:
                    w_profit = round(w_profit + d_profit, 2)
                    w_trades += len(tlist)
                    w_wins += d_wins
                    w_losses += d_losses
                    if w_start_bal is None and tlist:
                        w_start_bal = base_b

                day_obj = {
                    "date": iso,
                    "day": dt_obj.day,
                    "in_month": in_month,
                    "is_today": is_today,
                    "profit": d_profit,
                    "pct": d_pct,
                    "trades": len(tlist),
                    "wins": d_wins,
                    "losses": d_losses,
                    "open_count": len(day_open_items),
                    "open_profit": day_open_profit,
                    "open_pct": day_open_pct,
                    "items": day_open_items + tlist,
                }
                w_days.append(day_obj)
                if in_month:
                    days_map[iso] = day_obj

            w_base = w_start_bal or month_start_balance
            w_pct = round((w_profit / w_base) * 100.0, 2) if (w_base > 0 and w_trades > 0) else 0.0
            weeks_out.append({
                "week_num": w_idx,
                "profit": w_profit,
                "pct": w_pct,
                "trades": w_trades,
                "wins": w_wins,
                "losses": w_losses,
                "days": w_days,
            })

        gross_win = sum(t["profit"] for t in month_trades if t["profit"] > 0)
        gross_loss = abs(sum(t["profit"] for t in month_trades if t["profit"] < 0))
        profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        net_month_profit = round(sum(t["profit"] for t in month_trades), 2)
        net_month_pct = round((net_month_profit / month_start_balance) * 100.0, 2) if month_start_balance > 0 else 0.0
        m_wins = sum(1 for t in month_trades if t["profit"] > 0.01)
        m_losses = sum(1 for t in month_trades if t["profit"] < -0.01)
        m_wr = round((m_wins / len(month_trades)) * 100.0, 1) if month_trades else 0.0

        active_days = [d for d in days_map.values() if d["trades"] > 0]
        winning_days = sum(1 for d in active_days if d["profit"] > 0)
        losing_days = sum(1 for d in active_days if d["profit"] < 0)
        best_day = max(active_days, key=lambda d: d["profit"]) if active_days else None
        worst_day = min(active_days, key=lambda d: d["profit"]) if active_days else None

        today_closed_trades = trades_by_day.get(today_iso, [])
        today_closed_profit = round(sum(t["profit"] for t in today_closed_trades), 2)
        today_base = day_start_balance.get(today_iso, balance if balance > 0 else month_start_balance)
        today_closed_pct = round((today_closed_profit / today_base) * 100.0, 2) if today_base > 0 else 0.0
        today_float_pct = round((scoped_floating / balance) * 100.0, 2) if balance > 0 else 0.0
        today_total_profit = round(today_closed_profit + scoped_floating, 2)
        today_total_pct = round(today_closed_pct + today_float_pct, 2)

        return {
            "year": y,
            "month": m,
            "month_label": f"{MONTH_NAMES_ES[m]} {y}",
            "scope": clean_scope,
            "account_mode": active_mode,
            "account_login": active_login,
            "currency": currency,
            "balance": round(balance, 2),
            "today_iso": today_iso,
            "today": {
                "closed_profit": today_closed_profit,
                "closed_pct": today_closed_pct,
                "floating_profit": scoped_floating,
                "floating_pct": today_float_pct,
                "total_profit": today_total_profit,
                "total_pct": today_total_pct,
                "trades_closed": len(today_closed_trades),
                "trades_open": len(open_items),
            },
            "month_summary": {
                "net_profit": net_month_profit,
                "net_pct": net_month_pct,
                "total_trades": len(month_trades),
                "wins": m_wins,
                "losses": m_losses,
                "win_rate_pct": m_wr,
                "profit_factor": profit_factor,
                "winning_days": winning_days,
                "losing_days": losing_days,
                "best_day": {"date": best_day["date"], "profit": best_day["profit"], "pct": best_day["pct"]} if best_day else None,
                "worst_day": {"date": worst_day["date"], "profit": worst_day["profit"], "pct": worst_day["pct"]} if worst_day else None,
            },
            "weeks": weeks_out,
            "days_map": days_map,
        }

    @staticmethod
    def _canonical_asset_group(symbol: str) -> str:
        """Normaliza sufijos (.sc, m, +) y alias (NAS100/USTEC, USOIL/XTIUSD) para control de revancha."""
        s = (symbol or "").upper().strip()
        for suf in (".SC", ".R", ".M", ".PRO", ".ECN", "+", "M"):
            if len(s) > 6 and s.endswith(suf):
                s = s[: -len(suf)]
                break
        if any(k in s for k in ("NAS", "USTEC", "US100", "NDX")):
            return "NAS100"
        if any(k in s for k in ("OIL", "XTI", "WTI", "USOUSD", "BRENT", "CL-")):
            return "USOIL"
        if "XAU" in s or "GOLD" in s:
            return "XAUUSD"
        return s

    def get_today_realized_pnl(
        self,
        account_login: Optional[int] = None,
        account_mode: Optional[str] = None,
        now_dt: Optional[datetime] = None,
    ) -> float:
        """Suma el PnL neto cerrado en el día actual para anclar con exactitud el balance de apertura diario."""
        ref = now_dt or datetime.now()
        day_start = ref.replace(hour=0, minute=0, second=0, microsecond=0)
        where_parts = ["outcome != 'OPEN'", "close_time >= ?"]
        params: List[Any] = [day_start]
        if account_login:
            where_parts.append("account_login = ?")
            params.append(int(account_login))
        elif account_mode:
            where_parts.append("COALESCE(account_mode, 'DEMO') = ?")
            params.append(str(account_mode).upper())
        sql = f"SELECT COALESCE(SUM(profit), 0.0) FROM trade_episodes WHERE {' AND '.join(where_parts)}"
        try:
            with self._connect() as con:
                row = con.execute(sql, params).fetchone()
                return round(float(row[0] or 0.0), 2) if row else 0.0
        except Exception:
            return 0.0

    def check_symbol_cooldown(
        self,
        symbol: str,
        action: str,
        account_login: Optional[int] = None,
        account_mode: Optional[str] = None,
        now_dt: Optional[datetime] = None,
        *,
        confirmation_context: Optional[Dict[str, Any]] = None,
    ) -> tuple[bool, str]:
        """
        Escudo Determinista Anti-Revancha y Post-Cierre con DESBLOQUEO PURO POR CONFIRMACIÓN:
        - Sin `confirmation_context` (re-entrada ciega sin prueba nueva): mantiene escudos anti-revancha.
        - Con `confirmation_context` (confirmación real de precio/estructura):
          * Seguro técnico anti-doble-clic de 12 segundos.
          * Post-Ganancia / Break-Even: destraba AL INSTANTE (0 espera por reloj) si hay pullback / estructura válida.
          * Post-1-SL (`LOSS_SL`): destraba AL INSTANTE (sin esperar 45m) si `structural_reclaim` confirma giro real.
          * Post-2+-SLs (`consec_losses >= 2`): destraba AL INSTANTE (sin esperar 4h) si `high_certainty_reversal` confirma cambio estructural fuerte.
        """
        ref = now_dt or datetime.now()
        day_start = ref.replace(hour=0, minute=0, second=0, microsecond=0)
        target_group = self._canonical_asset_group(symbol)
        act_u = str(action or "").upper()
        if act_u not in ("BUY", "SELL"):
            return True, "OK"

        where_parts = ["outcome != 'OPEN'", "close_time IS NOT NULL", "close_time >= ?"]
        params: List[Any] = [day_start]
        if account_login:
            where_parts.append("account_login = ?")
            params.append(int(account_login))
        elif account_mode:
            where_parts.append("COALESCE(account_mode, 'DEMO') = ?")
            params.append(str(account_mode).upper())

        sql = f"""
            SELECT symbol, action, outcome, close_time, profit, entry_price, exit_price
            FROM trade_episodes
            WHERE {' AND '.join(where_parts)}
            ORDER BY close_time DESC
        """
        try:
            with self._connect() as con:
                rows = con.execute(sql, params).fetchall()
        except Exception:
            return True, "OK"

        same_dir_rows = [
            r for r in rows
            if self._canonical_asset_group(str(r[0] or "")) == target_group and str(r[1] or "").upper() == act_u
        ]
        if not same_dir_rows:
            return True, "OK"

        last_sym, _, last_outcome, last_close_dt, _, last_entry_px, last_exit_px = same_dir_rows[0]
        if not isinstance(last_close_dt, datetime):
            return True, "OK"

        elapsed_sec = (ref - last_close_dt).total_seconds()
        elapsed_min = elapsed_sec / 60.0
        if elapsed_min < 0:
            return True, "OK"

        if elapsed_sec < 12.0:
            return (
                False,
                f"Seguro Técnico Anti-Duplicado: {last_sym} {act_u} cerró hace {int(max(0, elapsed_sec))}s.",
            )

        ctx = confirmation_context if isinstance(confirmation_context, dict) else {}
        entry_px = float(ctx.get("entry_price") or 0.0)
        prev_exit = float(last_exit_px or 0.0)
        prev_entry = float(last_entry_px or prev_exit)
        span = abs(prev_exit - prev_entry)

        is_buy = act_u == "BUY"
        price_pulled_back = bool(ctx.get("pulled_back_or_fresh", False))
        price_reclaimed_sl = bool(ctx.get("structural_reclaim", False))
        high_certainty_turn = bool(ctx.get("high_certainty_reversal", False))

        if entry_px > 0 and prev_exit > 0:
            min_step = 1.35 if "XAU" in target_group else (0.05 if "JPY" in target_group else (110.0 if "BTC" in target_group else 0.0005))
            eff_pb = max(min_step, 0.28 * span)
            if (is_buy and entry_px <= prev_exit - eff_pb) or ((not is_buy) and entry_px >= prev_exit + eff_pb):
                price_pulled_back = True
            if (is_buy and entry_px >= prev_exit + min_step) or ((not is_buy) and entry_px <= prev_exit - min_step):
                if ctx.get("confirmed_signal"):
                    price_reclaimed_sl = True
            if (is_buy and entry_px >= prev_entry) or ((not is_buy) and entry_px <= prev_entry):
                if ctx.get("confirmed_signal") and float(ctx.get("score") or 0.0) >= 86.0:
                    high_certainty_turn = True

        # Contar racha consecutiva de LOSS_SL hoy en este símbolo y dirección
        consec_losses = 0
        for r in same_dir_rows:
            if str(r[2] or "").upper() == "LOSS_SL":
                consec_losses += 1
            else:
                break

        if consec_losses >= 2 and elapsed_min < 240.0:
            if high_certainty_turn:
                return True, "OK (Desbloqueado por Confirmación Estructural de Alta Certeza)"
            rem = int(240.0 - elapsed_min)
            return (
                False,
                f"Cortacircuitos Anti-Sangría: {consec_losses} Stops consecutivos hoy en {target_group} {act_u}. "
                f"Bloqueado mientras no exista confirmación estructural real de giro ({rem}m ventana activa).",
            )

        if str(last_outcome or "").upper() == "LOSS_SL" and elapsed_min < 45.0:
            if price_reclaimed_sl or high_certainty_turn:
                return True, "OK (Desbloqueado por Confirmación Estructural Post-SL)"
            rem = int(45.0 - elapsed_min)
            return (
                False,
                f"Escudo Anti-Revancha Post-SL: Stop reciente en {last_sym} {act_u} hace {int(elapsed_min)}m "
                f"(esperando confirmación estructural real de giro; ventana {rem}m).",
            )

        if elapsed_min < 15.0:
            if price_pulled_back or bool(ctx.get("confirmed_signal")):
                return True, "OK (Desbloqueado por Pullback / Confirmación Real)"
            rem = max(1, int(15.0 - elapsed_min))
            return (
                False,
                f"Escudo Post-Cierre: {last_sym} {act_u} cerró hace {int(elapsed_min)}m "
                f"(esperando pullback a valor o nueva estructura confirmada; {rem}m).",
            )

        return True, "OK"
