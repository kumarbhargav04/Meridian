"""Voice assistant: local speech-to-text, text-to-speech, VAD and WebSocket sessions.

All processing is local by default. Raw microphone audio is kept in memory only for
the active utterance and is discarded after transcription; nothing in this package
writes raw audio to disk. Voice commands execute through the same `TaskRunner`
methods (and therefore the same permission and approval system) as typed commands.
"""

from __future__ import annotations

from meridian.voice.schemas import (
    ProviderDescriptor,
    RawTtsAudio,
    STTResult,
    TTSResult,
    TtsSegment,
    UnclearAssessment,
    VoiceError,
    VoiceUnavailableError,
)
from meridian.voice.service import VoiceService, build_voice_service

__all__ = [
    "ProviderDescriptor",
    "RawTtsAudio",
    "STTResult",
    "TTSResult",
    "TtsSegment",
    "UnclearAssessment",
    "VoiceError",
    "VoiceService",
    "VoiceUnavailableError",
    "build_voice_service",
]
