# 🚀 PLATAFORMA DE TRADING CUANTITATIVO MULTI-AGENTE NEXUS v2 (MT5)
> **Documento Maestro de Estado del Sistema**  
> *Última actualización: Noviembre 2026*

---

## 📌 1. Estado Actual del Proyecto (`Nexus v2`)
- **Servidor Web Local:** `http://127.0.0.1:8000` (Lanzador Windows: `Abrir_Nexus.bat`).
- **Rule Global Always-On:** `AGENTS.md` (Doble cerradura `2.0%`, Petróleo SOLO VENTA, Candado Real `1:2` (`+1.65R` → `+2.00R`), Escudo Correlación USD, Oro sin vetos rígidos, respeto total a ventanas MT5, fallback automático Anthropic → Gemini).
- **3 Perfiles Multi-Modelo Seleccionables (`src/core/ai_profiles.py`):**
  - 🔴 **Francotirador:** `Orchestrator (Neon)` · `Gemini 4 Hydrogen (High)` · `Gemini 4 Neon (High)` · `Claude Opus 5.5 (High)` · `Gemini 4 Argon (High)` · `Gemini 4 Neon (Extra)` · `QuantCoach: Claude Sonnet 5.5 (High)`.
  - 🟡 **Institucional:** `Orchestrator (Argon)` · `Gemini 3.8 Flash` · `Gemini 4 Argon (High)` · `Claude Sonnet 5.5 (High)` · `Gemini 4 Neon (Extra)`.
  - 🟢 **Ahorro:** `Orchestrator (Argon)` · `Gemini 3.8 Flash (Medium)` · `Gemini 4 Hydrogen (Medium)` · `Claude Sonnet 5.5 (Medium)` · `Gemini 4 Argon (High)`.
  - **Cadena Automática de Fallback:** Si se agota la cuota de Anthropic (`Claude Opus/Sonnet 5.5`), sustituye automáticamente por `Gemini 4 Neon / Argon [Modo Abogado del Diablo]` sin detener el sistema y restaura Claude cuando vuelve la cuota.
- **7 Skills Institucionales Avanzadas (`.agents/skills/`):**
  1. `smc-liquidity-lens` (`scripts/market_lens.py`) — `PDH/PDL`, rango Asia, `Volume POC`, `FVG`, régimen de mercado.
  2. `gold-macro-engine` (`scripts/gold_macro_deep.py`) — `XAUUSD` + `DXY` + `US10Y` + `VIX` + noticias sin veto rígido.
  3. `nasdaq-oil-desk` (`scripts/nasdaq_oil_context.py`) — Mapa de Calor 7 Magníficos (`NVDA..TSLA+QQQ`) + `USOIL` SOLO VENTA.
  4. `news-volatility-reactor` (`scripts/news_radar.py`) — Ventanas de noticias USD + auditoría de spread.
  5. `risk-correlation-shield` (`scripts/correlation_guard.py`) — Escudo Correlación USD (máx. 2 posiciones), `2.0%` determinista y Candado `1:2`.
  6. `trade-memory-coach` (`scripts/trade_memory.py` + `references/learned_lessons.md`) — Memoria episódica DuckDB aislada por perfil (`DEMO USD` vs `REAL USC`) y `QuantCoach`.
  7. `dynamic-sl-tp-architect` (`scripts/sl_tp_architect.py`) — Ingeniería dinámica de SL estructural, TP por imanes de liquidez (`PDH/PDL/POC`), Break-Even limpio (`+1.35R`, o `+1.15R` contra-tendencia), sin parciales, cobro directo `1:2` o Candado Real + Runner automático en `M5 + ATR`.
- **Mapa de Calor Dual (`src/core/market_heatmap.py`):** Nasdaq Big-Tech (7 Magníficos + QQQ) + Liquidez/Régimen de los 7 activos MT5.
- **Aprendizaje Continuo (`src/core/trade_journal.py` + `src/core/alert_queue.py`):** Diario en `data/trade_journal.duckdb` sincronizado con MT5 (`Magic #998877`) + cola inteligente de gatillos (`data/alert_queue.json`) con enfriamiento por activo.
- **Servidor MCP (`src/mcp/mt5_server.py`):** 10 herramientas conectadas a Antigravity (`mt5-nexus`).
- **Modo Dual MT5 sin Bloqueo de Ventanas (`src/core/mt5_connector.py`):** Demo en Exness (`USD`) y Real en Vantage (`USC` Cent), conectando solo a instancias visibles sin cerrar ni ocultar ventanas del escritorio del usuario.
