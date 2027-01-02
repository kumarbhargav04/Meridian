"""Typed errors for task exports."""

from __future__ import annotations


class ExportError(Exception):
    """An expected export error with a safe client-facing message."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
