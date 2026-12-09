# Instalador da "Mesa de corte" (clipes de live em 9:16) para Windows.
# Roda a partir da pasta extraída do pacote (ou de um git clone): instala o que falta,
# prepara o Python, baixa os modelos e cria o atalho "Clipes 3D TV" na área de trabalho.
# Pode rodar de novo quantas vezes quiser: pula o que já está pronto.

param([switch]$SemAtalho, [switch]$Auto)  # teste: sem atalho na área de trabalho / sem perguntas
[Console]::OutputEncoding = [Text.Encoding]::UTF8  # acentos certos no console
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
# zip baixado da internet: o Windows marca cada arquivo e barra os .bat/.ps1 depois
Get-ChildItem -Recurse -File | Unblock-File -ErrorAction SilentlyContinue

function Step($t) { Write-Host ''; Write-Host "==> $t" -ForegroundColor Cyan }
function Ok($t) { Write-Host "    ok: $t" -ForegroundColor Green }
function Warn($t) { Write-Host "    atenção: $t" -ForegroundColor Yellow }
function Fail($t) {
    Write-Host ''; Write-Host "ERRO: $t" -ForegroundColor Red
    Write-Host 'Tire um print desta janela e mande para quem te passou o instalador.'
    if (-not $Auto) { Read-Host 'Enter para fechar' }; exit 1
}
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User') + ';' +
                "$env:USERPROFILE\.local\bin"
}
function Have($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Winget-Install($id, $name) {
    Write-Host "    instalando $name..."
    winget install --id $id --exact --silent --accept-package-agreements --accept-source-agreements --scope user 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {  # alguns pacotes só instalam para a máquina toda
        winget install --id $id --exact --silent --accept-package-agreements --accept-source-agreements 2>&1 | Out-Null
    }
    Refresh-Path
}

Write-Host '==============================================' -ForegroundColor Cyan
Write-Host '  Mesa de corte · instalador'                   -ForegroundColor Cyan
Write-Host '  (leva 10-30 min na 1ª vez: baixa ~4 GB)'     -ForegroundColor Cyan
Write-Host '==============================================' -ForegroundColor Cyan

Refresh-Path
if (-not (Have 'winget')) {
    Fail 'o Windows não tem o winget (Instalador de Aplicativos). Atualize o "Instalador de Aplicativos" pela Microsoft Store e rode de novo.'
}

# ---------------------------------------------------------------- programas
Step 'Programas'
if (-not (Have 'git')) { Winget-Install 'Git.Git' 'Git (o Claude Code precisa)' }
if (Have 'git') { Ok 'Git' } else { Fail 'não consegui instalar o Git' }

if (-not (Have 'ffmpeg')) { Winget-Install 'Gyan.FFmpeg' 'FFmpeg (vídeo)' }
if (Have 'ffmpeg') { Ok 'FFmpeg' } else { Fail 'não consegui instalar o FFmpeg' }

if (-not (Have 'deno')) { Winget-Install 'DenoLand.Deno' 'Deno (o YouTube exige para baixar)' }
if (Have 'deno') { Ok 'Deno' } else { Fail 'não consegui instalar o Deno' }

$py = $null
if (Have 'py') { try { py -3.14 -c "print(1)" *> $null; if ($LASTEXITCODE -eq 0) { $py = 'py' } } catch {} }
if (-not $py) {
    Winget-Install 'Python.Python.3.14' 'Python 3.14'
    if (Have 'py') { py -3.14 -c "print(1)" *> $null; if ($LASTEXITCODE -eq 0) { $py = 'py' } }
}
if (-not $py) { Fail 'não consegui instalar o Python 3.14' }
Ok 'Python 3.14'

if (-not (Have 'claude')) {
    Write-Host '    instalando o Claude Code (instalador oficial da Anthropic)...'
    Invoke-RestMethod https://claude.ai/install.ps1 | Invoke-Expression
    Refresh-Path
}
if (Have 'claude') { Ok "Claude Code $(claude --version)" } else { Fail 'não consegui instalar o Claude Code' }

# ---------------------------------------------------------------- placa de vídeo
Step 'Placa de vídeo'
$gpu = Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match 'NVIDIA' } | Select-Object -First 1
if ($gpu) { Ok "$($gpu.Name): transcrição e render rápidos" }
else { Warn 'sem placa NVIDIA: funciona, mas a transcrição de uma live longa pode levar 1-3 h (roda sozinha)' }

# ---------------------------------------------------------------- Python do projeto
Step 'Bibliotecas Python (a parte mais demorada)'
if (-not (Test-Path '.venv\Scripts\python.exe')) { py -3.14 -m venv .venv }
$vpy = Join-Path $Root '.venv\Scripts\python.exe'
& $vpy -m pip install --upgrade pip -q
$req = Get-Content requirements.txt
if (-not $gpu) { $req = $req | Where-Object { $_ -notmatch '^nvidia-' } }  # bibliotecas CUDA: só com NVIDIA
$tmpReq = Join-Path $env:TEMP 'mesa-requirements.txt'
$req | Set-Content -Encoding utf8 $tmpReq
& $vpy -m pip install -r $tmpReq -q
if ($LASTEXITCODE -ne 0) { Fail 'falhou instalando as bibliotecas Python (veja a mensagem acima)' }
(Get-FileHash requirements.txt).Hash | Set-Content '.venv\req.hash'
Ok 'bibliotecas instaladas'

# ---------------------------------------------------------------- modelos
Step 'Modelos (transcrição ~1,6 GB, rosto, fonte das legendas)'
$env:HF_HUB_DISABLE_XET = '1'
& $vpy -c "from faster_whisper import download_model; download_model('large-v3-turbo'); print('whisper ok')"
if ($LASTEXITCODE -ne 0) { Warn 'o modelo de transcrição não baixou agora; ele baixa sozinho no primeiro uso' }
& $vpy -c "import sys; sys.path.insert(0, 'pipeline'); import render; render.ensure_assets(); print('rosto e fonte ok')"
if ($LASTEXITCODE -ne 0) { Warn 'modelo de rosto/fonte não baixou agora; baixa sozinho no primeiro render' }

# ---------------------------------------------------------------- configuração inicial
Step 'Configuração'
if (-not (Test-Path 'discover.json')) {
    Copy-Item 'instalar\perfil-3dtv.json' 'discover.json'
    Ok 'perfil "3D TV (Tibia)" criado'
} else { Ok 'configuração já existe (mantida)' }

# ---------------------------------------------------------------- atalho
if (-not $SemAtalho) {
Step 'Atalho na área de trabalho'
$desk = [Environment]::GetFolderPath('Desktop')
$sh = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desk 'Clipes 3D TV.lnk'))
$sh.TargetPath = Join-Path $Root 'iniciar.bat'
$sh.WorkingDirectory = $Root
$sh.WindowStyle = 7  # minimizado
$ico = Join-Path $Root 'instalar\mesa.ico'
if (Test-Path $ico) { $sh.IconLocation = $ico }
$sh.Description = 'Abre a Mesa de corte (clipes das lives)'
$sh.Save()
Ok 'atalho "Clipes 3D TV" criado'
}

# ---------------------------------------------------------------- login no Claude
Step 'Login no Claude (sua conta Pro ou Max)'
$st = $null
try { $st = (claude auth status 2>$null | Out-String | ConvertFrom-Json) } catch {}
if ($st -and $st.loggedIn) { Ok 'já está logado' }
else {
    Write-Host '    Vai abrir o navegador para você entrar na sua conta do Claude.'
    Write-Host '    Entre, autorize e volte para esta janela.'
    if (-not $Auto) { claude auth login }
    try { $st = (claude auth status 2>$null | Out-String | ConvertFrom-Json) } catch {}
    if ($st -and $st.loggedIn) { Ok 'logado' } else { Warn 'login não confirmado: o atalho pede de novo quando abrir' }
}

Write-Host ''
Write-Host '==============================================' -ForegroundColor Green
Write-Host '  Pronto! Abra pelo atalho "Clipes 3D TV".'     -ForegroundColor Green
Write-Host '==============================================' -ForegroundColor Green
if ($Auto) { exit 0 }
$go = Read-Host 'Abrir agora? (S/n)'
if ($go -notmatch '^[nN]') { Start-Process (Join-Path $Root 'iniciar.bat') -WorkingDirectory $Root }
