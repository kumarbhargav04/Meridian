"""Deterministic evidence verification engine (Phase 6)."""

from meridian.verification.engine import (
    MIN_QUOTE_CHARS,
    STATUS_LABELS,
    VERIFICATION_STATUSES,
    format_value,
    normalize_entity,
    normalize_value,
    verify_extraction,
)

__all__ = [
    "MIN_QUOTE_CHARS",
    "STATUS_LABELS",
    "VERIFICATION_STATUSES",
    "format_value",
    "normalize_entity",
    "normalize_value",
    "verify_extraction",
]
