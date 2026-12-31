"""Phase 5 fixture tests: shared normalized result model + source adapters.

All HTTP is served by `httpx.MockTransport` and browser pages by an in-memory
`browser_fetch` callable, so these tests never touch the network. Live smoke checks live
in `test_live_research.py` and are opt-in with `MERIDIAN_RUN_LIVE_RESEARCH=1`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from meridian.research import (
    AdapterRegistry,
    BrowserPage,
    ResearchContext,
    ResearchResult,
    build_registry,
)
from meridian.research.general import GeneralWebAdapter
from meridian.research.github import GitHubAdapter
from meridian.research.models import failed_result, make_evidence, ok_result, unavailable_result
from meridian.research.reddit import RedditAdapter
from meridian.research.x_adapter import XAdapter
from meridian.research.youtube import YouTubeAdapter, extract_video_id
from tests.conftest import make_settings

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

BrowserFn = Callable[[str], Awaitable[BrowserPage]]


def make_ctx(
    tmp_path: Path,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    browser_fetch: BrowserFn | None = None,
    **overrides: Any,
) -> ResearchContext:
    settings = make_settings(tmp_path, **overrides)
    transport = httpx.MockTransport(handler) if handler is not None else None
    return ResearchContext(
        settings=settings,
        http_transport=transport,
        browser_fetch=browser_fetch,
    )


def json_response(request: httpx.Request, payload: Any, status: int = 200, **kwargs: Any) -> httpx.Response:
    return httpx.Response(status, json=payload, request=request, **kwargs)


# --------------------------------------------------------------------------- normalized model
def test_shared_research_result_model_fields_and_hashing() -> None:
    evidence = make_evidence(
        "The capital of Testland is Fixture City.",
        source_url="https://example.com/page",
        retrieved_at="2026-12-31T00:00:00+00:00",
    )
    assert evidence is not None
    result = ok_result(
        adapter="general_web",
        source="general",
        url="https://example.com/page",
        canonical_url="https://example.com/final",
        title="  Fixture   Page ",
        content="The capital of Testland is Fixture City.",
        retrieved_at="2026-12-31T00:00:00+00:00",
        evidence=[evidence],
        metadata={"method": "browser_rendered_page"},
    )
    data = result.model_dump()
    assert REQUIRED_FIELDS.issubset(data.keys())
    assert data["adapter"] == "general_web" and data["source"] == "general"
    assert data["title"] == "Fixture Page"
    assert data["url"] == "https://example.com/page"
    assert data["canonical_url"] == "https://example.com/final"
    assert data["snippet"] == "The capital of Testland is Fixture City."
    assert data["content"] == data["content"].strip()
    assert data["content_hash"] == hashlib.sha256(data["content"].encode("utf-8")).hexdigest()
    assert data["evidence"][0]["text"] == "The capital of Testland is Fixture City."
    assert result.status == "ok" and result.availability == "available"
    assert result.display_status == "Available"

    unavailable = unavailable_result(
        adapter="x",
        source="x",
        url="https://x.com/jack/status/20",
        retrieved_at="2026-12-31T00:00:00+00:00",
        reason="bearer token required",
        http_status=401,
    )
    assert unavailable.status == "source_unavailable"
    assert unavailable.display_status == "Source Unavailable"
    assert unavailable.error == "Source Unavailable: bearer token required"
    assert unavailable.content == "" and unavailable.evidence == []
    assert unavailable.content_hash is None and unavailable.http_status == 401

    failed = failed_result(
        adapter="github",
        source="github",
        url="https://github.com/octocat/Hello-World",
        retrieved_at="2026-12-31T00:00:00+00:00",
        error="http_error: GitHub returned HTTP 500",
    )
    assert failed.status == "failed" and failed.display_status == "Failed"
    assert make_evidence("   ", source_url="https://example.com/x", retrieved_at="t") is None
    assert set(ResearchResult.model_fields) >= REQUIRED_FIELDS


# --------------------------------------------------------------------------- routing
def test_registry_routes_urls_to_the_right_adapter() -> None:
    registry = build_registry()
    cases = {
        "https://github.com/octocat/Hello-World": "github",
        "https://github.com/octocat/Hello-World.git": "github",
        "https://github.com/search?q=meridian&type=repositories": "github",
        "https://api.github.com/repos/octocat/Hello-World": "github",
        "https://api.github.com/repos/octocat/Hello-World/issues": "general_web",
        "https://github.com/octocat/Hello-World/issues/1": "general_web",
        "https://github.com/octocat/Hello-World/blob/main/README.md": "general_web",
        "https://github.com/octocat": "general_web",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ": "youtube",
        "https://youtu.be/dQw4w9WgXcQ": "youtube",
        "https://www.youtube.com/shorts/abcdefghijk": "youtube",
        "https://www.reddit.com/r/python/comments/abc123/fixture/": "reddit",
        "https://www.reddit.com/r/python/": "reddit",
        "https://www.reddit.com/search?q=python": "reddit",
        "https://x.com/jack/status/20": "x",
        "https://twitter.com/jack/status/20": "x",
        "https://example.com/article": "general_web",
    }
    for url, expected in cases.items():
        assert registry.adapter_for(url).name == expected, url

    described = registry.describe()
    assert {item["name"] for item in described} == {
        "general_web",
        "github",
        "youtube",
        "reddit",
        "x",
    }
    for item in described:
        assert item["method"] and item["access_constraints"]
        assert isinstance(item["requires_token"], bool)
    assert next(i for i in described if i["name"] == "x")["requires_token"] is True
    assert "GITHUB_TOKEN" in GitHubAdapter.access_constraints
    assert "oEmbed" in YouTubeAdapter.method
    assert "public json" in RedditAdapter.access_constraints.lower()
    assert "CAPTCHA" in GeneralWebAdapter.access_constraints or "challenge" in GeneralWebAdapter.access_constraints


def test_extract_video_id_supports_documented_url_shapes() -> None:
    assert extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://youtu.be/dQw4w9WgXcQ?t=10") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/shorts/abcdefghijk") == "abcdefghijk"
    assert extract_video_id("https://www.youtube.com/@channel") is None
    assert extract_video_id("https://example.com/watch?v=dQw4w9WgXcQ") is None


# --------------------------------------------------------------------------- GitHub
async def test_github_repo_fetches_public_api_metadata_and_readme(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    readme_text = "# Hello-World\n\nThis README explains the fixture repository."

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/repos/octocat/Hello-World":
            return json_response(
                request,
                {
                    "full_name": "octocat/Hello-World",
                    "html_url": "https://github.com/octocat/Hello-World",
                    "description": "My first repository on GitHub!",
                    "stargazers_count": 2500,
                    "forks_count": 1200,
                    "language": "JavaScript",
                    "topics": ["fixture", "demo"],
                    "archived": False,
                },
            )
        if request.url.path == "/repos/octocat/Hello-World/readme":
            return httpx.Response(200, content=readme_text.encode(), request=request)
        return httpx.Response(404, json={"message": "Not Found"}, request=request)

    registry = build_registry()
    result = await registry.research(
        "https://github.com/octocat/Hello-World", make_ctx(tmp_path, handler)
    )
    assert result.status == "ok", result.error
    assert result.adapter == "github" and result.source == "github"
    assert result.url == "https://github.com/octocat/Hello-World"
    assert result.canonical_url == "https://github.com/octocat/Hello-World"
    assert "octocat/Hello-World" in result.title
    assert "My first repository on GitHub!" in result.snippet
    assert "Description: My first repository on GitHub!" in result.content
    assert readme_text in result.content
    assert result.metadata["stars"] == 2500 and result.metadata["language"] == "JavaScript"
    assert result.metadata["readme_status"] == "ok"
    assert result.content_hash == hashlib.sha256(result.content.encode()).hexdigest()
    kinds = [item.kind for item in result.evidence]
    assert "api_record" in kinds and "readme" in kinds
    assert any(readme_text in item.text for item in result.evidence)
    assert [r.url.path for r in requests] == [
        "/repos/octocat/Hello-World",
        "/repos/octocat/Hello-World/readme",
    ]
    assert all("authorization" not in r.headers for r in requests)
    assert requests[0].headers["x-github-api-version"] == "2022-11-28"
    assert requests[0].headers["accept"] == "application/vnd.github+json"
    assert requests[1].headers["accept"] == "application/vnd.github.raw+json"


async def test_github_token_is_sent_only_when_configured_and_never_leaked(tmp_path: Path) -> None:
    seen_auth: list[str] = []
    secret = "ghp_fixture_secret_token_value"

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization", ""))
        if request.url.path.endswith("/readme"):
            return httpx.Response(200, content=b"README fixture.", request=request)
        return json_response(request, {"full_name": "octocat/Hello-World", "description": "Fixture"})

    ctx = make_ctx(tmp_path, handler, github_token=secret)
    assert ctx.settings.github_configured is True
    result = await build_registry().research("https://github.com/octocat/Hello-World", ctx)
    assert result.status == "ok"
    assert seen_auth == [f"Bearer {secret}", f"Bearer {secret}"]
    serialized = result.model_dump_json()
    assert secret not in serialized and "Bearer" not in serialized


async def test_github_readme_missing_is_still_ok_but_rate_limit_is_unavailable(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octocat/Hello-World":
            return json_response(request, {"full_name": "octocat/Hello-World", "description": "No readme repo"})
        if request.url.path.endswith("/readme"):
            return httpx.Response(404, json={"message": "Not Found"}, request=request)
        return httpx.Response(404, json={"message": "Not Found"}, request=request)

    result = await build_registry().research(
        "https://github.com/octocat/Hello-World", make_ctx(tmp_path, handler)
    )
    assert result.status == "ok"
    assert "readme_status" in result.metadata and result.metadata["readme_status"] == "not_found"
    assert result.metadata["description"] == "No readme repo"

    def limited_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"message": "API rate limit exceeded"},
            headers={"x-ratelimit-remaining": "0"},
            request=request,
        )

    limited = await build_registry().research(
        "https://github.com/octocat/Hello-World", make_ctx(tmp_path, limited_handler)
    )
    assert limited.status == "source_unavailable"
    assert limited.display_status == "Source Unavailable"
    assert limited.error.startswith("Source Unavailable")
    assert "rate limit" in limited.error.lower()
    assert limited.content == "" and limited.evidence == []
    assert limited.http_status == 403


@pytest.mark.parametrize("status", [401, 403, 404, 410, 429, 451])
async def test_github_unavailable_statuses_are_reported_honestly(tmp_path: Path, status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(request, {"message": "restricted"}, status=status)

    result = await build_registry().research(
        "https://github.com/octocat/private-repo", make_ctx(tmp_path, handler)
    )
    assert result.status == "source_unavailable"
    assert result.error.startswith("Source Unavailable")
    assert result.display_status == "Source Unavailable"
    assert result.content == "" and result.evidence == []
    assert result.http_status == status


async def test_github_server_error_is_failed_not_unavailable(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(request, {"message": "server broke"}, status=500)

    result = await build_registry().research(
        "https://github.com/octocat/Hello-World", make_ctx(tmp_path, handler)
    )
    assert result.status == "failed"
    assert "HTTP 500" in (result.error or "")
    assert result.http_status == 500


async def test_github_search_returns_bounded_repository_results(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(
            request,
            {
                "total_count": 2,
                "items": [
                    {
                        "full_name": "acme/fixture-one",
                        "html_url": "https://github.com/acme/fixture-one",
                        "description": "First fixture repo",
                        "stargazers_count": 12,
                        "language": "Python",
                    },
                    {
                        "full_name": "acme/fixture-two",
                        "html_url": "https://github.com/acme/fixture-two",
                        "description": "Second fixture repo",
                        "stargazers_count": 7,
                        "language": "Rust",
                    },
                ],
            },
        )

    result = await build_registry().research(
        "https://github.com/search?q=meridian+fixture&type=repositories",
        make_ctx(tmp_path, handler),
    )
    assert result.status == "ok", result.error
    assert result.adapter == "github"
    assert result.title == "GitHub repository search: meridian fixture"
    assert result.metadata["total_count"] == 2
    assert [item["full_name"] for item in result.metadata["items"]] == [
        "acme/fixture-one",
        "acme/fixture-two",
    ]
    assert "acme/fixture-one" in result.content and "acme/fixture-two" in result.content
    assert len(result.evidence) == 2
    query = parse_qs(urlsplit(str(requests[0].url)).query)
    assert query["q"] == ["meridian fixture"]
    assert query["per_page"] == ["5"]


async def test_github_unsupported_search_is_source_unavailable_without_request(tmp_path: Path) -> None:
    called = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        nonlocal called
        called += 1
        return json_response(request, {})

    result = await build_registry().research(
        "https://github.com/search?q=meridian&type=issues", make_ctx(tmp_path, handler)
    )
    assert result.status == "source_unavailable"
    assert "repositories only" in result.error
    assert called == 0


# --------------------------------------------------------------------------- YouTube
async def test_youtube_oembed_plus_browser_rendered_watch_page(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    rendered_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/oembed"
        query = parse_qs(request.url.query.decode())
        assert query["format"] == ["json"]
        assert query["url"] == ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"]
        return json_response(
            request,
            {
                "title": "Fixture Video",
                "author_name": "Fixture Channel",
                "provider_name": "YouTube",
            },
        )

    async def browser_fetch(url: str) -> BrowserPage:
        rendered_urls.append(url)
        return BrowserPage(
            url=url,
            final_url=url,
            title="Fixture Video - YouTube",
            text="Rendered description: The capital of Testland is Fixture City.",
            html="<html><body>rendered</body></html>",
        )

    result = await build_registry().research(
        "https://youtu.be/dQw4w9WgXcQ", make_ctx(tmp_path, handler, browser_fetch)
    )
    assert result.status == "ok", result.error
    assert result.adapter == "youtube" and result.source == "youtube"
    assert result.title == "Fixture Video"
    assert result.canonical_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert "Channel: Fixture Channel" in result.content
    assert "Rendered description: The capital of Testland is Fixture City." in result.content
    assert result.metadata["video_id"] == "dQw4w9WgXcQ"
    assert result.metadata["author"] == "Fixture Channel"
    assert rendered_urls == ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"]
    assert {item.kind for item in result.evidence} == {"api_record", "page_text"}
    assert len(requests) == 1


async def test_youtube_unavailable_and_challenge_are_never_faked(tmp_path: Path) -> None:
    async def must_not_run(url: str) -> BrowserPage:  # pragma: no cover - must not run
        raise AssertionError(f"browser should not be called for {url}")

    def missing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "not found"}, request=request)

    missing = await build_registry().research(
        "https://www.youtube.com/watch?v=missing00001",
        make_ctx(tmp_path, missing_handler, must_not_run),
    )
    assert missing.status == "source_unavailable"
    assert missing.error.startswith("Source Unavailable")
    assert missing.content == "" and missing.evidence == []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        return json_response(request, {"title": "Fixture Video", "author_name": "Fixture Channel"})

    async def challenge_browser(url: str) -> BrowserPage:
        return BrowserPage(
            url=url,
            final_url=url,
            title="Just a moment...",
            text="Verify you are human",
            html="<div class='cf-turnstile'></div>",
            challenge_detected=True,
            challenge_kind="cloudflare_challenge",
            challenge_signals=("title:just a moment", "text:verify you are human"),
        )

    challenged = await build_registry().research(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        make_ctx(tmp_path, ok_handler, challenge_browser),
    )
    assert challenged.status == "source_unavailable"
    assert "challenge" in challenged.error.lower()
    assert challenged.metadata["challenge_kind"] == "cloudflare_challenge"
    assert challenged.content == "" and challenged.evidence == []

    async def empty_browser(url: str) -> BrowserPage:
        return BrowserPage(url=url, final_url=url, title="Fixture Video", text="   ", html="")

    empty = await build_registry().research(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        make_ctx(tmp_path, ok_handler, empty_browser),
    )
    assert empty.status == "source_unavailable"
    assert "no readable public text" in empty.error
    assert empty.content == ""

    no_browser = await build_registry().research(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        make_ctx(tmp_path, ok_handler, None),
    )
    assert no_browser.status == "source_unavailable"
    assert no_browser.metadata["video_id"] == "dQw4w9WgXcQ"


# --------------------------------------------------------------------------- Reddit
async def test_reddit_post_fetches_json_with_descriptive_user_agent(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/r/Python/comments/abc123/fixture_post.json"
        return json_response(
            request,
            [
                {
                    "kind": "Listing",
                    "data": {
                        "children": [
                            {
                                "kind": "t3",
                                "data": {
                                    "title": "Fixture post title",
                                    "selftext": "Fixture post body with useful evidence.",
                                    "author": "fixture_user",
                                    "subreddit": "Python",
                                    "score": 123,
                                    "num_comments": 2,
                                    "permalink": "/r/Python/comments/abc123/fixture_post/",
                                    "url": "https://example.com/linked",
                                    "created_utc": 1700000000,
                                },
                            }
                        ]
                    },
                },
                {
                    "kind": "Listing",
                    "data": {
                        "children": [
                            {"kind": "t1", "data": {"author": "commenter", "score": 4, "body": "First fixture comment."}},
                            {"kind": "t1", "data": {"author": "[deleted]", "score": 0, "body": "[deleted]"}},
                        ]
                    },
                },
            ],
        )

    result = await build_registry().research(
        "https://www.reddit.com/r/Python/comments/abc123/fixture_post/",
        make_ctx(tmp_path, handler),
    )
    assert result.status == "ok", result.error
    assert result.adapter == "reddit" and result.source == "reddit"
    assert result.title == "Fixture post title"
    assert result.canonical_url == "https://www.reddit.com/r/Python/comments/abc123/fixture_post/"
    assert "Fixture post body with useful evidence." in result.content
    assert "u/commenter" in result.content and "First fixture comment." in result.content
    assert "[deleted]" not in result.content
    assert result.metadata["subreddit"] == "Python"
    assert result.metadata["comments_included"] == 1
    assert result.metadata["post_id"] == "abc123"
    assert {item.kind for item in result.evidence} == {"post", "comment"}
    assert len(requests) == 1
    assert "Meridian/" in requests[0].headers["user-agent"]
    assert requests[0].headers["accept"] == "application/json"


async def test_reddit_listing_and_search_endpoints(tmp_path: Path) -> None:
    def listing(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/r/python/hot.json":
            return json_response(
                request,
                {
                    "data": {
                        "children": [
                            {
                                "kind": "t3",
                                "data": {
                                    "title": "Hot fixture post",
                                    "author": "alice",
                                    "score": 9,
                                    "num_comments": 1,
                                    "permalink": "/r/python/comments/xyz/hot/",
                                    "subreddit": "python",
                                    "selftext": "",
                                },
                            }
                        ]
                    }
                },
            )
        if request.url.path == "/search.json":
            return json_response(
                request,
                {"data": {"children": [{"kind": "t3", "data": {"title": "Search hit", "author": "bob", "permalink": "/r/x/comments/1/hit/"}}]}},
            )
        return httpx.Response(404, request=request)

    ctx = make_ctx(tmp_path, listing)
    subreddit = await build_registry().research("https://www.reddit.com/r/python/", ctx)
    assert subreddit.status == "ok"
    assert subreddit.title == "r/python — hot posts"
    assert subreddit.metadata["posts_returned"] == 1
    assert "Hot fixture post" in subreddit.content

    search = await build_registry().research("https://www.reddit.com/search?q=fixture", ctx)
    assert search.status == "ok"
    assert search.title == "Reddit search: fixture"
    assert "Search hit" in search.content


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (403, b"<html><body>blocked</body></html>", "source_unavailable"),
        (429, b'{"message": "Too Many Requests"}', "source_unavailable"),
        (404, b'{"message": "Not Found"}', "source_unavailable"),
        (200, b"<html><body>Please log in to continue</body></html>", "source_unavailable"),
        (500, b'{"message": "server error"}', "failed"),
    ],
)
async def test_reddit_blocked_or_rate_limited_payloads_are_honest(
    tmp_path: Path, status: int, body: bytes, expected: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        content_type = "text/html" if body.startswith(b"<html") else "application/json"
        return httpx.Response(
            status, content=body, headers={"content-type": content_type}, request=request
        )

    result = await build_registry().research(
        "https://www.reddit.com/r/python/comments/abc123/fixture/",
        make_ctx(tmp_path, handler),
    )
    assert result.status == expected
    if expected == "source_unavailable":
        assert result.display_status == "Source Unavailable"
        assert result.error.startswith("Source Unavailable")
        assert result.content == "" and result.evidence == []
    assert result.http_status == status


# --------------------------------------------------------------------------- X
async def test_x_without_bearer_token_is_source_unavailable_without_network(tmp_path: Path) -> None:
    called = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        nonlocal called
        called += 1
        return json_response(request, {})

    result = await build_registry().research(
        "https://x.com/jack/status/20", make_ctx(tmp_path, handler)
    )
    assert result.status == "source_unavailable"
    assert result.adapter == "x" and result.source == "x"
    assert result.display_status == "Source Unavailable"
    assert "X_BEARER_TOKEN" in result.error
    assert result.metadata.get("requires_token") is True
    assert result.content == "" and result.evidence == []
    assert called == 0


async def test_x_non_post_urls_are_not_scraped_even_with_token(tmp_path: Path) -> None:
    called = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        nonlocal called
        called += 1
        return json_response(request, {})

    ctx = make_ctx(tmp_path, handler, x_bearer_token="fixture-x-token")
    assert ctx.settings.x_configured is True
    result = await build_registry().research("https://x.com/jack", ctx)
    assert result.status == "source_unavailable"
    assert "profile/search" in result.error
    assert result.metadata.get("target_type") == "non_post"
    assert called == 0


async def test_x_post_fetches_via_documented_api_v2(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    secret = "fixture-x-bearer-secret"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/2/tweets/20"
        query = parse_qs(request.url.query.decode())
        assert query["expansions"] == ["author_id"]
        assert "public_metrics" in query["tweet.fields"][0]
        assert request.headers["authorization"] == f"Bearer {secret}"
        return json_response(
            request,
            {
                "data": {
                    "id": "20",
                    "text": "just setting up my twttr",
                    "author_id": "12",
                    "created_at": "2006-03-21T20:50:14.000Z",
                    "lang": "en",
                    "public_metrics": {"retweet_count": 100, "like_count": 200},
                },
                "includes": {
                    "users": [{"id": "12", "username": "jack", "name": "jack", "verified": True}]
                },
            },
        )

    result = await build_registry().research(
        "https://x.com/jack/status/20", make_ctx(tmp_path, handler, x_bearer_token=secret)
    )
    assert result.status == "ok", result.error
    assert result.adapter == "x" and result.source == "x"
    assert result.title == "X post by @jack"
    assert result.canonical_url == "https://x.com/jack/status/20"
    assert "just setting up my twttr" in result.content
    assert "like_count=200" in result.content
    assert result.metadata["tweet_id"] == "20"
    assert result.metadata["author_username"] == "jack"
    assert result.evidence[0].kind == "api_record"
    assert secret not in result.model_dump_json()
    assert len(requests) == 1


@pytest.mark.parametrize("status", [401, 403, 404, 429])
async def test_x_api_errors_are_source_unavailable(tmp_path: Path, status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(request, {"title": "Unauthorized", "detail": "restricted"}, status=status)

    result = await build_registry().research(
        "https://x.com/jack/status/20",
        make_ctx(tmp_path, handler, x_bearer_token="fixture-x-token"),
    )
    assert result.status == "source_unavailable"
    assert result.error.startswith("Source Unavailable")
    assert result.content == "" and result.evidence == []
    assert result.http_status == status


# --------------------------------------------------------------------------- General web
async def test_general_web_uses_browser_rendered_page_and_bounds_content(tmp_path: Path) -> None:
    long_text = "Rendered fixture text. " * 80
    seen: list[str] = []

    async def browser_fetch(url: str) -> BrowserPage:
        seen.append(url)
        return BrowserPage(
            url=url,
            final_url="https://example.com/final",
            title="Rendered Fixture",
            text=long_text,
            html="<html><body>" + long_text + "</body></html>",
        )

    result = await build_registry().research(
        "https://example.com/start",
        make_ctx(tmp_path, None, browser_fetch, task_page_text_limit=1000),
    )
    assert result.status == "ok", result.error
    assert result.adapter == "general_web" and result.source == "general"
    assert result.url == "https://example.com/start"
    assert result.canonical_url == "https://example.com/final"
    assert result.title == "Rendered Fixture"
    assert len(result.content) == 1000
    assert result.content_hash == hashlib.sha256(result.content.encode()).hexdigest()
    assert result.metadata["method"] == "browser_rendered_page"
    assert result.metadata["final_url"] == "https://example.com/final"
    assert result.evidence and result.evidence[0].kind == "page_text"
    assert seen == ["https://example.com/start"]
    assert result.http_status is None


async def test_general_web_challenge_and_policy_block_are_source_unavailable(tmp_path: Path) -> None:
    async def challenge_browser(url: str) -> BrowserPage:
        return BrowserPage(
            url=url,
            final_url=url,
            title="Just a moment...",
            text="Verify you are human",
            html="<div class='cf-turnstile'></div>",
            challenge_detected=True,
            challenge_kind="cloudflare_challenge",
            challenge_signals=("title:just a moment", "text:verify you are human"),
        )

    challenged = await build_registry().research(
        "https://example.com/protected", make_ctx(tmp_path, None, challenge_browser)
    )
    assert challenged.status == "source_unavailable"
    assert "challenge" in challenged.error.lower()
    assert challenged.metadata["challenge_kind"] == "cloudflare_challenge"
    assert challenged.content == "" and challenged.evidence == []

    class EngineError(Exception):
        def __init__(self, code: str, message: str) -> None:
            super().__init__(message)
            self.code = code

    async def blocked_browser(url: str) -> BrowserPage:
        raise EngineError("invalid_url", "private address is not allowed")

    blocked = await build_registry().research(
        "https://127.0.0.1/admin", make_ctx(tmp_path, None, blocked_browser, engine_allow_private_hosts=True)
    )
    assert blocked.status == "source_unavailable"
    assert blocked.error.startswith("Source Unavailable")
    assert "BLOCKED" in blocked.error
    assert blocked.metadata.get("code") == "invalid_url"

    async def failing_browser(url: str) -> BrowserPage:
        raise EngineError("navigation_failed", "net::ERR_CONNECTION_REFUSED")

    failed = await build_registry().research(
        "https://example.com/down", make_ctx(tmp_path, None, failing_browser)
    )
    assert failed.status == "failed"
    assert "ERR_CONNECTION_REFUSED" in failed.error
    assert failed.content == "" and failed.evidence == []

    no_browser = await build_registry().research(
        "https://example.com/page", make_ctx(tmp_path, None, None)
    )
    assert no_browser.status == "source_unavailable"
    assert "browser" in no_browser.error.lower()

    async def empty_browser(url: str) -> BrowserPage:
        return BrowserPage(url=url, final_url=url, title="Empty App", text="   ", html="<html></html>")

    empty = await build_registry().research(
        "https://example.com/empty", make_ctx(tmp_path, None, empty_browser)
    )
    assert empty.status == "source_unavailable"
    assert empty.display_status == "Source Unavailable"
    assert "no readable public text" in empty.error
    assert empty.content == "" and empty.evidence == []


def test_adapter_registry_and_custom_adapters() -> None:
    class StubAdapter:
        name = "stub"
        source = "stub"
        method = "in-memory"
        access_constraints = "none"
        requires_token = False

        def supports(self, url: str) -> bool:
            return url.startswith("stub://")

        async def fetch(self, url: str, ctx: ResearchContext) -> Any:  # pragma: no cover - not called
            return None

    fallback = GeneralWebAdapter()
    registry = AdapterRegistry(adapters=[StubAdapter()], fallback=fallback)
    assert registry.adapter_for("stub://thing").name == "stub"
    assert registry.adapter_for("https://example.com").name == "general_web"
    assert registry.adapter_for("not a url").name == "general_web"
    assert {a["name"] for a in registry.describe()} == {"stub", "general_web"}
