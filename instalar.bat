@echo off
rem Instala a Mesa de corte (clipes das lives). Pode rodar de novo: pula o que ja esta pronto.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar\instalar.ps1"
