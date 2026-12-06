@echo off
title Nexus HFT Gold Turbo - Exclusivo Oro (XAUUSD)
cd /d "%~dp0"
echo ============================================================
echo   INICIANDO NEXUS HFT GOLD TURBO (PUERTO 8020 · SOLO ORO)
echo ============================================================
echo.
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8020'"
".venv\Scripts\python.exe" src\hft\web_app.py --port 8020
pause
