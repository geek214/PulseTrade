param(
    [Parameter(Position = 0)]
    [ValidateSet("preflight", "download", "train", "rank", "review", "daily", "test", "ui")]
    [string]$Command = "preflight",
    [string]$Selection = ".\input\selected_15.csv",
    [double]$AccountEquity = 10000,
    [switch]$WithChronos,
    [switch]$Retrain
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Virtual environment not found. Run: D:\pyton\python.exe -m venv .venv"
}

Push-Location $ProjectRoot
try {
    $Arguments = @("-m", "pulsestock")
    switch ($Command) {
        "ui" {
            $Arguments = @("-m", "streamlit", "run", "pulsestock\ui.py", "--server.address", "127.0.0.1", "--server.port", "8501", "--server.runOnSave", "true")
        }
        "preflight" { $Arguments += "preflight" }
        "download" { $Arguments += "download" }
        "train" { $Arguments += "train" }
        "rank" {
            $Arguments += @("rank", "--top", "50")
            if ($WithChronos) { $Arguments += "--with-chronos" }
        }
        "review" {
            $Arguments += @(
                "review",
                "--selection", $Selection,
                "--top", "5",
                "--account-equity", $AccountEquity
            )
            if ($WithChronos) { $Arguments += "--with-chronos" }
        }
        "daily" {
            $Arguments += @("daily", "--top", "50")
            if ($WithChronos) { $Arguments += "--with-chronos" }
            if ($Retrain) { $Arguments += "--retrain" }
        }
        "test" { $Arguments = @("-m", "pytest") }
    }
    & $Python @Arguments
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
