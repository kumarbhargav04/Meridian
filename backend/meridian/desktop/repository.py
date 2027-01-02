"""Persistence for desktop automation actions (Phase 8)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from meridian.db.audit import write_audit
from meridian.db.models import DesktopActionRecord

SessionFactory = sessionmaker[Session]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def mask_desktop_request(request: dict[str, Any] | None) -> dict[str, Any]:
    """Return a view of a stored request with typed text masked (never exposed).

    Idempotent: once a request has been scrubbed (`text == "***"`), the original
    `text_chars` count is preserved rather than recomputed from the placeholder.
    """
    if not isinstance(request, dict):
        return {}
    masked = dict(request)
    if "text" in masked and masked["text"] is not None:
        raw = masked["text"]
        # A previously masked request always carries text_chars; a raw payload that
        # literally equals "***" does not, so it must still be counted (3 chars).
        if raw == "***" and "text_chars" in masked:
            return masked
        masked["text_chars"] = len(raw) if isinstance(raw, str) else 0
        masked["text"] = "***"
    return masked


def desktop_action_to_dict(row: DesktopActionRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "action": row.action,
        "risk_level": row.risk_level,
        "status": row.status,
        "request": mask_desktop_request(row.request_json),
        "preview": row.preview_json or {},
        "result": row.result_json or None,
        "error": row.error,
        "decision_reason": row.decision_reason,
        "decided_by": row.decided_by,
        "decided_at": iso(row.decided_at),
        "created_at": iso(row.created_at),
        "finished_at": iso(row.finished_at),
        "approval_required": row.status == "pending_approval",
    }


def create_desktop_action(
    factory: SessionFactory,
    *,
    action: str,
    risk_level: str,
    request: dict[str, Any],
    preview: dict[str, Any],
) -> dict[str, Any]:
    with factory() as session:
        row = DesktopActionRecord(
            id=str(uuid.uuid4()),
            action=action,
            risk_level=risk_level,
            status="pending_approval",
            request_json=request,
            preview_json=preview,
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return desktop_action_to_dict(row)


def list_desktop_actions(factory: SessionFactory, *, limit: int = 50) -> list[dict[str, Any]]:
    with factory() as session:
        rows = session.scalars(
            select(DesktopActionRecord)
            .order_by(DesktopActionRecord.created_at.desc(), DesktopActionRecord.id.desc())
            .limit(limit)
        )
        return [desktop_action_to_dict(row) for row in rows]


def get_desktop_action(factory: SessionFactory, action_id: str) -> dict[str, Any] | None:
    with factory() as session:
        row = session.get(DesktopActionRecord, action_id)
        return desktop_action_to_dict(row) if row is not None else None


def get_desktop_action_full(factory: SessionFactory, action_id: str) -> dict[str, Any] | None:
    """Server-side helper returning the un-masked request (for approved execution only)."""
    with factory() as session:
        row = session.get(DesktopActionRecord, action_id)
        if row is None:
            return None
        return {
            "id": row.id,
            "action": row.action,
            "risk_level": row.risk_level,
            "status": row.status,
            "request": dict(row.request_json or {}),
            "preview": row.preview_json or {},
            "approval_required": row.status == "pending_approval",
        }


def claim_desktop_decision(
    factory: SessionFactory,
    action_id: str,
    *,
    approved: bool,
    reason: str | None,
    decided_by: str = "user",
) -> dict[str, Any] | None:
    """Atomically move a pending action to executing/rejected.

    Approval transitions `pending_approval -> executing` in one conditional UPDATE so
    the decision is single-use across processes and a crash after approval is covered
    by startup recovery. Rejection moves to `rejected` and scrubs typed text immediately.
    """
    now = utcnow()
    with factory() as session:
        row = session.get(DesktopActionRecord, action_id)
        if row is None or row.status != "pending_approval":
            return None
        values: dict[str, Any] = {
            "status": "executing" if approved else "rejected",
            "decision_reason": reason,
            "decided_by": decided_by,
            "decided_at": now,
        }
        if not approved:
            values["finished_at"] = now
            values["request_json"] = mask_desktop_request(row.request_json)
        result = session.execute(
            update(DesktopActionRecord)
            .where(
                DesktopActionRecord.id == action_id,
                DesktopActionRecord.status == "pending_approval",
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            session.rollback()
            return None
        session.commit()
        session.expire_all()
        updated = session.get(DesktopActionRecord, action_id)
        return desktop_action_to_dict(updated) if updated is not None else None


def complete_desktop_action(
    factory: SessionFactory, action_id: str, result: dict[str, Any]
) -> dict[str, Any] | None:
    with factory() as session:
        row = session.get(DesktopActionRecord, action_id)
        if row is None:
            return None
        row.status = "completed"
        row.result_json = result
        row.error = None
        row.finished_at = utcnow()
        row.request_json = mask_desktop_request(row.request_json)
        session.commit()
        session.refresh(row)
        return desktop_action_to_dict(row)


def fail_desktop_action(
    factory: SessionFactory,
    action_id: str,
    *,
    error: str,
    result: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    with factory() as session:
        row = session.get(DesktopActionRecord, action_id)
        if row is None:
            return None
        row.status = "failed"
        row.error = error[:1000]
        row.result_json = result
        row.finished_at = utcnow()
        row.request_json = mask_desktop_request(row.request_json)
        session.commit()
        session.refresh(row)
        return desktop_action_to_dict(row)


def recover_interrupted_desktop_actions(factory: SessionFactory) -> int:
    """Fail actions left in `executing`/`approved` by a previous process (never auto-execute them)."""
    with factory() as session:
        rows = list(
            session.scalars(
                select(DesktopActionRecord).where(
                    DesktopActionRecord.status.in_(("executing", "approved"))
                )
            )
        )
        for row in rows:
            row.status = "failed"
            row.error = "interrupted_by_restart"
            row.result_json = {"executed": False, "error_code": "interrupted_by_restart"}
            row.finished_at = utcnow()
            row.request_json = mask_desktop_request(row.request_json)
            write_audit(
                session,
                actor="system",
                action="desktop.action.recover",
                outcome="failure",
                resource=f"desktop_action:{row.id}",
                details={"action_id": row.id, "action": row.action, "reason": "interrupted_by_restart"},
            )
        session.commit()
        return len(rows)
