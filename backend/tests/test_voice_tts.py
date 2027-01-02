"""TTS routing/segmentation, service status/disclosure and synthesis payloads."""

from __future__ import annotations

import asyncio
import base64
import io
import sys
import time
import wave

import pytest

from meridian.core.config import Settings
from meridian.voice.audio import silence_pcm
from meridian.voice.service import VoiceService
from meridian.voice.schemas import RawTtsAudio, VoiceError
from meridian.voice.tts import (
    INTER_SEGMENT_SILENCE_MS,
    MAX_TTS_CHARS,
    MoonshineTtsProvider,
    PiperVoiceProvider,
    TtsError,
    TtsService,
)
from tests.voice_fakes import FakeSTT, FakeTTS, FakeVadEngine


def make_service(tmp_path, **overrides) -> tuple[Settings, VoiceService, dict[str, FakeTTS]]:
    settings = Settings(_env_file=None, data_dir=tmp_path, **overrides)  # type: ignore[call-arg]
    tts = {
        "moonshine_tts": FakeTTS("moonshine_tts", "en", fill_byte=0x01),
        "piper_en": FakeTTS("piper_en", "en", fill_byte=0x03),
        "piper_te": FakeTTS("piper_te", "te", fill_byte=0x02),
    }
    service = VoiceService(
        settings,
        None,
        None,
        stt_providers={},
        tts_providers=tts,
        vad_factory=FakeVadEngine,
    )
    return settings, service, tts


def test_tts_routes_english_to_moonshine_and_telugu_to_piper(tmp_path) -> None:
    settings, service, fakes = make_service(tmp_path)
    assert service.tts_routes == {
        "en": ["moonshine_tts", "piper_en"],
        "te": ["piper_te"],
    }
    result = service.synthesize("Hello world", "en")
    assert result["provider"] == "moonshine_tts"
    assert result["language"] == "en"
    assert result["sample_rate"] == 16000
    assert result["audio_format"] == "pcm_s16le"
    assert result["processing_location"] == "local"
    assert result["fallback_used"] is False
    pcm = base64.b64decode(result["pcm_base64"])
    assert pcm == bytes([0x01, 0x00]) * 160
    assert result["duration_ms"] == 10
    assert result["segments"][0]["language"] == "en"
    assert "Hello" in result["segments"][0]["text"]
    assert fakes["moonshine_tts"].calls and not fakes["piper_te"].calls

    telugu = service.synthesize("నమస్తే", "te")
    assert telugu["provider"] == "piper_te"
    assert base64.b64decode(telugu["pcm_base64"]) == bytes([0x02, 0x00]) * 160
    assert fakes["piper_te"].calls[-1]["language"] == "te"


def test_tts_tenglish_splits_language_aware_segments_and_joins_with_silence(tmp_path) -> None:
    _settings, service, fakes = make_service(tmp_path)
    result = service.synthesize("Hello నమస్తే please", "tenglish")
    segments = result["segments"]
    assert [s["language"] for s in segments] == ["en", "te", "en"]
    assert [s["text"] for s in segments] == ["Hello", "నమస్తే", "please"]
    assert [s["provider"] for s in segments] == ["moonshine_tts", "piper_te", "moonshine_tts"]
    assert result["provider"] == "moonshine_tts+piper_te"
    pcm = base64.b64decode(result["pcm_base64"])
    en_chunk = bytes([0x01, 0x00]) * 160
    te_chunk = bytes([0x02, 0x00]) * 160
    gap = silence_pcm(INTER_SEGMENT_SILENCE_MS, 16000)
    assert pcm == en_chunk + gap + te_chunk + gap + en_chunk
    assert [call["language"] for call in fakes["piper_te"].calls] == ["te"]
    assert [call["language"] for call in fakes["moonshine_tts"].calls] == ["en", "en"]


def test_tts_fallback_when_primary_unavailable_or_fails(tmp_path) -> None:
    _settings, service, fakes = make_service(tmp_path)
    fakes["moonshine_tts"].available_flag = False
    result = service.synthesize("Hello", "en")
    assert result["provider"] == "piper_en"
    assert result["fallback_used"] is True
    assert base64.b64decode(result["pcm_base64"]) == bytes([0x03, 0x00]) * 160

    fakes["moonshine_tts"].available_flag = True
    fakes["moonshine_tts"].error = TtsError("tts_failed", "primary broke")
    result2 = service.synthesize("Hello", "en")
    assert result2["provider"] == "piper_en"
    assert result2["fallback_used"] is True

    fakes["piper_en"].available_flag = False
    with pytest.raises(TtsError) as excinfo:
        service.synthesize("Hello", "en")
    # the last provider failure is surfaced (not masked as "unavailable")
    assert excinfo.value.code == "tts_failed" and excinfo.value.status_code == 502


def test_tts_rejects_empty_long_and_unsupported_input(tmp_path) -> None:
    settings, service, _fakes = make_service(tmp_path)
    for text in ("", "   "):
        with pytest.raises(TtsError) as excinfo:
            service.synthesize(text, "en")
        assert excinfo.value.code == "empty_text"
    with pytest.raises(TtsError) as excinfo:
        service.synthesize("a" * (MAX_TTS_CHARS + 1), "en")
    assert excinfo.value.code == "text_too_long"
    with pytest.raises(TtsError) as excinfo:
        service.synthesize("hello", "french")
    assert excinfo.value.code == "unsupported_language"
    settings.voice_enabled = False
    with pytest.raises(VoiceError) as excinfo2:
        service.synthesize("hello", "en")
    assert excinfo2.value.code == "voice_disabled"
    settings.voice_enabled = True
    settings.voice_tts_enabled = False
    with pytest.raises(VoiceError) as excinfo3:
        service.synthesize("hello", "en")
    assert excinfo3.value.code == "tts_disabled"


def test_tts_resamples_provider_rate_to_16k(tmp_path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    slow = FakeTTS("moonshine_tts", "en", sample_rate=8000, samples=80)  # 10 ms at 8 kHz
    service = VoiceService(
        settings,
        None,
        None,
        stt_providers={},
        tts_providers={"moonshine_tts": slow},
        vad_factory=FakeVadEngine,
    )
    result = service.synthesize("hi", "en")
    pcm = base64.b64decode(result["pcm_base64"])
    # 80 samples at 8 kHz becomes ~160 samples (~320 bytes) at 16 kHz
    assert 316 <= len(pcm) <= 320
    assert len(pcm) % 2 == 0
    assert result["segments"][0]["sample_rate"] == 16000
    assert result["segments"][0]["duration_ms"] == 10


def test_tts_empty_provider_audio_is_skipped(tmp_path) -> None:
    class EmptyTTS(FakeTTS):
        def synthesize(self, text: str, language: str) -> RawTtsAudio:
            self.calls.append({"text": text, "language": language})
            return RawTtsAudio(pcm=b"", sample_rate=16000)

    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    empty = EmptyTTS("moonshine_tts", "en")
    fallback = FakeTTS("piper_en", "en", fill_byte=0x03)
    service = VoiceService(
        settings,
        None,
        None,
        stt_providers={},
        tts_providers={"moonshine_tts": empty, "piper_en": fallback},
        vad_factory=FakeVadEngine,
    )
    result = service.synthesize("hi", "en")
    assert result["provider"] == "piper_en"
    assert result["fallback_used"] is True


def test_status_local_disclosure_and_remote_disclosure(tmp_path) -> None:
    settings, service, _fakes = make_service(tmp_path)
    status = service.status()
    assert status["enabled"] is True
    assert status["processing_location"] == "local"
    assert status["remote_processing"] is False
    assert status["remote_processing_possible"] is False
    assert status["raw_audio_stored"] is False
    assert "locally" in status["disclosure"]
    assert "never written to disk" in status["disclosure"]
    assert status["modes"] == ["ptt", "live"]
    assert status["languages"] == ["en", "te", "tenglish"]
    assert status["stt"]["routes"]["en"] == ["tinyasr", "faster_whisper"]
    assert status["stt"]["routes"]["te"] == ["tinyasr", "faster_whisper"]
    assert status["stt"]["routes"]["tenglish"] == ["faster_whisper"]
    assert status["tts"]["routes"] == {"en": ["moonshine_tts", "piper_en"], "te": ["piper_te"]}
    provider_ids = [p["id"] for p in status["tts"]["providers"]]
    assert set(provider_ids) == {"moonshine_tts", "piper_en", "piper_te"}
    assert status["vad"]["name"] == "Silero VAD" and status["vad"]["licence"] == "MIT"
    assert status["limits"]["max_tts_chars"] == MAX_TTS_CHARS

    # A remote provider is disclosed explicitly, both globally and per language.
    remote = FakeTTS("remote_tts", "en", processing_location="remote")
    settings2 = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path,
        voice_tts_en_primary="remote_tts",
        voice_tts_en_fallback="",
        voice_stt_tenglish_primary="remote_stt",
        voice_stt_tenglish_fallback="",
    )
    fake_remote_stt = FakeSTT("remote_stt", processing_location="remote")
    service2 = VoiceService(
        settings2,
        None,
        None,
        stt_providers={"remote_stt": fake_remote_stt},
        tts_providers={"remote_tts": remote},
        vad_factory=FakeVadEngine,
    )
    remote_status = service2.status()
    assert remote_status["processing_location"] == "remote"
    assert remote_status["remote_processing"] is True
    assert remote_status["remote_processing_possible"] is True
    assert "Remote processing" in remote_status["disclosure"]
    assert "never written to disk" in remote_status["disclosure"]
    assert "Remote processing" in remote_status["disclosure_by_language"]["tenglish"]
    # English TTS is remote, so English disclosure is remote too.
    assert "Remote processing" in remote_status["disclosure_by_language"]["en"]
    assert "locally" in remote_status["disclosure_by_language"]["te"]


def test_status_reports_unavailable_providers_and_disabled_voice(tmp_path) -> None:
    settings, service, fakes = make_service(tmp_path)
    fakes["moonshine_tts"].available_flag = False
    fakes["moonshine_tts"].available_detail = "missing CLI"
    entry = next(p for p in service.status()["tts"]["providers"] if p["id"] == "moonshine_tts")
    assert entry["available"] is False and entry["detail"] == "missing CLI"
    settings.voice_enabled = False
    assert service.status()["enabled"] is False


def test_provider_availability_reports_missing_models(tmp_path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    piper = PiperVoiceProvider(
        provider_id="piper_te",
        language="te",
        model_path=tmp_path / "missing.onnx",
        voice_label="te_IN-venkatesh-medium",
    )
    ok, detail = piper.available()
    assert ok is False and "not found" in detail
    assert "GPL-3.0-or-later" in piper.descriptor.licence
    assert "CC-BY-4.0" in piper.descriptor.licence
    with pytest.raises(TtsError) as excinfo:
        piper.synthesize("నమస్తే", "en")
    assert excinfo.value.status_code == 422

    moonshine = MoonshineTtsProvider(settings)
    assert "MIT" in moonshine.descriptor.licence
    assert "third-party" in moonshine.descriptor.licence
    with pytest.raises(TtsError) as excinfo2:
        moonshine.synthesize("నమస్తే", "te")
    assert excinfo2.value.code == "unsupported_language"


def test_tts_service_respects_routes_without_providers(tmp_path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    service = TtsService({}, {"en": [], "te": []}, settings)
    with pytest.raises(TtsError) as excinfo:
        service.synthesize("hello", "en")
    assert excinfo.value.code == "tts_unavailable"
    assert service.available_for("en") is False
    assert service.available_for("tenglish") is False


def test_moonshine_tts_async_cancellation_terminates_subprocess(tmp_path) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        data_dir=tmp_path,
        voice_moonshine_tts_timeout_seconds=30,
    )
    started = tmp_path / "started.txt"
    survived = tmp_path / "survived.txt"
    script = (
        "import pathlib, sys, time\n"
        f"pathlib.Path({str(started)!r}).write_text(str(__import__('os').getpid()))\n"
        "time.sleep(1.5)\n"
        f"pathlib.Path({str(survived)!r}).write_text('alive')\n"
        "time.sleep(60)\n"
    )

    class SlowProvider(MoonshineTtsProvider):
        def _command_args(self, text: str) -> list[str]:
            return [sys.executable, "-c", script]

    provider = SlowProvider(settings)

    async def scenario() -> float:
        task = asyncio.create_task(provider.synthesize_async("hello", "en"))
        deadline = time.monotonic() + 5
        while not started.is_file() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert started.is_file(), "subprocess did not start"
        cancelled_at = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return time.monotonic() - cancelled_at

    elapsed = asyncio.run(scenario())
    assert elapsed < 4.0
    # Give an unterminated fake CLI enough time to write its survival marker.
    time.sleep(2.0)
    assert not survived.exists(), "Moonshine TTS subprocess was not terminated on cancellation"


def test_moonshine_tts_failure_message_does_not_leak_cli_stderr() -> None:
    error = MoonshineTtsProvider._failed(1, b"Traceback\nC:\\Users\\someone\\secret-model-path\n")
    assert error.code == "tts_failed"
    assert "secret-model-path" not in error.message
    assert "server logs" in error.message


def test_wav_roundtrip_for_moonshine_style_output() -> None:
    # Moonshine CLI output is a 24 kHz PCM WAV; verify our decoder handles that rate.
    from meridian.voice.audio import wav_bytes_to_pcm16

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x01\x00" * 240)
    pcm, rate = wav_bytes_to_pcm16(buffer.getvalue())
    assert rate == 24000 and len(pcm) == 480
