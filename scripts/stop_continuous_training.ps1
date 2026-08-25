$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$statePath = Join-Path $projectRoot "outputs\continuous_training\active_session.json"

if (-not (Test-Path -LiteralPath $statePath)) {
    Write-Host "No active training session was found."
    exit 0
}

$state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
$sessionDir = [string]$state.session_dir
if (-not $sessionDir.StartsWith((Join-Path $projectRoot "outputs\continuous_training"))) {
    throw "The session path is outside the expected training directory."
}

$stopPath = Join-Path $sessionDir "stop.requested"
New-Item -ItemType File -Path $stopPath -Force | Out-Null
Write-Host "Stop requested. The process will exit after the current round."
Write-Host "Session directory: $sessionDir"
