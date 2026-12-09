@echo off
title Quitar inicio automatico del Guardian de Bots Nexus
powershell -NoProfile -Command "$p=[Environment]::GetFolderPath('Startup')+'\Guardian Bots Nexus.lnk'; if (Test-Path $p) { Remove-Item $p; Write-Host 'Inicio automatico eliminado.' } else { Write-Host 'No estaba instalado.' }"
pause
