---
name: trade-memory-coach
description: >-
  Usa esta skill antes de debatir una nueva entrada para consultar el historial
  real de operaciones en DuckDB por símbolo/sesión y las lecciones aprendidas, o
  después de un cierre para registrar reglas accionables del QuantCoach.
---

# Trade Memory Coach (Memoria Episódica DuckDB y Aprendizaje por Sesión/Activo)

Conecta al comité de Nexus con la base de datos empírica real (`data/trade_journal.duckdb`, `Magic #998877`) y el archivo vivo [learned_lessons.md](./references/learned_lessons.md).

## Herramienta Cuantitativa y Referencia

- Script principal: [trade_memory.py](./scripts/trade_memory.py)
- Memoria viva: [learned_lessons.md](./references/learned_lessons.md)

```powershell
# Resumen global, métricas por activo y lecciones activas
.venv\Scripts\python.exe .agents/skills/trade-memory-coach/scripts/trade_memory.py

# Consultar rendimiento específico de un activo
.venv\Scripts\python.exe .agents/skills/trade-memory-coach/scripts/trade_memory.py --symbol XAUUSD

# Registrar una nueva regla accionable del QuantCoach
.venv\Scripts\python.exe .agents/skills/trade-memory-coach/scripts/trade_memory.py --symbol USOIL --regime TENDENCIA_ALCISTA --severity HIGH --add-lesson "Prohibido vender USOIL con range_6h.pos_pct < 45%; exigir rechazo de techo y cierre bajo EMA 21 M15."
```

## Criterios del Entrenador Cuantitativo (`QuantCoach`)

1. **Diagnóstico por Resultado Real (`WIN_TP`, `WIN_LOCK`, `BREAKEVEN`, `LOSS_SL`):**
   - Analizar qué separó las ganadoras (`USDJPY`, `USTEC`, `BTCUSD` en expansión con `VIX`/tendencia limpia) de los stops en rangos laterales o entradas tardías en sesión `ASIA`.
2. **Aplicación Vinculante Antes de Entrar:**
   - Si el setup actual viola directamente una regla `[HIGH]` o `[WARN]` activa en [learned_lessons.md](./references/learned_lessons.md), el comité debe emitir **`VETO`** salvo que la estructura haya cambiado demostrablemente.
3. **Reglas Verificables y Sin Sobreajuste:**
   - Toda nueva lección debe expresarse con umbrales medibles (`ADX`, `range_6h.pos_pct`, `EMA 21/50`, `FVG`, `PDH/PDL`, `Escudo USD`), respetando siempre las reglas innegociables de `AGENTS.md`.
