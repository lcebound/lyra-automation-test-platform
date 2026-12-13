param([string]$HostAddress='127.0.0.1', [ValidateRange(1,65535)][int]$Port=18081)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $MyInvocation.MyCommand.Path
# Load .env without starting database containers; gateway holds only live connections.
$envPath=Join-Path $root '.env'
if (Test-Path -LiteralPath $envPath) {
    foreach ($line in [IO.File]::ReadAllLines($envPath)) {
        $trimmed=$line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#') -or -not $trimmed.Contains('=')) { continue }
        $parts=$trimmed.Split('=',2)
        if (-not [Environment]::GetEnvironmentVariable($parts[0].Trim(),'Process')) {
            [Environment]::SetEnvironmentVariable($parts[0].Trim(),$parts[1].Trim(),'Process')
        }
    }
}
$backend=Join-Path $root 'backend'
$env:PYTHONPATH="$backend;$root;$env:PYTHONPATH"
Set-Location -LiteralPath $backend
& (Join-Path $backend '.venv\Scripts\python.exe') -m uvicorn app.replay_gateway:create_app --factory --host $HostAddress --port $Port --workers 1 --ws-max-size 1048576 --ws-max-queue 16
