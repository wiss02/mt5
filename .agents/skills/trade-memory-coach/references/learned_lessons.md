# Memoria Viva de Operaciones y Lecciones Aprendidas (Auto-Actualizado)

- **Última actualización:** `2026-12-04 10:44:25`
- **Perfil DEMO (`USD`):** `60` cerradas (`26G / 33P`, Acierto `43.3%`, Neto: **`-93.39 USD`**)
- **Perfil REAL (`USC` Centavo):** `14` cerradas (`1G / 1P`, Acierto `7.1%`, Neto: **`-64.43 USC`**)

## Rendimiento Histórico por Activo (Perfil DEMO · USD)

| Activo | Trades | Ganadas | Perdidas | Win Rate | Beneficio Neto |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `USTEC` | 10 | 6 | 4 | 60.0% | `+509.88 USD` |
| `XAUUSD` | 14 | 6 | 7 | 42.9% | `+394.57 USD` |
| `EURUSD` | 2 | 1 | 1 | 50.0% | `-49.58 USD` |
| `USOIL` | 2 | 0 | 2 | 0.0% | `-219.45 USD` |
| `GBPUSD` | 8 | 4 | 4 | 50.0% | `-225.64 USD` |
| `BTCUSD` | 14 | 5 | 9 | 35.7% | `-230.97 USD` |
| `USDJPY` | 10 | 4 | 6 | 40.0% | `-272.20 USD` |

## Rendimiento Histórico por Activo (Perfil REAL · USC)

| Activo | Trades | Ganadas | Perdidas | Win Rate | Beneficio Neto |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `USDJPY.sc` | 2 | 0 | 0 | 0.0% | `+38.28 USC` |
| `USOUSD.sc` | 2 | 1 | 0 | 50.0% | `+19.20 USC` |
| `BTCUSD.sc` | 5 | 0 | 0 | 0.0% | `-16.71 USC` |
| `XAUUSD.sc` | 3 | 0 | 0 | 0.0% | `-35.60 USC` |
| `GBPUSD.sc` | 2 | 0 | 1 | 0.0% | `-69.60 USC` |

## Lecciones Activas del Entrenador (`QuantCoach`)

- **[WARN · BTCUSD.SC · BREAKEVEN]** En BTCUSD.sc SELL (REAL), un cierre de +9.21 USC es un BE de ganancia mínima y no una victoria 1:2. Mueve el SL a BE solo tras +1.35R con cierre M15 a favor, colócalo en Entrada − 1.5×(spread+comisión+swap) y registra BREAKEVEN solo si |profit| es menor que 0.1R. Vende solo con range_6h.pos_pct >= 35%, dist_ema21_atr >= -1.4, cupo SHORT_USD < 2 y riesgo <= 2.0%. Exige TP libre de 2.0–2.15R con cobro íntegro y sin parciales (Runner solo si ADX >= 28).
- **[HIGH · GBPUSD.SC · LOSS_SL]** En REAL, con el neto en -73.64 USC y un win rate de 7.7%, no abras otro GBPUSD SELL hasta confirmar un cierre M15 bajo la EMA 21 con ADX >= 18 y sin ninguna posición SHORT_USD abierta, porque el stop completo del 2% (-49.80 USC) se come casi todo el capital recuperable. Coloca el SL estructural más allá del swing M15 con buffer de ATR y ajusta el lote para que el riesgo sea <= 2.0%, sin estrechar el SL para aumentar el lote, y exige un TP libre de 2.0–2.15R con cobro íntegro y sin parciales (Runner solo si ADX >= 28).
- **[HIGH · XAUUSD.SC · BREAKEVEN]** En XAUUSD SELL (REAL), un cierre con profit < 0 (-16.39 USC) se registra como LOSS y no como BREAKEVEN. Mueve el SL a BE solo tras +1.0R con cierre M15 a favor y colócalo en Entrada − 1.5×(spread+comisión+swap), por debajo de la entrada en un SELL. Si no cubres ese costo, deja el SL estructural por ATR. Solo vende con range_6h.pos_pct >= 35%, dist_ema21_atr >= -1.4 y cupo SHORT_USD < 2, con riesgo <= 2.0% y cobro íntegro en 2.0–2.15R sin parciales (Runner solo si ADX >= 28).
- **[WARN · USDJPY.SC · BREAKEVEN]** En USDJPY BUY (REAL), no muevas el SL a BE antes de +1.35R con cierre M15 a favor. Al hacerlo, ponlo en Entrada + 1.5×(spread+comisión+swap) para que el BE no sea de pérdida ni de ganancia mínima, y solo entra con range_6h.pos_pct <= 75%, dist_ema21_atr <= 1.5 y cupo LONG_USD < 2. Mantén riesgo <= 2.0% y cobra el 100% en 2.0–2.15R sin parciales (Runner solo si ADX >= 28).
- **[HIGH · XAUUSD.SC · BREAKEVEN]** En XAUUSD BUY, un cierre 'BE' con -20.78 USC es una pérdida real, así que no lo registres como BREAKEVEN. Solo mueve el SL a BE tras +1.0R con cierre M15 a favor y colócalo en Entrada + 1.5×(spread+comisión+swap), por encima de la entrada en un BUY. Si no cubres ese costo, deja el SL estructural por ATR. Tras 2 cierres BE o negativos seguidos, no recompres hasta una vela M15 de rechazo en EMA 21, FVG o POC con range_6h.pos_pct <= 75% y dist_ema21_atr <= 1.5, riesgo <= 2.0%, cupo LONG_USD < 2 y cobro íntegro en 2.0–2.15R sin parciales.
- **[HIGH · GBPUSD · LOSS_SL]** En GBPUSD SELL, no vendas contra la EMA 50 H1 ni con posiciones SHORT_USD ya abiertas: exige EMA 9/21/50 bajista, range_6h.pos_pct >= 35% y dist_ema21_atr >= -1.4, además de una vela M15 de rechazo en EMA 21, FVG o POC. Mantén riesgo <= 2.0%, cupo SHORT_USD < 2 y cobro íntegro en 2.0–2.15R sin parciales. Tras este SL no reabras en el mismo nivel hasta que haya una nueva vela M15 de rechazo (Runner solo si ADX >= 28).
- **[WARN · BTCUSD.SC · BREAKEVEN]** En BTCUSD SELL, el cierre 'BE' dio -20.95 USC, peor que el -12.47 anterior, así que el costo real de spread, comisión y slippage supera el BE teórico. No muevas el SL a BE antes de +1.0R con cierre M15 a favor, y si lo haces coloca el SL en Entrada − 1.5×(spread+comisión+swap), o deja el SL estructural por ATR si no cubres ese costo. Tras 2 cierres BE o negativos seguidos, no reabras BTCUSD SELL hasta una vela M15 de rechazo en EMA 21, FVG o POC con range_6h.pos_pct >= 35%, riesgo <= 2.0%, cupo SHORT_USD < 2 y cobro íntegro en 2.0–2.15R sin parciales.
- **[WARN · BTCUSD.SC · BREAKEVEN]** En BTCUSD SELL, el BE no es 'cero': el cierre dio -12.47 USC, así que al pasar a BE (solo tras +1.0R con cierre M15 a favor) coloca el SL en Entrada − (spread + comisión + swap), es decir, por debajo de la entrada en un SELL. Si no puedes cubrir esos costos, deja el SL estructural original. Mantén riesgo <= 2.0%, cupo SHORT_USD < 2 y cobro íntegro en 2.0–2.15R sin parciales (Candado 1:2; Runner solo si ADX >= 28).
- **[WARN · XAUUSD.SC · BREAKEVEN]** En XAUUSD BUY, si un trade cierra en BE con ganancia menor a 0.3R (+1.57 USC), no muevas el SL a Break-Even antes de +1.0R con cierre M15 que confirme continuación alcista, y no recompres en el mismo nivel hasta ver una nueva vela M15 de rechazo en EMA 21, POC o FVG con range_6h.pos_pct <= 75% y dist_ema21_atr <= 1.5. Mantén riesgo <= 2.0%, cupo LONG_USD < 2 y cobro íntegro en 2.0–2.15R sin parciales (Candado 1:2; Runner solo si ADX >= 28).
- **[INFO · USOUSD.SC · WIN_LOCK]** En USOUSD SELL, tras un cierre WIN_LOCK (+36.36 USC), repite el patrón solo si el nuevo setup vuelve a cumplir range_6h.pos_pct >= 45% o rechazo confirmado en techo/FVG bajista/EMA 21, con EMA 9/21/50 bajista y SL por ATR. No revendas en el mismo nivel sin una nueva vela M15 de rechazo, con riesgo <= 2.0%, cupo SHORT_USD < 2 y cobro íntegro en 2.0–2.15R sin parciales (Candado 1:2; Runner solo si ADX >= 28).
- **[WARN · BTCUSD.SC · BREAKEVEN]** En BTCUSD SELL, si un trade cierra en BE con ganancia menor a 0.3R (+20.08 USC), no vuelvas a vender en el mismo nivel hasta que una vela M15 cierre bajo el último mínimo de swing y haya rechazo claro en EMA 21, FVG o POC. Permite solo 1 reintento por setup, con riesgo <= 2.0%, cupo SHORT_USD < 2 y cobro íntegro en 2.0–2.15R sin parciales (Candado 1:2 + Runner solo si ADX >= 28).
- **[WARN · USDJPY.SC · BREAKEVEN]** En USDJPY BUY, no muevas el SL a Break-Even antes de +1.0R con cierre M15 que confirme continuación alcista, porque un BE prematuro dejó solo +18.72 USC y no cobró el objetivo. Antes de comprar exige range_6h.pos_pct <= 75%, dist_ema21_atr <= 1.5, precio sobre la EMA 50 H1, cupo LONG_USD < 2, riesgo <= 2.0% y recorrido libre de PDH/POC/FVG hacia 2.0–2.15R sin parciales (Candado 1:2 + Runner solo si ADX >= 28).
- **[WARN · USOUSD.SC · BREAKEVEN]** En USOUSD SELL (solo venta), no muevas el SL a Break-Even antes de +1.0R con cierre M15 que confirme continuación bajista, porque un BE prematuro cerró en -17.16 USC. Antes de vender exige range_6h.pos_pct >= 45% o rechazo confirmado de techo/FVG bajista/EMA 21, cupo SHORT_USD < 2, riesgo <= 2.0% y cobro íntegro en 2.0–2.15R sin parciales (Candado 1:2 + Runner solo si ADX >= 28).
- **[WARN · BTCUSD.SC · BREAKEVEN]** En BTCUSD SELL, no muevas el SL a Break-Even antes de +1.0R con cierre M15 que confirme continuación bajista. Antes de vender exige range_6h.pos_pct >= 35%, dist_ema21_atr >= -1.4, precio bajo la EMA 50 H1, cupo SHORT_USD < 2 y recorrido libre de PDL/POC/FVG hacia 2.0–2.15R sin parciales, con riesgo <= 2.0%.
- **[WARN · GBPUSD.SC · BREAKEVEN]** En GBPUSD SELL, si el trade llega a Break-Even o cierra con una pérdida pequeña (-19.8 USC), no muevas el SL a BE antes de que el precio avance al menos +1.0R con cierre M15 que confirme continuación bajista. Antes de abrir otra venta exige range_6h.pos_pct >= 35%, dist_ema21_atr >= -1.4, cupo SHORT_USD < 2, ADX >= 18 y cobro íntegro en 2.0–2.15R sin parciales, con riesgo <= 2.0%.
