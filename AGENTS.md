# Reglas Innegociables de la Mesa Cuantitativa Nexus (Always-On)

Estas reglas aplican permanentemente a todos los agentes, subagentes y modelos (`Gemini 4`, `Claude 5.5`, `Orchestrator`, `QuantCoach`) que operen sobre este proyecto:

1. **Doble Cerradura de Riesgo (`2.0%` Estricto):**
   - El cálculo final de lotaje, Stop Loss mínimo y validación de capital pertenece siempre al motor determinista Python (`src/core/risk_calculator.py` y `src/agents/risk_guardian.py`). Ningún modelo LLM calcula lotajes "de memoria".
   - Nunca exceder el **2.0% del balance** por operación, adaptándose automáticamente a cuentas `USD` (Exness DEMO) y `USC` Centavo (Vantage REAL).
2. **Petróleo (`USOIL` / `XTIUSD` / `USOUSD` / `WTI`) = SOLO VENTA:**
   - Prohibición absoluta de proponer, aprobar o ejecutar órdenes `BUY` en Petróleo. Buscar exclusivamente ventas (`SELL`) en rechazo de techo (*Upthrust* / resistencia) con confluencia macro/noticias.
3. **Gestión Limpia Sin Parciales, Cobro Directo `1:2` y Candado Real `1:2` + Runner `M5`:**
   - **Prohibición de Parciales Prematuros:** Eliminado cualquier escalón parcial intermedio (`+0.55R`) o Break-Even prematuro (`+0.85R`) que corte operaciones ganadoras en migajas antes del `1:2`.
   - **Fase 0 (`< +1.35R`, o `< +1.15R` en contra-tendencia):** Dejar respirar el SL estructural inicial sin tocarlo.
   - **Fase 1 (`>= +1.35R`, o `>= +1.15R` en contra-tendencia):** Subir/bajar el SL a **Break-Even limpio (`+0.12R` cubriendo spread)** únicamente como seguro para impedir que un trade casi ganador termine en `-1.0R`.
   - **Fase 2 (`>= 1:2` / `2.0R`):**
     - **En mercado normal (`ADX < 28` o muro cercano):** Cobro directo del **100% de la posición en `1:2.05` – `1:2.10`** en efectivo.
     - **En tendencia fuerte limpia (`ADX >= 28`):** Activar el **Candado Real `1:2`** asegurando **`+1.65R`** al tocar `2.0R`, clavando **`+2.00R` (`1:2` exacto asegurado)** al pasar de `+2.35R` y expandiendo el TP dinámicamente con swings `M5 + ATR` para capturar `1:3+` y `1:4+`.
   - **Entradas Anti-Piso / Anti-Techo:** Prohibido vender en el tercio inferior del rango de 6h (`< 35%`, y en `USOIL` exigir `>= 45%` / rechazo de techo) o comprar en el tercio superior (`> 75%`). Las entradas contra-tendencia H1 usan SL más ceñido y cobro directo (`1:2.0` a `1:2.15`).
4. **Oro (`XAUUSD`) Sin Prohibiciones Rígidas por Noticias:**
   - Nunca vetar automáticamente el Oro solo porque exista volatilidad, movimiento del `DXY` o noticias. Analizar la estructura real `Precio A → Precio B`, abanico `EMA 9/21/50`, liquidez (`PDH/PDL`, `FVG`) y operar a favor del impulso real.
5. **Escudo de Correlación USD:**
   - No abrir más de **2 operaciones simultáneas** que dependan de la misma dirección del dólar estadounidense (ej. vender `EURUSD`, `GBPUSD` y `XAUUSD` al mismo tiempo).
6. **Respeto Total a las Ventanas de MT5 del Usuario:**
   - Jamás ejecutar `taskkill` sobre `terminal64.exe` ni lanzar terminales MT5 ocultos en escritorios aislados. Conectar únicamente sobre instancias ya visibles o lanzadas en el escritorio `Default`.
7. **Resiliencia de Cuota (Fallback Automático Anthropic → Gemini):**
   - Si un modelo de Anthropic (`Claude Opus 5.5` o `Claude Sonnet 5.5`) reporta límite de cuota o indisponibilidad, consultar `src/core/ai_profiles.py` y sustituirlo automáticamente por el siguiente modelo de la cadena de respaldo (`Gemini 4 Neon` / `Gemini 4 Argon`) manteniendo intacto el rol adversarial de *Abogado del Diablo*, sin detener jamás el sistema.
8. **Idioma y Claridad:**
   - Todas las comunicaciones en la Sala de Mando y reportes al operador deben estar en **español claro** indicando qué agente y qué modelo emitieron cada argumento.

## Mapa de los 5 Paneles y Bots del Proyecto (`Iniciar_Todos_Los_Bots.bat`)
- **`8090` (`src/supervisor/guardian.py` · `Iniciar_Todos_Los_Bots.bat` / `Detener_Todos_Los_Bots.bat`):** Guardián de Bots. Lanza los 6 paneles desacoplados, guarda sus registros en `logs/bots/*.log`, los relanza solos si se caen o se cuelgan y mantiene Windows despierto. Nunca toca `terminal64.exe` ni cambia DEMO/REAL ni el Auto-Trade. Al auto-acoplarse a MT5, un bot solo restaura el Auto-Trade si la cuenta visible es del mismo tipo (DEMO/REAL) con que se dejó activado; el modo se deduce del `trade_mode` real de la cuenta del broker.
- **`8000` (`src/web/app.py` · `Magic #998877` · `Abrir_Nexus.bat`):** Sala Principal Multi-Activo Nexus Pro con Comité CLI (`Claude Opus 5.5` + `Gemini 4 Carbon/Neon`) y las 6 Skills.
- **`8010` (`scripts/radar_secundario.py` · `Abrir_Radar_Secundario.bat`):** Radar Secundario de Spreads e Investigación (solo lectura desde `8000`).
- **`8020` (`src/hft/web_app.py` · `Magic #998899` · `Abrir_Nexus_HFT.bat`):** Bot Alta Frecuencia Exclusivo Oro (`XAUUSD`) con selector en caliente `v1 (5 Hz)`, `v2 (H4 · 5 Hz)` y `v3 (Apex Quantum · 20 Hz)`.
- **`8030` (`src/macro_sniper/web_app.py` · `Magic #998910` · `Abrir_Bot_Macro_Oro.bat`):** Bot Francotirador Macro Lead-Lag Exclusivo Oro (`Canasta DXY Sintética ICE MT5 / DXY Directo + US10Y/USDJPY + VIX`).
- **`8040` (`src/v4_pro/web_app.py` · `Magic #998920` · `Abrir_Bot_v4_Pro_Oro.bat`):** Bot `v4+ Quantum Math Pro` Exclusivo Oro (`Filtro de Kalman 2D + Exponente de Hurst + Probabilidad Primera Pasada de Kolmogorov + Muros $10/$50 + Kelly <= 2%`).
- **`8050` (`src/bybit_desk/web_app.py` · `Abrir_Nexus_Bybit.bat`):** Sala Independiente **Nexus Bybit v5** Futuros Perpetuos USDT 24/7 (`Libro de Órdenes Real Nivel 2 + Filtro Anti-Acumulación Hurst + Enjambre IA de Emboscadas >= 85% + Doble Cerradura <= 2.0% c/comisiones + Modo Espejo $40/$100`).
