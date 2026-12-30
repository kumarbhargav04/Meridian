"""Typed errors for the LLM layer."""

from __future__ import annotations


class LLMError(Exception):
    """Base class for LLM failures. `code` is safe to show to users."""

    default_code = "llm_error"

    def __init__(self, message: str, *, code: str | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.retryable = retryable


class LLMNotConfigured(LLMError):
    default_code = "not_configured"


class LLMTimeoutError(LLMError):
    default_code = "timeout"

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=True)


class LLMHTTPError(LLMError):
    default_code = "http_error"

    def __init__(self, message: str, *, status_code: int | None = None, code: str | None = None,
                 retryable: bool = False) -> None:
        super().__init__(message, code=code, retryable=retryable)
        self.status_code = status_code


class LLMFormatError(LLMError):
    default_code = "invalid_response"

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False)
