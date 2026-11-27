$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$venv = Join-Path $project '.venv'
$python = Join-Path $venv 'Scripts/python.exe'

function Test-Python311OrNewer([string]$Executable, [string[]]$PrefixArgs = @()) {
    if (-not (Test-Path -LiteralPath $Executable)) { return $false }
    & $Executable @PrefixArgs -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
    return $LASTEXITCODE -eq 0
}

if (-not (Test-Path -LiteralPath $python)) {
    $basePython = $null
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        foreach ($version in @('3.12', '3.11')) {
            & $launcher.Source "-$version" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                $basePython = @($launcher.Source, "-$version")
                break
            }
        }
    }

    if (-not $basePython) {
        $systemPython = Get-Command python -ErrorAction SilentlyContinue
        if ($systemPython -and (Test-Python311OrNewer $systemPython.Source)) {
            $basePython = @($systemPython.Source)
        }
    }

    if (-not $basePython) {
        $bundledPython = Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
        if (Test-Python311OrNewer $bundledPython) {
            $basePython = @($bundledPython)
        }
    }

    if (-not $basePython) {
        throw 'Python 3.11 or newer is required. Install it from python.org, then run this script again.'
    }

    $baseExecutable = $basePython[0]
    $baseArguments = @($basePython | Select-Object -Skip 1)
    & $baseExecutable @baseArguments -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the project virtual environment.' }
}

if (-not (Test-Python311OrNewer $python)) {
    throw 'The existing .venv does not use Python 3.11 or newer. Move it aside and run setup.ps1 again.'
}

if (-not (Test-Path -LiteralPath (Join-Path $project '.env'))) {
    Copy-Item -LiteralPath (Join-Path $project '.env.example') -Destination (Join-Path $project '.env')
}

& $python -m pip install -r (Join-Path $project 'requirements.lock.txt')
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
& $python -m pip check
if ($LASTEXITCODE -ne 0) { throw 'The project environment has conflicting dependencies.' }
Write-Output "Environment ready: $python"
