"""faster-whisper runtime fallback: CUDA reported but CUDA runtime libraries missing.

These unit tests use deterministic fake models; the real CUDA-load/inference failure and
CPU int8 fallback were additionally exercised by the Phase 9 real voice smoke on this host
(see docs/PHASE_9_REPORT.md). A working CUDA GPU success path was not available to test.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from meridian.core.config import Settings
from meridian.voice import stt as stt_module
from meridian.voice.stt import FasterWhisperProvider, STTError


class _FakeModel:
    def __init__(self, *, fail: Exception | None = None, text: str = "Hello world") -> None:
        self.fail = fail
        self.text = text
        self.calls = 0

    def transcribe(self, _samples: Any, **_kwargs: Any) -> tuple[Any, None]:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        segment = SimpleNamespace(text=self.text, avg_logprob=-0.1, no_speech_prob=0.01)
        return iter([segment]), None


PCM = b"\x00\x00" * 2000  # 0.125 s of silence at 16 kHz, above the minimum length


def test_auto_device_falls_back_to_cpu_when_cuda_inference_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    assert settings.voice_whisper_device == "auto"
    provider = FasterWhisperProvider(settings)
    monkeypatch.setattr(stt_module, "_detect_cuda_available", lambda: True)
    cuda_model = _FakeModel(
        fail=RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
    )
    cpu_model = _FakeModel(text="Hello from CPU")
    built: list[tuple[str, str]] = []

    def fake_build(device: str, compute_type: str) -> _FakeModel:
        built.append((device, compute_type))
        return cuda_model if device == "cuda" else cpu_model

    monkeypatch.setattr(provider, "_build_model", fake_build)

    result = provider._transcribe_sync(PCM, "en")
    assert result.text == "Hello from CPU"
    assert result.provider == "faster_whisper"
    assert result.language == "en"
    assert provider._resolved_device == "cpu"
    assert provider._resolved_compute_type == "int8"
    assert built == [("cuda", "float16"), ("cpu", "int8")]
    assert cuda_model.calls == 1 and cpu_model.calls == 1

    # The CPU model is cached: a second call does not rebuild or retry CUDA.
    second = provider._transcribe_sync(PCM, "en")
    assert second.text == "Hello from CPU"
    assert built == [("cuda", "float16"), ("cpu", "int8")]
    assert cuda_model.calls == 1 and cpu_model.calls == 2


def test_explicit_cuda_device_failure_is_reported_not_silently_downgraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        data_dir=tmp_path,
        voice_whisper_device="cuda",
        voice_whisper_compute_type="float16",
    )
    provider = FasterWhisperProvider(settings)
    cuda_model = _FakeModel(
        fail=RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
    )
    built: list[tuple[str, str]] = []

    def fake_build(device: str, compute_type: str) -> _FakeModel:
        built.append((device, compute_type))
        return cuda_model

    monkeypatch.setattr(provider, "_build_model", fake_build)

    with pytest.raises(STTError) as exc:
        provider._transcribe_sync(PCM, "en")
    assert exc.value.code == "stt_failed"
    assert built == [("cuda", "float16")]
    assert provider._resolved_device == "cuda"
