"""Unit tests for the client-side sliding-window NIM rate limiter."""

from __future__ import annotations

import json

import httpx
import pytest

from meridian.ai.nim_client import NimClient
from meridian.ai.rate_limiter import AsyncRateLimiter
from meridian.core.config import Settings


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


async def test_rate_limiter_allows_up_to_rpm_without_waiting() -> None:
    clock = _FakeClock()
    limiter = AsyncRateLimiter(3, window_seconds=60.0, clock=clock, sleep=clock.sleep)

    for _ in range(3):
        assert await limiter.acquire() == 0.0
    assert clock.sleeps == []


async def test_rate_limiter_waits_until_window_expires() -> None:
    clock = _FakeClock(start=10.0)
    limiter = AsyncRateLimiter(2, window_seconds=60.0, clock=clock, sleep=clock.sleep)

    assert await limiter.acquire() == 0.0
    clock.now = 25.0
    assert await limiter.acquire() == 0.0
    # 3rd call must wait until t = 10 + 60 = 70 (45 seconds)
    waited = await limiter.acquire()
    assert waited == pytest.approx(45.0)
    assert clock.sleeps == [pytest.approx(45.0)]
    assert clock.now == pytest.approx(70.0)


async def test_rate_limiter_disabled_when_zero() -> None:
    clock = _FakeClock()
    limiter = AsyncRateLimiter(0, clock=clock, sleep=clock.sleep)

    for _ in range(100):
        assert await limiter.acquire() == 0.0
    assert limiter.enabled is False
    assert clock.sleeps == []


async def test_nim_client_acquires_rate_limiter_for_each_attempt() -> None:
    clock = _FakeClock()
    limiter = AsyncRateLimiter(2, window_seconds=60.0, clock=clock, sleep=clock.sleep)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "model": "meta/llama-3.3-70b-instruct",
                "choices": [{"message": {"content": json.dumps({"ok": True})}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            },
        )

    settings = Settings(
        nvidia_api_key="test-key-not-real",
        nvidia_model="meta/llama-3.3-70b-instruct",
        nvidia_requests_per_minute=2,
    )
    client = NimClient(
        settings,
        transport=httpx.MockTransport(handler),
        rate_limiter=limiter,
        sleep=clock.sleep,
    )

    await client.complete("t1", "p1", [{"role": "user", "content": "1"}])
    await client.complete("t1", "p2", [{"role": "user", "content": "2"}])
    await client.complete("t1", "p3", [{"role": "user", "content": "3"}])

    assert calls == 3
    assert clock.sleeps == [pytest.approx(60.0)]
