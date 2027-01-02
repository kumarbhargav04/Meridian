"""PCM/WAV helpers. Audio is handled in memory; no helper writes raw audio to disk."""

from __future__ import annotations

import audioop
import base64
import io
import wave

TARGET_SAMPLE_RATE = 16000
SAMPLE_WIDTH_BYTES = 2  # signed 16-bit little-endian mono


def pcm16_to_wav_bytes(pcm: bytes, sample_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(SAMPLE_WIDTH_BYTES)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buffer.getvalue()


def resample_pcm16(pcm: bytes, from_rate: int, to_rate: int) -> bytes:
    if not pcm or from_rate == to_rate:
        return pcm
    if from_rate <= 0 or to_rate <= 0:
        raise ValueError("sample rates must be positive")
    # Ensure an even number of bytes for 16-bit samples.
    if len(pcm) % 2:
        pcm = pcm[:-1]
    converted, _ = audioop.ratecv(pcm, SAMPLE_WIDTH_BYTES, 1, from_rate, to_rate, None)
    return converted


def pcm16_to_float32_list(pcm: bytes) -> list[float]:
    """Convert signed 16-bit PCM to floats in [-1, 1] (stdlib only, no numpy)."""

    if len(pcm) % 2:
        pcm = pcm[:-1]
    count = len(pcm) // 2
    if count == 0:
        return []
    import array

    samples = array.array("h")
    samples.frombytes(pcm)
    if samples.itemsize != 2:  # pragma: no cover - platform guard
        raise RuntimeError("unexpected int16 array item size")
    return [max(-1.0, min(1.0, s / 32768.0)) for s in samples]


def pcm16_to_numpy(pcm: bytes) -> "object":
    import numpy as np

    if len(pcm) % 2:
        pcm = pcm[:-1]
    return np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0


def wav_bytes_to_pcm16(data: bytes) -> tuple[bytes, int]:
    """Decode a PCM WAV payload to signed 16-bit mono PCM and its sample rate."""

    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"unsupported WAV audio: {exc}") from exc
    if width not in (1, 2, 3, 4):
        raise ValueError(f"unsupported WAV sample width: {width}")
    if channels > 1:
        frames = audioop.tomono(frames, width, 0.5, 0.5)
    elif channels != 1:
        raise ValueError(f"unsupported WAV channel count: {channels}")
    if width != 2:
        frames = audioop.lin2lin(frames, width, 2)
    if rate <= 0:
        raise ValueError("invalid WAV sample rate")
    return frames, rate


def pcm_duration_ms(pcm: bytes, sample_rate: int = TARGET_SAMPLE_RATE) -> int:
    if sample_rate <= 0:
        return 0
    return int(round(len(pcm) / (sample_rate * SAMPLE_WIDTH_BYTES) * 1000))


def pcm_duration_seconds(pcm: bytes, sample_rate: int = TARGET_SAMPLE_RATE) -> float:
    if sample_rate <= 0:
        return 0.0
    return len(pcm) / float(sample_rate * SAMPLE_WIDTH_BYTES)


def base64_pcm(pcm: bytes) -> str:
    return base64.b64encode(pcm).decode("ascii")


def silence_pcm(duration_ms: int, sample_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    if duration_ms <= 0:
        return b""
    samples = int(sample_rate * duration_ms / 1000)
    return b"\x00\x00" * samples
