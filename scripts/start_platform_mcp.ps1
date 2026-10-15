param(
    [string]$Root = (Split-Path -Parent $PSScriptRoot),
    [string]$BackendUrl = 'http://127.0.0.1:18080',
    [ValidateRange(1, 65535)]
    [int]$Port = 8010,
    [string]$ProjectId = $env:PLATFORM_PROJECT_ID,
    [string]$PythonPath = $env:LYRA_MCP_PYTHON,
    [string]$RuntimeDirectory = ''
)

$ErrorActionPreference = 'Stop'
$mcpRoot = Join-Path $Root 'integrations/platform-mcp'
if (-not $RuntimeDirectory) { $RuntimeDirectory = Join-Path $Root 'data/platform-mcp' }
if (-not (Test-Path -LiteralPath (Join-Path $mcpRoot 'src/platform_mcp/server.py'))) {
    throw 'Lyra MCP source directory is missing.'
}
if (-not $ProjectId) { $ProjectId = $env:AGENT_DEFAULT_PROJECT_ID }
if (-not $ProjectId) { $ProjectId = 'default' }

if (-not $PythonPath) {
    $PythonPath = Join-Path $mcpRoot '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $PythonPath)) {
        $bootstrapPython = Join-Path $Root 'backend/.venv/Scripts/python.exe'
        if (-not (Test-Path -LiteralPath $bootstrapPython)) {
            throw 'Backend Python is missing; create the backend environment first.'
        }
        Write-Host 'Creating the separate Lyra MCP Python environment...'
        & $bootstrapPython -m venv (Join-Path $mcpRoot '.venv') | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'Lyra MCP environment creation failed.' }
    }
}
if (-not (Test-Path -LiteralPath $PythonPath)) { throw 'Lyra MCP Python executable is missing.' }
$dependencyProbe = @'
import importlib.util
raise SystemExit(0 if all(importlib.util.find_spec(n) for n in ('mcp', 'httpx', 'httpx2', 'pydantic')) else 1)
'@
& $PythonPath -c $dependencyProbe
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Installing Lyra MCP dependencies in its own environment...'
    & $PythonPath -m pip install --disable-pip-version-check -r (Join-Path $mcpRoot 'requirements.lock') | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Lyra MCP dependency installation failed.' }
}

$previousPythonPath = $env:PYTHONPATH
try {
    $mcpSource = Join-Path $mcpRoot 'src'
    $env:PYTHONPATH = if ($previousPythonPath) {
        "$mcpSource$([IO.Path]::PathSeparator)$previousPythonPath"
    } else { $mcpSource }
    # Credentials remain in the environment, never in subprocess arguments or output.
    $output = & $PythonPath -m platform_mcp.launcher `
        --backend-url $BackendUrl --port $Port --project $ProjectId `
        --runtime-dir $RuntimeDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Lyra MCP startup failed.' }
    $state = $output | ConvertFrom-Json
    $verb = if ($state.reused) { 'Reusing' } else { 'Started' }
    Write-Host "$verb Lyra MCP: $($state.endpoint) (process $($state.pid))."
    return $state
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
