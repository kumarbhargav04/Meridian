"""Voice service: builds providers from settings and exposes status/synthesis/sessions."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from meridian.core.config import Settings
from meridian.tasks.runner import TaskRunner
from meridian.voice.commands import VoiceCommandExecutor
from meridian.voice.schemas import ProviderDescriptor, VoiceError
from meridian.voice.stt import (
    FasterWhisperProvider,
    MoonshineSttProvider,
    STTProvider,
    SttRouter,
    TinyAsrProvider,
)
from meridian.voice.text import INPUT_STYLES
from meridian.voice.tts import (
    MAX_TTS_CHARS,
    MoonshineTtsProvider,
    PiperVoiceProvider,
    TTSProvider,
    TtsService,
)
from meridian.voice.vad import SileroVad, silero_availability

# Canonical provider ids used in routes/settings.
TTS_ALIASES = {"moonshine": "moonshine_tts"}
SUPPORTED_MODES = ("ptt", "live")
MAX_TTS_REQUEST_CHARS = MAX_TTS_CHARS


def _route(primary: str, fallback: str) -> list[str]:
    ids: list[str] = []
    for raw in (primary, fallback):
        for part in str(raw or "").split(","):
            cleaned = part.strip()
            if not cleaned:
                continue
            cleaned = TTS_ALIASES.get(cleaned, cleaned)
            if cleaned not in ids:
                ids.append(cleaned)
    return ids


def _descriptor_dict(
    descriptor: ProviderDescriptor, available: bool, detail: str
) -> dict[str, Any]:
    return {
        "id": descriptor.id,
        "name": descriptor.name,
        "kind": descriptor.kind,
        "languages": list(descriptor.languages),
        "licence": descriptor.licence,
        "processing_location": descriptor.processing_location,
        "description": descriptor.description,
        "available": available,
        "detail": detail,
    }


class VoiceService:
    def __init__(
        self,
        settings: Settings,
        runner: TaskRunner | None,
        session_factory: Any,
        *,
        stt_providers: dict[str, STTProvider] | None = None,
        tts_providers: dict[str, TTSProvider] | None = None,
        vad_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.settings = settings
        self.runner = runner
        self.session_factory = session_factory
        if stt_providers is None:
            stt_providers = {
                "tinyasr": TinyAsrProvider(settings),
                "faster_whisper": FasterWhisperProvider(settings),
                "moonshine": MoonshineSttProvider(settings),
            }
        if tts_providers is None:
            tts_providers = {
                "moonshine_tts": MoonshineTtsProvider(settings),
                "piper_en": PiperVoiceProvider(
                    provider_id="piper_en",
                    language="en",
                    model_path=settings.resolved_piper_en_model,
                    voice_label="en_US-amy-medium",
                ),
                "piper_te": PiperVoiceProvider(
                    provider_id="piper_te",
                    language="te",
                    model_path=settings.resolved_piper_te_model,
                    voice_label="te_IN-venkatesh-medium",
                ),
            }
        self.stt_providers = stt_providers
        self.tts_providers = tts_providers
        self.stt_routes: dict[str, list[str]] = {
            "en": _route(settings.voice_stt_en_primary, settings.voice_stt_en_fallback),
            "te": _route(settings.voice_stt_te_primary, settings.voice_stt_te_fallback),
            "tenglish": _route(
                settings.voice_stt_tenglish_primary, settings.voice_stt_tenglish_fallback
            ),
        }
        self.tts_routes: dict[str, list[str]] = {
            "en": _route(settings.voice_tts_en_primary, settings.voice_tts_en_fallback),
            "te": _route(settings.voice_tts_te_primary, settings.voice_tts_te_fallback),
        }
        self.stt = SttRouter(self.stt_providers, self.stt_routes, settings)
        self.tts = TtsService(self.tts_providers, self.tts_routes, settings)
        self.vad_factory: Callable[[], Any] = vad_factory or SileroVad
        self.commands: VoiceCommandExecutor | None = (
            VoiceCommandExecutor(runner, session_factory)
            if runner is not None and session_factory is not None
            else None
        )

    # ------------------------------------------------------------------ disclosure
    def _provider_locations(self) -> list[str]:
        locations: list[str] = []
        for provider in list(self.stt_providers.values()) + list(self.tts_providers.values()):
            locations.append(provider.descriptor.processing_location)
        return locations

    def remote_processing_possible(self) -> bool:
        return any(location != "local" for location in self._provider_locations())

    def active_remote_processing(self, language: str | None = None) -> bool:
        """True when any provider on the active routes processes audio remotely."""

        stt_styles = [language] if language in INPUT_STYLES else list(INPUT_STYLES)
        for style in stt_styles:
            for pid in self.stt_routes.get(style, []):
                provider = self.stt_providers.get(pid)
                if provider is not None and provider.descriptor.processing_location != "local":
                    return True
        if language == "tenglish":
            tts_languages = ["en", "te"]
        elif language in ("en", "te"):
            tts_languages = [language]
        else:
            tts_languages = ["en", "te"]
        for lang in tts_languages:
            for pid in self.tts_routes.get(lang, []):
                provider = self.tts_providers.get(pid)
                if provider is not None and provider.descriptor.processing_location != "local":
                    return True
        return False

    def disclosure_text(self, language: str | None = None) -> str:
        if self.active_remote_processing(language):
            return (
                "Remote processing is configured for at least one active voice provider: "
                "audio or text leaves this machine for that provider. "
                "Raw microphone audio is still never written to disk by Meridian."
            )
        return (
            "Voice is processed locally on this machine. Raw microphone audio is held in memory "
            "only for the active utterance and is never written to disk. "
            "Only the resulting transcript and task text are saved."
        )

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        vad_ok, vad_detail = silero_availability()
        enabled = bool(self.settings.voice_enabled)
        stt_entries = []
        for pid, provider in self.stt_providers.items():
            ok, detail = provider.available()
            stt_entries.append(
                {
                    **_descriptor_dict(provider.descriptor, ok, detail),
                    "route": [
                        style for style, ids in self.stt_routes.items() if pid in ids
                    ],
                }
            )
        tts_entries = []
        for pid, provider in self.tts_providers.items():
            ok, detail = provider.available()
            tts_entries.append(
                {
                    **_descriptor_dict(provider.descriptor, ok, detail),
                    "route": [
                        style for style, ids in self.tts_routes.items() if pid in ids
                    ],
                }
            )
        active_remote = self.active_remote_processing()
        return {
            "enabled": enabled,
            "available": enabled,
            "processing_location": "remote" if active_remote else "local",
            "remote_processing": active_remote,
            "remote_processing_possible": self.remote_processing_possible(),
            "raw_audio_stored": False,
            "disclosure": self.disclosure_text(),
            "disclosure_by_language": {
                style: self.disclosure_text(style) for style in INPUT_STYLES
            },
            "modes": list(SUPPORTED_MODES),
            "languages": list(INPUT_STYLES),
            "stt": {
                "routes": {k: list(v) for k, v in self.stt_routes.items()},
                "providers": stt_entries,
            },
            "tts": {
                "routes": {k: list(v) for k, v in self.tts_routes.items()},
                "providers": tts_entries,
            },
            "vad": {
                "id": "silero",
                "name": "Silero VAD",
                "licence": "MIT",
                "available": vad_ok,
                "detail": vad_detail,
                "frame_ms": 32,
                "threshold": self.settings.voice_vad_threshold,
                "min_silence_ms": self.settings.voice_vad_min_silence_ms,
            },
            "limits": {
                "max_tts_chars": MAX_TTS_CHARS,
                "max_utterance_seconds": self.settings.voice_max_utterance_seconds,
                "interim_interval_ms": self.settings.voice_interim_interval_ms,
                "min_confidence": self.settings.voice_min_confidence,
            },
            "evaluation": {
                "report": "docs/VOICE_EVALUATION.md",
                "results_file": "docs/voice_eval_results.json",
                "note": "WER/CER and latency measured locally; unsupported languages are documented.",
            },
        }

    def session_info(self, mode: str, language: str) -> dict[str, Any]:
        return {
            "mode": mode,
            "language": language,
            "stt_route": self.stt.route_ids(language),
            "tts_route": (
                ["en", "te"] if language == "tenglish" else [language]
            ),
            "remote_processing": self.active_remote_processing(language),
            "disclosure": self.disclosure_text(language),
            "raw_audio_stored": False,
            "limits": {
                "max_utterance_seconds": self.settings.voice_max_utterance_seconds,
                "interim_interval_ms": self.settings.voice_interim_interval_ms,
            },
        }

    # ------------------------------------------------------------------ synthesis
    def _synthesis_checks(self) -> None:
        if not self.settings.voice_enabled:
            raise VoiceError("voice_disabled", "Voice is disabled in settings.", 503)
        if not self.settings.voice_tts_enabled:
            raise VoiceError("tts_disabled", "Text-to-speech is disabled in settings.", 503)

    def _synthesis_payload(self, result: Any) -> dict[str, Any]:
        from meridian.voice.audio import base64_pcm, pcm_duration_ms

        return {
            "text": result.text,
            "language": result.language,
            "provider": result.provider,
            "sample_rate": result.sample_rate,
            "audio_format": "pcm_s16le",
            "pcm_base64": base64_pcm(result.pcm),
            "duration_ms": pcm_duration_ms(result.pcm, result.sample_rate),
            "latency_ms": result.latency_ms,
            "processing_location": result.processing_location,
            "fallback_used": result.fallback_used,
            "segments": result.segment_dicts(),
        }

    def synthesize(self, text: str, style: str = "en") -> dict[str, Any]:
        self._synthesis_checks()
        result = self.tts.synthesize(text, style)
        return self._synthesis_payload(result)

    async def synthesize_async(self, text: str, style: str = "en") -> dict[str, Any]:
        self._synthesis_checks()
        result = await self.tts.synthesize_async(text, style)
        return self._synthesis_payload(result)


def style_is_tenglish(language: str | None) -> bool:
    return language == "tenglish"


def build_voice_service(
    settings: Settings,
    runner: TaskRunner | None,
    session_factory: Any,
    *,
    stt_providers: dict[str, STTProvider] | None = None,
    tts_providers: dict[str, TTSProvider] | None = None,
    vad_factory: Callable[[], Any] | None = None,
) -> VoiceService:
    return VoiceService(
        settings,
        runner,
        session_factory,
        stt_providers=stt_providers,
        tts_providers=tts_providers,
        vad_factory=vad_factory,
    )
