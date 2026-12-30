"""Async sliding-window rate limiter for hosted LLM calls.

Defaults to 30 requests/minute to stay safely beneath typical 32-40 RPM free-tier
NVIDIA NIM limits across concurrent tasks sharing a single `NimClient`.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable

Clock = Callable[[], float]
Sleeper = Callable[[float], Awaitable[None]]


class AsyncRateLimiter:
    def __init__(
        self,
        requests_per_minute: int,
        *,
        window_seconds: float = 60.0,
        clock: Clock | None = None,
        sleep: Sleeper | None = None,
    ) -> None:
        self._rpm = max(0, int(requests_per_minute))
        self._window = float(window_seconds)
        self._clock: Clock = clock or time.monotonic
        self._sleep: Sleeper = sleep or asyncio.sleep
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    @property
    def requests_per_minute(self) -> int:
        return self._rpm

    @property
    def enabled(self) -> bool:
        return self._rpm > 0

    async def acquire(self) -> float:
        """Wait until a request slot is available. Returns total seconds waited."""
        if self._rpm <= 0:
            return 0.0

        waited = 0.0
        while True:
            async with self._lock:
                now = self._clock()
                cutoff = now - self._window
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()
                if len(self._timestamps) < self._rpm:
                    self._timestamps.append(now)
                    return waited
                wait_for = max(0.0, self._timestamps[0] + self._window - now)
            await self._sleep(wait_for)
            waited += wait_for
