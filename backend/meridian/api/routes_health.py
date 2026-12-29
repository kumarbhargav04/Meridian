"""Health / diagnostics endpoints: every reported status is checked live."""

from __future__ import annotations

import os
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text

from meridian.core.logging import get_logger
from meridian.core.redaction import redact

logger = get_logger(__name__)
router = APIRouter(tags=["health"])


def _browser_candidates() -> dict[str, list[Path]]:
    env = os.environ
    program_files = Path(env.get("ProgramFiles", r"C:\Program Files"))
    program_files_x86 = Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    local_app_data = Path(env.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    return {
        "chrome": [
            program_files / "Google/Chrome/Application/chrome.exe",
            program_files_x86 / "Google/Chrome/Application/chrome.exe",
            local_app_data / "Google/Chrome/Application/chrome.exe",
        ],
        "edge": [
            program_files_x86 / "Microsoft/Edge/Application/msedge.exe",
            program_files / "Microsoft/Edge/Application/msedge.exe",
        ],
    }


def detect_browsers() -> dict[str, dict[str, Any]]:
    """Report which locally installed browsers were found on disk."""
    detected: dict[str, dict[str, Any]] = {}
    for name, candidates in _browser_candidates().items():
        found = next((p for p in candidates if p.is_file()), None)
        detected[name] = {"found": found is not None, "path": str(found) if found else None}
    return detected


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    app = request.app
    settings = app.state.settings

    # --- database (live query) ---
    try:
        with app.state.session_factory() as session:
            session.execute(text("SELECT 1"))
        database: dict[str, Any] = {"status": "ok", "dialect": app.state.engine_db.dialect.name}
    except Exception as exc:  # noqa: BLE001 - report honestly instead of crashing
        logger.error("health_database_failed")
        database = {"status": "error", "detail": redact(str(exc))}

    # --- Rust engine (live authenticated health call) ---
    engine_status: dict[str, Any] = await app.state.engine.health()

    # --- NVIDIA NIM configuration (presence only, never the key) ---
    nvidia: dict[str, Any] = {
        "status": "configured" if settings.nvidia_configured else "not_configured",
        "model": settings.nvidia_model,
        "base_url": settings.nvidia_base_url,
        "fallback_models": settings.nvidia_fallbacks,
    }

    python_info: dict[str, Any] = {
        "status": "ok",
        "version": platform.python_version(),
        "implementation": sys.implementation.name,
        "platform": platform.platform(),
    }

    overall = "ok" if database["status"] == "ok" and engine_status["status"] == "ok" else "degraded"

    return {
        "status": overall,
        "service": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "services": {
            "python": python_info,
            "database": database,
            "engine": engine_status,
            "nvidia_nim": nvidia,
            "browsers": {"status": "detected", "installed": detect_browsers()},
        },
    }
