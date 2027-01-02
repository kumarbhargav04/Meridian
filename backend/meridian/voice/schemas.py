"""Shared voice data structures and errors."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


class VoiceError(Exception):
    """Base error with a stable machine-readable code."""

    def __init__(self, code: str, message: str, status_code: int = 500) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class VoiceUnavailableError(VoiceError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, status_code=503)


@dataclass(frozen=True)
class ProviderDescriptor:
    id: str
    name: str
    kind: str  # "stt" | "tts"
    languages: list[str]
    licence: str
    processing_location: str = "local"  # "local" | "remote"
    description: str = ""


@dataclass
class STTResult:
    text: str
    language: str
    provider: str
    processing_location: str = "local"
    latency_ms: int = 0
    confidence: float | None = None
    no_speech_prob: float | None = None
    fallback_used: bool = False
    attempts: list[dict[str, Any]] = field(default_factory=list)
    words: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RawTtsAudio:
    """Provider output before resampling: signed 16-bit mono PCM at `sample_rate`."""

    pcm: bytes
    sample_rate: int


@dataclass
class TtsSegment:
    language: str
    text: str
    provider: str | None = None
    latency_ms: int = 0
    sample_rate: int = 16000
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TTSResult:
    text: str
    language: str
    pcm: bytes
    sample_rate: int = 16000
    provider: str = ""
    segments: list[TtsSegment] = field(default_factory=list)
    latency_ms: int = 0
    processing_location: str = "local"
    fallback_used: bool = False

    def segment_dicts(self) -> list[dict[str, Any]]:
        return [segment.to_dict() for segment in self.segments]


@dataclass(frozen=True)
class UnclearAssessment:
    unclear: bool
    reason: str | None
    message: str
