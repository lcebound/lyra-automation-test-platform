param(
    [string]$Root = (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)),
    [int]$ReadyTimeoutSeconds = 120,
    [switch]$SkipLocalContainer
)

$ErrorActionPreference = "Stop"

function New-HexSecret([int]$ByteCount = 32) {
    $bytes = New-Object byte[] $ByteCount
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $random.GetBytes($bytes)
    } finally {
        $random.Dispose()
    }
    return ([BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}

function Import-DotEnv([string]$Path) {
    foreach ($line in [IO.File]::ReadAllLines($Path)) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#') -or -not $trimmed.Contains('=')) {
            continue
        }
        $parts = $trimmed.Split('=', 2)
        $name = $parts[0].Trim()
        if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) {
            [Environment]::SetEnvironmentVariable($name, $parts[1].Trim(), 'Process')
        }
    }
}

function Test-LocalPortAvailable([int]$Port) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
    try {
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        try { $listener.Stop() } catch { }
    }
}

function Test-LocalPortReachable([int]$Port, [int]$TimeoutMilliseconds = 1000) {
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $connect = $client.ConnectAsync([Net.IPAddress]::Loopback, $Port)
        if (-not $connect.Wait($TimeoutMilliseconds)) {
            return $false
        }
        return $client.Connected
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Test-DockerEngineReady([int]$TimeoutMilliseconds = 5000) {
    try {
        $dockerCommand = Get-Command docker -ErrorAction Stop
        $startInfo = [Diagnostics.ProcessStartInfo]::new()
        $startInfo.FileName = $dockerCommand.Source
        $startInfo.Arguments = 'info --format "{{.ServerVersion}}"'
        $startInfo.UseShellExecute = $false
        $startInfo.CreateNoWindow = $true
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
        $process = [Diagnostics.Process]::Start($startInfo)
        if (-not $process.WaitForExit($TimeoutMilliseconds)) {
            try { $process.Kill($true) } catch { }
            return $false
        }
        return $process.ExitCode -eq 0
    } catch {
        return $false
    } finally {
        if ($process) { $process.Dispose() }
    }
}

function Set-DotEnvValue([string]$Path, [string]$Name, [string]$Value) {
    $lines = [Collections.Generic.List[string]]::new()
    $replaced = $false
    foreach ($line in [IO.File]::ReadAllLines($Path)) {
        if ($line -match "^$([Regex]::Escape($Name))=") {
            $lines.Add("$Name=$Value")
            $replaced = $true
        } else {
            $lines.Add($line)
        }
    }
    if (-not $replaced) {
        $lines.Add("$Name=$Value")
    }
    [IO.File]::WriteAllLines($Path, $lines, [Text.UTF8Encoding]::new($false))
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
}

$envPath = Join-Path $Root '.env'
if (-not (Test-Path -LiteralPath $envPath)) {
    $rootPassword = New-HexSecret
    $userPassword = New-HexSecret
    $lines = @(
        "MYSQL_ROOT_PASSWORD=$rootPassword",
        'MYSQL_DATABASE=game_test_platform',
        'MYSQL_USER=tester',
        "MYSQL_PASSWORD=$userPassword",
        'MYSQL_PORT=3306',
        "DATABASE_URL=mysql+pymysql://tester:$userPassword@127.0.0.1:3306/game_test_platform?charset=utf8mb4"
    )
    [IO.File]::WriteAllLines($envPath, $lines, [Text.UTF8Encoding]::new($false))
    Write-Host "Created local MySQL configuration: $envPath"
}

Import-DotEnv $envPath
$requiredSettings = if ($SkipLocalContainer) { @('DATABASE_URL') } else { @('MYSQL_ROOT_PASSWORD', 'MYSQL_DATABASE', 'MYSQL_USER', 'MYSQL_PASSWORD', 'DATABASE_URL') }
foreach ($required in $requiredSettings) {
    if (-not [Environment]::GetEnvironmentVariable($required, 'Process')) {
        throw "Missing $required in $envPath"
    }
}

if ($SkipLocalContainer) {
    Write-Host 'Using the configured remote MySQL control plane; local Docker startup skipped.'
    return
}

# Compose validates every service, including RabbitMQ, when starting only MySQL.
# Upgrade existing local configurations without changing their database credentials.
if (-not $env:CI_WEBHOOK_SECRET -or $env:CI_WEBHOOK_SECRET -like 'replace-with-*') {
    Set-DotEnvValue $envPath 'CI_WEBHOOK_SECRET' (New-HexSecret)
    Write-Host "Added a generated local CI webhook secret to $envPath"
}
if (-not $env:RABBITMQ_PASSWORD) {
    Set-DotEnvValue $envPath 'RABBITMQ_PASSWORD' (New-HexSecret)
    Write-Host "Added a generated local RabbitMQ password to $envPath"
}

$dockerReady = Test-DockerEngineReady
if (-not $dockerReady) {
    $dockerDesktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path -LiteralPath $dockerDesktop)) {
        throw 'Docker engine is unavailable and Docker Desktop was not found.'
    }
    Write-Host 'Starting Docker Desktop...'
    Start-Process -FilePath $dockerDesktop -WindowStyle Hidden
    $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    do {
        Start-Sleep -Seconds 2
        $dockerReady = Test-DockerEngineReady
    } until ($dockerReady -or (Get-Date) -ge $deadline)
    if (-not $dockerReady) {
        throw "Docker did not become ready within $ReadyTimeoutSeconds seconds."
    }
}

$composeFile = Join-Path $Root 'docker-compose.yml'
& docker compose --project-directory $Root -f $composeFile config --quiet
if ($LASTEXITCODE -ne 0) {
    throw "Docker Compose configuration is invalid. Check the preceding error and $envPath."
}
$mysqlContainerId = & docker compose --project-directory $Root -f $composeFile ps --all --quiet mysql
if ($LASTEXITCODE -ne 0) {
    throw 'Failed to find the MySQL Compose container.'
}

$configuredPort = 3306
if ($env:MYSQL_PORT) {
    $configuredPort = [int]$env:MYSQL_PORT
}
$containerRunning = $false
try {
    if ($mysqlContainerId) {
        $containerRunning = (& docker inspect --format '{{.State.Running}}' $mysqlContainerId 2>$null) -eq 'true'
    }
} catch {
    $containerRunning = $false
}
if ($containerRunning -and -not (Test-LocalPortReachable $configuredPort)) {
    Write-Host "The existing MySQL container is healthy internally but its host port $configuredPort is unreachable; selecting a new host port."
    $containerRunning = $false
}
if (-not $containerRunning -and -not (Test-LocalPortAvailable $configuredPort)) {
    $searchStart = [Math]::Max(1024, $configuredPort + 1)
    $searchEnd = [Math]::Min(49151, $configuredPort + 2000)
    $availablePort = if ($searchStart -le $searchEnd) {
        $searchStart..$searchEnd | Where-Object { Test-LocalPortAvailable $_ } | Select-Object -First 1
    }
    if (-not $availablePort) {
        $availablePort = 13306, 23306 | Where-Object { Test-LocalPortAvailable $_ } | Select-Object -First 1
    }
    if (-not $availablePort) {
        throw 'No bindable local TCP port was found for MySQL.'
    }
    $databaseUrl = "mysql+pymysql://$($env:MYSQL_USER):$($env:MYSQL_PASSWORD)@127.0.0.1:$availablePort/$($env:MYSQL_DATABASE)?charset=utf8mb4"
    Set-DotEnvValue $envPath 'MYSQL_PORT' ([string]$availablePort)
    Set-DotEnvValue $envPath 'DATABASE_URL' $databaseUrl
    Write-Host "MySQL port $configuredPort is unavailable; selected $availablePort."
    $configuredPort = $availablePort
}

Push-Location -LiteralPath $Root
try {
    & docker compose up -d mysql
    if ($LASTEXITCODE -ne 0) {
        throw 'Failed to start the MySQL container.'
    }
    $mysqlContainerId = & docker compose ps --all --quiet mysql
    if ($LASTEXITCODE -ne 0 -or -not $mysqlContainerId) {
        throw 'MySQL startup returned no Compose container.'
    }
    $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    do {
        $health = (& docker inspect --format '{{.State.Health.Status}}' $mysqlContainerId 2>$null).Trim()
        if ($health -eq 'healthy') {
            if (Test-LocalPortReachable $configuredPort) {
                Write-Host "MySQL readiness gate: healthy and reachable at 127.0.0.1:$configuredPort"
                return
            }
            & docker compose logs --tail 80 mysql
            throw "MySQL is healthy inside Docker, but 127.0.0.1:$configuredPort is unreachable from Windows."
        }
        if ($health -eq 'unhealthy') {
            & docker compose logs --tail 80 mysql
            throw 'MySQL health check reported unhealthy.'
        }
        Start-Sleep -Seconds 1
    } until ((Get-Date) -ge $deadline)
    & docker compose logs --tail 80 mysql
    throw "MySQL did not become healthy within $ReadyTimeoutSeconds seconds."
} finally {
    Pop-Location
}
