param([switch]$Full)

$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$venv = Join-Path $project '.venv'
$python = Join-Path $venv 'Scripts/python.exe'

$pythonCheck = if ($Full) {
    'import platform, sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) and platform.machine().lower() == ''amd64'' and sys.maxsize > 2**32 else 1)'
} else {
    'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
}

function Test-ProjectPython([string]$Executable, [string[]]$PrefixArgs = @()) {
    if (-not (Test-Path -LiteralPath $Executable)) { return $false }
    try {
        & $Executable @PrefixArgs -c $pythonCheck 2>$null
        return $LASTEXITCODE -eq 0
    } catch { return $false }
}

Write-Host '[1/4] Checking Python and .venv...'
if (-not (Test-Path -LiteralPath $python)) {
    $basePython = $null
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        foreach ($version in @('3.12', '3.11', '3.13')) {
            if (Test-ProjectPython $launcher.Source @("-$version")) {
                $basePython = @($launcher.Source, "-$version")
                break
            }
        }
    }

    if (-not $basePython) {
        $systemPython = Get-Command python -ErrorAction SilentlyContinue
        if ($systemPython -and $systemPython.Source -notlike '*\Microsoft\WindowsApps\*' -and (Test-ProjectPython $systemPython.Source)) {
            $basePython = @($systemPython.Source)
        }
    }

    if (-not $basePython) {
        $bundledPython = Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
        if (Test-ProjectPython $bundledPython) {
            $basePython = @($bundledPython)
        }
    }

    if (-not $basePython) {
        throw 'Install Python 3.12 (64-bit) from python.org. Enable the Python Launcher or Add Python to PATH, then run again.'
    }

    $baseExecutable = $basePython[0]
    $baseArguments = @($basePython | Select-Object -Skip 1)
    Write-Host '  Creating .venv...'
    & $baseExecutable @baseArguments -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the project virtual environment.' }
}

if (-not (Test-ProjectPython $python)) {
    throw 'The existing .venv is broken or incompatible. Rename it to .venv-backup, install Python 3.12 (64-bit), and run again.'
}
Write-Host '  Using project .venv.'

if (-not (Test-Path -LiteralPath (Join-Path $project '.env'))) {
    Copy-Item -LiteralPath (Join-Path $project '.env.example') -Destination (Join-Path $project '.env')
}

Write-Host '[2/4] Checking project dependencies...'
$requirements = @('requirements.lock.txt')
if ($Full) { $requirements += @('requirements-asr.txt', 'requirements-semantic.txt') }
$requirements = @($requirements | ForEach-Object { Join-Path $project $_ })
$manifest = ($requirements | ForEach-Object { (Get-FileHash -LiteralPath $_).Hash }) -join ':'
$stamp = Join-Path $venv 'installed-requirements.txt'

function Get-DependencyState {
    $packages = & $python -m pip freeze --all --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the dependencies in .venv.' }
    (@($manifest) + $packages) -join "`n"
}

$installed = Get-DependencyState
if ((Test-Path -LiteralPath $stamp) -and (Get-Content -LiteralPath $stamp -Raw).TrimEnd() -eq $installed) {
    Write-Host '  Reusing installed dependencies.'
} else {
    $requirementArgs = foreach ($file in $requirements) { '-r'; $file }
    & $python -m pip install --disable-pip-version-check @requirementArgs
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the pip output and your network, then run again.' }
    & $python -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'The project environment has conflicting dependencies.' }
    Set-Content -LiteralPath $stamp -Value (Get-DependencyState) -Encoding UTF8
}
