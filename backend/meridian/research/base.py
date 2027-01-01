"""Shared adapter primitives: context, browser page snapshot, bounded HTTP helpers, errors.

Adapters are deliberately small and honest:
- no adapter logs in, solves CAPTCHAs, rotates proxies, scrapes gated pages or hides automation;
- HTTP responses are read with a hard byte cap so a huge page/README cannot exhaust memory;
- rate limits, login/consent walls, removed content and policy blocks raise
  `SourceUnavailableError`, which the registry converts into a normalized
  `Source Unavailable` result instead of pretending content exists.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from meridian.core.config import Settings

USER_AGENT = "Meridian/0.1 (research assistant; local user)"
HTTP_TIMEOUT_SECONDS = 20.0
MAX_JSON_BYTES = 1_000_000
MAX_TEXT_BYTES = 250_000
UNAVAILABLE_STATUSES = frozenset({401, 403, 404, 410, 429, 451})


class SourceUnavailableError(Exception):
    """The source is gated/unavailable (rate limit, login wall, removed, blocked, no token)."""

    def __init__(self, message: str, *, metadata: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.metadata = metadata or {}


class SourceFetchError(Exception):
    """A network/parse/engine failure prevented retrieving the source."""

    def __init__(
        self, message: str, *, code: str = "fetch_error", metadata: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.metadata = metadata or {}


@dataclass
class BrowserPage:
    """Snapshot returned by the browser-rendered research path."""

    url: str
    final_url: str
    title: str
    text: str
    html: str = ""
    challenge_detected: bool = False
    challenge_kind: str | None = None
    challenge_signals: tuple[str, ...] = ()


BrowserFetcher = Callable[[str], Awaitable[BrowserPage]]


@dataclass
class ResearchContext:
    """I/O context shared by adapters for one research run."""

    settings: Settings
    http_transport: httpx.AsyncBaseTransport | None = None
    browser_fetch: BrowserFetcher | None = None
    clock: Callable[[], datetime] = field(
        default=lambda: datetime.now(timezone.utc)
    )

    def now_iso(self) -> str:
        return self.clock().astimezone(timezone.utc).isoformat()

    @property
    def max_content_chars(self) -> int:
        return int(self.settings.task_page_text_limit)

    async def browser(self, url: str) -> BrowserPage:
        if self.browser_fetch is None:
            raise SourceUnavailableError(
                "browser-based research path is not available for this task"
            )
        return await self.browser_fetch(url)


class SourceAdapter(Protocol):
    name: str
    source: str
    method: str
    access_constraints: str
    requires_token: bool

    def supports(self, url: str) -> bool:  # pragma: no cover - protocol declaration
        ...

    async def fetch(self, url: str, ctx: ResearchContext) -> Any:  # pragma: no cover
        ...


def safe_error_text(exc: BaseException) -> str:
    """Short, redacted description of an adapter/engine failure."""

    from meridian.core.redaction import redact

    code = getattr(exc, "code", None)
    message = str(exc)
    text = f"{code}: {message}" if code else f"{exc.__class__.__name__}: {message}"
    return redact(" ".join(text.split()))[:400]


def map_browser_error(exc: BaseException) -> Exception:
    """Map a browser/engine exception consistently across adapters."""

    if isinstance(exc, (SourceUnavailableError, SourceFetchError)):
        return exc
    code = str(getattr(exc, "code", "fetch_error") or "fetch_error")
    message = safe_error_text(exc)
    if code == "invalid_url":
        return SourceUnavailableError(
            f"BLOCKED by URL policy: {message}", metadata={"code": code}
        )
    if code == "challenge":
        return SourceUnavailableError(
            f"access challenge detected: {message}", metadata={"code": code}
        )
    return SourceFetchError(message, code=code)


def http_error(
    source: str,
    status: int,
    body: str = "",
    *,
    hint: str = "",
    headers: httpx.Headers | None = None,
) -> Exception:
    """Map an HTTP status to the right honest outcome (unavailable vs failed)."""

    from meridian.core.redaction import redact

    snippet = redact(" ".join(str(body or "").split()))[:140]
    if status in UNAVAILABLE_STATUSES:
        parts = [f"{source} returned HTTP {status} (source unavailable/gated)"]
        if hint:
            parts.append(hint)
        if headers is not None and headers.get("x-ratelimit-remaining") == "0":
            parts.append("rate limit exhausted")
        if snippet and status not in (404,):
            parts.append(snippet)
        return SourceUnavailableError("; ".join(parts), metadata={"http_status": status})
    message = f"{source} returned HTTP {status}"
    if snippet:
        message += f": {snippet}"
    return SourceFetchError(message, code="http_error", metadata={"http_status": status})


async def bounded_request(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_bytes: int = MAX_TEXT_BYTES,
) -> tuple[int, httpx.Headers, bytes]:
    """GET a URL and read at most `max_bytes` of the body (bounded memory use)."""

    async with client.stream("GET", url, headers=headers or {}) as response:
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            if total >= max_bytes:
                break
            take = min(len(chunk), max_bytes - total)
            if take > 0:
                chunks.append(chunk[:take])
                total += take
            if total >= max_bytes:
                break
        return response.status_code, response.headers, b"".join(chunks)


async def get_text(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_bytes: int = MAX_TEXT_BYTES,
) -> tuple[int, httpx.Headers, str]:
    status, response_headers, body = await bounded_request(
        client, url, headers=headers, max_bytes=max_bytes
    )
    return status, response_headers, body.decode("utf-8", errors="replace")


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    source: str,
    headers: dict[str, str] | None = None,
    hint: str = "",
    max_bytes: int = MAX_JSON_BYTES,
    non_json_is_unavailable: bool = False,
) -> Any:
    status, response_headers, body = await bounded_request(
        client, url, headers=headers, max_bytes=max_bytes
    )
    text = body.decode("utf-8", errors="replace")
    if status != 200:
        raise http_error(source, status, text, hint=hint, headers=response_headers)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        from meridian.core.redaction import redact

        if non_json_is_unavailable:
            raise SourceUnavailableError(
                f"{source} returned a non-JSON response (likely blocked or gated)",
                metadata={"http_status": status},
            ) from exc
        raise SourceFetchError(
            f"{source} returned invalid JSON: {redact(text)[:120]}", code="invalid_response"
        ) from exc


async def _validate_redirect_hop(response: httpx.Response) -> None:
    """Block 3xx redirects pointing to non-public/private/loopback/metadata targets."""
    if not response.is_redirect:
        return
    location = response.headers.get("location")
    if not location:
        return
    target = str(response.request.url.join(location))
    from meridian.ai.schemas import validate_public_url

    try:
        validate_public_url(target)
    except ValueError as exc:
        raise SourceUnavailableError(
            f"BLOCKED redirect target by URL policy: {exc}",
            metadata={"code": "invalid_url", "http_status": response.status_code},
        ) from exc


def make_client(ctx: ResearchContext) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=float(ctx.settings.research_http_timeout_seconds),
        transport=ctx.http_transport,
        follow_redirects=True,
        event_hooks={"response": [_validate_redirect_hop]},
        headers={"User-Agent": USER_AGENT},
    )


async def cancel_safe(coro: Awaitable[Any]) -> Any:
    """Await helper used by tests/callers; re-raises cancellation untouched."""

    try:
        return await coro
    except asyncio.CancelledError:
        raise
