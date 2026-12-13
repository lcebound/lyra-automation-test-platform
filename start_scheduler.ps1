param([switch]$RemoteDatabase)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PYTHONPATH = "$root;$(Join-Path $root 'backend');$env:PYTHONPATH"
. (Join-Path $root 'scripts\ensure_mysql.ps1') -Root $root -SkipLocalContainer:$RemoteDatabase
$env:LYRA_EXECUTION_DISPATCH = 'central'
$env:LYRA_WORKER_MODE = 'external'
$env:LYRA_PROCESS_ROLE = 'scheduler'
Set-Location -LiteralPath (Join-Path $root 'backend')
& (Join-Path $root 'backend/.venv/Scripts/python.exe') -m app.scheduler
