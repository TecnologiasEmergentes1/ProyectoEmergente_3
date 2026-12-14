# Demo con una base nueva (demo.db): abre el servidor y el simulador en dos ventanas.
#   .\demo.ps1           niveles fijos para mostrar la ruta (--demo)
#   .\demo.ps1 -Rapido   llenado acelerado (--rapido)
param([switch]$Rapido)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

if (-not (Test-Path '.\.venv\Scripts\Activate.ps1')) {
    Write-Error 'No existe .venv. Crealo siguiendo la seccion "Preparacion" del README.'
}

if (Test-Path '.\demo.db') {
    try {
        Remove-Item '.\demo.db'
    } catch {
        Write-Error 'No se pudo borrar demo.db: cerra antes el servidor de la demo anterior.'
    }
}

$modo = if ($Rapido) { '--rapido' } else { '--demo' }
$activar = '.\.venv\Scripts\Activate.ps1'

function Abrir-Ventana([string]$comando) {
    Start-Process powershell.exe -WorkingDirectory $PSScriptRoot `
        -ArgumentList '-NoExit', '-Command', "$activar; $comando"
}

# DB_PATH se define solo en la ventana del servidor; esta terminal no cambia.
Abrir-Ventana "`$env:DB_PATH='demo.db'; python -m backend.main"
Abrir-Ventana "python -m simulador.simulador $modo"

Write-Host "Demo iniciada ($modo). En cada ventana: Ctrl+C para detener, 'exit' para cerrarla."
