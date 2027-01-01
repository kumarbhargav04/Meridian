"""LangGraph research pipeline: intent → plan → risk → (approval) → sites → observe
→ extract → verify → validate → (recovery) → report → completion.

All nodes are async, bounded by `TASK_NODE_TIMEOUT_SECONDS`, and checkpointed to SQLite
by the runner (thread_id = task id). Node closures capture a `ResearchDeps` object which
holds I/O dependencies (LLM client, browser engine, DB, event hub), keeping the graph
state itself JSON-serializable.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from meridian.agents.control import RunControl, TaskExecutionError, TaskPaused
from meridian.agents.state import ResearchState
from meridian.ai import prompts
from meridian.ai.errors import LLMError
from meridian.ai.nim_client import NimClient
from meridian.ai.schemas import (
    IntentOut,
    PlanOut,
    RecoveryOut,
    RiskOut,
    SiteSelectionOut,
    validate_public_url,
    validate_syntax_url,
)
from meridian.browser.challenge import CHALLENGE_SNAPSHOT_SCRIPT, detect_challenge
from meridian.api.routes_settings import effective_verification_settings
from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.core.redaction import redact
from meridian.extraction import (
    ExtractionOut,
    TaskSchemaOut,
    build_schema_payload,
)
from meridian.extraction.pipeline import build_records_and_claims, failure_record_and_claim
from meridian.extraction.schema import schema_from_payload
from meridian.research import (
    AdapterRegistry,
    BrowserPage,
    ResearchContext,
    ResearchResult,
    SourceUnavailableError,
    build_registry,
)
from meridian.tasks import repository as repo
from meridian.tasks.events import TaskEventHub
from meridian.verification import verify_extraction

logger = get_logger(__name__)


def safe_error(exc: BaseException) -> str:
    if isinstance(exc, LLMError):
        return redact(f"{exc.code}: {exc.message}")[:400]
    if isinstance(exc, TaskExecutionError):
        return redact(str(exc))[:400]
    return redact(f"{exc.__class__.__name__}: {exc}")[:400]


@dataclass
class ResearchDeps:
    settings: Settings
    session_factory: Any
    nim: NimClient
    hub: TaskEventHub
    control: RunControl
    browser: Any | None = None
    browser_provider: Callable[[], Any | None] | None = None
    allow_private_urls: bool = False
    # Phase 5: adapter registry + injectable HTTP transport for deterministic tests.
    research_registry: AdapterRegistry | None = None
    http_transport: Any = None
    browser_session_id: str | None = field(default=None, init=False)

    def emit(self, task_id: str, event_type: str, phase: str | None, payload: dict[str, Any] | None = None) -> None:
        try:
            event = repo.add_event(self.session_factory, task_id, event_type, phase=phase, payload=payload)
            self.hub.publish(event)
        except Exception:  # noqa: BLE001 - event emission must never abort a task
            logger.exception("task_event_emit_failed", extra=log_extra(task_id=task_id, type=event_type))

    def before_node(self, name: str) -> None:
        if self.control.cancel_requested:
            raise asyncio.CancelledError()
        if self.control.pause_requested:
            raise TaskPaused(name)

    def check_site_url(self, url: str) -> str:
        if self.allow_private_urls:
            return validate_syntax_url(url)
        return validate_public_url(url)

    async def get_browser(self) -> tuple[Any, str]:
        if self.browser_session_id is not None:
            assert self.browser is not None
            return self.browser, self.browser_session_id
        browser = self.browser if self.browser is not None else (
            self.browser_provider() if self.browser_provider is not None else None
        )
        if browser is None:
            raise TaskExecutionError("Rust browser engine is not available")
        stealth = bool(
            repo.get_setting_value(self.session_factory, "browser.stealth_compatibility_mode", False)
        )
        try:
            session = await browser.create_session(
                headless=True, stealth_compatibility_mode=stealth, timeout=60.0
            )
        except Exception as exc:  # noqa: BLE001
            raise TaskExecutionError(f"could not start browser session: {safe_error(exc)}") from exc
        self.browser = browser
        self.browser_session_id = str(session["session_id"])
        logger.info(
            "task_browser_session_started",
            extra=log_extra(session_id=self.browser_session_id, stealth=stealth),
        )
        return browser, self.browser_session_id

    async def close_browser(self) -> None:
        if self.browser is None or self.browser_session_id is None:
            return
        session_id, browser = self.browser_session_id, self.browser
        self.browser_session_id = None
        try:
            await browser.close_session(session_id, timeout=20.0)
        except Exception:  # noqa: BLE001 - cleanup is best effort
            logger.warning("task_browser_session_close_failed", extra=log_extra(session_id=session_id))

    def get_research_registry(self) -> AdapterRegistry:
        if self.research_registry is None:
            self.research_registry = build_registry()
        return self.research_registry

    async def browser_fetch(self, url: str) -> BrowserPage:
        """Browser-rendered research path (GeneralWebAdapter / YouTube watch pages).

        Opens the page in the task's real Chromium session, reads the rendered DOM snapshot
        and runs deterministic challenge detection. Never solves or bypasses a challenge:
        detected challenges are returned as `challenge_detected=True` so the adapter reports
        the source as unavailable.
        """
        browser, session_id = await self.get_browser()
        page = await browser.new_page(session_id, url=url, wait_until="load", timeout=75.0)
        page_id = page["page_id"]
        try:
            snapshot = await browser.evaluate(
                session_id, page_id, CHALLENGE_SNAPSHOT_SCRIPT, timeout=30.0
            )
            if not isinstance(snapshot, dict):
                raise TaskExecutionError("browser returned an unexpected page snapshot")
            final_url = str(snapshot.get("url") or page.get("url") or url)
            # Re-validate the final URL after redirects: a public page must not redirect the
            # browser into loopback/private/metadata hosts (engine policy also enforces this).
            try:
                self.check_site_url(final_url)
            except ValueError as exc:
                raise SourceUnavailableError(
                    f"BLOCKED by URL policy after redirect: {exc}",
                    metadata={"code": "invalid_url", "final_url": final_url},
                ) from exc
            title = str(snapshot.get("title") or page.get("title") or "")
            text = str(snapshot.get("text") or "")
            html = str(snapshot.get("html") or "")
            detection = detect_challenge(
                url=final_url,
                title=title,
                text=text,
                html=html,
                challenge_dom=bool(snapshot.get("challenge_dom")),
            )
            return BrowserPage(
                url=url,
                final_url=final_url,
                title=title,
                text=text,
                html=html,
                challenge_detected=detection.detected,
                challenge_kind=detection.kind,
                challenge_signals=detection.signals,
            )
        finally:
            try:
                await browser.close_page(session_id, page_id, timeout=10.0)
            except Exception:  # noqa: BLE001 - closing a tab is best effort
                pass

    async def research_url(self, url: str) -> ResearchResult:
        """Run the routed source adapter for one URL and return a normalized result."""
        registry = self.get_research_registry()
        ctx = ResearchContext(
            settings=self.settings,
            http_transport=self.http_transport,
            browser_fetch=self.browser_fetch,
        )
        return await registry.research(url, ctx)


def _node(deps: ResearchDeps, name: str):
    def decorator(fn):
        @functools.wraps(fn)
        async def wrapped(state: ResearchState) -> dict[str, Any]:
            task_id = state["task_id"]
            deps.before_node(name)
            deps.emit(task_id, "node.started", name, {"node": name})
            repo.update_task(deps.session_factory, task_id, current_phase=name, status=repo.STATUS_RUNNING)
            try:
                result = await asyncio.wait_for(
                    fn(state), timeout=deps.settings.task_node_timeout_seconds
                )
            except (TaskPaused, asyncio.CancelledError, GraphBubbleUp):
                raise
            except Exception as exc:  # noqa: BLE001 - emit then let the runner fail the task
                deps.emit(task_id, "node.failed", name, {"node": name, "error": safe_error(exc)})
                raise
            deps.emit(task_id, "node.completed", name, {"node": name})
            return result or {}

        return wrapped

    return decorator


def build_graph(deps: ResearchDeps, checkpointer: Any):
    settings = deps.settings

    @_node(deps, "intent")
    async def intent(state: ResearchState) -> dict[str, Any]:
        out, _ = await deps.nim.complete_json(
            state["task_id"], "intent", prompts.intent_messages(state["prompt"]), IntentOut
        )
        deps.emit(
            state["task_id"],
            "intent.analyzed",
            "intent",
            {"intent": out.intent, "refined_question": out.refined_question,
             "key_questions": out.key_questions},
        )
        return {
            "intent": out.intent,
            "refined_question": out.refined_question,
            "key_questions": out.key_questions,
        }

    @_node(deps, "planning")
    async def planning(state: ResearchState) -> dict[str, Any]:
        out, _ = await deps.nim.complete_json(
            state["task_id"],
            "plan",
            prompts.plan_messages(state["refined_question"], state.get("key_questions", [])),
            PlanOut,
        )
        plan = [step.model_dump() for step in out.steps]
        saved = repo.save_plan(deps.session_factory, state["task_id"], {"steps": plan})
        deps.emit(state["task_id"], "plan.created", "planning", {"version": saved["version"], "steps": plan})
        return {"plan": plan}

    @_node(deps, "risk_assessment")
    async def risk_assessment(state: ResearchState) -> dict[str, Any]:
        out, _ = await deps.nim.complete_json(
            state["task_id"],
            "risk",
            prompts.risk_messages(
                state["refined_question"], [s.get("step", "") for s in state.get("plan", [])]
            ),
            RiskOut,
        )
        requires = bool(out.requires_approval or out.risk_level == "high")
        repo.update_task(deps.session_factory, state["task_id"], risk_level=out.risk_level)
        deps.emit(
            state["task_id"],
            "risk.assessed",
            "risk_assessment",
            {"risk_level": out.risk_level, "reasons": out.reasons, "requires_approval": requires},
        )
        return {
            "risk_level": out.risk_level,
            "risk_reasons": out.reasons,
            "requires_approval": requires,
        }

    @_node(deps, "approval")
    async def approval(state: ResearchState) -> dict[str, Any]:
        """Pause on `interrupt()` until a human approves or rejects the action.

        The decision is recorded in the `approvals` table by the API endpoint. Resuming
        with `Command(resume=...)` re-runs this node; on the re-run the decided row is
        read from the database, so no decision can be lost or invented by a resume value.
        """
        task_id = state["task_id"]
        if not state.get("requires_approval"):
            return {"status": "running"}
        latest = repo.get_latest_approval(deps.session_factory, task_id, action_type="browse_research")
        if latest is None:
            latest = repo.create_approval(
                deps.session_factory,
                task_id,
                action_type="browse_research",
                description=(
                    "Approve opening web pages for: "
                    f"{state.get('refined_question', state['prompt'])[:300]} "
                    f"(risk level: {state.get('risk_level', 'high')}; "
                    f"reasons: {'; '.join(state.get('risk_reasons', []))[:300]})"
                ),
                risk_level=state.get("risk_level", "high"),
                payload={
                    "prompt": state["prompt"],
                    "risk_reasons": state.get("risk_reasons", []),
                    "plan": state.get("plan", []),
                },
            )
            deps.emit(
                task_id, "approval.requested", "approval",
                {"approval_id": latest["id"], "description": latest["description"],
                 "risk_level": latest["risk_level"]},
            )
        if latest["status"] == "pending":
            interrupt(
                {
                    "approval_id": latest["id"],
                    "action_type": latest["action_type"],
                    "description": latest["description"],
                    "risk_level": latest["risk_level"],
                }
            )
            # Only reached if the graph was resumed without the API recording a decision.
            # Fail closed: the `approvals` row is the sole source of truth for a decision,
            # so a resume payload alone can never approve an action.
            current = repo.get_approval(deps.session_factory, latest["id"]) or latest
            if current["status"] == "pending":
                current = repo.decide_approval(
                    deps.session_factory,
                    latest["id"],
                    approved=False,
                    reason="graph resumed without a recorded approval decision",
                    decided_by="system",
                ) or current
            latest = current
        approved = latest["status"] == "approved"
        deps.emit(
            task_id, "approval.decided", "approval",
            {"approval_id": latest["id"], "decision": "approved" if approved else "rejected",
             "reason": latest.get("reason")},
        )
        if approved:
            return {"approval_decision": "approved", "status": "running"}
        return {"approval_decision": "rejected", "status": "rejected"}

    def after_approval(state: ResearchState) -> str:
        if state.get("approval_decision") == "rejected":
            return "completion"
        if state.get("status") == "awaiting_approval":
            return END
        return "website_selection"

    @_node(deps, "website_selection")
    async def website_selection(state: ResearchState) -> dict[str, Any]:
        out, _ = await deps.nim.complete_json(
            state["task_id"],
            "sites",
            prompts.site_messages(
                state["refined_question"], state.get("key_questions", []), settings.task_max_sites
            ),
            SiteSelectionOut,
        )
        chosen: list[dict[str, Any]] = []
        seen: set[str] = set()
        for site in out.sites:
            try:
                url = deps.check_site_url(site.url)
            except ValueError as exc:
                deps.emit(state["task_id"], "site.rejected", "website_selection",
                          {"url": site.url, "reason": str(exc)})
                continue
            if url in seen:
                continue
            seen.add(url)
            chosen.append({"url": url, "reason": site.reason})
            if len(chosen) >= settings.task_max_sites:
                break
        if not chosen:
            raise TaskExecutionError("the planner did not propose any allowed website")
        deps.emit(state["task_id"], "sites.selected", "website_selection", {"sites": chosen})
        return {"selected_sites": chosen, "pending_sites": chosen}

    def record_research_result(
        task_id: str, url: str, result: ResearchResult, *, phase: str
    ) -> tuple[dict[str, Any], bool]:
        """Persist + emit one normalized research result (shared by research/observation)."""
        if result.status == "ok":
            final_url = result.canonical_url or result.url or url
            text = str(result.content or "")
            title = (result.title or "")[:500]
            content_hash = result.content_hash or hashlib.sha256(text.encode("utf-8")).hexdigest()
            snippet = result.snippet or ""
            record: dict[str, Any] = {
                "url": url,
                "final_url": final_url,
                "title": title,
                "text": text,
                "text_length": len(text),
                "content_hash": content_hash,
                "status": "loaded",
                "error": None,
                "adapter": result.adapter,
                "source": result.source,
                "snippet": snippet,
                "retrieved_at": result.retrieved_at,
                "evidence_count": len(result.evidence),
            }
            repo.add_visited_page(
                deps.session_factory,
                task_id,
                url=url,
                final_url=final_url,
                title=title,
                status="loaded",
                text_excerpt=text[:2000],
                text_length=len(text),
                content_hash=content_hash,
                error=None,
                source_adapter=result.adapter,
                source=result.source,
                snippet=snippet[:2000] if snippet else None,
            )
            deps.emit(
                task_id,
                "page.fetched",
                phase,
                {
                    "url": url,
                    "final_url": final_url,
                    "title": title,
                    "chars": len(text),
                    "adapter": result.adapter,
                    "source": result.source,
                },
            )
            deps.emit(
                task_id,
                "research.result",
                phase,
                {
                    "url": url,
                    "canonical_url": result.canonical_url,
                    "adapter": result.adapter,
                    "source": result.source,
                    "status": "ok",
                    "display_status": result.display_status,
                    "title": title,
                    "snippet": snippet,
                    "content_hash": content_hash,
                    "evidence_count": len(result.evidence),
                    "http_status": result.http_status,
                    "retrieved_at": result.retrieved_at,
                },
            )
            return record, True

        message = result.error or (
            "Source Unavailable" if result.status == "source_unavailable" else "fetch failed"
        )
        blocked_by_policy = result.metadata.get("code") == "invalid_url" or "BLOCKED" in message
        if result.status == "source_unavailable":
            status = "blocked" if blocked_by_policy else "source_unavailable"
        else:
            status = "failed"
        record = {
            "url": url,
            "final_url": None,
            "title": "",
            "text": "",
            "text_length": 0,
            "content_hash": None,
            "status": status,
            "error": message,
            "adapter": result.adapter,
            "source": result.source,
            "snippet": "",
            "retrieved_at": result.retrieved_at,
            "evidence_count": 0,
        }
        repo.add_visited_page(
            deps.session_factory,
            task_id,
            url=url,
            final_url=None,
            title=None,
            status=status,
            text_excerpt=None,
            text_length=0,
            content_hash=None,
            error=message,
            source_adapter=result.adapter,
            source=result.source,
            snippet=None,
        )
        code = result.metadata.get("code") or (
            "source_unavailable" if result.status == "source_unavailable" else "fetch_error"
        )
        deps.emit(
            task_id,
            "page.failed",
            phase,
            {
                "url": url,
                "code": code,
                "message": message,
                "adapter": result.adapter,
                "source": result.source,
            },
        )
        deps.emit(
            task_id,
            "research.result",
            phase,
            {
                "url": url,
                "canonical_url": None,
                "adapter": result.adapter,
                "source": result.source,
                "status": result.status,
                "display_status": result.display_status,
                "title": "",
                "snippet": "",
                "content_hash": None,
                "evidence_count": 0,
                "http_status": result.http_status,
                "retrieved_at": result.retrieved_at,
                "error": message,
            },
        )
        if result.status == "source_unavailable":
            deps.emit(
                task_id,
                "source.unavailable",
                phase,
                {
                    "url": url,
                    "source": result.source,
                    "adapter": result.adapter,
                    "status": "source_unavailable",
                    "display_status": "Source Unavailable",
                    "reason": message,
                    "http_status": result.http_status,
                },
            )
        return record, False

    @_node(deps, "research")
    async def research(state: ResearchState) -> dict[str, Any]:
        """Research execution node: run platform adapters (GitHub/YouTube/Reddit/X).

        General websites are deferred to the `observation` node, which runs the
        browser-rendered general web adapter. Every adapter returns the same normalized
        `ResearchResult`; gated/unavailable sources become explicit Source Unavailable
        records instead of fabricated content.
        """
        task_id = state["task_id"]
        pending = list(state.get("pending_sites") or [])
        visited = list(state.get("visited") or [])
        results = list(state.get("research_results") or [])
        errors = list(state.get("extraction_errors") or [])
        already = {page["url"] for page in visited}
        seen_final = {page.get("final_url") for page in visited if page.get("final_url")}
        registry = deps.get_research_registry()
        remaining: list[dict[str, Any]] = []
        attempted = 0
        fetched = 0
        latest_title: str | None = None
        for site in pending:
            url = str(site.get("url", ""))
            if not url or url in already or url in seen_final:
                continue
            adapter = registry.adapter_for(url)
            if adapter is registry.fallback:
                remaining.append(site)
                continue
            already.add(url)
            attempted += 1
            deps.emit(
                task_id,
                "page.fetching",
                "research",
                {
                    "url": url,
                    "adapter": adapter.name,
                    "source": adapter.source,
                    "method": adapter.method,
                },
            )
            result = await deps.research_url(url)
            results.append(result.model_dump())
            record, loaded = record_research_result(task_id, url, result, phase="research")
            visited.append(record)
            if record.get("final_url"):
                seen_final.add(record["final_url"])
            if loaded:
                fetched += 1
                if record.get("title"):
                    latest_title = record["title"]
            elif record.get("error"):
                errors.append(f"{url}: {record['error']}")
        update: dict[str, Any] = {
            "visited": visited,
            "research_results": results,
            "pending_sites": remaining,
            "extraction_errors": errors,
            "round_attempted": attempted,
            "round_fetched": fetched,
        }
        if latest_title and not state.get("title"):
            update["title"] = latest_title
        return update

    @_node(deps, "observation")
    async def observation(state: ResearchState) -> dict[str, Any]:
        """Browser observation node: run the browser-rendered general web path for the
        remaining pending sites and finalize this research round's observations."""
        task_id = state["task_id"]
        pending = list(state.get("pending_sites") or [])
        visited = list(state.get("visited") or [])
        results = list(state.get("research_results") or [])
        errors = list(state.get("extraction_errors") or [])
        already = {page["url"] for page in visited}
        seen_final = {page.get("final_url") for page in visited if page.get("final_url")}
        attempted = int(state.get("round_attempted") or 0)
        fetched = int(state.get("round_fetched") or 0)
        latest_title: str | None = None
        for site in pending:
            url = str(site.get("url", ""))
            if not url or url in already or url in seen_final:
                continue
            already.add(url)
            attempted += 1
            adapter = deps.get_research_registry().adapter_for(url)
            deps.emit(
                task_id,
                "page.fetching",
                "observation",
                {
                    "url": url,
                    "adapter": adapter.name,
                    "source": adapter.source,
                    "method": adapter.method,
                },
            )
            result = await deps.research_url(url)
            results.append(result.model_dump())
            record, loaded = record_research_result(task_id, url, result, phase="observation")
            visited.append(record)
            if record.get("final_url"):
                seen_final.add(record["final_url"])
            if loaded:
                fetched += 1
                if record.get("title"):
                    latest_title = record["title"]
            elif record.get("error"):
                errors.append(f"{url}: {record['error']}")
        if attempted and fetched == 0:
            raise TaskExecutionError(
                "no page could be fetched: " + "; ".join(errors[-3:] or ["unknown fetch error"])
            )
        if pending or attempted:
            update: dict[str, Any] = {
                "visited": visited,
                "research_results": results,
                "pending_sites": [],
                "extraction_errors": errors,
                "round_attempted": 0,
                "round_fetched": 0,
            }
            if latest_title and not state.get("title"):
                update["title"] = latest_title
            return update
        return {}

    @_node(deps, "extraction")
    async def extraction(state: ResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        visited = list(state.get("visited") or [])
        already = set(state.get("extracted_urls") or [])
        extracted_urls = list(already)
        claims = list(state.get("claims") or [])
        records = list(state.get("records") or [])
        errors = list(state.get("extraction_errors") or [])
        pages = [page for page in visited if page.get("url") not in already]
        if not pages:
            return {
                "extracted_urls": extracted_urls,
                "claims": claims,
                "records": records,
                "extraction_errors": errors,
            }

        # 1. Generate the task-specific schema once per task via the LLM (never hardcoded).
        schema_payload = state.get("output_schema")
        schema = schema_from_payload(schema_payload)
        schema_newly_generated = False
        if schema is None:
            try:
                schema_out, _ = await deps.nim.complete_json(
                    task_id,
                    "schema",
                    prompts.schema_messages(
                        state["prompt"],
                        state["refined_question"],
                        list(state.get("key_questions") or []),
                    ),
                    TaskSchemaOut,
                )
            except LLMError as exc:
                message = safe_error(exc)
                errors.append(f"schema: {message}")
                deps.emit(task_id, "schema.failed", "extraction", {"error": message})
                for page in pages:
                    url = page["url"]
                    extracted_urls.append(url)
                    if page.get("status") != "loaded" or not page.get("text"):
                        continue
                    source_url = page.get("final_url") or url
                    rec, clm = failure_record_and_claim(
                        source_url=source_url,
                        source_title=page.get("title") or "",
                        source_adapter=page.get("adapter"),
                        retrieved_at=page.get("retrieved_at"),
                        error=f"schema generation failed: {message}",
                    )
                    records.append(rec)
                    claims.append(clm)
                    deps.emit(
                        task_id,
                        "extraction.failed",
                        "extraction",
                        {"url": source_url, "error": f"schema generation failed: {message}"},
                    )
                return {
                    "extracted_urls": extracted_urls,
                    "claims": claims,
                    "records": records,
                    "extraction_errors": errors,
                    "output_schema": None,
                }
            schema = schema_out
            schema_payload = build_schema_payload(schema)
            schema_newly_generated = True
            repo.update_task(deps.session_factory, task_id, output_schema_json=schema_payload)
            deps.emit(
                task_id,
                "schema.generated",
                "extraction",
                {
                    "name": schema.name,
                    "description": schema.description,
                    "identifier_field": schema.identifier,
                    "fields": schema.field_names,
                    "generator": "llm",
                },
            )
        schema_json = json.dumps(schema.instruction_dict(), ensure_ascii=False)

        # 2. Extract structured records + evidence claims from each loaded page.
        for page in pages:
            url = page["url"]
            extracted_urls.append(url)
            if page.get("status") != "loaded" or not page.get("text"):
                continue
            source_url = page.get("final_url") or url
            source_title = page.get("title") or ""
            source_adapter = page.get("adapter")
            retrieved_at = page.get("retrieved_at") or datetime.now(timezone.utc).isoformat()
            deps.emit(task_id, "extraction.started", "extraction", {"url": source_url})
            try:
                out, _ = await deps.nim.complete_json(
                    task_id,
                    "extract",
                    prompts.extract_messages(
                        state["refined_question"],
                        source_url,
                        source_title,
                        page.get("text", ""),
                        schema_json,
                    ),
                    ExtractionOut,
                )
            except LLMError as exc:
                message = safe_error(exc)
                errors.append(f"{source_url}: {message}")
                rec, clm = failure_record_and_claim(
                    source_url=source_url,
                    source_title=source_title,
                    source_adapter=source_adapter,
                    retrieved_at=retrieved_at,
                    error=message,
                )
                records.append(rec)
                claims.append(clm)
                deps.emit(task_id, "extraction.failed", "extraction", {"url": source_url, "error": message})
                continue
            new_records, new_claims, validation_errors = build_records_and_claims(
                out=out,
                schema=schema,
                source_url=source_url,
                source_title=source_title,
                source_adapter=source_adapter,
                retrieved_at=retrieved_at,
            )
            records.extend(new_records)
            claims.extend(new_claims)
            errors.extend(validation_errors)
            for validation_error in validation_errors:
                deps.emit(
                    task_id,
                    "extraction.failed",
                    "extraction",
                    {"url": source_url, "error": validation_error},
                )
            deps.emit(
                task_id,
                "claims.extracted",
                "extraction",
                {
                    "url": source_url,
                    "count": len(new_claims),
                    "records": len(new_records),
                    "validation_errors": len(validation_errors),
                },
            )
        update: dict[str, Any] = {
            "extracted_urls": extracted_urls,
            "claims": claims,
            "records": records,
            "extraction_errors": errors,
        }
        if schema_newly_generated:
            update["output_schema"] = schema_payload
        return update

    @_node(deps, "verification")
    async def verification(state: ResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        schema = schema_from_payload(state.get("output_schema"))
        with deps.session_factory() as session:
            v_cfg = effective_verification_settings(session, deps.settings)
        outcome = verify_extraction(
            claims=list(state.get("claims") or []),
            records=list(state.get("records") or []),
            schema=schema,
            pages=list(state.get("visited") or []),
            max_age_days=v_cfg["max_age_days"],
            min_confidence=v_cfg["min_confidence"],
            allow_private_urls=deps.allow_private_urls,
        )
        results = outcome["claims"]
        summary = outcome["verification_summary"]
        deps.emit(
            task_id,
            "claims.verified",
            "verification",
            {
                "total": len(results),
                "verified": outcome["verified_count"],
                "unverified": outcome["unverified_count"],
                "partially_verified": summary["claims"]["partially_verified"],
                "conflicting_evidence": summary["claims"]["conflicting_evidence"],
                "source_unavailable": summary["claims"]["source_unavailable"],
                "extraction_failed": summary["claims"]["extraction_failed"],
                "records": summary["total_records"],
            },
        )
        return {
            "verifications": results,
            "result_records": outcome["records"],
            "verification_summary": summary,
            "unavailable_sources": outcome["unavailable_sources"],
            "duplicates": outcome["duplicates"],
            "conflicts": outcome["conflicts"],
        }

    def after_validation(state: ResearchState) -> str:
        results = state.get("verifications") or []
        verified = sum(1 for r in results if r.get("status") == "verified")
        attempts = int(state.get("recovery_attempts") or 0)
        if verified == 0 and attempts < settings.task_max_recovery_attempts:
            return "recovery"
        return "report"

    @_node(deps, "validation")
    async def validation(state: ResearchState) -> dict[str, Any]:
        results = state.get("verifications") or []
        verified = sum(1 for r in results if r.get("status") == "verified")
        deps.emit(state["task_id"], "validation.completed", "validation",
                  {"verified": verified, "total": len(results),
                   "will_recover": verified == 0
                   and int(state.get("recovery_attempts") or 0) < settings.task_max_recovery_attempts})
        return {}

    @_node(deps, "recovery")
    async def recovery(state: ResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        attempts = int(state.get("recovery_attempts") or 0) + 1
        visited = list(state.get("visited") or [])
        visited_urls = [p["url"] for p in visited]
        verified = sum(1 for r in state.get("verifications", []) if r.get("status") == "verified")
        try:
            out, _ = await deps.nim.complete_json(
                task_id,
                "recovery",
                prompts.recovery_messages(state["refined_question"], visited_urls, verified),
                RecoveryOut,
            )
        except LLMError as exc:
            deps.emit(task_id, "recovery.exhausted", "recovery", {"reason": safe_error(exc), "attempt": attempts})
            return {"recovery_attempts": attempts, "pending_sites": []}
        pending: list[dict[str, Any]] = []
        exhausted_reason = out.reason or "no further page suggested"
        if out.next_url:
            try:
                url = deps.check_site_url(out.next_url)
            except ValueError as exc:
                deps.emit(task_id, "recovery.exhausted", "recovery", {"reason": str(exc), "attempt": attempts})
                return {"recovery_attempts": attempts, "pending_sites": []}
            if url not in visited_urls:
                pending = [{"url": url, "reason": out.reason}]
            else:
                exhausted_reason = f"suggested URL was already visited: {url}"
        if pending:
            deps.emit(task_id, "recovery.planned", "recovery",
                      {"next_url": pending[0]["url"], "reason": out.reason, "attempt": attempts})
        else:
            deps.emit(task_id, "recovery.exhausted", "recovery",
                      {"reason": exhausted_reason, "attempt": attempts})
        return {"recovery_attempts": attempts, "pending_sites": pending}

    def after_recovery(state: ResearchState) -> str:
        return "research" if state.get("pending_sites") else "report"

    @_node(deps, "report")
    async def report(state: ResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        verifications = list(state.get("verifications") or [])
        visited = list(state.get("visited") or [])
        records = list(state.get("result_records") or [])
        schema_payload = state.get("output_schema")
        summary = dict(state.get("verification_summary") or {})
        schema = schema_from_payload(schema_payload)
        verified = [
            v for v in verifications if v["status"] == "verified" and not v.get("duplicate")
        ]
        unverified = [v for v in verifications if v["status"] != "verified"]
        verified_records = [r for r in records if r.get("status") == "verified"]
        unavailable_count = sum(
            1 for p in visited if p.get("status") in ("source_unavailable", "blocked")
        )
        generated_at = datetime.now(timezone.utc).isoformat()
        claim_counts = summary.get("claims") or {}
        record_counts = summary.get("records") or {}
        lines: list[str] = [
            "# Research Report",
            "",
            f"**Question:** {state.get('refined_question', state['prompt'])}",
            f"**Generated:** {generated_at}",
            f"**Task:** {state.get('title', '')}",
            "",
            "## Summary",
            f"- Verified claims: **{len(verified)}** (each backed by a verbatim quote found in the fetched page text)",
            f"- Unverified claims excluded from findings: {len(unverified)}",
            f"- Pages fetched: {sum(1 for p in visited if p.get('status') == 'loaded')} of {len(visited)} attempted",
            f"- Sources unavailable / blocked: {unavailable_count}",
        ]
        if claim_counts:
            lines.append(
                "- Verification states: "
                f"Verified {claim_counts.get('verified', 0)} · "
                f"Partially Verified {claim_counts.get('partially_verified', 0)} · "
                f"Conflicting Evidence {claim_counts.get('conflicting_evidence', 0)} · "
                f"Unverified {claim_counts.get('unverified', 0)} · "
                f"Source Unavailable {claim_counts.get('source_unavailable', 0)} · "
                f"Extraction Failed {claim_counts.get('extraction_failed', 0)}"
            )
        if schema is not None:
            lines.append(
                f"- Task extraction schema: `{schema.name}` (identifier: `{schema.identifier}`) — "
                f"fields: {', '.join(f'`{f.name}`: {f.type}' for f in schema.fields)}"
            )
        lines += ["", "## Verified findings"]
        if verified:
            for index, item in enumerate(verified, start=1):
                confidence = item.get("confidence")
                conf_text = f"{float(confidence):.2f}" if isinstance(confidence, (int, float)) else "n/a"
                lines += [
                    f"### {index}. {item['claim']}",
                    f"> {item['quote']}",
                    f"Source: {item['source_url']}",
                    f"Retrieved: {item.get('retrieved_at') or 'unknown'} · "
                    f"Confidence: {conf_text} ({item.get('uncertainty', 'unknown')} uncertainty) · "
                    f"Method: {item.get('extraction_method') or 'llm_extraction'}",
                    "",
                ]
        else:
            lines += ["No claim could be verified against the fetched page text.", ""]
        if schema is not None and verified_records:
            lines += ["## Verified records", ""]
            lines.append("| " + " | ".join(schema.field_names) + " | Status | Source |")
            lines.append("| " + " | ".join("---" for _ in schema.field_names) + " | --- | --- |")
            for record in verified_records:
                values = record.get("values") or {}
                cells = [
                    str(values.get(name, "—")).replace("|", "\\|").replace("\n", " ")
                    for name in schema.field_names
                ]
                lines.append(
                    "| " + " | ".join(cells) + f" | Verified | {record.get('source_url')} |"
                )
            lines.append("")
        if unverified:
            lines += ["## Unverified claims (not counted as findings)", ""]
            for item in unverified:
                lines.append(
                    f"- ~~{item['claim']}~~ — {item['reason']} (source: {item['source_url']})"
                )
            lines.append("")
        lines += ["## Sources visited", ""]
        for page in visited:
            label = page.get("title") or page["url"]
            if page.get("status") == "loaded":
                adapter_label = f"{page.get('adapter') or 'unknown'} ({page.get('source') or 'unknown'})"
                lines.append(
                    f"- [{label}]({page.get('final_url') or page['url']}) — loaded, "
                    f"{page.get('text_length', 0)} chars, sha256 `{(page.get('content_hash') or '')[:12]}` "
                    f"— adapter: {adapter_label}"
                )
            else:
                lines.append(f"- {page['url']} — {page.get('status')}: {page.get('error', 'error')}")
        lines += [
            "",
            "## Limitations",
            "- Findings are limited to the pages fetched during this run; the web may have changed since.",
            "- Only claims with a verbatim quote confirmed in the fetched page text are marked verified.",
            "- Platform sources use documented public APIs or browser-rendered public pages; gated or unavailable sources are reported as Source Unavailable and were not bypassed.",
            "- This report is generated deterministically from verified evidence; the LLM is never the basis for verification.",
            "",
        ]
        markdown = "\n".join(lines)
        research_results = list(state.get("research_results") or [])
        result = {
            "report_markdown": markdown,
            "generated_at": generated_at,
            "question": state.get("refined_question", ""),
            "intent": state.get("intent", ""),
            "risk_level": state.get("risk_level"),
            "verified_count": len(verified),
            "unverified_count": len(unverified),
            "claims": verifications,
            "records": records,
            "schema": schema_payload,
            "verification_summary": summary,
            "unavailable_sources": list(state.get("unavailable_sources") or []),
            "duplicates": list(state.get("duplicates") or []),
            "conflicts": list(state.get("conflicts") or []),
            "sources": [
                {"url": p["url"], "final_url": p.get("final_url"), "title": p.get("title"),
                 "status": p.get("status"), "text_length": p.get("text_length", 0),
                 "content_hash": p.get("content_hash"), "error": p.get("error"),
                 "adapter": p.get("adapter"), "source_adapter": p.get("adapter"),
                 "source": p.get("source"), "snippet": p.get("snippet"),
                 "evidence_count": p.get("evidence_count", 0),
                 "retrieved_at": p.get("retrieved_at")}
                for p in visited
            ],
            "research_results": research_results,
            "plan": state.get("plan", []),
            "recovery_attempts": int(state.get("recovery_attempts") or 0),
        }
        error = None
        if len(verified) == 0:
            error = "No claim could be verified against the fetched page text"
        repo.update_task(deps.session_factory, task_id, result_json=result, error=error)
        deps.emit(task_id, "report.generated", "report",
                  {"verified": len(verified), "unverified": len(unverified),
                   "sources": len(visited), "sources_unavailable": unavailable_count,
                   "adapters": sorted({str(p.get("adapter")) for p in visited if p.get("adapter")}),
                   "markdown_chars": len(markdown),
                   "records": len(records),
                   "record_counts": record_counts})
        return {
            "report_markdown": markdown,
            "report": result,
            "error": error,
            "status": "completed" if len(verified) > 0 else "failed",
        }

    @_node(deps, "completion")
    async def completion(state: ResearchState) -> dict[str, Any]:
        if state.get("approval_decision") == "rejected" and not state.get("report"):
            return {"status": "cancelled",
                    "error": "Rejected by the user at the approval step; no web pages were opened."}
        return {}

    builder = StateGraph(ResearchState)
    builder.add_node("intent", intent)
    builder.add_node("planning", planning)
    builder.add_node("risk_assessment", risk_assessment)
    builder.add_node("approval", approval)
    builder.add_node("website_selection", website_selection)
    builder.add_node("research", research)
    builder.add_node("observation", observation)
    builder.add_node("extraction", extraction)
    builder.add_node("verification", verification)
    builder.add_node("validation", validation)
    builder.add_node("recovery", recovery)
    builder.add_node("report", report)
    builder.add_node("completion", completion)

    builder.add_edge(START, "intent")
    builder.add_edge("intent", "planning")
    builder.add_edge("planning", "risk_assessment")
    builder.add_edge("risk_assessment", "approval")
    builder.add_conditional_edges(
        "approval",
        after_approval,
        {"website_selection": "website_selection", "completion": "completion", END: END},
    )
    builder.add_edge("website_selection", "research")
    builder.add_edge("research", "observation")
    builder.add_edge("observation", "extraction")
    builder.add_edge("extraction", "verification")
    builder.add_edge("verification", "validation")
    builder.add_conditional_edges(
        "validation", after_validation, {"recovery": "recovery", "report": "report"}
    )
    builder.add_conditional_edges(
        "recovery", after_recovery, {"research": "research", "report": "report"}
    )
    builder.add_edge("report", "completion")
    builder.add_edge("completion", END)
    return builder.compile(checkpointer=checkpointer)
