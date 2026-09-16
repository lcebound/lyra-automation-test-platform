param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$backend = Join-Path $root "backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    $python = "python"
}

function Invoke-Step {
    param(
        [string]$Name,
        [scriptblock]$Command
    )

    Write-Host ""
    Write-Host "== $Name ==" -ForegroundColor Cyan
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
}

Invoke-Step "Python import and syntax check" {
    Push-Location -LiteralPath $root
    try {
        & $python -m compileall -q backend\app LyraTestAgent
    } finally {
        Pop-Location
    }
}

if (-not $SkipTests) {
    Invoke-Step "Unified Python test suite" {
        Push-Location -LiteralPath $root
        try {
            & $python -m pytest -q
        } finally {
            Pop-Location
        }
    }
}

Write-Host ""
Write-Host "All checks passed." -ForegroundColor Green
