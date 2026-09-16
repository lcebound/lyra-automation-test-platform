param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 18080,
    [switch]$Production
)

$ErrorActionPreference = "Stop"
$env:LYRA_PROCESS_ROLE = 'api'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root "backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"

function Test-BackendPortBindable([string]$Address, [int]$CandidatePort) {
    $candidateAddress = switch ($Address) {
        "0.0.0.0" { [System.Net.IPAddress]::Any; break }
        "::" { [System.Net.IPAddress]::IPv6Any; break }
        "localhost" { [System.Net.IPAddress]::Loopback; break }
        default {
            $parsedAddress = $null
            if ([System.Net.IPAddress]::TryParse($Address, [ref]$parsedAddress)) {
                $parsedAddress
            } else {
                [System.Net.Dns]::GetHostAddresses($Address) | Select-Object -First 1
            }
        }
    }
    $probe = [System.Net.Sockets.TcpListener]::new($candidateAddress, $CandidatePort)
    try {
        $probe.Start()
        return $true
    } catch {
        return $false
    } finally {
        try { $probe.Stop() } catch { }
    }
}

if (-not (Test-Path -LiteralPath $backend)) {
    throw "Backend directory not found: $backend"
}

if (-not (Test-Path -LiteralPath $python)) {
    throw "Backend virtual environment not found: $python"
}

$dependencyProbe = @'
import importlib.util
modules = ('fastapi', 'uvicorn', 'pydantic', 'yaml', 'sqlalchemy', 'pymysql', 'PIL')
missing = [name for name in modules if importlib.util.find_spec(name) is None]
if missing:
    print(','.join(missing))
    raise SystemExit(1)
'@
$missingDependencies = & $python -c $dependencyProbe
if ($LASTEXITCODE -ne 0) {
    Write-Host "Backend dependencies are incomplete ($missingDependencies). Synchronizing requirements..."
    & $python -m pip install --disable-pip-version-check -r (Join-Path $backend 'requirements.txt')
    if ($LASTEXITCODE -ne 0) {
        throw 'Backend dependency installation failed. Check Python package index/network access and retry.'
    }
}

. (Join-Path $root 'scripts\ensure_mysql.ps1') -Root $root
$env:CI_WEBHOOK_SECRET = '12345678'
if ($Production) {
    . (Join-Path $root 'scripts\production_preflight.ps1')
    $env:LYRA_WORKER_MODE = 'external'
    $env:LYRA_MODE = 'production'
    Test-LyraProductionConfiguration -Role Backend -HostAddress $HostAddress
}

Write-Host "Checking database schema and SQLite migration..."
& $python (Join-Path $root 'scripts\migrate_sqlite_to_mysql.py') `
    --platform-db (Join-Path $root 'data\platform.db') `
    --agent-db (Join-Path $root 'LyraTestAgent\generated\state\agent_tasks.sqlite3') `
    --skip-if-applied
if ($LASTEXITCODE -ne 0) {
    throw 'Database migration or verification failed. The backend was not started.'
}

$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1

if ($listener) {
    $probeHost = if ($HostAddress -in @("0.0.0.0", "::")) { "127.0.0.1" } else { $HostAddress }
    $existingBackend = $false
    try {
        $health = Invoke-WebRequest -UseBasicParsing -Uri "http://$probeHost`:$Port/api/health" -TimeoutSec 2
        $existingBackend = $health.StatusCode -eq 200
    } catch {
        $existingBackend = $false
    }
    if ($existingBackend) {
        Write-Host "Backend is already running on port $Port (process $($listener.OwningProcess))."
        Write-Host "Open: http://$probeHost`:$Port/ui/"
        exit 0
    }
    throw "Fixed backend port $Port is used by another process ($($listener.OwningProcess)). Stop that process before starting the platform."
}

if (-not (Test-BackendPortBindable $HostAddress $Port)) {
    throw "Fixed backend port $Port cannot be bound. It may be reserved by Windows; run 'netsh interface ipv4 show excludedportrange protocol=tcp' to verify."
}

Write-Host "Starting backend..."
Write-Host "Open: http://$HostAddress`:$Port/ui/"
Write-Host "Docs: http://$HostAddress`:$Port/docs"
$env:LYRA_BACKEND_PORT = [string]$Port
Write-Host "CI webhook: fixed HMAC secret compatibility enabled"
if ($HostAddress -notin @("127.0.0.1", "localhost", "::1") -and -not $env:LYRA_API_TOKEN) {
    throw "LYRA_API_TOKEN must be configured when exposing the backend beyond localhost."
}
if ($env:LYRA_API_TOKEN) {
    Write-Host "API authentication: enabled"
} else {
    Write-Host "API authentication: disabled (localhost only)"
}
Write-Host ""

Set-Location -LiteralPath $backend
& $python -m uvicorn app.main:app --host $HostAddress --port $Port
