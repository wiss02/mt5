@echo off
title Nexus Pro - Terminal Cuantitativo MT5
cd /d "%~dp0"
echo ============================================================
echo   INICIANDO NEXUS PRO EN TU ESCRITORIO WINDOWS (PUERTO 8000)
echo ============================================================
echo.
start "" http://127.0.0.1:8000
".venv\Scripts\python.exe" src\web\app.py --port 8000
pause
