"""Per-connection voice session over WebSocket: push-to-talk and live streaming.

Audio is received as base64 PCM16 chunks, processed entirely in memory, segmented with
Silero VAD (live mode) and transcribed through the provider router. Clear transcripts are
executed as voice commands through `VoiceCommandExecutor` (the shared `TaskRunner` API);
unclear speech never changes task state. Raw audio is never written to disk or logged.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import time
import uuid
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketState

from meridian.core.logging import get_logger
from meridian.db.audit import write_audit
from meridian.tasks import repository as repo
from meridian.voice.audio import resample_pcm16
from meridian.voice.schemas import VoiceError
from meridian.voice.service import MAX_TTS_REQUEST_CHARS, VoiceService, SUPPORTED_MODES
from meridian.voice.stt import MIN_AUDIO_BYTES
from meridian.voice.text import INPUT_STYLES, assess_transcript
from meridian.voice.vad import FRAME_BYTES, VadConfig, VadSegmenter

logger = get_logger("meridian.voice.session")

MAX_WS_MESSAGE_CHARS = 300_000
MAX_CHUNK_BYTES = 64_000  # 2 s of 16 kHz s16le audio per message
TARGET_RATE = 16000
CONTROL_MESSAGES = (
    "audio.start",
    "audio.chunk",
    "audio.stop",
    "mute",
    "stop",
    "cancel",
    "interrupt",
    "speak",
)


class VoiceSession:
    def __init__(self, service: VoiceService, websocket: WebSocket) -> None:
        self.service = service
        self.websocket = websocket
        self.settings = service.settings
        self.settings_limits = service.settings
        self.session_id = uuid.uuid4().hex[:16]
        self.mode: str | None = None
        self.language: str = "en"
        self.started = False
        self.listening = False
        self.muted = False
        self.task_id: str | None = None
        self.sample_rate = TARGET_RATE
        self.epoch = 0
        self._send_lock = asyncio.Lock()
        self._engine: Any = None
        self._engine_failed = False
        self._segmenter: VadSegmenter | None = None
        self._vad_failed = False
        self._vad_failure_detail: str | None = None
        self._vad_fallback_emitted = False
        self._processing_count = 0
        self._ptt_pcm = bytearray()
        self._ptt_had_speech = False
        self._ptt_done = False
        self._live_pcm = bytearray()
        self._bytes_since_interim = 0
        self._interim_bytes = max(
            FRAME_BYTES,
            int(TARGET_RATE * 2 * max(0.2, self.settings.voice_interim_interval_ms / 1000.0)),
        )
        self._tasks: set[asyncio.Task[Any]] = set()
        self._interim_task: asyncio.Task[Any] | None = None
        self._speak_task: asyncio.Task[Any] | None = None
        self._max_bytes = int(
            self.settings.voice_max_utterance_seconds * TARGET_RATE * 2
        )

    # ------------------------------------------------------------------ helpers
    async def _send(self, payload: dict[str, Any]) -> None:
        if self.websocket.client_state == WebSocketState.DISCONNECTED:
            return
        async with self._send_lock:
            try:
                await self.websocket.send_json(payload)
            except Exception:  # noqa: BLE001 - client disconnect mid-send
                return

    async def _error(self, code: str, message: str, **extra: Any) -> None:
        await self._send({"type": "error", "code": code, "message": message, **extra})

    def _status_payload(self, status: str, **extra: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "status",
            "status": status,
            "mode": self.mode,
            "language": self.language,
            "muted": self.muted,
            "listening": self.listening,
            "task_id": self.task_id,
            "session_id": self.session_id,
        }
        if self._vad_failed:
            payload["vad_available"] = False
            payload["vad_fallback"] = True
        payload.update(extra)
        return payload

    async def _emit_status(self, status: str, **extra: Any) -> None:
        payload = self._status_payload(status, **extra)
        await self._send(payload)

    def _has_processing(self) -> bool:
        return self._processing_count > 0

    async def _emit_idle_or_listening(self, epoch: int, **extra: Any) -> None:
        if epoch != self.epoch:
            return
        await self._emit_status("listening" if self.listening else "idle", **extra)

    def _vad_config(self) -> VadConfig:
        return VadConfig.from_settings(self.settings)

    def _get_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        if self._engine_failed:
            raise RuntimeError("VAD engine unavailable")
        try:
            self._engine = self.service.vad_factory()
        except Exception as exc:  # noqa: BLE001
            self._engine_failed = True
            raise VoiceError("vad_unavailable", f"VAD could not be created: {exc}", 503) from exc
        return self._engine

    def _new_segmenter(self) -> VadSegmenter | None:
        if self._vad_failed:
            return None
        try:
            engine = self._get_engine()
            engine.reset()
            self._segmenter = VadSegmenter(engine, self._vad_config())
        except Exception as exc:  # noqa: BLE001
            self._mark_vad_failed(str(exc))
            return None
        return self._segmenter

    def _mark_vad_failed(self, detail: str) -> None:
        if self._vad_failed:
            return
        self._vad_failed = True
        self._vad_failure_detail = detail[:300]
        self._segmenter = None

    def _feed_vad(self, pcm: bytes) -> list[Any]:
        if self._vad_failed:
            return []
        if self._segmenter is None:
            self._new_segmenter()
        segmenter = self._segmenter
        if segmenter is None:
            return []
        try:
            return segmenter.feed(pcm)
        except VoiceError as exc:
            self._mark_vad_failed(exc.message)
            return []
        except Exception as exc:  # noqa: BLE001 - fall back to raw buffering honestly
            self._mark_vad_failed(str(exc))
            return []

    def _discard_audio(self) -> None:
        self._ptt_pcm.clear()
        self._live_pcm.clear()
        self._ptt_had_speech = False
        self._ptt_done = False
        self._bytes_since_interim = 0
        if self._engine is not None:
            with contextlib.suppress(Exception):
                self._engine.reset()
        self._segmenter = None

    def _cancel_pending(self) -> None:
        self.epoch += 1
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        if self._interim_task is not None and not self._interim_task.done():
            self._interim_task.cancel()
        self._interim_task = None
        self._speak_task = None

    async def _await_pending(self) -> None:
        pending = [t for t in self._tasks if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _audit(self, intent: str, ok: bool, task_id: str | None) -> None:
        factory = self.service.session_factory
        if factory is None:
            return
        try:
            with factory() as session:
                write_audit(
                    session,
                    actor="user",
                    action="voice.command",
                    resource=f"task:{task_id}" if task_id else "voice",
                    details={
                        "intent": intent,
                        "ok": ok,
                        "mode": self.mode,
                        "language": self.language,
                        "session_id": self.session_id,
                    },
                )
                session.commit()
        except Exception:  # noqa: BLE001 - audit failure must not break voice
            logger.warning("voice_command_audit_failed", extra={"intent": intent})

    # ------------------------------------------------------------------ main loop
    async def run(self) -> None:
        try:
            while True:
                raw = await self.websocket.receive_text()
                if len(raw) > MAX_WS_MESSAGE_CHARS:
                    await self._error("message_too_large", "Voice message is too large.")
                    continue
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    await self._error("invalid_json", "Voice message was not valid JSON.")
                    continue
                if not isinstance(message, dict):
                    await self._error("invalid_message", "Voice message must be a JSON object.")
                    continue
                should_continue = await self._handle(message)
                if not should_continue:
                    break
        except Exception as exc:  # disconnect or transport failure
            name = type(exc).__name__
            if "Disconnect" not in name:
                logger.info("voice_session_closed", extra={"session_id": self.session_id, "reason": name})
        finally:
            self._cancel_pending()
            await self._await_pending()
            self._discard_audio()

    async def _handle(self, message: dict[str, Any]) -> bool:
        msg_type = message.get("type")
        if not isinstance(msg_type, str) or not msg_type:
            await self._error("invalid_message", "Voice message needs a string 'type'.")
            return True
        if msg_type == "session.start":
            await self._handle_start(message)
            return True
        if not self.started:
            await self._error("not_started", "Send session.start before using the voice session.")
            return True
        handlers = {
            "audio.start": self._handle_audio_start,
            "audio.chunk": self._handle_audio_chunk,
            "audio.stop": self._handle_audio_stop,
            "mute": self._handle_mute,
            "stop": self._handle_stop,
            "cancel": self._handle_cancel,
            "interrupt": self._handle_interrupt,
            "speak": self._handle_speak,
            "session.end": self._handle_session_end,
        }
        handler = handlers.get(msg_type)
        if handler is None:
            await self._error("unknown_message", f"Unknown voice message type: {msg_type}")
            return True
        await handler(message)
        return msg_type != "session.end"

    # ------------------------------------------------------------------ session lifecycle
    async def _handle_start(self, message: dict[str, Any]) -> None:
        if not self.settings.voice_enabled:
            await self._error("voice_disabled", "Voice is disabled in settings.")
            return
        mode = message.get("mode", "ptt")
        language = message.get("language", "en")
        if mode not in SUPPORTED_MODES:
            await self._error("invalid_mode", f"Mode must be one of {list(SUPPORTED_MODES)}.")
            return
        if language not in INPUT_STYLES:
            await self._error("invalid_language", f"Language must be one of {list(INPUT_STYLES)}.")
            return
        task_context = message.get("task_id")
        if task_context is not None and not isinstance(task_context, str):
            await self._error("invalid_task_id", "task_id must be a string or null.")
            return
        task_id = (task_context or "").strip() or None
        # Validate the starting task context instead of keeping a dangling id.
        if (
            task_id is not None
            and self.service.session_factory is not None
            and repo.get_task(self.service.session_factory, task_id) is None
        ):
            await self._error("task_not_found", f"Task '{task_id}' was not found.")
            return
        self._cancel_pending()
        await self._await_pending()
        self.mode = mode
        self.language = language
        self.task_id = task_id
        self.started = True
        self.listening = False
        self.muted = False
        self.sample_rate = TARGET_RATE
        self._vad_failed = False
        self._vad_failure_detail = None
        self._vad_fallback_emitted = False
        self._discard_audio()
        info = self.service.session_info(mode, language)
        await self._send(
            {
                "type": "session.ready",
                "session_id": self.session_id,
                "mode": mode,
                "language": language,
                "task_id": self.task_id,
                **info,
                "vad": {"id": "silero", "name": "Silero VAD", "licence": "MIT"},
                "control": list(CONTROL_MESSAGES),
            }
        )
        await self._emit_status("idle")

    async def _handle_session_end(self, _message: dict[str, Any]) -> None:
        self._cancel_pending()
        self._discard_audio()
        self.listening = False
        await self._emit_status("idle")

    async def _handle_audio_start(self, message: dict[str, Any]) -> None:
        sample_rate = message.get("sample_rate", TARGET_RATE)
        if not isinstance(sample_rate, int) or isinstance(sample_rate, bool) or not (8000 <= sample_rate <= 48000):
            await self._error("invalid_sample_rate", "sample_rate must be an integer between 8000 and 48000.")
            return
        self._cancel_pending()
        await self._await_pending()
        self.sample_rate = sample_rate
        self._discard_audio()
        self.listening = True
        await self._emit_vad_fallback_if_needed()
        await self._emit_status("listening")

    async def _emit_vad_fallback_if_needed(self) -> None:
        if not self._vad_failed or not self._vad_failure_detail or self._vad_fallback_emitted:
            return
        self._vad_fallback_emitted = True
        await self._send(
            {
                "type": "vad.fallback",
                "message": (
                    "Speech detection (Silero VAD) is unavailable; audio is processed "
                    "as a single utterance without automatic segmentation."
                ),
                "detail": self._vad_failure_detail,
            }
        )

    async def _handle_audio_chunk(self, message: dict[str, Any]) -> None:
        if not self.listening:
            await self._error("not_listening", "Start audio capture before sending audio.")
            return
        if self.muted:
            return
        encoded = message.get("pcm")
        if not isinstance(encoded, str) or not encoded:
            await self._error("invalid_audio", "Audio chunk needs a non-empty base64 'pcm' field.")
            return
        try:
            pcm = base64.b64decode(encoded.encode("ascii"), validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            await self._error("invalid_audio", "Audio chunk was not valid base64.")
            return
        if len(pcm) > MAX_CHUNK_BYTES:
            await self._error("chunk_too_large", "Audio chunk exceeds the per-message limit.")
            return
        if len(pcm) % 2:
            pcm = pcm[:-1]
        if not pcm:
            return
        if self.sample_rate != TARGET_RATE:
            pcm = resample_pcm16(pcm, self.sample_rate, TARGET_RATE)
            if not pcm:
                return
        if self.mode == "ptt":
            await self._handle_ptt_audio(pcm)
        else:
            await self._handle_live_audio(pcm)

    async def _handle_ptt_audio(self, pcm: bytes) -> None:
        if self._ptt_done:
            return
        overflow = len(self._ptt_pcm) + len(pcm) > self._max_bytes
        if overflow:
            remaining = self._max_bytes - len(self._ptt_pcm)
            accepted = pcm[:remaining] if remaining > 0 else b""
            if accepted:
                self._ptt_pcm.extend(accepted)
            feed_pcm = accepted
        else:
            self._ptt_pcm.extend(pcm)
            feed_pcm = pcm
        events = self._feed_vad(feed_pcm) if feed_pcm else []
        if self._vad_failed:
            await self._emit_vad_fallback_if_needed()
            if overflow:
                await self._send(
                    {
                        "type": "utterance.max_length",
                        "message": "Maximum utterance length reached; processing the captured audio.",
                    }
                )
                self.listening = False
                await self._finish_ptt()
            return
        for event in events:
            if event.kind == "speech_start":
                self._ptt_had_speech = True
                await self._emit_status("speech")
            elif event.kind == "speech_end":
                self._ptt_done = True
                self._spawn_processing(event.pcm, self.epoch, source="ptt")
                self._ptt_pcm.clear()
                return
        if overflow:
            await self._send(
                {
                    "type": "utterance.max_length",
                    "message": "Maximum utterance length reached; processing the captured audio.",
                }
            )
            self.listening = False
            await self._finish_ptt()

    async def _handle_live_audio(self, pcm: bytes) -> None:
        if len(self._live_pcm) + len(pcm) > self._max_bytes:
            self._live_pcm.extend(pcm[: max(0, self._max_bytes - len(self._live_pcm))])
            await self._send(
                {
                    "type": "utterance.max_length",
                    "message": "Maximum utterance length reached; processing the captured audio.",
                }
            )
            await self._flush_live_speech()
            return
        self._live_pcm.extend(pcm)
        events = self._feed_vad(pcm)
        if self._vad_failed:
            await self._emit_vad_fallback_if_needed()
            return
        self._bytes_since_interim += len(pcm)
        for event in events:
            if event.kind == "speech_start":
                await self._emit_status("speech")
            elif event.kind == "speech_end":
                self._cancel_interim()
                self._spawn_processing(event.pcm, self.epoch, source="live")
                self._live_pcm.clear()
                self._bytes_since_interim = 0
            elif event.kind == "speech_discard":
                self._live_pcm.clear()
                self._bytes_since_interim = 0
                await self._send(
                    {
                        "type": "speech.discarded",
                        "reason": "too_short",
                        "message": "That was too short to transcribe, so nothing was changed.",
                    }
                )
        if (
            self._segmenter is not None
            and self._segmenter.speech_active
            and self._bytes_since_interim >= self._interim_bytes
            and (self._interim_task is None or self._interim_task.done())
        ):
            audio = self._segmenter.current_audio
            if audio:
                self._bytes_since_interim = 0
                self._interim_task = self._spawn(self._run_interim(audio, self.epoch))

    def _cancel_interim(self) -> None:
        if self._interim_task is not None and not self._interim_task.done():
            self._interim_task.cancel()
        self._interim_task = None

    async def _run_interim(self, pcm: bytes, epoch: int) -> None:
        try:
            result = await self.service.stt.transcribe(pcm, self.language)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - interim failures are non-fatal
            return
        if epoch != self.epoch:
            return
        if not result.text.strip():
            return
        await self._send(
            {
                "type": "transcript.partial",
                "text": result.text,
                "language": result.language,
                "provider": result.provider,
                "latency_ms": result.latency_ms,
                "processing_location": result.processing_location,
                "session_id": self.session_id,
            }
        )

    async def _flush_live_speech(self) -> bool:
        """Finalize whatever speech is buffered in live mode. Returns True if processing started."""
        self._cancel_interim()
        if self._vad_failed or self._segmenter is None:
            pcm = bytes(self._live_pcm)
            self._live_pcm.clear()
            if len(pcm) >= MIN_AUDIO_BYTES:
                self._spawn_processing(pcm, self.epoch, source="live")
                return True
            return False
        segmenter = self._segmenter
        pcm = segmenter.current_audio if segmenter.speech_active else b""
        self._discard_audio()
        if len(pcm) >= MIN_AUDIO_BYTES:
            self._spawn_processing(pcm, self.epoch, source="live")
            return True
        return False

    async def _finish_ptt(self) -> str:
        """Finish a PTT utterance. Returns 'processing', 'unclear' or 'none'."""
        already_done = self._ptt_done
        if already_done:
            self._discard_audio()
            return "none"
        if self._vad_failed:
            pcm = bytes(self._ptt_pcm)
            self._discard_audio()
            if len(pcm) >= MIN_AUDIO_BYTES:
                self._spawn_processing(pcm, self.epoch, source="ptt")
                return "processing"
            await self._emit_unclear("empty_transcript", "I didn't catch any speech, so nothing was changed.")
            return "unclear"
        pcm = bytes(self._ptt_pcm)
        had_speech = self._ptt_had_speech
        self._discard_audio()
        if not had_speech or len(pcm) < MIN_AUDIO_BYTES:
            await self._emit_unclear(
                "no_speech_detected",
                "I didn't detect clear speech, so nothing was changed.",
            )
            return "unclear"
        self._spawn_processing(pcm, self.epoch, source="ptt")
        return "processing"

    async def _emit_unclear(self, reason: str, message: str) -> None:
        await self._send(
            {
                "type": "transcript.final",
                "text": "",
                "language": self.language,
                "provider": None,
                "unclear": True,
                "unclear_reason": reason,
                "message": message,
                "processing_location": "local",
                "session_id": self.session_id,
            }
        )
        await self._send(
            {
                "type": "command.result",
                "ok": False,
                "intent": "unclear",
                "speech": message,
                "task_id": self.task_id,
                "error_code": reason,
            }
        )

    async def _handle_audio_stop(self, _message: dict[str, Any]) -> None:
        if not self.started:
            return
        if not self.listening:
            await self._emit_status("idle")
            return
        self.listening = False
        if self.muted:
            self._discard_audio()
            await self._emit_status("muted")
            return
        if self.mode == "ptt":
            outcome = await self._finish_ptt()
            if outcome == "processing" or self._has_processing():
                return  # the worker emits the next idle/listening status
            await self._emit_status("idle")
            return
        # live mode
        if self._vad_failed:
            pcm = bytes(self._live_pcm)
            await self._flush_live_speech()
            if len(pcm) >= MIN_AUDIO_BYTES:
                return
            await self._emit_status("idle")
            return
        processed = await self._flush_live_speech()
        if processed or self._has_processing():
            return
        await self._emit_status("idle")

    async def _handle_mute(self, message: dict[str, Any]) -> None:
        muted = message.get("muted")
        if not isinstance(muted, bool):
            await self._error("invalid_mute", "mute message needs boolean 'muted'.")
            return
        if muted == self.muted:
            await self._emit_status("muted" if self.muted else ("listening" if self.listening else "idle"))
            return
        self.muted = muted
        if muted:
            self._cancel_interim()
            self._discard_audio()
            await self._emit_status("muted")
        else:
            self._discard_audio()
            await self._emit_status("listening" if self.listening else "idle")

    async def _handle_stop(self, _message: dict[str, Any]) -> None:
        """Stop listening gracefully: buffered speech is still finalized and processed.

        Use `cancel` to discard buffered/in-flight work or `interrupt` to abort
        in-flight transcription/synthesis and audio playback.
        """

        was_active = self.listening or self._has_pending_audio()
        self.listening = False
        if not was_active:
            await self._emit_status("stopped")
            return
        if self.mode == "ptt":
            outcome = await self._finish_ptt()
            if outcome == "processing" or self._has_processing():
                return
            await self._emit_status("stopped")
            return
        processed = await self._flush_live_speech()
        if processed or self._has_processing():
            return
        await self._emit_status("stopped")

    def _has_pending_audio(self) -> bool:
        if self.mode == "ptt":
            return bool(self._ptt_pcm) and not self._ptt_done
        if self._segmenter is not None and self._segmenter.speech_active:
            return bool(self._segmenter.current_audio)
        return bool(self._live_pcm)

    async def _handle_cancel(self, _message: dict[str, Any]) -> None:
        self._cancel_pending()
        await self._await_pending()
        self._discard_audio()
        self.listening = False
        await self._send({"type": "cancelled", "session_id": self.session_id})
        await self._emit_status("cancelled")

    async def _handle_interrupt(self, _message: dict[str, Any]) -> None:
        self._cancel_pending()
        await self._await_pending()
        self._discard_audio()
        self.listening = False
        await self._send({"type": "interrupted", "session_id": self.session_id})
        await self._emit_status("interrupted")

    async def _handle_speak(self, message: dict[str, Any]) -> None:
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            await self._error("invalid_text", "speak message needs non-empty text.")
            return
        cleaned = " ".join(text.split())
        if len(cleaned) > MAX_TTS_REQUEST_CHARS:
            await self._error("text_too_long", f"Text exceeds {MAX_TTS_REQUEST_CHARS} characters.")
            return
        style = message.get("language", self.language)
        if style not in INPUT_STYLES:
            await self._error("invalid_language", f"Language must be one of {list(INPUT_STYLES)}.")
            return
        if not self.settings.voice_tts_enabled:
            await self._error("tts_disabled", "Text-to-speech is disabled in settings.")
            return
        # Bound synthesis to one in-flight request per session: a newer speak request
        # cancels the previous one (and reaps its subprocess when cancellable).
        previous = self._speak_task
        if previous is not None and not previous.done():
            previous.cancel()
            await asyncio.gather(previous, return_exceptions=True)
        epoch = self.epoch
        self._speak_task = self._spawn(self._run_speak(cleaned, style, epoch))

    async def _run_speak(self, text: str, style: str, epoch: int) -> None:
        started = time.perf_counter()
        try:
            result = await self.service.synthesize_async(text, style)
        except asyncio.CancelledError:
            raise
        except VoiceError as exc:
            if epoch == self.epoch:
                await self._send(
                    {
                        "type": "tts.error",
                        "code": exc.code,
                        "message": exc.message,
                        "session_id": self.session_id,
                    }
                )
            return
        except Exception:  # noqa: BLE001 - never leak internals
            logger.exception("voice_tts_failed", extra={"session_id": self.session_id})
            if epoch == self.epoch:
                await self._send(
                    {
                        "type": "tts.error",
                        "code": "tts_failed",
                        "message": "Text-to-speech failed unexpectedly.",
                        "session_id": self.session_id,
                    }
                )
            return
        if epoch != self.epoch:
            return
        await self._send(
            {
                "type": "tts.audio",
                "session_id": self.session_id,
                "elapsed_ms": int(round((time.perf_counter() - started) * 1000)),
                **result,
            }
        )

    # ------------------------------------------------------------------ final transcription
    def _spawn_processing(self, pcm: bytes, epoch: int, *, source: str) -> None:
        self._spawn(self._run_processing(pcm, epoch, source=source))

    async def _run_processing(self, pcm: bytes, epoch: int, *, source: str) -> None:
        self._processing_count += 1
        try:
            await self._run_processing_inner(pcm, epoch, source=source)
        finally:
            self._processing_count -= 1

    async def _run_processing_inner(self, pcm: bytes, epoch: int, *, source: str) -> None:
        if epoch != self.epoch:
            return
        await self._emit_status("processing", source=source)
        started = time.perf_counter()
        try:
            result = await self.service.stt.transcribe(pcm, self.language)
        except asyncio.CancelledError:
            raise
        except VoiceError as exc:
            if epoch != self.epoch:
                return
            await self._error(exc.code, exc.message, stage="stt")
            await self._emit_idle_or_listening(epoch)
            return
        except Exception:  # noqa: BLE001
            logger.exception("voice_stt_unexpected", extra={"session_id": self.session_id})
            if epoch != self.epoch:
                return
            await self._error("stt_failed", "Speech-to-text failed unexpectedly.", stage="stt")
            await self._emit_idle_or_listening(epoch)
            return
        if epoch != self.epoch:
            return
        assessment = assess_transcript(
            result.text,
            confidence=result.confidence,
            no_speech_prob=result.no_speech_prob,
            min_confidence=self.settings.voice_min_confidence,
        )
        final_payload: dict[str, Any] = {
            "type": "transcript.final",
            "text": result.text,
            "language": result.language,
            "style": self.language,
            "provider": result.provider,
            "latency_ms": result.latency_ms,
            "confidence": result.confidence,
            "no_speech_prob": result.no_speech_prob,
            "processing_location": result.processing_location,
            "fallback_used": result.fallback_used,
            "attempts": result.attempts,
            "unclear": assessment.unclear,
            "unclear_reason": assessment.reason,
            "message": assessment.message or None,
            "source": source,
            "session_id": self.session_id,
            "task_id": self.task_id,
        }
        await self._send(final_payload)
        if assessment.unclear:
            message = assessment.message
            await self._send(
                {
                    "type": "command.result",
                    "ok": False,
                    "intent": "unclear",
                    "speech": message,
                    "task_id": self.task_id,
                    "error_code": assessment.reason,
                    "processing_location": result.processing_location,
                }
            )
            await self._emit_idle_or_listening(epoch)
            return
        executor = self.service.commands
        if executor is None:
            await self._error("commands_unavailable", "Voice commands are not available.")
            await self._emit_idle_or_listening(epoch)
            return
        command_result, new_context = await executor.execute(
            result.text,
            context_task_id=self.task_id,
            language=self.language,
        )
        if epoch != self.epoch:
            return
        self.task_id = new_context
        self._audit(command_result.intent, command_result.ok, command_result.task_id)
        payload = command_result.to_dict()
        payload.update(
            {
                "type": "command.result",
                "processing_location": result.processing_location,
                "session_id": self.session_id,
                "context_task_id": self.task_id,
                "elapsed_ms": int(round((time.perf_counter() - started) * 1000)),
            }
        )
        await self._send(payload)
        await self._emit_idle_or_listening(epoch)
