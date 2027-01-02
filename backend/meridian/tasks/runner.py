"""Background task runner: queue + concurrency limit + LangGraph execution + lifecycle.

One asyncio task ("worker") is spawned per started/resumed/retried task. A semaphore
limits how many workers execute graphs concurrently (`TASK_MAX_CONCURRENT`). Every node
boundary is checkpointed by LangGraph's `AsyncSqliteSaver` (thread_id = task id), so:

- `pause` raises `TaskPaused` at the next node boundary and keeps the checkpoint;
  `resume` continues from that checkpoint with `ainvoke(None, config)`.
- `approval` pauses inside the node via `interrupt()`; the decision endpoint records the
  decision in the database and resumes with `Command(resume=...)`.
- `cancel` cancels the worker asyncio task and marks the task cancelled.
- process shutdown cancels workers and marks interrupted tasks `paused` on the next start
  (they can be resumed from their checkpoint).

The runner is UI-agnostic: it persists events through the repository and publishes them on
the in-process `TaskEventHub` for SSE subscribers.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from meridian.agents.control import RunControl, TaskPaused
from meridian.agents.graph import ResearchDeps, build_graph, safe_error
from meridian.ai.nim_client import NimClient
from meridian.browser.interaction import BrowserInteractionService
from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.db.audit import write_audit
from meridian.engine_client.process import EngineStartError, EngineSupervisor
from meridian.reports.service import cleanup_task_export_files
from meridian.tasks import repository as repo
from meridian.tasks.events import TaskEventHub

logger = get_logger(__name__)

# Hard upper bound on LangGraph super-steps per invocation (uncontrolled-loop guard).
MAX_GRAPH_STEPS = 120


class TaskRunnerError(Exception):
    """Domain error with an HTTP-friendly code/status (mapped by the API layer)."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class TaskRunner:
    def __init__(
        self,
        settings: Settings,
        session_factory: Any,
        supervisor: EngineSupervisor,
        *,
        nim_transport: Any = None,
        browser_provider: Any = None,
        research_transport: Any = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._supervisor = supervisor
        self._browser_override = browser_provider
        self._research_transport = research_transport
        self._nim = NimClient(settings, transport=nim_transport, on_call=self._on_llm_call)
        self.hub = TaskEventHub()
        self.interaction = BrowserInteractionService(
            settings,
            session_factory,
            browser_provider=self._browser_provider,
            emit=self._emit,
            is_busy=lambda task_id: self._active_worker(task_id) is not None,
        )
        self._checkpointer_cm: Any = None
        self._checkpointer: AsyncSqliteSaver | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._controls: dict[str, RunControl] = {}
        self._lock = asyncio.Lock()
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._settings.data_dir.mkdir(parents=True, exist_ok=True)
        checkpoint_path = self._settings.data_dir / "checkpoints.sqlite"
        self._checkpointer_cm = AsyncSqliteSaver.from_conn_string(str(checkpoint_path))
        self._checkpointer = await self._checkpointer_cm.__aenter__()
        self._semaphore = asyncio.Semaphore(self._settings.task_max_concurrent)
        self._stopping = False
        recovered = repo.mark_interrupted_tasks_paused(self._session_factory)
        for task in recovered:
            logger.info("task_interrupted_by_restart", extra=log_extra(task_id=task["id"]))
            self._emit(task["id"], "task.paused", task.get("current_phase"), {"reason": "interrupted_by_restart"})
        if recovered:
            logger.warning("tasks_recovered_after_restart", extra=log_extra(count=len(recovered)))

    async def stop(self) -> None:
        self._stopping = True
        workers = [w for w in self._workers.values() if not w.done()]
        for worker in workers:
            worker.cancel()
        if workers:
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(
                    asyncio.gather(*workers, return_exceptions=True), timeout=8.0
                )
        self._workers.clear()
        self._controls.clear()
        with contextlib.suppress(Exception):
            await self.interaction.shutdown()
        if self._checkpointer_cm is not None:
            with contextlib.suppress(Exception):
                await self._checkpointer_cm.__aexit__(None, None, None)
            self._checkpointer_cm = None
            self._checkpointer = None

    @property
    def running_count(self) -> int:
        return sum(1 for w in self._workers.values() if not w.done())

    # ------------------------------------------------------------------ helpers
    def _on_llm_call(self, record: dict[str, Any]) -> None:
        try:
            repo.record_llm_call(self._session_factory, record)
        except Exception:  # noqa: BLE001 - LLM call logging must never break the call
            logger.warning("llm_call_record_failed")

    def _browser_provider(self) -> Any | None:
        if self._browser_override is not None:
            return self._browser_override
        try:
            return self._supervisor.build_client(default_timeout=30.0)
        except EngineStartError:
            return None

    def _emit(
        self,
        task_id: str,
        event_type: str,
        phase: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        try:
            event = repo.add_event(
                self._session_factory, task_id, event_type, phase=phase, payload=payload or {}
            )
            self.hub.publish(event)
        except Exception:  # noqa: BLE001 - event emission must never abort a task
            logger.exception("task_event_emit_failed", extra=log_extra(task_id=task_id, type=event_type))

    def _require(self, task_id: str) -> Any:
        task = repo.get_task(self._session_factory, task_id)
        if task is None:
            raise TaskRunnerError("task_not_found", f"task '{task_id}' was not found", 404)
        return task

    def _require_or_none(self, task_id: str) -> Any:
        return repo.get_task(self._session_factory, task_id)

    def _active_worker(self, task_id: str) -> asyncio.Task[None] | None:
        worker = self._workers.get(task_id)
        if worker is not None and not worker.done():
            return worker
        return None

    async def _settle_worker(self, task_id: str, timeout: float = 15.0) -> None:
        """Wait briefly for a worker that already persisted its final transition.

        A worker sets the task status (e.g. `awaiting_approval` / `completed`) just before it
        returns and closes its browser session. A command that arrives in that small window
        must not be rejected with a transient 409, so callers wait (bounded) for it to finish.
        """
        worker = self._workers.get(task_id)
        if worker is None or worker.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(worker), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TaskRunnerError("task_active", "task worker is still finishing", 409) from exc
        except asyncio.CancelledError:
            if not worker.done():
                raise
        except Exception:  # noqa: BLE001 - worker failures are handled inside _run
            pass

    def _schedule(self, task_id: str, *, resume: bool, command: Any = None, fresh: bool = False) -> None:
        if self._active_worker(task_id) is not None:
            raise TaskRunnerError("task_active", "task already has an active worker", 409)
        control = RunControl()
        self._controls[task_id] = control
        worker = asyncio.create_task(
            self._run(task_id, control, resume=resume, command=command, fresh=fresh),
            name=f"meridian-task-{task_id[:8]}",
        )
        self._workers[task_id] = worker

    def _audit(self, action: str, task_id: str, details: dict[str, Any] | None = None) -> None:
        with self._session_factory() as session:
            write_audit(session, actor="user", action=action, resource=f"task:{task_id}", details=details)
            session.commit()

    # ------------------------------------------------------------------ public commands
    async def create_task(
        self,
        *,
        prompt: str,
        title: str | None = None,
        output_schema: dict[str, Any] | None = None,
        config: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        auto_start: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        task, created = repo.create_task(
            self._session_factory,
            prompt=prompt,
            title=title,
            output_schema=output_schema,
            config=config,
            idempotency_key=idempotency_key,
        )
        if not created:
            return repo.task_to_dict(task), False
        self._audit("task.create", task.id, {"title": task.title})
        self._emit(task.id, "task.created", None, {"title": task.title, "prompt_chars": len(task.prompt)})
        result = repo.task_to_dict(task)
        if auto_start:
            result = await self.start_task(task.id)
        return result, True

    async def start_task(self, task_id: str) -> dict[str, Any]:
        async with self._lock:
            task = self._require(task_id)
            if task.status != repo.STATUS_CREATED:
                raise TaskRunnerError(
                    "invalid_state",
                    f"only tasks in status 'created' can be started (current: {task.status})",
                )
            self._audit("task.start", task_id)
            repo.update_task(
                self._session_factory,
                task_id,
                status=repo.STATUS_QUEUED,
                started_at=task.started_at or repo.utcnow(),
                finished_at=None,
                error=None,
            )
            self._emit(task_id, "task.queued", None, {})
            self._schedule(task_id, resume=False)
            return repo.task_to_dict(self._require(task_id))

    async def pause_task(self, task_id: str) -> dict[str, Any]:
        async with self._lock:
            task = self._require(task_id)
            if task.status not in (repo.STATUS_QUEUED, repo.STATUS_RUNNING):
                raise TaskRunnerError(
                    "invalid_state",
                    f"only queued or running tasks can be paused (current: {task.status})",
                )
            control = self._controls.get(task_id)
            worker = self._active_worker(task_id)
            if control is None or worker is None:
                raise TaskRunnerError("invalid_state", "task has no active worker to pause")
            control.pause_requested = True
            self._audit("task.pause", task_id)
            self._emit(task_id, "task.pause_requested", task.current_phase, {})
            if task.status == repo.STATUS_QUEUED:
                # Not executing yet: cancel the waiting worker; the worker records `paused`.
                worker.cancel()
                await asyncio.sleep(0)
            return repo.task_to_dict(self._require(task_id))

    async def resume_task(self, task_id: str) -> dict[str, Any]:
        async with self._lock:
            task = self._require(task_id)
            if task.status != repo.STATUS_PAUSED:
                raise TaskRunnerError(
                    "invalid_state",
                    f"only paused tasks can be resumed (current: {task.status})",
                )
            await self._settle_worker(task_id)
            self._audit("task.resume", task_id)
            repo.update_task(self._session_factory, task_id, status=repo.STATUS_QUEUED, error=None)
            self._emit(task_id, "task.resumed", task.current_phase, {})
            self._schedule(task_id, resume=True)
            return repo.task_to_dict(self._require(task_id))

    async def cancel_task(self, task_id: str) -> dict[str, Any]:
        async with self._lock:
            task = self._require(task_id)
            if task.status in repo.TERMINAL_STATUSES:
                raise TaskRunnerError("invalid_state", f"task is already {task.status}")
            self._audit("task.cancel", task_id)
            if task.status == repo.STATUS_PAUSED:
                await self.interaction.cancel_task_browser(task_id, reason="cancelled_by_user")
                repo.cancel_pending_approvals(self._session_factory, task_id, reason="task cancelled by user")
                self._finish_cancelled(task_id, "cancelled_by_user")
                return repo.task_to_dict(self._require(task_id))
            if task.status in (repo.STATUS_AWAITING_APPROVAL, repo.STATUS_NEEDS_INTERVENTION):
                await self.interaction.cancel_task_browser(task_id, reason="cancelled_by_user")
                repo.cancel_pending_approvals(self._session_factory, task_id, reason="task cancelled by user")
                self._finish_cancelled(task_id, "cancelled_by_user")
                return repo.task_to_dict(self._require(task_id))
            control = self._controls.get(task_id)
            worker = self._active_worker(task_id)
            if control is not None:
                control.cancel_requested = True
            if worker is not None:
                worker.cancel()
                await asyncio.sleep(0)
            else:
                await self.interaction.cancel_task_browser(task_id, reason="cancelled_by_user")
                repo.cancel_pending_approvals(self._session_factory, task_id, reason="task cancelled by user")
                self._finish_cancelled(task_id, "cancelled_by_user")
            return repo.task_to_dict(self._require(task_id))

    async def retry_task(self, task_id: str) -> dict[str, Any]:
        async with self._lock:
            task = self._require(task_id)
            if task.status not in (repo.STATUS_FAILED, repo.STATUS_CANCELLED, repo.STATUS_COMPLETED):
                raise TaskRunnerError(
                    "invalid_state",
                    f"only finished tasks (completed/failed/cancelled) can be retried (current: {task.status})",
                )
            await self._settle_worker(task_id)
            if self._active_worker(task_id) is not None:
                raise TaskRunnerError("task_active", "task worker is still finishing", 409)
            await self.interaction.cancel_task_browser(task_id, reason="task_retried")
            self._audit("task.retry", task_id, {"previous_status": task.status})
            repo.reset_task_for_retry(self._session_factory, task_id)
            repo.update_task(
                self._session_factory, task_id, status=repo.STATUS_QUEUED, started_at=repo.utcnow()
            )
            self._emit(task_id, "task.retried", None, {"previous_status": task.status})
            self._schedule(task_id, resume=False, fresh=True)
            return repo.task_to_dict(self._require(task_id))

    async def delete_task(self, task_id: str) -> None:
        async with self._lock:
            task = self._require(task_id)
            if task.status in (
                repo.STATUS_QUEUED,
                repo.STATUS_RUNNING,
                repo.STATUS_AWAITING_APPROVAL,
                repo.STATUS_NEEDS_INTERVENTION,
            ):
                raise TaskRunnerError(
                    "task_active", f"task is {task.status}; cancel it before deleting", 409
                )
            await self._settle_worker(task_id)
            if self._active_worker(task_id) is not None:
                raise TaskRunnerError("task_active", "task worker is still finishing", 409)
            await self.interaction.cancel_task_browser(task_id, reason="task_deleted")
            self._audit("task.delete", task_id, {"title": task.title})
            if self._checkpointer is not None:
                with contextlib.suppress(Exception):
                    await self._checkpointer.adelete_thread(task_id)
            self._controls.pop(task_id, None)
            self._workers.pop(task_id, None)
            cleanup_task_export_files(
                self._session_factory, self._settings.resolved_export_dir, task_id
            )
            repo.delete_task(self._session_factory, task_id)

    async def decide_approval(
        self, approval_id: str, *, approved: bool, reason: str | None, decided_by: str = "user"
    ) -> dict[str, Any]:
        async with self._lock:
            approval = repo.get_approval(self._session_factory, approval_id)
            if approval is None:
                raise TaskRunnerError("approval_not_found", f"approval '{approval_id}' was not found", 404)
            if approval["status"] != "pending":
                raise TaskRunnerError("invalid_state", f"approval is already {approval['status']}")
            task = self._require(approval["task_id"])
            if approval["action_type"] == "browser_action":
                return await self._decide_browser_action(
                    approval,
                    task=task,
                    approved=approved,
                    reason=reason,
                    decided_by=decided_by,
                )
            if task.status != repo.STATUS_AWAITING_APPROVAL:
                raise TaskRunnerError(
                    "invalid_state",
                    f"task is not awaiting approval (current: {task.status})",
                )
            await self._settle_worker(task.id)
            if self._active_worker(task.id) is not None:
                raise TaskRunnerError("task_active", "task worker is still active", 409)
            decided = repo.decide_approval(
                self._session_factory,
                approval_id,
                approved=approved,
                reason=reason,
                decided_by=decided_by,
            )
            if decided is None:
                raise TaskRunnerError("invalid_state", "approval is no longer pending")
            self._audit(
                "approval.decide",
                task.id,
                {"approval_id": approval_id, "decision": decided["status"], "reason": reason},
            )
            repo.update_task(self._session_factory, task.id, status=repo.STATUS_QUEUED, error=None)
            self._emit(
                task.id,
                "task.resumed",
                task.current_phase,
                {"reason": "approval_decided", "decision": decided["status"]},
            )
            command = Command(
                resume={"decision": "approved" if approved else "rejected", "reason": reason}
            )
            self._schedule(task.id, resume=True, command=command)
            return {
                "approval": decided,
                "task": repo.task_to_dict(self._require(task.id)),
            }

    async def _decide_browser_action(
        self,
        approval: dict[str, Any],
        *,
        task: Any,
        approved: bool,
        reason: str | None,
        decided_by: str,
    ) -> dict[str, Any]:
        """Decide an approval that gates a consequential browser action (Phase 4).

        The `approvals` row is the sole source of truth: only an `approved` row releases the
        stored action to the engine; a rejection marks the action rejected and never runs it.
        """
        if task.status in repo.TERMINAL_STATUSES or task.status in (
            repo.STATUS_QUEUED,
            repo.STATUS_AWAITING_APPROVAL,
            repo.STATUS_PAUSED,
            repo.STATUS_NEEDS_INTERVENTION,
        ) or self._active_worker(task.id) is not None:
            raise TaskRunnerError(
                "invalid_state",
                f"task is {task.status}; browser action approval cannot be decided",
            )
        payload = approval.get("payload") or {}
        action_id = str(payload.get("browser_action_id") or "")
        record = (
            repo.get_browser_action_record(self._session_factory, action_id) if action_id else None
        )
        if record is None or record["task_id"] != task.id:
            raise TaskRunnerError(
                "action_not_found", "the browser action for this approval was not found", 404
            )
        if record["status"] != "awaiting_approval":
            raise TaskRunnerError(
                "invalid_state", f"browser action is already {record['status']}"
            )
        decided = repo.decide_approval(
            self._session_factory,
            approval["id"],
            approved=approved,
            reason=reason,
            decided_by=decided_by,
        )
        if decided is None:
            raise TaskRunnerError("invalid_state", "approval is no longer pending")
        self._audit(
            "approval.decide",
            task.id,
            {
                "approval_id": approval["id"],
                "decision": decided["status"],
                "reason": reason,
                "action_type": "browser_action",
                "browser_action_id": action_id,
            },
        )
        self._emit(
            task.id,
            "approval.decided",
            "browser_interaction",
            {
                "approval_id": approval["id"],
                "decision": decided["status"],
                "reason": reason,
                "browser_action_id": action_id,
            },
        )
        if approved:
            repo.update_browser_action(self._session_factory, action_id, status="approved")
            self._emit(
                task.id,
                "action.approved",
                "browser_interaction",
                {
                    "action_id": action_id,
                    "action": record["action"],
                    "approval_id": approval["id"],
                },
            )
            await self.interaction.start_approved_action(task.id, action_id)
        else:
            self.interaction.reject_action(task.id, action_id, reason)
        return {
            "approval": decided,
            "task": repo.task_to_dict(self._require(task.id)),
        }

    # ------------------------------------------------------------------ worker
    async def _run(
        self,
        task_id: str,
        control: RunControl,
        *,
        resume: bool,
        command: Any,
        fresh: bool,
    ) -> None:
        semaphore = self._semaphore
        assert semaphore is not None
        acquired = False
        try:
            await semaphore.acquire()
            acquired = True
            if self._stopping:
                return
            if control.cancel_requested:
                self._finish_cancelled(task_id, "cancelled_by_user")
                return
            if control.pause_requested:
                self._finish_paused(task_id, "paused_by_user")
                return
            await self._execute(task_id, control, resume=resume, command=command, fresh=fresh)
        except asyncio.CancelledError:
            if control.cancel_requested:
                self._finish_cancelled(task_id, "cancelled_by_user")
            elif control.pause_requested:
                self._finish_paused(task_id, "paused_by_user")
            else:
                # Shutdown / external cancellation: keep the checkpoint for resume.
                self._finish_paused(task_id, "interrupted_by_shutdown")
        except TaskPaused:
            if control.cancel_requested:
                self._finish_cancelled(task_id, "cancelled_by_user")
            else:
                self._finish_paused(task_id, "paused_by_user")
        except Exception as exc:  # noqa: BLE001 - never let a worker crash silently
            logger.exception("task_worker_crashed", extra=log_extra(task_id=task_id))
            with contextlib.suppress(Exception):
                self._finish_failed(task_id, safe_error(exc))
        finally:
            if acquired:
                semaphore.release()

    async def _execute(
        self,
        task_id: str,
        control: RunControl,
        *,
        resume: bool,
        command: Any,
        fresh: bool,
    ) -> None:
        task = repo.get_task(self._session_factory, task_id)
        if task is None:
            return
        checkpointer = self._checkpointer
        assert checkpointer is not None
        if fresh:
            with contextlib.suppress(Exception):
                await checkpointer.adelete_thread(task_id)
        deps = ResearchDeps(
            settings=self._settings,
            session_factory=self._session_factory,
            nim=self._nim,
            hub=self.hub,
            control=control,
            browser_provider=self._browser_provider,
            allow_private_urls=self._settings.engine_allow_private_hosts,
            http_transport=self._research_transport,
        )
        graph = build_graph(deps, checkpointer)
        config: dict[str, Any] = {
            "configurable": {"thread_id": task_id},
            "recursion_limit": MAX_GRAPH_STEPS,
        }
        initial = {"task_id": task_id, "prompt": task.prompt, "title": task.title}
        try:
            repo.update_task(
                self._session_factory, task_id, status=repo.STATUS_RUNNING, error=None, finished_at=None
            )
            if not resume:
                self._emit(task_id, "task.started", task.current_phase, {})
                await graph.ainvoke(initial, config)
            else:
                snapshot = await graph.aget_state(config)
                if not snapshot.values:
                    graph_input: Any = initial  # nothing checkpointed yet: run from scratch
                else:
                    graph_input = command if command is not None else None
                await graph.ainvoke(graph_input, config)
            await self._after_invoke(task_id, graph, config)
        finally:
            try:
                await asyncio.shield(deps.close_browser())
            except Exception:  # noqa: BLE001 - cleanup is best effort
                logger.warning("task_browser_cleanup_failed", extra=log_extra(task_id=task_id))

    async def _after_invoke(self, task_id: str, graph: Any, config: dict[str, Any]) -> None:
        snapshot = await graph.aget_state(config)
        values = dict(snapshot.values or {})
        if snapshot.interrupts:
            raw = snapshot.interrupts[0].value
            payload = raw if isinstance(raw, dict) else {}
            repo.update_task(
                self._session_factory, task_id, status=repo.STATUS_AWAITING_APPROVAL, current_phase="approval"
            )
            self._emit(
                task_id,
                "task.awaiting_approval",
                "approval",
                {
                    "approval_id": payload.get("approval_id"),
                    "description": payload.get("description"),
                    "risk_level": payload.get("risk_level"),
                },
            )
            return
        status = values.get("status")
        if status == "completed":
            self._finish_completed(task_id, values)
        elif status == "cancelled":
            self._finish_cancelled(task_id, "rejected_by_user", error=values.get("error"))
        else:
            self._finish_failed(task_id, values.get("error") or "task failed")

    # ------------------------------------------------------------------ terminal transitions
    def _finish_completed(self, task_id: str, values: dict[str, Any]) -> None:
        report = values.get("report") or {}
        repo.update_task(
            self._session_factory,
            task_id,
            status=repo.STATUS_COMPLETED,
            current_phase="completed",
            error=None,
            finished_at=repo.utcnow(),
        )
        self._emit(
            task_id,
            "task.completed",
            "completed",
            {
                "verified": report.get("verified_count", 0),
                "unverified": report.get("unverified_count", 0),
                "sources": len(report.get("sources") or []),
            },
        )

    def _finish_failed(self, task_id: str, message: str) -> None:
        task = repo.get_task(self._session_factory, task_id)
        if task is None:
            return
        phase = task.current_phase
        repo.update_task(
            self._session_factory,
            task_id,
            status=repo.STATUS_FAILED,
            error=message[:500],
            finished_at=repo.utcnow(),
        )
        self._emit(task_id, "task.failed", phase, {"error": message[:500]})

    def _finish_cancelled(self, task_id: str, reason: str, *, error: str | None = None) -> None:
        task = repo.get_task(self._session_factory, task_id)
        if task is None:
            return
        phase = task.current_phase
        repo.update_task(
            self._session_factory,
            task_id,
            status=repo.STATUS_CANCELLED,
            error=error[:500] if error else None,
            finished_at=repo.utcnow(),
        )
        self._emit(task_id, "task.cancelled", phase, {"reason": reason})

    def _finish_paused(self, task_id: str, reason: str) -> None:
        task = repo.get_task(self._session_factory, task_id)
        if task is None:
            return
        phase = task.current_phase
        repo.update_task(self._session_factory, task_id, status=repo.STATUS_PAUSED, error=None)
        self._emit(task_id, "task.paused", phase, {"reason": reason})
