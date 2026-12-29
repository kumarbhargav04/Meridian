"""Typed async HTTP client for the local Rust engine (`/v1`)."""

from __future__ import annotations

from typing import Any

import httpx

TOKEN_HEADER = "X-Meridian-Token"


class EngineError(Exception):
    """Base error for engine communication failures."""


class EngineUnavailable(EngineError):
    """The engine process is not reachable."""


class EngineHTTPError(EngineError):
    """The engine returned an error response."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(f"engine error {status_code} [{code}]: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message


class EngineClient:
    """Small client for the Rust engine. Injected with the per-launch token."""

    def __init__(self, base_url: str, token: str, *, default_timeout: float = 5.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._default_timeout = default_timeout

    async def _request(self, method: str, path: str, *, timeout: float | None = None) -> Any:
        headers = {TOKEN_HEADER: self._token, "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=timeout or self._default_timeout) as client:
                response = await client.request(method, f"{self._base_url}{path}", headers=headers)
        except httpx.HTTPError as exc:
            raise EngineUnavailable(f"engine request failed: {exc.__class__.__name__}") from exc

        if response.status_code >= 400:
            code, message = "http_error", response.text[:300]
            try:
                err = response.json().get("error", {})
                code = err.get("code", code)
                message = err.get("message", message)
            except Exception:  # noqa: BLE001 - non-JSON error body
                pass
            raise EngineHTTPError(response.status_code, code, message)
        return response.json()

    async def health(self, *, timeout: float | None = None) -> dict[str, Any]:
        data = await self._request("GET", "/v1/health", timeout=timeout)
        if not isinstance(data, dict):
            raise EngineUnavailable("engine health returned a non-object payload")
        return data
