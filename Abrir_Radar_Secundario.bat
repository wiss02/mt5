@echo off
cd /d "%~dp0"
start "" http://127.0.0.1:8010
".venv\Scripts\python.exe" scripts\radar_secundario.py
