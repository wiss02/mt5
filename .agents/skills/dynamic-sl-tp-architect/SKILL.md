---
name: dynamic-sl-tp-architect
description: Usa esta skill para diseñar científicamente el Stop Loss estructural, el Take Profit adaptativo basado en imanes reales de liquidez (PDH/PDL, Volume POC, FVG, Swings H1/M15/M5), el lotaje determinista <= 2.0% y la hoja de ruta de alargamiento de ganancias (Break-Even limpio en +1.35R, cobro directo 1:2 o Candado Real 1:2 + Runner M5, sin parciales) evitando TPs lejanos irreales o SLs mal ubicados.
---

# Dynamic SL/TP & Runner Architect (`Nexus v2`)

Esta skill resuelve uno de los mayores problemas del trading algorítmico: **colocar Take Profits fijos demasiado lejos donde el precio nunca llega y se devuelve a Stop Loss, o colocar Stop Loss arbitrarios sin estructura**.

## Cuándo activarla
- Antes de aprobar o ejecutar cualquier entrada (`BUY` o `SELL`) en `XAUUSD`, `NAS100/USTEC`, `USOIL`, `EURUSD`, `GBPUSD`, `USDJPY` o `BTCUSD`.
- Cuando el operador o el Director Supremo pida evaluar si un `SL` o `TP` está demasiado lejos o demasiado cerca según la estructura real del mercado.

## Ejecución rápida del motor determinista
```powershell
.\.venv\Scripts\python.exe .agents/skills/dynamic-sl-tp-architect/scripts/sl_tp_architect.py --symbol XAUUSD --action AUTO
```

## Principios Institucionales de Diseño SL / TP y Alargamiento:
1. **Doble Cerradura `<= 2.0%` Innegociable:**
   - El lotaje SIEMPRE lo calcula Python (`RiskCalculator.calculate_lot`) en función de la distancia exacta `|Entrada - SL Estructural|` y del valor real de tick en `USD` (DEMO) o `USC` Centavo (REAL).
2. **Stop Loss Estructural Quirúrgico (Detrás de Invalidación Real):**
   - Ubicado detrás del `Swing Low/High M5–M15` + colchón de ruido `(0.28 * ATR_M15 + Spread)`.
   - En contra-tendencia (`COUNTER_TREND_SCALP`): acotado hasta `1.30x ATR_M15` (si requiere más, la entrada es tardía).
   - A favor de tendencia (`WITH_TREND_SWING` / `TREND_RUNNER`): acotado hasta `1.60x ATR_M15`.
3. **Take Profit Sin Parciales: Cobro Completo `1:2` en Mercado Normal y Runner en `ADX >= 28`:**
   - **Prohibido estrangular con parciales intermedios (`+0.55R`) o BE prematuro (`+0.85R`).**
   - **Mercado Normal o Contra-Tendencia (`ADX < 28`):** Cobro directo del **100% de la posición en `1:2.05` – `1:2.15`** (o delante del imán cercano `>= 2.0R`).
   - **Tendencia Fuerte Abierta (`TREND_RUNNER`, `ADX >= 28` y camino despejado):** Proyecta **`1:2.85` a `1:3.2`** inicial y habilita expansión automática ilimitada.
4. **Gestión Limpia de Ganancias (`TradeManager` cada 3s):**
   - **Fase 0 (`< +1.35R`, o `< +1.15R` en contra-tendencia):** SL estructural quieto para dejar respirar el precio.
   - **Fase 1 (`+1.15R` contra-tendencia / `+1.35R` tendencia):** Break-Even limpio (`+0.12R` cubriendo spread). Cero parciales intermedios.
   - **Fase 2 (`>= +2.00R` · Candado Real `1:2`):** Asegura **`+1.65R`** al tocar `2.0R`, clava **`+2.00R` (`1:2` exacto asegurado)** al pasar de `+2.35R`, persigue swings `M5 + ATR` y **empuja el TP automáticamente `+1.25R` hacia adelante** en modo Runner (`ADX >= 28`).
