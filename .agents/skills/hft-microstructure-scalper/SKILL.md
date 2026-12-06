---
name: hft-microstructure-scalper
description: >-
  Usa esta skill cuando necesites analizar Order Flow tick-by-tick (ticks/s,
  Tick Delta %, absorción), mapa microestructural Precio A -> Precio B (VWAP,
  Micro-POC, Micro-FVG, Equal Highs/Lows) y entradas/salidas de alta frecuencia
  exclusivamente en Oro (XAUUSD) cumpliendo <= 2.0%, sin vetos rígidos por noticias
  y cobro directo 1:2 o Candado 1:2 + Runner.
---

# HFT Microstructure & Order Flow Scalper (`Nexus HFT Gold Turbo · Solo XAUUSD`)

Analiza dónde se mueve el precio en tiempo real fusionando la cinta de ticks (`copy_ticks_from`) con `M1 / M5 / M15 / H1` exclusivamente para **Oro (`XAUUSD` / `XAUUSD.sc` / `GOLD`)**, integrando contexto macro (`DXY`, `US10Y`, `VIX`) sin prohibiciones rígidas por noticias.

## Herramienta Cuantitativa

Ejecuta [hft_radar_cli.py](./scripts/hft_radar_cli.py) desde la raíz del repositorio:

```powershell
# Lectura instantánea de data/hft_live_state.json
.\.venv\Scripts\python.exe .agents\skills\hft-microstructure-scalper\scripts\hft_radar_cli.py --symbol XAUUSD

# Escaneo en vivo desde MT5 (DEMO o REAL)
.\.venv\Scripts\python.exe .agents\skills\hft-microstructure-scalper\scripts\hft_radar_cli.py --symbol XAUUSD --mode DEMO --live
```

## Herramientas MCP Disponibles (`mt5-nexus`)

- `mt5_hft_microstructure_radar`: Order Flow + Mapa `Precio A -> Precio B` + Comité HFT 5 nodos en `XAUUSD`.
- `mt5_hft_execute_scalp`: Previsualiza (`preview_only=True`) o ejecuta orden HFT en `XAUUSD` al `<= 2.0%`.
- `mt5_hft_manage_positions`: Pulso inmediato de Break-Even, cobro `1:2.05` o Candado `1:2` + Runner.
- `mt5_hft_status`: Telemetría viva de `data/hft_live_state.json`.

## Reglas Obligatorias (`AGENTS.md`)

1. **Dedicación Exclusiva Oro (`XAUUSD`):** El motor HFT bloquea cualquier activo distinto de Oro (`XAUUSD`, `XAUUSD.sc`, `GOLD`).
2. **Doble Cerradura `<= 2.0%`:** Todo lotaje lo calcula `RiskCalculator` en `USD` (DEMO) o `USC` (REAL).
3. **Oro Sin Vetos Rígidos por Noticias:** Evaluar siempre estructura real `Precio A -> Precio B`, `EMA 9/21/50`, `VWAP`, `Micro-POC` y `spread`.
4. **Anti-Piso / Anti-Techo:** No vender con `range_pos_pct < 35%` ni comprar con `range_pos_pct > 75%`.
5. **Cobro Directo `1:2` sin parciales / Runner en `ADX >= 28`:** Cero parciales intermedios; BE en `+1.35R` (`+1.15R` contra-tendencia), cobro `100%` en `1:2.05` en mercado normal o Candado `+1.65R -> +2.00R` + vigilancia de absorción contraria en `TREND_RUNNER`.
