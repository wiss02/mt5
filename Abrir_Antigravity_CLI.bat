@echo off
title Antigravity CLI - Nexus MT5
cd /d "c:\Users\wilso\OneDrive\Desktop\plataforma"
echo ============================================================
echo   ANTIGRAVITY CLI (agy) - PROYECTO NEXUS MT5
echo   Comandos utiles dentro del CLI:
echo     /model   -^> Ver y cambiar entre los modelos disponibles
echo     /help    -^> Ver todos los comandos
echo     /exit    -^> Salir del CLI
echo ============================================================
echo.
if exist "%LOCALAPPDATA%\agy\bin\agy.exe" (
    "%LOCALAPPDATA%\agy\bin\agy.exe"
) else (
    "%USERPROFILE%\.gemini\bin\agy.exe"
)
pause
