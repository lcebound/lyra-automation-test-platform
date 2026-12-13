param([switch]$RemoteDatabase)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root 'backend'
$env:PYTHONPATH = "$root;$backend;$env:PYTHONPATH"
. (Join-Path $root 'scripts\ensure_mysql.ps1') -Root $root -SkipLocalContainer:$RemoteDatabase
Set-Location -LiteralPath $backend
& (Join-Path $backend '.venv\Scripts\python.exe') -m app.performance_consumer
