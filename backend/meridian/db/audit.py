"""Audit log helper. Always redacts details before persisting."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from meridian.core.redaction import redact_mapping
from meridian.db.models import AuditLog


def write_audit(
    session: Session,
    *,
    actor: str,
    action: str,
    outcome: str = "success",
    resource: str | None = None,
    correlation_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(
        actor=actor,
        action=action,
        outcome=outcome,
        resource=resource,
        correlation_id=correlation_id,
        details_redacted_json=redact_mapping(details) if details is not None else None,
    )
    session.add(entry)
    return entry
