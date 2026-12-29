"""Structured JSON logging with correlation context and secret redaction."""

from __future__ import annotations

import json
import logging
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Iterator

from meridian.core.redaction import redact, redact_mapping

task_id_var: ContextVar[str | None] = ContextVar("meridian_task_id", default=None)
correlation_id_var: ContextVar[str | None] = ContextVar("meridian_correlation_id", default=None)


@contextmanager
def log_context(*, task_id: str | None = None, correlation_id: str | None = None) -> Iterator[None]:
    """Bind task/correlation IDs to all log records emitted inside the block."""
    t_handle = task_id_var.set(task_id) if task_id is not None else None
    c_handle = correlation_id_var.set(correlation_id) if correlation_id is not None else None
    try:
        yield
    finally:
        if t_handle is not None:
            task_id_var.reset(t_handle)
        if c_handle is not None:
            correlation_id_var.reset(c_handle)


class _RedactingJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        task_id = getattr(record, "task_id", None) or task_id_var.get()
        correlation_id = getattr(record, "correlation_id", None) or correlation_id_var.get()
        if task_id:
            payload["task_id"] = task_id
        if correlation_id:
            payload["correlation_id"] = correlation_id
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(redact_mapping(extra))
        if record.exc_info:
            formatter = logging.Formatter()
            payload["exception"] = redact(formatter.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(str(record.msg))
        if record.args:
            redacted = redact_mapping(record.args)
            # Logging requires `record.args` to stay a tuple for `msg % args` formatting.
            record.args = tuple(redacted) if isinstance(record.args, tuple) else redacted  # type: ignore[assignment]
        return True


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging once with JSON output on stderr."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_RedactingJsonFormatter())
    handler.addFilter(_RedactingFilter())
    root.addHandler(handler)
    # Keep noisy third-party loggers at WARNING unless root debugging is requested.
    if level.upper() != "DEBUG":
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def log_extra(**fields: Any) -> dict[str, Any]:
    """Helper to pass structured extra fields to `logger.info(..., extra=log_extra(...))`."""
    return {"extra_fields": fields}
