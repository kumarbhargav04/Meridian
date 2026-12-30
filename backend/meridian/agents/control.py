"""Run control flags and internal control-flow exceptions."""

from __future__ import annotations

from dataclasses import dataclass


class TaskPaused(Exception):
    """Raised at a node boundary when a pause was requested (state is checkpointed)."""


class TaskExecutionError(Exception):
    """A task failed; the message is safe to persist on the task row."""


@dataclass
class RunControl:
    pause_requested: bool = False
    cancel_requested: bool = False
    pause_reason: str | None = None
