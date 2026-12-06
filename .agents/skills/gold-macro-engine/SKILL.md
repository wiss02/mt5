---
name: gold-macro-engine
description: >-
  Usa esta skill para obtener una radiografía macroeconómica profunda del Oro
  (XAUUSD) integrando DXY, rendimientos US10Y, índice VIX y noticias recientes,
  calibrando SL/TP intradía realistas sin prohibiciones rígidas por noticias.
---

# Gold Macro Engine (Radiografía Macro y Precisión Intradía del Oro)

Cruza en tiempo real las fuerzas macroeconómicas (`DXY`, `US10Y`, `VIX` y calendario) con la estructura institucional de `XAUUSD` (`Precio A → Precio B`, `PDH/PDL`, `POC`, `FVG` y rango de 6h).

> **Principio Operativo del Oro (Regla #4 Nexus):** Jamás vetar automáticamente `XAUUSD` solo por noticias o volatilidad. Evaluar quién domina el flujo real y calibrar distancias intradía alcanzables.

## Herramienta Cuantitativa

Ejecuta [gold_macro_deep.py](./scripts/gold_macro_deep.py) desde la raíz del repositorio:

```powershell
# Consulta macro en vivo (MacroNewsEngine) + cruce con data/live_state.json
.venv\Scripts\python.exe .agents/skills/gold-macro-engine/scripts/gold_macro_deep.py

# Modo rápido sin red usando data/live_state.json
.venv\Scripts\python.exe .agents/skills/gold-macro-engine/scripts/gold_macro_deep.py --offline
```

## Reglas Estratégicas del Oro (`XAUUSD`)

1. **Jerarquía de Flujo Refugio vs. Dólar:**
   - Cuando `VIX >= 28` (`FEAR_SAFE_HAVEN`) y `US10Y` cae, el flujo de refugio hacia el Oro domina aunque `DXY` esté plano o alcista: **no vender Oro contra un régimen `TENDENCIA_ALCISTA_LIMPIA` (`ADX >= 25`)** sin ruptura confirmada bajo `EMA 21 M15`.
2. **Calibración Intradía de SL y TP (Cero TPs Irreales):**
   - El SL intradía debe mantenerse en rango estructural realista (`0.85` a `1.65 × ATR_M15` a favor de tendencia; máx `1.35 × ATR_M15` en contra-tendencia), evitando stops gigantes que alejen el Break-Even (`+1.35R`, o `+1.15R` contra-tendencia) y el Candado `1:2`.
   - En compras o ventas **contra la tendencia `H1`**, tratar la entrada como *scalp estructural* (`TP 1:2.0–1:2.2` hacia el `POC` o `PDH/PDL` inmediato) y confiar en el Gestor sin parciales (`+1.15R` BE limpio → cobro directo del 100% en `1:2.0–1:2.15`).
3. **Protección Anti-Barrido (*Stop Hunt*):**
   - Evitar colocar el `SL` de una venta justo debajo de `Asia High` o `PDH` (o el `SL` de una compra justo encima de `Asia Low` o `PDL`) cuando el precio está a menos de `0.5 ATR` de ese imán.

## Validación de Resultados

- Verifica `dxy`, `us10y`, `vix`, `macro_score_for_gold`, `gold_market_state` y `divergence_diagnostics`.
