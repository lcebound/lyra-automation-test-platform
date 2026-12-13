function Assert-StrongSecret([string]$Name, [string]$Value) {
    if (-not $Value -or $Value.Length -lt 32 -or $Value -match 'replace-with|12345678') {
        throw "$Name must be configured with at least 32 non-placeholder characters."
    }
}

function Test-LyraProductionConfiguration(
    [ValidateSet('Backend', 'Worker')]
    [string]$Role,
    [string]$HostAddress = '127.0.0.1',
    [int]$WorkerCount = 2
) {
    if (-not $env:DATABASE_URL -or $env:DATABASE_URL -notmatch '^mysql\+pymysql://') {
        throw 'Production requires a mysql+pymysql DATABASE_URL pointing at the primary/HA endpoint.'
    }
    if (-not $env:LYRA_ARTIFACT_ROOT -or -not [IO.Path]::IsPathRooted($env:LYRA_ARTIFACT_ROOT)) {
        throw 'Production requires an absolute LYRA_ARTIFACT_ROOT shared by the API and execution nodes.'
    }
    if (-not (Test-Path -LiteralPath $env:LYRA_ARTIFACT_ROOT -PathType Container)) {
        throw "LYRA_ARTIFACT_ROOT is not accessible: $($env:LYRA_ARTIFACT_ROOT)"
    }
    if ($Role -eq 'Backend') {
        Assert-StrongSecret 'LYRA_API_TOKEN' $env:LYRA_API_TOKEN
        Assert-StrongSecret 'LYRA_ADMIN_TOKEN' $env:LYRA_ADMIN_TOKEN
        Assert-StrongSecret 'LYRA_WORKER_TOKEN' $env:LYRA_WORKER_TOKEN
        Assert-StrongSecret 'LYRA_REPLAY_BRIDGE_CLIENT_TOKEN' $env:LYRA_REPLAY_BRIDGE_CLIENT_TOKEN
        Assert-StrongSecret 'CI_WEBHOOK_SECRET' $env:CI_WEBHOOK_SECRET
        if ($env:LYRA_API_TOKEN -eq $env:LYRA_ADMIN_TOKEN) {
            throw 'LYRA_API_TOKEN and LYRA_ADMIN_TOKEN must be different.'
        }
        if ($env:LYRA_WORKER_TOKEN -in @($env:LYRA_API_TOKEN, $env:LYRA_ADMIN_TOKEN)) {
            throw 'LYRA_WORKER_TOKEN must be different from API and Admin tokens.'
        }
        if ($env:LYRA_REPLAY_BRIDGE_CLIENT_TOKEN -in @($env:LYRA_API_TOKEN, $env:LYRA_ADMIN_TOKEN, $env:LYRA_WORKER_TOKEN)) {
            throw 'LYRA_REPLAY_BRIDGE_CLIENT_TOKEN must be a separate scoped credential.'
        }
        if ($env:LYRA_WORKER_MODE -ne 'external') {
            throw 'Production control-plane instances must use LYRA_WORKER_MODE=external.'
        }
    } else {
        Assert-StrongSecret 'LYRA_WORKER_TOKEN' $env:LYRA_WORKER_TOKEN
        Assert-StrongSecret 'LYRA_REPLAY_BRIDGE_CLIENT_TOKEN' $env:LYRA_REPLAY_BRIDGE_CLIENT_TOKEN
        if (-not $env:LYRA_REPLAY_BRIDGE_CONTROL_URL -or
            $env:LYRA_REPLAY_BRIDGE_CONTROL_URL -notmatch '^https?://[^/]+') {
            throw 'Production workers require an absolute LYRA_REPLAY_BRIDGE_CONTROL_URL.'
        }
        if (-not $env:LYRA_NODE_ID) {
            throw 'Production workers require a stable, unique LYRA_NODE_ID.'
        }
        if ($WorkerCount -lt 1) {
            throw 'Production workers require at least one execution slot.'
        }
        if ($WorkerCount -lt 2 -and $env:LYRA_EXECUTION_DISPATCH -ne 'central') {
            throw 'Production workers require at least two slots so coordinator jobs cannot starve executors.'
        }
    }
    Write-Host "Production preflight passed for $Role."
}
