"""Typed errors for desktop automation."""

from __future__ import annotations


class DesktopError(Exception):
    """An expected desktop automation error with a safe client-facing message."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
