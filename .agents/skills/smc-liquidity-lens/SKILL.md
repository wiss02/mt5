---
name: smc-liquidity-lens
description: >-
  Usa esta skill cuando necesites analizar la estructura Smart Money (SMC),
  imanes de liquidez (PDH/PDL, rango de Asia, Volume POC, FVG), ubicación en el
  rango de 6h (Anti-Piso/Anti-Techo), régimen ADX, abanico EMA 9/21/50 y
  trayectoria Precio A → Precio B antes de proponer, debatir o validar una entrada.
---

# SMC Liquidity Lens (Lente Institucional de Liquidez, Rango 6h y Régimen)

Entrega la radiografía estructural completa de cualquier activo de Nexus (`XAUUSD`, `NAS100`, `USOIL`, `EURUSD`, `GBPUSD`, `USDJPY`, `BTCUSD`), combinando imanes de liquidez institucional, ubicación exacta dentro del rango reciente de 6 horas (`Premium` vs `Discount`), anatomía de mechas `M15` y geometría `Precio A → Precio B`.

## Herramienta Cuantitativa

Ejecuta [market_lens.py](./scripts/market_lens.py) desde la raíz del repositorio:

```powershell
# Lectura instantánea desde data/live_state.json + sesión actual
.venv\Scripts\python.exe .agents/skills/smc-liquidity-lens/scripts/market_lens.py --symbol XAUUSD

# Cálculo en vivo desde velas H1/M15/M5 de MetaTrader 5 (PDH/PDL, Asia, POC, FVG, Rango 6h, EMA 9/21/50)
.venv\Scripts\python.exe .agents/skills/smc-liquidity-lens/scripts/market_lens.py --symbol XAUUSD --mode REAL --live

# Alternativa con velas OHLCV vía yfinance si MT5 está cerrado
.venv\Scripts\python.exe .agents/skills/smc-liquidity-lens/scripts/market_lens.py --symbol XAUUSD --yf
```

`--mode DEMO` o `--mode REAL` selecciona la cuenta tanto para la instantánea como para MT5. Si falta una instantánea de esa cuenta, los datos y planes guardados quedan sin cargar.

## Reglas Estratégicas de Precisión (Anti-Trampas)

1. **Filtro Anti-Piso / Anti-Techo (`range_6h.pos_pct` y `dist_ema21_atr`):**
   - **Prohibido VENDER (`SELL`) en suelo:** Vetar ventas cuando `pos_pct < 35%` del rango de 6h o `dist_ema21_atr < -1.5` (en `USOIL` exigir `pos_pct >= 45%`). Esperar siempre retroceso a zona `Premium` / `EMA 21` / `FVG` bajista.
   - **Prohibido COMPRAR (`BUY`) en techo:** Vetar compras cuando `pos_pct > 75%` del rango de 6h o `dist_ema21_atr > +1.6`. Esperar pullback a zona `Discount` / `EMA 21` / `FVG` alcista.
2. **Espacio Limpio hasta el Candado `1:2` (`target_1_to_2`):**
   - Verifica que entre la entrada y `target_1_to_2` **no exista un muro mayor sin perforar** (`PDH`, `PDL`, `Volume POC` o clúster de `FVG` contrarios) cuando el `ADX < 22`.
   - Verifica que el `optimal_sl` **no quede justo delante de un imán obvio de liquidez** (`PDH`/`PDL`/`Asia High-Low`) expuesto a un barrido de stops (*Stop Hunt*).
3. **Estilo de Operación (`WITH_TREND_SWING` vs `COUNTER_TREND_SCALP`):**
   - **A favor de `H1`:** SL estructural hasta `1.65 × ATR_M15`; TP con cobro directo `1:2.05–1:2.10` si `ADX < 28` o hay muro cercano, o `1:2.85–1:3.2` con Candado Real `1:2` + Runner si `ADX >= 28` y pista limpia.
   - **Contra-tendencia `H1` (corto plazo):** SL ceñido (`<= 1.35 × ATR_M15`) y TP intradía realista (`1:2.0–1:2.2`) antes de la media `H1` o `POC`.
4. **Calidad de Sesión:**
   - Máxima prioridad en `LONDRES` y `SOLAPAMIENTO_LON_NY`; en `ASIA` exigir estructura impecable (`ADX >= 22` y rechazo confirmado en `M15`, nunca dojis indecisos).

## Validación de Resultados

- Verifica que el JSON incluya `price_structure` (`range_pos_pct`, `dist_ema21_atr`, `trade_style`, `optimal_sl`, `target_1_to_2`), `ema_fan`, `liquidity_map` y `market_regime`.
- `structure_change` y `spread_atr_pct` se leen del Scout en la instantánea. Con `--live`, `analyze_structure` evalúa la ruptura al cierre M15 y el retesteo en cierres M5, y expresa el spread del tick como porcentaje del ATR M15. Un campo `null` indica que falta el dato.
- En `USOIL` / `USOUSD` / `XTIUSD` / `WTI`: aplicar estrictamente **SOLO VENTA (`SELL`)**.
