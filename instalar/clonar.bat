@echo off
rem Baixa a Mesa de corte (clipes das lives) do GitHub e instala. So este arquivo basta.
rem Pede login no GitHub (conta com acesso ao projeto) e depois no Claude.
setlocal
set "DEST=%USERPROFILE%\Documents\mesa-de-corte"
set "GIT=%ProgramFiles%\Git\cmd\git.exe"
where git >nul 2>nul && set "GIT=git"
if not "%GIT%"=="git" if not exist "%GIT%" (
  echo Instalando o Git...
  winget install --id Git.Git --exact --silent --accept-package-agreements --accept-source-agreements
)
if exist "%DEST%\.git" (
  echo Ja baixado em %DEST%: atualizando...
  "%GIT%" -C "%DEST%" pull --ff-only
) else (
  echo Baixando o projeto para %DEST% ^(vai abrir o navegador para entrar no GitHub^)...
  "%GIT%" clone https://github.com/alvaropsouza/shorts-tech.git "%DEST%"
)
if not exist "%DEST%\instalar.bat" (
  echo ERRO: nao consegui baixar o projeto. Confira se sua conta do GitHub tem acesso.
  pause
  exit /b 1
)
call "%DEST%\instalar.bat"
