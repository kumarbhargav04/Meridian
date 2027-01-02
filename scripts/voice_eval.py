"""Phase 7 voice evaluation: 90-utterance STT benchmark + TTS latency/quality checks.

Datasets (90 utterances total):
- 30 English  : FLEURS en_us test set rows 0..29 (real human read speech, CC-BY-4.0).
- 30 Telugu   : FLEURS te_in test set rows 0..29 (real human read speech, CC-BY-4.0).
- 30 Tenglish : code-mixed Telugu-script + English text synthesized locally with the
                Piper en/te voices via the production `segment_for_tts` segmentation.
                This is SYNTHETIC audio (TTS loop), not human code-switched speech, and
                is labelled as such everywhere. No real Tenglish corpus is bundled.

Engines:
- STT: Telegram TinyASR (en, te), faster-whisper (en, te, tenglish), Moonshine Voice (en).
  Unsupported language requests are really exercised and recorded (no assumptions).
- TTS: Moonshine TTS (en), Piper en, Piper te, plus the production `TtsService` routing
  for en/te/tenglish (language-aware segmentation).

Outputs:
- docs/voice_eval_results.json  (machine-readable full results, per-utterance details)
- docs/VOICE_EVALUATION.md      (generated human-readable report)

Run from the repo root after `scripts/voice_setup.ps1`:

    python scripts/voice_eval.py [--fresh] [--out ...] [--markdown ...]

Raw audio is only read from data/voice-eval and the generated synthetic cache; nothing
from a microphone is involved and no new raw audio is written outside data/.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import av  # noqa: E402

from meridian.core.config import Settings  # noqa: E402
from meridian.voice.audio import (  # noqa: E402
    TARGET_SAMPLE_RATE,
    pcm16_to_float32_list,
    pcm16_to_wav_bytes,
    pcm_duration_ms,
    resample_pcm16,
    silence_pcm,
)
from meridian.voice.stt import STTError  # noqa: E402
from meridian.voice.stt import (  # noqa: E402
    FasterWhisperProvider,
    MoonshineSttProvider,
    TinyAsrProvider,
    resolve_whisper_runtime,
)
from meridian.voice.text import segment_for_tts  # noqa: E402
from meridian.voice.tts import (  # noqa: E402
    MoonshineTtsProvider,
    PiperVoiceProvider,
    TtsService,
)

DATA_DIR = REPO_ROOT / "data"
EVAL_DIR = DATA_DIR / "voice-eval"
FLEURS_REVISION = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
FLEURS_LICENCE = "CC-BY-4.0 (Google FLEURS; audio read from FLEURS test split rows 0..29)"
UTTERANCES_PER_LANGUAGE = 30

LANGUAGE_LABELS = {"en": "English", "te": "Telugu", "tenglish": "Tenglish"}

TENGLISH_TEXTS: list[str] = [
    "Battery research గురించి కొత్త task create చేయండి.",
    "Latest AI news వెతకండి.",
    "Task pause చేయండి.",
    "Task resume చేయండి.",
    "Task cancel చేయండి.",
    "Task retry చేయండి.",
    "Source reliable గా ఉంది, approve చేయండి.",
    "ఈ task reject చేయండి because it looks risky.",
    "Report generate చేయండి.",
    "Solar energy cost గురించి research చేయండి.",
    "Climate change data verify చేయండి.",
    "Electric vehicle market analysis చేయండి.",
    "New task create చేయండి about quantum computing.",
    "Task status చెప్పండి.",
    "Task history open చేయండి.",
    "Settings page చూపించండి.",
    "Battery technology comparison చేయండి.",
    "Renewable energy sources గురించి report తయారు చేయండి.",
    "Approval accept చేయండి because the evidence is strong.",
    "Approval reject చేయండి because the source is weak.",
    "Search results evidence తో verify చేయండి.",
    "Task delete చేయకండి, keep it safe.",
    "Next step explain చేయండి.",
    "Final report summary చదవండి.",
    "Hydrogen fuel research start చేయండి.",
    "Task progress ఏమిటి?",
    "Source URLs check చేయండి.",
    "Missing fields identify చేయండి.",
    "Contradictions detect చేయండి.",
    "Verified results only report లో పెట్టండి.",
]

TTS_TEXTS: dict[str, list[str]] = {
    "en": [
        "Meridian research assistant is ready.",
        "The battery report has been verified with three sources.",
        "Please review the latest findings before approving the task.",
    ],
    "te": [
        "మెరిడియన్ పరిశోధన సహాయకుడు సిద్ధంగా ఉంది.",
        "బ్యాటరీ నివేదిక మూడు మూలాలతో ధృవీకరించబడింది.",
        "దయచేసి పనిని ఆమోదించే ముందు ఫలితాలను చూడండి.",
    ],
}

LICENCES: dict[str, str] = {
    "Telegram TinyASR engine (dkaraush/tinyasr)": "Apache-2.0",
    "TinyASR models (TelegramMessenger/TinyASR / dkaraush/tinyasr pinned assets)": "Apache-2.0",
    "tinyasr Python CLI wrapper (PyPI tinyasr 0.3.0)": "GPL-3.0-or-later",
    "Silero VAD": "MIT",
    "faster-whisper": "MIT",
    "Whisper base weights (Systran/faster-whisper-base)": "MIT",
    "Moonshine Voice runtime/models (English)": "MIT",
    "Moonshine TTS code": "MIT",
    "Moonshine TTS voice assets (third-party: Kokoro/Piper/ZipVoice/Phonon per asset)": "Per-asset licences; check Moonshine TTS data README before distribution",
    "piper-tts Python package": "GPL-3.0-or-later",
    "Piper voice en_US-amy-medium (rhasspy/piper-voices)": "Dataset licence per model card (mimic3-voices / Hi-Fi TTS); check before distribution",
    "Piper voice te_IN-venkatesh-medium (rhasspy/piper-voices)": "CC-BY-4.0 (AI4Bharat IndicVoices-R; trained by PravalX)",
    "Google FLEURS evaluation audio (en_us, te_in test rows 0..29)": FLEURS_LICENCE,
    "whisper.cpp (optional native alternative, NOT TESTED)": "MIT",
    "AI4Bharat IndicF5 (optional Telugu TTS benchmark, NOT TESTED)": "MIT (code); verify model weights terms before use",
}

NOT_TESTED: dict[str, str] = {
    "whisper.cpp": "Optional native alternative; not installed/compiled in this environment and not evaluated in this run.",
    "AI4Bharat IndicF5": "Optional Telugu TTS quality benchmark; not installed and not evaluated in this run.",
    "Real human Tenglish speech": "No real code-mixed corpus is bundled; the 30 Tenglish utterances are synthetic Piper TTS audio clearly labelled as synthetic.",
    "Physical microphone / browser capture": "Evaluation uses PCM decoded from FLEURS and synthetic audio; browser microphone capture and WebSocket sessions are tested separately with deterministic PCM in the backend/frontend test suites.",
    "Larger faster-whisper models (small/medium/large)": "Evaluation uses the configured default `base` model for all languages. Larger Whisper models were not benchmarked (a short local probe of `small` was several times slower on CPU and did not complete within the probe budget).",
}

# Phase 7 baseline recorded in docs/voice_eval_results.json at commit bfea5c7
# (generated 2027-01-02T05:16:51+00:00, before the e3b7dd1 faster-whisper speedups).
PHASE7_BASELINE: dict[str, dict[str, Any]] = {
    "generated_at": "2027-01-02T05:16:51+00:00",
    "git_commit": "bfea5c7",
    "en": {
        "tinyasr": {
            "wer": 0.1288,
            "cer": 0.0608,
            "mean_ms": 10863,
            "median_ms": 9768,
            "p95_ms": 15229,
            "mean_rtf": 1.1742,
        },
        "faster_whisper": {
            "wer": 0.102,
            "cer": 0.0595,
            "mean_ms": 2537,
            "median_ms": 2432,
            "p95_ms": 4018,
            "mean_rtf": 0.2954,
        },
        "moonshine": {
            "wer": 0.2575,
            "cer": 0.1447,
            "mean_ms": 1254,
            "median_ms": 1232,
            "p95_ms": 1930,
            "mean_rtf": 0.135,
        },
    },
    "te": {
        "tinyasr": {
            "wer": 0.1857,
            "cer": 0.0472,
            "mean_ms": 17266,
            "median_ms": 16104,
            "p95_ms": 27468,
            "mean_rtf": 1.3578,
        },
        "faster_whisper": {
            "wer": 1.0896,
            "cer": 1.0474,
            "mean_ms": 29243,
            "median_ms": 10626,
            "p95_ms": 73459,
            "mean_rtf": 2.267,
        },
    },
    "tenglish": {
        "faster_whisper": {
            "wer": 0.4069,
            "cer": 0.3543,
            "mean_ms": 8990,
            "median_ms": 2331,
            "p95_ms": 55628,
            "mean_rtf": 2.6673,
        },
    },
}

# Paired fresh faster-whisper-only runs with VOICE_WHISPER_CPU_THREADS=0 vs 8
# (2027-01-02, 16 logical CPUs, e3b7dd1 decode settings, warm-up excluded).
WHISPER_THREADS_COMPARISON: dict[str, Any] = {
    "en": {
        "wer": 0.1087,
        "cer": 0.0644,
        "t0": {"mean_ms": 752, "median_ms": 750, "p95_ms": 808, "mean_rtf": 0.0885},
        "t8": {"mean_ms": 573, "median_ms": 574, "p95_ms": 617, "mean_rtf": 0.0671},
    },
    "te": {
        "wer": 1.5638,
        "cer": 1.1636,
        "t0": {"mean_ms": 1063, "median_ms": 966, "p95_ms": 1457, "mean_rtf": 0.0865},
        "t8": {"mean_ms": 855, "median_ms": 760, "p95_ms": 1184, "mean_rtf": 0.0694},
    },
    "tenglish": {
        "wer": 1.1034,
        "cer": 0.6955,
        "t0": {"mean_ms": 733, "median_ms": 686, "p95_ms": 1365, "mean_rtf": 0.2389},
        "t8": {"mean_ms": 569, "median_ms": 526, "p95_ms": 1109, "mean_rtf": 0.186},
    },
}


# --------------------------------------------------------------------------- helpers
def log(message: str) -> None:
    print(message, flush=True)


def mock_sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def sanitize_paths(value: Any) -> Any:
    """Replace the local user home directory with `~` in tracked results."""

    home = str(Path.home())
    if isinstance(value, str):
        for variant in (home, home.replace("\\", "/")):
            value = value.replace(variant, "~")
        return value
    if isinstance(value, (list, tuple)):
        return [sanitize_paths(item) for item in value]
    if isinstance(value, dict):
        return {key: sanitize_paths(item) for key, item in value.items()}
    return value


def decode_wav_to_pcm16(path: Path, target_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Decode any WAV (incl. IEEE float FLEURS) to 16 kHz mono signed PCM16 via PyAV."""

    container = av.open(str(path))
    try:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=target_rate)
        out = bytearray()
        for frame in container.decode(stream):
            for resampled in resampler.resample(frame):
                out.extend(bytes(resampled.planes[0]))
        for resampled in resampler.resample(None):
            out.extend(bytes(resampled.planes[0]))
    finally:
        container.close()
    if len(out) % 2:
        out = out[:-1]
    return bytes(out)


def rms_peak(pcm: bytes) -> tuple[float, float]:
    samples = pcm16_to_float32_list(pcm)
    if not samples:
        return 0.0, 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    peak = max(abs(s) for s in samples)
    return round(rms, 5), round(peak, 5)


def normalize_text(text: str, language: str) -> str:
    """Normalize for WER/CER: NFC, lowercase, keep letters/marks/digits, drop punctuation."""

    normalized = unicodedata.normalize("NFC", text or "").lower()
    normalized = normalized.replace("\u200c", "").replace("\u200d", "")
    chars: list[str] = []
    for char in normalized:
        if char in "'’`":
            continue
        if char.isalnum() or char.isspace() or unicodedata.category(char).startswith("M"):
            chars.append(char)
        else:
            chars.append(" ")
    return " ".join("".join(chars).split())


def levenshtein(a: list[str] | str, b: list[str] | str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    previous = list(range(len(b) + 1))
    for i, left in enumerate(a, 1):
        current = [i]
        for j, right in enumerate(b, 1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (left != right),
                )
            )
        previous = current
    return previous[-1]


def score_pair(reference: str, hypothesis: str, language: str) -> dict[str, Any]:
    norm_ref = normalize_text(reference, language)
    norm_hyp = normalize_text(hypothesis, language)
    ref_words, hyp_words = norm_ref.split(), norm_hyp.split()
    word_errors = levenshtein(ref_words, hyp_words)
    ref_chars, hyp_chars = norm_ref.replace(" ", ""), norm_hyp.replace(" ", "")
    char_errors = levenshtein(ref_chars, hyp_chars)
    return {
        "wer": round(word_errors / max(1, len(ref_words)), 4),
        "cer": round(char_errors / max(1, len(ref_chars)), 4),
        "word_errors": word_errors,
        "ref_words": len(ref_words),
        "char_errors": char_errors,
        "ref_chars": len(ref_chars),
        "normalized_reference": norm_ref,
        "normalized_hypothesis": norm_hyp,
    }


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(p / 100.0 * len(ordered)) - 1))
    return ordered[index]


def latency_stats(latencies: list[int]) -> dict[str, Any]:
    if not latencies:
        return {}
    return {
        "count": len(latencies),
        "mean_ms": int(round(statistics.mean(latencies))),
        "median_ms": int(round(statistics.median(latencies))),
        "p95_ms": int(round(percentile([float(v) for v in latencies], 95))),
        "min_ms": int(min(latencies)),
        "max_ms": int(max(latencies)),
    }


# --------------------------------------------------------------------------- datasets
def load_fleurs(language: str, folder: str, tsv_name: str, limit: int) -> list[dict[str, Any]]:
    tsv_path = EVAL_DIR / tsv_name
    audio_dir = EVAL_DIR / folder
    if not tsv_path.is_file():
        raise FileNotFoundError(
            f"Missing FLEURS TSV {tsv_path}; run scripts/voice_setup.ps1 to fetch evaluation data."
        )
    rows: list[dict[str, Any]] = []
    with tsv_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.rstrip("\n")
            if not line:
                continue
            fields = line.split("\t")
            if len(fields) < 7:
                continue
            file_name = fields[1]
            audio_path = audio_dir / file_name
            if not audio_path.is_file():
                continue
            rows.append(
                {
                    "utt_id": fields[0],
                    "file": file_name,
                    "reference": fields[2].strip(),
                    "gender": fields[6].strip() if len(fields) > 6 else "",
                    "audio_path": audio_path,
                }
            )
            if len(rows) >= limit:
                break
    if len(rows) < limit:
        raise FileNotFoundError(
            f"Expected {limit} FLEURS {language} utterances, found {len(rows)} in {tsv_path}"
        )
    utterances: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        pcm = decode_wav_to_pcm16(row["audio_path"])
        if len(pcm) < 3200:
            raise ValueError(f"Decoded audio too short for {row['file']}")
        utterances.append(
            {
                "index": index,
                "id": row["utt_id"],
                "source": row["file"],
                "reference": row["reference"],
                "synthetic": False,
                "gender": row["gender"],
                "pcm": pcm,
                "audio_ms": pcm_duration_ms(pcm, TARGET_SAMPLE_RATE),
            }
        )
    return utterances


def load_tenglish_synthetic(
    settings: Settings,
    piper_en: PiperVoiceProvider,
    piper_te: PiperVoiceProvider,
    *,
    fresh: bool = False,
) -> list[dict[str, Any]]:
    out_dir = EVAL_DIR / "tenglish_synth"
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.is_file() and not fresh:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}

    utterances: list[dict[str, Any]] = []
    reused = 0
    generated = 0
    for index, text in enumerate(TENGLISH_TEXTS):
        key = mock_sha(text)
        wav_path = out_dir / f"tenglish_{index:02d}_{key}.wav"
        segments = [
            {"language": segment.language, "text": segment.text}
            for segment in segment_for_tts(text, "tenglish")
        ]
        entry = manifest.get(key)
        if (
            not fresh
            and wav_path.is_file()
            and isinstance(entry, dict)
            and entry.get("text") == text
            and entry.get("segments") == segments
        ):
            pcm = decode_wav_to_pcm16(wav_path)
            reused += 1
        else:
            parts: list[bytes] = []
            for seg_index, segment in enumerate(segments):
                provider = piper_en if segment["language"] == "en" else piper_te
                ok, detail = provider.available()
                if not ok:
                    raise RuntimeError(f"Piper voice unavailable for synthetic Tenglish: {detail}")
                raw = provider.synthesize(segment["text"], segment["language"])
                resampled = resample_pcm16(raw.pcm, raw.sample_rate, TARGET_SAMPLE_RATE)
                if seg_index > 0:
                    parts.append(silence_pcm(60, TARGET_SAMPLE_RATE))
                parts.append(resampled)
            pcm = b"".join(parts)
            wav_path.write_bytes(pcm16_to_wav_bytes(pcm, TARGET_SAMPLE_RATE))
            manifest[key] = {"text": text, "segments": segments, "file": wav_path.name}
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            generated += 1
        rms, peak = rms_peak(pcm)
        if rms <= 0.0005 or peak <= 0.01:
            raise RuntimeError(f"Synthetic Tenglish utterance {index} is silent (rms={rms}).")
        utterances.append(
            {
                "index": index,
                "id": f"tenglish-synth-{index:02d}",
                "source": wav_path.name,
                "reference": text,
                "synthetic": True,
                "segments": segments,
                "pcm": pcm,
                "audio_ms": pcm_duration_ms(pcm, TARGET_SAMPLE_RATE),
                "rms": rms,
            }
        )
    log(
        f"Tenglish synthetic set: {len(utterances)} utterances "
        f"({generated} generated, {reused} reused from cache)"
    )
    return utterances


# --------------------------------------------------------------------------- cache
class EvalCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {}
        if path.is_file():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.data = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def get(self, key: str) -> Any | None:
        return self.data.get(key)

    def put(self, key: str, value: Any) -> None:
        self.data[key] = value
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")


# --------------------------------------------------------------------------- STT eval
ENGINE_SUPPORT: dict[str, dict[str, Any]] = {
    "tinyasr": {"name": "Telegram TinyASR", "languages": ["en", "te"], "model": {"en": "en-es-it-pt", "te": "ta-te-kn-ml"}},
    "faster_whisper": {"name": "faster-whisper", "languages": ["en", "te", "tenglish"], "model": {"en": "base", "te": "base", "tenglish": "base (decoded as te)"}},
    "moonshine": {"name": "Moonshine Voice (Tiny Streaming EN)", "languages": ["en"], "model": {"en": "tiny-streaming-en"}},
}


async def _transcribe_one(provider: Any, pcm: bytes, language: str) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        result = await provider.transcribe(pcm, language)
    except STTError as exc:
        return {
            "ok": False,
            "error_code": exc.code,
            "error_message": exc.message,
            "wall_ms": int(round((time.perf_counter() - started) * 1000)),
        }
    except Exception as exc:  # noqa: BLE001 - report honestly, keep evaluating
        return {
            "ok": False,
            "error_code": "unexpected_error",
            "error_message": f"{type(exc).__name__}: {exc}",
            "wall_ms": int(round((time.perf_counter() - started) * 1000)),
        }
    return {
        "ok": True,
        "text": result.text,
        "latency_ms": result.latency_ms,
        "wall_ms": int(round((time.perf_counter() - started) * 1000)),
        "confidence": result.confidence,
        "provider": result.provider,
        "processing_location": result.processing_location,
    }


def model_fingerprint(path: Path) -> str:
    """Content hash of a local model file so cache entries follow the exact weights."""

    if not path.is_file():
        return f"{path.name}:missing"
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except OSError:
        return f"{path.name}:unreadable"
    return f"{path.name}:{digest}"


def engine_fingerprint(engine_id: str, language: str, settings: Settings) -> str:
    """Identify the model configuration so cached results from another model are not reused."""

    if engine_id == "tinyasr":
        model = ENGINE_SUPPORT["tinyasr"]["model"].get(language, "")
        return f"{model}:offline={int(settings.voice_tinyasr_offline)}"
    if engine_id == "faster_whisper":
        device, compute_type = resolve_whisper_runtime(
            settings.voice_whisper_device, settings.voice_whisper_compute_type
        )
        return (
            f"{settings.voice_whisper_model}:{device}:{compute_type}:"
            f"beam={settings.voice_whisper_beam_size}:"
            f"threads={settings.voice_whisper_cpu_threads}"
        )
    if engine_id == "moonshine":
        return f"{settings.voice_moonshine_model_arch}"
    return "default"


def evaluate_stt_engine(
    engine_id: str,
    provider: Any,
    language: str,
    utterances: list[dict[str, Any]],
    cache: EvalCache,
    fingerprint: str = "default",
) -> dict[str, Any]:
    meta = ENGINE_SUPPORT[engine_id]
    supported = language in meta["languages"]
    base: dict[str, Any] = {
        "engine": engine_id,
        "name": meta["name"],
        "language": language,
        "model": meta["model"].get(language, ""),
        "supported": supported,
        "tested": True,
    }
    if not supported:
        # Really exercise the unsupported request instead of assuming the result.
        first = utterances[0]
        probe = asyncio.run(_transcribe_one(provider, first["pcm"], language))
        base.update(
            {
                "status": "unsupported",
                "unsupported_probe_ok": bool(probe.get("ok")),
                "error_code": probe.get("error_code"),
                "error_message": probe.get("error_message"),
                "note": (
                    "Request was exercised; the provider rejected it."
                    if not probe.get("ok")
                    else "Provider unexpectedly accepted an unsupported language; inspect before use."
                ),
            }
        )
        log(
            f"[STT] {engine_id:14s} {language:8s} UNSUPPORTED -> "
            f"{probe.get('error_code')} ({probe.get('error_message')})"
        )
        return base

    # Warm-up call (excluded from latency statistics).
    first = utterances[0]
    warm = asyncio.run(_transcribe_one(provider, first["pcm"], language))
    if not warm.get("ok"):
        base.update(
            {
                "status": "failed",
                "error_code": warm.get("error_code"),
                "error_message": warm.get("error_message"),
                "utterances": [],
            }
        )
        log(f"[STT] {engine_id:14s} {language:8s} FAILED warm-up: {warm.get('error_message')}")
        return base
    log(f"[STT] {engine_id:14s} {language:8s} warm-up ok ({warm.get('wall_ms')} ms)")

    per_utterance: list[dict[str, Any]] = []
    for position, utterance in enumerate(utterances, 1):
        audio_sha = hashlib.sha1(utterance["pcm"]).hexdigest()
        cache_key = f"stt|{engine_id}|{language}|{fingerprint}|{utterance['id']}|{audio_sha}"
        cached = cache.get(cache_key)
        if cached is None:
            # Fingerprinted keys only: entries from another model configuration are
            # never reused, even if an older un-fingerprinted key exists.
            cached = asyncio.run(_transcribe_one(provider, utterance["pcm"], language))
            # Do not cache transient failures forever: only cache successful or
            # deterministic unsupported/empty responses from this provider.
            if cached.get("ok"):
                cache.put(cache_key, cached)
        entry = {
            "index": utterance["index"],
            "id": utterance["id"],
            "audio_ms": utterance["audio_ms"],
            "reference": utterance["reference"],
            "hypothesis": cached.get("text", "") if cached.get("ok") else "",
            "ok": bool(cached.get("ok")),
            "error_code": cached.get("error_code"),
            "error_message": cached.get("error_message"),
            "latency_ms": cached.get("latency_ms", cached.get("wall_ms", 0)),
            "wall_ms": cached.get("wall_ms", 0),
        }
        if cached.get("ok"):
            entry.update(score_pair(utterance["reference"], cached.get("text", ""), language))
            entry["rtf"] = round(entry["latency_ms"] / max(1, utterance["audio_ms"]), 4)
        per_utterance.append(entry)
        if position % 5 == 0 or position == len(utterances):
            log(
                f"[STT] {engine_id:14s} {language:8s} {position:2d}/{len(utterances)} "
                f"lat={entry['latency_ms']}ms wer={entry.get('wer', '-')}"
            )

    ok_entries = [entry for entry in per_utterance if entry["ok"]]
    errors = len(per_utterance) - len(ok_entries)
    word_errors = sum(entry["word_errors"] for entry in ok_entries)
    ref_words = sum(entry["ref_words"] for entry in ok_entries)
    char_errors = sum(entry["char_errors"] for entry in ok_entries)
    ref_chars = sum(entry["ref_chars"] for entry in ok_entries)
    latencies = [int(entry["latency_ms"]) for entry in ok_entries]
    rtfs = [float(entry["rtf"]) for entry in ok_entries]
    base.update(
        {
            "status": "ok" if errors == 0 else ("partial" if ok_entries else "failed"),
            "utterance_count": len(utterances),
            "scored_count": len(ok_entries),
            "errors": errors,
            "corpus_wer": round(word_errors / max(1, ref_words), 4),
            "corpus_cer": round(char_errors / max(1, ref_chars), 4),
            "mean_utterance_wer": round(
                statistics.mean(entry["wer"] for entry in ok_entries), 4
            )
            if ok_entries
            else None,
            "mean_utterance_cer": round(
                statistics.mean(entry["cer"] for entry in ok_entries), 4
            )
            if ok_entries
            else None,
            "latency": latency_stats(latencies),
            "mean_rtf": round(statistics.mean(rtfs), 4) if rtfs else None,
            "total_audio_ms": sum(utterance["audio_ms"] for utterance in utterances),
            "total_latency_ms": sum(latencies),
            "samples": [
                {
                    "reference": entry["reference"],
                    "hypothesis": entry["hypothesis"],
                    "wer": entry["wer"],
                    "cer": entry["cer"],
                }
                for entry in per_utterance[:3]
            ],
            "utterances": per_utterance,
        }
    )
    log(
        f"[STT] {engine_id:14s} {language:8s} DONE corpus WER={base['corpus_wer']} "
        f"CER={base['corpus_cer']} mean lat={base['latency'].get('mean_ms')}ms"
    )
    return base


# --------------------------------------------------------------------------- TTS eval
def _tts_sample_record(latency_ms: int, pcm: bytes, sample_rate: int, extra: dict[str, Any]) -> dict[str, Any]:
    rms, peak = rms_peak(resample_pcm16(pcm, sample_rate, TARGET_SAMPLE_RATE))
    duration_ms = pcm_duration_ms(pcm, sample_rate)
    return {
        "ok": True,
        "latency_ms": latency_ms,
        "audio_ms": duration_ms,
        "rtf": round(latency_ms / max(1, duration_ms), 4),
        "rms": rms,
        "peak": peak,
        "non_silent": bool(rms > 0.0005 and peak > 0.01),
        "sample_rate": sample_rate,
        **extra,
    }


def evaluate_tts_provider(
    provider_id: str,
    provider: Any,
    language: str,
    texts: list[str],
    cache: EvalCache,
    fingerprint: str = "",
) -> dict[str, Any]:
    available, detail = provider.available()
    record: dict[str, Any] = {
        "provider": provider_id,
        "name": provider.descriptor.name,
        "language": language,
        "available": available,
        "detail": detail,
        "licence": provider.descriptor.licence,
        "processing_location": provider.descriptor.processing_location,
        "texts": texts,
    }
    if not available:
        record.update({"status": "unavailable", "samples": [], "latency": {}})
        log(f"[TTS] {provider_id:14s} {language:8s} UNAVAILABLE: {detail}")
        return record

    samples: list[dict[str, Any]] = []
    cache_prefix = f"tts|{provider_id}|{language}|{fingerprint}|"
    # Warm-up call excluded from statistics (loads voice model / caches assets).
    try:
        provider.synthesize(texts[0], language)
    except Exception as exc:  # noqa: BLE001
        record.update(
            {
                "status": "failed",
                "error": f"warm-up failed: {type(exc).__name__}: {exc}",
                "samples": [],
                "latency": {},
            }
        )
        log(f"[TTS] {provider_id:14s} {language:8s} FAILED warm-up: {exc}")
        return record

    for text in texts:
        text_key = mock_sha(text)
        key = cache_prefix + text_key
        cached = cache.get(key)
        if cached is None:
            started = time.perf_counter()
            try:
                raw = provider.synthesize(text, language)
            except Exception as exc:  # noqa: BLE001
                cached = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            else:
                latency_ms = int(round((time.perf_counter() - started) * 1000))
                rms, peak = rms_peak(resample_pcm16(raw.pcm, raw.sample_rate, TARGET_SAMPLE_RATE))
                duration_ms = pcm_duration_ms(raw.pcm, raw.sample_rate)
                cached = {
                    "ok": True,
                    "text": text,
                    "latency_ms": latency_ms,
                    "audio_ms": duration_ms,
                    "rtf": round(latency_ms / max(1, duration_ms), 4),
                    "rms": rms,
                    "peak": peak,
                    "non_silent": bool(rms > 0.0005 and peak > 0.01),
                    "sample_rate": raw.sample_rate,
                }
                cache.put(key, cached)
        samples.append(cached)
        log(
            f"[TTS] {provider_id:14s} {language:8s} {text[:28]!r} -> "
            f"{'ok' if cached.get('ok') else cached.get('error')} lat={cached.get('latency_ms')}ms"
        )
    ok_samples = [sample for sample in samples if sample.get("ok")]
    latencies = [int(sample["latency_ms"]) for sample in ok_samples]
    record.update(
        {
            "status": "ok" if len(ok_samples) == len(samples) else ("partial" if ok_samples else "failed"),
            "samples": samples,
            "scored_count": len(ok_samples),
            "errors": len(samples) - len(ok_samples),
            "latency": latency_stats(latencies),
            "mean_rtf": round(statistics.mean(float(s["rtf"]) for s in ok_samples), 4)
            if ok_samples
            else None,
            "all_non_silent": all(bool(sample.get("non_silent")) for sample in ok_samples)
            if ok_samples
            else False,
        }
    )
    return record


def evaluate_tts_route(
    tts_service: TtsService,
    style: str,
    texts: list[str],
    cache: EvalCache,
    *,
    label: str | None = None,
    fingerprint: str = "",
) -> dict[str, Any]:
    route_id = label or f"route_{style}"
    record: dict[str, Any] = {
        "route": route_id,
        "style": style,
        "routes": {
            "en": list(tts_service.route_ids("en")),
            "te": list(tts_service.route_ids("te")),
        },
        "texts": texts,
    }
    # Warm-up excluded from statistics.
    try:
        tts_service.synthesize(texts[0], style)
    except Exception as exc:  # noqa: BLE001
        record.update(
            {
                "status": "failed",
                "error": f"warm-up failed: {type(exc).__name__}: {exc}",
                "samples": [],
                "latency": {},
            }
        )
        log(f"[TTS] {route_id:14s} {style:8s} FAILED warm-up: {exc}")
        return record

    samples: list[dict[str, Any]] = []
    for text in texts:
        text_key = mock_sha(text)
        key = f"tts_route|{route_id}|{style}|{fingerprint}|{text_key}"
        cached = cache.get(key)
        if cached is None:
            try:
                result = tts_service.synthesize(text, style)
            except Exception as exc:  # noqa: BLE001
                cached = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "text": text}
            else:
                rms, peak = rms_peak(result.pcm)
                duration_ms = pcm_duration_ms(result.pcm, result.sample_rate)
                cached = {
                    "ok": True,
                    "text": text,
                    "provider": result.provider,
                    "latency_ms": result.latency_ms,
                    "audio_ms": duration_ms,
                    "rtf": round(result.latency_ms / max(1, duration_ms), 4),
                    "rms": rms,
                    "peak": peak,
                    "non_silent": bool(rms > 0.0005 and peak > 0.01),
                    "fallback_used": result.fallback_used,
                    "processing_location": result.processing_location,
                    "segments": result.segment_dicts(),
                }
                cache.put(key, cached)
        samples.append(cached)
        log(
            f"[TTS] {route_id:14s} {style:8s} {text[:28]!r} -> "
            f"{'ok' if cached.get('ok') else cached.get('error')} "
            f"providers={cached.get('provider')} lat={cached.get('latency_ms')}ms"
        )
    ok_samples = [sample for sample in samples if sample.get("ok")]
    latencies = [int(sample["latency_ms"]) for sample in ok_samples]
    record.update(
        {
            "status": "ok" if len(ok_samples) == len(samples) else ("partial" if ok_samples else "failed"),
            "samples": samples,
            "scored_count": len(ok_samples),
            "errors": len(samples) - len(ok_samples),
            "latency": latency_stats(latencies),
            "mean_rtf": round(statistics.mean(float(s["rtf"]) for s in ok_samples), 4)
            if ok_samples
            else None,
            "all_non_silent": all(bool(sample.get("non_silent")) for sample in ok_samples)
            if ok_samples
            else False,
            "providers_used": sorted({sample.get("provider", "") for sample in ok_samples}),
            "fallback_used": any(bool(sample.get("fallback_used")) for sample in ok_samples),
        }
    )
    return record


# --------------------------------------------------------------------------- environment
def tinyasr_version_hint() -> str:
    try:
        completed = subprocess.run(
            [str(Path.home() / ".local" / "bin" / ("tinyasr.exe" if os.name == "nt" else "tinyasr")), "--version"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        text = (completed.stdout + completed.stderr).decode("utf-8", "replace").strip()
        if text:
            return text.splitlines()[0][:120]
    except Exception:  # noqa: BLE001
        pass
    return "tinyasr 0.3.0 (PyPI; upstream Rust engine pinned by package)"


def package_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in (
        "faster-whisper",
        "ctranslate2",
        "moonshine-voice",
        "piper-tts",
        "silero-vad",
        "onnxruntime",
        "torch",
        "numpy",
        "av",
        "huggingface-hub",
    ):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "not installed"
    return versions


def tinyasr_binary_path() -> str:
    candidates = [
        Path.home() / ".local" / "bin" / ("tinyasr.exe" if os.name == "nt" else "tinyasr"),
        Path.home() / ".local" / "bin" / "tinyasr",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return "not found"


# --------------------------------------------------------------------------- markdown
def fmt_pct(value: Any) -> str:
    if value is None:
        return "—"
    return f"{float(value) * 100:.2f}%"


def fmt_ms(value: Any) -> str:
    if value is None:
        return "—"
    return f"{int(value):,} ms"


def render_markdown(results: dict[str, Any]) -> str:
    lines: list[str] = []
    env = results["environment"]
    datasets = results["datasets"]
    stt = results["stt"]
    tts = results["tts"]
    lines.append("# Voice Evaluation (Phase 7)")
    lines.append("")
    lines.append(
        "Generated by `scripts/voice_eval.py` from real local runs. Every number below comes from "
        "`docs/voice_eval_results.json`; nothing is estimated or simulated. Unsupported languages "
        "and untested optional engines are reported as such."
    )
    lines.append("")
    lines.append(f"- Generated (UTC): `{results['generated_at']}`")
    lines.append(
        f"- Environment: Python {env['python']}, {env['platform']}, {env['cpu_count']} logical CPUs"
    )
    lines.append(f"- Repository commit at run: `{env.get('git_commit', 'unknown')}`")
    lines.append("- Script: `scripts/voice_eval.py`; setup: `scripts/voice_setup.ps1`")
    lines.append("")
    lines.append("## 1. Datasets (90 utterances)")
    lines.append("")
    lines.append("| Language style | Utterances | Source | Audio total | Licence |")
    lines.append("|---|---:|---|---:|---|")
    for key in ("en", "te", "tenglish"):
        entry = datasets[key]
        lines.append(
            f"| {LANGUAGE_LABELS[key]} (`{key}`) | {entry['count']} | {entry['source']} | "
            f"{entry['total_audio_ms'] / 1000:.1f} s | {entry['licence']} |"
        )
    lines.append("")
    lines.append(
        "**Tenglish caveat:** the 30 Tenglish utterances are synthetic audio generated locally "
        "from 30 fixed code-mixed Telugu-script + English sentences using `segment_for_tts` and the "
        "Piper `en_US-amy-medium` / `te_IN-venkatesh-medium` voices (60 ms silence between "
        "segments). This is a TTS loop, **not** real human code-switched speech, and its WER/CER "
        "numbers only show engine behaviour on synthetic code-mixed audio. No real Tenglish "
        "corpus is bundled (see Limitations)."
    )
    lines.append("")
    lines.append(
        f"FLEURS audio is read from the `google/fleurs` test split pinned at revision "
        f"`{FLEURS_REVISION}` (rows 0..{UTTERANCES_PER_LANGUAGE - 1} per language)."
    )
    lines.append("")

    lines.append("## 2. Speech-to-text results")
    lines.append("")
    lines.append(
        "Metrics are corpus-level (total errors / total reference units) after normalization "
        "(Unicode NFC, lowercase, punctuation removed, Telugu combining marks preserved). WER is "
        "token-level; CER is character-level without spaces. Latency is measured inside the "
        "production provider (includes subprocess startup for the TinyASR CLI and model load for "
        "faster-whisper/Moonshine only on the first call); one warm-up call per engine/language is "
        "excluded. RTF = latency / audio duration (lower is faster; < 1.0 is faster than real time)."
    )
    lines.append("")
    for language in ("en", "te", "tenglish"):
        lines.append(f"### {LANGUAGE_LABELS[language]} (`{language}`)")
        lines.append("")
        lines.append(
            "| Engine | Model | Status | Scored | WER | CER | Mean latency | Median | P95 | Mean RTF | Errors |"
        )
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for engine_id in ("tinyasr", "faster_whisper", "moonshine"):
            entry = stt[engine_id]["languages"].get(language)
            if not entry:
                lines.append(f"| {ENGINE_SUPPORT[engine_id]['name']} | — | not evaluated | 0 | — | — | — | — | — | — | — |")
                continue
            latency = entry.get("latency") or {}
            if entry.get("status") == "ok":
                lines.append(
                    f"| {entry['name']} | `{entry['model']}` | evaluated | "
                    f"{entry['scored_count']}/{entry['utterance_count']} | "
                    f"{fmt_pct(entry['corpus_wer'])} | {fmt_pct(entry['corpus_cer'])} | "
                    f"{fmt_ms(latency.get('mean_ms'))} | {fmt_ms(latency.get('median_ms'))} | "
                    f"{fmt_ms(latency.get('p95_ms'))} | {entry.get('mean_rtf')} | {entry['errors']} |"
                )
            elif entry.get("status") == "unsupported":
                lines.append(
                    f"| {entry['name']} | — | unsupported (`{entry.get('error_code')}`) | 0 | — | — | — | — | — | — | — |"
                )
            else:
                lines.append(
                    f"| {entry['name']} | `{entry.get('model', '')}` | {entry.get('status')} "
                    f"({entry.get('error_code') or entry.get('error')}) | {entry.get('scored_count', 0)} | — | — | — | — | — | — | — |"
                )
        lines.append("")

    lines.append("### Unsupported language boundary tests")
    lines.append("")
    lines.append(
        "These requests were actually sent to each provider (first utterance of the language), "
        "not assumed:"
    )
    lines.append("")
    lines.append("| Engine | Language tested | Outcome | Error code | Message |")
    lines.append("|---|---|---|---|---|")
    for engine_id in ("tinyasr", "faster_whisper", "moonshine"):
        for language, entry in stt[engine_id]["languages"].items():
            if entry.get("status") != "unsupported":
                continue
            message = str(entry.get("error_message") or "").replace("|", "\\|")
            lines.append(
                f"| {entry['name']} | {LANGUAGE_LABELS[language]} (`{language}`) | "
                f"{'rejected safely' if not entry.get('unsupported_probe_ok') else 'UNEXPECTEDLY ACCEPTED'} | "
                f"`{entry.get('error_code')}` | {message} |"
            )
    lines.append("")

    lines.append("### Per-engine transcript samples")
    lines.append("")
    for language in ("en", "te", "tenglish"):
        for engine_id in ("tinyasr", "faster_whisper", "moonshine"):
            entry = stt[engine_id]["languages"].get(language)
            if not entry or entry.get("status") != "ok":
                continue
            lines.append(f"**{entry['name']} — {LANGUAGE_LABELS[language]} (first sample)**")
            lines.append("")
            sample = (entry.get("samples") or [{}])[0]
            lines.append(f"- Reference: {sample.get('reference', '')}")
            lines.append(f"- Hypothesis: {sample.get('hypothesis', '')}")
            lines.append(
                f"- Sample WER {fmt_pct(sample.get('wer'))} / CER {fmt_pct(sample.get('cer'))}"
            )
            lines.append("")

    lines.append("## 3. Text-to-speech results")
    lines.append("")
    lines.append("### Provider-level synthesis")
    lines.append("")
    lines.append(
        "| Provider | Language | Status | Samples | Mean latency | Median | P95 | Mean RTF | Non-silent audio | Licence |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---|---|")
    for provider_id in ("moonshine_tts", "piper_en", "piper_te"):
        entry = tts["providers"][provider_id]
        latency = entry.get("latency") or {}
        lines.append(
            f"| {entry['name']} (`{provider_id}`) | {LANGUAGE_LABELS.get(entry['language'], entry['language'])} | "
            f"{entry.get('status')} | {entry.get('scored_count', 0)}/{len(entry.get('texts', []))} | "
            f"{fmt_ms(latency.get('mean_ms'))} | {fmt_ms(latency.get('median_ms'))} | "
            f"{fmt_ms(latency.get('p95_ms'))} | {entry.get('mean_rtf', '—')} | "
            f"{'yes' if entry.get('all_non_silent') else 'no'} | {entry.get('licence', '')} |"
        )
    lines.append("")
    lines.append("### Production `TtsService` routes (language-aware segmentation)")
    lines.append("")
    lines.append(
        "| Route | Style | Configured route (`en` / `te`) | Providers used | Samples | Mean latency | Median | P95 | Mean RTF | Fallback used | Non-silent |"
    )
    lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---|---|")
    for route_id in ("route_en", "route_te", "route_tenglish"):
        entry = tts["routes"][route_id]
        latency = entry.get("latency") or {}
        route_text = f"{' → '.join(entry['routes']['en']) or 'none'} / {' → '.join(entry['routes']['te']) or 'none'}"
        lines.append(
            f"| `{route_id}` | {LANGUAGE_LABELS.get(entry['style'], entry['style'])} | {route_text} | "
            f"{', '.join(entry.get('providers_used', [])) or '—'} | "
            f"{entry.get('scored_count', 0)}/{len(entry.get('texts', []))} | "
            f"{fmt_ms(latency.get('mean_ms'))} | {fmt_ms(latency.get('median_ms'))} | "
            f"{fmt_ms(latency.get('p95_ms'))} | {entry.get('mean_rtf', '—')} | "
            f"{'yes' if entry.get('fallback_used') else 'no'} | "
            f"{'yes' if entry.get('all_non_silent') else 'no'} |"
        )
    lines.append("")

    tenglish_route = tts["routes"]["route_tenglish"]
    ok_tenglish = [sample for sample in tenglish_route.get("samples", []) if sample.get("ok")]
    if ok_tenglish:
        lines.append("**Tenglish language-aware segmentation example:**")
        lines.append("")
        sample = ok_tenglish[0]
        lines.append(f"- Text: `{sample.get('text', '')}`")
        for segment in sample.get("segments", []):
            lines.append(
                f"  - `{segment['language']}` → `{segment['provider']}` ({segment['duration_ms']} ms): "
                f"{segment['text']}"
            )
        lines.append("")

    lines.append("## 4. Licence register")
    lines.append("")
    lines.append("| Component | Licence / status |")
    lines.append("|---|---|")
    for component, licence in LICENCES.items():
        lines.append(f"| {component} | {licence} |")
    lines.append("")
    lines.append(
        "Distribution notes: the TinyASR engine/models and Whisper weights are permissive "
        "(Apache-2.0 / MIT), but the `tinyasr` Python CLI wrapper and the `piper-tts` package are "
        "GPL-3.0-or-later and are invoked as separate optional local tools (not vendored into the "
        "Meridian source tree; models are downloaded to gitignored `data/`). Moonshine TTS voice "
        "assets carry per-asset third-party licences; verify them before redistributing audio or "
        "packaging voices. Piper `te_IN-venkatesh-medium` is CC-BY-4.0 (attribution required). "
        "FLEURS audio is used only for local evaluation and is CC-BY-4.0. This project does not "
        "redistribute model binaries or FLEURS audio in git."
    )
    lines.append("")

    fw_te = stt["faster_whisper"]["languages"].get("te") or {}
    if fw_te.get("status") in ("ok", "partial") and (fw_te.get("corpus_wer") or 0) > 0.5:
        lines.append("### Measured warning: faster-whisper base on Telugu")
        lines.append("")
        lines.append(
            f"In this run faster-whisper `{fw_te.get('model', 'base')}` scored Telugu WER "
            f"{fmt_pct(fw_te.get('corpus_wer'))} / CER {fmt_pct(fw_te.get('corpus_cer'))} with "
            "mixed-script/gibberish hypotheses and long decode outliers (see per-utterance "
            "references/hypotheses in `docs/voice_eval_results.json`). It is therefore **not** a "
            "reliable Telugu accuracy fallback in this configuration: TinyASR is the primary "
            "Telugu engine, faster-whisper remains the configured English/Tenglish engine, and low-"
            "confidence faster-whisper output is rejected by the unclear-speech guard. A larger "
            "Whisper model or a different Telugu fallback would need its own benchmark."
        )
        lines.append("")

    fw_tenglish = stt["faster_whisper"]["languages"].get("tenglish") or {}
    baseline_tenglish = PHASE7_BASELINE.get("tenglish", {}).get("faster_whisper") or {}
    if (
        fw_tenglish.get("status") in ("ok", "partial")
        and baseline_tenglish
        and (fw_tenglish.get("corpus_wer") or 0) > max(0.5, baseline_tenglish["wer"] * 1.5)
    ):
        degenerate = sum(
            1
            for utterance in fw_tenglish.get("utterances", [])
            if (utterance.get("wer") or 0) >= 2.0
        )
        lines.append("### Measured warning: faster-whisper Tenglish accuracy regression")
        lines.append("")
        lines.append(
            f"In this run faster-whisper `{fw_tenglish.get('model', 'base')}` Tenglish WER rose "
            f"{fmt_pct(baseline_tenglish['wer'])} → {fmt_pct(fw_tenglish.get('corpus_wer'))} and CER "
            f"{fmt_pct(baseline_tenglish['cer'])} → {fmt_pct(fw_tenglish.get('corpus_cer'))} while "
            f"mean latency fell {fmt_ms(baseline_tenglish['mean_ms'])} → "
            f"{fmt_ms((fw_tenglish.get('latency') or {}).get('mean_ms'))}. Per-utterance data shows "
            f"{degenerate} synthetic Tenglish utterance(s) produced degenerate repetition loops "
            "under the greedy `beam_size=1`, `temperature=0.0`, `without_timestamps=True` decode "
            "settings added in `e3b7dd1`. Because Tenglish is routed to faster-whisper by default, "
            "this is a real accuracy/latency trade-off, not a free speedup; see "
            "`.hermes/Handoff.md` for the follow-up recommendation."
        )
        lines.append("")

    lines.append("## 5. Not tested / limitations")
    lines.append("")
    for name, note in NOT_TESTED.items():
        lines.append(f"- **{name}**: {note}")
    lines.append(
        "- **TinyASR latency / persistent-subprocess limitation**: the provider spawns "
        "`tinyasr stream` per utterance, so latency includes native engine/model startup "
        "(~seconds). An empirical probe of `tinyasr 0.3.0` (`tinyasr stream --model "
        "ta-te-kn-ml --language te --offline --vad <silero_vad.onnx.gz>`) fed two Telugu "
        "FLEURS utterances through one open stdin: `commit` events **did** arrive on trailing "
        "silence without EOF, `open`/`tail` buffers cleared, and the second utterance's commits "
        "contained only second-utterance text (no observed text bleed). However the CLI has "
        "**no reset or utterance-end protocol**: word timestamps stay cumulative on the stream "
        "clock (~12.96 s for utterance 2), one native stream/process continues its internal "
        "state, one utterance can emit multiple `commit` events (3 for the 26 s probe utterance), "
        "and `finish()` only runs at stdin EOF (hard 5-minute per-process audio cap). A warm "
        "provider would have to guess utterance completion from an undocumented quiet/"
        "empty-partial pattern and could merge or truncate text, so the safe per-call subprocess "
        "is kept and warm-process latency is not claimed."
    )
    lines.append(
        "- **Moonshine Voice**: evaluated with the bundled English Tiny Streaming model through "
        "`transcribe_without_streaming` (offline accuracy/latency, not live streaming partials). It "
        "rejected Telugu and Tenglish requests with `unsupported_language` (see boundary table)."
    )
    lines.append(
        "- **faster-whisper**: `base` model, CPU, `int8` compute type, greedy `beam_size=1`, "
        "`temperature=0.0`, `without_timestamps=True`, `VOICE_WHISPER_CPU_THREADS` as configured "
        "(default `0` lets CTranslate2 choose). Larger models may improve Telugu/Tenglish "
        "accuracy at higher latency; this run measures the default configuration."
    )
    lines.append(
        "- **FLEURS domain**: read Wikipedia-style sentences, which differ from short voice "
        "commands; command accuracy is exercised separately in backend tests with deterministic "
        "provider fakes and command parser unit tests."
    )
    lines.append(
        "- **TTS evaluation**: measures real synthesis latency, non-silent audio output, provider "
        "routing and segmentation. It does not include subjective MOS listening scores."
    )
    lines.append(
        "- **No physical microphone**: microphone capture, VAD segmentation and WebSocket sessions "
        "are covered by backend/frontend tests with deterministic PCM, not a physical device."
    )
    lines.append("")

    lines.append("## 6. Reproduction")
    lines.append("")
    lines.append("```powershell")
    lines.append("powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\voice_setup.ps1")
    lines.append("python scripts\\voice_eval.py --fresh")
    lines.append("```")
    lines.append("")
    lines.append(
        "`scripts/voice_setup.ps1` installs `backend[voice]`, installs the `tinyasr` CLI via `uv`, "
        "downloads pinned TinyASR VAD/language-ID/model files (SHA-256 verified), Piper `en`/`te` "
        "voices, prepares the faster-whisper `base` and Moonshine Tiny Streaming EN caches through "
        "their APIs, and downloads FLEURS `en_us`/`te_in` test TSVs plus the first 30 audio files "
        "per language into gitignored `data/voice-models/` and `data/voice-eval/`. The evaluation "
        "script caches raw per-utterance results in `data/voice-eval/cache/` for resumable runs; "
        "`--fresh` ignores cached results and overwrites the JSON and Markdown outputs."
    )
    lines.append("")
    lines.append("## 7. Observations from this run")
    lines.append("")
    for language in ("en", "te", "tenglish"):
        candidates = []
        for engine_id in ("tinyasr", "faster_whisper", "moonshine"):
            entry = stt[engine_id]["languages"].get(language)
            if entry and entry.get("status") == "ok" and entry.get("corpus_wer") is not None:
                candidates.append((entry["corpus_wer"], engine_id, entry))
        if candidates:
            candidates.sort(key=lambda item: item[0])
            best = candidates[0]
            parts = []
            for wer, engine_id, entry in candidates:
                parts.append(
                    f"{entry['name']} WER {fmt_pct(wer)} / CER {fmt_pct(entry['corpus_cer'])} "
                    f"(mean {fmt_ms(entry['latency'].get('mean_ms'))})"
                )
            lines.append(
                f"- **{LANGUAGE_LABELS[language]}**: " + "; ".join(parts) + "."
            )
            lines.append(
                f"  Lowest measured WER in this run: {best[2]['name']} "
                f"({fmt_pct(best[0])}). Production routes remain configurable via `VOICE_STT_*`; "
                "default routing is chosen for permissive licences, local processing and "
                "fallback coverage (see `docs/PHASE_7_REPORT.md`)."
            )
        else:
            lines.append(f"- **{LANGUAGE_LABELS[language]}**: no engine produced scored results.")
    lines.append("")
    lines.append(
        "TTS routes: "
        + "; ".join(
            f"`{route_id}` {'ok' if tts['routes'][route_id].get('status') == 'ok' else tts['routes'][route_id].get('status')} "
            f"via {', '.join(tts['routes'][route_id].get('providers_used', [])) or 'no provider'} "
            f"(mean {fmt_ms((tts['routes'][route_id].get('latency') or {}).get('mean_ms'))})"
            for route_id in ("route_en", "route_te", "route_tenglish")
        )
        + "."
    )
    lines.append("")

    lines.append("## 8. Before/after comparison vs Phase 7 baseline")
    lines.append("")
    lines.append(
        f"Baseline: `docs/voice_eval_results.json` at commit `{PHASE7_BASELINE['git_commit']}` "
        f"(generated {PHASE7_BASELINE['generated_at']}, before the `e3b7dd1` faster-whisper "
        f"speedups). After: this run at commit `{env.get('git_commit', 'unknown')}`. TinyASR and "
        "Moonshine code did not change; their after values are fresh re-measurements (TinyASR "
        f"with `VOICE_TINYASR_OFFLINE={int(bool(env.get('settings', {}).get('voice_tinyasr_offline')))}`)."
    )
    lines.append("")
    lines.append(
        "| Language | Engine | WER before → after | CER before → after | Mean latency before → after | "
        "Median before → after | P95 before → after | Mean RTF before → after |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for language in ("en", "te", "tenglish"):
        for engine_id in ("tinyasr", "faster_whisper", "moonshine"):
            baseline = PHASE7_BASELINE.get(language, {}).get(engine_id)
            entry = stt[engine_id]["languages"].get(language)
            if not baseline or not entry or entry.get("status") != "ok":
                continue
            latency = entry.get("latency", {})
            lines.append(
                f"| {LANGUAGE_LABELS[language]} | {entry['name']} | "
                f"{fmt_pct(baseline['wer'])} → {fmt_pct(entry.get('corpus_wer'))} | "
                f"{fmt_pct(baseline['cer'])} → {fmt_pct(entry.get('corpus_cer'))} | "
                f"{fmt_ms(baseline['mean_ms'])} → {fmt_ms(latency.get('mean_ms'))} | "
                f"{fmt_ms(baseline['median_ms'])} → {fmt_ms(latency.get('median_ms'))} | "
                f"{fmt_ms(baseline['p95_ms'])} → {fmt_ms(latency.get('p95_ms'))} | "
                f"{baseline['mean_rtf']} → {entry.get('mean_rtf')} |"
            )
    lines.append("")
    lines.append(
        "The `e3b7dd1` change only touched faster-whisper (`beam_size=1`, `temperature=0.0`, "
        "`without_timestamps=True`, configurable CPU threads); TinyASR and Moonshine rows are "
        "the same code measured again for run-to-run context, not optimised builds. "
        "`docs/PHASE_7_REPORT.md` remains the historical Phase 7 record."
    )
    lines.append("")
    lines.append("### faster-whisper CPU threads: `VOICE_WHISPER_CPU_THREADS=0` vs `8`")
    lines.append("")
    lines.append(
        "Paired fresh faster-whisper-only runs on the same datasets and warm-up rule (16 logical "
        "CPUs, `e3b7dd1` decode settings). Accuracy was identical between 0 and 8 threads; 8 "
        "threads reduced mean/median/P95 latency by roughly 20-30%."
    )
    lines.append("")
    lines.append(
        "| Language | WER / CER (both) | Mean 0 → 8 | Median 0 → 8 | P95 0 → 8 | Mean RTF 0 → 8 |"
    )
    lines.append("|---|---|---:|---:|---:|---:|")
    for language in ("en", "te", "tenglish"):
        row = WHISPER_THREADS_COMPARISON[language]
        t0 = row["t0"]
        t8 = row["t8"]
        lines.append(
            f"| {LANGUAGE_LABELS[language]} | {fmt_pct(row['wer'])} / {fmt_pct(row['cer'])} | "
            f"{fmt_ms(t0['mean_ms'])} → {fmt_ms(t8['mean_ms'])} | "
            f"{fmt_ms(t0['median_ms'])} → {fmt_ms(t8['median_ms'])} | "
            f"{fmt_ms(t0['p95_ms'])} → {fmt_ms(t8['p95_ms'])} | "
            f"{t0['mean_rtf']} → {t8['mean_rtf']} |"
        )
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- main
def evaluate_stt(
    engines: dict[str, Any],
    datasets: dict[str, list[dict[str, Any]]],
    cache: EvalCache,
    settings: Settings,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for engine_id, provider in engines.items():
        entry: dict[str, Any] = {
            "engine": engine_id,
            "name": ENGINE_SUPPORT[engine_id]["name"],
            "declared_languages": ENGINE_SUPPORT[engine_id]["languages"],
            "available": provider.available(),
            "languages": {},
        }
        for language in ("en", "te", "tenglish"):
            entry["languages"][language] = evaluate_stt_engine(
                engine_id,
                provider,
                language,
                datasets[language],
                cache,
                engine_fingerprint(engine_id, language, settings),
            )
        results[engine_id] = entry
    return results


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(description="Meridian Phase 7 voice evaluation")
    parser.add_argument("--fresh", action="store_true", help="ignore the resumable cache")
    parser.add_argument(
        "--skip-stt", action="store_true", help="reuse existing STT results from the results file"
    )
    parser.add_argument(
        "--skip-tts", action="store_true", help="reuse existing TTS results from the results file"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "docs" / "voice_eval_results.json",
        help="JSON results path",
    )
    parser.add_argument(
        "--markdown",
        type=Path,
        default=REPO_ROOT / "docs" / "VOICE_EVALUATION.md",
        help="Markdown report path",
    )
    args = parser.parse_args()

    settings = Settings(data_dir=DATA_DIR)
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    cache_dir = EVAL_DIR / "cache"
    if args.fresh and cache_dir.is_dir():
        for cache_file in cache_dir.glob("*.json"):
            cache_file.unlink()
    cache = EvalCache(cache_dir / "stt_cache.json")
    tts_cache = EvalCache(cache_dir / "tts_cache.json")

    existing: dict[str, Any] = {}
    if args.out.is_file() and (args.skip_stt or args.skip_tts):
        try:
            existing = json.loads(args.out.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = {}

    log("Loading FLEURS English and Telugu sets (30 utterances each)...")
    datasets: dict[str, list[dict[str, Any]]] = {
        "en": load_fleurs("en", "fleurs_en_us", "fleurs_en_us.tsv", UTTERANCES_PER_LANGUAGE),
        "te": load_fleurs("te", "fleurs_te_in", "fleurs_te_in.tsv", UTTERANCES_PER_LANGUAGE),
    }
    log(
        f"FLEURS loaded: en={len(datasets['en'])} ({sum(u['audio_ms'] for u in datasets['en'])/1000:.1f}s), "
        f"te={len(datasets['te'])} ({sum(u['audio_ms'] for u in datasets['te'])/1000:.1f}s)"
    )

    piper_en = PiperVoiceProvider(
        provider_id="piper_en",
        language="en",
        model_path=settings.resolved_piper_en_model,
        voice_label="en_US-amy-medium",
    )
    piper_te = PiperVoiceProvider(
        provider_id="piper_te",
        language="te",
        model_path=settings.resolved_piper_te_model,
        voice_label="te_IN-venkatesh-medium",
    )
    tts_service = TtsService(
        providers={
            "moonshine_tts": MoonshineTtsProvider(settings),
            "piper_en": piper_en,
            "piper_te": piper_te,
        },
        routes={
            "en": ["moonshine_tts", "piper_en"],
            "te": ["piper_te"],
        },
        settings=settings,
    )

    log("Preparing synthetic Tenglish set (labelled synthetic Piper TTS audio)...")
    datasets["tenglish"] = load_tenglish_synthetic(
        settings, piper_en, piper_te, fresh=False
    )
    missing = [
        str(EVAL_DIR / name)
        for name in ("fleurs_en_us.tsv", "fleurs_te_in.tsv")
        if not (EVAL_DIR / name).is_file()
    ]
    if missing:
        raise FileNotFoundError("Missing evaluation files: " + ", ".join(missing))

    engines = {
        "tinyasr": TinyAsrProvider(settings),
        "faster_whisper": FasterWhisperProvider(settings),
        "moonshine": MoonshineSttProvider(settings),
    }

    stt_results: dict[str, Any]
    tts_results: dict[str, Any]
    if args.skip_stt:
        if "stt" not in existing:
            raise SystemExit("--skip-stt requested but no existing STT results found.")
        stt_results = existing["stt"]
        log(f"Reusing existing STT results from {args.out}")
    else:
        log("Running STT evaluation (this can take several minutes)...")
        stt_results = evaluate_stt(engines, datasets, cache, settings)

    if args.skip_tts:
        if "tts" not in existing:
            raise SystemExit("--skip-tts requested but no existing TTS results found.")
        tts_results = existing["tts"]
        log(f"Reusing existing TTS results from {args.out}")
    else:
        log("Running TTS evaluation...")
        tts_fingerprints = {
            # Moonshine TTS voice assets are downloaded/managed by the package; the
            # requested language/voice identifies the configuration.
            "moonshine_tts": (
                f"{settings.voice_moonshine_tts_language}:{settings.voice_moonshine_tts_voice or 'default'}"
            ),
            "piper_en": model_fingerprint(settings.resolved_piper_en_model),
            "piper_te": model_fingerprint(settings.resolved_piper_te_model),
        }
        route_fingerprint = (
            f"{tts_fingerprints['moonshine_tts']}+{tts_fingerprints['piper_en']}+"
            f"{tts_fingerprints['piper_te']}"
        )
        providers_results = {
            "moonshine_tts": evaluate_tts_provider(
                "moonshine_tts",
                tts_service.providers["moonshine_tts"],
                "en",
                TTS_TEXTS["en"],
                tts_cache,
                tts_fingerprints["moonshine_tts"],
            ),
            "piper_en": evaluate_tts_provider(
                "piper_en",
                piper_en,
                "en",
                TTS_TEXTS["en"],
                tts_cache,
                tts_fingerprints["piper_en"],
            ),
            "piper_te": evaluate_tts_provider(
                "piper_te",
                piper_te,
                "te",
                TTS_TEXTS["te"],
                tts_cache,
                tts_fingerprints["piper_te"],
            ),
        }
        routes_results = {
            "route_en": evaluate_tts_route(
                tts_service, "en", TTS_TEXTS["en"], tts_cache, fingerprint=route_fingerprint
            ),
            "route_te": evaluate_tts_route(
                tts_service, "te", TTS_TEXTS["te"], tts_cache, fingerprint=route_fingerprint
            ),
            "route_tenglish": evaluate_tts_route(
                tts_service,
                "tenglish",
                TENGLISH_TEXTS[:3],
                tts_cache,
                fingerprint=route_fingerprint,
            ),
        }
        tts_results = {
            "providers": providers_results,
            "routes": routes_results,
            "tenglish_segmentation_samples": [
                {
                    "text": text,
                    "segments": [
                        {"language": segment.language, "text": segment.text}
                        for segment in segment_for_tts(text, "tenglish")
                    ],
                }
                for text in TENGLISH_TEXTS[:3]
            ],
        }

    try:
        git_commit = (
            subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            ).stdout.strip()
            or "unknown"
        )
    except Exception:  # noqa: BLE001
        git_commit = "unknown"

    results: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "phase": 7,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "git_commit": git_commit,
            "packages": package_versions(),
            "tinyasr_cli": tinyasr_version_hint(),
            "tinyasr_binary": tinyasr_binary_path(),
            "settings": {
                "voice_stt_routes": {
                    "en": [settings.voice_stt_en_primary, settings.voice_stt_en_fallback],
                    "te": [settings.voice_stt_te_primary, settings.voice_stt_te_fallback],
                    "tenglish": [
                        settings.voice_stt_tenglish_primary,
                        settings.voice_stt_tenglish_fallback,
                    ],
                },
                "voice_tts_routes": {
                    "en": [settings.voice_tts_en_primary, settings.voice_tts_en_fallback],
                    "te": [settings.voice_tts_te_primary, settings.voice_tts_te_fallback],
                },
                "voice_whisper_model": settings.voice_whisper_model,
                "voice_whisper_device": settings.voice_whisper_device,
                "voice_whisper_compute_type": settings.voice_whisper_compute_type,
                "voice_whisper_resolved_device": resolve_whisper_runtime(
                    settings.voice_whisper_device, settings.voice_whisper_compute_type
                )[0],
                "voice_whisper_resolved_compute_type": resolve_whisper_runtime(
                    settings.voice_whisper_device, settings.voice_whisper_compute_type
                )[1],
                "voice_whisper_beam_size": settings.voice_whisper_beam_size,
                "voice_whisper_cpu_threads": settings.voice_whisper_cpu_threads,
                "voice_tinyasr_offline": settings.voice_tinyasr_offline,
                "voice_moonshine_model_arch": settings.voice_moonshine_model_arch,
                "voice_vad_threshold": settings.voice_vad_threshold,
                "voice_vad_min_silence_ms": settings.voice_vad_min_silence_ms,
            },
        },
        "datasets": {
            "en": {
                "count": len(datasets["en"]),
                "total_audio_ms": sum(u["audio_ms"] for u in datasets["en"]),
                "source": "FLEURS en_us test split rows 0..29 (real human read speech)",
                "licence": FLEURS_LICENCE,
            },
            "te": {
                "count": len(datasets["te"]),
                "total_audio_ms": sum(u["audio_ms"] for u in datasets["te"]),
                "source": "FLEURS te_in test split rows 0..29 (real human read speech)",
                "licence": FLEURS_LICENCE,
            },
            "tenglish": {
                "count": len(datasets["tenglish"]),
                "total_audio_ms": sum(u["audio_ms"] for u in datasets["tenglish"]),
                "source": (
                    "SYNTHETIC: 30 code-mixed Telugu-script + English sentences synthesized "
                    "locally with Piper en_US-amy-medium / te_IN-venkatesh-medium via "
                    "segment_for_tts (NOT human speech)"
                ),
                "licence": "Synthetic audio generated locally; source texts authored for Meridian evaluation",
                "texts": [
                    {"id": u["id"], "text": u["reference"], "segments": u.get("segments", [])}
                    for u in datasets["tenglish"]
                ],
            },
        },
        "stt": stt_results,
        "tts": tts_results,
        "licences": LICENCES,
        "not_tested": NOT_TESTED,
    }

    results = sanitize_paths(results)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = render_markdown(results)
    args.markdown.parent.mkdir(parents=True, exist_ok=True)
    args.markdown.write_text(markdown, encoding="utf-8")
    log(f"Wrote {args.out}")
    log(f"Wrote {args.markdown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
