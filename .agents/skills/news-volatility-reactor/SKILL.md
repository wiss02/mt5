---
name: news-volatility-reactor
description: >-
  Usa esta skill antes, durante o inmediatamente después de eventos
  macroeconómicos de alto impacto (CPI, NFP, FOMC, Powell, PCE, GDP, ISM),
  picos del VIX o sesiones de baja liquidez (Asia domingo) para auditar spread,
  velas climáticas y protocolo de absorción post-noticia.
---

# News & Volatility Reactor (Radar Macro, Spreads y Filtro de Clímax)

Audita el impacto de eventos macroeconómicos, picos del `VIX`, ensanchamiento de spreads y calidad de liquidez por sesión antes de comprometer riesgo.

## Herramienta Cuantitativa

Ejecuta [news_radar.py](./scripts/news_radar.py) desde la raíz del repositorio:

```powershell
.venv\Scripts\python.exe .agents/skills/news-volatility-reactor/scripts/news_radar.py
.venv\Scripts\python.exe .agents/skills/news-volatility-reactor/scripts/news_radar.py --symbol XAUUSD
.venv\Scripts\python.exe .agents/skills/news-volatility-reactor/scripts/news_radar.py --offline
```

## Protocolo Institucional de Volatilidad y Sesión

1. **Veto de Vela Climática / Persecución Post-Noticia:**
   - Nunca entrar persiguiendo el cierre de una vela gigante post-noticia cuando `|dist_ema21_atr| > 1.5` o después de una mecha de rechazo contraria de gran tamaño. Esperar absorción y re-testeo de `FVG` o `EMA 21 M15`.
2. **Higiene de Spread (`spread_audit`):**
   - Bloquear entradas a mercado si `spread_status == "ELEVADO"` hasta que el spread normalice respecto al `ATR` intradía.
3. **Rigor por Sesión (`ASIA` vs `LONDRES` / `NY`):**
   - En apertura dominical o sesión `ASIA` de baja liquidez, elevar la exigencia: rechazar rupturas sin `ADX >= 22` o con mechas erráticas de barrido bilateral. Priorizar desplazamientos limpios de `LONDRES` (`03:00–08:00`) y `LONDRES_NY` (`08:00–12:00`).

## Validación de Resultados

- Revisa `calendar_radar` (`status`, `protocol_phase`) y `spread_audit` (`spread_pips`, `spread_status`).
