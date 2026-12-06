---
name: nasdaq-oil-desk
description: >-
  Usa esta skill cuando analices el índice Nasdaq (NAS100/USTEC) mediante el
  mapa de calor de los 7 Magníficos (NVDA, AAPL, MSFT, AMZN, META, GOOGL, TSLA
  y QQQ) o el Petróleo (USOIL/USOUSD/XTIUSD/WTI) aplicando Petróleo SOLO VENTA
  en zona alta (Anti-Piso >= 45%) y control de correlación beta con BTCUSD.
---

# Nasdaq & Oil Desk (Mesa Sectorial Big-Tech y Crudo WTI de Alta Precisión)

Concentra la inteligencia sectorial y reglas de entrada institucionales para los dos activos de alta beta de Nexus:

- **`NAS100` / `USTEC`:** Amplitud ponderada de los **7 Magníficos + `QQQ`** (~45% del índice), régimen `VIX`/`US10Y` y coherencia de cartera con `BTCUSD`.
- **`USOIL` / `XTIUSD` / `USOUSD` / `WTI`:** Política inquebrantable **SOLO VENTA (`SELL`)** combinada con **prohibición absoluta de vender en el piso del rango**.

## Herramienta Cuantitativa

Ejecuta [nasdaq_oil_context.py](./scripts/nasdaq_oil_context.py) desde la raíz del repositorio:

```powershell
# Radiografía completa: Mapa de Calor Big-Tech + estado NAS100 y USOIL
.venv\Scripts\python.exe .agents/skills/nasdaq-oil-desk/scripts/nasdaq_oil_context.py

# Filtrar un solo activo o modo sin red
.venv\Scripts\python.exe .agents/skills/nasdaq-oil-desk/scripts/nasdaq_oil_context.py --asset NAS100
.venv\Scripts\python.exe .agents/skills/nasdaq-oil-desk/scripts/nasdaq_oil_context.py --asset USOIL --offline
```

## Reglas Estratégicas de Ejecución

1. **Petróleo (`USOIL`) = SOLO VENTA EN ZONA ALTA (Nunca en el Suelo):**
   - Prohibición total de órdenes `BUY`.
   - **Regla Anti-Piso obligatoria:** Vetar cualquier `SELL` en `USOIL` si `range_pos_pct < 45%` del rango de 6h o `dist_ema21_atr < -1.4`. Exigir retroceso a zona `Premium` (`>= 45%`), rechazo de techo (*Upthrust* / `PDH` / `FVG_BAJISTA`) y confirmación bajista en `M15` bajo `EMA 21`.
2. **Amplitud Big-Tech y Coherencia de Beta en `NAS100`:**
   - Contrastar la señal técnica de `NAS100` con `nasdaq_tech_heatmap` (`NVDA`, `AAPL`, `MSFT`). Si `NAS100` intenta vender en el piso o contra Big-Tech fuertemente verde, exigir rechazo explícito en techo (`>= 75%` del rango 6h) + `VIX` elevado.
   - **Coherencia `NAS100` vs `BTCUSD`:** En regímenes *risk-off* (`VIX > 30`), evitar abrir posiciones opuestas de alta beta simultáneas (ej. `USTEC SELL` abierta en pérdida y abrir `BTCUSD BUY` persiguiendo techo).

## Validación de Resultados

- Verifica `nasdaq_tech_heatmap`, `nas100_desk` (`range_pos_pct`, `dist_ema21_atr`) y `usoil_desk` (`policy.buy_prohibited == true`, `anti_floor_passed`).
