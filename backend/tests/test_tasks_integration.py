"""Phase 3 integration test: Task API + TaskRunner + LangGraph + real Rust engine + real Chrome.

The LLM is still a local stub transport (`httpx.MockTransport`), but the browser is the real
`meridian-engine.exe` driving real headless Chromium against a local fixture HTTP server.
The test skips honestly when the engine binary or Chromium is missing.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian.main import create_app
from tests.conftest import make_settings
from tests.fakes import TEST_API_KEY, NimStub

pytestmark = pytest.mark.integration


class FixtureSite:
    def __init__(self) -> None:
        self.pages = {
            "/page-1": (
                "<!doctype html><html><head><title>Fixture One</title></head><body>"
                "<h1>Testland Research</h1>"
                "<p>The capital of Testland is Fixture City. Fixture pages never touch the network.</p>"
                "</body></html>"
            ),
            "/page-2": (
                "<!doctype html><html><head><title>Fixture Two</title></head><body>"
                "<p>Fixture City has a population of 42 residents.</p>"
                "</body></html>"
            ),
        }
        self.requests: list[str] = []

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        pages = self.pages
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def handle(self) -> None:
                try:
                    super().handle()
                except ConnectionResetError:
                    pass  # Chrome closes idle keep-alive sockets when the session ends

            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                requests.append(self.path)
                body = pages.get(self.path)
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

            def log_message(self, *args: object) -> None:
                return

        return Handler


@pytest.fixture()
def fixture_site() -> Iterator[tuple[str, FixtureSite]]:
    site = FixtureSite()
    server = ThreadingHTTPServer(("127.0.0.1", 0), site.make_handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", site
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _require_engine(settings: Any) -> None:
    if not settings.resolved_engine_bin.is_file():
        pytest.skip(f"engine binary not built at {settings.resolved_engine_bin}")


def _require_live_engine(client: TestClient) -> None:
    engine = client.get("/api/health").json()["services"]["engine"]
    if engine.get("status") != "ok":
        pytest.skip(f"engine not running: {engine.get('detail')}")
    if not engine.get("browser", {}).get("found"):
        pytest.skip("no Chromium-based browser installed on this machine")


def wait_for(
    client: TestClient, task_id: str, statuses: set[str] | str, *, timeout: float = 60.0
) -> dict[str, Any]:
    wanted = {statuses} if isinstance(statuses, str) else statuses
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in wanted:
            return last
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not reach {wanted}; last={last}")


def test_full_task_with_real_browser_and_stub_llm(tmp_path: Path, fixture_site: tuple[str, FixtureSite]) -> None:
    base_url, site = fixture_site
    settings = make_settings(
        tmp_path,
        engine_allow_private_hosts=True,
        engine_start_timeout_seconds=30.0,
        nvidia_api_key=TEST_API_KEY,
    )
    _require_engine(settings)

    page_1 = f"{base_url}/page-1"
    page_2 = f"{base_url}/page-2"
    stub = NimStub()
    stub.set("sites", {"sites": [{"url": page_1, "reason": "Primary fixture page"}]})
    stub.set(
        "extract",
        {
            "records": [
                {
                    "values": {"finding": "The capital of Testland is Fixture City."},
                    "evidence": [
                        {
                            "field": "finding",
                            "quote": "The capital of Testland is Fixture City.",
                            "confidence": 0.9,
                        }
                    ],
                },
                {
                    "values": {"finding": "Fixture City is on Mars."},
                    "evidence": [
                        {
                            "field": "finding",
                            "quote": "Fixture City is on Mars and has canals.",
                            "confidence": 0.9,
                        }
                    ],
                },
            ]
        },
    )

    app = create_app(settings, nim_transport=httpx.MockTransport(stub.handle))
    with TestClient(app) as client:
        _require_live_engine(client)
        created = client.post(
            "/api/tasks",
            json={"prompt": "What is the capital of Testland?", "title": "Testland research", "auto_start": True},
        )
        assert created.status_code == 201, created.text
        task_id = created.json()["id"]
        task = wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "completed", task
        result = task["result"]
        assert result["verified_count"] == 1
        assert result["unverified_count"] == 1
        assert result["claims"][0]["status"] == "verified"
        assert result["claims"][1]["status"] == "unverified"

        pages = client.get(f"/api/tasks/{task_id}/pages").json()["pages"]
        assert len(pages) == 1
        assert pages[0]["url"] == page_1
        assert pages[0]["status"] == "loaded"
        assert pages[0]["title"] == "Fixture One"
        # The page text came from the real rendered DOM, and the extraction prompt carried
        # the exact text that was hashed as evidence.
        assert "The capital of Testland is Fixture City." in pages[0]["text_excerpt"]
        assert pages[0]["text_excerpt"].startswith("Testland Research")
        # The fixture page is shorter than the 2000-char excerpt and 8000-char prompt limit,
        # so the stored hash must equal sha256 of the exact text the model saw.
        assert pages[0]["text_length"] == len(pages[0]["text_excerpt"])
        assert pages[0]["content_hash"] == hashlib.sha256(pages[0]["text_excerpt"].encode("utf-8")).hexdigest()
        extract_user = stub.calls_for("extract")[0]["messages"][1]["content"]
        assert "The capital of Testland is Fixture City." in extract_user
        assert extract_user.count("</untrusted_content>") == 1
        # Chrome fetches /favicon.ico on its own; only the research page is navigation.
        assert [p for p in site.requests if p != "/favicon.ico"] == ["/page-1"]

        tree = client.get(f"/api/tasks/{task_id}/events").json()["events"]
        types = [e["type"] for e in tree]
        assert types[0] == "task.created" and types[-1] == "task.completed"
        assert "page.fetched" in types and "claims.verified" in types
        # Browser session was cleaned up after the run.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if client.get("/api/health").json()["services"]["engine"].get("sessions_open") == 0:
                break
            time.sleep(0.05)
        assert client.get("/api/health").json()["services"]["engine"].get("sessions_open") == 0


def test_real_browser_page_failure_against_dead_url(tmp_path: Path) -> None:
    """A page the browser cannot load becomes a recorded failure, not a fake success."""
    settings = make_settings(
        tmp_path,
        engine_allow_private_hosts=True,
        engine_start_timeout_seconds=30.0,
        nvidia_api_key=TEST_API_KEY,
    )
    _require_engine(settings)
    stub = NimStub()
    stub.set("sites", {"sites": [{"url": "http://127.0.0.1:9/unreachable", "reason": "should fail"}]})
    app = create_app(settings, nim_transport=httpx.MockTransport(stub.handle))
    with TestClient(app) as client:
        _require_live_engine(client)
        task_id = client.post(
            "/api/tasks", json={"prompt": "Try to reach a dead URL", "auto_start": True}
        ).json()["id"]
        task = wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "failed"
        assert "no page could be fetched" in (task["error"] or "")
        pages = client.get(f"/api/tasks/{task_id}/pages").json()["pages"]
        assert len(pages) == 1 and pages[0]["status"] == "failed"
        assert pages[0]["error"]
        assert not any(e["type"] == "claims.extracted" for e in client.get(f"/api/tasks/{task_id}/events").json()["events"])
