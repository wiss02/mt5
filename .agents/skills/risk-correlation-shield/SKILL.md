---
name: risk-correlation-shield
description: >-
  Usa esta skill antes de aprobar o ejecutar cualquier operación para auditar el
  Escudo de Correlación USD, la Doble Cerradura de Riesgo <= 2.0% en USD/USC, la
  regla Petróleo SOLO VENTA, el estado de Trading Algorítmico en MT5 y la
  Gestión Limpia del SL hasta el Candado Real 1:2 (+1.65R → +2.00R).
---

# Risk & Correlation Shield (Escudo USD, Doble Cerradura 2% y SL Progresivo)

Proporciona la auditoría determinista obligatoria antes de cualquier aprobación o ejecución en Nexus. Ningún modelo LLM calcula lotajes de memoria.

## Invariantes Deterministas Auditados

1. **Doble Cerradura de Riesgo (`<= 2.0%`):** Cálculo exacto de lotaje en Python (`RiskCalculator` / `RiskGuardian`) adaptado a cuentas `USD` (DEMO) y `USC` Centavo (REAL).
2. **Escudo de Correlación USD:** Máximo `2` posiciones abiertas simultáneas en la misma dirección del dólar (`LONG_USD` o `SHORT_USD`), y máximo `1` posición activa por símbolo.
3. **Petróleo (`USOIL` / `USOUSD` / `XTIUSD` / `WTI`) = SOLO VENTA + Anti-Piso (`>= 45%`):** Bloqueo inmediato de cualquier `BUY` o venta en el suelo del rango de 6h.
4. **Verificación de `Trading Algorítmico` en MT5 (`algo_trading_enabled`):** Confirma que el botón *Algo Trading* del terminal MT5 esté activo (`True`) para que el gestor pueda ejecutar y mover Stop Loss sin error `10027`.
5. **Gestión Limpia del SL Sin Parciales (`TradeManager` cada 3s):**
   - **Fase 0 (`< +1.35R`):** Respeta el SL estructural inicial sin ahogar el trade.
   - **Fase 1 (`>= +1.35R`, o `>= +1.15R` en contra-tendencia):** Sube/baja SL a **Break-Even limpio (`+0.12R`)** con colchón `ATR M5`. Cero parciales en `+0.55R`.
   - **Fase 2 (`>= 2.00R` / `1:2`):** Activa **Candado Real `1:2` (`+1.65R` inmediato -> `+2.00R` clavado en `+2.35R`)**, trailing continuo `M5 + ATR` y expansión dinámica de TP en `ADX >= 28`.

## Herramienta Cuantitativa

Ejecuta [correlation_guard.py](./scripts/correlation_guard.py) desde la raíz del repositorio:

```powershell
.venv\Scripts\python.exe .agents/skills/risk-correlation-shield/scripts/correlation_guard.py --symbol XAUUSD --action SELL
.venv\Scripts\python.exe .agents/skills/risk-correlation-shield/scripts/correlation_guard.py --symbol XAUUSD --action SELL --live
```

## Validación de Resultados

- Revisa `overall_verdict`, `blocking_reasons`, `algo_trading_enabled`, `range_zone_audit`, `usd_correlation_audit`, `risk_2pct_audit`, `oil_rule_audit` y `lock_1_to_2_audit`.
- Usa `--mode DEMO` o `--mode REAL` para seleccionar la cuenta de la instantánea y de MT5. El filtro de 6h exige `>= 35%` para ventas (`>= 45%` en petróleo) y `<= 75%` para compras.
- `risk_2pct_audit.passed` exige un lotaje de `RiskCalculator` para el balance, la dirección, la entrada, el SL y el riesgo solicitados. Dimensionamiento pendiente implica `ADVERTENCIA` o `BLOQUEADO`.
