$repoRoot = Split-Path $PSScriptRoot -Parent
Push-Location (Join-Path $repoRoot "frontend")
try {
    if (-not (Test-Path "node_modules")) {
        Write-Host "Installing frontend dependencies..."
        cmd /c "npm install --no-fund --no-audit"
        if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
    }
    # npm.ps1 can be blocked by PowerShell execution policy, so call npm.cmd through cmd.
    cmd /c "npm run dev"
} finally {
    Pop-Location
}
