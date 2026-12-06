@echo off
title Nexus Gold Macro Sniper - Lead-Lag DXY + US10Y + VIX (Puerto 8030)
cd /d "%~dp0"
echo ======================================================================
echo   INICIANDO BOT FRANCOTIRADOR MACRO ORO (PUERTO 8030 · SOLO XAUUSD)
echo   Radar Lead-Lag en Vivo: Canasta DXY Sintetica MT5 + US10Y + VIX
echo ======================================================================
echo.
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8030'"
".venv\Scripts\python.exe" src\macro_sniper\web_app.py --port 8030
pause
