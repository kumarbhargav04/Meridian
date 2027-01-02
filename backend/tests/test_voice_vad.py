"""Silero VAD segmenter state machine, TinyASR stream parsing and provider routing."""

from __future__ import annotations

import importlib.util
import json

import pytest

from meridian.core.config import Settings
from meridian.voice.schemas import STTResult, VoiceError, VoiceUnavailableError
from meridian.voice.stt import (
    FasterWhisperProvider,
    MoonshineSttProvider,
    SttRouter,
    TinyAsrProvider,
    STTError,
    join_tinyasr_words,
    parse_tinyasr_stream,
)
from meridian.voice.vad import (
    FRAME_BYTES,
    FRAME_SAMPLES,
    VadConfig,
    VadSegmenter,
    silero_availability,
)
from tests.voice_fakes import FakeSTT, FakeVadEngine, frame_pcm


def make_vad(**overrides: object) -> VadSegmenter:
    from dataclasses import replace

    config = VadConfig(
        threshold=0.5,
        neg_threshold=0.35,
        min_speech_ms=96,  # 3 frames
        min_silence_ms=96,  # 3 frames
        speech_pad_ms=64,  # 2 frames
        max_utterance_ms=5000,
    )
    config = replace(config, **overrides)
    return VadSegmenter(FakeVadEngine(), config)


def test_vad_segmenter_emits_speech_end_with_preroll_padding() -> None:
    segmenter = make_vad()
    # 2 silent preroll frames, 4 speech frames, 3 silent frames to end.
    pcm = frame_pcm(active=False) * 2 + frame_pcm(active=True) * 4 + frame_pcm(active=False) * 3
    events = segmenter.feed(pcm)
    assert [e.kind for e in events] == ["speech_start", "speech_end"]
    utterance = events[1].pcm
    # preroll frames are included in the utterance and it ends with the silence frames
    assert len(utterance) == FRAME_BYTES * (2 + 4 + 3)
    assert utterance[: FRAME_BYTES * 2] == b"\x00" * (FRAME_BYTES * 2)
    assert segmenter.speech_active is False


def test_vad_segmenter_handles_arbitrary_chunk_boundaries() -> None:
    segmenter = make_vad()
    pcm = frame_pcm(active=True) * 4 + frame_pcm(active=False) * 3
    events = []
    for i in range(0, len(pcm), 100):
        events.extend(segmenter.feed(pcm[i : i + 100]))
    assert [e.kind for e in events] == ["speech_start", "speech_end"]
    assert len(events[1].pcm) == len(pcm)


def test_vad_segmenter_discards_short_speech() -> None:
    segmenter = make_vad()
    # 1 speech frame (< 96 ms min speech) then enough silence to close the utterance.
    events = []
    events.extend(segmenter.feed(frame_pcm(active=True) + frame_pcm(active=False) * 4))
    assert any(e.kind == "speech_discard" for e in events)
    # Also check closing via a second feed after speech had already stopped (long min silence)
    segmenter2 = make_vad(min_silence_ms=160)
    segmenter2.feed(frame_pcm(active=True) + frame_pcm(active=False) * 3)
    events2 = segmenter2.feed(frame_pcm(active=False) * 3)
    assert any(e.kind == "speech_discard" for e in events2)


def test_vad_segmenter_max_utterance_forces_end() -> None:
    segmenter = make_vad(max_utterance_ms=128)  # 4 frames
    events = segmenter.feed(frame_pcm(active=True) * 8)
    assert events[-1].kind == "speech_end"
    assert len(events[-1].pcm) == FRAME_BYTES * 4
    assert segmenter.speech_active is False


def test_vad_segmenter_uses_hysteresis_neg_threshold() -> None:
    # Probability between neg_threshold (0.35) and threshold (0.5) keeps speech active.
    class MidEngine(FakeVadEngine):
        def __init__(self) -> None:
            super().__init__()
            self.values = [0.0, 0.9, 0.4, 0.4, 0.1, 0.1, 0.1]
            self.index = 0

        def probability(self, frame_pcm: bytes) -> float:
            value = self.values[min(self.index, len(self.values) - 1)]
            self.index += 1
            return value

    segmenter = VadSegmenter(
        MidEngine(),
        VadConfig(min_speech_ms=32, min_silence_ms=96, speech_pad_ms=0),
    )
    events = segmenter.feed(frame_pcm() * 7)
    assert [e.kind for e in events] == ["speech_start", "speech_end"]
    # frames: start at frame 2 (index 1); 0.4 frames keep alive; three 0.1 frames close
    assert len(events[1].pcm) == FRAME_BYTES * 6


def test_vad_config_from_settings() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        voice_vad_threshold=0.6,
        voice_vad_neg_threshold=0.2,
        voice_vad_min_speech_ms=100,
        voice_vad_min_silence_ms=400,
        voice_vad_speech_pad_ms=50,
        voice_max_utterance_seconds=12,
    )
    config = VadConfig.from_settings(settings)
    assert config.threshold == 0.6
    assert config.neg_threshold == 0.2
    assert config.min_speech_ms == 100
    assert config.min_silence_ms == 400
    assert config.speech_pad_ms == 50
    assert config.max_utterance_ms == 12000


@pytest.mark.skipif(
    importlib.util.find_spec("silero_vad") is None,
    reason="silero-vad package not installed",
)
def test_real_silero_vad_scores_silence_low_and_returns_probability() -> None:
    from meridian.voice.vad import SileroVad

    vad = SileroVad()
    vad.reset()
    probability = vad.probability(b"\x00\x00" * FRAME_SAMPLES)
    assert 0.0 <= probability <= 1.0
    assert probability < 0.2
    with pytest.raises(ValueError):
        vad.probability(b"\x00\x00")


def test_silero_availability_field() -> None:
    ok, detail = silero_availability()
    assert isinstance(ok, bool)
    assert detail


def test_tinyasr_word_join_and_stream_parse() -> None:
    assert join_tinyasr_words(
        [
            {"text": "hello", "join": False},
            {"text": ",", "join": True},
            {"text": "world", "join": False},
        ]
    ) == "hello, world"
    lines = [
        json.dumps({"type": "partial", "open": [], "tail": [{"text": "hel"}]}),
        json.dumps(
            {
                "type": "commit",
                "words": [
                    {"text": "hello", "start": 0.0, "end": 0.3, "join": False},
                    {"text": "world", "start": 0.3, "end": 0.6, "join": False},
                ],
            }
        ),
        "not json",
        json.dumps({"type": "commit", "words": [{"text": "again", "start": 0.7, "end": 0.9}]}),
    ]
    text, words = parse_tinyasr_stream("\n".join(lines).encode("utf-8"))
    assert text == "hello world again"
    assert [w["text"] for w in words] == ["hello", "world", "again"]


def test_tinyasr_provider_command_build_and_unsupported_language(tmp_path) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path,
        voice_tinyasr_bin="tinyasr-does-not-exist",
        voice_tinyasr_offline=True,
    )
    provider = TinyAsrProvider(settings)
    assert provider.available()[0] is False
    with pytest.raises(STTError) as excinfo:
        provider._build_command("tenglish")
    assert excinfo.value.status_code == 422
    # Command building works with an explicit existing binary path.
    binary = tmp_path / "tinyasr.exe"
    binary.write_bytes(b"")
    settings2 = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path,
        voice_tinyasr_bin=str(binary),
        voice_tinyasr_offline=True,
    )
    provider2 = TinyAsrProvider(settings2)
    assert provider2.available()[0] is True
    args_en = provider2._build_command("en")
    assert "stream" in args_en and "en-es-it-pt" in args_en and "--offline" in args_en
    args_te = provider2._build_command("te")
    assert "ta-te-kn-ml" in args_te and "te" in args_te
    vad_file = settings2.resolved_voice_model_dir / "tinyasr" / "silero_vad.onnx.gz"
    vad_file.parent.mkdir(parents=True, exist_ok=True)
    vad_file.write_bytes(b"fake")
    assert "--vad" in provider2._build_command("en")


def test_faster_whisper_and_moonshine_availability_guards(tmp_path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    whisper = FasterWhisperProvider(settings)
    assert whisper.descriptor.languages == ["en", "te", "tenglish"]
    assert isinstance(whisper.available()[0], bool)
    moonshine = MoonshineSttProvider(settings)
    assert moonshine.descriptor.languages == ["en"]
    assert isinstance(moonshine.available()[0], bool)
    assert "Moonshine Voice" in moonshine.descriptor.licence


class OKProvider(FakeSTT):
    pass


def test_stt_router_prefers_primary_and_reports_fallback() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    primary = FakeSTT("primary")
    primary.error = STTError("stt_failed", "primary down")
    fallback = FakeSTT("fallback")
    router = SttRouter(
        {"primary": primary, "fallback": fallback},
        {"en": ["primary", "fallback"], "te": [], "tenglish": ["fallback"]},
        settings,
    )

    async def run() -> None:
        result = await router.transcribe(b"x" * 400, "en")
        assert result.provider == "fallback"
        assert result.fallback_used is True
        assert [a["status"] for a in result.attempts] == ["error", "ok"]
        assert primary.calls and fallback.calls
        # second call prefers primary again (no sticky state)
        primary.error = None
        second = await router.transcribe(b"x" * 400, "en")
        assert second.provider == "primary" and second.fallback_used is False
        with pytest.raises(STTError) as excinfo:
            await router.transcribe(b"x" * 400, "te")
        assert excinfo.value.code == "stt_unavailable"
        with pytest.raises(STTError) as excinfo:
            await router.transcribe(b"x" * 400, "french")
        assert excinfo.value.status_code == 422
        with pytest.raises(STTError) as excinfo:
            await router.transcribe(b"", "en")
        assert excinfo.value.code == "empty_audio"

    import asyncio

    asyncio.run(run())


def test_stt_router_handles_unavailable_provider_and_unexpected_error() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    missing = FakeSTT("missing")
    missing.available_flag = False
    broken = FakeSTT("broken")

    class Boom(FakeSTT):
        async def transcribe(self, pcm: bytes, language: str) -> STTResult:
            raise RuntimeError("secret internal error details")

    broken = Boom("broken")
    router = SttRouter(
        {"missing": missing, "broken": broken},
        {"en": ["missing", "broken", "unknown"]},
        settings,
    )

    async def run() -> None:
        with pytest.raises(VoiceError) as excinfo:
            await router.transcribe(b"x" * 400, "en")
        # unexpected errors are mapped without leaking provider internals
        assert "secret internal error" not in excinfo.value.message

    import asyncio

    asyncio.run(run())


def test_vad_unavailable_error_is_a_voice_error() -> None:
    error = VoiceUnavailableError("vad_unavailable", "missing")
    assert error.status_code == 503
