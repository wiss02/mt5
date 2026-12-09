@echo off
title Lanzador Maestro Nexus - Guardian de Bots (8090)
cd /d "%~dp0"
echo ======================================================================
echo   GUARDIAN DE BOTS NEXUS (8090) - arranque independiente y auto-reinicio
echo   8000: Sala Principal Nexus        8030: Francotirador Macro Oro
echo   8010: Radar Secundario            8040: v4+ Quantum Math Pro
echo   8020: HFT Oro (v1/v2/v3)          8050: Nexus Bybit v5
echo ----------------------------------------------------------------------
echo   - Si un bot se cae o se cuelga, el Guardian lo relanza solo.
echo   - Los registros quedan en logs\bots\*.log
echo   - Windows no se suspende mientras el Guardian este activo.
echo   - Nunca toca tus ventanas de MetaTrader 5 ni cambia DEMO/REAL.
echo ======================================================================
echo.

if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo [ERROR] No se encontro .venv\Scripts\pythonw.exe
  pause
  exit /b 1
)

start "" "%~dp0.venv\Scripts\pythonw.exe" -m src.supervisor.guardian
timeout /t 8 /nobreak >nul
start "" http://127.0.0.1:8090
echo Listo: el Guardian esta vigilando los 6 paneles. Tablero: http://127.0.0.1:8090
echo Para apagar todo usa Detener_Todos_Los_Bots.bat
timeout /t 5
