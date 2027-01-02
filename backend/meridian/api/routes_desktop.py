"""Desktop automation API (Phase 8).

Separate from browser automation: read-only window/control inspection and dry-run are
available directly; every executing action is persisted as `pending_approval` and only
runs after an explicit human approve decision.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from meridian.desktop.errors import DesktopError
from meridian.desktop.schemas import DesktopActionRequest

router = APIRouter(tags=["desktop"])


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


def _service(request: Request) -> Any:
    return request.app.state.desktop


class DesktopDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=1000)


@router.get("/desktop/capabilities")
def desktop_capabilities(request: Request) -> Any:
    try:
        return _service(request).capabilities()
    except DesktopError as exc:
        return _error(exc.status_code, exc.code, exc.message)


@router.get("/desktop/windows")
def desktop_list_windows(request: Request) -> Any:
    service = _service(request)
    try:
        windows = service.list_windows()
    except DesktopError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return {"windows": windows, "window_count": len(windows)}


@router.get("/desktop/windows/{handle}")
def desktop_inspect_window(handle: int, request: Request) -> Any:
    if handle < 1:
        return _error(422, "invalid_window_handle", "window handle must be a positive integer")
    try:
        return _service(request).inspect_window(handle)
    except DesktopError as exc:
        return _error(exc.status_code, exc.code, exc.message)


@router.post("/desktop/dry-run")
def desktop_dry_run(payload: DesktopActionRequest, request: Request) -> Any:
    try:
        return _service(request).dry_run(payload)
    except DesktopError as exc:
        return _error(exc.status_code, exc.code, exc.message)


@router.post("/desktop/actions")
def desktop_request_action(payload: DesktopActionRequest, request: Request) -> Any:
    try:
        result = _service(request).request_action(payload)
    except DesktopError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return JSONResponse(status_code=202, content=result)


@router.get("/desktop/actions")
def desktop_list_actions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> Any:
    return {"actions": _service(request).list_actions(limit=limit)}


@router.get("/desktop/actions/{action_id}")
def desktop_get_action(action_id: str, request: Request) -> Any:
    try:
        return {"action": _service(request).get_action(action_id)}
    except DesktopError as exc:
        return _error(exc.status_code, exc.code, exc.message)


@router.post("/desktop/actions/{action_id}/decision")
def desktop_decide_action(action_id: str, payload: DesktopDecisionRequest, request: Request) -> Any:
    reason = (payload.reason or "").strip() or None
    try:
        record = _service(request).decide_action(
            action_id,
            approved=payload.decision == "approve",
            reason=reason,
        )
    except DesktopError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return {"action": record}
