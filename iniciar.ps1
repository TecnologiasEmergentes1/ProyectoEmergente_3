# Arranca el servidor con la base normal (la del .env). Ctrl+C para detenerlo.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

if (-not (Test-Path '.\.venv\Scripts\Activate.ps1')) {
    Write-Error 'No existe .venv. Crealo siguiendo la seccion "Preparacion" del README.'
}
. '.\.venv\Scripts\Activate.ps1'

# Por si en esta terminal quedo definida la base de la demo.
Remove-Item Env:DB_PATH -ErrorAction SilentlyContinue

python -m backend.main
