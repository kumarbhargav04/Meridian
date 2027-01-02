# Runs every automated check for the current phase. Exits non-zero if any step fails.
$ErrorActionPreference = "Stop"
. "$PSScriptRoot\env.ps1"
$repoRoot = Split-Path $PSScriptRoot -Parent
$results = [System.Collections.Generic.List[object]]::new()

function Run-Step {
    param([string]$Name, [string]$WorkDir, [scriptblock]$Action)
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    Push-Location $WorkDir
    try {
        & $Action
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    $results.Add([pscustomobject]@{ Step = $Name; ExitCode = $code })
}

$engineDir = $repoRoot
$backendDir = Join-Path $repoRoot "backend"
$frontendDir = Join-Path $repoRoot "frontend"

Run-Step "Rust: cargo fmt --check" $engineDir { cargo fmt --manifest-path engine/Cargo.toml --all -- --check }
Run-Step "Rust: cargo clippy" $engineDir { cargo clippy --manifest-path engine/Cargo.toml --all-targets -- -D warnings }
Run-Step "Rust: cargo test" $engineDir { cargo test --manifest-path engine/Cargo.toml }
Run-Step "Rust: cargo build (engine binary)" $engineDir { cargo build --manifest-path engine/Cargo.toml }
Run-Step "Frontend: vitest" $frontendDir { cmd /c "npm test" }
Run-Step "Frontend: typecheck + production build" $frontendDir { cmd /c "npm run build" }
Run-Step "Python: secret scan" $repoRoot { python scripts/secret_scan.py }
Run-Step "Python: pytest" $backendDir { python -m pytest -q }

Write-Host "`n=== Summary ===" -ForegroundColor Cyan
$results | ForEach-Object { "{0,-42} {1}" -f $_.Step, $(if ($_.ExitCode -eq 0) { "PASS" } else { "FAIL ($($_.ExitCode))" }) }
$failed = $results | Where-Object { $_.ExitCode -ne 0 }
if ($failed) { exit 1 }
exit 0
