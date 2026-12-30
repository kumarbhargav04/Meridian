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
import re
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
    ExtractionOut,
    IntentOut,
    PlanOut,
    RecoveryOut,
    RiskOut,
    SiteSelectionOut,
    validate_public_url,
    validate_syntax_url,
)
from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.core.redaction import redact
from meridian.tasks import repository as repo
from meridian.tasks.events import TaskEventHub

logger = get_logger(__name__)

PAGE_SNAPSHOT_SCRIPT = (
    "(() => { const b = document.body; return { url: location.href, title: document.title || '', "
    "text: b ? (b.innerText || '') : '' }; })()"
)
MIN_QUOTE_CHARS = 12


def safe_error(exc: BaseException) -> str:
    if isinstance(exc, LLMError):
        return redact(f"{exc.code}: {exc.message}")[:400]
    if isinstance(exc, TaskExecutionError):
        return redact(str(exc))[:400]
    return redact(f"{exc.__class__.__name__}: {exc}")[:400]


def normalize_quote(text: str) -> str:
    cleaned = (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u00a0", " ")
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip().casefold()
    return cleaned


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

    @_node(deps, "observation")
    async def observation(state: ResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        pending = list(state.get("pending_sites") or [])
        visited = list(state.get("visited") or [])
        already = {page["url"] for page in visited}
        seen_final = {page.get("final_url") for page in visited}
        browser, session_id = await deps.get_browser()
        text_limit = settings.task_page_text_limit
        new_visited: list[dict[str, Any]] = []
        errors: list[str] = list(state.get("extraction_errors") or [])
        fetched = 0
        for site in pending:
            url = str(site.get("url", ""))
            if not url or url in already or url in seen_final:
                continue
            already.add(url)
            deps.emit(task_id, "page.fetching", "observation", {"url": url})
            try:
                page = await browser.new_page(
                    session_id, url=url, wait_until="load", timeout=75.0
                )
                page_id = page["page_id"]
                snapshot = await browser.evaluate(session_id, page_id, PAGE_SNAPSHOT_SCRIPT, timeout=30.0)
                if not isinstance(snapshot, dict):
                    raise TaskExecutionError("browser returned an unexpected page snapshot")
                final_url = str(snapshot.get("url") or page.get("url") or url)
                title = str(snapshot.get("title") or page.get("title") or "")[:500]
                text = str(snapshot.get("text") or "")
                if len(text) > text_limit:
                    text = text[:text_limit]
                record = {
                    "url": url,
                    "final_url": final_url,
                    "title": title,
                    "text": text,
                    "text_length": len(text),
                    "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "status": "loaded",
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
                    content_hash=record["content_hash"],
                    error=None,
                )
                deps.emit(task_id, "page.fetched", "observation",
                          {"url": url, "final_url": final_url, "title": title, "chars": len(text)})
                fetched += 1
                try:
                    await browser.close_page(session_id, page_id, timeout=10.0)
                except Exception:  # noqa: BLE001 - closing a tab is best effort
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one bad page must not abort the task
                code = getattr(exc, "code", "fetch_error")
                status = "blocked" if code == "invalid_url" else "failed"
                message = safe_error(exc)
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
                )
                deps.emit(task_id, "page.failed", "observation",
                          {"url": url, "code": code, "message": message})
                record = {"url": url, "final_url": None, "title": "", "text": "", "text_length": 0,
                          "content_hash": None, "status": status, "error": message}
                errors.append(f"{url}: {message}")
            visited.append(record)
            new_visited.append(record)
        if pending and fetched == 0:
            raise TaskExecutionError(
                "no page could be fetched: " + "; ".join(errors[-3:] or ["unknown fetch error"])
            )
        if pending:
            latest_title = next((p.get("title") for p in reversed(new_visited) if p.get("status") == "loaded"), None)
            update: dict[str, Any] = {"visited": visited, "pending_sites": [], "extraction_errors": errors}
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
        errors = list(state.get("extraction_errors") or [])
        pages = [page for page in visited if page.get("url") not in already]
        for page in pages:
            url = page["url"]
            extracted_urls.append(url)
            if page.get("status") != "loaded" or not page.get("text"):
                continue
            source_url = page.get("final_url") or url
            deps.emit(task_id, "extraction.started", "extraction", {"url": source_url})
            try:
                out, _ = await deps.nim.complete_json(
                    task_id,
                    "extract",
                    prompts.extract_messages(
                        state["refined_question"], source_url, page.get("title", ""), page.get("text", "")
                    ),
                    ExtractionOut,
                )
            except LLMError as exc:
                message = safe_error(exc)
                errors.append(f"{source_url}: {message}")
                deps.emit(task_id, "extraction.failed", "extraction", {"url": source_url, "error": message})
                continue
            page_claims = [
                {"claim": c.claim, "quote": c.quote, "source_url": source_url}
                for c in out.claims
            ]
            claims.extend(page_claims)
            deps.emit(task_id, "claims.extracted", "extraction",
                      {"url": source_url, "count": len(page_claims)})
        return {"extracted_urls": extracted_urls, "claims": claims, "extraction_errors": errors}

    @_node(deps, "verification")
    async def verification(state: ResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        claims = list(state.get("claims") or [])
        page_text: dict[str, str] = {}
        for page in state.get("visited") or []:
            if page.get("status") == "loaded" and page.get("text"):
                normalized = normalize_quote(page["text"])
                page_text[page["url"]] = normalized
                if page.get("final_url"):
                    page_text[page["final_url"]] = normalized
        results: list[dict[str, Any]] = []
        for claim in claims:
            quote_norm = normalize_quote(claim.get("quote", ""))
            source = claim.get("source_url", "")
            text = page_text.get(source)
            if text is None:
                status, reason = "unverified", "source page was not fetched by this task"
            elif len(quote_norm) < MIN_QUOTE_CHARS:
                status, reason = "unverified", "quote is too short to be meaningful evidence"
            elif quote_norm not in text:
                status, reason = "unverified", "quote was not found verbatim in the fetched page text"
            else:
                status, reason = "verified", "quote found verbatim in the fetched page text"
            results.append(
                {"claim": claim.get("claim", ""), "quote": claim.get("quote", ""),
                 "source_url": source, "status": status, "reason": reason}
            )
        verified = sum(1 for r in results if r["status"] == "verified")
        deps.emit(task_id, "claims.verified", "verification",
                  {"total": len(results), "verified": verified, "unverified": len(results) - verified})
        return {"verifications": results}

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
        return "observation" if state.get("pending_sites") else "report"

    @_node(deps, "report")
    async def report(state: ResearchState) -> dict[str, Any]:
        task_id = state["task_id"]
        verifications = list(state.get("verifications") or [])
        visited = list(state.get("visited") or [])
        verified = [v for v in verifications if v["status"] == "verified"]
        unverified = [v for v in verifications if v["status"] != "verified"]
        generated_at = datetime.now(timezone.utc).isoformat()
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
            "",
            "## Verified findings",
        ]
        if verified:
            for index, item in enumerate(verified, start=1):
                lines += [
                    f"### {index}. {item['claim']}",
                    f"> {item['quote']}",
                    f"Source: {item['source_url']}",
                    "",
                ]
        else:
            lines += ["No claim could be verified against the fetched page text.", ""]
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
                lines.append(
                    f"- [{label}]({page.get('final_url') or page['url']}) — loaded, "
                    f"{page.get('text_length', 0)} chars, sha256 `{(page.get('content_hash') or '')[:12]}`"
                )
            else:
                lines.append(f"- {page['url']} — {page.get('status')}: {page.get('error', 'error')}")
        lines += [
            "",
            "## Limitations",
            "- Findings are limited to the pages fetched during this run; the web may have changed since.",
            "- Only claims with a verbatim quote confirmed in the fetched page text are marked verified.",
            "- This report is generated deterministically from verified evidence; the LLM is never the basis for verification.",
            "",
        ]
        markdown = "\n".join(lines)
        result = {
            "report_markdown": markdown,
            "generated_at": generated_at,
            "question": state.get("refined_question", ""),
            "intent": state.get("intent", ""),
            "risk_level": state.get("risk_level"),
            "verified_count": len(verified),
            "unverified_count": len(unverified),
            "claims": verifications,
            "sources": [
                {"url": p["url"], "final_url": p.get("final_url"), "title": p.get("title"),
                 "status": p.get("status"), "text_length": p.get("text_length", 0),
                 "content_hash": p.get("content_hash"), "error": p.get("error")}
                for p in visited
            ],
            "plan": state.get("plan", []),
            "recovery_attempts": int(state.get("recovery_attempts") or 0),
        }
        error = None
        if len(verified) == 0:
            error = "No claim could be verified against the fetched page text"
        repo.update_task(deps.session_factory, task_id, result_json=result, error=error)
        deps.emit(task_id, "report.generated", "report",
                  {"verified": len(verified), "unverified": len(unverified),
                   "sources": len(visited), "markdown_chars": len(markdown)})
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
    builder.add_edge("website_selection", "observation")
    builder.add_edge("observation", "extraction")
    builder.add_edge("extraction", "verification")
    builder.add_edge("verification", "validation")
    builder.add_conditional_edges(
        "validation", after_validation, {"recovery": "recovery", "report": "report"}
    )
    builder.add_conditional_edges(
        "recovery", after_recovery, {"observation": "observation", "report": "report"}
    )
    builder.add_edge("report", "completion")
    builder.add_edge("completion", END)
    return builder.compile(checkpointer=checkpointer)
