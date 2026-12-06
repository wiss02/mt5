"""
Guardia de coherencia: impide que agentes, skills o el servidor MCP vuelvan a describir
reglas obsoletas que contradicen AGENTS.md (Candado +1.2R, BE +0.85R, parciales +0.55R,
Anti-Piso 32% / Anti-Techo 76%).
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

OBSOLETE_PATTERNS = {
    r"\+1\.2R|\+1\.20R": "Candado viejo +1.2R (AGENTS.md: +1.65R -> +2.00R)",
    r"\+0\.85R\s*BE|Break-Even\s*\(?`?\+0\.(75|85)R": "Break-Even prematuro (AGENTS.md: +1.35R / +1.15R)",
    r"parcial\s*`?\+0\.55R|\+1\.40R\s*parcial": "Parcial intermedio prohibido",
    r"<\s*32%|>\s*76%": "Anti-Piso/Techo viejo (AGENTS.md: 35% / 75%)",
}

# Frases que mencionan el valor viejo solo para prohibirlo.
ALLOWED_CONTEXT = re.compile(r"prohibid|eliminad|cero parciales|prematuro", re.IGNORECASE)


def _files():
    yield from (ROOT / ".agents" / "agents").glob("*/agent.md")
    yield from (ROOT / ".agents" / "skills").glob("*/SKILL.md")
    yield ROOT / "src" / "mcp" / "mt5_server.py"
    yield ROOT / "PROJECT_STATUS.md"


class TestRulesConsistency(unittest.TestCase):
    def test_no_obsolete_rules_in_prompts(self):
        problems = []
        for path in _files():
            if not path.exists():
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if ALLOWED_CONTEXT.search(line):
                    continue
                for pattern, why in OBSOLETE_PATTERNS.items():
                    if re.search(pattern, line, re.IGNORECASE):
                        problems.append(f"{path.relative_to(ROOT)}:{n} -> {why}")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_trade_manager_defaults_match_agents_md(self):
        from src.agents.trade_manager import TradeManager

        tm = TradeManager()
        self.assertEqual(tm.breakeven_rr_trigger, 1.35)
        self.assertEqual(tm.secure_profit_ratio, 1.65)
        self.assertEqual(tm.target_rr_trigger, 2.0)
        self.assertFalse(tm.near_target_shield)


if __name__ == "__main__":
    unittest.main()
