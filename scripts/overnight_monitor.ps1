$ErrorActionPreference = 'Continue'
$root = 'D:\PulseTrade'
$log = Join-Path $root 'outputs\overnight_monitor.log'
$now = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'

function Write-Log([string]$message) {
    Add-Content -LiteralPath $log -Value "$now`t$message" -Encoding UTF8
}

try {
    $model = Join-Path $root 'artifacts\lightgbm_ranker.joblib'
    $report = Join-Path $root 'outputs\training_report.json'
    $out = Join-Path $root '.tmp\horizon_experiment_2.out.log'
    $err = Join-Path $root '.tmp\horizon_experiment_2.err.log'

    if (-not (Test-Path -LiteralPath $model)) { Write-Log 'ERROR: model artifact missing' }
    else { Write-Log "model artifact OK: $((Get-Item -LiteralPath $model).LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'))" }

    if (-not (Test-Path -LiteralPath $report)) { Write-Log 'WARNING: training report missing' }
    else { Write-Log "training report OK: $((Get-Item -LiteralPath $report).LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'))" }

    if (Test-Path -LiteralPath $out) {
        $text = Get-Content -LiteralPath $out -Raw
        if ($text -match 'Traceback|ERROR|Exception') { Write-Log 'ERROR: experiment output contains an exception' }
        elseif ($text -match 'horizon_days') { Write-Log 'experiment results are present' }
        else { Write-Log 'experiment may still be running' }
    }
    if (Test-Path -LiteralPath $err) {
        $errText = Get-Content -LiteralPath $err -Raw
        if ($errText -match 'Traceback|Exception|Error:') { Write-Log 'ERROR: error log contains a runtime error' }
    }

    $python = Get-Process -Name python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$root\\.venv\*" }
    if ($python) { Write-Log "PulseStock python process count: $($python.Count)" }
    else { Write-Log 'No PulseStock python process found (training may be complete)' }
}
catch {
    Write-Log "monitor script exception: $($_.Exception.Message)"
}
