"""Speech-to-text providers and language-style router.

Routing defaults (Phase 7 plan):
- English: TinyASR primary, faster-whisper fallback; Moonshine Voice is the evaluated
  English streaming candidate and can be selected via settings.
- Telugu: TinyASR primary, faster-whisper fallback.
- Tenglish: faster-whisper primary (TinyASR models are single-language; Moonshine's
  English model does not support Telugu).

Cancellation: TinyASR runs as an asyncio subprocess and is killed/reaped on timeout and
cancellation. The in-process providers (faster-whisper CTranslate2, Moonshine ONNX) run in
a worker thread via `asyncio.to_thread`; cancelling the awaiting task discards the result
immediately, but the underlying native inference call cannot be interrupted mid-call. It
finishes in the worker thread and its result is ignored (the provider locks serialise calls).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from meridian.core.config import Settings
from meridian.core.logging import get_logger
from meridian.voice.audio import pcm16_to_float32_list, pcm16_to_numpy
from meridian.voice.schemas import ProviderDescriptor, STTResult, VoiceError

logger = get_logger("meridian.voice.stt")

TINYASR_MODELS: dict[str, tuple[str, str]] = {
    "en": ("en-es-it-pt", "en"),
    "te": ("ta-te-kn-ml", "te"),
}

MIN_AUDIO_BYTES = 320  # 10 ms at 16 kHz mono s16le


class STTError(VoiceError):
    def __init__(self, code: str, message: str, status_code: int = 502) -> None:
        super().__init__(code, message, status_code=status_code)


def resolve_executable(name_or_path: str, extra_dirs: tuple[Path, ...] = ()) -> Path | None:
    """Resolve a CLI command or explicit path without launching a shell."""

    candidate = Path(name_or_path)
    if candidate.is_file():
        return candidate
    found = shutil.which(name_or_path)
    if found:
        return Path(found)
    suffixes = [".exe", ".cmd", ".bat", ""] if os.name == "nt" else [""]
    for directory in extra_dirs:
        for suffix in suffixes:
            probe = directory / f"{name_or_path}{suffix}"
            if probe.is_file():
                return probe
    return None


def join_tinyasr_words(words: list[dict[str, Any]]) -> str:
    text = ""
    for word in words:
        token = str(word.get("text") or "")
        if not token:
            continue
        join = bool(word.get("join"))
        if not text:
            text = token
        elif join:
            text += token
        else:
            text += " " + token
    return " ".join(text.split())


def parse_tinyasr_stream(stdout: bytes | str) -> tuple[str, list[dict[str, Any]]]:
    """Extract committed words from `tinyasr stream` JSON-lines output."""

    raw = stdout.decode("utf-8", "replace") if isinstance(stdout, bytes) else stdout
    commits: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "commit":
            words = event.get("words")
            if isinstance(words, list) and words:
                commits.append(event)
    pieces: list[str] = []
    all_words: list[dict[str, Any]] = []
    for event in commits:
        words = [w for w in event.get("words", []) if isinstance(w, dict) and w.get("text")]
        if not words:
            continue
        pieces.append(join_tinyasr_words(words))
        all_words.extend(
            {
                "text": str(w.get("text") or ""),
                "start": float(w.get("start") or 0.0),
                "end": float(w.get("end") or 0.0),
            }
            for w in words
        )
    return " ".join(p for p in pieces if p).strip(), all_words


class STTProvider(Protocol):
    descriptor: ProviderDescriptor

    def available(self) -> tuple[bool, str]: ...

    async def transcribe(self, pcm: bytes, language: str) -> STTResult: ...


class TinyAsrProvider:
    """Telegram TinyASR via its CLI `stream` command over stdin PCM (no temp files)."""

    descriptor = ProviderDescriptor(
        id="tinyasr",
        name="Telegram TinyASR",
        kind="stt",
        languages=["en", "te"],
        licence=(
            "TinyASR engine Apache-2.0 (dkaraush/tinyasr); models Apache-2.0 "
            "(TelegramMessenger/TinyASR); Silero VAD MIT; Python CLI wrapper "
            "tinyasr-python GPL-3.0-or-later"
        ),
        processing_location="local",
        description="Single-language streaming Zipformer2 transducer (English/Telugu packs).",
    )

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._binary = resolve_executable(
            settings.voice_tinyasr_bin,
            extra_dirs=(Path.home() / ".local" / "bin",),
        )

    def available(self) -> tuple[bool, str]:
        if self._binary is None:
            return (
                False,
                "tinyasr CLI not found; install with `uv tool install --python 3.12 tinyasr` "
                "or set VOICE_TINYASR_BIN",
            )
        return True, f"binary: {self._binary} (models download on first use)"

    def _build_command(self, language: str) -> list[str]:
        if language not in TINYASR_MODELS:
            raise STTError(
                "unsupported_language",
                f"TinyASR supports English and Telugu only in this configuration (requested: {language}).",
                status_code=422,
            )
        if self._binary is None:
            raise STTError("stt_unavailable", "tinyasr CLI is not installed.", status_code=503)
        model_id, lang_code = TINYASR_MODELS[language]
        args = [str(self._binary), "stream", "--model", model_id, "--language", lang_code]
        vad = self.settings.resolved_tinyasr_vad
        if vad is not None:
            args.extend(["--vad", str(vad)])
        if self.settings.voice_tinyasr_offline:
            args.append("--offline")
        return args

    async def transcribe(self, pcm: bytes, language: str) -> STTResult:
        if len(pcm) < MIN_AUDIO_BYTES:
            raise STTError("empty_audio", "No audio was captured.", status_code=422)
        args = self._build_command(language)
        env = dict(os.environ)
        if self._binary is not None:
            env["PATH"] = str(self._binary.parent) + os.pathsep + env.get("PATH", "")
        started = time.perf_counter()
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            raise STTError("stt_unavailable", f"tinyasr could not be started: {exc}", 503) from exc
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(pcm),
                timeout=self.settings.voice_stt_timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
            raise STTError("stt_timeout", "TinyASR timed out while transcribing audio.") from exc
        except asyncio.CancelledError:
            # Interrupt/cancel in a voice session cancels the pending transcription task;
            # make sure the CLI subprocess does not outlive the cancelled request.
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                await process.wait()
            except Exception:  # noqa: BLE001 - best effort cleanup on cancellation
                pass
            raise
        latency_ms = int(round((time.perf_counter() - started) * 1000))
        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace").strip().splitlines()
            tail = detail[-1][:300] if detail else f"exit code {process.returncode}"
            # Keep CLI stderr (which may include local paths) in server logs only.
            logger.warning(
                "tinyasr_cli_failed",
                extra={"returncode": process.returncode, "stderr_tail": tail},
            )
            raise STTError(
                "tinyasr_failed",
                "TinyASR could not transcribe the audio. See server logs for details.",
            )
        text, words = parse_tinyasr_stream(stdout)
        return STTResult(
            text=text,
            language=language,
            provider="tinyasr",
            processing_location="local",
            latency_ms=latency_ms,
            words=words,
        )


def _detect_cuda_available() -> bool:
    """Return True if a CUDA device is available to CTranslate2 or PyTorch."""
    try:
        import ctranslate2

        if int(ctranslate2.get_cuda_device_count()) > 0:
            return True
    except Exception:  # noqa: BLE001 - treat missing/broken CUDA runtime as unavailable
        pass
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:  # noqa: BLE001
        return False


def resolve_whisper_runtime(device: str, compute_type: str) -> tuple[str, str]:
    """Resolve `auto` device and compute_type for faster-whisper."""
    dev = (device or "auto").strip().lower()
    if dev == "auto":
        dev = "cuda" if _detect_cuda_available() else "cpu"
    ct = (compute_type or "auto").strip().lower()
    if ct == "auto":
        ct = "float16" if dev == "cuda" else "int8"
    return dev, ct


class FasterWhisperProvider:
    """faster-whisper (CTranslate2) for Telugu/Tenglish fallback and English fallback."""

    descriptor = ProviderDescriptor(
        id="faster_whisper",
        name="faster-whisper",
        kind="stt",
        languages=["en", "te", "tenglish"],
        licence="faster-whisper MIT; Whisper model weights MIT (Systran faster-whisper conversion)",
        processing_location="local",
        description="Multilingual Whisper transcription on CPU; Tenglish uses Telugu decoding.",
    )

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._model: Any = None
        self._resolved_device: str | None = None
        self._resolved_compute_type: str | None = None
        self._lock = threading.Lock()

    def _runtime_target(self) -> tuple[str, str]:
        if self._resolved_device and self._resolved_compute_type:
            return self._resolved_device, self._resolved_compute_type
        return resolve_whisper_runtime(
            self.settings.voice_whisper_device,
            self.settings.voice_whisper_compute_type,
        )

    def available(self) -> tuple[bool, str]:
        if importlib.util.find_spec("faster_whisper") is None:
            return False, "faster_whisper is not installed (install with `pip install -e .[voice]`)"
        device, compute_type = self._runtime_target()
        mode = (
            f"auto -> {device}/{compute_type}"
            if self.settings.voice_whisper_device.strip().lower() == "auto"
            or self.settings.voice_whisper_compute_type.strip().lower() == "auto"
            else f"{device}/{compute_type}"
        )
        return (
            True,
            f"model={self.settings.voice_whisper_model} ({mode}; downloads on first use)",
        )

    def _build_model(self, device: str, compute_type: str) -> Any:
        from faster_whisper import WhisperModel

        download_root = self.settings.resolved_whisper_download_root
        download_root.mkdir(parents=True, exist_ok=True)
        return WhisperModel(
            self.settings.voice_whisper_model,
            device=device,
            compute_type=compute_type,
            cpu_threads=self.settings.voice_whisper_cpu_threads,
            download_root=str(download_root),
        )

    def _cpu_fallback_compute_type(self) -> str:
        configured = (self.settings.voice_whisper_compute_type or "auto").strip().lower()
        return "int8" if configured == "auto" else self.settings.voice_whisper_compute_type

    def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is not None:
                return self._model
            try:
                import faster_whisper  # noqa: F401 - availability check before loading
            except Exception as exc:  # noqa: BLE001
                raise STTError("stt_unavailable", f"faster_whisper could not be imported: {exc}", 503) from exc
            configured_device = (self.settings.voice_whisper_device or "auto").strip().lower()
            device, compute_type = resolve_whisper_runtime(
                self.settings.voice_whisper_device,
                self.settings.voice_whisper_compute_type,
            )
            try:
                self._model = self._build_model(device, compute_type)
                self._resolved_device = device
                self._resolved_compute_type = compute_type
            except Exception as exc:  # noqa: BLE001
                if configured_device == "auto" and device == "cuda":
                    logger.warning(
                        "faster_whisper_cuda_fallback_to_cpu",
                        extra={"error": str(exc)[:300]},
                    )
                    fallback_compute = self._cpu_fallback_compute_type()
                    try:
                        self._model = self._build_model("cpu", fallback_compute)
                        self._resolved_device = "cpu"
                        self._resolved_compute_type = fallback_compute
                        return self._model
                    except Exception as cpu_exc:  # noqa: BLE001
                        logger.warning(
                            "faster_whisper_load_failed",
                            extra={"error": str(cpu_exc)[:300]},
                        )
                        raise STTError(
                            "model_load_failed",
                            "faster-whisper model could not be loaded. See server logs for details.",
                        ) from cpu_exc
                logger.warning("faster_whisper_load_failed", extra={"error": str(exc)[:300]})
                raise STTError(
                    "model_load_failed",
                    "faster-whisper model could not be loaded. See server logs for details.",
                ) from exc
            return self._model

    def _transcribe_sync(self, pcm: bytes, language: str) -> STTResult:
        started = time.perf_counter()
        model = self._get_model()
        samples = pcm16_to_numpy(pcm)
        whisper_language = {"en": "en", "te": "te", "tenglish": "te"}.get(language, "te")

        def _run(active_model: Any) -> list[Any]:
            segments, _info = active_model.transcribe(
                samples,
                language=whisper_language,
                beam_size=self.settings.voice_whisper_beam_size,
                temperature=0.0,
                without_timestamps=True,
                vad_filter=False,
                condition_on_previous_text=False,
            )
            return list(segments)

        configured_device = (self.settings.voice_whisper_device or "auto").strip().lower()
        with self._lock:
            try:
                segment_list = _run(model)
            except Exception as exc:  # noqa: BLE001
                # CTranslate2 can report a CUDA device while the CUDA runtime libraries
                # (e.g. cublas64_12.dll on Windows) are missing; the model may load but
                # fail at first inference. With device=auto, retry once on CPU int8.
                if configured_device == "auto" and self._resolved_device == "cuda":
                    logger.warning(
                        "faster_whisper_cuda_transcribe_fallback_to_cpu",
                        extra={"error": str(exc)[:300]},
                    )
                    fallback_compute = self._cpu_fallback_compute_type()
                    try:
                        self._model = self._build_model("cpu", fallback_compute)
                    except Exception as load_exc:  # noqa: BLE001
                        logger.warning(
                            "faster_whisper_load_failed",
                            extra={"error": str(load_exc)[:300]},
                        )
                        raise STTError(
                            "model_load_failed",
                            "faster-whisper model could not be loaded. See server logs for details.",
                        ) from load_exc
                    self._resolved_device = "cpu"
                    self._resolved_compute_type = fallback_compute
                    try:
                        segment_list = _run(self._model)
                    except Exception as cpu_exc:  # noqa: BLE001
                        logger.warning("faster_whisper_failed", extra={"error": str(cpu_exc)[:300]})
                        raise STTError(
                            "stt_failed",
                            "faster-whisper could not transcribe the audio. See server logs for details.",
                        ) from cpu_exc
                else:
                    logger.warning("faster_whisper_failed", extra={"error": str(exc)[:300]})
                    raise STTError(
                        "stt_failed",
                        "faster-whisper could not transcribe the audio. See server logs for details.",
                    ) from exc
        text = "".join((seg.text or "") for seg in segment_list).strip()
        confidence: float | None = None
        no_speech_prob: float | None = None
        if segment_list:
            try:
                avg_logprob = sum(float(s.avg_logprob) for s in segment_list) / len(segment_list)
                confidence = max(0.0, min(1.0, math.exp(avg_logprob)))
                no_speech_prob = max(0.0, min(1.0, max(float(s.no_speech_prob) for s in segment_list)))
            except (AttributeError, TypeError, ValueError):
                confidence = None
                no_speech_prob = None
        latency_ms = int(round((time.perf_counter() - started) * 1000))
        return STTResult(
            text=text,
            language=language,
            provider="faster_whisper",
            processing_location="local",
            latency_ms=latency_ms,
            confidence=round(confidence, 3) if confidence is not None else None,
            no_speech_prob=round(no_speech_prob, 3) if no_speech_prob is not None else None,
        )

    async def transcribe(self, pcm: bytes, language: str) -> STTResult:
        if language not in ("en", "te", "tenglish"):
            raise STTError("unsupported_language", f"Unsupported language style: {language}", 422)
        if len(pcm) < MIN_AUDIO_BYTES:
            raise STTError("empty_audio", "No audio was captured.", status_code=422)
        return await asyncio.to_thread(self._transcribe_sync, pcm, language)


class MoonshineSttProvider:
    """Moonshine Voice streaming model for English (evaluated candidate)."""

    descriptor = ProviderDescriptor(
        id="moonshine",
        name="Moonshine Voice",
        kind="stt",
        languages=["en"],
        licence="Moonshine Voice code MIT; English streaming models MIT",
        processing_location="local",
        description="English streaming model (Tiny Streaming) via on-device runtime; not Telugu.",
    )

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._transcriber: Any = None
        self._lock = threading.Lock()

    def available(self) -> tuple[bool, str]:
        if importlib.util.find_spec("moonshine_voice") is None:
            return False, "moonshine_voice is not installed (install with `pip install -e .[voice]`)"
        return (
            True,
            f"model arch={self.settings.voice_moonshine_model_arch} English only (downloads on first use)",
        )

    def _get_transcriber(self) -> Any:
        if self._transcriber is not None:
            return self._transcriber
        with self._lock:
            if self._transcriber is not None:
                return self._transcriber
            try:
                from moonshine_voice import ModelArch, Transcriber, get_model_for_language
            except Exception as exc:  # noqa: BLE001
                raise STTError("stt_unavailable", f"moonshine_voice could not be imported: {exc}", 503) from exc
            arch_name = self.settings.voice_moonshine_model_arch.upper()
            try:
                arch = ModelArch[arch_name]
            except KeyError as exc:
                raise STTError("invalid_config", f"Unknown Moonshine model arch: {arch_name}") from exc
            cache_root = self.settings.resolved_moonshine_cache
            cache_root.mkdir(parents=True, exist_ok=True)
            try:
                model_path, model_arch = get_model_for_language("en", arch, cache_root=cache_root)
                self._transcriber = Transcriber(model_path=model_path, model_arch=model_arch)
            except Exception as exc:  # noqa: BLE001
                logger.warning("moonshine_load_failed", extra={"error": str(exc)[:300]})
                raise STTError(
                    "model_load_failed",
                    "Moonshine model could not be loaded. See server logs for details.",
                ) from exc
            return self._transcriber

    def _transcribe_sync(self, pcm: bytes, language: str) -> STTResult:
        if language != "en":
            raise STTError(
                "unsupported_language",
                "Moonshine Voice streaming models support English only in this configuration; "
                "use TinyASR or faster-whisper for Telugu/Tenglish.",
                status_code=422,
            )
        started = time.perf_counter()
        transcriber = self._get_transcriber()
        samples = pcm16_to_float32_list(pcm)
        try:
            with self._lock:
                transcript = transcriber.transcribe_without_streaming(samples, sample_rate=16000)
        except Exception as exc:  # noqa: BLE001
            logger.warning("moonshine_transcribe_failed", extra={"error": str(exc)[:300]})
            raise STTError(
                "stt_failed",
                "Moonshine could not transcribe the audio. See server logs for details.",
            ) from exc
        lines = getattr(transcript, "lines", []) or []
        text = " ".join(str(getattr(line, "text", "") or "").strip() for line in lines).strip()
        latency_ms = int(round((time.perf_counter() - started) * 1000))
        return STTResult(
            text=" ".join(text.split()),
            language="en",
            provider="moonshine",
            processing_location="local",
            latency_ms=latency_ms,
        )

    async def transcribe(self, pcm: bytes, language: str) -> STTResult:
        if len(pcm) < MIN_AUDIO_BYTES:
            raise STTError("empty_audio", "No audio was captured.", status_code=422)
        return await asyncio.to_thread(self._transcribe_sync, pcm, language)


class SttRouter:
    """Ordered provider attempts per input language style with honest fallback traces."""

    def __init__(
        self,
        providers: dict[str, STTProvider],
        routes: dict[str, list[str]],
        settings: Settings,
    ) -> None:
        self.providers = providers
        self.routes = routes
        self.settings = settings

    def route_ids(self, language: str) -> list[str]:
        return list(self.routes.get(language, []))

    async def transcribe(self, pcm: bytes, language: str) -> STTResult:
        if language not in ("en", "te", "tenglish"):
            raise STTError("unsupported_language", f"Unsupported language style: {language}", 422)
        if not pcm:
            raise STTError("empty_audio", "No audio was captured.", status_code=422)
        route = self.route_ids(language)
        if not route:
            raise STTError(
                "stt_unavailable",
                f"No speech-to-text provider is configured for '{language}'.",
                status_code=503,
            )
        attempts: list[dict[str, Any]] = []
        last_error: STTError | None = None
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
                result = await provider.transcribe(pcm, language)
            except STTError as exc:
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
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - never leak provider internals
                logger.exception("voice_stt_provider_error", extra={"provider": provider_id})
                attempts.append(
                    {
                        "provider": provider_id,
                        "status": "error",
                        "code": "stt_provider_error",
                        "message": f"{provider_id} failed unexpectedly",
                    }
                )
                last_error = STTError("stt_provider_error", f"{provider_id} failed unexpectedly.")
                continue
            result.fallback_used = bool(attempts)
            result.attempts = attempts + [
                {
                    "provider": provider_id,
                    "status": "ok",
                    "latency_ms": int(round((time.perf_counter() - started) * 1000)),
                }
            ]
            return result

        if last_error is not None:
            raise last_error
        details = "; ".join(
            f"{attempt['provider']}: {attempt.get('detail') or attempt['status']}" for attempt in attempts
        )
        raise STTError(
            "stt_unavailable",
            f"No speech-to-text provider is available for '{language}' ({details}).",
            status_code=503,
        )
