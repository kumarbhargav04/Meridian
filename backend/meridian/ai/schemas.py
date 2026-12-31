"""Strict Pydantic schemas for every structured LLM output (unknown fields rejected)."""

from __future__ import annotations

import ipaddress
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def validate_syntax_url(value: str) -> str:
    """Scheme/host/credential checks that apply to every URL proposed by the LLM."""
    url = value.strip()
    if not url or len(url) > 2048:
        raise ValueError("URL is empty or too long")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("only http/https URLs are allowed")
    if not parts.hostname:
        raise ValueError("URL has no host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs with credentials are not allowed")
    host = parts.hostname.lower().rstrip(".")
    if host in ("metadata.google.internal", "metadata.goog") or host.endswith(".internal"):
        raise ValueError("metadata hosts are not allowed")
    return url


def validate_public_url(value: str) -> str:
    """Stricter policy for normal use: reject local/private targets as well.

    The browser engine independently enforces the full SSRF policy (DNS resolution
    etc.) at navigation time; this rejects disallowed URLs before they are stored.
    """
    url = validate_syntax_url(value)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if host in ("localhost", "metadata.google.internal", "metadata.goog") or host.endswith(
        (".localhost", ".internal", ".local")
    ):
        raise ValueError("local/internal hosts are not allowed")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified
    ):
        raise ValueError("private/loopback IP addresses are not allowed")
    return url


class IntentOut(StrictModel):
    intent: str = Field(min_length=3, max_length=1000)
    refined_question: str = Field(min_length=3, max_length=1000)
    key_questions: list[str] = Field(min_length=1, max_length=6)


class PlanStep(StrictModel):
    step: str = Field(min_length=3, max_length=500)
    purpose: str = Field(min_length=3, max_length=500)


class PlanOut(StrictModel):
    steps: list[PlanStep] = Field(min_length=1, max_length=8)


class RiskOut(StrictModel):
    risk_level: Literal["low", "medium", "high"]
    reasons: list[str] = Field(default_factory=list, max_length=6)
    requires_approval: bool


class SiteChoice(StrictModel):
    url: str = Field(min_length=8, max_length=2048)
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return validate_syntax_url(value)


class SiteSelectionOut(StrictModel):
    sites: list[SiteChoice] = Field(min_length=1, max_length=6)


class RecoveryOut(StrictModel):
    next_url: str | None = None
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("next_url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_syntax_url(value)


# Phase 6: task-specific extraction schema + structured extraction output live in
# `meridian.extraction.models`; re-exported here for backwards-compatible imports.
from meridian.extraction.models import (  # noqa: E402
    ExtractedEvidence,
    ExtractedRecord,
    ExtractionOut,
    FieldSpec,
    TaskSchemaOut,
)

__all__ = [
    "ExtractedEvidence",
    "ExtractedRecord",
    "ExtractionOut",
    "FieldSpec",
    "IntentOut",
    "PlanOut",
    "PlanStep",
    "RecoveryOut",
    "RiskOut",
    "SiteChoice",
    "SiteSelectionOut",
    "StrictModel",
    "TaskSchemaOut",
    "validate_public_url",
    "validate_syntax_url",
]
