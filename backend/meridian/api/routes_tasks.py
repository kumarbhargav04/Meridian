"""Task API: CRUD + lifecycle commands, approvals, events, and SSE streaming.

All state is persisted in SQLite. Long-running work never runs inside a request: commands
enqueue/resume work on the background `TaskRunner` and return immediately. Events are
persisted (`task_events`) and streamed live over SSE; reconnecting clients can replay with
`after_seq` / `Last-Event-ID`.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from meridian.actions.schema import InteractionConfig
from meridian.core.logging import get_logger, log_extra
from meridian.tasks import repository as repo
from meridian.tasks.events import TERMINAL_EVENTS
from meridian.tasks.runner import TaskRunner, TaskRunnerError

logger = get_logger(__name__)
router = APIRouter(tags=["tasks"])

MAX_PROMPT_CHARS = 8000
HEARTBEAT_SECONDS = 15.0


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


def _runner(request: Request) -> TaskRunner:
    return request.app.state.tasks


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=3, max_length=MAX_PROMPT_CHARS)
    title: str | None = Field(default=None, max_length=200)
    auto_start: StrictBool = False
    idempotency_key: str | None = Field(default=None, max_length=128)
    interaction: InteractionConfig | None = None

    @field_validator("prompt")
    @classmethod
    def _prompt_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("prompt must contain at least 3 non-whitespace characters")
        return cleaned

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None

    @field_validator("idempotency_key")
    @classmethod
    def _key_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=1000)


@router.post("/tasks")
async def create_task(payload: CreateTaskRequest, request: Request) -> JSONResponse:
    key = payload.idempotency_key or request.headers.get("idempotency-key")
    if key is not None:
        key = key.strip()[:128] or None
    try:
        task, created = await _runner(request).create_task(
            prompt=payload.prompt,
            title=payload.title,
            idempotency_key=key,
            auto_start=payload.auto_start,
            config=(
                payload.interaction.model_dump(exclude_none=True)
                if payload.interaction is not None
                else None
            ),
        )
    except TaskRunnerError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    response = JSONResponse(status_code=201 if created else 200, content=task)
    if not created:
        response.headers["Idempotent-Replayed"] = "true"
    return response


@router.get("/tasks")
async def list_tasks(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    tasks = repo.list_tasks(
        request.app.state.session_factory, status=status, limit=limit, offset=offset
    )
    return {"tasks": [repo.task_to_dict(t) for t in tasks], "counts": repo.count_tasks(request.app.state.session_factory)}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, request: Request) -> Any:
    task = repo.get_task(request.app.state.session_factory, task_id)
    if task is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    data = repo.task_to_dict(task)
    data["pending_approval"] = repo.get_pending_approval(request.app.state.session_factory, task_id)
    data["open_challenge"] = repo.get_open_challenge(request.app.state.session_factory, task_id)
    data["running"] = _runner(request)._active_worker(task_id) is not None
    return data


@router.delete("/tasks/{task_id}")
async def delete_task(task_id: str, request: Request) -> Any:
    try:
        await _runner(request).delete_task(task_id)
    except TaskRunnerError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return {"deleted": True, "task_id": task_id}


async def _lifecycle(request: Request, task_id: str, action: str) -> Any:
    runner = _runner(request)
    try:
        if action == "start":
            task = await runner.start_task(task_id)
        elif action == "pause":
            task = await runner.pause_task(task_id)
        elif action == "resume":
            task = await runner.resume_task(task_id)
        elif action == "cancel":
            task = await runner.cancel_task(task_id)
        elif action == "retry":
            task = await runner.retry_task(task_id)
        else:  # pragma: no cover - programming error
            return _error(400, "invalid_action", f"unknown action '{action}'")
    except TaskRunnerError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return JSONResponse(status_code=200 if action == "start" else 202, content=task)


@router.post("/tasks/{task_id}/start")
async def start_task(task_id: str, request: Request) -> Any:
    return await _lifecycle(request, task_id, "start")


@router.post("/tasks/{task_id}/pause")
async def pause_task(task_id: str, request: Request) -> Any:
    return await _lifecycle(request, task_id, "pause")


@router.post("/tasks/{task_id}/resume")
async def resume_task(task_id: str, request: Request) -> Any:
    return await _lifecycle(request, task_id, "resume")


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request) -> Any:
    return await _lifecycle(request, task_id, "cancel")


@router.post("/tasks/{task_id}/retry")
async def retry_task(task_id: str, request: Request) -> Any:
    return await _lifecycle(request, task_id, "retry")


# --------------------------------------------------------------------------- artifacts
@router.get("/tasks/{task_id}/events")
async def list_task_events(
    task_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=1000),
) -> Any:
    factory = request.app.state.session_factory
    if repo.get_task(factory, task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    return {"events": repo.list_events(factory, task_id, after_seq=after_seq, limit=limit)}


@router.get("/tasks/{task_id}/plan")
async def get_task_plan(task_id: str, request: Request) -> Any:
    factory = request.app.state.session_factory
    if repo.get_task(factory, task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    return {"plan": repo.get_latest_plan(factory, task_id)}


@router.get("/tasks/{task_id}/pages")
async def get_task_pages(task_id: str, request: Request) -> Any:
    factory = request.app.state.session_factory
    if repo.get_task(factory, task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    return {"pages": repo.list_visited_pages(factory, task_id)}


@router.get("/tasks/{task_id}/results")
async def get_task_results(task_id: str, request: Request) -> Any:
    """Structured results (task-specific schema, records, verification summary, report)."""
    factory = request.app.state.session_factory
    task = repo.get_task(factory, task_id)
    if task is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    result = task.result_json or {}
    summary = result.get("verification_summary") or {
        "claims": {},
        "records": {},
        "total_claims": 0,
        "total_records": 0,
        "duplicates": 0,
        "conflicts": 0,
        "unavailable_sources": 0,
        "extraction_failures": 0,
    }
    return {
        "task_id": task_id,
        "status": task.status,
        "question": result.get("question"),
        "generated_at": result.get("generated_at"),
        "schema": task.output_schema_json or result.get("schema"),
        "records": result.get("records") or [],
        "verification_summary": summary,
        "report_markdown": result.get("report_markdown"),
        "verified_count": int(result.get("verified_count") or 0),
        "unverified_count": int(result.get("unverified_count") or 0),
        "error": task.error,
    }


@router.get("/tasks/{task_id}/evidence")
async def get_task_evidence(task_id: str, request: Request) -> Any:
    """Claims with extracted value, evidence quote, URL, timestamp, method and checks."""
    factory = request.app.state.session_factory
    task = repo.get_task(factory, task_id)
    if task is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    result = task.result_json or {}
    return {
        "task_id": task_id,
        "status": task.status,
        "claims": result.get("claims") or [],
        "records": result.get("records") or [],
        "sources": result.get("sources") or [],
        "pages": repo.list_visited_pages(factory, task_id),
        "unavailable_sources": result.get("unavailable_sources") or [],
        "duplicates": result.get("duplicates") or [],
        "conflicts": result.get("conflicts") or [],
        "research_results": result.get("research_results") or [],
        "verification_summary": result.get("verification_summary") or {},
        "report_markdown": result.get("report_markdown"),
    }


@router.get("/tasks/{task_id}/llm-calls")
async def get_task_llm_calls(task_id: str, request: Request) -> Any:
    factory = request.app.state.session_factory
    if repo.get_task(factory, task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    return {"calls": repo.list_llm_calls(factory, task_id)}


@router.get("/tasks/{task_id}/approvals")
async def get_task_approvals(task_id: str, request: Request) -> Any:
    factory = request.app.state.session_factory
    if repo.get_task(factory, task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    return {"approvals": repo.list_approvals(factory, task_id)}


@router.post("/approvals/{approval_id}/decision")
async def decide_approval(approval_id: str, payload: ApprovalDecisionRequest, request: Request) -> Any:
    try:
        result = await _runner(request).decide_approval(
            approval_id,
            approved=payload.decision == "approve",
            reason=(payload.reason or "").strip() or None,
        )
    except TaskRunnerError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return JSONResponse(status_code=202, content=result)


# --------------------------------------------------------------------------- SSE
def _sse(event: dict[str, Any]) -> str:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n"


@router.get("/tasks/{task_id}/events/stream")
async def stream_task_events(
    task_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
) -> Any:
    factory = request.app.state.session_factory
    if repo.get_task(factory, task_id) is None:
        return _error(404, "task_not_found", f"task '{task_id}' was not found")
    last_event_id = request.headers.get("last-event-id")
    if last_event_id is not None:
        try:
            after_seq = max(after_seq, int(last_event_id))
        except ValueError:
            pass
    runner = _runner(request)

    async def event_stream():
        queue = runner.hub.subscribe(task_id)
        sent_seq = after_seq
        try:
            # Replay ALL persisted events after the cursor, page by page (no silent gaps).
            page_size = 500
            cursor = after_seq
            while True:
                batch = repo.list_events(factory, task_id, after_seq=cursor, limit=page_size)
                for event in batch:
                    if event["seq"] <= sent_seq:
                        continue
                    sent_seq = event["seq"]
                    yield _sse(event)
                    if event["type"] in TERMINAL_EVENTS:
                        return
                if len(batch) < page_size:
                    break
                cursor = batch[-1]["seq"]
            # Events published between subscribe() and the replay query are queued; dedupe.
            while True:
                try:
                    queued = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if queued["seq"] <= sent_seq:
                    continue
                sent_seq = queued["seq"]
                yield _sse(queued)
                if queued["type"] in TERMINAL_EVENTS:
                    return
            task = repo.get_task(factory, task_id)
            if task is None or task.status in repo.TERMINAL_STATUSES:
                return
            while True:
                if await request.is_disconnected():
                    return
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if event["seq"] <= sent_seq:
                    continue
                sent_seq = event["seq"]
                yield _sse(event)
                if event["type"] in TERMINAL_EVENTS:
                    return
        except asyncio.CancelledError:
            raise
        finally:
            runner.hub.unsubscribe(task_id, queue)
            logger.debug("task_event_stream_closed", extra=log_extra(task_id=task_id))

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
