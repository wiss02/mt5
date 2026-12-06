@echo off
title Nexus Gold v4+ Institutional Pro - Reconstruido y Blindado (Puerto 8040)
cd /d "%~dp0"
echo ======================================================================
echo   INICIANDO NEXUS GOLD v4+ INSTITUTIONAL PRO (PUERTO 8040 · SOLO ORO)
echo   Flujo Bid/Ask + Aceleracion + Muros $10 + Piramide Riesgo Cero
echo ======================================================================
echo.
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8040'"
".venv\Scripts\python.exe" src\v4_pro\web_app.py --port 8040
pause
