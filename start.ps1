param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8002,
    [switch]$OpenBrowser,
    [switch]$ExistingOnly
)

$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Project environment missing. Run .\setup.ps1 first.'
}

$browserJob = $null
if ($OpenBrowser) {
    $instance = & $python -c 'import hashlib, pathlib, sys; print(hashlib.sha256(str(pathlib.Path(sys.argv[1]).resolve()).lower().encode()).hexdigest())' $PSScriptRoot
    if ($LASTEXITCODE -ne 0) { throw 'Could not identify the project environment.' }
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    $ports = $Port..([Math]::Min(65535, $Port + 19))
    foreach ($occupied in ($ports | Where-Object { $_ -in $listeners.Port })) {
        $url = "http://127.0.0.1:$occupied"
        try { $health = Invoke-RestMethod "$url/health" -TimeoutSec 1 } catch { continue }
        if ($instance -and $health.instance -eq $instance) {
            Write-Host "  Service already running: $url/docs"
            Start-Process "$url/docs"
            return
        }
    }
    if ($ExistingOnly) { throw 'Another window is preparing this project. Wait for it to open the workbench.' }
    $Port = $ports | Where-Object { $_ -notin $listeners.Port } | Select-Object -First 1
    if (-not $Port) { throw 'No free port in the launcher port range.' }
    $browserJob = Start-Job -ArgumentList $Port, $instance -ScriptBlock {
        param($listenPort, $expectedInstance)
        $base = "http://127.0.0.1:$listenPort"
        for ($attempt = 0; $attempt -lt 120; $attempt++) {
            try { $health = Invoke-RestMethod "$base/health" -TimeoutSec 1 } catch { $health = $null }
            if ($health.status -eq 'ok' -and $health.instance -eq $expectedInstance) {
                Start-Process "$base/docs"
                return
            }
            Start-Sleep -Milliseconds 500
        }
    }
    Write-Host "  Waiting for http://127.0.0.1:$Port/docs"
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
    if ($browserJob) { Remove-Job -Job $browserJob -Force }
}
