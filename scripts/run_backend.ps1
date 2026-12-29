param(
    [int]$Port = 8000,
    [string]$HostAddress = "127.0.0.1"
)
$ErrorActionPreference = "Stop"
. "$PSScriptRoot\env.ps1"
$repoRoot = Split-Path $PSScriptRoot -Parent
$engineExe = Join-Path $repoRoot "engine\target\debug\meridian-engine.exe"

if (-not (Test-Path $engineExe)) {
    Write-Host "Engine binary missing - building it with cargo..."
    & (Join-Path $PSScriptRoot "build_engine.ps1")
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }
}

$backendDir = Join-Path $repoRoot "backend"
Push-Location $backendDir
try {
    python -m uvicorn meridian.main:app --host $HostAddress --port $Port
} finally {
    Pop-Location
}
