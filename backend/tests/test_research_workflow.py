"""Phase 5 workflow tests: the research execution node + adapters inside LangGraph.

Uses the stub NIM transport, fake browser and `httpx.MockTransport` for source APIs.
No real network and no Chrome.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from meridian.agents.control import RunControl, TaskExecutionError
from meridian.agents.graph import ResearchDeps, build_graph
from meridian.db.session import build_engine, build_session_factory, run_migrations
from meridian.main import create_app
from meridian.research.models import ResearchResult
from meridian.tasks import repository as repo
from meridian.tasks.events import TaskEventHub
from tests.conftest import make_settings
from tests.fakes import FakeBrowser, NimStub, page_url_of

PAGE_1 = "https://fixture.example/page-1"
TEXT_1 = (
    "Meridian fixtures are deterministic local pages. The capital of Testland is Fixture City. "
    "Fixture pages never touch the network."
)
FINDING_1 = "The capital of Testland is Fixture City."
QUOTE_1 = "The capital of Testland is Fixture City."


def rec(finding: str, quote: str, confidence: float = 0.9) -> dict[str, Any]:
    return {
        "values": {"finding": finding},
        "evidence": [{"field": "finding", "quote": quote, "confidence": confidence}],
    }


def findings(*records: dict[str, Any]) -> dict[str, Any]:
    return {"records": list(records)}
GITHUB_URL = "https://github.com/octocat/Hello-World"
YOUTUBE_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
REDDIT_URL = "https://www.reddit.com/r/Python/comments/abc123/fixture_post/"
X_URL = "https://x.com/jack/status/20"
README_TEXT = "# Hello-World\n\nFixture README evidence: The capital of Testland is Fixture City."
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


class WorkflowHarness:
    def __init__(
        self,
        tmp_path: Path,
        pages: dict[str, Any],
        handler: Any = None,
        **overrides: Any,
    ) -> None:
        self.tmp_path = tmp_path
        self.settings = make_settings(tmp_path, **overrides)
        run_migrations(self.settings)
        self.engine = build_engine(self.settings.sqlalchemy_url)
        self.factory = build_session_factory(self.engine)
        self.stub = NimStub()
        self.browser = FakeBrowser(pages)
        self.handler = handler
        self.requests: list[httpx.Request] = []
        self.cp_path = tmp_path / "checkpoints.sqlite"

    def new_task(self, prompt: str = "Research the fixture topic") -> str:
        task, created = repo.create_task(self.factory, prompt=prompt)
        assert created
        repo.add_event(self.factory, task.id, "task.created")
        return task.id

    def make_deps(self, control: RunControl | None = None) -> ResearchDeps:
        transport = httpx.MockTransport(self._handle) if self.handler is not None else None
        return ResearchDeps(
            settings=self.settings,
            session_factory=self.factory,
            nim=self.stub.client(record=lambda r: repo.record_llm_call(self.factory, r)),
            hub=TaskEventHub(),
            control=control or RunControl(),
            browser=self.browser,
            allow_private_urls=self.settings.engine_allow_private_hosts,
            http_transport=transport,
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert self.handler is not None
        return self.handler(request)

    def events(self, task_id: str) -> list[dict[str, Any]]:
        return repo.list_events(self.factory, task_id)

    def event_types(self, task_id: str) -> list[str]:
        return [e["type"] for e in self.events(task_id)]

    def close(self) -> None:
        self.engine.dispose()


@asynccontextmanager
async def harness(tmp_path: Path, pages: dict[str, Any], handler: Any = None, **overrides: Any):
    h = WorkflowHarness(tmp_path, pages, handler, **overrides)
    try:
        async with AsyncSqliteSaver.from_conn_string(str(h.cp_path)) as cp:
            yield h, cp
    finally:
        h.close()


CONFIG = lambda task_id: {"configurable": {"thread_id": task_id}, "recursion_limit": 80}


def platform_transport(requests: list[httpx.Request] | None = None) -> Any:
    """Fixture source APIs: GitHub ok, YouTube oEmbed ok, Reddit blocked, X must not be called."""

    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        host = (request.url.host or "").lower()
        path = request.url.path
        if host == "api.github.com" and path == "/repos/octocat/Hello-World":
            return httpx.Response(
                200,
                json={
                    "full_name": "octocat/Hello-World",
                    "html_url": GITHUB_URL,
                    "description": "My first repository on GitHub!",
                    "stargazers_count": 2500,
                    "forks_count": 1200,
                    "language": "JavaScript",
                    "topics": ["fixture"],
                    "archived": False,
                },
                request=request,
            )
        if host == "api.github.com" and path == "/repos/octocat/Hello-World/readme":
            return httpx.Response(200, content=README_TEXT.encode(), request=request)
        if host == "www.youtube.com" and path == "/oembed":
            query = parse_qs(request.url.query.decode())
            assert query["url"] == [YOUTUBE_URL]
            return httpx.Response(
                200,
                json={"title": "Fixture Video", "author_name": "Fixture Channel", "provider_name": "YouTube"},
                request=request,
            )
        if host == "www.reddit.com" and path.startswith("/r/Python/comments/abc123"):
            return httpx.Response(
                403,
                content=b"<html><body>blocked</body></html>",
                headers={"content-type": "text/html"},
                request=request,
            )
        if host in ("api.twitter.com", "api.x.com"):
            raise AssertionError("X API must not be called without X_BEARER_TOKEN")
        raise AssertionError(f"unexpected source request {request.url}")

    return handler


async def test_research_node_runs_platform_adapters_and_reports_sources_honestly(
    tmp_path: Path,
) -> None:
    pages = {
        YOUTUBE_URL: {
            "title": "Fixture Video - YouTube",
            "text": "Rendered video description: The capital of Testland is Fixture City. Fixture channel notes.",
        }
    }
    requests: list[httpx.Request] = []
    async with harness(
        tmp_path,
        pages,
        handler=platform_transport(requests),
        task_max_sites=4,
        task_max_recovery_attempts=0,
    ) as (h, cp):
        h.stub.set(
            "sites",
            {
                "sites": [
                    {"url": GITHUB_URL, "reason": "GitHub repository"},
                    {"url": YOUTUBE_URL, "reason": "YouTube video"},
                    {"url": REDDIT_URL, "reason": "Reddit thread"},
                    {"url": X_URL, "reason": "X post"},
                ]
            },
        )

        def extract(messages: list[dict[str, str]]) -> str:
            url = page_url_of(messages)
            if url == GITHUB_URL:
                return json.dumps(findings(rec(FINDING_1, QUOTE_1)))
            return json.dumps(findings())

        h.stub.set("extract", extract)
        task_id = h.new_task()
        deps = h.make_deps()
        final = await build_graph(deps, cp).ainvoke(
            {"task_id": task_id, "prompt": "Research fixture topic", "title": "Fixture research"},
            CONFIG(task_id),
        )
        assert final["status"] == "completed", final.get("error")

        # --- normalized sources in the persisted result
        result = repo.get_task(h.factory, task_id).result_json
        assert result is not None
        assert result["verified_count"] == 1
        sources = {item["url"]: item for item in result["sources"]}
        assert set(sources) == {GITHUB_URL, YOUTUBE_URL, REDDIT_URL, X_URL}
        assert sources[GITHUB_URL]["status"] == "loaded"
        assert sources[GITHUB_URL]["adapter"] == "github"
        assert sources[GITHUB_URL]["source"] == "github"
        assert sources[GITHUB_URL]["content_hash"] == hashlib.sha256(
            next(
                r["content"]
                for r in result["research_results"]
                if r["url"] == GITHUB_URL
            ).encode()
        ).hexdigest()
        assert sources[YOUTUBE_URL]["status"] == "loaded"
        assert sources[YOUTUBE_URL]["adapter"] == "youtube"
        assert sources[REDDIT_URL]["status"] == "source_unavailable"
        assert sources[REDDIT_URL]["adapter"] == "reddit"
        assert sources[REDDIT_URL]["error"].startswith("Source Unavailable")
        assert sources[X_URL]["status"] == "source_unavailable"
        assert sources[X_URL]["adapter"] == "x"
        assert "X_BEARER_TOKEN" in sources[X_URL]["error"]

        # --- every normalized result has the shared required fields and honest content
        by_url = {item["url"]: item for item in result["research_results"]}
        assert set(by_url) == {GITHUB_URL, YOUTUBE_URL, REDDIT_URL, X_URL}
        for item in by_url.values():
            assert REQUIRED_FIELDS.issubset(item.keys())
            ResearchResult.model_validate(item)
        assert "README" in by_url[GITHUB_URL]["content"]
        assert "Fixture README evidence" in by_url[GITHUB_URL]["content"]
        assert by_url[GITHUB_URL]["evidence"]
        assert "Rendered video description" in by_url[YOUTUBE_URL]["content"]
        assert {e["kind"] for e in by_url[YOUTUBE_URL]["evidence"]} == {"api_record", "page_text"}
        for unavailable_url in (REDDIT_URL, X_URL):
            assert by_url[unavailable_url]["status"] == "source_unavailable"
            assert by_url[unavailable_url]["content"] == ""
            assert by_url[unavailable_url]["evidence"] == []
            assert by_url[unavailable_url]["content_hash"] is None

        # --- visited pages persisted with adapter/source metadata
        visited = repo.list_visited_pages(h.factory, task_id)
        assert len(visited) == 4
        visited_by_url = {row["url"]: row for row in visited}
        assert visited_by_url[GITHUB_URL]["source_adapter"] == "github"
        assert visited_by_url[GITHUB_URL]["source"] == "github"
        assert "My first repository" in visited_by_url[GITHUB_URL]["snippet"]
        assert visited_by_url[YOUTUBE_URL]["source_adapter"] == "youtube"
        assert visited_by_url[REDDIT_URL]["status"] == "source_unavailable"
        assert visited_by_url[X_URL]["status"] == "source_unavailable"

        # --- events: research execution is visible and honest
        events = h.events(task_id)
        types = [e["type"] for e in events]
        assert types.count("page.fetching") == 4
        assert types.count("research.result") == 4
        assert types.count("page.fetched") == 2
        assert types.count("page.failed") == 2
        assert types.count("source.unavailable") == 2
        unavailable_events = [e for e in events if e["type"] == "source.unavailable"]
        assert {e["payload"]["adapter"] for e in unavailable_events} == {"reddit", "x"}
        for event in unavailable_events:
            assert event["payload"]["display_status"] == "Source Unavailable"
            assert event["payload"]["reason"].startswith("Source Unavailable")
        started_nodes = [e["payload"]["node"] for e in events if e["type"] == "node.started"]
        assert started_nodes == [
            "intent", "planning", "risk_assessment", "approval", "website_selection",
            "research", "observation", "extraction", "verification", "validation",
            "report", "completion",
        ]

        # --- platform adapters do not secretly scrape browser pages; only the YouTube watch page rendered
        new_pages = [url for name, url in h.browser.calls if name == "new_page"]
        assert new_pages == [YOUTUBE_URL]
        assert not any(
            (r.url.host or "").endswith(("twitter.com", "x.com")) for r in requests
        )

        # --- report includes adapters + honest unavailable lines
        markdown = result["report_markdown"]
        assert "- Pages fetched: 2 of 4 attempted" in markdown
        assert "- Sources unavailable / blocked: 2" in markdown
        assert "adapter: github (github)" in markdown
        assert "adapter: youtube (youtube)" in markdown
        assert f"- {REDDIT_URL} — source_unavailable: Source Unavailable" in markdown
        assert f"- {X_URL} — source_unavailable: Source Unavailable" in markdown
        assert "not bypassed" in markdown

        # --- extraction only got the two loaded sources and verified the quote verbatim
        extract_urls = [page_url_of(c["messages"]) for c in h.stub.calls_for("extract")]
        assert extract_urls == [GITHUB_URL, YOUTUBE_URL]
        verified = [v for v in final["verifications"] if v["status"] == "verified"]
        assert len(verified) == 1 and verified[0]["source_url"] == GITHUB_URL
        await deps.close_browser()


async def test_general_browser_path_and_unavailable_platform_source_mix(tmp_path: Path) -> None:
    pages = {PAGE_1: {"title": "Fixture One", "text": TEXT_1}}
    requests: list[httpx.Request] = []
    async with harness(
        tmp_path, pages, handler=platform_transport(requests), task_max_sites=2,
        task_max_recovery_attempts=0,
    ) as (h, cp):
        h.stub.set(
            "sites",
            {
                "sites": [
                    {"url": PAGE_1, "reason": "General fixture page"},
                    {"url": X_URL, "reason": "X post"},
                ]
            },
        )
        h.stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        task_id = h.new_task()
        deps = h.make_deps()
        final = await build_graph(deps, cp).ainvoke(
            {"task_id": task_id, "prompt": "p", "title": "t"}, CONFIG(task_id)
        )
        assert final["status"] == "completed"
        result = repo.get_task(h.factory, task_id).result_json
        sources = {item["url"]: item for item in result["sources"]}
        assert sources[PAGE_1]["status"] == "loaded"
        assert sources[PAGE_1]["adapter"] == "general_web"
        assert sources[PAGE_1]["source"] == "general"
        assert sources[X_URL]["status"] == "source_unavailable"
        assert sources[X_URL]["adapter"] == "x"
        by_url = {item["url"]: item for item in result["research_results"]}
        assert by_url[PAGE_1]["content"] == TEXT_1
        assert by_url[PAGE_1]["evidence"][0]["kind"] == "page_text"
        assert by_url[X_URL]["content"] == ""
        assert [url for name, url in h.browser.calls if name == "new_page"] == [PAGE_1]
        assert h.event_types(task_id).count("source.unavailable") == 1
        assert "- Sources unavailable / blocked: 1" in result["report_markdown"]
        await deps.close_browser()


async def test_all_sources_unavailable_fails_honestly_without_fabrication(tmp_path: Path) -> None:
    async with harness(
        tmp_path, {}, handler=platform_transport(), task_max_sites=1,
        task_max_recovery_attempts=0,
    ) as (h, cp):
        h.stub.set("sites", {"sites": [{"url": X_URL, "reason": "X post"}]})
        task_id = h.new_task()
        deps = h.make_deps()
        with pytest.raises(TaskExecutionError) as exc:
            await build_graph(deps, cp).ainvoke(
                {"task_id": task_id, "prompt": "p", "title": "t"}, CONFIG(task_id)
            )
        message = str(exc.value)
        assert "no page could be fetched" in message
        assert "Source Unavailable" in message
        assert "X_BEARER_TOKEN" in message
        visited = repo.list_visited_pages(h.factory, task_id)
        assert len(visited) == 1
        assert visited[0]["url"] == X_URL
        assert visited[0]["status"] == "source_unavailable"
        assert visited[0]["source_adapter"] == "x"
        assert visited[0]["error"].startswith("Source Unavailable")
        assert repo.get_task(h.factory, task_id).result_json is None
        failed = [e for e in h.events(task_id) if e["type"] == "node.failed"]
        assert failed and failed[0]["payload"]["node"] == "observation"
        types = h.event_types(task_id)
        assert "source.unavailable" in types and "page.failed" in types
        assert not any(name == "new_page" for name, _ in h.browser.calls)
        assert h.browser.calls == []  # no browser session was started for an API-only source


async def test_reddit_blocked_in_workflow_does_not_abort_other_sources(tmp_path: Path) -> None:
    pages = {PAGE_1: {"title": "Fixture One", "text": TEXT_1}}
    async with harness(
        tmp_path, pages, handler=platform_transport(), task_max_sites=2,
        task_max_recovery_attempts=0,
    ) as (h, cp):
        h.stub.set(
            "sites",
            {
                "sites": [
                    {"url": REDDIT_URL, "reason": "Reddit thread"},
                    {"url": PAGE_1, "reason": "General fixture page"},
                ]
            },
        )
        h.stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        task_id = h.new_task()
        deps = h.make_deps()
        final = await build_graph(deps, cp).ainvoke(
            {"task_id": task_id, "prompt": "p", "title": "t"}, CONFIG(task_id)
        )
        assert final["status"] == "completed"
        result = repo.get_task(h.factory, task_id).result_json
        statuses = {s["url"]: s["status"] for s in result["sources"]}
        assert statuses == {REDDIT_URL: "source_unavailable", PAGE_1: "loaded"}
        verified = [v for v in final["verifications"] if v["status"] == "verified"]
        assert len(verified) == 1 and verified[0]["source_url"] == PAGE_1
        await deps.close_browser()


async def test_browser_redirect_to_private_host_is_blocked_by_url_policy(tmp_path: Path) -> None:
    pages = {
        PAGE_1: {
            "title": "Redirected",
            "text": TEXT_1,
            "final_url": "http://127.0.0.1/admin",
        }
    }
    async with harness(
        tmp_path, pages, handler=None, task_max_sites=1, task_max_recovery_attempts=0
    ) as (h, cp):
        h.stub.set("sites", {"sites": [{"url": PAGE_1, "reason": "Redirect fixture"}]})
        task_id = h.new_task()
        deps = h.make_deps()
        with pytest.raises(TaskExecutionError) as exc:
            await build_graph(deps, cp).ainvoke(
                {"task_id": task_id, "prompt": "p", "title": "t"}, CONFIG(task_id)
            )
        assert "BLOCKED by URL policy" in str(exc.value)
        visited = repo.list_visited_pages(h.factory, task_id)
        assert len(visited) == 1
        assert visited[0]["status"] == "blocked"
        assert visited[0]["source_adapter"] == "general_web"
        result_events = [e for e in h.events(task_id) if e["type"] == "research.result"]
        assert result_events[0]["payload"]["status"] == "source_unavailable"
        assert repo.get_task(h.factory, task_id).result_json is None
        await deps.close_browser()


def test_settings_exposes_research_adapter_metadata_without_secrets(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        engine_autostart=False,
        github_token="ghp_fixture_secret_value",
        x_bearer_token="fixture-x-secret-value",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/settings")
        assert response.status_code == 200
        text = response.text
        assert "ghp_fixture_secret_value" not in text
        assert "fixture-x-secret-value" not in text
        research = response.json()["research"]
        assert research["github_configured"] is True
        assert research["x_configured"] is True
        assert research["http_timeout_seconds"] == 20.0
        adapters = {item["name"]: item for item in research["adapters"]}
        assert set(adapters) == {"general_web", "github", "youtube", "reddit", "x"}
        for item in adapters.values():
            assert item["method"] and item["access_constraints"]
        assert adapters["x"]["requires_token"] is True
        assert adapters["general_web"]["requires_token"] is False
