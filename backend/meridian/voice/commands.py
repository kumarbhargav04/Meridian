"""Voice command parser and executor.

Voice commands call exactly the same `TaskRunner` methods as the REST API (and therefore
use the same task lifecycle, permission checks and approval system). The parser supports
English commands plus common romanised Telugu command phrases; free-form prompted commands
create a research task with the same validation and length limits as `POST /api/tasks`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from meridian.core.logging import get_logger
from meridian.tasks import repository as repo
from meridian.tasks.runner import TaskRunner, TaskRunnerError

logger = get_logger("meridian.voice.commands")

MAX_PROMPT_CHARS = 8000  # parity with routes_tasks.MAX_PROMPT_CHARS
MIN_PROMPT_CHARS = 3

CommandIntent = Literal[
    "create_task",
    "start_task",
    "pause_task",
    "resume_task",
    "cancel_task",
    "retry_task",
    "approve",
    "reject",
    "select_task",
    "help",
    "unknown",
    "unclear",
]

_HELP_TEXT = (
    "You can say: create task followed by your research question; start, pause, resume, "
    "cancel or retry task with a task id; approve or reject with an approval id; or "
    "select task followed by an id."
)

_WAKE_PREFIX_RE = re.compile(r"^(?:hey\s+|ok\s+)?meridian(?=$|[\s,:-])[\s,:-]*", re.IGNORECASE)
_CREATE_RE = re.compile(
    r"^(?:create|new|add)\s+(?:a\s+)?(?:research\s+)?task(?:\s+(?:about|on|for))?\s*[:\-]?\s*(.+)$",
    re.IGNORECASE,
)
_RESEARCH_RE = re.compile(
    r"^(?:research|look\s+into|find\s+out\s+about|investigate)\s+(.+)$", re.IGNORECASE
)
_KOTHA_TASK_RE = re.compile(
    r"^(?:kotha|kotta|new)\s+task\s*[:\-]?\s*(.+)$", re.IGNORECASE
)
_LIFECYCLE_RE = re.compile(
    r"^(start|pause|resume|cancel|retry)(?:\s+task(?:\s+|$)|\s+)?(?:(?:number|id)\s+)?(.*)$",
    re.IGNORECASE,
)
_APPROVE_RE = re.compile(
    r"^(approve|reject|accept|deny)(?:\s+(?:task|approval|request)(?:\s+|$)|\s+)?"
    r"(?:(?:id|number)\s+)?(.*)$",
    re.IGNORECASE,
)
_SELECT_RE = re.compile(
    r"^(?:select|use|switch\s+to|focus\s+on)\s+task(?:\s+(?:number|id))?\s*[:\-]?\s*(.+)$",
    re.IGNORECASE,
)
_HELP_RE = re.compile(r"^(?:help|what\s+can\s+i\s+say|commands|voice\s+help)\??$", re.IGNORECASE)

# Romanised Telugu / Tenglish command phrases mapped to canonical English commands.
_ROMANIZED_COMMANDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:pause|stop)\s+cheyyi(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "pause"),
    (re.compile(r"^(?:aapandi|aapu)(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "pause"),
    (re.compile(r"^(?:resume|continue)\s+cheyyi(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "resume"),
    (re.compile(r"^(?:cancel|raddhu)\s+cheyyi(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "cancel"),
    (re.compile(r"^retry\s+cheyyi(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "retry"),
    (re.compile(r"^(?:start|modalu)\s+(?:cheyyi|petu)(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "start"),
    (re.compile(r"^approve\s+cheyyandi(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "approve"),
    (re.compile(r"^reject\s+cheyyandi(?:\s+task(?:\s+|$)|\s+)?(.*)$", re.IGNORECASE), "reject"),
)

_APPROVE_REASON_RE = re.compile(r"(?:^|\s+)because\s+", re.IGNORECASE)


@dataclass
class ParsedCommand:
    intent: CommandIntent
    argument: str | None = None
    reason: str | None = None


@dataclass
class CommandResult:
    ok: bool
    intent: CommandIntent
    speech: str
    task_id: str | None = None
    approval_id: str | None = None
    task: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "intent": self.intent,
            "speech": self.speech,
            "task_id": self.task_id,
            "approval_id": self.approval_id,
            "task": self.task,
            "approval": self.approval,
            "data": self.data,
            "error_code": self.error_code,
        }


def strip_wake_phrase(text: str) -> str:
    cleaned = " ".join((text or "").split())
    return _WAKE_PREFIX_RE.sub("", cleaned).strip()


def parse_voice_command(text: str) -> ParsedCommand:
    """Parse a transcript into a structured command without side effects."""

    cleaned = strip_wake_phrase(text)
    if not cleaned:
        return ParsedCommand(intent="unknown")
    if _HELP_RE.match(cleaned):
        return ParsedCommand(intent="help")

    if match := _KOTHA_TASK_RE.match(cleaned):
        prompt = match.group(1).strip()
        return ParsedCommand(intent="create_task", argument=prompt)
    if match := _CREATE_RE.match(cleaned):
        prompt = match.group(1).strip()
        return ParsedCommand(intent="create_task", argument=prompt)
    if match := _RESEARCH_RE.match(cleaned):
        prompt = match.group(1).strip()
        return ParsedCommand(intent="create_task", argument=prompt)

    for pattern, canonical in _ROMANIZED_COMMANDS:
        if match := pattern.match(cleaned):
            arg = (match.group(1) or "").strip() or None
            if canonical in ("approve", "reject"):
                reason = None
                if arg and (reason_match := _APPROVE_REASON_RE.search(arg)):
                    reason = arg[reason_match.end() :].strip() or None
                    arg = arg[: reason_match.start()].strip() or None
                arg = _strip_id_prefix(arg)
                return ParsedCommand(
                    intent="approve" if canonical == "approve" else "reject",
                    argument=arg,
                    reason=reason,
                )
            return ParsedCommand(intent=f"{canonical}_task", argument=_strip_id_prefix(arg))  # type: ignore[arg-type]

    if match := _SELECT_RE.match(cleaned):
        return ParsedCommand(intent="select_task", argument=_strip_id_prefix(match.group(1).strip()))

    if match := _APPROVE_RE.match(cleaned):
        verb = match.group(1).lower()
        arg = (match.group(2) or "").strip() or None
        reason = None
        if arg and (reason_match := _APPROVE_REASON_RE.search(arg)):
            reason = arg[reason_match.end() :].strip() or None
            arg = arg[: reason_match.start()].strip() or None
        arg = _strip_id_prefix(arg)
        return ParsedCommand(
            intent="approve" if verb in ("approve", "accept") else "reject",
            argument=arg,
            reason=reason,
        )

    if match := _LIFECYCLE_RE.match(cleaned):
        action = match.group(1).lower()
        arg = (match.group(2) or "").strip() or None
        return ParsedCommand(intent=f"{action}_task", argument=_strip_id_prefix(arg))  # type: ignore[arg-type]

    return ParsedCommand(intent="unknown")


def _strip_id_prefix(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip()
    cleaned = re.sub(r"^(?:task|number|id)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    # A task id is a single token; ignore trailing chatter after the id.
    token = cleaned.split()[0] if cleaned else ""
    token = token.strip(".,;:!?\"'")
    return token or None


def _validate_prompt(prompt: str | None) -> str:
    cleaned = " ".join((prompt or "").split())
    if len(cleaned) < MIN_PROMPT_CHARS:
        raise TaskRunnerError(
            "invalid_prompt",
            "prompt must contain at least 3 non-whitespace characters",
            422,
        )
    if len(cleaned) > MAX_PROMPT_CHARS:
        raise TaskRunnerError(
            "invalid_prompt",
            f"prompt must be at most {MAX_PROMPT_CHARS} characters",
            422,
        )
    return cleaned


class VoiceCommandExecutor:
    """Executes parsed voice commands through the shared `TaskRunner` API."""

    def __init__(self, runner: TaskRunner, session_factory: Any) -> None:
        self.runner = runner
        self.factory = session_factory

    def _resolve_task_id(self, argument: str | None, context_task_id: str | None) -> str:
        if argument:
            exact = repo.get_task(self.factory, argument)
            if exact is not None:
                return exact.id
            lowered = argument.lower()
            # Prefix matching requires scanning task ids; tasks are not auto-selected
            # globally, so a misheard utterance can never act on an unrelated task.
            matches = [
                task.id
                for task in repo.list_tasks(self.factory, limit=10_000)
                if task.id.lower().startswith(lowered)
            ]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise TaskRunnerError(
                    "ambiguous_task_id",
                    f"more than one task matches '{argument}'; use a longer id",
                    422,
                )
            raise TaskRunnerError("task_not_found", f"task '{argument}' was not found", 404)
        if context_task_id:
            task = repo.get_task(self.factory, context_task_id)
            if task is None:
                raise TaskRunnerError(
                    "task_not_found", f"task '{context_task_id}' was not found", 404
                )
            return task.id
        raise TaskRunnerError(
            "task_id_required",
            "say which task by id, or select a task first",
            422,
        )

    def _resolve_approval(
        self, argument: str | None, context_task_id: str | None
    ) -> tuple[str, dict[str, Any]]:
        if argument:
            approval = repo.get_approval(self.factory, argument)
            if approval is not None:
                return approval["id"], approval
            # Allow a task id as shorthand for its pending approval.
            task = repo.get_task(self.factory, argument)
            if task is not None:
                pending = repo.get_pending_approval(self.factory, task.id)
                if pending is not None:
                    return pending["id"], pending
                raise TaskRunnerError(
                    "approval_not_found", f"task '{task.id}' has no pending approval", 404
                )
            raise TaskRunnerError("approval_not_found", f"approval '{argument}' was not found", 404)

        if context_task_id:
            task = repo.get_task(self.factory, context_task_id)
            if task is None:
                raise TaskRunnerError(
                    "task_not_found", f"task '{context_task_id}' was not found", 404
                )
            pending = repo.get_pending_approval(self.factory, task.id)
            if pending is not None:
                return pending["id"], pending
            raise TaskRunnerError(
                "approval_not_found", "the selected task has no pending approval", 404
            )

        # Never guess a global pending approval: require an explicit id or a selected task.
        raise TaskRunnerError(
            "approval_id_required",
            "say the approval id or a task id, or select a task first",
            422,
        )

    async def execute(
        self,
        text: str,
        *,
        context_task_id: str | None = None,
        language: str | None = None,
    ) -> tuple[CommandResult, str | None]:
        """Run a transcript. Returns (result, updated task context)."""

        parsed = parse_voice_command(text)
        context = context_task_id
        # Reconcile stale session context (task deleted after the session started).
        if context and repo.get_task(self.factory, context) is None:
            context = None
        try:
            result, context = await self._dispatch(parsed, context_task_id=context)
        except TaskRunnerError as exc:
            result = CommandResult(
                ok=False,
                intent=parsed.intent if parsed.intent != "unknown" else "unknown",
                speech=self._error_speech(exc),
                task_id=context,
                error_code=exc.code,
                data={"status_code": exc.status_code},
            )
        return result, context

    @staticmethod
    def _error_speech(exc: TaskRunnerError) -> str:
        return f"I couldn't do that: {exc.message}. Nothing was changed."

    async def _dispatch(
        self, parsed: ParsedCommand, *, context_task_id: str | None
    ) -> tuple[CommandResult, str | None]:
        intent = parsed.intent
        context = context_task_id
        if intent == "unknown":
            return (
                CommandResult(
                    ok=False,
                    intent="unknown",
                    speech=f"I didn't recognize a command. {_HELP_TEXT}",
                    task_id=context,
                    error_code="unrecognized_command",
                ),
                context,
            )
        if intent == "help":
            return CommandResult(ok=True, intent="help", speech=_HELP_TEXT, task_id=context), context
        if intent == "select_task":
            task_id = self._resolve_task_id(parsed.argument, context_task_id)
            assert task_id is not None
            task = repo.get_task(self.factory, task_id)
            if task is None:
                raise TaskRunnerError("task_not_found", f"task '{task_id}' was not found", 404)
            data = repo.task_to_dict(task)
            return (
                CommandResult(
                    ok=True,
                    intent="select_task",
                    speech=f"Selected task {data['title']}, status {data['status']}.",
                    task_id=task_id,
                    task=data,
                ),
                task_id,
            )
        if intent == "create_task":
            prompt = _validate_prompt(parsed.argument)
            task, created = await self.runner.create_task(prompt=prompt, auto_start=True)
            task_id = task["id"]
            speech = (
                f"Started a new research task: {task['title']}."
                if created
                else f"Task {task['title']} already exists."
            )
            return (
                CommandResult(
                    ok=True,
                    intent="create_task",
                    speech=speech,
                    task_id=task_id,
                    task=task,
                    data={"created": created, "prompt": prompt},
                ),
                task_id,
            )
        if intent in ("start_task", "pause_task", "resume_task", "cancel_task", "retry_task"):
            task_id = self._resolve_task_id(parsed.argument, context_task_id)
            assert task_id is not None
            if intent == "start_task":
                task = await self.runner.start_task(task_id)
                speech = f"Started task {task['title']}."
            elif intent == "pause_task":
                task = await self.runner.pause_task(task_id)
                speech = f"Paused task {task['title']}."
            elif intent == "resume_task":
                task = await self.runner.resume_task(task_id)
                speech = f"Resumed task {task['title']}."
            elif intent == "cancel_task":
                task = await self.runner.cancel_task(task_id)
                speech = f"Cancelled task {task['title']}."
            else:
                task = await self.runner.retry_task(task_id)
                speech = f"Retried task {task['title']}."
            return (
                CommandResult(
                    ok=True,
                    intent=intent,
                    speech=speech,
                    task_id=task["id"],
                    task=task,
                ),
                task["id"],
            )
        if intent in ("approve", "reject"):
            approval_id, approval = self._resolve_approval(parsed.argument, context_task_id)
            decision = await self.runner.decide_approval(
                approval_id,
                approved=intent == "approve",
                reason=parsed.reason,
            )
            decided = decision["approval"]
            task = decision["task"]
            word = "Approved" if intent == "approve" else "Rejected"
            speech = f"{word} the request for task {task['title']}."
            return (
                CommandResult(
                    ok=True,
                    intent=intent,
                    speech=speech,
                    task_id=task["id"],
                    approval_id=approval_id,
                    task=task,
                    approval=decided,
                ),
                task["id"],
            )
        return (  # pragma: no cover - defensive
            CommandResult(ok=False, intent="unknown", speech=_HELP_TEXT, task_id=context),
            context,
        )
