# Prepares the local voice models and evaluation data for Phase 7.
#
# Everything is written under the gitignored data/ directory (or the standard user
# caches / uv tool directory). Nothing here is bundled into git.
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\voice_setup.ps1
#   ... -SkipInstall      # skip `pip install -e .[voice]`
#   ... -SkipTinyAsr      # skip TinyASR CLI install + model downloads
#   ... -SkipModelCaches  # skip faster-whisper / Moonshine cache preparation
#   ... -SkipEvalData     # skip FLEURS evaluation data download
#   ... -Force            # re-download files even if they already exist
#
# Licence notes (see docs/VOICE_EVALUATION.md for the full register):
# - TinyASR upstream engine/models: Apache-2.0; the PyPI `tinyasr` CLI wrapper is
#   GPL-3.0-or-later (installed as a separate tool via uv, not vendored).
# - piper-tts package: GPL-3.0-or-later (optional dependency installed via pip).
# - Piper voice te_IN-venkatesh-medium: CC-BY-4.0 (AI4Bharat IndicVoices-R).
# - Piper voice en_US-amy-medium: dataset licence per its model card.
# - Moonshine TTS assets: third-party per-asset licences.
# - FLEURS evaluation audio: CC-BY-4.0 (used locally for evaluation only).

param(
    [switch]$SkipInstall,
    [switch]$SkipTinyAsr,
    [switch]$SkipModelCaches,
    [switch]$SkipEvalData,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path $PSScriptRoot -Parent
$backendDir = Join-Path $repoRoot "backend"
$dataDir = Join-Path $repoRoot "data"
$modelsDir = Join-Path $dataDir "voice-models"
$tinyDir = Join-Path $modelsDir "tinyasr"
$piperDir = Join-Path $modelsDir "piper"
$evalDir = Join-Path $dataDir "voice-eval"

$env:PYTHONIOENCODING = "utf-8"

function Write-Step {
    param([string]$Message)
    Write-Host "`n=== $Message ===" -ForegroundColor Cyan
}

function Get-FileSha256 {
    param([string]$Path)
    return (Get-FileHash -Path $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-VerifiedFile {
    param(
        [string]$Url,
        [string]$Destination,
        [string]$ExpectedSha256 = "",
        [long]$ExpectedSize = 0
    )
    $parent = Split-Path -Parent $Destination
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $needsDownload = $Force -or (-not (Test-Path $Destination))
    if (-not $needsDownload) {
        if ($ExpectedSize -gt 0) {
            $size = (Get-Item $Destination).Length
            if ($size -ne $ExpectedSize) { $needsDownload = $true }
        }
        if ((-not $needsDownload) -and $ExpectedSha256) {
            if ((Get-FileSha256 $Destination) -ne $ExpectedSha256) { $needsDownload = $true }
        }
    }
    if ($needsDownload) {
        $temp = "$Destination.download"
        Write-Host "Downloading $(Split-Path -Leaf $Destination) ..."
        $oldProgress = $ProgressPreference
        $ProgressPreference = "SilentlyContinue"
        try {
            Invoke-WebRequest -Uri $Url -OutFile $temp -UseBasicParsing
        } finally {
            $ProgressPreference = $oldProgress
        }
        if ($ExpectedSize -gt 0 -and (Get-Item $temp).Length -ne $ExpectedSize) {
            Remove-Item $temp -Force -ErrorAction SilentlyContinue
            throw "Size mismatch for $Url (expected $ExpectedSize bytes)"
        }
        if ($ExpectedSha256 -and ((Get-FileSha256 $temp) -ne $ExpectedSha256)) {
            Remove-Item $temp -Force -ErrorAction SilentlyContinue
            throw "SHA-256 mismatch for $Url"
        }
        Move-Item -Path $temp -Destination $Destination -Force
    }
    Write-Host "OK $Destination"
}

# --------------------------------------------------------------------------- python deps
if (-not $SkipInstall) {
    Write-Step "Installing backend voice extras (pip install -e .[voice])"
    Push-Location $backendDir
    try {
        python -m pip install -e ".[voice]"
        if ($LASTEXITCODE -ne 0) { throw "pip install failed with exit code $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "Skipping pip install (-SkipInstall)."
}

# --------------------------------------------------------------------------- TinyASR
if (-not $SkipTinyAsr) {
    Write-Step "Ensuring TinyASR CLI is installed (uv tool)"
    $tinyBin = Join-Path $env:USERPROFILE ".local\bin\tinyasr.exe"
    if (-not (Get-Command tinyasr -ErrorAction SilentlyContinue) -and (-not (Test-Path $tinyBin))) {
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            throw "uv is required to install the TinyASR CLI: https://docs.astral.sh/uv/"
        }
        uv tool install --python 3.12 tinyasr
        if ($LASTEXITCODE -ne 0) { throw "uv tool install tinyasr failed" }
    } else {
        Write-Host "TinyASR CLI already present."
    }

    Write-Step "Downloading pinned TinyASR VAD, language-ID and EN/TE model packs"
    $tinyCommit = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"
    $tinyBase = "https://raw.githubusercontent.com/dkaraush/tinyasr/$tinyCommit/models"
    $tinyFiles = @(
        @{ Name = "silero_vad.onnx.gz"; Sha = "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"; Size = 1936861 },
        @{ Name = "tinylid.bin.gz"; Sha = "3c5a84e8ef21c8245f07a9fe1f3ea2c0bf1366b2a2db7ecc26668d491ecf8e79"; Size = 3878012 },
        @{ Name = "en-es-it-pt.tzf.gz"; Sha = "7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20"; Size = 32201841 },
        @{ Name = "ta-te-kn-ml.tzf.gz"; Sha = "650a602c38c3472f0edc7aed79419fa059dc1b8887dc2e49e2333503add04853"; Size = 38749394 }
    )
    foreach ($file in $tinyFiles) {
        Get-VerifiedFile -Url "$tinyBase/$($file.Name)" -Destination (Join-Path $tinyDir $file.Name) -ExpectedSha256 $file.Sha -ExpectedSize $file.Size
    }
    # Seed the TinyASR CLI cache (<sha256>.gz) so model IDs resolve without re-downloading.
    $tinyCache = Join-Path $env:LOCALAPPDATA "tinyasr\tinyasr\Cache"
    New-Item -ItemType Directory -Path $tinyCache -Force | Out-Null
    foreach ($file in $tinyFiles) {
        $cachePath = Join-Path $tinyCache "$($file.Sha).gz"
        if ($Force -or (-not (Test-Path $cachePath)) -or ((Get-Item $cachePath).Length -ne $file.Size)) {
            Copy-Item -Path (Join-Path $tinyDir $file.Name) -Destination $cachePath -Force
            Write-Host "Seeded TinyASR cache $cachePath"
        }
    }
} else {
    Write-Host "Skipping TinyASR setup (-SkipTinyAsr)."
}

# --------------------------------------------------------------------------- Piper voices
Write-Step "Downloading Piper voices (en_US-amy-medium, te_IN-venkatesh-medium)"
$piperRevision = "8d2c956a41f53fda9e69322732b123196795ab29"
$piperBase = "https://huggingface.co/rhasspy/piper-voices/resolve/$piperRevision"
$piperFiles = @(
    @{ Rel = "en/en_US/amy/medium/en_US-amy-medium.onnx"; Name = "en_US-amy-medium.onnx" },
    @{ Rel = "en/en_US/amy/medium/en_US-amy-medium.onnx.json"; Name = "en_US-amy-medium.onnx.json" },
    @{ Rel = "en/en_US/amy/medium/MODEL_CARD"; Name = "en_US-amy-medium.MODEL_CARD" },
    @{ Rel = "te/te_IN/venkatesh/medium/te_IN-venkatesh-medium.onnx"; Name = "te_IN-venkatesh-medium.onnx" },
    @{ Rel = "te/te_IN/venkatesh/medium/te_IN-venkatesh-medium.onnx.json"; Name = "te_IN-venkatesh-medium.onnx.json" },
    @{ Rel = "te/te_IN/venkatesh/medium/MODEL_CARD"; Name = "te_IN-venkatesh-medium.MODEL_CARD" }
)
foreach ($file in $piperFiles) {
    Get-VerifiedFile -Url "$piperBase/$($file.Rel)" -Destination (Join-Path $piperDir $file.Name)
}

# --------------------------------------------------------------------------- model caches
if (-not $SkipModelCaches) {
    Write-Step "Preparing faster-whisper base and Moonshine Tiny Streaming EN caches"
    $prepare = @'
import sys
from pathlib import Path

repo = Path(sys.argv[1])
sys.path.insert(0, str(repo / "backend"))
from meridian.core.config import Settings
from meridian.voice.stt import FasterWhisperProvider, MoonshineSttProvider

settings = Settings(data_dir=repo / "data")
whisper = FasterWhisperProvider(settings)
whisper._get_model()
print("faster-whisper ready:", whisper.available()[1])
moonshine = MoonshineSttProvider(settings)
moonshine._get_transcriber()
print("moonshine ready:", moonshine.available()[1])
'@
    $prepare | python - "$repoRoot"
    if ($LASTEXITCODE -ne 0) { throw "model cache preparation failed with exit code $LASTEXITCODE" }
} else {
    Write-Host "Skipping model cache preparation (-SkipModelCaches)."
}

# --------------------------------------------------------------------------- FLEURS eval data
if (-not $SkipEvalData) {
    Write-Step "Downloading FLEURS en_us / te_in test TSVs + first 30 audio files per language"
    $prepareData = @'
import sys
from pathlib import Path
from huggingface_hub import hf_hub_download
import shutil

repo = Path(sys.argv[1])
eval_dir = repo / "data" / "voice-eval"
revision = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
for config in ("en_us", "te_in"):
    tsv_target = eval_dir / f"fleurs_{config}.tsv"
    eval_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    if tsv_target.is_file():
        rows = [line.rstrip("\n").split("\t") for line in tsv_target.read_text(encoding="utf-8").splitlines()]
    if len(rows) < 30:
        tsv_path = hf_hub_download(
            repo_id="google/fleurs",
            filename=f"data/{config}/test.tsv",
            repo_type="dataset",
            revision=revision,
        )
        shutil.copyfile(tsv_path, tsv_target)
        rows = [line.rstrip("\n").split("\t") for line in tsv_target.read_text(encoding="utf-8").splitlines()]
        print(f"Downloaded {tsv_target.name}")
    audio_dir = eval_dir / f"fleurs_{config}"
    audio_dir.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    for row in rows[:30]:
        file_name = row[1]
        target = audio_dir / file_name
        if target.is_file() and target.stat().st_size > 1000:
            continue
        wav_path = hf_hub_download(
            repo_id="google/fleurs",
            filename=f"data/{config}/audio/{file_name}",
            repo_type="dataset",
            revision=revision,
        )
        shutil.copyfile(wav_path, target)
        downloaded += 1
    print(f"FLEURS {config}: {len(list(audio_dir.glob('*.wav')))} audio files present ({downloaded} downloaded now)")
'@
    $prepareData | python - "$repoRoot"
    if ($LASTEXITCODE -ne 0) { throw "FLEURS download failed with exit code $LASTEXITCODE" }
} else {
    Write-Host "Skipping evaluation data download (-SkipEvalData)."
}

Write-Host "`nVoice setup complete." -ForegroundColor Green
Write-Host "Next: python scripts/voice_eval.py --fresh"
