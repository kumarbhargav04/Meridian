"""Unit tests for scripts/voice_eval.py scoring, cache fingerprints and markdown output."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from meridian.core.config import Settings

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("av") is None,
    reason="PyAV is required to import the voice evaluation script (install backend[voice])",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import voice_eval as ve  # noqa: E402


def test_normalization_keeps_telugu_marks_and_scores_wer_and_cer() -> None:
    reference = "అదే విధంగా, షెంగెన్ వీసా ఉంటే!"
    normalized = ve.normalize_text(reference, "te")
    assert "," not in normalized and "!" not in normalized
    # Combining vowel signs from Telugu must survive normalization.
    assert "\u0c3e" in normalized and "\u0c4d" in normalized
    assert normalized.startswith("అదే విధంగా")

    exact = ve.score_pair("Hello, world!", "hello world", "en")
    assert exact["wer"] == 0.0 and exact["cer"] == 0.0

    mismatch = ve.score_pair("one two three", "one four three", "en")
    assert mismatch["word_errors"] == 1
    assert mismatch["ref_words"] == 3
    assert mismatch["wer"] == pytest.approx(1 / 3, abs=1e-4)
    assert 0 < mismatch["cer"] < 1

    empty_hyp = ve.score_pair("battery report verified", "", "en")
    assert empty_hyp["wer"] == 1.0 and empty_hyp["cer"] == 1.0


def test_latency_stats_and_percentile() -> None:
    stats = ve.latency_stats([100, 200, 300, 400, 500])
    assert stats["count"] == 5
    assert stats["mean_ms"] == 300
    assert stats["median_ms"] == 300
    assert stats["min_ms"] == 100 and stats["max_ms"] == 500
    assert stats["p95_ms"] == 500
    assert ve.percentile([10.0, 20.0, 30.0], 95) == 30.0
    assert ve.latency_stats([]) == {}


def test_engine_fingerprint_tracks_model_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = Settings(data_dir=tmp_path, voice_whisper_device="cpu", voice_whisper_compute_type="int8")
    assert ve.engine_fingerprint("tinyasr", "en", base) == "en-es-it-pt:offline=0"
    assert ve.engine_fingerprint("tinyasr", "te", base) == "ta-te-kn-ml:offline=0"
    assert ve.engine_fingerprint("faster_whisper", "te", base) == "base:cpu:int8:beam=1:threads=0"
    assert ve.engine_fingerprint("moonshine", "en", base) == "tiny_streaming"

    changed = Settings(
        data_dir=tmp_path,
        voice_whisper_device="cpu",
        voice_whisper_compute_type="int8",
        voice_whisper_model="small",
    )
    assert ve.engine_fingerprint("faster_whisper", "te", changed) != ve.engine_fingerprint(
        "faster_whisper", "te", base
    )
    changed_decode = Settings(
        data_dir=tmp_path,
        voice_whisper_device="cpu",
        voice_whisper_compute_type="int8",
        voice_whisper_beam_size=5,
        voice_whisper_cpu_threads=8,
    )
    assert (
        ve.engine_fingerprint("faster_whisper", "te", changed_decode)
        == "base:cpu:int8:beam=5:threads=8"
    )
    explicit_runtime = Settings(
        data_dir=tmp_path,
        voice_whisper_device="cpu",
        voice_whisper_compute_type="float32",
    )
    assert (
        ve.engine_fingerprint("faster_whisper", "te", explicit_runtime)
        == "base:cpu:float32:beam=1:threads=0"
    )
    changed_arch = Settings(data_dir=tmp_path, voice_moonshine_model_arch="base_streaming")
    assert ve.engine_fingerprint("moonshine", "en", changed_arch) == "base_streaming"


def test_engine_fingerprint_auto_runtime_follows_hardware(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meridian.voice import stt

    auto = Settings(data_dir=tmp_path)
    monkeypatch.setattr(stt, "_detect_cuda_available", lambda: True)
    assert (
        ve.engine_fingerprint("faster_whisper", "en", auto)
        == "base:cuda:float16:beam=1:threads=0"
    )
    monkeypatch.setattr(stt, "_detect_cuda_available", lambda: False)
    assert (
        ve.engine_fingerprint("faster_whisper", "en", auto)
        == "base:cpu:int8:beam=1:threads=0"
    )


def test_sanitize_paths_scrubs_home_from_strings_lists_and_tuples() -> None:
    home = str(Path.home())
    payload = {
        "binary": f"{home}\\.local\\bin\\tinyasr.exe",
        "available": (True, f"binary: {home}\\.local\\bin\\tinyasr.EXE"),
        "nested": [f"CLI: {home.replace(chr(92), '/')}/Scripts/moonshine-voice.EXE"],
        "count": 3,
    }
    sanitized = ve.sanitize_paths(payload)
    text = str(sanitized)
    assert home not in text
    assert sanitized["binary"] == "~\\.local\\bin\\tinyasr.exe"
    assert sanitized["available"][1].startswith("binary: ~")
    assert sanitized["nested"][0].startswith("CLI: ~/")
    assert sanitized["count"] == 3


def test_model_fingerprint_hashes_file_content(tmp_path: Path) -> None:
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"first-version")
    first = ve.model_fingerprint(model)
    assert first.startswith("voice.onnx:")
    model.write_bytes(b"second-version")
    second = ve.model_fingerprint(model)
    assert second != first
    assert ve.model_fingerprint(tmp_path / "missing.onnx") == "missing.onnx:missing"


def test_eval_cache_roundtrip(tmp_path: Path) -> None:
    cache = ve.EvalCache(tmp_path / "cache.json")
    assert cache.get("missing") is None
    cache.put("stt|x", {"ok": True, "text": "hello"})
    reloaded = ve.EvalCache(tmp_path / "cache.json")
    assert reloaded.get("stt|x") == {"ok": True, "text": "hello"}
