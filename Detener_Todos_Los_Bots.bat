@echo off
title Detener Guardian de Bots Nexus
cd /d "%~dp0"
echo Deteniendo el Guardian de Bots y los paneles que lanzo (MetaTrader 5 NO se toca)...
"%~dp0.venv\Scripts\python.exe" -m src.supervisor.guardian --stop
timeout /t 4
