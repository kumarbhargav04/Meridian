"""Interactive browser session service (Phase 4).

Responsibilities:
- task-scoped live browser sessions (headless, or visible for manual intervention),
- policy-gated action execution through the Rust engine,
- persisted action records + visible execution events,
- human approval blocking for consequential actions (approval row is the source of truth),
- CAPTCHA / challenge detection → checkpoint → pause → notify → visible browser →
  re-check → resume or report source unavailable (never any solving/bypass),
- live screenshot/URL snapshots for the Live Browser view.

Nothing in this module solves CAPTCHAs, bypasses access controls or spoofs bot detection.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from meridian.actions.policy import (
    AUTO_PAGINATION_SELECTOR,
    RISK_CONSEQUENTIAL,
    RISK_LOW,
    PolicyDenied,
    assess_target_risk,
    build_target_inspection_script,
    evaluate_policy,
    host_allowed,
    policy_config_from_task,
)
from meridian.actions.schema import parse_action
from meridian.ai.schemas import validate_public_url, validate_syntax_url
from meridian.browser.challenge import CHALLENGE_SNAPSHOT_SCRIPT, ChallengeDetection, detect_challenge
from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.core.redaction import redact
from meridian.engine_client.client import EngineHTTPError, EngineUnavailable
from meridian.tasks import repository as repo

logger = get_logger(__name__)

INTERACTION_PHASE = "browser_interaction"
CHALLENGE_PHASE = "challenge"


class InteractionError(Exception):
    """Domain error with an HTTP-friendly status/code (mapped by the API layer)."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class BrowserSessionState:
    session_id: str
    headless: bool
    read_only: bool = False
    page_id: str | None = None
    url: str | None = None
    title: str | None = None


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors()[:5]:
        loc = ".".join(str(item) for item in error.get("loc", ()) if item != "action")
        msg = str(error.get("msg", "invalid value"))
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)[:400] or "invalid action"


class BrowserInteractionService:
    """Owns interactive browser sessions for tasks and executes policy-gated actions."""

    def __init__(
        self,
        settings: Settings,
        session_factory: Any,
        *,
        browser_provider: Callable[[], Any | None],
        emit: Callable[[str, str, str | None, dict[str, Any] | None], None],
        is_busy: Callable[[str], bool] | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._browser_provider = browser_provider
        self._emit_cb = emit
        self._is_busy = is_busy
        self._states: dict[str, BrowserSessionState] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._action_tasks: dict[str, set[asyncio.Task[Any]]] = {}

    # ------------------------------------------------------------------ helpers
    def emit(self, task_id: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        try:
            self._emit_cb(task_id, event_type, INTERACTION_PHASE, payload or {})
        except Exception:  # noqa: BLE001 - event logging must never abort an action
            logger.exception("browser_event_emit_failed", extra=log_extra(task_id=task_id, type=event_type))

    def _lock(self, task_id: str) -> asyncio.Lock:
        lock = self._locks.get(task_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[task_id] = lock
        return lock

    def _require_task(self, task_id: str) -> Any:
        task = repo.get_task(self._session_factory, task_id)
        if task is None:
            raise InteractionError("task_not_found", f"task '{task_id}' was not found", 404)
        return task

    def _ensure_interactive(self, task: Any) -> None:
        if task.status in repo.TERMINAL_STATUSES:
            raise InteractionError("invalid_state", f"task is already {task.status}", 409)
        if self._is_busy is not None and self._is_busy(task.id):
            raise InteractionError(
                "task_busy",
                "the research worker is currently running for this task; wait for it to finish or pause/cancel it before using the interactive browser",
                409,
            )
        if task.status in (
            repo.STATUS_QUEUED,
            repo.STATUS_AWAITING_APPROVAL,
            repo.STATUS_PAUSED,
        ):
            raise InteractionError(
                "invalid_state",
                f"task is {task.status}; browser interaction is only available when the research pipeline is not running",
                409,
            )

    def _browser(self) -> Any:
        try:
            browser = self._browser_provider()
        except Exception as exc:  # noqa: BLE001
            raise InteractionError(
                "browser_unavailable", f"Rust browser engine is not available: {redact(str(exc))[:200]}", 503
            ) from exc
        if browser is None:
            raise InteractionError("browser_unavailable", "Rust browser engine is not available", 503)
        return browser

    def _validate_url(self, url: str) -> str:
        try:
            if self._settings.engine_allow_private_hosts:
                return validate_syntax_url(url)
            return validate_public_url(url)
        except ValueError as exc:
            raise InteractionError("invalid_url", str(exc), 400) from exc

    @staticmethod
    def _engine_error(exc: Exception, fallback: str) -> InteractionError:
        if isinstance(exc, EngineUnavailable):
            return InteractionError("browser_unavailable", str(exc)[:500], 503)
        if isinstance(exc, EngineHTTPError) or (
            hasattr(exc, "status_code") and hasattr(exc, "code") and hasattr(exc, "message")
        ):
            code = str(getattr(exc, "code", None) or "engine_error")
            status = int(getattr(exc, "status_code", 502))
            if status < 400 or status > 599:
                status = 502
            message = str(getattr(exc, "message", str(exc)))
            return InteractionError(code, redact(message)[:500], status)
        return InteractionError("browser_error", f"{fallback}: {redact(str(exc))[:400]}", 502)

    def _track(self, task_id: str, task: asyncio.Task[Any]) -> None:
        self._action_tasks.setdefault(task_id, set()).add(task)

    def _untrack(self, task_id: str, task: asyncio.Task[Any]) -> None:
        tasks = self._action_tasks.get(task_id)
        if tasks is not None:
            tasks.discard(task)
            if not tasks:
                self._action_tasks.pop(task_id, None)

    def _snapshot_detection(self, snapshot: Any) -> ChallengeDetection:
        if not isinstance(snapshot, dict):
            return ChallengeDetection(detected=False, kind=None, signals=())
        return detect_challenge(
            url=str(snapshot.get("url") or ""),
            title=str(snapshot.get("title") or ""),
            text=str(snapshot.get("text") or ""),
            html=str(snapshot.get("html") or ""),
            challenge_dom=bool(snapshot.get("challenge_dom")),
        )

    async def _take_snapshot(self, session_id: str, page_id: str, browser: Any) -> dict[str, Any]:
        snapshot = await browser.evaluate(session_id, page_id, CHALLENGE_SNAPSHOT_SCRIPT, timeout=30.0)
        if not isinstance(snapshot, dict):
            raise InteractionError("browser_error", "browser returned an unexpected page snapshot", 502)
        return snapshot

    async def _assess_target_risk(
        self, action: Any, state: BrowserSessionState, browser: Any
    ) -> tuple[str, str]:
        """Inspect the live click/paginate target (read-only) and escalate risky targets."""
        name = str(getattr(action, "action", ""))
        if name not in ("click", "paginate"):
            return RISK_LOW, "no target inspection required"
        selector = getattr(action, "selector", None)
        if not isinstance(selector, str) or not selector:
            if name == "paginate":
                selector = AUTO_PAGINATION_SELECTOR
            else:
                return RISK_CONSEQUENTIAL, "action target could not be determined"
        if state.page_id is None:
            return RISK_CONSEQUENTIAL, "no active page to inspect"
        script = build_target_inspection_script(selector)
        try:
            metadata = await browser.evaluate(
                state.session_id, state.page_id, script, timeout=15.0
            )
        except Exception:  # noqa: BLE001 - fail closed when target inspection fails
            logger.warning("target_inspection_failed", extra=log_extra(session_id=state.session_id))
            return RISK_CONSEQUENTIAL, "target could not be inspected; approval required"
        return assess_target_risk(name, metadata)

    async def _close_state(self, task_id: str, *, reason: str) -> None:
        state = self._states.pop(task_id, None)
        if state is None:
            return
        browser = None
        with contextlib.suppress(Exception):
            browser = self._browser_provider()
        if browser is not None:
            with contextlib.suppress(Exception):
                await browser.close_session(state.session_id, timeout=20.0)
        self.emit(task_id, "browser.session_closed", {"session_id": state.session_id, "reason": reason})

    async def _start_state(
        self, task_id: str, *, headless: bool, read_only: bool, browser: Any
    ) -> BrowserSessionState:
        stealth = bool(
            repo.get_setting_value(
                self._session_factory, "browser.stealth_compatibility_mode", False
            )
        )
        try:
            session = await browser.create_session(
                headless=headless,
                stealth_compatibility_mode=stealth,
                block_non_essential_assets=read_only,
                timeout=60.0,
            )
        except Exception as exc:  # noqa: BLE001
            raise self._engine_error(exc, "browser session could not start") from exc
        state = BrowserSessionState(
            session_id=str(session["session_id"]), headless=headless, read_only=read_only
        )
        self._states[task_id] = state
        self.emit(
            task_id,
            "browser.session_started",
            {
                "session_id": state.session_id,
                "headless": headless,
                "visible": not headless,
                "read_only": read_only,
                "block_non_essential_assets": read_only,
            },
        )
        return state

    async def _check_challenge(
        self, task_id: str, state: BrowserSessionState, *, browser: Any
    ) -> dict[str, Any] | None:
        """Detect a challenge on the current page and persist/pause if one is present."""
        if state.page_id is None:
            return None
        try:
            snapshot = await self._take_snapshot(state.session_id, state.page_id, browser)
        except Exception:  # noqa: BLE001 - detection failure must not break navigation
            logger.warning("challenge_snapshot_failed", extra=log_extra(task_id=task_id))
            return repo.get_open_challenge(self._session_factory, task_id)
        state.url = str(snapshot.get("url") or state.url or "")
        state.title = str(snapshot.get("title") or state.title or "")
        detection = self._snapshot_detection(snapshot)
        if not detection.detected:
            return None
        open_challenge = repo.get_open_challenge(self._session_factory, task_id)
        if open_challenge is None:
            challenge = repo.create_challenge(
                self._session_factory,
                task_id,
                session_id=state.session_id,
                page_id=state.page_id,
                url=state.url or "",
                kind=detection.kind,
                signals=list(detection.signals),
            )
            repo.update_task(
                self._session_factory,
                task_id,
                status=repo.STATUS_NEEDS_INTERVENTION,
                current_phase=CHALLENGE_PHASE,
            )
            self.emit(
                task_id,
                "challenge.detected",
                {
                    "challenge_id": challenge["id"],
                    "url": state.url,
                    "title": state.title,
                    "kind": detection.kind,
                    "signals": list(detection.signals),
                    "message": (
                        "A CAPTCHA or access challenge was detected. Automation is paused; "
                        "complete the verification manually in a visible browser, then re-check."
                    ),
                    "visible_browser_required": True,
                },
            )
            logger.info(
                "browser_challenge_detected",
                extra=log_extra(task_id=task_id, kind=detection.kind),
            )
            return challenge
        if (
            open_challenge["session_id"] != state.session_id
            or open_challenge["page_id"] != state.page_id
        ):
            updated = repo.update_challenge(
                self._session_factory,
                open_challenge["id"],
                session_id=state.session_id,
                page_id=state.page_id,
            )
            return updated or open_challenge
        return open_challenge

    # ------------------------------------------------------------------ navigation
    async def navigate(
        self,
        task_id: str,
        url: str,
        *,
        visible: bool = False,
        read_only: bool = False,
        from_challenge: bool = False,
    ) -> dict[str, Any]:
        task = self._require_task(task_id)
        self._ensure_interactive(task)
        open_challenge = repo.get_open_challenge(self._session_factory, task_id)
        if open_challenge is not None:
            if not from_challenge:
                raise InteractionError(
                    "challenge_pending",
                    "a verification challenge is awaiting manual intervention; open the visible browser for that challenge and re-check it",
                    409,
                )
            if url != open_challenge["url"]:
                raise InteractionError(
                    "challenge_pending",
                    "only the challenged URL can be opened for manual intervention",
                    409,
                )
        if not from_challenge and repo.get_pending_approval(
            self._session_factory, task_id, action_type="browser_action"
        ) is not None:
            raise InteractionError(
                "approval_pending",
                "a browser action approval is pending; approve or reject it before navigating",
                409,
            )
        validated = self._validate_url(url)
        policy = policy_config_from_task(task.config_json)
        if policy.allowed_hosts and not host_allowed(validated, policy.allowed_hosts):
            self.emit(
                task_id,
                "browser.navigation_failed",
                {
                    "url": validated,
                    "code": "url_not_allowed",
                    "error": "URL host is not in the task's allowed_hosts list",
                    "session_id": None,
                    "visible": visible,
                },
            )
            raise InteractionError(
                "url_not_allowed", "URL host is not in the task's allowed_hosts list", 403
            )
        async with self._lock(task_id):
            browser = self._browser()
            state = self._states.get(task_id)
            wanted_headless = not visible
            if state is not None and (
                state.headless != wanted_headless or state.read_only != read_only
            ):
                await self._close_state(task_id, reason="session_reconfigured")
                state = None
            if state is None:
                state = await self._start_state(
                    task_id, headless=wanted_headless, read_only=read_only, browser=browser
                )
            try:
                result: dict[str, Any] | None = None
                for attempt in range(2):
                    try:
                        if state.page_id is not None:
                            try:
                                result = await browser.navigate(
                                    state.session_id,
                                    state.page_id,
                                    validated,
                                    wait_until="load",
                                    timeout=75.0,
                                )
                            except Exception as exc:  # noqa: BLE001 - typed error duck-typed
                                if getattr(exc, "code", None) != "page_not_found":
                                    raise
                                # The page may have been evicted by bounded lifecycle cleanup;
                                # open a fresh page (and retry the session if it also expired).
                                state.page_id = None
                        if state.page_id is None:
                            result = await browser.new_page(
                                state.session_id,
                                url=validated,
                                wait_until="load",
                                timeout=75.0,
                            )
                        break
                    except Exception as exc:  # noqa: BLE001 - typed error duck-typed
                        if (
                            getattr(exc, "code", None) == "session_not_found"
                            and attempt == 0
                        ):
                            await self._close_state(task_id, reason="session_expired")
                            state = await self._start_state(
                                task_id,
                                headless=wanted_headless,
                                read_only=read_only,
                                browser=browser,
                            )
                            continue
                        raise
                else:
                    raise InteractionError(
                        "browser_error", "browser did not return a navigation result", 502
                    )
                if result is None:
                    raise InteractionError(
                        "browser_error", "browser did not return a navigation result", 502
                    )
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, InteractionError):
                    raise
                err = self._engine_error(exc, "navigation failed")
                code = getattr(exc, "code", "navigation_failed")
                self.emit(
                    task_id,
                    "browser.navigation_failed",
                    {
                        "url": validated,
                        "code": code,
                        "error": err.message[:300],
                        "session_id": state.session_id,
                        "visible": not state.headless,
                    },
                )
                if isinstance(exc, EngineUnavailable):
                    await self._close_state(task_id, reason="engine_unavailable")
                raise err from exc
            state.page_id = str(result["page_id"])
            state.url = str(result.get("url") or validated)
            state.title = str(result.get("title") or "")
            if policy.allowed_hosts and not host_allowed(state.url, policy.allowed_hosts):
                await self._close_state(task_id, reason="url_not_allowed")
                self.emit(
                    task_id,
                    "browser.navigation_failed",
                    {
                        "url": state.url,
                        "code": "url_not_allowed",
                        "error": "navigation left the task's allowed_hosts list",
                        "session_id": state.session_id,
                        "visible": not state.headless,
                    },
                )
                raise InteractionError(
                    "url_not_allowed",
                    "navigation left the task's allowed_hosts list",
                    403,
                )
            fresh = repo.get_task(self._session_factory, task_id)
            if fresh is not None and fresh.status == repo.STATUS_CREATED:
                repo.update_task(
                    self._session_factory,
                    task_id,
                    status=repo.STATUS_RUNNING,
                    started_at=fresh.started_at or repo.utcnow(),
                    current_phase=INTERACTION_PHASE,
                    error=None,
                )
            self.emit(
                task_id,
                "browser.navigated",
                {
                    "session_id": state.session_id,
                    "page_id": state.page_id,
                    "url": state.url,
                    "title": state.title,
                    "visible": not state.headless,
                    "read_only": state.read_only,
                },
            )
            previous_session = (
                open_challenge.get("session_id") if open_challenge is not None else None
            )
            if from_challenge and open_challenge is not None:
                # Pin the open challenge to the session/page that is now showing the
                # challenged URL so re-check operates on exactly this page.
                repo.update_challenge(
                    self._session_factory,
                    open_challenge["id"],
                    session_id=state.session_id,
                    page_id=state.page_id,
                )
            await self._check_challenge(task_id, state, browser=browser)
            if policy.allowed_hosts and not host_allowed(state.url, policy.allowed_hosts):
                open_now = repo.get_open_challenge(self._session_factory, task_id)
                if open_now is not None:
                    repo.update_challenge(self._session_factory, open_now["id"], status="cancelled")
                await self._close_state(task_id, reason="url_not_allowed")
                self.emit(
                    task_id,
                    "browser.navigation_failed",
                    {
                        "url": state.url,
                        "code": "url_not_allowed",
                        "error": "navigation left the task's allowed_hosts list",
                        "session_id": state.session_id,
                        "visible": not state.headless,
                    },
                )
                raise InteractionError(
                    "url_not_allowed",
                    "navigation left the task's allowed_hosts list",
                    403,
                )
            live_challenge = repo.get_open_challenge(self._session_factory, task_id)
            if (
                from_challenge
                and not state.headless
                and live_challenge is not None
                and live_challenge.get("status") == "awaiting_user"
                and previous_session != state.session_id
            ):
                self.emit(
                    task_id,
                    "challenge.intervention_ready",
                    {
                        "challenge_id": live_challenge["id"],
                        "session_id": state.session_id,
                        "page_id": state.page_id,
                        "url": state.url,
                        "headless": False,
                    },
                )
            return {
                "task_id": task_id,
                "session_id": state.session_id,
                "page_id": state.page_id,
                "url": state.url,
                "title": state.title,
                "headless": state.headless,
                "visible": not state.headless,
                "read_only": state.read_only,
                "challenge": live_challenge,
            }

    async def open_visible_for_challenge(self, task_id: str) -> dict[str, Any]:
        self._require_task(task_id)
        challenge = repo.get_open_challenge(self._session_factory, task_id)
        if challenge is None:
            raise InteractionError("no_open_challenge", "no open challenge to intervene on", 409)
        result = await self.navigate(task_id, challenge["url"], visible=True, from_challenge=True)
        return result

    # ------------------------------------------------------------------ actions
    async def request_action(
        self, task_id: str, raw_action: Any, *, page_id: str | None = None
    ) -> dict[str, Any]:
        task = self._require_task(task_id)
        if task.status == repo.STATUS_NEEDS_INTERVENTION or repo.get_open_challenge(
            self._session_factory, task_id
        ) is not None:
            raise InteractionError(
                "challenge_pending",
                "manual verification is required before further browser actions",
                409,
            )
        self._ensure_interactive(task)
        try:
            action = parse_action(raw_action)
        except ValidationError as exc:
            raise InteractionError("invalid_action", _format_validation_error(exc), 422) from exc
        except ValueError as exc:
            raise InteractionError("invalid_action", str(exc)[:400], 422) from exc

        async with self._lock(task_id):
            task = self._require_task(task_id)
            if task.status == repo.STATUS_NEEDS_INTERVENTION or repo.get_open_challenge(
                self._session_factory, task_id
            ) is not None:
                raise InteractionError(
                    "challenge_pending",
                    "manual verification is required before further browser actions",
                    409,
                )
            self._ensure_interactive(task)
            state = self._states.get(task_id)
            if state is None or state.page_id is None:
                raise InteractionError(
                    "no_browser_page", "no browser page is open; navigate to a URL first", 409
                )
            if page_id is not None and page_id != state.page_id:
                raise InteractionError(
                    "page_not_found", f"page '{page_id}' is not the active browser page", 404
                )
            try:
                decision = evaluate_policy(
                    action,
                    current_url=state.url,
                    config=policy_config_from_task(task.config_json),
                )
            except PolicyDenied as exc:
                self.emit(
                    task_id,
                    "action.denied",
                    {"action": str(getattr(action, "action", "")), "code": exc.code, "reason": exc.message},
                )
                raise InteractionError(exc.code, exc.message, exc.status_code) from exc

            browser = self._browser()
            if decision.risk_class == RISK_LOW and decision.action_name in ("click", "paginate"):
                target_risk, target_reason = await self._assess_target_risk(action, state, browser)
                if target_risk == RISK_CONSEQUENTIAL:
                    decision = replace(
                        decision,
                        risk_class=target_risk,
                        requires_approval=True,
                        reason=target_reason,
                    )

            engine_action = decision.engine_action
            if decision.requires_approval:
                record = repo.create_browser_action(
                    self._session_factory,
                    task_id,
                    page_id=state.page_id,
                    action=decision.action_name,
                    risk_class=decision.risk_class,
                    status="awaiting_approval",
                    request=engine_action,
                )
                description = (
                    f"Approve browser action '{decision.action_name}' on {state.url}: {decision.reason}"
                )
                approval = repo.create_approval(
                    self._session_factory,
                    task_id,
                    action_type="browser_action",
                    description=description[:1000],
                    risk_level="high",
                    payload={
                        "browser_action_id": record["id"],
                        "action": decision.action_name,
                        "risk_class": decision.risk_class,
                        "reason": decision.reason,
                        "session_id": state.session_id,
                        "page_id": state.page_id,
                        "url": state.url,
                        "request": repo.mask_action_request(engine_action),
                    },
                )
                record = (
                    repo.update_browser_action(
                        self._session_factory, record["id"], approval_id=approval["id"]
                    )
                    or record
                )
                self.emit(
                    task_id,
                    "action.awaiting_approval",
                    {
                        "action_id": record["id"],
                        "approval_id": approval["id"],
                        "action": decision.action_name,
                        "risk_class": decision.risk_class,
                        "page_id": state.page_id,
                        "reason": decision.reason,
                    },
                )
                self.emit(
                    task_id,
                    "approval.requested",
                    {
                        "approval_id": approval["id"],
                        "action_type": "browser_action",
                        "description": approval["description"],
                        "risk_level": approval["risk_level"],
                        "browser_action_id": record["id"],
                    },
                )
                return {
                    "status": "awaiting_approval",
                    "action": record,
                    "approval": approval,
                    "message": "This consequential action requires explicit human approval before execution.",
                }

            record = repo.create_browser_action(
                self._session_factory,
                task_id,
                page_id=state.page_id,
                action=decision.action_name,
                risk_class=decision.risk_class,
                status="executing",
                request=engine_action,
            )
            return await self._execute_record(
                task_id, record, engine_action=engine_action, state=state, browser=browser
            )

    async def _execute_record(
        self,
        task_id: str,
        record: dict[str, Any],
        *,
        engine_action: dict[str, Any],
        state: BrowserSessionState,
        browser: Any,
    ) -> dict[str, Any]:
        action_id = record["id"]
        name = record["action"]
        page_id = state.page_id
        assert page_id is not None
        self.emit(
            task_id,
            "action.requested",
            {
                "action_id": action_id,
                "action": name,
                "risk_class": record["risk_class"],
                "page_id": page_id,
                "request": repo.mask_action_request(engine_action),
            },
        )
        self.emit(
            task_id,
            "action.started",
            {"action_id": action_id, "action": name, "page_id": page_id},
        )
        timeout = 60.0
        if name == "wait_for":
            timeout = float(engine_action.get("timeout_ms", 5000)) / 1000.0 + 15.0
        inner = asyncio.create_task(
            browser.perform_action(state.session_id, page_id, engine_action, timeout=timeout)
        )
        self._track(task_id, inner)
        try:
            try:
                result = await asyncio.shield(inner)
            except asyncio.CancelledError:
                if inner.cancelled():
                    repo.update_browser_action(
                        self._session_factory,
                        action_id,
                        status="cancelled",
                        error="action cancelled because the task was cancelled",
                        finished_at=repo.utcnow(),
                    )
                    repo.scrub_browser_action_request(self._session_factory, action_id)
                    self.emit(
                        task_id,
                        "action.cancelled",
                        {
                            "action_id": action_id,
                            "action": name,
                            "page_id": page_id,
                            "reason": "task_cancelled",
                        },
                    )
                    raise InteractionError("action_cancelled", "action was cancelled", 409) from None
                raise
            except Exception as exc:  # noqa: BLE001
                err = self._engine_error(exc, f"{name} action failed")
                code = getattr(exc, "code", "action_failed")
                if code == "page_not_found":
                    state.page_id = None
                elif code == "session_not_found":
                    await self._close_state(task_id, reason="session_expired")
                repo.update_browser_action(
                    self._session_factory,
                    action_id,
                    status="failed",
                    error=err.message[:500],
                    finished_at=repo.utcnow(),
                )
                repo.scrub_browser_action_request(self._session_factory, action_id)
                self.emit(
                    task_id,
                    "action.failed",
                    {
                        "action_id": action_id,
                        "action": name,
                        "page_id": page_id,
                        "code": code,
                        "error": err.message[:300],
                    },
                )
                raise err from exc
        finally:
            self._untrack(task_id, inner)
        if not isinstance(result, dict):
            result = {}
        state.url = str(result.get("url") or state.url or "")
        state.title = str(result.get("title") or state.title or "")
        state.page_id = str(result.get("page_id") or state.page_id)
        detail = result.get("detail") if isinstance(result.get("detail"), dict) else {}
        safe_detail = {
            key: value
            for key, value in detail.items()
            if key not in ("selected_value", "selected_label")
        }
        updated = repo.update_browser_action(
            self._session_factory,
            action_id,
            status="executed",
            detail_json=safe_detail,
            error=None,
            finished_at=repo.utcnow(),
        )
        repo.scrub_browser_action_request(self._session_factory, action_id)
        self.emit(
            task_id,
            "action.completed",
            {
                "action_id": action_id,
                "action": name,
                "page_id": state.page_id,
                "url": state.url,
                "title": state.title,
                "elapsed_ms": result.get("elapsed_ms"),
                "risk_class": record["risk_class"],
                "detail": safe_detail,
            },
        )
        challenge = await self._check_challenge(task_id, state, browser=browser)
        return {
            "status": "completed",
            "action": updated,
            "result": {
                "page_id": state.page_id,
                "url": state.url,
                "title": state.title,
                "elapsed_ms": result.get("elapsed_ms"),
                "detail": safe_detail,
            },
            "challenge": challenge,
        }

    def _fail_record(
        self, task_id: str, record: dict[str, Any], code: str, message: str, event: str = "action.failed"
    ) -> None:
        repo.update_browser_action(
            self._session_factory,
            record["id"],
            status="failed",
            error=message[:500],
            finished_at=repo.utcnow(),
        )
        repo.scrub_browser_action_request(self._session_factory, record["id"])
        self.emit(
            task_id,
            event,
            {
                "action_id": record["id"],
                "action": record.get("action"),
                "page_id": record.get("page_id"),
                "code": code,
                "error": message[:300],
            },
        )

    async def start_approved_action(self, task_id: str, action_id: str) -> None:
        """Begin execution after an approval row was marked approved (DB is source of truth)."""
        background = asyncio.create_task(self._run_approved_action(task_id, action_id))
        self._track(task_id, background)
        background.add_done_callback(lambda task: self._untrack(task_id, task))

    async def _run_approved_action(self, task_id: str, action_id: str) -> None:
        record = repo.get_browser_action_record(self._session_factory, action_id)
        if record is None or record["status"] not in ("approved", "awaiting_approval"):
            return
        # The approvals row is always re-read and must be `approved`; a record status alone
        # never releases execution (fail closed).
        approval = (
            repo.get_approval(self._session_factory, record["approval_id"])
            if record.get("approval_id")
            else None
        )
        if (
            approval is None
            or approval.get("action_type") != "browser_action"
            or approval["status"] != "approved"
        ):
            self._fail_record(
                task_id, record, "approval_required", "action has no approved approval record", event="action.denied"
            )
            return
        approved_payload = approval.get("payload") if isinstance(approval.get("payload"), dict) else {}
        if (
            approved_payload.get("browser_action_id") != action_id
            or approved_payload.get("page_id") != record.get("page_id")
            or not approved_payload.get("session_id")
            or not approved_payload.get("url")
        ):
            self._fail_record(
                task_id,
                record,
                "approval_mismatch",
                "approval does not match the stored action context",
                event="action.denied",
            )
            return
        repo.update_browser_action(self._session_factory, action_id, status="executing")
        try:
            async with self._lock(task_id):
                task = repo.get_task(self._session_factory, task_id)
                if task is None:
                    return
                if task.status in repo.TERMINAL_STATUSES or task.status == repo.STATUS_NEEDS_INTERVENTION:
                    self._fail_record(
                        task_id,
                        record,
                        "invalid_state",
                        f"task is {task.status}; approved action was not executed",
                        event="action.denied",
                    )
                    return
                if repo.get_open_challenge(self._session_factory, task_id) is not None:
                    self._fail_record(
                        task_id, record, "challenge_pending", "manual verification is required", event="action.denied"
                    )
                    return
                state = self._states.get(task_id)
                if state is None or state.page_id is None:
                    self._fail_record(
                        task_id, record, "no_browser_page", "no browser page is open", event="action.denied"
                    )
                    return
                if (
                    state.session_id != approved_payload.get("session_id")
                    or state.page_id != record.get("page_id")
                    or state.url != approved_payload.get("url")
                ):
                    self._fail_record(
                        task_id,
                        record,
                        "page_changed",
                        "the approved page is no longer active; request a new approval",
                        event="action.denied",
                    )
                    return
                try:
                    action_model = parse_action(record["request"])
                except Exception as exc:  # noqa: BLE001
                    self._fail_record(task_id, record, "invalid_action", f"stored action is invalid: {exc}")
                    return
                try:
                    decision = evaluate_policy(
                        action_model,
                        current_url=state.url,
                        config=policy_config_from_task(task.config_json),
                    )
                except PolicyDenied as exc:
                    self._fail_record(task_id, record, exc.code, exc.message, event="action.denied")
                    return
                await self._execute_record(
                    task_id,
                    record,
                    engine_action=decision.engine_action,
                    state=state,
                    browser=self._browser(),
                )
        except asyncio.CancelledError:
            repo.update_browser_action(
                self._session_factory,
                action_id,
                status="cancelled",
                error="action cancelled because the task was cancelled",
                finished_at=repo.utcnow(),
            )
            repo.scrub_browser_action_request(self._session_factory, action_id)
            self.emit(
                task_id,
                "action.cancelled",
                {
                    "action_id": action_id,
                    "action": record.get("action"),
                    "page_id": record.get("page_id"),
                    "reason": "task_cancelled",
                },
            )
        except InteractionError:
            # _execute_record already persisted the failed outcome + emitted action.failed.
            pass
        except Exception:  # noqa: BLE001 - background task must not crash the loop
            logger.exception("approved_action_failed", extra=log_extra(task_id=task_id, action_id=action_id))

    def reject_action(self, task_id: str, action_id: str, reason: str | None) -> None:
        record = repo.get_browser_action_record(self._session_factory, action_id)
        if record is None or record["status"] not in ("awaiting_approval", "approved"):
            return
        repo.update_browser_action(
            self._session_factory,
            action_id,
            status="rejected",
            error=(reason or "rejected by user")[:500],
            finished_at=repo.utcnow(),
        )
        repo.scrub_browser_action_request(self._session_factory, action_id)
        self.emit(
            task_id,
            "action.rejected",
            {
                "action_id": action_id,
                "action": record.get("action"),
                "page_id": record.get("page_id"),
                "reason": reason,
            },
        )

    # ------------------------------------------------------------------ challenge flow
    async def recheck_challenge(self, task_id: str) -> dict[str, Any]:
        task = self._require_task(task_id)
        challenge = repo.get_open_challenge(self._session_factory, task_id)
        if challenge is None:
            raise InteractionError("no_open_challenge", "no open challenge to re-check", 409)
        if task.status in repo.TERMINAL_STATUSES:
            raise InteractionError("invalid_state", f"task is already {task.status}", 409)
        async with self._lock(task_id):
            state = self._states.get(task_id)
            if state is None or state.page_id is None:
                raise InteractionError(
                    "no_browser_session",
                    "no active browser session to re-check; report the source as unavailable",
                    409,
                )
            if (
                challenge.get("session_id") != state.session_id
                or challenge.get("page_id") != state.page_id
            ):
                raise InteractionError(
                    "challenge_context_changed",
                    "the active browser page no longer matches the challenged page; reopen the visible browser for the challenge",
                    409,
                )
            browser = self._browser()
            try:
                snapshot = await self._take_snapshot(state.session_id, state.page_id, browser)
            except InteractionError:
                raise
            except Exception as exc:  # noqa: BLE001 - typed engine error duck-typed
                code = getattr(exc, "code", None)
                if code == "page_not_found":
                    state.page_id = None
                    raise InteractionError(
                        "page_expired",
                        "the challenged browser page is no longer available; reopen the visible browser for the challenge",
                        409,
                    ) from exc
                if code == "session_not_found":
                    await self._close_state(task_id, reason="session_expired")
                    raise InteractionError(
                        "session_expired",
                        "the challenged browser session is no longer available; report the source as unavailable",
                        409,
                    ) from exc
                raise self._engine_error(exc, "challenge re-check failed") from exc
            state.url = str(snapshot.get("url") or state.url or challenge["url"])
            state.title = str(snapshot.get("title") or state.title or "")
            detection = self._snapshot_detection(snapshot)
            if detection.detected:
                self.emit(
                    task_id,
                    "challenge.recheck_failed",
                    {
                        "challenge_id": challenge["id"],
                        "url": state.url,
                        "title": state.title,
                        "kind": detection.kind,
                        "signals": list(detection.signals),
                    },
                )
                fresh = repo.get_task(self._session_factory, task_id)
                return {
                    "resolved": False,
                    "challenge": challenge,
                    "url": state.url,
                    "title": state.title,
                    "signals": list(detection.signals),
                    "message": "The challenge is still present. Complete it manually in the visible browser and re-check again.",
                    "task": repo.task_to_dict(fresh) if fresh is not None else None,
                }
            updated_challenge = repo.update_challenge(
                self._session_factory,
                challenge["id"],
                status="resolved",
                session_id=state.session_id,
                page_id=state.page_id,
            )
            updated_task = repo.update_task(
                self._session_factory,
                task_id,
                status=repo.STATUS_RUNNING,
                current_phase=INTERACTION_PHASE,
                error=None,
            )
            self.emit(
                task_id,
                "challenge.resolved",
                {"challenge_id": challenge["id"], "url": state.url, "title": state.title},
            )
            self.emit(
                task_id,
                "task.resumed",
                {"reason": "challenge_resolved", "url": state.url},
            )
            return {
                "resolved": True,
                "challenge": updated_challenge,
                "url": state.url,
                "title": state.title,
                "signals": [],
                "message": "Page is accessible again; automation resumed.",
                "task": repo.task_to_dict(updated_task) if updated_task is not None else None,
            }

    async def mark_challenge_unavailable(
        self, task_id: str, reason: str | None = None
    ) -> dict[str, Any]:
        task = self._require_task(task_id)
        challenge = repo.get_open_challenge(self._session_factory, task_id)
        if challenge is None:
            raise InteractionError("no_open_challenge", "no open challenge to report", 409)
        if task.status in repo.TERMINAL_STATUSES:
            raise InteractionError("invalid_state", f"task is already {task.status}", 409)
        async with self._lock(task_id):
            updated_challenge = repo.update_challenge(
                self._session_factory, challenge["id"], status="unavailable"
            )
            detail = (reason or "").strip()
            message = "source_unavailable: verification challenge was not resolved; source is unavailable"
            if detail:
                message = f"{message} ({detail[:200]})"
            await self._close_state(task_id, reason="challenge_unavailable")
            updated_task = repo.update_task(
                self._session_factory,
                task_id,
                status=repo.STATUS_FAILED,
                current_phase=CHALLENGE_PHASE,
                error=message[:500],
                finished_at=repo.utcnow(),
            )
            self.emit(
                task_id,
                "challenge.unavailable",
                {
                    "challenge_id": challenge["id"],
                    "url": challenge["url"],
                    "reason": detail or "not resolved by user",
                },
            )
            self.emit(task_id, "task.failed", {"error": message[:500]})
            return {
                "challenge": updated_challenge,
                "task": repo.task_to_dict(updated_task) if updated_task is not None else None,
            }

    # ------------------------------------------------------------------ live view
    async def live(self, task_id: str) -> dict[str, Any]:
        self._require_task(task_id)
        challenge = repo.get_open_challenge(self._session_factory, task_id)
        state = self._states.get(task_id)
        if state is None or state.page_id is None:
            return {
                "active": False,
                "task_id": task_id,
                "session_id": None,
                "page_id": None,
                "url": None,
                "title": None,
                "headless": None,
                "visible": False,
                "read_only": False,
                "screenshot": None,
                "challenge": challenge,
            }
        browser: Any | None = None
        with contextlib.suppress(Exception):
            browser = self._browser_provider()
        screenshot: dict[str, Any] | None = None
        screenshot_error: str | None = None
        if browser is not None:
            with contextlib.suppress(Exception):
                snapshot = await browser.evaluate(
                    state.session_id, state.page_id, CHALLENGE_SNAPSHOT_SCRIPT, timeout=15.0
                )
                if isinstance(snapshot, dict):
                    state.url = str(snapshot.get("url") or state.url or "")
                    state.title = str(snapshot.get("title") or state.title or "")
            try:
                shot = await browser.screenshot(state.session_id, state.page_id, timeout=20.0)
                if isinstance(shot, dict) and shot.get("base64"):
                    screenshot = {
                        "format": shot.get("format", "png"),
                        "bytes": shot.get("bytes", 0),
                        "base64": shot["base64"],
                    }
            except Exception as exc:  # noqa: BLE001 - live view reports real capture error
                screenshot_error = redact(str(exc))[:200]
        return {
            "active": True,
            "task_id": task_id,
            "session_id": state.session_id,
            "page_id": state.page_id,
            "url": state.url,
            "title": state.title,
            "headless": state.headless,
            "visible": not state.headless,
            "read_only": state.read_only,
            "screenshot": screenshot,
            "screenshot_error": screenshot_error,
            "challenge": challenge,
        }

    # ------------------------------------------------------------------ extraction
    async def extract(
        self,
        task_id: str,
        *,
        selector: str | None = None,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        """Lean Rust HTML-to-Markdown + structured extraction of the live page."""
        task = self._require_task(task_id)
        self._ensure_interactive(task)
        if max_chars is not None and not (1 <= max_chars <= 500_000):
            raise InteractionError("invalid_request", "max_chars must be between 1 and 500000", 422)
        if selector is not None and len(selector) > 400:
            raise InteractionError("invalid_request", "selector exceeds 400 characters", 422)
        async with self._lock(task_id):
            state = self._states.get(task_id)
            if state is None or state.page_id is None:
                raise InteractionError(
                    "no_active_page", "navigate to a page before extracting content", 409
                )
            browser = self._browser()
            try:
                result = await browser.extract(
                    state.session_id,
                    state.page_id,
                    selector=selector,
                    max_chars=max_chars,
                    timeout=60.0,
                )
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, InteractionError):
                    raise
                code = getattr(exc, "code", None)
                if code == "page_not_found":
                    state.page_id = None
                    raise InteractionError(
                        "page_expired",
                        "the browser page is no longer available; navigate again",
                        409,
                    ) from exc
                if code == "session_not_found":
                    await self._close_state(task_id, reason="session_expired")
                    raise InteractionError(
                        "session_expired",
                        "the browser session is no longer available; navigate again",
                        409,
                    ) from exc
                if code in ("invalid_configuration", "invalid_selector"):
                    raise InteractionError(
                        "invalid_selector",
                        "invalid CSS selector or invalid extraction request",
                        422,
                    ) from exc
                raise self._engine_error(exc, "extraction failed") from exc
            structured = result.get("structured") if isinstance(result.get("structured"), dict) else {}
            self.emit(
                task_id,
                "browser.extracted",
                {
                    "page_id": state.page_id,
                    "url": state.url,
                    "title": state.title,
                    "length": result.get("length"),
                    "truncated": bool(result.get("truncated")),
                    "dom_truncated": bool(result.get("dom_truncated")),
                    "word_count": structured.get("word_count"),
                    "selector": selector,
                },
            )
            return result

    # ------------------------------------------------------------------ lifecycle
    async def cancel_task_browser(self, task_id: str, *, reason: str = "task_cancelled") -> None:
        tasks = list(self._action_tasks.get(task_id, set()))
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=3.0
                )
        self._action_tasks.pop(task_id, None)
        challenge = repo.get_open_challenge(self._session_factory, task_id)
        if challenge is not None:
            repo.update_challenge(self._session_factory, challenge["id"], status="cancelled")
        repo.cancel_open_browser_actions(self._session_factory, task_id, reason=reason)
        await self._close_state(task_id, reason=reason)

    async def shutdown(self) -> None:
        for task_id in list(self._action_tasks):
            tasks = list(self._action_tasks.get(task_id, set()))
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        asyncio.gather(*tasks, return_exceptions=True), timeout=3.0
                    )
        self._action_tasks.clear()
        for task_id in list(self._states):
            await self._close_state(task_id, reason="shutdown")

    # ------------------------------------------------------------------ persisted views
    def list_actions(self, task_id: str) -> list[dict[str, Any]]:
        return repo.list_browser_actions(self._session_factory, task_id)

    def list_challenges(self, task_id: str) -> list[dict[str, Any]]:
        return repo.list_challenges(self._session_factory, task_id)
