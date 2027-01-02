"""Application configuration loaded from environment variables and `.env`.

Secrets are read from the environment (or a git-ignored `.env` file) only. They are
never persisted in the database and never returned by any API endpoint.
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/meridian/core/config.py -> parents[3] == repository root
REPO_ROOT = Path(__file__).resolve().parents[3]


def _default_engine_bin() -> Path:
    name = "meridian-engine.exe" if sys.platform == "win32" else "meridian-engine"
    return REPO_ROOT / "engine" / "target" / "debug" / name


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ---
    app_name: str = "Meridian"
    app_version: str = "0.1.0"
    app_env: str = "development"
    log_level: str = "INFO"

    # --- HTTP server ---
    backend_host: str = "127.0.0.1"
    backend_port: int = Field(default=8000, ge=1, le=65535)
    frontend_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- Storage ---
    data_dir: Path = REPO_ROOT / "data"
    database_url: str | None = None

    # --- Rust engine ---
    engine_host: str = "127.0.0.1"
    engine_port: int = Field(default=0, ge=0, le=65535)
    engine_bin: Path | None = None
    engine_autostart: bool = True
    engine_start_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    # Test-fixtures only: allow the engine to open loopback/private addresses.
    # Cloud metadata endpoints stay blocked. Keep false in normal use (SSRF policy).
    engine_allow_private_hosts: bool = False

    # --- NVIDIA NIM ---
    nvidia_api_key: SecretStr | None = None
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_model: str = "nvidia/nemotron-3-ultra-550b-a55b"
    # Dedicated non-chat structured decision model (e.g. /v1/systemone for Nemotron Decision,
    # /v1/decisions for Perplexity Decider). Called via NimClient.decide(), never chat completions.
    nvidia_decision_model: str = "nvidia/nemotron-3.5-decision-8b"
    nvidia_decision_endpoint: str = "/systemone"
    nvidia_model_fallbacks: str = ""
    nvidia_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    nvidia_max_attempts: int = Field(default=3, ge=1, le=6)
    nvidia_backoff_base_seconds: float = Field(default=0.5, ge=0.0, le=10.0)
    # Client-side sliding-window throttle; 30 keeps headroom below 32-40 RPM limits. 0 disables.
    nvidia_requests_per_minute: int = Field(default=30, ge=0, le=600)

    # --- Multi-website research (Phase 5) ---
    # Optional access tokens for documented platform APIs. Read from the environment only,
    # never persisted or returned by any API endpoint. Without them the adapters still work
    # within public unauthenticated limits or honestly report `Source Unavailable`.
    github_token: SecretStr | None = None
    x_bearer_token: SecretStr | None = None
    research_http_timeout_seconds: float = Field(default=20.0, gt=0, le=120)

    # --- Desktop automation & exports (Phase 8) ---
    # Enabled by default; usable only on Windows when pywinauto/UIA is available. Set
    # DESKTOP_ENABLED=false to turn the endpoints off (they then return 503 desktop_disabled).
    # Every desktop action request is dry-run validated and requires explicit human approval.
    desktop_enabled: bool = True
    desktop_max_windows: int = Field(default=100, ge=1, le=500)
    desktop_max_elements: int = Field(default=250, ge=1, le=1000)
    # Optional override for export storage; defaults to <data_dir>/exports (gitignored).
    export_dir: Path | None = None

    # --- Task orchestration ---
    task_max_concurrent: int = Field(default=2, ge=1, le=8)
    task_max_sites: int = Field(default=3, ge=1, le=6)
    task_max_recovery_attempts: int = Field(default=1, ge=0, le=3)
    task_page_text_limit: int = Field(default=8000, ge=1000, le=30000)
    task_node_timeout_seconds: float = Field(default=120.0, gt=0, le=600)

    # --- Extraction & verification (Phase 6) ---
    # A claim whose source retrieval is older than this window can at best be
    # Partially Verified; low LLM confidence can only downgrade, never upgrade.
    verification_max_age_days: int = Field(default=30, ge=1, le=3650)
    verification_min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)

    # --- Voice assistant (Phase 7) ---
    # All configured providers run locally. Raw microphone audio is held in memory only;
    # there is intentionally no setting to persist raw audio.
    voice_enabled: bool = True
    voice_model_dir: Path | None = None
    # Speech-to-text routing: ordered provider ids per input language style.
    # Eval (docs/VOICE_EVALUATION.md): faster-whisper wins EN (10.20% WER, 2.5s);
    # TinyASR wins TE (18.57% WER, 4.72% CER); faster-whisper handles Tenglish.
    voice_stt_en_primary: str = "faster_whisper"
    voice_stt_en_fallback: str = "tinyasr"
    voice_stt_te_primary: str = "tinyasr"
    voice_stt_te_fallback: str = "faster_whisper"
    voice_stt_tenglish_primary: str = "faster_whisper"
    voice_stt_tenglish_fallback: str = ""
    voice_tinyasr_bin: str = "tinyasr"
    voice_tinyasr_vad_path: Path | None = None
    voice_tinyasr_offline: bool = False
    voice_stt_timeout_seconds: float = Field(default=45.0, gt=0, le=300)
    voice_whisper_model: str = "base"
    # "auto" selects CUDA when available and falls back to CPU.
    voice_whisper_device: str = "auto"
    # "auto" selects float16 on CUDA and int8 on CPU.
    voice_whisper_compute_type: str = "auto"
    voice_whisper_beam_size: int = Field(default=1, ge=1, le=10)
    voice_whisper_cpu_threads: int = Field(default=0, ge=0, le=64)
    voice_whisper_download_root: Path | None = None
    voice_moonshine_model_arch: str = "tiny_streaming"
    # Text-to-speech routing.
    voice_tts_enabled: bool = True
    voice_tts_en_primary: str = "moonshine"
    voice_tts_en_fallback: str = "piper_en"
    voice_tts_te_primary: str = "piper_te"
    voice_tts_te_fallback: str = ""
    voice_piper_en_model: Path | None = None
    voice_piper_te_model: Path | None = None
    voice_moonshine_tts_language: str = "en-us"
    voice_moonshine_tts_voice: str | None = None
    voice_moonshine_tts_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    # Silero VAD segmentation.
    voice_vad_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    voice_vad_neg_threshold: float = Field(default=0.35, ge=0.0, le=1.0)
    voice_vad_min_speech_ms: int = Field(default=160, ge=32, le=5000)
    voice_vad_min_silence_ms: int = Field(default=600, ge=100, le=5000)
    voice_vad_speech_pad_ms: int = Field(default=200, ge=0, le=1000)
    # Unclear speech safety threshold (applies when the provider reports confidence).
    voice_min_confidence: float = Field(default=0.35, ge=0.0, le=1.0)
    # Input limits and live partial transcript cadence.
    voice_max_utterance_seconds: float = Field(default=30.0, gt=0, le=120)
    voice_interim_interval_ms: int = Field(default=1200, ge=200, le=10000)

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.frontend_origins.split(",") if o.strip()]

    @property
    def db_path(self) -> Path:
        return self.data_dir / "meridian.db"

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{self.db_path.as_posix()}"

    @property
    def resolved_engine_bin(self) -> Path:
        return self.engine_bin if self.engine_bin is not None else _default_engine_bin()

    @property
    def nvidia_configured(self) -> bool:
        return bool(self.nvidia_api_key and self.nvidia_api_key.get_secret_value().strip())

    @property
    def nvidia_fallbacks(self) -> list[str]:
        return [m.strip() for m in self.nvidia_model_fallbacks.split(",") if m.strip()]

    @property
    def github_configured(self) -> bool:
        return bool(self.github_token and self.github_token.get_secret_value().strip())

    @property
    def x_configured(self) -> bool:
        return bool(self.x_bearer_token and self.x_bearer_token.get_secret_value().strip())

    @property
    def resolved_export_dir(self) -> Path:
        return self.export_dir if self.export_dir is not None else self.data_dir / "exports"

    @property
    def resolved_voice_model_dir(self) -> Path:
        return self.voice_model_dir if self.voice_model_dir is not None else self.data_dir / "voice-models"

    @property
    def resolved_piper_en_model(self) -> Path:
        if self.voice_piper_en_model is not None:
            return self.voice_piper_en_model
        return self.resolved_voice_model_dir / "piper" / "en_US-amy-medium.onnx"

    @property
    def resolved_piper_te_model(self) -> Path:
        if self.voice_piper_te_model is not None:
            return self.voice_piper_te_model
        return self.resolved_voice_model_dir / "piper" / "te_IN-venkatesh-medium.onnx"

    @property
    def resolved_whisper_download_root(self) -> Path:
        if self.voice_whisper_download_root is not None:
            return self.voice_whisper_download_root
        return self.resolved_voice_model_dir / "whisper"

    @property
    def resolved_moonshine_cache(self) -> Path:
        return self.resolved_voice_model_dir / "moonshine"

    @property
    def resolved_tinyasr_vad(self) -> Path | None:
        if self.voice_tinyasr_vad_path is not None:
            return self.voice_tinyasr_vad_path
        candidate = self.resolved_voice_model_dir / "tinyasr" / "silero_vad.onnx.gz"
        return candidate if candidate.is_file() else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
