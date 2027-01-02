"""Text-to-speech providers (Moonshine TTS English, Piper English/Telugu) and service.

Tenglish synthesis is language-aware: `segment_for_tts` splits text by script /
romanised-Telugu lexicon and each segment is synthesized by the route for its
language, then resampled and concatenated into 16 kHz mono PCM for the client.

Cancellation: `MoonshineTtsProvider.synthesize_async` runs the CLI as an asyncio
subprocess and terminates/kills/reaps it on timeout or cancellation. Piper synthesis is
in-process native ONNX (serialised by a lock) and runs in a worker thread via
`asyncio.to_thread`; cancelling the awaiting task discards the result immediately, but the
underlying native synthesis call cannot be interrupted mid-call and finishes in the worker
thread. Voice sessions additionally bound synthesis to one in-flight request per session.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Protocol

from meridian.core.config import Settings
from meridian.core.logging import get_logger
from meridian.voice.audio import (
    TARGET_SAMPLE_RATE,
    pcm_duration_ms,
    resample_pcm16,
    silence_pcm,
    wav_bytes_to_pcm16,
)
from meridian.voice.schemas import (
    ProviderDescriptor,
    RawTtsAudio,
    TTSResult,
    TtsSegment,
    VoiceError,
)
from meridian.voice.stt import resolve_executable
from meridian.voice.text import segment_for_tts

logger = get_logger("meridian.voice.tts")

MAX_TTS_CHARS = 2000
INTER_SEGMENT_SILENCE_MS = 60


class TtsError(VoiceError):
    def __init__(self, code: str, message: str, status_code: int = 502) -> None:
        super().__init__(code, message, status_code=status_code)


class TTSProvider(Protocol):
    descriptor: ProviderDescriptor
    language: str

    def available(self) -> tuple[bool, str]: ...

    def synthesize(self, text: str, language: str) -> RawTtsAudio: ...


class PiperVoiceProvider:
    """Piper ONNX voice via the `piper-tts` Python package."""

    def __init__(self, *, provider_id: str, language: str, model_path: Path, voice_label: str) -> None:
        self.language = language
        self.model_path = model_path
        dataset_licence = (
            "voice model te_IN-venkatesh-medium CC-BY-4.0 (AI4Bharat IndicVoices-R); "
            if language == "te"
            else "voice model en_US-amy-medium dataset licence per mimic3-voices/Hi-Fi TTS card; "
        )
        self.descriptor = ProviderDescriptor(
            id=provider_id,
            name=f"Piper {'Telugu' if language == 'te' else 'English'} ({voice_label})",
            kind="tts",
            languages=[language],
            licence=f"piper-tts package GPL-3.0-or-later; {dataset_licence}check before distribution",
            processing_location="local",
            description="On-device Piper ONNX voice model.",
        )
        self._voice: Any = None
        self._lock = threading.Lock()

    def available(self) -> tuple[bool, str]:
        if importlib.util.find_spec("piper_tts") is None and importlib.util.find_spec("piper") is None:
            return False, "piper-tts is not installed (install with `pip install -e .[voice]`)"
        if not self.model_path.is_file():
            return (
                False,
                f"Piper voice model not found at {self.model_path} "
                "(run scripts/voice_setup.ps1 to download voices)",
            )
        return True, f"voice: {self.model_path.name}"

    def _load_voice(self) -> Any:
        if self._voice is not None:
            return self._voice
        try:
            from piper_tts import PiperVoice
        except Exception:
            try:
                from piper import PiperVoice  # type: ignore[no-redef]
            except Exception as exc:  # noqa: BLE001
                logger.warning("piper_import_failed", extra={"error": str(exc)[:300]})
                raise TtsError(
                    "tts_unavailable",
                    "piper-tts could not be imported. See server logs for details.",
                    503,
                ) from exc
            logger.warning("piper_legacy_import", extra={"note": "piper package imported; piper_tts preferred"})
        try:
            self._voice = PiperVoice.load(str(self.model_path))
        except Exception as exc:  # noqa: BLE001
            logger.warning("piper_load_failed", extra={"error": str(exc)[:300]})
            raise TtsError(
                "model_load_failed",
                "Piper voice could not be loaded. See server logs for details.",
            ) from exc
        return self._voice

    def synthesize(self, text: str, language: str) -> RawTtsAudio:
        if language != self.language:
            raise TtsError(
                "unsupported_language",
                f"{self.descriptor.id} does not support '{language}'.",
                status_code=422,
            )
        with self._lock:
            voice = self._load_voice()
            try:
                from piper_tts import SynthesisConfig
            except Exception:
                from piper import SynthesisConfig  # type: ignore[no-redef]
            try:
                chunks = list(voice.synthesize(text, SynthesisConfig()))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "piper_synthesis_failed", extra={"provider": self.descriptor.id, "error": str(exc)[:300]}
                )
                raise TtsError(
                    "tts_failed",
                    "Piper could not synthesize the text. See server logs for details.",
                ) from exc
        pcm = b"".join(bytes(chunk.audio_int16_bytes) for chunk in chunks)
        if not pcm:
            raise TtsError("tts_failed", "Piper produced no audio.")
        sample_rate = int(getattr(voice.config, "sample_rate", 22050))
        return RawTtsAudio(pcm=pcm, sample_rate=sample_rate)


class MoonshineTtsProvider:
    """Moonshine TTS (English) via the `moonshine-voice tts` CLI.

    Synthesis writes only ephemeral synthesized output inside an OS temp directory
    which is removed immediately; microphone audio is never passed here.
    """

    language = "en"
    descriptor = ProviderDescriptor(
        id="moonshine_tts",
        name="Moonshine TTS (English)",
        kind="tts",
        languages=["en"],
        licence=(
            "moonshine-voice package MIT; TTS assets third-party (default Kokoro voice; "
            "other voices Piper/ZipVoice/Phonon) - see Moonshine TTS data README, check before distribution"
        ),
        processing_location="local",
        description="On-device English neural TTS; voice assets download on first use.",
    )

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cli = resolve_executable(
            "moonshine-voice",
            extra_dirs=(Path(sys.executable).parent / "Scripts", Path(sys.executable).parent),
        )

    def available(self) -> tuple[bool, str]:
        if importlib.util.find_spec("moonshine_voice") is None:
            return False, "moonshine_voice is not installed (install with `pip install -e .[voice]`)"
        if self._cli is None:
            return False, "moonshine-voice CLI not found; install with `pip install -e .[voice]`"
        return True, f"CLI: {self._cli} (voice assets download on first use)"

    def _command_args(self, text: str) -> list[str]:
        assert self._cli is not None
        args = [
            str(self._cli),
            "tts",
            "--language",
            self.settings.voice_moonshine_tts_language,
            "--text",
            text,
        ]
        voice = (self.settings.voice_moonshine_tts_voice or "").strip()
        if voice:
            args.extend(["--voice", voice])
        return args

    @staticmethod
    def _env() -> dict[str, str]:
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return env

    @staticmethod
    def _failed(returncode: int | None, stderr: bytes) -> TtsError:
        stderr_lines = stderr.decode("utf-8", "replace").strip().splitlines()
        tail = stderr_lines[-1][:300] if stderr_lines else f"exit code {returncode}"
        # Keep CLI stderr (which may include local paths) in server logs only.
        logger.warning(
            "moonshine_tts_failed",
            extra={"returncode": returncode, "stderr_tail": tail},
        )
        return TtsError(
            "tts_failed",
            "Moonshine TTS could not synthesize the text. See server logs for details.",
        )

    @staticmethod
    async def _stop_process(process: asyncio.subprocess.Process) -> None:
        with contextlib.suppress(ProcessLookupError, OSError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=2.0)
            return
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()
        with contextlib.suppress(Exception):
            await process.wait()

    def _parse_output(self, wav_bytes: bytes) -> RawTtsAudio:
        try:
            pcm, rate = wav_bytes_to_pcm16(wav_bytes)
        except ValueError as exc:
            logger.warning("moonshine_tts_bad_wav", extra={"error": str(exc)[:300]})
            raise TtsError("tts_failed", "Moonshine TTS returned unreadable audio.") from exc
        if not pcm:
            raise TtsError("tts_failed", "Moonshine TTS produced no audio.")
        return RawTtsAudio(pcm=pcm, sample_rate=rate)

    def _validate_request(self, language: str) -> None:
        if language != "en":
            raise TtsError(
                "unsupported_language",
                "Moonshine TTS is used for English only in this configuration; use Piper Telugu for Telugu.",
                status_code=422,
            )
        if self._cli is None:
            raise TtsError("tts_unavailable", "moonshine-voice CLI is not available.", 503)

    def synthesize(self, text: str, language: str) -> RawTtsAudio:
        self._validate_request(language)
        args = self._command_args(text)
        with tempfile.TemporaryDirectory(prefix="meridian-tts-") as tmp:
            out_path = Path(tmp) / "speech.wav"
            args.extend(["--out", str(out_path)])
            try:
                completed = subprocess.run(
                    args,
                    capture_output=True,
                    timeout=self.settings.voice_moonshine_tts_timeout_seconds,
                    check=False,
                    env=self._env(),
                )
            except subprocess.TimeoutExpired as exc:
                raise TtsError("tts_timeout", "Moonshine TTS timed out.") from exc
            except OSError as exc:
                logger.warning("moonshine_tts_start_failed", extra={"error": str(exc)[:300]})
                raise TtsError(
                    "tts_unavailable",
                    "moonshine-voice could not be started. See server logs for details.",
                    503,
                ) from exc
            if completed.returncode != 0 or not out_path.is_file():
                raise self._failed(completed.returncode, completed.stderr)
            wav_bytes = out_path.read_bytes()
        return self._parse_output(wav_bytes)

    async def synthesize_async(self, text: str, language: str) -> RawTtsAudio:
        """Cancellable synthesis: the CLI subprocess is terminated/reaped on cancel."""

        self._validate_request(language)
        args = self._command_args(text)
        with tempfile.TemporaryDirectory(prefix="meridian-tts-") as tmp:
            out_path = Path(tmp) / "speech.wav"
            args.extend(["--out", str(out_path)])
            try:
                process = await asyncio.create_subprocess_exec(
                    *args,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=self._env(),
                )
            except OSError as exc:
                logger.warning("moonshine_tts_start_failed", extra={"error": str(exc)[:300]})
                raise TtsError(
                    "tts_unavailable",
                    "moonshine-voice could not be started. See server logs for details.",
                    503,
                ) from exc
            try:
                _stdout, stderr = await asyncio.wait_for(
                    process.communicate(),
                    timeout=self.settings.voice_moonshine_tts_timeout_seconds,
                )
            except asyncio.TimeoutError as exc:
                await self._stop_process(process)
                raise TtsError("tts_timeout", "Moonshine TTS timed out.") from exc
            except asyncio.CancelledError:
                await self._stop_process(process)
                raise
            if process.returncode != 0 or not out_path.is_file():
                raise self._failed(process.returncode, stderr)
            wav_bytes = out_path.read_bytes()
        return self._parse_output(wav_bytes)


class TtsService:
    """Route text/segments to TTS providers, resample to 16 kHz and join."""

    def __init__(
        self,
        providers: dict[str, TTSProvider],
        routes: dict[str, list[str]],
        settings: Settings,
    ) -> None:
        self.providers = providers
        self.routes = routes
        self.settings = settings

    def route_ids(self, language: str) -> list[str]:
        return list(self.routes.get(language, []))

    def available_for(self, style: str) -> bool:
        languages = {"en": ["en"], "te": ["te"], "tenglish": ["en", "te"]}[style]
        for language in languages:
            if not any(
                (provider := self.providers.get(pid)) is not None and provider.available()[0]
                for pid in self.route_ids(language)
            ):
                return False
        return True

    def _synthesize_segment(
        self,
        text: str,
        language: str,
    ) -> tuple[bytes, str, int, bool, list[dict[str, Any]]]:
        route = self.route_ids(language)
        if not route:
            raise TtsError("tts_unavailable", f"No text-to-speech provider is configured for '{language}'.", 503)
        attempts: list[dict[str, Any]] = []
        last_error: TtsError | None = None
        for provider_id in route:
            provider = self.providers.get(provider_id)
            if provider is None:
                attempts.append({"provider": provider_id, "status": "not_configured"})
                continue
            ok, detail = provider.available()
            if not ok:
                attempts.append({"provider": provider_id, "status": "unavailable", "detail": detail})
                continue
            started = time.perf_counter()
            try:
                raw = provider.synthesize(text, language)
            except TtsError as exc:
                attempts.append(
                    {
                        "provider": provider_id,
                        "status": "error",
                        "code": exc.code,
                        "message": exc.message,
                        "latency_ms": int(round((time.perf_counter() - started) * 1000)),
                    }
                )
                last_error = exc
                continue
            except Exception:  # noqa: BLE001
                logger.exception("voice_tts_provider_error", extra={"provider": provider_id})
                attempts.append(
                    {
                        "provider": provider_id,
                        "status": "error",
                        "code": "tts_provider_error",
                        "message": f"{provider_id} failed unexpectedly",
                    }
                )
                last_error = TtsError("tts_provider_error", f"{provider_id} failed unexpectedly.")
                continue
            if not raw.pcm:
                attempts.append({"provider": provider_id, "status": "error", "code": "empty_audio"})
                last_error = TtsError("tts_failed", f"{provider_id} produced no audio.")
                continue
            elapsed = int(round((time.perf_counter() - started) * 1000))
            resampled = resample_pcm16(raw.pcm, raw.sample_rate, TARGET_SAMPLE_RATE)
            attempts.append({"provider": provider_id, "status": "ok", "latency_ms": elapsed})
            return resampled, provider_id, elapsed, bool(attempts[:-1]), attempts

        if last_error is not None:
            raise last_error
        details = "; ".join(
            f"{attempt['provider']}: {attempt.get('detail') or attempt['status']}" for attempt in attempts
        )
        raise TtsError(
            "tts_unavailable",
            f"No text-to-speech provider is available for '{language}' ({details}).",
            status_code=503,
        )

    def _prepare(self, text: str, style: str) -> tuple[str, list[Any]]:
        if style not in ("en", "te", "tenglish"):
            raise TtsError("unsupported_language", f"Unsupported language style: {style}", 422)
        cleaned = " ".join((text or "").split())
        if not cleaned:
            raise TtsError("empty_text", "Text to synthesize is empty.", 422)
        if len(cleaned) > MAX_TTS_CHARS:
            raise TtsError("text_too_long", f"Text exceeds {MAX_TTS_CHARS} characters.", 422)
        segments = segment_for_tts(cleaned, style)
        if not segments:
            raise TtsError("empty_text", "Text to synthesize is empty.", 422)
        return cleaned, segments

    def _build_result(
        self,
        cleaned: str,
        style: str,
        started: float,
        outputs: list[tuple[Any, bytes, str, int, bool]],
    ) -> TTSResult:
        pcm_parts: list[bytes] = []
        segment_results: list[TtsSegment] = []
        used_providers: list[str] = []
        any_fallback = False
        any_remote = False
        for index, (segment, pcm, provider_id, latency_ms, fallback) in enumerate(outputs):
            provider = self.providers.get(provider_id)
            if provider is not None and provider.descriptor.processing_location != "local":
                any_remote = True
            if provider_id not in used_providers:
                used_providers.append(provider_id)
            any_fallback = any_fallback or fallback
            if index > 0 and pcm:
                pcm_parts.append(silence_pcm(INTER_SEGMENT_SILENCE_MS, TARGET_SAMPLE_RATE))
            pcm_parts.append(pcm)
            segment_results.append(
                TtsSegment(
                    language=segment.language,
                    text=segment.text,
                    provider=provider_id,
                    latency_ms=latency_ms,
                    sample_rate=TARGET_SAMPLE_RATE,
                    duration_ms=pcm_duration_ms(pcm, TARGET_SAMPLE_RATE),
                )
            )
        total_pcm = b"".join(pcm_parts)
        total_latency = int(round((time.perf_counter() - started) * 1000))
        return TTSResult(
            text=cleaned,
            language=style,
            pcm=total_pcm,
            sample_rate=TARGET_SAMPLE_RATE,
            provider="+".join(used_providers),
            segments=segment_results,
            latency_ms=total_latency,
            processing_location="remote" if any_remote else "local",
            fallback_used=any_fallback,
        )

    async def _synthesize_segment_async(
        self, text: str, language: str
    ) -> tuple[bytes, str, int, bool, list[dict[str, Any]]]:
        route = self.route_ids(language)
        if not route:
            raise TtsError(
                "tts_unavailable", f"No text-to-speech provider is configured for '{language}'.", 503
            )
        attempts: list[dict[str, Any]] = []
        last_error: TtsError | None = None
        for provider_id in route:
            provider = self.providers.get(provider_id)
            if provider is None:
                attempts.append({"provider": provider_id, "status": "not_configured"})
                continue
            ok, detail = provider.available()
            if not ok:
                attempts.append({"provider": provider_id, "status": "unavailable", "detail": detail})
                continue
            started = time.perf_counter()
            try:
                async_synth = getattr(provider, "synthesize_async", None)
                if callable(async_synth):
                    raw = await async_synth(text, language)
                else:
                    raw = await asyncio.to_thread(provider.synthesize, text, language)
            except asyncio.CancelledError:
                raise
            except TtsError as exc:
                attempts.append(
                    {
                        "provider": provider_id,
                        "status": "error",
                        "code": exc.code,
                        "message": exc.message,
                        "latency_ms": int(round((time.perf_counter() - started) * 1000)),
                    }
                )
                last_error = exc
                continue
            except Exception:  # noqa: BLE001
                logger.exception("voice_tts_provider_error", extra={"provider": provider_id})
                attempts.append(
                    {
                        "provider": provider_id,
                        "status": "error",
                        "code": "tts_provider_error",
                        "message": f"{provider_id} failed unexpectedly",
                    }
                )
                last_error = TtsError("tts_provider_error", f"{provider_id} failed unexpectedly.")
                continue
            if not raw.pcm:
                attempts.append({"provider": provider_id, "status": "error", "code": "empty_audio"})
                last_error = TtsError("tts_failed", f"{provider_id} produced no audio.")
                continue
            elapsed = int(round((time.perf_counter() - started) * 1000))
            resampled = resample_pcm16(raw.pcm, raw.sample_rate, TARGET_SAMPLE_RATE)
            attempts.append({"provider": provider_id, "status": "ok", "latency_ms": elapsed})
            return resampled, provider_id, elapsed, bool(attempts[:-1]), attempts

        if last_error is not None:
            raise last_error
        details = "; ".join(
            f"{attempt['provider']}: {attempt.get('detail') or attempt['status']}" for attempt in attempts
        )
        raise TtsError(
            "tts_unavailable",
            f"No text-to-speech provider is available for '{language}' ({details}).",
            status_code=503,
        )

    def synthesize(self, text: str, style: str = "en") -> TTSResult:
        cleaned, segments = self._prepare(text, style)
        started = time.perf_counter()
        outputs = []
        for segment in segments:
            pcm, provider_id, latency_ms, fallback, _attempts = self._synthesize_segment(
                segment.text, segment.language
            )
            outputs.append((segment, pcm, provider_id, latency_ms, fallback))
        return self._build_result(cleaned, style, started, outputs)

    async def synthesize_async(self, text: str, style: str = "en") -> TTSResult:
        cleaned, segments = self._prepare(text, style)
        started = time.perf_counter()
        outputs = []
        for segment in segments:
            pcm, provider_id, latency_ms, fallback, _attempts = (
                await self._synthesize_segment_async(segment.text, segment.language)
            )
            outputs.append((segment, pcm, provider_id, latency_ms, fallback))
        return self._build_result(cleaned, style, started, outputs)
