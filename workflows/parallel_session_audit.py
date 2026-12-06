"""
Dynamic Workflow para Antigravity (`run_workflow`):
Escaneo Institucional en Paralelo de los 7 Mercados + Selección de Cartera del Director Supremo.

Cómo funciona:
- Fase 1 (`parallel`): Lanza 7 agentes simultáneos (1 por activo: XAUUSD, NAS100, USOIL,
  USDJPY, EURUSD, GBPUSD, BTCUSD), cada uno aplicando las Skills cuantitativas sobre
  `data/live_state.json` y devolviendo un JSON validado por esquema estricto.
- Fase 2 (`Director Supremo — Asignación Global`): Cruza los 7 JSON junto con las lecciones
  aprendidas de DuckDB y el Escudo de Correlación USD (<= 2 en igual dirección del dólar),
  seleccionando únicamente las 1 o 2 mejores oportunidades globales de la sesión.
"""

SYMBOLS = ["XAUUSD", "NAS100", "USOIL", "USDJPY", "EURUSD", "GBPUSD", "BTCUSD"]

ASSET_AUDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string"},
        "verdict": {"type": "string", "enum": ["CANDIDATE_BUY", "CANDIDATE_SELL", "VETO_HOLD"]},
        "conviction": {"type": "integer", "minimum": 0, "maximum": 100},
        "range_6h_pct": {"type": "number"},
        "trade_style": {"type": "string"},
        "usd_direction": {"type": "string", "enum": ["LONG_USD", "SHORT_USD", "NON_USD"]},
        "thesis": {"type": "string"},
        "trap_warning": {"type": "string"},
    },
    "required": [
        "symbol",
        "verdict",
        "conviction",
        "range_6h_pct",
        "trade_style",
        "usd_direction",
        "thesis",
        "trap_warning",
    ],
}

PORTFOLIO_DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "session_regime_summary": {"type": "string"},
        "top_picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "action": {"type": "string", "enum": ["BUY", "SELL"]},
                    "conviction": {"type": "integer"},
                    "why_selected": {"type": "string"},
                    "invalidation": {"type": "string"},
                },
                "required": ["symbol", "action", "conviction", "why_selected", "invalidation"],
            },
        },
        "vetoed_symbols": {
            "type": "array",
            "items": {"type": "string"},
        },
        "risk_shield_check": {"type": "string"},
    },
    "required": ["session_regime_summary", "top_picks", "vetoed_symbols", "risk_shield_check"],
}

phase("Fase 1 — Auditoría Paralela de los 7 Activos (Skills SMC + Riesgo)")
asset_reports = await parallel(
    SYMBOLS,
    lambda sym: agent(
        prompt=(
            f"Audita institucionalmente {sym} ejecutando:\n"
            f"1) `.venv\\Scripts\\python.exe .agents/skills/smc-liquidity-lens/scripts/market_lens.py --symbol {sym}`\n"
            f"2) `.venv\\Scripts\\python.exe .agents/skills/risk-correlation-shield/scripts/correlation_guard.py --symbol {sym}`\n"
            "Aplica estrictamente:\n"
            "- USOIL/WTI = SOLO VENTA y range_pos_pct >= 45% (prohibido vender en el suelo).\n"
            "- Prohibido SELL si range_pos_pct < 32% y prohibido BUY si range_pos_pct > 76%.\n"
            "- Exige espacio limpio hacia el Candado 1:2 sin muros PDH/PDL/POC inmediatos con ADX < 22.\n"
            "Devuelve tu dictamen estructurado."
        ),
        schema=ASSET_AUDIT_SCHEMA,
        role=f"Auditor {sym}",
        type_name="bear-critic-mt5",
        model="flash",
    ),
)

for rep in asset_reports:
    log(f"[{rep['symbol']}] {rep['verdict']} ({rep['conviction']}%) — {rep['thesis']}")

phase("Fase 2 — Selección Ejecutiva Global del Director Supremo (Escudo USD + DuckDB)")
portfolio_plan = await agent(
    prompt=(
        "Eres el Director Supremo (CIO) de Nexus MT5.\n"
        "1) Lee `.agents/skills/trade-memory-coach/references/learned_lessons.md` para revisar lecciones activas de DuckDB.\n"
        "2) Evalúa estos 7 dictámenes simultáneos del comité:\n"
        f"{asset_reports}\n\n"
        "Selecciona ÚNICAMENTE las 1 o 2 mejores oportunidades globales (o lista vacía si ninguna tiene ventaja institucional real >= 80%), "
        "garantizando: máximo 2 posiciones en la misma dirección del USD, prohibido BUY en USOIL, y sin contradicciones de beta (NAS100 vs BTCUSD)."
    ),
    schema=PORTFOLIO_DECISION_SCHEMA,
    role="Director Supremo (Ranking Global)",
    type_name="director-supremo-mt5",
    model="inherit",
)

print(portfolio_plan)
