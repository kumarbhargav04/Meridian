"""Deterministic fake voice providers/VAD used by voice tests (no models, no network)."""

from __future__ import annotations

import asyncio
import base64
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from meridian.core.config import Settings
from meridian.voice.schemas import (
    ProviderDescriptor,
    RawTtsAudio,
    STTResult,
    VoiceError,
    VoiceUnavailableError,
)
from meridian.voice.service import VoiceService
from meridian.voice.stt import STTError
from meridian.voice.tts import TtsError


class FakeSTT:
    def __init__(
        self,
        provider_id: str = "tinyasr",
        *,
        languages: list[str] | None = None,
        processing_location: str = "local",
        licence: str = "test fake",
    ) -> None:
        self.id = provider_id
        self.descriptor = ProviderDescriptor(
            id=provider_id,
            name=f"Fake STT {provider_id}",
            kind="stt",
            languages=languages or ["en", "te", "tenglish"],
            licence=licence,
            processing_location=processing_location,
            description="Test double",
        )
        self.texts: list[str] = []
        self.default_text: str = "help"
        self.confidence: float | None = None
        self.no_speech_prob: float | None = None
        self.calls: list[dict[str, Any]] = []
        self.gate: threading.Event | None = None
        self.error: VoiceError | None = None
        self.available_flag = True
        self.available_detail = "fake ready"
        self.latency_ms = 3

    def available(self) -> tuple[bool, str]:
        return self.available_flag, self.available_detail

    async def transcribe(self, pcm: bytes, language: str) -> STTResult:
        self.calls.append({"bytes": len(pcm), "language": language})
        text = self.texts.pop(0) if self.texts else self.default_text
        if self.gate is not None:
            while not self.gate.is_set():
                await asyncio.sleep(0.01)
        if self.error is not None:
            raise self.error
        return STTResult(
            text=text,
            language=language,
            provider=self.id,
            processing_location=self.descriptor.processing_location,
            latency_ms=self.latency_ms,
            confidence=self.confidence,
            no_speech_prob=self.no_speech_prob,
        )


class FakeTTS:
    def __init__(
        self,
        provider_id: str = "moonshine_tts",
        language: str = "en",
        *,
        fill_byte: int = 0x01,
        sample_rate: int = 16000,
        samples: int = 160,
        processing_location: str = "local",
    ) -> None:
        self.id = provider_id
        self.language = language
        self.fill_byte = fill_byte
        self.samples = samples
        self.sample_rate = sample_rate
        self.processing_location = processing_location
        self.descriptor = ProviderDescriptor(
            id=provider_id,
            name=f"Fake TTS {provider_id}",
            kind="tts",
            languages=[language],
            licence="test fake",
            processing_location=processing_location,
            description="Test double",
        )
        self.calls: list[dict[str, Any]] = []
        self.available_flag = True
        self.available_detail = "fake ready"
        self.error: VoiceError | None = None

    def available(self) -> tuple[bool, str]:
        return self.available_flag, self.available_detail

    def synthesize(self, text: str, language: str) -> RawTtsAudio:
        self.calls.append({"text": text, "language": language})
        if self.error is not None:
            raise self.error
        pcm = bytes([self.fill_byte, 0x00]) * self.samples
        return RawTtsAudio(pcm=pcm, sample_rate=self.sample_rate)


class FakeVadEngine:
    """Deterministic VAD: any non-zero byte in a frame means speech."""

    def __init__(self, *, fail: bool = False, fail_error: Exception | None = None) -> None:
        self.fail = fail
        self.fail_error = fail_error or VoiceUnavailableError("vad_unavailable", "fake VAD failure")
        self.resets = 0
        self.frames = 0

    def reset(self) -> None:
        self.resets += 1

    def probability(self, frame_pcm: bytes) -> float:
        if self.fail:
            raise self.fail_error
        self.frames += 1
        return 1.0 if any(byte != 0 for byte in frame_pcm) else 0.0


@dataclass
class FakeVoiceEnv:
    stt: dict[str, FakeSTT] = field(default_factory=dict)
    tts: dict[str, FakeTTS] = field(default_factory=dict)
    vad: FakeVadEngine = field(default_factory=FakeVadEngine)

    def __post_init__(self) -> None:
        if not self.stt:
            self.stt = {
                "tinyasr": FakeSTT("tinyasr"),
                "faster_whisper": FakeSTT("faster_whisper"),
                "moonshine": FakeSTT("moonshine", languages=["en"]),
            }
        if not self.tts:
            self.tts = {
                "moonshine_tts": FakeTTS("moonshine_tts", "en", fill_byte=0x01),
                "piper_en": FakeTTS("piper_en", "en", fill_byte=0x03),
                "piper_te": FakeTTS("piper_te", "te", fill_byte=0x02),
            }

    def factory(self, settings: Settings, runner: Any, session_factory: Any) -> VoiceService:
        return VoiceService(
            settings,
            runner,
            session_factory,
            stt_providers=self.stt,
            tts_providers=self.tts,
            vad_factory=lambda: self.vad,
        )


def speech_pcm(duration_ms: int, *, value: int = 0x10) -> bytes:
    """Non-zero PCM the fake VAD classifies as speech."""

    samples = int(16000 * duration_ms / 1000)
    return bytes([value, 0x00]) * samples


def silence_pcm(duration_ms: int) -> bytes:
    samples = int(16000 * duration_ms / 1000)
    return b"\x00\x00" * samples


def frame_pcm(sample_count: int = 512, *, active: bool = True) -> bytes:
    if active:
        return bytes([0x10, 0x00]) * sample_count
    return b"\x00\x00" * sample_count


def snapshot_files(root: Path, *, ignore_suffixes: tuple[str, ...] = (".db-wal", ".db-shm", "-wal", "-shm")) -> set[str]:
    if not root.exists():
        return set()
    files: set[str] = set()
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.endswith(ignore_suffixes):
            continue
        files.add(rel)
    return files


FIXTURE_PAGE = "https://fixture.example/page-1"
FIXTURE_TEXT = "The capital of Testland is Fixture City. Fixture pages never touch the network."


@contextmanager
def voice_app(
    tmp_path: Path,
    *,
    env: FakeVoiceEnv | None = None,
    **overrides: Any,
) -> Iterator[tuple[Any, FakeVoiceEnv, Any, Any, Any]]:
    """Real app + SQLite + LangGraph + stub NIM/fake browser + deterministic fake voice."""

    import httpx
    from fastapi.testclient import TestClient

    from meridian.main import create_app
    from tests.conftest import make_settings
    from tests.fakes import TEST_API_KEY, FakeBrowser, NimStub

    env = env or FakeVoiceEnv()
    stub = NimStub()
    browser = FakeBrowser({FIXTURE_PAGE: {"title": "Fixture One", "text": FIXTURE_TEXT}})
    values: dict[str, Any] = {
        "engine_autostart": False,
        "nvidia_api_key": TEST_API_KEY,
        "task_max_concurrent": 2,
        "voice_vad_min_speech_ms": 64,
        "voice_vad_min_silence_ms": 100,
        "voice_vad_speech_pad_ms": 32,
        "voice_interim_interval_ms": 200,
    }
    values.update(overrides)
    settings = make_settings(tmp_path, **values)
    app = create_app(
        settings,
        nim_transport=httpx.MockTransport(stub.handle),
        browser_provider=browser,
        voice_backend=env.factory,
    )
    with TestClient(app) as client:
        yield client, env, stub, browser, app


def b64(pcm: bytes) -> str:
    return base64.b64encode(pcm).decode("ascii")


def collect_until(ws: Any, stop_types: str | set[str], *, max_events: int = 80) -> list[dict[str, Any]]:
    wanted = {stop_types} if isinstance(stop_types, str) else set(stop_types)
    events: list[dict[str, Any]] = []
    for _ in range(max_events):
        message = ws.receive_json()
        events.append(message)
        if message.get("type") in wanted:
            return events
    raise AssertionError(f"did not receive any of {sorted(wanted)}; got {[e.get('type') for e in events]}")


def collect_while(ws: Any, predicate: Any, *, max_events: int = 80) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(max_events):
        message = ws.receive_json()
        events.append(message)
        if predicate(message):
            return events
    raise AssertionError(f"condition not met; got {[e.get('type') for e in events]}")


def start_session(
    ws: Any,
    *,
    mode: str = "ptt",
    language: str = "en",
    task_id: str | None = None,
) -> dict[str, Any]:
    ws.send_json({"type": "session.start", "mode": mode, "language": language, "task_id": task_id})
    events = collect_until(ws, "session.ready")
    ready = events[-1]
    status = collect_until(ws, "status")[-1]
    assert status["status"] == "idle"
    return ready


def run_ptt_transcript(
    ws: Any,
    env: FakeVoiceEnv,
    text: str,
    *,
    provider: str = "faster_whisper",
    audio_ms: int = 128,
    consume_idle: bool = True,
) -> list[dict[str, Any]]:
    env.stt[provider].texts.append(text)
    ws.send_json({"type": "audio.start"})
    listening = collect_until(ws, "status")[-1]
    assert listening["status"] == "listening"
    ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(audio_ms))})
    ws.send_json({"type": "audio.stop"})
    events = collect_until(ws, "command.result")
    if consume_idle:
        idle = collect_until(ws, "status")[-1]
        assert idle["status"] in ("idle", "listening"), idle
    return events


def wait_task(client: Any, task_id: str, statuses: str | set[str], *, timeout: float = 15.0) -> dict[str, Any]:
    import time

    wanted = {statuses} if isinstance(statuses, str) else set(statuses)
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in wanted:
            return last
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} did not reach {wanted}; last={last}")


EXTRACT_FINDING = {
    "records": [
        {
            "values": {"finding": "The capital of Testland is Fixture City."},
            "evidence": [
                {
                    "field": "finding",
                    "quote": "The capital of Testland is Fixture City.",
                    "confidence": 0.9,
                }
            ],
        }
    ]
}
HIGH_RISK = {"risk_level": "high", "reasons": ["Touches an account"], "requires_approval": True}
