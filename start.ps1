param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8002
)

$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Project environment missing. Run .\setup.ps1 first.'
}

$env:PYTHONDONTWRITEBYTECODE = '1'
Push-Location $PSScriptRoot
try {
    & $python -m uvicorn app:app --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) {
        throw 'Server startup failed. Check the error above or use another port.'
    }
} finally {
    Pop-Location
}
