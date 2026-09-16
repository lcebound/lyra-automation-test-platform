param(
    [string]$PlatformUrl = "http://127.0.0.1:18080",
    [string]$NodeId = $env:COMPUTERNAME,
    [ValidateRange(1, 100000)]
    [int]$MaxBots = 32
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendRoot = Join-Path $projectRoot "backend"
$python = Join-Path $backendRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Backend virtual environment not found: $python"
}
if (-not $env:LYRA_LOAD_NODE_TOKEN) {
    throw "Set LYRA_LOAD_NODE_TOKEN before starting a remote LoadNode."
}

$env:LYRA_PLATFORM_URL = $PlatformUrl
$env:LYRA_LOAD_NODE_ID = $NodeId
$env:LYRA_LOAD_NODE_MAX_BOTS = [string]$MaxBots

Write-Host "Starting remote LoadNode '$NodeId' for $PlatformUrl (max bots: $MaxBots)..."
Set-Location -LiteralPath $backendRoot
& $python -m app.load_node_agent
