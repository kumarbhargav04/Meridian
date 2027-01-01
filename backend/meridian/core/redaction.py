"""Secret redaction for logs, error messages and audit details.

Applied centrally: the log filter runs on every record, and callers can use
`redact()` / `redact_mapping()` before persisting free-form text.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "***REDACTED***"

# Sensitive dictionary keys (compared case-insensitively, substring match).
SENSITIVE_KEY_PARTS = (
    "authorization",
    "cookie",
    "set-cookie",
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "nvidia_api_key",
    "x-meridian-token",
    "credential",
)

_VALUE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # NVIDIA API keys
    (re.compile(r"nvapi-[A-Za-z0-9_\-]{6,}"), REDACTED),
    # GitHub personal / fine-grained / app tokens
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), REDACTED),
    # Authorization bearer tokens
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{6,}"), r"\1" + REDACTED),
    # key=value / key: value pairs for common secret names
    (
        re.compile(
            r"(?i)\b(api[_-]?key|token|password|passwd|secret|cookie|authorization|set-cookie)"
            r"(\s*[:=]\s*[\"']?)([^\s\"',;]{4,})"
        ),
        r"\1\2" + REDACTED,
    ),
    # Cookie header style values
    (re.compile(r"(?i)\b(sessionid|session|csrf|auth)=([^;\s]{4,})"), r"\1=" + REDACTED),
]


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def redact(text: str) -> str:
    """Return `text` with recognised secret values replaced by a marker."""
    result = text
    for pattern, replacement in _VALUE_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact_mapping(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact sensitive mapping keys and string values."""
    if _depth > 8:
        return REDACTED
    if isinstance(value, dict):
        return {
            k: (REDACTED if is_sensitive_key(str(k)) else redact_mapping(v, _depth=_depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_mapping(v, _depth=_depth + 1) for v in value]
    if isinstance(value, str):
        return redact(value)
    return value
