# Abre a Mesa de corte: atualiza (se for um git clone), confere bibliotecas e login no Claude,
# sobe a galeria em segundo plano e abre o navegador. Chamado pelo atalho / iniciar.bat.

[Console]::OutputEncoding = [Text.Encoding]::UTF8  # acentos certos no console
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
            [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + "$env:USERPROFILE\.local\bin"
$vpy = Join-Path $Root '.venv\Scripts\python.exe'
$url = 'http://localhost:8765'

function Up { try { Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 2 | Out-Null; $true } catch { $false } }

if (-not (Test-Path $vpy)) {
    Write-Host 'A instalação não terminou. Rode o instalar.bat primeiro.' -ForegroundColor Red
    Read-Host 'Enter para fechar'; exit 1
}

# já aberta: só mostra
if (Up) { Start-Process $url; exit 0 }

# atualização: git clone com acesso ao repositório recebe a versão nova sozinho
if ((Test-Path '.git') -and (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host 'Procurando atualização...'
    git pull --ff-only -q 2>$null
}

# requirements mudou (versão nova): instala o que falta
$h = (Get-FileHash requirements.txt).Hash
if (-not (Test-Path '.venv\req.hash') -or (Get-Content '.venv\req.hash') -ne $h) {
    Write-Host 'Atualizando bibliotecas...'
    $req = Get-Content requirements.txt
    if (-not (Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match 'NVIDIA' })) {
        $req = $req | Where-Object { $_ -notmatch '^nvidia-' }
    }
    $tmp = Join-Path $env:TEMP 'mesa-requirements.txt'
    $req | Set-Content -Encoding utf8 $tmp
    & $vpy -m pip install -r $tmp -q
    if ($LASTEXITCODE -eq 0) { $h | Set-Content '.venv\req.hash' }
}

# login no Claude (a geração de cortes usa a conta dele)
$st = $null
try { $st = (claude auth status 2>$null | Out-String | ConvertFrom-Json) } catch {}
if (-not ($st -and $st.loggedIn)) {
    Write-Host 'Entre na sua conta do Claude no navegador que vai abrir...' -ForegroundColor Yellow
    claude auth login
}

# sobe a galeria escondida (ela abre o navegador sozinha quando fica pronta)
Start-Process -WindowStyle Hidden -FilePath $vpy -ArgumentList 'pipeline\gallery.py' -WorkingDirectory $Root
for ($i = 0; $i -lt 30 -and -not (Up); $i++) { Start-Sleep -Milliseconds 500 }
if (-not (Up)) {
    Write-Host 'A galeria não abriu. Log em work\.gallery.log' -ForegroundColor Red
    Read-Host 'Enter para fechar'
}
