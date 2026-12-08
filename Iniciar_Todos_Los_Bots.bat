@echo off
title Lanzador Maestro Nexus + Escuadron Oro (8000, 8010, 8020, 8030, 8040)
cd /d "%~dp0"
echo ======================================================================
echo   INICIANDO LOS 5 PANELES INDEPENDIENTES DE ANTIGRAVITY
echo   8000: Sala Principal Nexus
echo   8010: Radar Secundario
echo   8020: Robot Rapido HFT Oro (v3 · 20 Hz)
echo   8030: Robot Espia del Dolar (Lead-Lag DXY + US10Y)
echo   8040: Robot v4+ Matematico (Kalman + Hurst + Kolmogorov)
echo ======================================================================
echo.

powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -WindowStyle Minimized -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList 'src\web\app.py --port 8000' -WorkingDirectory '%~dp0' }"
powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 8010 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -WindowStyle Minimized -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList 'scripts\radar_secundario.py' -WorkingDirectory '%~dp0' }"
powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 8020 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -WindowStyle Minimized -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList 'src\hft\web_app.py --port 8020' -WorkingDirectory '%~dp0' }"
powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 8030 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -WindowStyle Minimized -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList 'src\macro_sniper\web_app.py --port 8030' -WorkingDirectory '%~dp0' }"
powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 8040 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -WindowStyle Minimized -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList 'src\v4_pro\web_app.py --port 8040' -WorkingDirectory '%~dp0' }"
powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 8050 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -WindowStyle Minimized -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList 'src\bybit_desk\web_app.py --port 8050 --auto' -WorkingDirectory '%~dp0' }"

echo.
echo Listo: los 5 paneles estan corriendo de forma independiente en segundo plano.
timeout /t 4
