$ErrorActionPreference = "Stop"
$physicalProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$projectDrive = "V:"
$mapping = subst | Where-Object { $_ -like "$projectDrive*" }
if (-not $mapping) {
    subst $projectDrive $physicalProjectRoot
}
$python = "$projectDrive\tools\visual_ml\.venv\Scripts\python.exe"
$runtime = "$projectDrive\tools\visual_ml"
$manifest = "$projectDrive\data\visual_dataset\labeling_batch_20260907_curated\training_manifest.json"

& $python "$projectDrive\scripts\visual_ml\calibrate_device_thresholds.py" `
    --training-manifest $manifest `
    --patchcore-report "$runtime\runs\patchcore_v1\experiment_report.json" `
    --output "$runtime\runs\calibration_v1\device_thresholds.json"

& $python "$projectDrive\scripts\visual_ml\evaluate_acceptance.py" `
    --policy "$runtime\acceptance_policy.json" `
    --training-manifest $manifest `
    --patchcore-report "$runtime\runs\patchcore_v1\experiment_report.json" `
    --ocr-report "$runtime\runs\ocr_v1\ocr_report.json" `
    --output "$runtime\runs\acceptance_v1\acceptance_report.json"
