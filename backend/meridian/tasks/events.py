"""In-process pub/sub hub for live task events (SSE). Persisted history is the source of truth."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

TERMINAL_EVENTS = frozenset({"task.completed", "task.failed", "task.cancelled"})


class TaskEventHub:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def subscribe(self, task_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        self._subscribers[task_id].add(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        subscribers = self._subscribers.get(task_id)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(task_id, None)

    def publish(self, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(str(event.get("task_id")), set())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # Slow consumer: drop the live copy; the client can replay persisted events.
                continue

    def subscriber_count(self, task_id: str) -> int:
        return len(self._subscribers.get(task_id, set()))
