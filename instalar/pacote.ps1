# Gera o pacote para mandar ao streamer: só o código (o que o git conhece, versionado ou novo),
# sem seus dados: nada de work/, output/, cookies, .env, discover.json (perfis e canais seus).
#   powershell -ExecutionPolicy Bypass -File instalar\pacote.ps1
# Saída: dist\mesa-de-corte-AAAA-MM-DD.zip  →  ele extrai e roda instalar.bat.
# Atualizar: mande um zip novo; ele extrai por cima da pasta antiga e abre pelo atalho
# (vídeos, cortes e configuração dele ficam).

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$skip = '^(discover\.json|discover\.themes-backup\.json|\.playwright-mcp/|\.vscode/|docs/|dist/)'
$files = git ls-files -co --exclude-standard | Where-Object { $_ -notmatch $skip -and (Test-Path $_) }

$stage = Join-Path $env:TEMP "mesa-pacote-$(Get-Random)"
$dst = Join-Path $stage 'mesa-de-corte'
foreach ($f in $files) {
    $to = Join-Path $dst $f
    New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
    Copy-Item $f $to
}
New-Item -ItemType Directory -Force dist | Out-Null
$zip = Join-Path $Root "dist\mesa-de-corte-$(Get-Date -Format yyyy-MM-dd).zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $dst -DestinationPath $zip
Remove-Item -Recurse -Force $stage
$mb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "Pacote: $zip ($mb MB, $($files.Count) arquivos)"
