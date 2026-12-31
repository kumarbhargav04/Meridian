"""Shared normalized research result model (Phase 5).

Every source adapter (general web, GitHub, YouTube, Reddit, X) returns the same
`ResearchResult` shape so downstream extraction, verification, reporting and the API
do not depend on which platform a piece of evidence came from.

Required normalized fields (see docs/PHASE_PLAN.md Phase 5):
`source`, `url`, `title`, `snippet`, `content`, `retrieved_at`, `adapter`, `evidence`.

Availability is explicit and never faked:
- `status="ok"` — the adapter actually retrieved content.
- `status="source_unavailable"` — the source is gated, rate-limited, removed, blocked by
  policy or requires credentials we do not have. No content is invented.
- `status="failed"` — a network/parse/engine failure prevented retrieval.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_TITLE_CHARS = 500
MAX_SNIPPET_CHARS = 600
MAX_EVIDENCE_CHARS = 4000
MAX_ERROR_CHARS = 1000

ResultStatus = Literal["ok", "source_unavailable", "failed"]
EvidenceKind = Literal["page_text", "api_record", "readme", "post", "comment", "description"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def collapse_ws(text: str) -> str:
    return " ".join(str(text or "").split())


class Evidence(BaseModel):
    """A verbatim supporting excerpt attached to a normalized research result."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_EVIDENCE_CHARS)
    source_url: str = Field(min_length=8, max_length=2048)
    kind: EvidenceKind = "page_text"
    retrieved_at: str = Field(min_length=10, max_length=64)


class ResearchResult(BaseModel):
    """Normalized result shared by every source adapter."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=32)
    adapter: str = Field(min_length=1, max_length=32)
    url: str = Field(min_length=8, max_length=2048)
    canonical_url: str | None = Field(default=None, max_length=2048)
    title: str = Field(default="", max_length=MAX_TITLE_CHARS)
    snippet: str = Field(default="", max_length=MAX_SNIPPET_CHARS)
    content: str = Field(default="", max_length=500_000)
    retrieved_at: str = Field(min_length=10, max_length=64)
    evidence: list[Evidence] = Field(default_factory=list, max_length=25)
    status: ResultStatus = "ok"
    error: str | None = Field(default=None, max_length=MAX_ERROR_CHARS)
    metadata: dict[str, Any] = Field(default_factory=dict)
    content_hash: str | None = Field(default=None, max_length=64)
    http_status: int | None = None

    @property
    def availability(self) -> str:
        return {"ok": "available", "source_unavailable": "source_unavailable", "failed": "failed"}[
            self.status
        ]

    @property
    def display_status(self) -> str:
        return {
            "ok": "Available",
            "source_unavailable": "Source Unavailable",
            "failed": "Failed",
        }[self.status]


def make_evidence(
    text: str, *, source_url: str, retrieved_at: str, kind: EvidenceKind = "page_text"
) -> Evidence | None:
    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    return Evidence(
        text=cleaned[:MAX_EVIDENCE_CHARS],
        source_url=source_url[:2048],
        kind=kind,
        retrieved_at=retrieved_at,
    )


def ok_result(
    *,
    adapter: str,
    source: str,
    url: str,
    retrieved_at: str,
    title: str = "",
    content: str = "",
    snippet: str | None = None,
    canonical_url: str | None = None,
    evidence: list[Evidence] | None = None,
    metadata: dict[str, Any] | None = None,
    http_status: int | None = 200,
) -> ResearchResult:
    clean_content = str(content or "").strip()
    clean_title = collapse_ws(title)[:MAX_TITLE_CHARS]
    if snippet is None:
        snippet = collapse_ws(clean_content)[:MAX_SNIPPET_CHARS]
    clean_snippet = collapse_ws(snippet)[:MAX_SNIPPET_CHARS]
    digest = hashlib.sha256(clean_content.encode("utf-8")).hexdigest() if clean_content else None
    items = [item for item in (evidence or []) if item is not None]
    return ResearchResult(
        source=source,
        adapter=adapter,
        url=url[:2048],
        canonical_url=canonical_url[:2048] if canonical_url else None,
        title=clean_title,
        snippet=clean_snippet,
        content=clean_content,
        retrieved_at=retrieved_at,
        evidence=items,
        status="ok",
        error=None,
        metadata=metadata or {},
        content_hash=digest,
        http_status=http_status,
    )


def unavailable_result(
    *,
    adapter: str,
    source: str,
    url: str,
    retrieved_at: str,
    reason: str,
    metadata: dict[str, Any] | None = None,
    http_status: int | None = None,
) -> ResearchResult:
    message = collapse_ws(reason) or "source unavailable"
    if not message.lower().startswith("source unavailable"):
        message = f"Source Unavailable: {message}"
    return ResearchResult(
        source=source,
        adapter=adapter,
        url=url[:2048],
        title="",
        snippet="",
        content="",
        retrieved_at=retrieved_at,
        evidence=[],
        status="source_unavailable",
        error=message[:MAX_ERROR_CHARS],
        metadata=metadata or {},
        content_hash=None,
        http_status=http_status,
    )


def failed_result(
    *,
    adapter: str,
    source: str,
    url: str,
    retrieved_at: str,
    error: str,
    metadata: dict[str, Any] | None = None,
    http_status: int | None = None,
) -> ResearchResult:
    message = collapse_ws(error) or "research fetch failed"
    return ResearchResult(
        source=source,
        adapter=adapter,
        url=url[:2048],
        title="",
        snippet="",
        content="",
        retrieved_at=retrieved_at,
        evidence=[],
        status="failed",
        error=message[:MAX_ERROR_CHARS],
        metadata=metadata or {},
        content_hash=None,
        http_status=http_status,
    )
