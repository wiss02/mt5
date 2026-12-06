"""
Trade Memory Coach — Consulta el diario cuantitativo DuckDB (TradeJournal),
expone estadísticas reales por símbolo y lee/actualiza references/learned_lessons.md.
"""

from __future__ import annotations

import argparse
import json
import re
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

from src.core.trade_journal import LEARNED_LESSONS_PATH, TradeJournal

CANONICAL_ALIASES = {
    "GOLD": "XAUUSD",
    "USTEC": "NAS100",
    "US100": "NAS100",
    "USOUSD": "USOIL",
    "XTIUSD": "USOIL",
    "WTI": "USOIL",
}


def _normalize_symbol(symbol: Optional[str]) -> Optional[str]:
    if not symbol:
        return None
    s = symbol.upper().strip()
    for suf in (".SC", ".R", ".M", ".PRO", ".ECN", "+"):
        if len(s) > 5 and s.endswith(suf):
            s = s[: -len(suf)]
            break
    return CANONICAL_ALIASES.get(s, s)


def _extract_lesson_bullets(md_text: str) -> List[str]:
    bullets: List[str] = []
    in_lessons = False
    for line in md_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## Lecciones Activas"):
            in_lessons = True
            continue
        if in_lessons and stripped.startswith("## "):
            break
        if in_lessons and stripped.startswith("- "):
            bullets.append(stripped[2:].strip())
    return bullets


def run_trade_memory(
    symbol: Optional[str] = None,
    add_lesson: Optional[str] = None,
    regime: str = "GENERAL",
    severity: str = "INFO",
    rule_id: Optional[str] = None,
    source_trades: int = 1,
    refresh_md: bool = False,
) -> Dict[str, Any]:
    norm_sym = _normalize_symbol(symbol)
    journal = TradeJournal()

    lesson_added: Optional[Dict[str, Any]] = None
    if add_lesson and add_lesson.strip():
        target_sym = norm_sym or "ALL"
        clean_slug = re.sub(r"[^a-z0-9]+", "_", target_sym.lower()).strip("_") or "all"
        eff_rule_id = rule_id or f"coach_{clean_slug}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        journal.save_coach_lesson(
            rule_id=eff_rule_id,
            symbol=target_sym,
            regime=regime.upper().strip() or "GENERAL",
            severity=severity.upper().strip() or "INFO",
            lesson_text=add_lesson.strip(),
            source_trades=max(1, int(source_trades)),
        )
        lesson_added = {
            "rule_id": eff_rule_id,
            "symbol": target_sym,
            "regime": regime.upper().strip() or "GENERAL",
            "severity": severity.upper().strip() or "INFO",
            "lesson_text": add_lesson.strip(),
            "source_trades": max(1, int(source_trades)),
        }
    elif refresh_md or not LEARNED_LESSONS_PATH.exists():
        journal.refresh_learned_lessons_markdown()

    summary = journal.get_summary(symbol=norm_sym)
    md_text = ""
    if LEARNED_LESSONS_PATH.exists():
        md_text = LEARNED_LESSONS_PATH.read_text(encoding="utf-8")

    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "db_path": str(journal.db_path),
        "lessons_markdown_path": str(journal.lessons_path),
        "symbol_filter": norm_sym,
        "lesson_added": lesson_added,
        "summary": summary,
        "active_lessons_from_markdown": _extract_lesson_bullets(md_text),
        "learned_lessons_markdown": md_text,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Trade Memory Coach — Diario DuckDB y memoria viva de lecciones.")
    parser.add_argument("--symbol", default=None, help="Símbolo opcional para filtrar foco histórico o asociar nueva lección.")
    parser.add_argument("--add-lesson", default=None, help="Texto de una nueva lección del QuantCoach para guardar en DuckDB y Markdown.")
    parser.add_argument("--regime", default="GENERAL", help="Régimen de mercado asociado a la nueva lección.")
    parser.add_argument("--severity", default="INFO", choices=["INFO", "WARN", "HIGH", "CRITICAL", "info", "warn", "high", "critical"], help="Severidad de la lección.")
    parser.add_argument("--rule-id", default=None, help="Identificador único opcional para actualizar una lección existente.")
    parser.add_argument("--source-trades", type=int, default=1, help="Número de operaciones que respaldan la lección.")
    parser.add_argument("--refresh-md", action="store_true", help="Regenerar references/learned_lessons.md desde DuckDB.")
    args = parser.parse_args()

    result = run_trade_memory(
        symbol=args.symbol,
        add_lesson=args.add_lesson,
        regime=args.regime,
        severity=args.severity,
        rule_id=args.rule_id,
        source_trades=args.source_trades,
        refresh_md=args.refresh_md,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
