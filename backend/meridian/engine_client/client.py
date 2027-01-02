"""Typed async HTTP client for the local Rust engine (`/v1`)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from collections.abc import AsyncIterator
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
        # Reuse one HTTP connection pool per event loop: creating and closing an
        # AsyncClient for every loopback request adds hundreds of milliseconds on
        # Windows, which is noticeable on frequently polled endpoints like /health.
        self._http: httpx.AsyncClient | None = None
        self._http_loop: asyncio.AbstractEventLoop | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    def _headers(self, *, accept: str = "application/json") -> dict[str, str]:
        return {TOKEN_HEADER: self._token, "Accept": accept}

    def _http_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._http is None or self._http_loop is not loop:
            self._http = httpx.AsyncClient()
            self._http_loop = loop
        return self._http

    async def aclose(self) -> None:
        """Close the pooled HTTP connection, if one was opened."""

        http = self._http
        self._http = None
        self._http_loop = None
        if http is not None:
            with contextlib.suppress(Exception):
                await http.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        http = self._http_client()
        try:
            response = await http.request(
                method,
                f"{self._base_url}{path}",
                headers=self._headers(),
                json=json_body,
                timeout=timeout or self._default_timeout,
            )
        except httpx.HTTPError as exc:
            # Do NOT close the shared pool here: concurrent tasks reuse this client,
            # and a per-request error (including a timeout) must not tear down their
            # in-flight connections. httpx already discards a failed connection, so
            # the next call gets a fresh socket (e.g. after an engine restart).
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
        try:
            return response.json()
        except ValueError as exc:
            raise EngineUnavailable("engine returned a non-JSON response") from exc

    # --- health ---
    async def health(self, *, timeout: float | None = None) -> dict[str, Any]:
        data = await self._request("GET", "/v1/health", timeout=timeout)
        if not isinstance(data, dict):
            raise EngineUnavailable("engine health returned a non-object payload")
        return data

    async def shutdown(self, *, timeout: float | None = 2.0) -> dict[str, Any]:
        """Request a graceful engine shutdown (closes browser sessions, then exits)."""
        data = await self._request("POST", "/v1/shutdown", timeout=timeout)
        return self._require_dict(data, "shutdown")

    # --- sessions ---
    async def create_session(
        self,
        *,
        engine: str = "chromium",
        headless: bool = True,
        stealth_compatibility_mode: bool = False,
        block_non_essential_assets: bool = False,
        timeout: float | None = 60.0,
    ) -> dict[str, Any]:
        data = await self._request(
            "POST",
            "/v1/sessions",
            json_body={
                "engine": engine,
                "headless": headless,
                "stealth_compatibility_mode": stealth_compatibility_mode,
                "block_non_essential_assets": block_non_essential_assets,
            },
            timeout=timeout,
        )
        return self._require_dict(data, "create_session")

    async def list_sessions(self, *, timeout: float | None = None) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v1/sessions", timeout=timeout)
        return list(self._require_dict(data, "list_sessions").get("sessions", []))

    async def get_session(self, session_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        data = await self._request("GET", f"/v1/sessions/{session_id}", timeout=timeout)
        return self._require_dict(data, "get_session")

    async def close_session(self, session_id: str, *, timeout: float | None = 30.0) -> dict[str, Any]:
        data = await self._request("DELETE", f"/v1/sessions/{session_id}", timeout=timeout)
        return self._require_dict(data, "close_session")

    # --- pages ---
    async def new_page(
        self,
        session_id: str,
        *,
        url: str | None = None,
        wait_until: str = "load",
        timeout: float | None = 90.0,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"wait_until": wait_until}
        if url is not None:
            body["url"] = url
        data = await self._request(
            "POST", f"/v1/sessions/{session_id}/pages", json_body=body, timeout=timeout
        )
        return self._require_dict(data, "new_page")

    async def get_page(
        self, session_id: str, page_id: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        data = await self._request(
            "GET", f"/v1/sessions/{session_id}/pages/{page_id}", timeout=timeout
        )
        return self._require_dict(data, "get_page")

    async def close_page(
        self, session_id: str, page_id: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        data = await self._request(
            "DELETE", f"/v1/sessions/{session_id}/pages/{page_id}", timeout=timeout
        )
        return self._require_dict(data, "close_page")

    async def navigate(
        self,
        session_id: str,
        page_id: str,
        url: str,
        *,
        wait_until: str = "load",
        timeout: float | None = 90.0,
    ) -> dict[str, Any]:
        data = await self._request(
            "POST",
            f"/v1/sessions/{session_id}/pages/{page_id}/navigate",
            json_body={"url": url, "wait_until": wait_until},
            timeout=timeout,
        )
        return self._require_dict(data, "navigate")

    async def evaluate(
        self,
        session_id: str,
        page_id: str,
        script: str,
        *,
        timeout: float | None = 60.0,
    ) -> Any:
        data = await self._request(
            "POST",
            f"/v1/sessions/{session_id}/pages/{page_id}/evaluate",
            json_body={"script": script},
            timeout=timeout,
        )
        return self._require_dict(data, "evaluate").get("result")

    async def dom(
        self,
        session_id: str,
        page_id: str,
        *,
        selector: str | None = None,
        max_chars: int | None = None,
        timeout: float | None = 60.0,
    ) -> dict[str, Any]:
        """Rendered DOM HTML: whole document or the first element matching `selector`."""
        body: dict[str, Any] = {}
        if selector is not None:
            body["selector"] = selector
        if max_chars is not None:
            body["max_chars"] = max_chars
        data = await self._request(
            "POST",
            f"/v1/sessions/{session_id}/pages/{page_id}/dom",
            json_body=body,
            timeout=timeout,
        )
        return self._require_dict(data, "dom")

    async def extract(
        self,
        session_id: str,
        page_id: str,
        *,
        selector: str | None = None,
        max_chars: int | None = None,
        timeout: float | None = 60.0,
    ) -> dict[str, Any]:
        """Lean Rust HTML-to-Markdown + structured extraction for the rendered page."""
        body: dict[str, Any] = {}
        if selector is not None:
            body["selector"] = selector
        if max_chars is not None:
            body["max_chars"] = max_chars
        data = await self._request(
            "POST",
            f"/v1/sessions/{session_id}/pages/{page_id}/extract",
            json_body=body,
            timeout=timeout,
        )
        return self._require_dict(data, "extract")

    async def accessibility(
        self, session_id: str, page_id: str, *, timeout: float | None = 60.0
    ) -> dict[str, Any]:
        """Accessibility tree snapshot (non-ignored nodes with role and name)."""
        data = await self._request(
            "POST",
            f"/v1/sessions/{session_id}/pages/{page_id}/accessibility",
            timeout=timeout,
        )
        return self._require_dict(data, "accessibility")

    async def screenshot(
        self, session_id: str, page_id: str, *, timeout: float | None = 60.0
    ) -> dict[str, Any]:
        data = await self._request(
            "POST",
            f"/v1/sessions/{session_id}/pages/{page_id}/screenshot",
            timeout=timeout,
        )
        return self._require_dict(data, "screenshot")

    async def screenshot_png(
        self, session_id: str, page_id: str, *, timeout: float | None = 60.0
    ) -> bytes:
        data = await self.screenshot(session_id, page_id, timeout=timeout)
        try:
            return base64.b64decode(data["base64"], validate=True)
        except Exception as exc:  # noqa: BLE001
            raise EngineUnavailable("engine returned an invalid screenshot payload") from exc

    async def perform_action(
        self,
        session_id: str,
        page_id: str,
        action: dict[str, Any],
        *,
        timeout: float | None = 60.0,
    ) -> dict[str, Any]:
        """Run a validated, policy-approved browser action (`click`, `type`, ...)."""
        data = await self._request(
            "POST",
            f"/v1/sessions/{session_id}/pages/{page_id}/actions",
            json_body=action,
            timeout=timeout,
        )
        return self._require_dict(data, "perform_action")

    # --- events (SSE) ---
    async def stream_events(
        self, session_id: str, *, idle_timeout: float = 30.0
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield parsed SSE events for a session until the session closes.

        The stream ends when the engine emits `session.closed` or closes the connection.
        """
        url = f"{self._base_url}/v1/sessions/{session_id}/events"
        timeout = httpx.Timeout(connect=5.0, read=idle_timeout, write=5.0, pool=5.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    "GET", url, headers=self._headers(accept="text/event-stream")
                ) as response:
                    if response.status_code >= 400:
                        body = (await response.aread()).decode("utf-8", errors="replace")
                        code, message = "http_error", body[:300]
                        try:
                            err = json.loads(body).get("error", {})
                            code = err.get("code", code)
                            message = err.get("message", message)
                        except Exception:  # noqa: BLE001
                            pass
                        raise EngineHTTPError(response.status_code, code, message)
                    event_name = "message"
                    data_lines: list[str] = []
                    async for line in response.aiter_lines():
                        if line == "":
                            if data_lines:
                                payload = "\n".join(data_lines)
                                try:
                                    parsed = json.loads(payload)
                                except ValueError:
                                    parsed = {"data": payload}
                                if isinstance(parsed, dict):
                                    parsed.setdefault("event", event_name)
                                yield parsed
                                if event_name == "session.closed":
                                    return
                            event_name, data_lines = "message", []
                        elif line.startswith("event:"):
                            event_name = line[len("event:") :].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[len("data:") :].strip())
        except httpx.HTTPError as exc:
            raise EngineUnavailable(f"engine event stream failed: {exc.__class__.__name__}") from exc

    @staticmethod
    def _require_dict(data: Any, operation: str) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise EngineUnavailable(f"engine {operation} returned a non-object payload")
        return data
