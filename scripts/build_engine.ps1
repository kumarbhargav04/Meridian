. "$PSScriptRoot\env.ps1"
$repoRoot = Split-Path $PSScriptRoot -Parent
cargo build --manifest-path (Join-Path $repoRoot "engine\Cargo.toml")
exit $LASTEXITCODE
