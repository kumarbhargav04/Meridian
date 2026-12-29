from __future__ import annotations

import io
import json
import logging
from contextlib import redirect_stderr

from meridian.core.logging import configure_logging, get_logger, log_context, log_extra


def _capture_logs(callback) -> list[dict]:  # type: ignore[no-untyped-def]
    buffer = io.StringIO()
    with redirect_stderr(buffer):
        configure_logging("INFO")
        callback()
        for handler in logging.getLogger().handlers:
            handler.flush()
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def test_json_log_contains_task_and_correlation_ids() -> None:
    logger = get_logger("test.logging")

    def emit() -> None:
        with log_context(task_id="task-42", correlation_id="corr-7"):
            logger.info("step_finished", extra=log_extra(step="plan", count=2))

    records = _capture_logs(emit)
    record = next(r for r in records if r["message"] == "step_finished")
    assert record["task_id"] == "task-42"
    assert record["correlation_id"] == "corr-7"
    assert record["step"] == "plan"
    assert record["count"] == 2
    assert record["level"] == "INFO"


def test_secrets_are_redacted_in_messages_args_and_extra() -> None:
    logger = get_logger("test.logging")

    def emit() -> None:
        logger.info("calling nim with key nvapi-SECRETKEY123456")
        logger.info("header %s", "Bearer abcdef1234567890")
        logger.info("config", extra=log_extra(api_key="sk-plain-secret", nested={"x-meridian-token": "tok-abc"}))

    buffer_text = json.dumps(_capture_logs(emit))
    assert "nvapi-SECRETKEY123456" not in buffer_text
    assert "abcdef1234567890" not in buffer_text
    assert "sk-plain-secret" not in buffer_text
    assert "tok-abc" not in buffer_text


def test_positional_format_arguments_still_render_after_redaction() -> None:
    logger = get_logger("test.logging")

    def emit() -> None:
        logger.info("HTTP %s %s -> %d", "GET", "/api/health", 200)
        logger.info("token is %s", "nvapi-SECRETKEY123456")

    records = _capture_logs(emit)
    first = next(r for r in records if r["message"].startswith("HTTP"))
    assert first["message"] == "HTTP GET /api/health -> 200"
    second = next(r for r in records if r["message"].startswith("token is"))
    assert "nvapi-SECRETKEY123456" not in json.dumps(records)


def test_exception_traceback_is_redacted() -> None:
    logger = get_logger("test.logging")

    def emit() -> None:
        try:
            raise RuntimeError("failed with token=topsecret999")
        except RuntimeError:
            logger.exception("boom")

    records = _capture_logs(emit)
    record = next(r for r in records if r["level"] == "ERROR")
    assert "topsecret999" not in record["exception"]
    assert "RuntimeError" in record["exception"]
