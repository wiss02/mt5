# 📘 GUÍA MAESTRA DEL SISTEMA DE TRADING MULTI-AGENTE (MT5)
> **Manual Técnico y Operativo de Sincronización entre Antigravity, ChatGPT y el Usuario**  
> *Versión 1.0 - Noviembre 2026*

---

## 🧭 1. Visión General del Proyecto
Este proyecto es una plataforma de **Trading Cuantitativo y Supervisión Multi-Agente** conectada en tiempo real a **MetaTrader 5 (MT5)** en Windows. Integra:
1. **Conexión Dual a MT5:** Soporte nativo para alternar entre cuenta **DEMO** y cuenta **REAL** sin reiniciar procesos.
2. **Control Estricto de Lotaje:** Cálculo matemático milimétrico para arriesgar exactamente el **2% del balance** por trade.
3. **Protección de Ganancias al 1:2:** El Stop Loss no se toca hasta que la operación alcance un ratio de 1 a 2 de beneficio, momento en el cual el SL se mueve para **cubrir ganancias (+1R)** y se deja correr hacia el Take Profit.
4. **Comité de Agentes (Trading Swarm):** 4 agentes especializados (Alcista, Bajista/Crítico, Gestor de Riesgo y Juez) debaten en tiempo real antes de autorizar cualquier operación.
5. **Panel Web de Control (NEXUS):** Servidor HTTP local con Bootstrap y Plotly para supervisar cotizaciones, cuentas, posiciones y debates.

---

## 🖥️ 2. Terminales MT5 Configuradas (Modo Dual)

El conector `src/core/mt5_connector.py` maneja las dos terminales instaladas en tu equipo:

| Entorno | Broker / Servidor | Cuenta (Login) | Moneda | Apalancamiento | Ruta en Windows |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **DEMO** | `Exness-MT5Trial12` | `83132842` | `USD` | 1:2000 | `C:\Program Files\Metatrader-2\terminal64.exe` |
| **REAL** | `VantageMarkets-Live 5` | `36465514` | `USC` (Cent) | 1:500 | `C:\Program Files\MetaTrader 5\terminal64.exe` |

* **Conmutación:** Puedes alternar entre terminales con `connector.switch_account("DEMO")` o `connector.switch_account("REAL")`, o vía web con `POST /api/terminal` enviando `{"mode": "DEMO"}` o `{"mode": "REAL"}`.

---

## 🛡️ 3. Motor de Control de Lotaje (2% Riguroso)

Ubicación: `src/core/risk_calculator.py`

### Fórmula de Dimensionamiento de Posición:
1. **Capital en Riesgo:**  
   $$\text{Riesgo en Dinero} = \text{Balance} \times 0.02$$
2. **Distancia del Stop Loss en Precio:**  
   $$\Delta P = |\text{Precio Entrada} - \text{Stop Loss}|$$
3. **Pérdida por cada 1.0 Lote Estándar:**  
   $$\text{Pérdida por Lote} = \frac{\Delta P}{\text{Tick Size}} \times \text{Tick Value}$$
4. **Lote Calculado:**  
   $$\text{Lote} = \frac{\text{Riesgo en Dinero}}{\text{Pérdida por Lote}}$$
5. **Normalización:** El lote se redondea hacia abajo al paso permitido (`volume_step`, ej. 0.01) y se valida entre `volume_min` y `volume_max`.

> **💡 Compatibilidad Multi-Divisa:**  
> En la cuenta Demo (`USD`), el valor de tick típico es \$1.00.  
> En la cuenta Real (`USC` Cent), el valor de tick es 100.0 USC.  
> El motor consulta directamente a MT5 (`trade_tick_value`) para que el 2% sea **exacto en ambas cuentas sin descuadre**.

> **💡 Resolución Automática de Sufijos:**  
> Si pides `XAUUSD`, el sistema detecta si en el broker se llama `XAUUSD` o `XAUUSD.sc` automáticamente.

---

## 🎯 4. Regla de Oro de Gestión de Trades (1 a 2 y "Dejar Correr")

Ubicación: `src/agents/trade_manager.py`

* **Fase 1 (Inicio del Trade):** El Stop Loss original **no se mueve**. Se le da espacio a la estructura de mercado para respirar.
* **Fase 2 (Disparador 1 a 2):** En el instante en que el beneficio flotante alcanza el ratio **1:2** ($2 \times \text{Riesgo Inicial}$):
  - El Stop Loss se modifica automáticamente en MT5 a **precio de entrada + 1R de ganancia limpia** (asegurando el trade al 100%).
  - La operación queda completamente libre de riesgo con ganancias en el bolsillo.
* **Fase 3 (Dejar Correr):** A partir del 1:2.5, se activa un Trailing Stop dinámico que acompaña el precio para capturar tendencias largas hacia 1:3 o superior.

---

## 🏛️ 5. El Comité de Agentes en Vivo (Consensus Network)

Ubicación: `src/agents/consensus_network.py`

Cuando el sistema escanea un activo, 4 agentes debaten su viabilidad:
1. 🐂 **`BullHunter`:** Busca confluencias de compra, rebotes en EMA 21/50 y momentum RSI.
2. 🐻 **`BearCritic` (Abogado del Diablo):** Cuestiona al alcista, busca techos mayores en H1, trampas de liquidez y spreads abiertos.
3. 🛡️ **`RiskSentinel`:** Verifica el balance, impone el ratio mínimo 1:2 y calcula el lote exacto.
4. ⚖️ **`ChiefArbiter` (Juez):** Pondera los argumentos. Solo autoriza el trade si el **Consenso supera el 75%**.

El debate completo se guarda en:
📁 `data/agent_debate.json` y `data/live_state.json`.

---

## ⚡ 6. Cómo Ejecutar Órdenes Manuales Inteligentes

Ubicación: `src/core/manual_trader.py` y `manual_order.py`

### Desde la Consola:
```powershell
.\.venv\Scripts\python.exe manual_order.py <DEMO|REAL> <SIMBOLO> <BUY|SELL> <STOP_LOSS_PIPS>
```
*Ejemplo:*
```powershell
.\.venv\Scripts\python.exe manual_order.py DEMO EURUSD BUY 20
```
Calcula el lote para arriesgar exactamente el 2% del balance con 20 pips de Stop Loss, envía la orden a MT5 con Take Profit 1:3 y la coloca bajo la tutela del Trade Manager.

### Desde la API Web (para el botón de la interfaz):
Endpoint: `POST http://127.0.0.1:8000/api/manual_trade`  
Body (JSON):
```json
{
  "symbol": "EURUSD",
  "action": "BUY",
  "sl_pips": 20.0,
  "risk_pct": 2.0,
  "tp_ratio": 3.0
}
```

---

## 🌐 7. Comandos Principales para Operar el Sistema

Todos los comandos se corren desde la raíz del proyecto con el entorno virtual activo:

| Acción | Comando |
| :--- | :--- |
| **Iniciar Panel Web (Puerto 8000)** | `.\.venv\Scripts\python.exe src\web\app.py --port 8000` |
| **Ejecutar Ciclo Completo de Agentes** | `.\.venv\Scripts\python.exe run_agents.py` |
| **Probar Debate de Agentes en Vivo** | `.\.venv\Scripts\python.exe test_debate.py` |
| **Probar Conexión Dual MT5** | `.\.venv\Scripts\python.exe test_dual_connection.py` |
| **Colocar Orden Manual al 2%** | `.\.venv\Scripts\python.exe manual_order.py DEMO EURUSD BUY 25` |

---

## 🤝 8. Instrucciones Específicas para ChatGPT (Frontend / Panel)

Si ChatGPT continúa desarrollando el panel web:
1. **Acceso al Servidor:** El servidor ya está corriendo en `http://127.0.0.1:8000`.
2. **Pestaña de Agentes:** Los datos del debate y escaneo se leen desde `GET /api/agents`, el cual devuelve el snapshot de `data/live_state.json` (incluyendo `committee_roster` y los `debates`).
3. **Botón de Orden Manual:** Para agregar el botón de compra/venta manual en el panel web, simplemente haz que envíe una petición `POST /api/manual_trade` con el símbolo y la acción (`BUY` o `SELL`).
4. **Conexión MT5:** El selector de terminal envía `POST /api/terminal` con `{"mode": "DEMO"}` o `{"mode": "REAL"}`.

---

## 📁 9. Estructura Completa de Archivos
```text
plataforma/
├── .venv/                         # Entorno virtual con dependencias
├── data/
│   ├── live_state.json            # Estado maestro para la web
│   ├── agent_debate.json          # Transcripción del debate del comité
│   └── managed_positions.json     # Historial de posiciones protegidas al 1:2
├── src/
│   ├── core/
│   │   ├── __init__.py
│   │   ├── mt5_connector.py       # Conexión dual MT5 (DEMO / REAL)
│   │   ├── risk_calculator.py     # Motor matemático de lotaje al 2%
│   │   └── manual_trader.py       # Ejecutor de órdenes manuales inteligentes
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── scout_agent.py         # Escáner cuantitativo MTF
│   │   ├── consensus_network.py   # Red de debate de 4 agentes
│   │   ├── risk_guardian.py       # Gestor de riesgo y kill-switch
│   │   ├── trade_manager.py       # Protección de ganancias al 1:2 y trailing
│   │   └── brain_agent.py         # Orquestador del sistema
│   └── web/                       # Panel Web NEXUS
│       ├── app.py                 # Servidor HTTP local (puerto 8000)
│       ├── mt5_service.py         # Servicio de lectura de MT5
│       └── static/                # HTML, CSS, JS, Bootstrap
├── run_agents.py                  # Script ejecutor del ciclo de agentes
├── test_debate.py                 # Prueba del debate en directo
├── test_dual_connection.py        # Prueba de conmutación Demo/Real
├── manual_order.py                # Script CLI para órdenes manuales al 2%
├── GUIA_MAESTRA_SISTEMA.md        # [ESTA GUÍA] Manual integral del proyecto
├── PROJECT_STATUS.md              # Resumen técnico de sincronización
└── requirements.txt
```

