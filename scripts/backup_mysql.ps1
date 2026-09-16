param(
    [string]$Root = (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)),
    [string]$DestinationRoot = (Join-Path $Root 'data\backups')
)

$ErrorActionPreference = 'Stop'

$envPath = Join-Path $Root '.env'
if (-not (Test-Path -LiteralPath $envPath)) {
    throw "MySQL configuration does not exist: $envPath"
}
foreach ($line in [IO.File]::ReadAllLines($envPath)) {
    $trimmed = $line.Trim()
    if ($trimmed -and -not $trimmed.StartsWith('#') -and $trimmed.Contains('=')) {
        $parts = $trimmed.Split('=', 2)
        [Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim(), 'Process')
    }
}

$health = (& docker inspect --format '{{.State.Health.Status}}' android-unreal-test-mysql 2>$null).Trim()
if ($health -ne 'healthy') {
    throw "MySQL container is not healthy (status: $health)."
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$destination = Join-Path $DestinationRoot "mysql-$stamp"
New-Item -ItemType Directory -Path $destination -Force | Out-Null
$containerFile = "/tmp/lyra-platform-$stamp.sql"
$hostFile = Join-Path $destination 'game_test_platform.sql'

try {
    & docker exec android-unreal-test-mysql sh -c "MYSQL_PWD=`"`$MYSQL_PASSWORD`" mysqldump --single-transaction --no-tablespaces --routines --triggers --set-gtid-purged=OFF -u`"`$MYSQL_USER`" `"`$MYSQL_DATABASE`" --result-file=$containerFile"
    if ($LASTEXITCODE -ne 0) {
        throw 'mysqldump failed.'
    }
    & docker cp "android-unreal-test-mysql`:$containerFile" $hostFile
    if ($LASTEXITCODE -ne 0) {
        throw 'Failed to copy the MySQL dump from the container.'
    }
} finally {
    & docker exec android-unreal-test-mysql rm -f $containerFile 2>$null | Out-Null
}

$item = Get-Item -LiteralPath $hostFile
$hash = Get-FileHash -LiteralPath $hostFile -Algorithm SHA256
[pscustomobject]@{
    Backup = $item.FullName
    Bytes = $item.Length
    SHA256 = $hash.Hash
}
