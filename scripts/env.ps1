# Dot-source this file from other scripts:  . "$PSScriptRoot\env.ps1"
# Ensures cargo/rustc and the MinGW linker tools (for the GNU Rust toolchain) are on PATH
# even if the current shell was opened before they were installed.

$cargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
if ((Test-Path $cargoBin) -and ($env:Path -notlike "*$cargoBin*")) {
    $env:Path = "$cargoBin;$env:Path"
}

if (-not (Get-Command dlltool.exe -ErrorAction SilentlyContinue)) {
    $winlibsBin = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Filter "dlltool.exe" -Recurse -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($winlibsBin) {
        $env:Path = "$(Split-Path $winlibsBin.FullName);$env:Path"
    }
}

$repoRoot = Split-Path $PSScriptRoot -Parent
$env:CARGO_TARGET_DIR = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $repoRoot "engine\target" }
