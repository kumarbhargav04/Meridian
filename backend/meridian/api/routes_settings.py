"""Settings endpoints. Only non-secret, persisted preferences are exposed here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from meridian.core.config import Settings
from meridian.db.audit import write_audit
from meridian.db.models import Setting
from meridian.research import build_registry

router = APIRouter(prefix="/settings", tags=["settings"])

STEALTH_MODE_KEY = "browser.stealth_compatibility_mode"
VERIFICATION_MAX_AGE_KEY = "verification.max_age_days"
VERIFICATION_MIN_CONFIDENCE_KEY = "verification.min_confidence"
DEFAULT_ENGINE = "chromium"


class BrowserSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stealth_compatibility_mode: StrictBool


class VerificationSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_age_days: int = Field(ge=1, le=3650)
    min_confidence: float = Field(ge=0.0, le=1.0)


def _get_bool(session: Session, key: str, default: bool) -> bool:
    row = session.get(Setting, key)
    if row is None:
        return default
    return bool(row.value_json)


def _get_int(session: Session, key: str, default: int, *, low: int, high: int) -> int:
    row = session.get(Setting, key)
    if row is None or isinstance(row.value_json, bool):
        return default
    try:
        value = int(row.value_json)
    except (TypeError, ValueError):
        return default
    return value if low <= value <= high else default


def _get_float(session: Session, key: str, default: float, *, low: float, high: float) -> float:
    row = session.get(Setting, key)
    if row is None or isinstance(row.value_json, bool):
        return default
    try:
        value = float(row.value_json)
    except (TypeError, ValueError):
        return default
    return value if low <= value <= high else default


def effective_verification_settings(session: Session, settings: Settings) -> dict[str, Any]:
    return {
        "max_age_days": _get_int(
            session,
            VERIFICATION_MAX_AGE_KEY,
            settings.verification_max_age_days,
            low=1,
            high=3650,
        ),
        "min_confidence": _get_float(
            session,
            VERIFICATION_MIN_CONFIDENCE_KEY,
            settings.verification_min_confidence,
            low=0.0,
            high=1.0,
        ),
    }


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
        verification = effective_verification_settings(session, settings)
    return {
        "browser": browser,
        "ai": {
            "provider": "nvidia_nim",
            "configured": settings.nvidia_configured,
            "model": settings.nvidia_model,
            "decision_model": settings.nvidia_decision_model or None,
            "decision_endpoint": settings.nvidia_decision_endpoint,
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
        "verification": verification,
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


@router.patch("/verification")
async def update_verification_settings(
    payload: VerificationSettingsPatch, request: Request
) -> dict[str, Any]:
    app = request.app
    with app.state.session_factory() as session:
        _set_value(session, VERIFICATION_MAX_AGE_KEY, int(payload.max_age_days))
        _set_value(session, VERIFICATION_MIN_CONFIDENCE_KEY, float(payload.min_confidence))
        write_audit(
            session,
            actor="user",
            action="settings.verification.update",
            resource="verification",
            details={
                "max_age_days": int(payload.max_age_days),
                "min_confidence": float(payload.min_confidence),
            },
        )
        session.commit()
        verification = effective_verification_settings(session, app.state.settings)
    return {"verification": verification}
