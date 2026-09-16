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
$root = "$projectDrive\tools\visual_ml"
$env:PIP_CACHE_DIR = "$root\cache\pip-ocr"
$env:TMP = "$root\tmp"
$env:TEMP = "$root\tmp"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK = "True"

& "$root\.venv_ocr\Scripts\python.exe" `
    "$projectDrive\scripts\visual_ml\run_ocr_inventory.py" `
    --labels "$projectDrive\data\visual_dataset\labeling_batch_20260907_curated\labels.csv" `
    --dataset "$projectDrive\data\visual_dataset\labeling_batch_20260907_curated" `
    --model-root "$root\models\paddleocr" `
    --output "$root\runs\ocr_v1\ocr_report.json"
