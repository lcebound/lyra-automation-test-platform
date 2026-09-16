$ErrorActionPreference = "Stop"

$uat = "E:\unreal\UnrealEngine-release\Engine\Build\BatchFiles\RunUAT.bat"
$project = "E:\unreal\Project\LyraStarterGame\LyraStarterGame.uproject"
$logDirectory = "E:\unreal\Project\LyraStarterGame\Saved\AutomationPlatformBuildLogs"

New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null

$clientLog = Join-Path $logDirectory "SceneLayer-WindowsClient.log"
$serverLog = Join-Path $logDirectory "SceneLayer-WindowsServer.log"
$statusLog = Join-Path $logDirectory "SceneLayer-Package.status"

Set-Content -LiteralPath $statusLog -Value "RUNNING WindowsClient $(Get-Date -Format o)"

$clientArguments = @(
    "BuildCookRun",
    "-project=$project",
    "-noP4",
    "-utf8output",
    "-unattended",
    "-build",
    "-cook",
    "-stage",
    "-pak",
    "-compressed",
    "-prereqs",
    "-target=LyraClient",
    "-clientconfig=Development",
    "-platform=Win64"
)

& $uat @clientArguments *> $clientLog
$clientExitCode = $LASTEXITCODE
if ($clientExitCode -ne 0) {
    Set-Content -LiteralPath $statusLog -Value "FAILED WindowsClient exit=$clientExitCode $(Get-Date -Format o)"
    exit $clientExitCode
}

Set-Content -LiteralPath $statusLog -Value "RUNNING WindowsServer $(Get-Date -Format o)"

$serverArguments = @(
    "BuildCookRun",
    "-project=$project",
    "-noP4",
    "-utf8output",
    "-unattended",
    "-build",
    "-cook",
    "-stage",
    "-pak",
    "-compressed",
    "-target=LyraServer",
    "-server",
    "-noclient",
    "-serverconfig=Development",
    "-serverplatform=Win64"
)

& $uat @serverArguments *> $serverLog
$serverExitCode = $LASTEXITCODE
if ($serverExitCode -ne 0) {
    Set-Content -LiteralPath $statusLog -Value "FAILED WindowsServer exit=$serverExitCode $(Get-Date -Format o)"
    exit $serverExitCode
}

Set-Content -LiteralPath $statusLog -Value "SUCCEEDED $(Get-Date -Format o)"
