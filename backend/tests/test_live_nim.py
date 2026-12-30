"""Live NVIDIA NIM smoke test (real network call).

Skipped with an explicit BLOCKED reason when no `NVIDIA_API_KEY` is configured, so the
default test run never touches the network and never pretends a live call happened.
Set `NVIDIA_API_KEY` (and optionally `NVIDIA_MODEL`) in the environment or the repo `.env`
to exercise it: `python -m pytest tests/test_live_nim.py -q -rs`.
"""

from __future__ import annotations

import time

import pytest

from meridian.ai import prompts
from meridian.ai.nim_client import NimClient
from meridian.ai.schemas import IntentOut
from meridian.core.config import Settings

pytestmark = pytest.mark.live


async def test_live_nim_intent_call() -> None:
    settings = Settings()
    if not settings.nvidia_configured:
        pytest.skip("BLOCKED: NVIDIA_API_KEY not configured")
    client = NimClient(settings)
    started = time.perf_counter()
    data, result = await client.complete_json(
        "live-smoke",
        "intent",
        prompts.intent_messages("What is the capital of France?"),
        IntentOut,
        max_tokens=300,
    )
    elapsed = time.perf_counter() - started
    assert data.refined_question
    assert result.content
    assert result.model
    assert result.attempts >= 1
    print(
        f"\nLIVE NIM OK: model={result.model} requested={result.requested_model} "
        f"attempts={result.attempts} fallback={result.fallback_used} "
        f"tokens={result.usage.get('total_tokens')} elapsed={elapsed:.2f}s"
    )
