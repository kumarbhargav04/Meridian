"""Interactive browser API (Phase 4): live view, navigation, actions, challenge intervention.

All endpoints operate on a persisted task and the task runner's `BrowserInteractionService`.
Actions are validated + policy-gated in Python before any Rust engine call; consequential
actions return `202 awaiting_approval` and execute only after the approval row is approved.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from meridian.browser.interaction import InteractionError
from meridian.tasks.runner import TaskRunner

router = APIRouter(tags=["browser"])


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


def _runner(request: Request) -> TaskRunner:
    return request.app.state.tasks


class NavigateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=8, max_length=2048)
    visible: StrictBool = False
    read_only: StrictBool = False


class ExtractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selector: str | None = Field(default=None, max_length=400)
    max_chars: int | None = Field(default=None, ge=1, le=500_000)


class UnavailableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


@router.get("/tasks/{task_id}/browser/live")
async def get_live_browser(task_id: str, request: Request) -> Any:
    try:
        return await _runner(request).interaction.live(task_id)
    except InteractionError as exc:
        return _error(exc.status_code, exc.code, exc.message)


@router.post("/tasks/{task_id}/browser/navigate")
async def navigate_browser(task_id: str, payload: NavigateRequest, request: Request) -> Any:
    try:
        result = await _runner(request).interaction.navigate(
            task_id,
            payload.url.strip(),
            visible=payload.visible,
            read_only=payload.read_only,
        )
    except InteractionError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return JSONResponse(status_code=200, content=result)


@router.post("/tasks/{task_id}/browser/extract")
async def extract_browser_page(task_id: str, request: Request, payload: ExtractRequest) -> Any:
    try:
        return await _runner(request).interaction.extract(
            task_id, selector=payload.selector, max_chars=payload.max_chars
        )
    except InteractionError as exc:
        return _error(exc.status_code, exc.code, exc.message)


@router.post("/tasks/{task_id}/browser/actions")
async def run_browser_action(
    task_id: str, request: Request, payload: dict[str, Any] = Body(...)
) -> Any:
    body = dict(payload)
    page_id = body.pop("page_id", None)
    if page_id is not None and not isinstance(page_id, str):
        return _error(422, "invalid_action", "page_id must be a string")
    try:
        result = await _runner(request).interaction.request_action(task_id, body, page_id=page_id)
    except InteractionError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    status = 202 if result.get("status") == "awaiting_approval" else 200
    return JSONResponse(status_code=status, content=result)


@router.get("/tasks/{task_id}/browser/actions")
async def list_browser_actions(task_id: str, request: Request) -> Any:
    runner = _runner(request)
    if runner._require_or_none(task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    return {"actions": runner.interaction.list_actions(task_id)}


@router.get("/tasks/{task_id}/browser/challenges")
async def list_browser_challenges(task_id: str, request: Request) -> Any:
    runner = _runner(request)
    if runner._require_or_none(task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    return {"challenges": runner.interaction.list_challenges(task_id)}


@router.post("/tasks/{task_id}/challenge/visible")
async def open_visible_challenge_browser(task_id: str, request: Request) -> Any:
    try:
        result = await _runner(request).interaction.open_visible_for_challenge(task_id)
    except InteractionError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return result


@router.post("/tasks/{task_id}/challenge/recheck")
async def recheck_challenge(task_id: str, request: Request) -> Any:
    try:
        result = await _runner(request).interaction.recheck_challenge(task_id)
    except InteractionError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return result


@router.post("/tasks/{task_id}/challenge/unavailable")
async def mark_challenge_unavailable(
    task_id: str,
    request: Request,
    payload: UnavailableRequest | None = Body(default=None),
) -> Any:
    try:
        result = await _runner(request).interaction.mark_challenge_unavailable(
            task_id, payload.reason if payload is not None else None
        )
    except InteractionError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return result
