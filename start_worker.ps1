param(
    [string]$WorkerMode = "external",
    [ValidateRange(1, 1024)]
    [int]$WorkerCount = 2,
    [switch]$RemoteDatabase,
    [ValidateSet('central', 'poll')]
    [string]$DispatchMode = 'central',
    [switch]$Production
)

$ErrorActionPreference = "Stop"
$env:LYRA_PROCESS_ROLE = 'worker'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root "backend"
$env:PYTHONPATH = "$root;$backend;$env:PYTHONPATH"
$python = Join-Path $backend ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Backend virtual environment not found: $python"
}

. (Join-Path $root 'scripts\ensure_mysql.ps1') -Root $root -SkipLocalContainer:$RemoteDatabase
$env:LYRA_EXECUTION_DISPATCH = $DispatchMode
if ($Production) {
    . (Join-Path $root 'scripts\production_preflight.ps1')
    Test-LyraProductionConfiguration -Role Worker -WorkerCount $WorkerCount
    $env:LYRA_MODE = 'production'
}
$env:LYRA_WORKER_MODE = $WorkerMode
$env:LYRA_EXTERNAL_WORKERS = "$WorkerCount"
Write-Host "Starting Windows node with $WorkerCount execution slots ($DispatchMode dispatch)..."
Set-Location -LiteralPath $backend
& $python -m app.worker
