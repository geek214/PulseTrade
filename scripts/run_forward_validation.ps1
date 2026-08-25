$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"

& $python (Join-Path $PSScriptRoot "forward_validation.py") --refresh
if ($LASTEXITCODE -ne 0) {
    throw "Forward validation failed with exit code $LASTEXITCODE"
}
