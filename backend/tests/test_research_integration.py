"""Phase 5 integration: browser-rendered research path + challenge reporting with real Chromium.

Starts the real Rust engine + real headless Chromium against a local fixture HTTP server
(no external network). The rendered page's evidence sentence is assembled by JavaScript, so
a successful verified claim proves the DOM was actually rendered. The challenge fixture
must be reported as `Source Unavailable` (detected, never solved or bypassed).

Skips honestly when the engine binary or a Chromium-based browser is unavailable.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian.main import create_app
from tests.conftest import make_settings
from tests.fakes import TEST_API_KEY, NimStub

pytestmark = pytest.mark.integration

EVIDENCE_SENTENCE = "Rendered by JavaScript: The capital of Testland is Fixture City."

RENDERED_HTML = """<!doctype html>
<html><head><title>Rendered Fixture</title></head>
<body>
<h1>Rendered Fixture</h1>
<p>Static paragraph for the fixture page.</p>
<div id="app">JavaScript has not run yet.</div>
<script>
  (function () {
    var parts = ['Rendered', 'by', 'JavaScript:', 'The', 'capital', 'of', 'Testland', 'is', 'Fixture', 'City.'];
    document.getElementById('app').textContent = parts.join(' ');
  })();
</script>
</body></html>"""

CHALLENGE_HTML = """<!doctype html>
<html><head><title>Just a moment...</title></head>
<body>
<h1>Verify you are human</h1>
<p>Checking your browser before accessing the protected content.</p>
<div class="cf-turnstile" data-sitekey="fixture-key"></div>
</body></html>"""


class ResearchFixtureSite:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                requests.append(self.path)
                path = urlsplit(self.path).path
                if path == "/rendered":
                    body = RENDERED_HTML
                elif path == "/challenge":
                    body = CHALLENGE_HTML
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                payload = body.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: object) -> None:
                return

        return Handler


@pytest.fixture()
def research_fixture_site() -> Iterator[str]:
    site = ResearchFixtureSite()
    server = ThreadingHTTPServer(("127.0.0.1", 0), site.make_handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _require_live_engine(client: TestClient, settings: Any) -> None:
    if not settings.resolved_engine_bin.is_file():
        pytest.skip(f"engine binary not built at {settings.resolved_engine_bin}")
    engine = client.get("/api/health").json()["services"]["engine"]
    if engine.get("status") != "ok":
        pytest.skip(f"engine not running: {engine.get('detail')}")
    if not engine.get("browser", {}).get("found"):
        pytest.skip("no Chromium-based browser installed on this machine")


def _wait_for(client: TestClient, task_id: str, statuses: set[str], *, timeout: float = 45.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in statuses:
            return last
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not reach {statuses}; last={last}")


def test_real_browser_renders_general_page_and_reports_challenge_source_unavailable(
    tmp_path: Path, research_fixture_site: str
) -> None:
    settings = make_settings(
        tmp_path,
        engine_allow_private_hosts=True,
        engine_start_timeout_seconds=30.0,
        nvidia_api_key=TEST_API_KEY,
        task_max_sites=2,
        task_max_recovery_attempts=0,
    )
    stub = NimStub()
    rendered_url = f"{research_fixture_site}/rendered"
    challenge_url = f"{research_fixture_site}/challenge"
    stub.set(
        "sites",
        {
            "sites": [
                {"url": rendered_url, "reason": "JavaScript rendered fixture page"},
                {"url": challenge_url, "reason": "Challenge fixture page"},
            ]
        },
    )
    stub.set(
        "extract",
        {
            "records": [
                {
                    "values": {"finding": "The capital of Testland is Fixture City."},
                    "evidence": [
                        {"field": "finding", "quote": EVIDENCE_SENTENCE, "confidence": 0.9}
                    ],
                }
            ]
        },
    )
    raw_page = httpx.get(rendered_url, timeout=10)
    assert raw_page.status_code == 200
    assert EVIDENCE_SENTENCE not in raw_page.text  # only JavaScript assembles the sentence

    app = create_app(settings, nim_transport=httpx.MockTransport(stub.handle))
    with TestClient(app) as client:
        _require_live_engine(client, settings)
        created = client.post(
            "/api/tasks",
            json={"prompt": "Research the rendered fixture pages", "title": "Research browser path"},
        )
        assert created.status_code == 201, created.text
        task_id = created.json()["id"]
        assert client.post(f"/api/tasks/{task_id}/start").status_code == 200
        task = _wait_for(client, task_id, {"completed", "failed"})
        assert task["status"] == "completed", task
        result = task["result"]
        assert result["verified_count"] == 1
        sources = {item["url"]: item for item in result["sources"]}
        assert sources[rendered_url]["status"] == "loaded"
        assert sources[rendered_url]["source_adapter"] == "general_web"
        assert sources[challenge_url]["status"] == "source_unavailable"
        assert "challenge" in sources[challenge_url]["error"].lower()
        by_url = {item["url"]: item for item in result["research_results"]}
        assert EVIDENCE_SENTENCE in by_url[rendered_url]["content"]
        assert by_url[rendered_url]["evidence"][0]["kind"] == "page_text"
        assert by_url[challenge_url]["content"] == ""
        assert by_url[challenge_url]["evidence"] == []
        assert by_url[challenge_url]["status"] == "source_unavailable"

        pages = client.get(f"/api/tasks/{task_id}/pages").json()["pages"]
        pages_by_url = {p["url"]: p for p in pages}
        assert pages_by_url[rendered_url]["source_adapter"] == "general_web"
        assert pages_by_url[challenge_url]["status"] == "source_unavailable"

        events = client.get(f"/api/tasks/{task_id}/events").json()["events"]
        types = [e["type"] for e in events]
        assert "source.unavailable" in types
        unavailable = [e for e in events if e["type"] == "source.unavailable"]
        assert unavailable[0]["payload"]["adapter"] == "general_web"
        assert unavailable[0]["payload"]["display_status"] == "Source Unavailable"
        assert "- Sources unavailable / blocked: 1" in result["report_markdown"]
        assert "The capital of Testland is Fixture City." in result["report_markdown"]
