"""Voice language/script helpers, unclear-speech assessment and in-memory audio helpers."""

from __future__ import annotations

import io
import wave

import pytest

from meridian.voice.audio import (
    base64_pcm,
    pcm16_to_float32_list,
    pcm_duration_ms,
    pcm_duration_seconds,
    pcm16_to_wav_bytes,
    resample_pcm16,
    silence_pcm,
    wav_bytes_to_pcm16,
)
from meridian.voice.text import (
    TELUGU_ROMANIZED_WORDS,
    assess_transcript,
    detect_text_style,
    normalize_transcript,
    script_of,
    segment_for_tts,
)


def test_script_and_style_detection() -> None:
    assert script_of("hello world") == "latin"
    assert script_of("నమస్తే") == "telugu"
    assert script_of("hello నమస్తే") == "mixed"
    assert script_of("12345") == "other"
    assert detect_text_style("please research fusion energy") == "en"
    assert detect_text_style("నా పేరు రవి") == "te"
    assert detect_text_style("naku details cheppu") == "tenglish"
    assert detect_text_style("hello నమస్తే") == "tenglish"
    assert "cheppandi" in TELUGU_ROMANIZED_WORDS


def test_normalize_transcript_collapses_whitespace_and_nfc() -> None:
    assert normalize_transcript("  hello   world \n") == "hello world"
    # decomposed Telugu vowel sign is normalised to NFC
    decomposed = "న" + "\u0c46"
    assert normalize_transcript(decomposed) == "నె"
    assert normalize_transcript("   ") == ""


def test_segment_for_tts_english_and_telugu_are_single_segments() -> None:
    assert [(s.language, s.text) for s in segment_for_tts("Hello there", "en")] == [
        ("en", "Hello there")
    ]
    assert [(s.language, s.text) for s in segment_for_tts("  నమస్తే  ", "te")] == [
        ("te", "నమస్తే")
    ]
    assert segment_for_tts("   ", "en") == []
    with pytest.raises(ValueError):
        segment_for_tts("hello", "french")


def test_segment_for_tts_tenglish_mixed_script_splits_by_language() -> None:
    segments = segment_for_tts("Hello నమస్తే, how are you?", "tenglish")
    assert [s.language for s in segments] == ["en", "te", "en"]
    assert segments[0].text == "Hello"
    assert " ".join(s.text for s in segments) == "Hello నమస్తే, how are you?"
    # Telugu segment keeps punctuation attached after it
    assert segments[1].text == "నమస్తే,"


def test_segment_for_tts_tenglish_romanized_uses_lexicon() -> None:
    segments = segment_for_tts("naku details cheppu please", "tenglish")
    assert [s.language for s in segments] == ["te", "en"]
    assert segments[0].text == "naku details cheppu"
    assert segments[1].text == "please"


def test_segment_for_tts_tenglish_punctuation_and_numbers_stay_with_current_language() -> None:
    segments = segment_for_tts("Hello 2027 world", "tenglish")
    assert segments[0].language == "en"
    assert segments[0].text == "Hello 2027 world"
    # No Latin/Telugu words at all falls back to a single English segment
    fallback = segment_for_tts("12345 ...", "tenglish")
    assert [s.language for s in fallback] == ["en"]


@pytest.mark.parametrize(
    ("text", "kwargs", "reason"),
    [
        ("", {}, "empty_transcript"),
        ("   ", {}, "empty_transcript"),
        ("a", {}, "too_short"),
        ("...!", {}, "no_speech_detected"),
        ("hello world", {"confidence": 0.1}, "low_confidence"),
        ("hello world", {"no_speech_prob": 0.95}, "no_speech_detected"),
        ("hello hello hello hello", {}, "repetitive_transcript"),
    ],
)
def test_assess_transcript_flags_unclear_speech_safely(
    text: str, kwargs: dict[str, float], reason: str
) -> None:
    assessment = assess_transcript(text, min_confidence=0.35, **kwargs)
    assert assessment.unclear is True
    assert assessment.reason == reason
    assert assessment.message
    assert "changed" in assessment.message or "hear" in assessment.message.lower()


def test_assess_transcript_accepts_clear_english_telugu_and_tenglish() -> None:
    for text in (
        "research the latest fusion energy news",
        "నా పేరు రవి మరియు ఇది ఒక పరీక్ష",
        "naku details cheppu please",
    ):
        assessment = assess_transcript(text, confidence=0.9, no_speech_prob=0.05)
        assert assessment.unclear is False
        assert assessment.reason is None
        assert assessment.message == ""
    assert assess_transcript("hello world", confidence=None).unclear is False
    assert assess_transcript("hello world", confidence=0.35, min_confidence=0.35).unclear is False


def test_pcm_helpers_roundtrip_wav_and_resample() -> None:
    pcm = b"\x01\x00\xff\x7f\x00\x80" * 100  # 600 bytes = 300 samples = 18.75 ms at 16 kHz
    wav = pcm16_to_wav_bytes(pcm, 16000)
    with wave.open(io.BytesIO(wav), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.readframes(wf.getnframes()) == pcm
    decoded, rate = wav_bytes_to_pcm16(wav)
    assert decoded == pcm and rate == 16000
    floats = pcm16_to_float32_list(pcm)
    assert len(floats) == 300
    assert min(floats) >= -1.0 and max(floats) <= 1.0
    assert pcm_duration_ms(pcm, 16000) == 19
    assert pcm_duration_seconds(pcm, 16000) > 0.018
    up = resample_pcm16(pcm, 16000, 32000)
    # audioop.ratecv uses a small filter window, so output length is within a few samples
    assert abs(len(up) - len(pcm) * 2) <= 4
    assert resample_pcm16(pcm, 16000, 16000) == pcm
    assert resample_pcm16(b"", 16000, 8000) == b""
    assert silence_pcm(10, 16000) == b"\x00\x00" * 160
    assert silence_pcm(0) == b""
    assert base64_pcm(b"\x01\x02") == "AQI="
    with pytest.raises(ValueError):
        wav_bytes_to_pcm16(b"not a wav")
