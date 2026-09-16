$ErrorActionPreference = "Stop"
$physicalProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$projectDrive = "V:"
$mapping = subst | Where-Object { $_ -like "$projectDrive*" }
if (-not $mapping) {
    subst $projectDrive $physicalProjectRoot
} elseif (
    -not (Test-Path "$projectDrive\pyproject.toml") -or
    (Get-FileHash "$projectDrive\pyproject.toml").Hash -ne (Get-FileHash (Join-Path $physicalProjectRoot "pyproject.toml")).Hash
) {
    throw "$projectDrive is already mapped to another location"
}
$projectRoot = "$projectDrive\"
$runtimeRoot = Join-Path $projectRoot "tools\visual_ml"
$env:PIP_CACHE_DIR = Join-Path $runtimeRoot "cache\pip"
$env:TMP = Join-Path $runtimeRoot "tmp"
$env:TEMP = Join-Path $runtimeRoot "tmp"
$env:TORCH_HOME = Join-Path $runtimeRoot "models\torch"
$env:HF_HOME = Join-Path $runtimeRoot "models\huggingface"
$env:XDG_CACHE_HOME = Join-Path $runtimeRoot "cache"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"

& (Join-Path $runtimeRoot ".venv\Scripts\python.exe") `
    (Join-Path $projectRoot "scripts\visual_ml\train_patchcore.py") `
    --dataset (Join-Path $runtimeRoot "dataset_v1") `
    --output (Join-Path $runtimeRoot "runs\patchcore_v1")
