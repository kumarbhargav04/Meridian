"""Live multi-website research smoke checks (real network; never faked).

Opt-in so the default test gate stays deterministic/offline:
`MERIDIAN_RUN_LIVE_RESEARCH=1 python -m pytest tests/test_live_research.py -q -rs -s`

The checks assert honesty invariants for every source: when a platform is reachable the
adapter returns normalized content/evidence; when it is gated, rate-limited, login-walled or
missing credentials the adapter returns `Source Unavailable` with empty content/evidence.
No outcome is fabricated either way.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meridian.agents.control import RunControl
from meridian.agents.graph import ResearchDeps
from meridian.ai.nim_client import NimClient
from meridian.core.config import Settings
from meridian.main import create_app
from meridian.research import ResearchContext, ResearchResult, build_registry
from meridian.tasks.events import TaskEventHub

pytestmark = pytest.mark.live

REQUIRED_FIELDS = {
    "source",
    "url",
    "title",
    "snippet",
    "content",
    "retrieved_at",
    "adapter",
    "evidence",
}


def _require_enabled() -> None:
    if os.environ.get("MERIDIAN_RUN_LIVE_RESEARCH") != "1":
        pytest.skip("BLOCKED: set MERIDIAN_RUN_LIVE_RESEARCH=1 to run live network smoke checks")


def _assert_honest(result: ResearchResult, *, label: str) -> None:
    data = result.model_dump()
    assert REQUIRED_FIELDS.issubset(data.keys())
    ResearchResult.model_validate(data)
    if result.status == "ok":
        assert result.content.strip(), f"{label}: ok result must have content"
        assert result.adapter and result.source and result.url.startswith("http")
        assert result.retrieved_at
    elif result.status == "source_unavailable":
        assert result.display_status == "Source Unavailable"
        assert result.error and result.error.startswith("Source Unavailable")
        assert result.content == "" and result.evidence == [] and result.content_hash is None
    else:
        assert result.status == "failed"
        assert result.content == "" and result.evidence == []
    print(
        f"LIVE {label}: status={result.status} display={result.display_status} "
        f"adapter={result.adapter} http={result.http_status} chars={len(result.content)} "
        f"evidence={len(result.evidence)} error={(result.error or '')[:160]}"
    )


async def test_live_platform_adapters_report_real_or_unavailable_honestly() -> None:
    _require_enabled()
    settings = Settings()
    registry = build_registry()
    ctx = ResearchContext(settings=settings)
    targets = [
        ("github_repo", "https://github.com/octocat/Hello-World", "github"),
        ("github_search", "https://github.com/search?q=meridian+language%3Apython&type=repositories", "github"),
        ("youtube_no_browser", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube"),
        ("reddit_subreddit", "https://www.reddit.com/r/python/", "reddit"),
        ("x_no_token", "https://x.com/jack/status/20", "x"),
        ("general_no_browser", "https://example.com/", "general_web"),
    ]
    outcomes: dict[str, ResearchResult] = {}
    for label, url, expected_adapter in targets:
        adapter = registry.adapter_for(url)
        assert adapter.name == expected_adapter, f"{label}: routed to {adapter.name}"
        result = await registry.research(url, ctx)
        _assert_honest(result, label=label)
        outcomes[label] = result
    # Without a configured X bearer token the X adapter must never claim success or call X.
    if not settings.x_configured:
        assert outcomes["x_no_token"].status == "source_unavailable"
        assert "X_BEARER_TOKEN" in outcomes["x_no_token"].error
    # Without a browser path the general/YouTube browser-dependent checks fail honestly.
    assert outcomes["general_no_browser"].status == "source_unavailable"
    assert outcomes["youtube_no_browser"].status == "source_unavailable"


async def test_live_general_web_with_real_chromium(tmp_path: Path) -> None:
    _require_enabled()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path / "data",
        engine_autostart=True,
        engine_start_timeout_seconds=30.0,
    )
    if not settings.resolved_engine_bin.is_file():
        pytest.skip(f"engine binary not built at {settings.resolved_engine_bin}")
    app = create_app(settings)
    with TestClient(app) as client:
        engine = client.get("/api/health").json()["services"]["engine"]
        if engine.get("status") != "ok":
            pytest.skip(f"engine not running: {engine.get('detail')}")
        if not engine.get("browser", {}).get("found"):
            pytest.skip("no Chromium-based browser installed on this machine")
        deps = ResearchDeps(
            settings=settings,
            session_factory=app.state.session_factory,
            nim=NimClient(settings),
            hub=TaskEventHub(),
            control=RunControl(),
            browser=app.state.engine.build_client(default_timeout=30.0),
        )
        try:
            result = await deps.research_url("https://example.com/")
            _assert_honest(result, label="general_example_com_real_browser")
            if result.status == "ok":
                assert result.adapter == "general_web"
                assert "Example Domain" in result.content or "example" in result.content.lower()
                assert result.evidence and result.evidence[0].kind == "page_text"
        finally:
            await deps.close_browser()
