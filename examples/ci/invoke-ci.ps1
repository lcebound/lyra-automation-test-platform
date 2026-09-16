param(
    [string]$ApiBase = "http://127.0.0.1:18080",
    [Parameter(Mandatory = $true)][string]$ExternalId,
    [Parameter(Mandatory = $true)][string]$ApkPath,
    [Parameter(Mandatory = $true)][string]$DeviceId,
    [string[]]$CaseIds = @(),
    [string]$Provider = "generic",
    [string]$Repository = "",
    [string]$Branch = "",
    [string]$CommitSha = "",
    [string]$Author = "",
    [string]$PackageName = "com.YourCompany.LyraStarterGame",
    [string]$TestPlan = "android-smoke",
    [string]$WebhookSecret = "12345678",
    [int]$TimeoutSeconds = 1800
)

$ErrorActionPreference = "Stop"
$resolvedApk = (Resolve-Path -LiteralPath $ApkPath).Path
$sha256 = (Get-FileHash -LiteralPath $resolvedApk -Algorithm SHA256).Hash.ToLowerInvariant()
$payload = [ordered]@{
    provider = $Provider
    external_id = $ExternalId
    repository = $Repository
    branch = $Branch
    commit_sha = $CommitSha
    author = $Author
    artifact = [ordered]@{
        path = $resolvedApk
        build_number = $ExternalId
        sha256 = $sha256
    }
    test_plan = $TestPlan
    case_ids = $CaseIds
    device_id = $DeviceId
    package_name = $PackageName
    performance_tool = "csv_profiler"
    install_policy = "replace"
    deploy_artifact = $true
    execute = $true
    timeout_seconds = $TimeoutSeconds
    quality_gate = [ordered]@{
        max_failed_cases = 0
        max_skipped_cases = 0
        minimum_pass_rate = 100
        require_tests = $true
    }
}
$json = $payload | ConvertTo-Json -Depth 8 -Compress
$headers = @{}
$endpoint = "$ApiBase/api/ci/pipelines"
if ($WebhookSecret) {
    $hmac = [System.Security.Cryptography.HMACSHA256]::new(
        [System.Text.Encoding]::UTF8.GetBytes($WebhookSecret)
    )
    try {
        $signature = [BitConverter]::ToString(
            $hmac.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($json))
        ).Replace("-", "").ToLowerInvariant()
    } finally {
        $hmac.Dispose()
    }
    $headers["X-CI-Signature"] = "sha256=$signature"
    $endpoint = "$ApiBase/api/ci/webhook"
}

$pipeline = Invoke-RestMethod -Method Post -Uri $endpoint -Headers $headers `
    -ContentType "application/json; charset=utf-8" -Body $json
Write-Host "CI pipeline created: $($pipeline.id)"

$deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds + 60)
do {
    Start-Sleep -Seconds 3
    $pipeline = Invoke-RestMethod -Uri "$ApiBase/api/ci/pipelines/$($pipeline.id)"
    Write-Host "[$($pipeline.status)] $($pipeline.summary)"
    if ([DateTime]::UtcNow -gt $deadline) {
        throw "Timed out waiting for CI pipeline $($pipeline.id)"
    }
} while ($pipeline.status -in @("queued", "running"))

$reportPath = Join-Path $PWD "ci-junit-$ExternalId.xml"
Invoke-WebRequest -Uri "$ApiBase/api/ci/pipelines/$($pipeline.id)/junit.xml" -OutFile $reportPath
Write-Host "JUnit report: $reportPath"

if ($pipeline.status -ne "passed") {
    Write-Error "CI quality gate did not pass: $($pipeline.status) / $($pipeline.summary)"
    exit 1
}

Write-Host "CI quality gate passed."
