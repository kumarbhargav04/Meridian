"""Database operations for tasks, events, plans, LLM call metadata, approvals and pages.

All functions take a SQLAlchemy `sessionmaker` and are synchronous; callers in async
code run them directly (SQLite local writes are fast) and tests can use them without
an event loop.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from meridian.core.redaction import redact_mapping
from meridian.db.models import Approval, LLMCall, Plan, Setting, Task, TaskEvent, VisitedPage

SessionFactory = sessionmaker[Session]

STATUS_CREATED = "created"
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_PAUSED = "paused"
STATUS_AWAITING_APPROVAL = "awaiting_approval"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

TERMINAL_STATUSES = frozenset({STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED})
ACTIVE_STATUSES = frozenset({STATUS_QUEUED, STATUS_RUNNING, STATUS_AWAITING_APPROVAL})

TASK_EVENT_TYPES = frozenset({"task.completed", "task.failed", "task.cancelled"})

# Serialises `seq = max(seq) + 1` assignment across request threads (single process).
_EVENT_SEQ_LOCK = threading.Lock()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def derive_title(prompt: str) -> str:
    collapsed = " ".join(prompt.split())
    return collapsed[:80] if collapsed else "Untitled task"


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def create_task(
    factory: SessionFactory,
    *,
    prompt: str,
    title: str | None = None,
    output_schema: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> tuple[Task, bool]:
    """Create a task. Returns (task, created); replays return the existing row."""
    with factory() as session:
        if idempotency_key:
            existing = session.scalar(select(Task).where(Task.idempotency_key == idempotency_key))
            if existing is not None:
                return existing, False
        task = Task(
            id=str(uuid.uuid4()),
            title=(title or derive_title(prompt)).strip()[:200],
            prompt=prompt.strip(),
            status=STATUS_CREATED,
            output_schema_json=output_schema,
            config_json=config,
            idempotency_key=idempotency_key,
        )
        session.add(task)
        session.commit()
        session.refresh(task)
        return task, True


def get_task(factory: SessionFactory, task_id: str) -> Task | None:
    with factory() as session:
        return session.get(Task, task_id)


def list_tasks(
    factory: SessionFactory, *, status: str | None = None, limit: int = 50, offset: int = 0
) -> list[Task]:
    with factory() as session:
        query = select(Task).order_by(Task.created_at.desc()).limit(limit).offset(offset)
        if status:
            query = select(Task).where(Task.status == status).order_by(Task.created_at.desc()).limit(limit).offset(offset)
        return list(session.scalars(query))


def update_task(factory: SessionFactory, task_id: str, **fields: Any) -> Task | None:
    with factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            return None
        for key, value in fields.items():
            if not hasattr(Task, key):
                raise AttributeError(f"unknown task field '{key}'")
            setattr(task, key, value)
        task.updated_at = utcnow()
        session.commit()
        session.refresh(task)
        return task


def delete_task(factory: SessionFactory, task_id: str) -> bool:
    with factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            return False
        session.delete(task)
        session.commit()
        return True


def task_to_dict(task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "prompt": task.prompt,
        "status": task.status,
        "current_phase": task.current_phase,
        "risk_level": task.risk_level,
        "output_schema": task.output_schema_json,
        "config": task.config_json,
        "result": task.result_json,
        "error": task.error,
        "idempotency_key": task.idempotency_key,
        "created_at": iso(task.created_at),
        "started_at": iso(task.started_at),
        "finished_at": iso(task.finished_at),
        "updated_at": iso(task.updated_at),
    }


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


def add_event(
    factory: SessionFactory,
    task_id: str,
    event_type: str,
    *,
    phase: str | None = None,
    payload: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    with _EVENT_SEQ_LOCK, factory() as session:
        current_max = session.scalar(
            select(func.max(TaskEvent.seq)).where(TaskEvent.task_id == task_id)
        )
        event = TaskEvent(
            task_id=task_id,
            seq=int(current_max or 0) + 1,
            type=event_type,
            phase=phase,
            correlation_id=correlation_id,
            payload_json=redact_mapping(payload) if payload else None,
        )
        session.add(event)
        session.commit()
        session.refresh(event)
        return event_to_dict(event)


def event_to_dict(event: TaskEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "task_id": event.task_id,
        "seq": event.seq,
        "type": event.type,
        "phase": event.phase,
        "payload": event.payload_json or {},
        "created_at": iso(event.created_at),
    }


def list_events(
    factory: SessionFactory, task_id: str, *, after_seq: int = 0, limit: int = 500
) -> list[dict[str, Any]]:
    with factory() as session:
        events = session.scalars(
            select(TaskEvent)
            .where(TaskEvent.task_id == task_id, TaskEvent.seq > after_seq)
            .order_by(TaskEvent.seq)
            .limit(limit)
        )
        return [event_to_dict(event) for event in events]


# ---------------------------------------------------------------------------
# Plans / LLM call metadata / visited pages
# ---------------------------------------------------------------------------


def save_plan(factory: SessionFactory, task_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    with factory() as session:
        current_max = session.scalar(select(func.max(Plan.version)).where(Plan.task_id == task_id))
        row = Plan(task_id=task_id, version=int(current_max or 0) + 1, plan_json=plan)
        session.add(row)
        session.commit()
        session.refresh(row)
        return {"id": row.id, "task_id": row.task_id, "version": row.version, "plan": row.plan_json,
                "created_at": iso(row.created_at)}


def get_latest_plan(factory: SessionFactory, task_id: str) -> dict[str, Any] | None:
    with factory() as session:
        row = session.scalar(
            select(Plan).where(Plan.task_id == task_id).order_by(Plan.version.desc()).limit(1)
        )
        if row is None:
            return None
        return {"id": row.id, "task_id": row.task_id, "version": row.version, "plan": row.plan_json,
                "created_at": iso(row.created_at)}


def record_llm_call(factory: SessionFactory, record: dict[str, Any]) -> None:
    # Only metadata columns are accepted; prompts/completions are never passed here.
    allowed = {
        "task_id", "purpose", "requested_model", "model", "status", "error_code",
        "latency_ms", "attempts", "fallback_used", "prompt_tokens", "completion_tokens",
        "total_tokens",
    }
    with factory() as session:
        session.add(LLMCall(**{k: v for k, v in record.items() if k in allowed}))
        session.commit()


def list_llm_calls(factory: SessionFactory, task_id: str | None = None) -> list[dict[str, Any]]:
    with factory() as session:
        query = select(LLMCall).order_by(LLMCall.id)
        if task_id:
            query = query.where(LLMCall.task_id == task_id)
        rows = session.scalars(query)
        return [
            {
                "id": r.id, "task_id": r.task_id, "purpose": r.purpose, "requested_model": r.requested_model,
                "model": r.model, "status": r.status, "error_code": r.error_code,
                "latency_ms": r.latency_ms, "attempts": r.attempts, "fallback_used": r.fallback_used,
                "prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
                "total_tokens": r.total_tokens, "created_at": iso(r.created_at),
            }
            for r in rows
        ]


def add_visited_page(factory: SessionFactory, task_id: str, **fields: Any) -> dict[str, Any]:
    with factory() as session:
        row = VisitedPage(task_id=task_id, **fields)
        session.add(row)
        session.commit()
        session.refresh(row)
        return {
            "id": row.id, "task_id": row.task_id, "url": row.url, "final_url": row.final_url,
            "title": row.title, "status": row.status, "text_excerpt": row.text_excerpt,
            "text_length": row.text_length, "content_hash": row.content_hash, "error": row.error,
            "fetched_at": iso(row.fetched_at),
        }


def list_visited_pages(factory: SessionFactory, task_id: str) -> list[dict[str, Any]]:
    with factory() as session:
        rows = session.scalars(
            select(VisitedPage).where(VisitedPage.task_id == task_id).order_by(VisitedPage.id)
        )
        return [
            {
                "id": r.id, "url": r.url, "final_url": r.final_url, "title": r.title, "status": r.status,
                "text_excerpt": r.text_excerpt, "text_length": r.text_length,
                "content_hash": r.content_hash, "error": r.error, "fetched_at": iso(r.fetched_at),
            }
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------


def create_approval(
    factory: SessionFactory,
    task_id: str,
    *,
    action_type: str,
    description: str,
    risk_level: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with factory() as session:
        row = Approval(
            id=str(uuid.uuid4()),
            task_id=task_id,
            action_type=action_type,
            description=description,
            risk_level=risk_level,
            payload_json=redact_mapping(payload) if payload else None,
            status="pending",
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return approval_to_dict(row)


def approval_to_dict(row: Approval) -> dict[str, Any]:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "action_type": row.action_type,
        "description": row.description,
        "risk_level": row.risk_level,
        "payload": row.payload_json or {},
        "status": row.status,
        "reason": row.reason,
        "requested_at": iso(row.requested_at),
        "decided_at": iso(row.decided_at),
        "decided_by": row.decided_by,
    }


def list_approvals(factory: SessionFactory, task_id: str) -> list[dict[str, Any]]:
    with factory() as session:
        rows = session.scalars(
            select(Approval).where(Approval.task_id == task_id).order_by(Approval.requested_at)
        )
        return [approval_to_dict(r) for r in rows]


def get_pending_approval(factory: SessionFactory, task_id: str) -> dict[str, Any] | None:
    with factory() as session:
        row = session.scalar(
            select(Approval)
            .where(Approval.task_id == task_id, Approval.status == "pending")
            .order_by(Approval.requested_at.desc())
            .limit(1)
        )
        return approval_to_dict(row) if row is not None else None


def get_latest_approval(factory: SessionFactory, task_id: str) -> dict[str, Any] | None:
    with factory() as session:
        row = session.scalar(
            select(Approval)
            .where(Approval.task_id == task_id)
            .order_by(Approval.requested_at.desc(), Approval.id.desc())
            .limit(1)
        )
        return approval_to_dict(row) if row is not None else None


def get_approval(factory: SessionFactory, approval_id: str) -> dict[str, Any] | None:
    with factory() as session:
        row = session.get(Approval, approval_id)
        return approval_to_dict(row) if row is not None else None


def cancel_pending_approvals(factory: SessionFactory, task_id: str, *, reason: str) -> int:
    with factory() as session:
        rows = list(
            session.scalars(
                select(Approval).where(Approval.task_id == task_id, Approval.status == "pending")
            )
        )
        for row in rows:
            row.status = "cancelled"
            row.reason = reason
            row.decided_at = utcnow()
            row.decided_by = "system"
        session.commit()
        return len(rows)


# ---------------------------------------------------------------------------
# Task housekeeping (restart recovery / retry)
# ---------------------------------------------------------------------------


def mark_interrupted_tasks_paused(factory: SessionFactory) -> list[dict[str, Any]]:
    """Tasks left queued/running by a previous process become resumable `paused` tasks.

    Returns the affected tasks (with an `interrupted` reason) so the caller can emit events.
    """
    changed: list[dict[str, Any]] = []
    with factory() as session:
        rows = list(
            session.scalars(
                select(Task).where(Task.status.in_((STATUS_QUEUED, STATUS_RUNNING)))
            )
        )
        for task in rows:
            task.status = STATUS_PAUSED
            task.error = None
            task.updated_at = utcnow()
            changed.append(task_to_dict(task))
        session.commit()
    return changed


def reset_task_for_retry(factory: SessionFactory, task_id: str) -> Task | None:
    """Clear per-run evidence/approvals and reset status fields for a fresh run."""
    with factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            return None
        session.query(VisitedPage).filter(VisitedPage.task_id == task_id).delete(
            synchronize_session=False
        )
        session.query(Approval).filter(Approval.task_id == task_id).delete(
            synchronize_session=False
        )
        task.status = STATUS_CREATED
        task.current_phase = None
        task.risk_level = None
        task.result_json = None
        task.error = None
        task.started_at = None
        task.finished_at = None
        task.updated_at = utcnow()
        session.commit()
        session.refresh(task)
        return task


def count_tasks(factory: SessionFactory) -> dict[str, int]:
    with factory() as session:
        rows = session.execute(select(Task.status, func.count()).group_by(Task.status)).all()
    counts = {status: int(count) for status, count in rows}
    counts["total"] = sum(counts.values())
    return counts


def get_setting_value(factory: SessionFactory, key: str, default: Any = None) -> Any:
    with factory() as session:
        row = session.get(Setting, key)
        return row.value_json if row is not None else default


def set_setting_value(factory: SessionFactory, key: str, value: Any) -> None:
    with factory() as session:
        row = session.get(Setting, key)
        if row is None:
            session.add(Setting(key=key, value_json=value))
        else:
            row.value_json = value
            row.updated_at = utcnow()
        session.commit()


def decide_approval(
    factory: SessionFactory, approval_id: str, *, approved: bool, reason: str | None, decided_by: str = "user"
) -> dict[str, Any] | None:
    with factory() as session:
        row = session.get(Approval, approval_id)
        if row is None or row.status != "pending":
            return None
        row.status = "approved" if approved else "rejected"
        row.reason = reason
        row.decided_at = utcnow()
        row.decided_by = decided_by
        session.commit()
        session.refresh(row)
        return approval_to_dict(row)
