"""Silero VAD wrapper and streaming utterance segmenter.

The real engine uses the Silero VAD ONNX model bundled with the `silero-vad`
package (MIT). Tests can inject a fake engine that returns deterministic
probabilities while exercising the same segmenter state machine.
"""

from __future__ import annotations

import importlib.util
from collections import deque
from dataclasses import dataclass
from typing import Protocol

from meridian.voice.schemas import VoiceUnavailableError

FRAME_SAMPLES = 512  # 32 ms at 16 kHz
FRAME_BYTES = FRAME_SAMPLES * 2
TARGET_RATE = 16000


class VadEngine(Protocol):
    def reset(self) -> None: ...

    def probability(self, frame_pcm: bytes) -> float: ...


def silero_availability() -> tuple[bool, str]:
    """Check whether Silero VAD can be loaded without importing heavy modules."""

    missing = [
        name
        for name in ("silero_vad", "torch", "onnxruntime", "numpy")
        if importlib.util.find_spec(name) is None
    ]
    if missing:
        return False, f"missing Python package(s): {', '.join(missing)} (install with `pip install -e .[voice]`)"
    return True, "Silero VAD ONNX model bundled with silero-vad (MIT)"


class SileroVad:
    """Streaming Silero VAD over 16 kHz mono signed 16-bit PCM."""

    def __init__(self) -> None:
        self._model = None
        self._torch = None
        self._numpy = None

    def _load(self) -> None:
        if self._model is not None:
            return
        try:
            import numpy as np
            import silero_vad
            import torch
        except Exception as exc:  # noqa: BLE001 - honest availability error
            raise VoiceUnavailableError(
                "vad_unavailable",
                f"Silero VAD could not be imported: {exc}",
            ) from exc
        try:
            model = silero_vad.load_silero_vad(onnx=True)
        except Exception as exc:  # noqa: BLE001
            raise VoiceUnavailableError(
                "vad_unavailable",
                f"Silero VAD model could not be loaded: {exc}",
            ) from exc
        self._numpy = np
        self._torch = torch
        self._model = model

    def reset(self) -> None:
        if self._model is not None:
            try:
                self._model.reset_states()
            except Exception:  # noqa: BLE001 - reset must not crash a session
                pass

    def probability(self, frame_pcm: bytes) -> float:
        if len(frame_pcm) != FRAME_BYTES:
            raise ValueError(f"VAD frame must be {FRAME_BYTES} bytes (512 samples @ 16 kHz)")
        self._load()
        np = self._numpy
        torch = self._torch
        assert np is not None and torch is not None
        samples = np.frombuffer(frame_pcm, dtype="<i2").astype("float32") / 32768.0
        tensor = torch.from_numpy(samples.copy())
        with torch.no_grad():
            value = self._model(tensor, TARGET_RATE)
        try:
            probability = float(value.item())
        except Exception:  # pragma: no cover - defensive
            probability = float(value)
        return max(0.0, min(1.0, probability))


@dataclass(frozen=True)
class VadConfig:
    threshold: float = 0.5
    neg_threshold: float = 0.35
    min_speech_ms: int = 160
    min_silence_ms: int = 600
    speech_pad_ms: int = 200
    max_utterance_ms: int = 30000

    @classmethod
    def from_settings(cls, settings: "object") -> "VadConfig":
        return cls(
            threshold=float(getattr(settings, "voice_vad_threshold", 0.5)),
            neg_threshold=float(getattr(settings, "voice_vad_neg_threshold", 0.35)),
            min_speech_ms=int(getattr(settings, "voice_vad_min_speech_ms", 160)),
            min_silence_ms=int(getattr(settings, "voice_vad_min_silence_ms", 600)),
            speech_pad_ms=int(getattr(settings, "voice_vad_speech_pad_ms", 200)),
            max_utterance_ms=int(float(getattr(settings, "voice_max_utterance_seconds", 30.0)) * 1000),
        )


@dataclass(frozen=True)
class VadEvent:
    kind: str  # "speech_start" | "speech_end" | "speech_discard"
    pcm: bytes = b""


class VadSegmenter:
    """Turn a stream of VAD frame probabilities into speech utterances."""

    def __init__(self, engine: VadEngine, config: VadConfig | None = None) -> None:
        self.engine = engine
        self.config = config or VadConfig()
        self._frame_ms = FRAME_BYTES * 1000.0 / (TARGET_RATE * 2)
        self._preroll_frames = max(0, int(round(self.config.speech_pad_ms / self._frame_ms)))
        self._pending = bytearray()
        self._preroll: deque[bytes] = deque(maxlen=self._preroll_frames)
        self._frame_probs: list[float] = []
        self._buffer = bytearray()
        self._speech = False
        self._silence_frames = 0
        self._min_silence_frames = max(1, int(round(self.config.min_silence_ms / self._frame_ms)))
        self._min_speech_ms = self.config.min_speech_ms
        self._max_frames = max(1, int(round(self.config.max_utterance_ms / self._frame_ms)))

    @property
    def speech_active(self) -> bool:
        return self._speech

    @property
    def current_audio(self) -> bytes:
        return bytes(self._buffer)

    def reset(self) -> None:
        self._pending.clear()
        self._preroll.clear()
        self._frame_probs.clear()
        self._buffer.clear()
        self._speech = False
        self._silence_frames = 0
        self.engine.reset()

    def feed(self, pcm: bytes) -> list[VadEvent]:
        """Consume arbitrary-sized PCM chunks and emit segmenter events."""

        events: list[VadEvent] = []
        self._pending.extend(pcm)
        while len(self._pending) >= FRAME_BYTES:
            frame = bytes(self._pending[:FRAME_BYTES])
            del self._pending[:FRAME_BYTES]
            probability = float(self.engine.probability(frame))
            events.extend(self._process_frame(frame, probability))
        return events

    def _process_frame(self, frame: bytes, probability: float) -> list[VadEvent]:
        events: list[VadEvent] = []
        if not self._speech:
            if probability >= self.config.threshold:
                initial = b"".join(self._preroll) + frame
                self._buffer.extend(initial)
                self._speech = True
                self._silence_frames = 0
                self._frame_probs = [probability]
                self._preroll.clear()
                events.append(VadEvent(kind="speech_start"))
            else:
                self._preroll.append(frame)
            return events

        self._buffer.extend(frame)
        self._frame_probs.append(probability)
        if probability >= self.config.neg_threshold:
            self._silence_frames = 0
        else:
            self._silence_frames += 1
        speech_frames = sum(1 for p in self._frame_probs if p >= self.config.threshold)
        speech_ms = speech_frames * self._frame_ms
        total_frames = len(self._buffer) // FRAME_BYTES
        ended = self._silence_frames >= self._min_silence_frames or total_frames >= self._max_frames
        if not ended:
            return events

        utterance = bytes(self._buffer)
        self._buffer.clear()
        self._speech = False
        self._silence_frames = 0
        self._frame_probs = []
        self._preroll.clear()
        if speech_ms < self._min_speech_ms:
            events.append(VadEvent(kind="speech_discard"))
        else:
            events.append(VadEvent(kind="speech_end", pcm=utterance))
        return events
