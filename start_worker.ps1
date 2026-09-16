param(
    [string]$WorkerMode = "external",
    [ValidateRange(2, 64)]
    [int]$WorkerCount = 2,
    [switch]$RemoteDatabase,
    [switch]$Production
)

$ErrorActionPreference = "Stop"
$env:LYRA_PROCESS_ROLE = 'worker'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root "backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Backend virtual environment not found: $python"
}

. (Join-Path $root 'scripts\ensure_mysql.ps1') -Root $root -SkipLocalContainer:$RemoteDatabase
$env:CI_WEBHOOK_SECRET = '12345678'
if ($Production) {
    . (Join-Path $root 'scripts\production_preflight.ps1')
    Test-LyraProductionConfiguration -Role Worker -WorkerCount $WorkerCount
    $env:LYRA_MODE = 'production'
}
$env:LYRA_WORKER_MODE = $WorkerMode
$env:LYRA_EXTERNAL_WORKERS = "$WorkerCount"
Write-Host "Starting $WorkerCount persistent Android/Windows execution workers..."
Set-Location -LiteralPath $backend
& $python -m app.worker
