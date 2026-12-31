"""Phase 2 integration tests: real Rust engine process + real Chromium via CDP.

These tests launch `meridian-engine.exe` (built from `engine/`) with private-host
navigation enabled for local fixture pages, then drive an actual headless Chrome/Edge
through the authenticated `/v1` HTTP API. If the engine binary or a Chromium browser
is missing, the tests skip with an explicit reason instead of faking a pass.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Tuple

import pytest

from meridian.core.config import Settings
from meridian.engine_client.client import EngineClient, EngineHTTPError
from meridian.engine_client.process import EngineStartError, EngineSupervisor

from .conftest import make_settings

pytestmark = pytest.mark.integration

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_FIXTURE_PAGES = {
    "/": (
        "<!doctype html><html><head><title>Meridian Fixture</title></head>"
        "<body><h1>Hello Fixture</h1><p id='note'>local test page</p>"
        "<script>window.__fixtureValue = 42;</script></body></html>"
    ),
    "/second": (
        "<!doctype html><html><head><title>Second Page</title></head>"
        "<body><h1>Second</h1></body></html>"
    ),
}


@pytest.fixture()
def fixture_site() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            body = _FIXTURE_PAGES.get(self.path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            payload = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None:  # silence test server logs
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


async def _make_engine(settings: Settings) -> AsyncIterator[EngineClient]:
    if not settings.resolved_engine_bin.is_file():
        pytest.skip(f"engine binary not built at {settings.resolved_engine_bin}")
    supervisor = EngineSupervisor(settings)
    try:
        await supervisor.start()
    except EngineStartError as exc:
        pytest.skip(f"engine could not start: {exc}")
    client = supervisor.build_client(default_timeout=30.0)
    health = await client.health()
    if not health.get("browser", {}).get("found"):
        await supervisor.stop()
        pytest.skip("no Chromium-based browser installed on this machine")
    try:
        yield client
    finally:
        await supervisor.stop()


@pytest.fixture()
async def engine(tmp_path) -> AsyncIterator[EngineClient]:
    settings = make_settings(tmp_path, engine_allow_private_hosts=True)
    async for client in _make_engine(settings):
        yield client


async def test_chromium_session_lifecycle(
    engine: EngineClient, fixture_site: str, tmp_path
) -> None:
    health = await engine.health()
    assert "sessions" in health["capabilities"]
    assert health["browser"]["found"] is True
    assert health["sessions_open"] == 0

    session = await engine.create_session()
    session_id = session["session_id"]
    assert session["engine"] == "chromium"
    assert session["headless"] is True
    assert session["stealth_compatibility_mode"] is False
    assert session["browser"]["browser_version"]
    assert Path_exists(session["browser"]["browser_path"])

    listed = await engine.list_sessions()
    assert [s["session_id"] for s in listed] == [session_id]

    page = await engine.new_page(session_id)
    assert page["page_id"] == "page-1"
    assert page["url"] == "about:blank"

    plain_ua = await engine.evaluate(session_id, "page-1", "navigator.userAgent")
    assert "Chrome/" in plain_ua

    nav = await engine.navigate(session_id, "page-1", f"{fixture_site}/")
    assert nav["title"] == "Meridian Fixture"
    assert nav["url"] == f"{fixture_site}/"
    assert nav["elapsed_ms"] >= 0

    assert await engine.evaluate(session_id, "page-1", "document.querySelector('h1').textContent") == "Hello Fixture"
    assert await engine.evaluate(
        session_id, "page-1", "({answer: window.__fixtureValue, items: [1, 2, 3]})"
    ) == {"answer": 42, "items": [1, 2, 3]}
    assert await engine.evaluate(session_id, "page-1", "document.title") == "Meridian Fixture"

    with pytest.raises(EngineHTTPError) as excinfo:
        await engine.evaluate(session_id, "page-1", "throw new Error('boom from fixture')")
    assert excinfo.value.code == "browser_error"
    assert "boom from fixture" in excinfo.value.message

    # URL policy: non-http schemes, metadata addresses and credential URLs are refused.
    for blocked in (
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "http://169.254.169.254/latest/meta-data/",
        "https://user:secret@example.com/",
    ):
        with pytest.raises(EngineHTTPError) as blocked_exc:
            await engine.navigate(session_id, "page-1", blocked)
        assert blocked_exc.value.status_code == 400, blocked
        assert blocked_exc.value.code == "invalid_url", blocked
    # Page stayed on the fixture after refused navigations.
    assert await engine.evaluate(session_id, "page-1", "location.pathname") == "/"

    # DOM inspection (rendered HTML, selector-scoped, truncation, missing selector).
    document = await engine.dom(session_id, "page-1")
    assert document["truncated"] is False
    assert document["selector"] is None
    assert "<h1>Hello Fixture</h1>" in document["html"]
    assert document["length"] == len(document["html"])
    heading = await engine.dom(session_id, "page-1", selector="h1")
    assert heading["html"] == "<h1>Hello Fixture</h1>"
    assert heading["selector"] == "h1"
    truncated = await engine.dom(session_id, "page-1", max_chars=20)
    assert truncated["truncated"] is True
    assert len(truncated["html"]) == 20
    with pytest.raises(EngineHTTPError) as missing:
        await engine.dom(session_id, "page-1", selector="#does-not-exist")
    assert missing.value.status_code == 404
    assert missing.value.code == "element_not_found"
    with pytest.raises(EngineHTTPError) as zero:
        await engine.dom(session_id, "page-1", max_chars=0)
    assert zero.value.status_code == 400

    # Lean Rust extraction: HTML -> Markdown + structured metadata (low-RAM optimization).
    extracted = await engine.extract(session_id, "page-1")
    assert extracted["page_id"] == "page-1"
    assert extracted["markdown"].startswith("# Hello Fixture")
    assert "local test page" in extracted["markdown"]
    assert extracted["length"] == len(extracted["markdown"])
    assert extracted["truncated"] is False
    assert extracted["structured"]["title"] == "Meridian Fixture"
    assert extracted["structured"]["headings"][0] == {"level": 1, "text": "Hello Fixture"}
    assert extracted["structured"]["word_count"] > 0
    scoped_extract = await engine.extract(session_id, "page-1", selector="p#note", max_chars=5)
    assert scoped_extract["selector"] == "p#note"
    assert scoped_extract["truncated"] is True
    assert scoped_extract["markdown"] == "local"
    with pytest.raises(EngineHTTPError) as extract_missing:
        await engine.extract(session_id, "page-1", selector="#does-not-exist")
    assert extract_missing.value.status_code == 404
    assert extract_missing.value.code == "element_not_found"
    with pytest.raises(EngineHTTPError) as extract_zero:
        await engine.extract(session_id, "page-1", max_chars=0)
    assert extract_zero.value.status_code == 400

    # Accessibility tree from Chromium's real AX tree.
    ax = await engine.accessibility(session_id, "page-1")
    nodes = ax["tree"]["nodes"]
    assert ax["tree"]["node_count"] == len(nodes) > 0
    assert any(n["role"] == "heading" and n["name"] == "Hello Fixture" for n in nodes), nodes
    assert any(n["role"] == "RootWebArea" and n["name"] == "Meridian Fixture" for n in nodes), nodes

    # Screenshot: valid PNG saved to disk and inspected (signature + IHDR dimensions).
    png = await engine.screenshot_png(session_id, "page-1")
    assert png.startswith(PNG_MAGIC)
    assert len(png) > 1000
    shot_path = tmp_path / "fixture-screenshot.png"
    shot_path.write_bytes(png)
    saved = shot_path.read_bytes()
    assert saved == png
    width = int.from_bytes(saved[16:20], "big")
    height = int.from_bytes(saved[20:24], "big")
    assert (width, height) == (1440, 900)

    second = await engine.new_page(session_id, url=f"{fixture_site}/second", wait_until="dom_content_loaded")
    assert second["page_id"] == "page-2"
    assert second["title"] == "Second Page"
    await engine.close_page(session_id, "page-2")
    with pytest.raises(EngineHTTPError) as page_exc:
        await engine.get_page(session_id, "page-2")
    assert page_exc.value.status_code == 404
    assert page_exc.value.code == "page_not_found"

    # SSE: subscribe, trigger a navigation, then close the session and expect the stream to end.
    collected: list[dict] = []

    async def drain() -> None:
        async for event in engine.stream_events(session_id, idle_timeout=10):
            collected.append(event)

    drain_task = asyncio.create_task(drain())
    await asyncio.sleep(0.4)
    await engine.navigate(session_id, "page-1", f"{fixture_site}/second")
    for _ in range(50):
        if any(e.get("event") == "navigation.completed" for e in collected):
            break
        await asyncio.sleep(0.1)
    assert any(
        e.get("event") == "navigation.completed" and e.get("data", {}).get("title") == "Second Page"
        for e in collected
    ), collected

    closed = await engine.close_session(session_id)
    assert closed == {"closed": True, "session_id": session_id}
    await asyncio.wait_for(drain_task, timeout=10)

    with pytest.raises(EngineHTTPError) as gone:
        await engine.get_session(session_id)
    assert gone.value.status_code == 404
    assert gone.value.code == "session_not_found"
    assert await engine.list_sessions() == []
    assert (await engine.health())["sessions_open"] == 0


async def test_stealth_compatibility_mode_changes_only_the_user_agent(
    engine: EngineClient, fixture_site: str
) -> None:
    plain = await engine.create_session()
    plain_page = await engine.new_page(plain["session_id"], url=f"{fixture_site}/")
    plain_ua = await engine.evaluate(plain["session_id"], plain_page["page_id"], "navigator.userAgent")
    await engine.close_session(plain["session_id"])

    stealth = await engine.create_session(stealth_compatibility_mode=True)
    assert stealth["stealth_compatibility_mode"] is True
    assert stealth["browser"]["stealth_compatibility_mode"] is True
    page = await engine.new_page(stealth["session_id"], url=f"{fixture_site}/")
    ua = await engine.evaluate(stealth["session_id"], page["page_id"], "navigator.userAgent")
    webdriver = await engine.evaluate(stealth["session_id"], page["page_id"], "navigator.webdriver")
    await engine.close_session(stealth["session_id"])

    assert "Chrome/" in ua
    assert "Headless" not in ua
    assert ua != plain_ua
    # Stealth Compatibility Mode is compatibility only: it does not hide automation.
    assert webdriver is True


async def test_supervisor_stop_closes_browser_sessions_gracefully(tmp_path, fixture_site: str) -> None:
    settings = make_settings(tmp_path, engine_allow_private_hosts=True)
    if not settings.resolved_engine_bin.is_file():
        pytest.skip(f"engine binary not built at {settings.resolved_engine_bin}")
    supervisor = EngineSupervisor(settings)
    await supervisor.start()
    try:
        client = supervisor.build_client(default_timeout=30.0)
        health = await client.health()
        if not health.get("browser", {}).get("found"):
            pytest.skip("no Chromium-based browser installed on this machine")
        session = await client.create_session()
        await client.new_page(session["session_id"], url=f"{fixture_site}/")
        assert health["sessions_open"] == 0
        await supervisor.stop()
        # Graceful shutdown was used: the engine closed its browser session before exiting.
        assert any("browser session closed on shutdown" in line for line in supervisor._recent_output)
        assert supervisor.pid is None
        state = await supervisor.health()
        assert state["status"] == "unavailable"
    finally:
        await supervisor.stop()


async def test_obscura_reports_unsupported_honestly(engine: EngineClient) -> None:
    with pytest.raises(EngineHTTPError) as excinfo:
        await engine.create_session(engine="obscura")
    assert excinfo.value.status_code == 501
    assert excinfo.value.code == "unsupported"
    assert "Obscura" in excinfo.value.message


def Path_exists(path: str | None) -> bool:  # noqa: N802 - tiny helper
    from pathlib import Path

    return bool(path) and Path(path).is_file()


async def test_read_only_asset_blocking_keeps_html_css_and_js(engine: EngineClient) -> None:
    requested: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            requested.append(self.path)
            if self.path == "/":
                body = (
                    b"<!doctype html><html><head><title>Assets</title>"
                    b"<link rel='stylesheet' href='/style.css'></head>"
                    b"<body><h1>Assets</h1><img src='/asset.png'>"
                    b"<script>window.__loaded = true;</script></body></html>"
                )
                content_type = "text/html; charset=utf-8"
            elif self.path == "/style.css":
                body = b"h1 { color: rgb(1, 2, 3); }"
                content_type = "text/css"
            elif self.path == "/asset.png":
                body = PNG_MAGIC + b"\x00" * 16
                content_type = "image/png"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        plain = await engine.create_session()
        assert plain["block_non_essential_assets"] is False
        plain_page = await engine.new_page(plain["session_id"], url=f"{base}/")
        await asyncio.sleep(0.2)
        assert "/asset.png" in requested
        assert "/style.css" in requested
        await engine.close_session(plain["session_id"])

        requested.clear()
        blocked = await engine.create_session(block_non_essential_assets=True)
        assert blocked["block_non_essential_assets"] is True
        blocked_page = await engine.new_page(blocked["session_id"], url=f"{base}/")
        await asyncio.sleep(0.3)
        assert "/asset.png" not in requested
        assert "/style.css" in requested
        session_id, page_id = blocked["session_id"], blocked_page["page_id"]
        assert await engine.evaluate(session_id, page_id, "document.querySelector('h1').textContent") == "Assets"
        assert await engine.evaluate(session_id, page_id, "window.__loaded") is True
        assert (
            await engine.evaluate(
                session_id, page_id, "getComputedStyle(document.querySelector('h1')).color"
            )
            == "rgb(1, 2, 3)"
        )
        await engine.close_session(session_id)
    finally:
        server.shutdown()
        server.server_close()


async def _start_limited_engine(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, limits: dict[str, str]
) -> Tuple[EngineSupervisor, EngineClient]:
    if not settings.resolved_engine_bin.is_file():
        pytest.skip(f"engine binary not built at {settings.resolved_engine_bin}")
    for key, value in limits.items():
        monkeypatch.setenv(key, value)
    supervisor = EngineSupervisor(settings)
    try:
        await supervisor.start()
    except EngineStartError as exc:
        pytest.skip(f"engine could not start: {exc}")
    client = supervisor.build_client(default_timeout=30.0)
    health = await client.health()
    if not health.get("browser", {}).get("found"):
        await supervisor.stop()
        pytest.skip("no Chromium-based browser installed on this machine")
    return supervisor, client


async def test_low_ram_session_and_page_lifecycle_bounds(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path, engine_allow_private_hosts=True)
    # Long idle TTLs so the reaper never races the LRU eviction assertions; idle cleanup is
    # exercised in its own test with short TTLs below.
    limits = {
        "MERIDIAN_ENGINE_MAX_SESSIONS": "2",
        "MERIDIAN_ENGINE_MAX_PAGES_PER_SESSION": "2",
        "MERIDIAN_ENGINE_SESSION_IDLE_TTL_SECONDS": "120",
        "MERIDIAN_ENGINE_PAGE_IDLE_TTL_SECONDS": "120",
        "MERIDIAN_ENGINE_REAP_INTERVAL_SECONDS": "1",
    }
    supervisor, client = await _start_limited_engine(settings, monkeypatch, limits)
    try:
        health = await client.health()
        assert health["limits"] == {
            "max_sessions": 2,
            "max_pages_per_session": 2,
            "session_idle_ttl_seconds": 120,
            "page_idle_ttl_seconds": 120,
            "reap_interval_seconds": 1,
        }

        # Max sessions bound: creating a third session evicts the least-recently-active one.
        first = await client.create_session()
        second = await client.create_session()
        third = await client.create_session()
        open_ids = {item["session_id"] for item in await client.list_sessions()}
        assert len(open_ids) == 2
        assert first["session_id"] not in open_ids
        assert {second["session_id"], third["session_id"]} == open_ids
        with pytest.raises(EngineHTTPError) as evicted_session:
            await client.get_session(first["session_id"])
        assert evicted_session.value.status_code == 404
        assert evicted_session.value.code == "session_not_found"

        # Max pages bound: the oldest page is closed when a session exceeds its limit.
        sid = third["session_id"]
        page_one = await client.new_page(sid)
        page_two = await client.new_page(sid)
        page_three = await client.new_page(sid)
        with pytest.raises(EngineHTTPError) as evicted_page:
            await client.get_page(sid, page_one["page_id"])
        assert evicted_page.value.status_code == 404
        assert evicted_page.value.code == "page_not_found"
        assert (await client.get_page(sid, page_two["page_id"]))["page_id"] == page_two["page_id"]
        assert (await client.get_page(sid, page_three["page_id"]))["page_id"] == page_three["page_id"]
    finally:
        await supervisor.stop()


async def test_low_ram_idle_reaper_closes_pages_then_session(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path, engine_allow_private_hosts=True)
    limits = {
        "MERIDIAN_ENGINE_MAX_SESSIONS": "2",
        "MERIDIAN_ENGINE_MAX_PAGES_PER_SESSION": "2",
        "MERIDIAN_ENGINE_SESSION_IDLE_TTL_SECONDS": "6",
        "MERIDIAN_ENGINE_PAGE_IDLE_TTL_SECONDS": "1",
        "MERIDIAN_ENGINE_REAP_INTERVAL_SECONDS": "1",
    }
    supervisor, client = await _start_limited_engine(settings, monkeypatch, limits)
    try:
        session = await client.create_session()
        sid = session["session_id"]
        page = await client.new_page(sid)

        # Idle page cleanup: a page idle beyond page_idle_ttl_seconds is closed while the
        # session itself (longer TTL) stays open.
        deadline = asyncio.get_running_loop().time() + 5.0
        pages_left = 1
        while asyncio.get_running_loop().time() < deadline:
            sessions = {item["session_id"]: item for item in await client.list_sessions()}
            if sid in sessions:
                pages_left = sessions[sid]["browser"]["pages"]
                if pages_left == 0:
                    break
            await asyncio.sleep(0.2)
        assert pages_left == 0
        assert sid in {item["session_id"] for item in await client.list_sessions()}
        with pytest.raises(EngineHTTPError) as idle_page:
            await client.get_page(sid, page["page_id"])
        assert idle_page.value.code == "page_not_found"

        # Idle session cleanup: the now-idle session is closed after its TTL.
        deadline = asyncio.get_running_loop().time() + 12.0
        while asyncio.get_running_loop().time() < deadline:
            if not await client.list_sessions():
                break
            await asyncio.sleep(0.2)
        assert await client.list_sessions() == []
        assert (await client.health())["sessions_open"] == 0
    finally:
        await supervisor.stop()
