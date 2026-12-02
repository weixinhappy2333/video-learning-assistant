$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

try {
    $lock = [IO.File]::Open((Join-Path $PSScriptRoot '.launch.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
} catch [IO.IOException] {
    $lock = $null
}
try {
    if (-not $lock) {
        & (Join-Path $PSScriptRoot 'start.ps1') -OpenBrowser -ExistingOnly
        return
    }
    & (Join-Path $PSScriptRoot 'setup.ps1') -Full
    Write-Host '[3/4] Preparing Whisper and BGE...'
    & '.\.venv\Scripts\python.exe' -B local_models.py
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Model preparation stopped. You can retry it from the workbench.' }
    Write-Host '[4/4] Starting the local service...'
    & (Join-Path $PSScriptRoot 'start.ps1') -OpenBrowser
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
} finally {
    if ($lock) { $lock.Dispose() }
}
