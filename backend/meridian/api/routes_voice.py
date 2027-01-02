"""Voice API: status, local synthesis and the voice WebSocket session endpoint."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from meridian.core.logging import get_logger, log_extra
from meridian.voice.schemas import VoiceError
from meridian.voice.service import MAX_TTS_REQUEST_CHARS, VoiceService
from meridian.voice.session import VoiceSession

logger = get_logger("meridian.voice.routes")
router = APIRouter(tags=["voice"])


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


def _service(request: Request) -> VoiceService | None:
    return getattr(request.app.state, "voice", None)


class SynthesizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_TTS_REQUEST_CHARS)
    language: Literal["en", "te", "tenglish"] = "en"

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("text must not be blank")
        return cleaned


@router.get("/voice/status")
async def voice_status(request: Request) -> Any:
    service = _service(request)
    if service is None:
        return _error(503, "voice_unavailable", "Voice service is not initialized.")
    return service.status()


@router.post("/voice/synthesize")
async def voice_synthesize(payload: SynthesizeRequest, request: Request) -> Any:
    service = _service(request)
    if service is None:
        return _error(503, "voice_unavailable", "Voice service is not initialized.")
    if not service.settings.voice_enabled:
        return _error(503, "voice_disabled", "Voice is disabled in settings.")
    try:
        result = await service.synthesize_async(payload.text, payload.language)
    except VoiceError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    except Exception:  # noqa: BLE001 - never leak provider internals
        logger.exception("voice_synthesize_failed")
        return _error(500, "tts_failed", "Text-to-speech failed unexpectedly.")
    return result


def _origin_allowed(origin: str, settings: Any, host: str | None) -> bool:
    parsed = urlparse(origin.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    normalized = f"{parsed.scheme}://{parsed.netloc}".lower()
    allowed = {o.strip().rstrip("/").lower() for o in settings.origins if o.strip()}
    if normalized in allowed:
        return True
    # Same-origin production build served by the backend itself.
    if host and parsed.netloc.lower() == host.strip().lower():
        return True
    return False


@router.websocket("/voice/ws")
async def voice_websocket(websocket: WebSocket) -> None:
    settings = websocket.app.state.settings
    origin = websocket.headers.get("origin")
    if origin is not None and not _origin_allowed(
        origin, settings, websocket.headers.get("host")
    ):
        await websocket.close(code=1008)
        return
    service = getattr(websocket.app.state, "voice", None)
    if service is None or not settings.voice_enabled:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "code": "voice_disabled",
                "message": "Voice is disabled or unavailable.",
            }
        )
        await websocket.close(code=1008)
        return
    await websocket.accept()
    session = VoiceSession(service, websocket)
    logger.info("voice_session_opened", extra=log_extra(session_id=session.session_id))
    try:
        await session.run()
    finally:
        from starlette.websockets import WebSocketState

        if websocket.client_state == WebSocketState.CONNECTED:
            try:
                await websocket.close(code=1000)
            except Exception:  # noqa: BLE001 - client already gone
                pass
        logger.info("voice_session_closed", extra=log_extra(session_id=session.session_id))
