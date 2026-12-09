@echo off
rem Abre a Mesa de corte (atalho "Clipes 3D TV").
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File "%~dp0instalar\iniciar.ps1"
