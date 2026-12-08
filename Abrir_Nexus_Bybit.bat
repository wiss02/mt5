@echo off
title Nexus Bybit v5 · Enjambre IA Emboscadas y Libro Nivel 2 (Puerto 8050)
cd /d "%~dp0"
echo ======================================================================
echo   INICIANDO NEXUS BYBIT V5 (PUERTO 8050)
echo   Libro de Ordenes Real Nivel 2 + Enjambre IA Emboscadas + Candado 1:2
echo ======================================================================
start "" "http://127.0.0.1:8050"
.\.venv\Scripts\python.exe src\bybit_desk\web_app.py --port 8050 --auto
pause
