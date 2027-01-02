"""Voice REST and WebSocket session tests (PTT, live streaming, controls, safety)."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from meridian.core.config import Settings
from meridian.main import create_app
from meridian.voice.schemas import ProviderDescriptor, RawTtsAudio
from meridian.voice.tts import TtsError
from tests.conftest import make_settings
from tests.voice_fakes import (
    FakeSTT,
    FakeTTS,
    FakeVadEngine,
    FakeVoiceEnv,
    b64,
    collect_until,
    collect_while,
    frame_pcm,
    run_ptt_transcript,
    silence_pcm,
    snapshot_files,
    speech_pcm,
    start_session,
    voice_app,
)


def test_voice_status_and_synthesize_api(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, _stub, _browser, _app):
        status = client.get("/api/voice/status")
        assert status.status_code == 200
        body = status.json()
        assert body["enabled"] is True
        assert body["raw_audio_stored"] is False
        assert body["processing_location"] == "local"
        assert body["remote_processing"] is False
        assert "locally" in body["disclosure"]
        assert body["modes"] == ["ptt", "live"]
        assert body["languages"] == ["en", "te", "tenglish"]
        assert body["stt"]["routes"] == {
            "en": ["faster_whisper", "tinyasr"],
            "te": ["tinyasr", "faster_whisper"],
            "tenglish": ["faster_whisper"],
        }
        stt_ids = {p["id"] for p in body["stt"]["providers"]}
        assert {"tinyasr", "faster_whisper", "moonshine"} <= stt_ids
        tts_ids = {p["id"] for p in body["tts"]["providers"]}
        assert {"moonshine_tts", "piper_en", "piper_te"} <= tts_ids
        assert body["vad"]["id"] == "silero" and body["vad"]["licence"] == "MIT"
        assert body["limits"]["max_tts_chars"] == 2000
        for provider in body["stt"]["providers"] + body["tts"]["providers"]:
            assert isinstance(provider["licence"], str) and provider["licence"]

        # English synthesis
        response = client.post("/api/voice/synthesize", json={"text": "Hello there", "language": "en"})
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["provider"] == "moonshine_tts"
        assert data["language"] == "en"
        assert data["sample_rate"] == 16000
        assert data["audio_format"] == "pcm_s16le"
        assert data["processing_location"] == "local"
        assert base64.b64decode(data["pcm_base64"]) == bytes([0x01, 0x00]) * 160
        assert data["duration_ms"] == 10
        assert data["segments"] == [
            {
                "language": "en",
                "text": "Hello there",
                "provider": "moonshine_tts",
                "latency_ms": data["segments"][0]["latency_ms"],
                "sample_rate": 16000,
                "duration_ms": 10,
            }
        ]

        # Telugu uses Piper Telugu
        te = client.post("/api/voice/synthesize", json={"text": "నమస్తే", "language": "te"})
        assert te.status_code == 200
        assert te.json()["provider"] == "piper_te"
        assert base64.b64decode(te.json()["pcm_base64"]) == bytes([0x02, 0x00]) * 160

        # Tenglish is segmented and synthesized per language
        mixed = client.post(
            "/api/voice/synthesize", json={"text": "Hello నమస్తే", "language": "tenglish"}
        )
        assert mixed.status_code == 200
        mixed_body = mixed.json()
        assert mixed_body["provider"] == "moonshine_tts+piper_te"
        assert [s["language"] for s in mixed_body["segments"]] == ["en", "te"]

        # Validation errors
        assert client.post("/api/voice/synthesize", json={"text": "hi", "language": "fr"}).status_code == 422
        assert client.post("/api/voice/synthesize", json={"text": "   ", "language": "en"}).status_code == 422
        assert client.post("/api/voice/synthesize", json={"text": "a" * 2001, "language": "en"}).status_code == 422
        assert client.post("/api/voice/synthesize", json={"text": "hi"}).status_code == 200
        assert client.post("/api/voice/synthesize", json={"language": "en"}).status_code == 422
        assert (
            client.post("/api/voice/synthesize", json={"text": "hi", "language": "en", "extra": 1}).status_code
            == 422
        )

        # Provider failure maps to a clean error without leaking internals
        env.tts["moonshine_tts"].error = TtsError("tts_failed", "fake failure")
        env.tts["piper_en"].available_flag = False
        failed = client.post("/api/voice/synthesize", json={"text": "Hello", "language": "en"})
        assert failed.status_code == 502
        assert failed.json()["error"]["code"] == "tts_failed"
        assert "Traceback" not in failed.text


def test_voice_disabled_blocks_rest_and_ws(tmp_path: Path) -> None:
    with voice_app(tmp_path, voice_enabled=False) as (client, _env, _stub, _browser, _app):
        status = client.get("/api/voice/status").json()
        assert status["enabled"] is False
        response = client.post("/api/voice/synthesize", json={"text": "Hello", "language": "en"})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "voice_disabled"
        with client.websocket_connect("/api/voice/ws") as ws:
            error = ws.receive_json()
            assert error["type"] == "error" and error["code"] == "voice_disabled"
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()


def test_default_voice_service_status_does_not_load_models(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, engine_autostart=False)
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/voice/status")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["enabled"] is True
        assert body["raw_audio_stored"] is False
        assert body["processing_location"] == "local"
        assert body["stt"]["routes"]["en"] == ["faster_whisper", "tinyasr"]
        assert body["tts"]["routes"]["te"] == ["piper_te"]
        assert isinstance(body["vad"]["available"], bool)
        # status only inspects installation, it must not download/create model dirs
        assert not (tmp_path / "data" / "voice-models").exists()
        # config resolved paths are derived from data_dir/voice-models
        voice = app.state.voice
        assert voice.settings.resolved_voice_model_dir == tmp_path / "data" / "voice-models"
        assert voice.settings.resolved_piper_te_model.name == "te_IN-venkatesh-medium.onnx"
        assert voice.settings.resolved_piper_en_model.name == "en_US-amy-medium.onnx"


def test_voice_config_defaults(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    assert settings.voice_enabled is True
    assert settings.voice_stt_en_primary == "faster_whisper"
    assert settings.voice_stt_tenglish_primary == "faster_whisper"
    assert settings.voice_tts_en_primary == "moonshine"
    assert settings.voice_tts_te_primary == "piper_te"
    assert settings.voice_vad_threshold == 0.5
    assert settings.voice_min_confidence == 0.35
    assert settings.voice_max_utterance_seconds == 30.0
    assert settings.resolved_whisper_download_root == tmp_path / "voice-models" / "whisper"
    assert settings.resolved_moonshine_cache == tmp_path / "voice-models" / "moonshine"
    assert settings.resolved_tinyasr_vad is None
    vad = tmp_path / "voice-models" / "tinyasr" / "silero_vad.onnx.gz"
    vad.parent.mkdir(parents=True, exist_ok=True)
    vad.write_bytes(b"x")
    assert settings.resolved_tinyasr_vad == vad


def test_ws_origin_checks_and_protocol_validation(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, _env, _stub, _browser, _app):
        # Cross-origin browser connections are refused.
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                "/api/voice/ws", headers={"origin": "http://evil.example"}
            ) as ws:
                ws.receive_json()
        assert excinfo.value.code == 1008

        # Configured frontend origin is allowed.
        with client.websocket_connect(
            "/api/voice/ws", headers={"origin": "http://localhost:5173"}
        ) as ws:
            start_session(ws)

        # Same-origin production build (host matches Origin) is allowed.
        with client.websocket_connect(
            "/api/voice/ws", headers={"origin": "http://testserver"}
        ) as ws:
            ws.send_json({"type": "audio.start"})
            assert ws.receive_json()["code"] == "not_started"
            ws.send_json({"type": "session.start", "mode": "live", "language": "en"})
            ready = collect_until(ws, "session.ready")[-1]
            assert ready["mode"] == "live"
            collect_until(ws, "status")

            ws.send_json({"type": "session.start", "mode": "car", "language": "en"})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_mode"
            ws.send_json({"type": "session.start", "mode": "ptt", "language": "fr"})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_language"
            ws.send_json({"type": "session.start", "mode": "ptt", "language": "en", "task_id": 5})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_task_id"
            ws.send_json({"type": "session.start", "mode": "ptt", "language": "en"})
            collect_until(ws, "session.ready")
            collect_until(ws, "status")

            ws.send_json({"type": "audio.chunk", "pcm": "AAAA"})
            assert collect_until(ws, "error")[-1]["code"] == "not_listening"
            ws.send_json({"type": "audio.start", "sample_rate": True})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_sample_rate"
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")

            ws.send_json({"type": "audio.chunk", "pcm": "not-base64!!"})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_audio"
            ws.send_json({"type": "audio.chunk", "pcm": "AA=="})  # odd byte length
            ws.send_json({"type": "audio.chunk", "pcm": ""})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_audio"
            ws.send_json({"type": "audio.chunk", "pcm": b64(b"\x01" * 64002)})
            assert collect_until(ws, "error")[-1]["code"] == "chunk_too_large"

            ws.send_json({"type": "mute", "muted": "yes"})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_mute"
            ws.send_json({"type": "bogus"})
            assert collect_until(ws, "error")[-1]["code"] == "unknown_message"
            ws.send_text("not json")
            assert collect_until(ws, "error")[-1]["code"] == "invalid_json"
            ws.send_json(["not", "object"])
            assert collect_until(ws, "error")[-1]["code"] == "invalid_message"
            ws.send_json({"type": 5})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_message"

            ws.send_json({"type": "session.end"})
            final_status = collect_until(ws, "status")[-1]
            assert final_status["status"] == "idle"
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()


def test_ws_ptt_unclear_speech_never_changes_task_state(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, stub, _browser, _app):
        stub.set("extract", EXTRACT_FINDING_REF())
        task = client.post(
            "/api/tasks", json={"prompt": "Keep state intact", "auto_start": False}
        ).json()
        task_id = task["id"]
        stt = env.stt["faster_whisper"]
        events_before = client.get(f"/api/tasks/{task_id}/events").json()["events"]

        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, task_id=task_id)

            # 1) silence only: VAD finds no speech, no STT call
            ws.send_json({"type": "audio.start"})
            assert collect_until(ws, "status")[-1]["status"] == "listening"
            ws.send_json({"type": "audio.chunk", "pcm": b64(silence_pcm(256))})
            ws.send_json({"type": "audio.stop"})
            events = collect_until(ws, "command.result")
            final = next(e for e in events if e["type"] == "transcript.final")
            assert final["unclear"] is True and final["unclear_reason"] == "no_speech_detected"
            assert final["text"] == ""
            assert events[-1]["intent"] == "unclear" and events[-1]["ok"] is False
            assert "nothing was changed" in events[-1]["speech"].lower()
            assert collect_until(ws, "status")[-1]["status"] == "idle"
            assert stt.calls == []

            # 2) low confidence
            stt.confidence = 0.1
            stt.texts.append(f"start task {task_id}")
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.stop"})
            events = collect_until(ws, "command.result")
            final = next(e for e in events if e["type"] == "transcript.final")
            assert final["unclear"] is True and final["unclear_reason"] == "low_confidence"
            assert final["text"] == f"start task {task_id}"
            assert events[-1]["intent"] == "unclear" and events[-1]["ok"] is False
            collect_until(ws, "status")
            stt.confidence = None

            # 3) too short, empty, noisy and repetitive transcripts
            for text, reason, kwargs in [
                ("a", "too_short", {}),
                ("", "empty_transcript", {}),
                ("hello world", "no_speech_detected", {"no_speech_prob": 0.95}),
                ("hello hello hello hello", "repetitive_transcript", {}),
            ]:
                stt.no_speech_prob = kwargs.get("no_speech_prob")
                stt.texts.append(text)
                ws.send_json({"type": "audio.start"})
                collect_until(ws, "status")
                ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
                ws.send_json({"type": "audio.stop"})
                events = collect_until(ws, "command.result")
                final = next(e for e in events if e["type"] == "transcript.final")
                assert final["unclear"] is True, (text, final)
                assert final["unclear_reason"] == reason, (text, final)
                assert events[-1]["intent"] == "unclear"
                collect_until(ws, "status")
                stt.no_speech_prob = None

        current = client.get(f"/api/tasks/{task_id}").json()
        assert current["status"] == "created"
        assert current["pending_approval"] is None and current["running"] is False
        assert client.get(f"/api/tasks/{task_id}/events").json()["events"] == events_before


def EXTRACT_FINDING_REF() -> dict:
    from tests.voice_fakes import EXTRACT_FINDING

    return EXTRACT_FINDING


def test_ws_mute_stop_cancel_and_interrupt_controls(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, stub, _browser, _app):
        stub.set("extract", EXTRACT_FINDING_REF())
        task = client.post(
            "/api/tasks", json={"prompt": "Interrupt target", "auto_start": False}
        ).json()
        task_id = task["id"]
        stt = env.stt["faster_whisper"]

        # --- mute and stop in push-to-talk
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, mode="ptt", task_id=task_id)
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "mute", "muted": True})
            assert collect_until(ws, "status")[-1]["status"] == "muted"
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.stop"})
            muted = collect_until(ws, "status")[-1]
            assert muted["status"] == "muted" and muted["muted"] is True
            assert stt.calls == []
            ws.send_json({"type": "mute", "muted": False})
            assert collect_until(ws, "status")[-1]["status"] == "idle"
            # stop while idle reports stopped and is safe
            ws.send_json({"type": "stop"})
            assert collect_until(ws, "status")[-1]["status"] == "stopped"

            # --- cancel discards buffered speech without transcribing
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "cancel"})
            assert collect_until(ws, "cancelled")[-1]["type"] == "cancelled"
            assert collect_until(ws, "status")[-1]["status"] == "cancelled"
            assert stt.calls == []
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            assert collect_until(ws, "error")[-1]["code"] == "not_listening"

            # --- interrupt cancels in-flight transcription and stale results
            gate = threading.Event()
            stt.gate = gate
            stt.texts.append("start task " + task_id)
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.stop"})
            processing = collect_until(
                ws, "status"
            )  # may include the speech status first
            while processing[-1].get("status") != "processing":
                processing.extend(collect_until(ws, "status"))
            # The worker is blocked in STT now; interrupt aborts it.
            ws.send_json({"type": "interrupt"})
            interrupted = collect_until(ws, "interrupted")[-1]
            assert interrupted["type"] == "interrupted"
            assert collect_until(ws, "status")[-1]["status"] == "interrupted"
            gate.set()
            stt.gate = None
            # no stale transcript/command is emitted; a fresh utterance still works
            stt.texts.append("help")
            ws.send_json({"type": "audio.start"})
            events = collect_until(ws, "status")
            assert all(e["type"] == "status" and e["status"] == "listening" for e in events), events
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.stop"})
            fresh = collect_until(ws, "command.result")
            assert fresh[-1]["ok"] is True and fresh[-1]["intent"] == "help"
            collect_until(ws, "status")

        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "created"

        # --- live mute/unmute keeps session listening
        calls_before_live = len(stt.calls)
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, mode="live")
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "mute", "muted": True})
            assert collect_until(ws, "status")[-1]["status"] == "muted"
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "mute", "muted": False})
            assert collect_until(ws, "status")[-1]["status"] == "listening"
            ws.send_json({"type": "audio.stop"})
            assert collect_until(ws, "status")[-1]["status"] == "idle"
            assert len(stt.calls) == calls_before_live


def test_ws_live_streaming_partial_segmentation_and_stop(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, _stub, _browser, _app):
        stt = env.stt["faster_whisper"]
        with client.websocket_connect("/api/voice/ws") as ws:
            ready = start_session(ws, mode="live", language="en")
            assert ready["mode"] == "live"
            ws.send_json({"type": "audio.start"})
            assert collect_until(ws, "status")[-1]["status"] == "listening"

            # 7 speech frames (224 ms) triggers an interim partial at the 200 ms cadence
            stt.texts.extend(["partial hello", "help"])
            ws.send_json({"type": "audio.chunk", "pcm": b64(frame_pcm(active=True) * 7)})
            partial_events = collect_until(ws, "transcript.partial")
            partial = partial_events[-1]
            assert partial["text"] == "partial hello"
            assert partial["provider"] == "faster_whisper"
            assert partial["processing_location"] == "local"
            assert any(e["type"] == "status" and e["status"] == "speech" for e in partial_events)
            assert len(stt.calls) == 1

            # 3 silent frames (96 ms) end the utterance and trigger final transcription
            ws.send_json({"type": "audio.chunk", "pcm": b64(frame_pcm(active=False) * 3)})
            final_events = collect_until(ws, "command.result")
            final = next(e for e in final_events if e["type"] == "transcript.final")
            assert final["text"] == "help" and final["unclear"] is False
            assert final["source"] == "live"
            command = final_events[-1]
            assert command["ok"] is True and command["intent"] == "help"
            # still listening after an utterance completes in live mode
            assert collect_until(ws, "status")[-1]["status"] == "listening"
            assert len(stt.calls) == 2
            assert stt.calls[0]["bytes"] == 7 * 1024
            assert stt.calls[1]["bytes"] == 10 * 1024

            # short blip is discarded by min_speech_ms and never sent to STT
            calls_before = len(stt.calls)
            ws.send_json(
                {
                    "type": "audio.chunk",
                    "pcm": b64(frame_pcm(active=True) + frame_pcm(active=False) * 3),
                }
            )
            discarded = collect_until(ws, "speech.discarded")[-1]
            assert discarded["reason"] == "too_short"
            assert len(stt.calls) == calls_before

            # audio.stop with active speech finalizes it and stops listening
            stt.texts.append("help")
            ws.send_json({"type": "audio.chunk", "pcm": b64(frame_pcm(active=True) * 4)})
            ws.send_json({"type": "audio.stop"})
            stop_events = collect_until(ws, "command.result")
            final = next(e for e in stop_events if e["type"] == "transcript.final")
            assert final["text"] == "help" and final["source"] == "live"
            assert collect_until(ws, "status")[-1]["status"] == "idle"

            # graceful stop while speech is buffered also finalizes then idles
            stt.texts.append("help")
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(frame_pcm(active=True) * 4)})
            ws.send_json({"type": "stop"})
            stop_events = collect_until(ws, "command.result")
            assert stop_events[-1]["ok"] is True and stop_events[-1]["intent"] == "help"
            assert collect_until(ws, "status")[-1]["status"] == "idle"


def test_ws_speak_errors_and_interrupt(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, _stub, _browser, _app):
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, mode="ptt", language="en")
            ws.send_json({"type": "speak", "text": "Hello there", "language": "en"})
            audio = collect_until(ws, "tts.audio")[-1]
            assert audio["provider"] == "moonshine_tts"
            assert audio["sample_rate"] == 16000
            assert base64.b64decode(audio["pcm_base64"]) == bytes([0x01, 0x00]) * 160
            assert audio["segments"][0]["text"] == "Hello there"
            assert audio["processing_location"] == "local"

            # Tenglish speech uses both voices
            ws.send_json({"type": "speak", "text": "Hello నమస్తే", "language": "tenglish"})
            mixed = collect_until(ws, "tts.audio")[-1]
            assert mixed["provider"] == "moonshine_tts+piper_te"

            ws.send_json({"type": "speak", "text": "   "})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_text"
            ws.send_json({"type": "speak", "text": "hi", "language": "fr"})
            assert collect_until(ws, "error")[-1]["code"] == "invalid_language"
            ws.send_json({"type": "speak", "text": "a" * 2001})
            assert collect_until(ws, "error")[-1]["code"] == "text_too_long"

            env.tts["moonshine_tts"].error = TtsError("tts_failed", "fake failure")
            env.tts["piper_en"].available_flag = False
            ws.send_json({"type": "speak", "text": "Hello"})
            error = collect_until(ws, "tts.error")[-1]
            assert error["code"] == "tts_failed"


def test_ws_speak_bounds_concurrency_and_interrupt_cancels_synthesis(tmp_path: Path) -> None:
    class GatedAsyncTTS(FakeTTS):
        def __init__(self) -> None:
            super().__init__("moonshine_tts", "en", fill_byte=0x01)
            self.gate = threading.Event()
            self.started = threading.Event()
            self.cancelled = threading.Event()

        async def synthesize_async(self, text: str, language: str) -> RawTtsAudio:
            self.calls.append({"text": text, "language": language})
            self.started.set()
            try:
                while not self.gate.is_set():
                    await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            return RawTtsAudio(
                pcm=bytes([self.fill_byte, 0x00]) * self.samples,
                sample_rate=self.sample_rate,
            )

    with voice_app(tmp_path) as (client, _env, _stub, _browser, _app):
        gated = GatedAsyncTTS()
        _env.tts["moonshine_tts"] = gated
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws)

            # A newer speak request cancels the previous in-flight synthesis.
            ws.send_json({"type": "speak", "text": "first", "language": "en"})
            assert gated.started.wait(3)
            ws.send_json({"type": "speak", "text": "second", "language": "en"})
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not (
                gated.cancelled.is_set() and len(gated.calls) == 2
            ):
                time.sleep(0.01)
            assert gated.cancelled.is_set()
            assert [call["text"] for call in gated.calls] == ["first", "second"]
            gated.gate.set()
            audio = collect_until(ws, "tts.audio")[-1]
            assert audio["text"] == "second"

            # Interrupt cancels in-flight synthesis, reaps it and emits no stale audio.
            gated.gate.clear()
            gated.started.clear()
            gated.cancelled.clear()
            ws.send_json({"type": "speak", "text": "third", "language": "en"})
            assert gated.started.wait(3)
            ws.send_json({"type": "interrupt"})
            assert collect_until(ws, "interrupted")[-1]["type"] == "interrupted"
            assert collect_until(ws, "status")[-1]["status"] == "interrupted"
            assert gated.cancelled.wait(3)

            gated.gate.set()
            ws.send_json({"type": "speak", "text": "fourth", "language": "en"})
            events = collect_until(ws, "tts.audio")
            assert events[-1]["text"] == "fourth"


def test_ws_vad_fallback_remote_disclosure_and_max_length(tmp_path: Path) -> None:
    # --- VAD fallback: raw buffered audio transcribed once VAD is unavailable
    failing_env = FakeVoiceEnv(vad=FakeVadEngine(fail=True))
    with voice_app(tmp_path / "vad", env=failing_env) as (client, env, _stub, _browser, _app):
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, mode="ptt")
            env.stt["faster_whisper"].texts.append("help")
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.stop"})
            events = collect_until(ws, "command.result")
            fallbacks = [e for e in events if e["type"] == "vad.fallback"]
            assert len(fallbacks) == 1
            assert "unavailable" in fallbacks[0]["message"].lower()
            final = next(e for e in events if e["type"] == "transcript.final")
            assert final["text"] == "help" and final["unclear"] is False
            assert events[-1]["ok"] is True and events[-1]["intent"] == "help"
            status = collect_until(ws, "status")[-1]
            assert status["status"] == "idle"
            assert status.get("vad_available") is False and status.get("vad_fallback") is True

            # a second utterance does not repeat the fallback notice
            env.stt["faster_whisper"].texts.append("help")
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.stop"})
            events2 = collect_until(ws, "command.result")
            assert not [e for e in events2 if e["type"] == "vad.fallback"]
            collect_until(ws, "status")

    # --- remote provider disclosure in session.ready, transcript and status
    remote_env = FakeVoiceEnv()
    remote_env.stt["faster_whisper"].descriptor = ProviderDescriptor(
        id="faster_whisper",
        name="Remote Fake STT",
        kind="stt",
        languages=["en", "te"],
        licence="test remote",
        processing_location="remote",
        description="Test remote provider",
    )
    with voice_app(tmp_path / "remote", env=remote_env) as (client, env, _stub, _browser, _app):
        status = client.get("/api/voice/status").json()
        assert status["remote_processing"] is True
        assert status["processing_location"] == "remote"
        assert "Remote processing" in status["disclosure"]
        with client.websocket_connect("/api/voice/ws") as ws:
            ready = start_session(ws, mode="ptt", language="en")
            assert ready["remote_processing"] is True
            assert "Remote processing" in ready["disclosure"]
            assert ready["raw_audio_stored"] is False
            env.stt["faster_whisper"].texts.append("help")
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(128))})
            ws.send_json({"type": "audio.stop"})
            events = collect_until(ws, "command.result")
            final = next(e for e in events if e["type"] == "transcript.final")
            assert final["processing_location"] == "remote"
            assert events[-1]["processing_location"] == "remote"
            collect_until(ws, "status")

    # --- max utterance length in PTT: truncates, warns and processes safely
    # 0.15 s: byte cap is 4800 bytes; VAD max frames is round(150/32)=5 (5120 bytes),
    # so the session byte cap triggers first and warns before processing.
    with voice_app(tmp_path / "max", voice_max_utterance_seconds=0.15) as (
        client,
        env,
        _stub,
        _browser,
        _app,
    ):
        env.stt["faster_whisper"].texts.append("help")
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, mode="ptt")
            ws.send_json({"type": "audio.start"})
            collect_until(ws, "status")
            ws.send_json({"type": "audio.chunk", "pcm": b64(speech_pcm(256))})
            events = collect_until(ws, "transcript.final")
            assert any(e["type"] == "utterance.max_length" for e in events)
            final = events[-1]
            assert final["text"] == "help" and final["unclear"] is False
            command_events = collect_until(ws, "command.result")
            assert command_events[-1]["ok"] is True
            # only the truncated audio (4800 bytes) was sent to STT
            assert env.stt["faster_whisper"].calls[0]["bytes"] == 4800
            assert collect_until(ws, "status")[-1]["status"] == "idle"


def test_voice_session_never_writes_raw_audio_files(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, _stub, _browser, _app):
        before = snapshot_files(tmp_path)
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, mode="ptt")
            run_ptt_transcript(ws, env, "help")
            # TTS via REST and WS writes no raw or synthesized audio to disk in this fake path
            assert client.post(
                "/api/voice/synthesize", json={"text": "Hello", "language": "en"}
            ).status_code == 200
            ws.send_json({"type": "speak", "text": "Hello", "language": "en"})
            collect_until(ws, "tts.audio")
        after = snapshot_files(tmp_path)
        assert after == before
        audio_files = [
            p
            for p in tmp_path.rglob("*")
            if p.is_file() and p.suffix.lower() in {".wav", ".pcm", ".mp3", ".webm", ".ogg", ".flac"}
        ]
        assert audio_files == []
        # no base64 audio leaked into the SQLite database or audit rows
        chunk = b64(speech_pcm(128))
        for path in tmp_path.rglob("*"):
            if path.is_file() and path.suffix == ".db":
                haystack = path.read_bytes()
                assert chunk.encode("ascii") not in haystack
