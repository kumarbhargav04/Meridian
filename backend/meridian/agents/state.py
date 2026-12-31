"""JSON-serializable state shared between LangGraph nodes (checkpointed to SQLite)."""

from __future__ import annotations

from typing import Any, TypedDict


class ResearchState(TypedDict, total=False):
    task_id: str
    prompt: str
    title: str
    # intent
    intent: str
    refined_question: str
    key_questions: list[str]
    # planning / risk
    plan: list[dict[str, Any]]
    risk_level: str
    risk_reasons: list[str]
    requires_approval: bool
    approval_decision: str | None  # "approved" | "rejected" | None
    # research loop
    selected_sites: list[dict[str, Any]]
    pending_sites: list[dict[str, Any]]
    visited: list[dict[str, Any]]
    research_results: list[dict[str, Any]]
    round_attempted: int
    round_fetched: int
    extracted_urls: list[str]
    extraction_errors: list[str]
    output_schema: dict[str, Any] | None  # LLM-generated task extraction schema payload
    claims: list[dict[str, Any]]
    records: list[dict[str, Any]]
    verifications: list[dict[str, Any]]
    result_records: list[dict[str, Any]]
    verification_summary: dict[str, Any]
    unavailable_sources: list[dict[str, Any]]
    duplicates: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    recovery_attempts: int
    # outcome
    status: str
    error: str | None
    report_markdown: str | None
    report: dict[str, Any] | None
