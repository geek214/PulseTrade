$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$active = Get-CimInstance Win32_Process |
    Where-Object {
        $_.Name -eq "python.exe" -and
        $_.CommandLine -like "*scripts\continuous_training.py*"
    }

if ($active) {
    Write-Host "Continuous background training is already running."
    $active | Select-Object ProcessId, CreationDate
    exit 0
}

$stdout = Join-Path $projectRoot "outputs\continuous_training_stdout.log"
$stderr = Join-Path $projectRoot "outputs\continuous_training_stderr.log"
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$process = Start-Process `
    -FilePath $python `
    -ArgumentList @("scripts\continuous_training.py") `
    -WorkingDirectory $projectRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdout `
    -RedirectStandardError $stderr `
    -PassThru

Write-Host "Continuous background training started. PID: $($process.Id)"
Write-Host "Round reports: outputs\continuous_training\<session>\rounds"
Write-Host "To stop safely, run scripts\stop_continuous_training.ps1"
