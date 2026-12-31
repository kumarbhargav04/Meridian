"""Settings endpoints. Only non-secret, persisted preferences are exposed here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.orm import Session

from meridian.db.audit import write_audit
from meridian.db.models import Setting
from meridian.research import build_registry

router = APIRouter(prefix="/settings", tags=["settings"])

STEALTH_MODE_KEY = "browser.stealth_compatibility_mode"
DEFAULT_ENGINE = "chromium"


class BrowserSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stealth_compatibility_mode: StrictBool


def _get_bool(session: Session, key: str, default: bool) -> bool:
    row = session.get(Setting, key)
    if row is None:
        return default
    return bool(row.value_json)


def _set_value(session: Session, key: str, value: Any) -> None:
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value_json=value))
    else:
        row.value_json = value


def _browser_settings(session: Session) -> dict[str, Any]:
    return {
        "default_engine": DEFAULT_ENGINE,
        "stealth_compatibility_mode": _get_bool(session, STEALTH_MODE_KEY, False),
    }


@router.get("")
async def read_settings(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    with request.app.state.session_factory() as session:
        browser = _browser_settings(session)
    return {
        "browser": browser,
        "ai": {
            "provider": "nvidia_nim",
            "configured": settings.nvidia_configured,
            "model": settings.nvidia_model,
            "base_url": settings.nvidia_base_url,
            "fallback_models": settings.nvidia_fallbacks,
            "timeout_seconds": settings.nvidia_timeout_seconds,
        },
        "research": {
            "adapters": build_registry().describe(),
            "github_configured": settings.github_configured,
            "x_configured": settings.x_configured,
            "http_timeout_seconds": settings.research_http_timeout_seconds,
        },
        "server": {
            "environment": settings.app_env,
            "version": settings.app_version,
        },
    }


@router.patch("/browser")
async def update_browser_settings(payload: BrowserSettingsPatch, request: Request) -> dict[str, Any]:
    app = request.app
    with app.state.session_factory() as session:
        _set_value(session, STEALTH_MODE_KEY, bool(payload.stealth_compatibility_mode))
        write_audit(
            session,
            actor="user",
            action="settings.browser.update",
            resource="browser",
            details={"stealth_compatibility_mode": bool(payload.stealth_compatibility_mode)},
        )
        session.commit()
        browser = _browser_settings(session)
    return {"browser": browser}
