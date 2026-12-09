@echo off
title Inicio automatico del Guardian de Bots Nexus
cd /d "%~dp0"
echo Creando acceso directo en la carpeta Inicio de Windows para que el Guardian
echo arranque solo al iniciar sesion (los bots se acoplan a MT5 cuando abras tu ventana).
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Startup')+'\Guardian Bots Nexus.lnk');" ^
  "$s.TargetPath='%~dp0.venv\Scripts\pythonw.exe';" ^
  "$s.Arguments='-m src.supervisor.guardian';" ^
  "$s.WorkingDirectory='%~dp0';" ^
  "$s.Description='Guardian de Bots Nexus (8090)';" ^
  "$s.Save(); Write-Host 'Listo: acceso directo creado en' ([Environment]::GetFolderPath('Startup'))"
echo Para quitarlo usa Quitar_Inicio_Automatico.bat
pause
