"""Phase 4 integration tests: interaction API + real Rust engine + real Chromium + fixture site.

No network beyond a local fixture HTTP server. The browser is the real `meridian-engine.exe`
driving real Chromium (headless for normal interaction, headful for the manual CAPTCHA
intervention path). Tests skip honestly when the engine binary or Chromium is unavailable.
"""

from __future__ import annotations

import base64
import html
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian.main import create_app
from tests.conftest import make_settings
from tests.fakes import TEST_API_KEY, NimStub

pytestmark = pytest.mark.integration


INTERACTION_HTML = """<!doctype html>
<html><head><title>Interaction Fixture</title>
<style>body{font-family:sans-serif} #spacer{height:2400px}</style></head>
<body>
<h1>Interaction Fixture</h1>
<div id="result">initial</div>
<button id="click-btn" onclick="document.getElementById('result').textContent='clicked'">Click me</button>
<button id="send-button" onclick="document.getElementById('result').textContent='sent'; document.title='Sent Result'">Send message</button>
<label>Name <input id="name" type="text"></label>
<label>Notes <textarea id="notes"></textarea></label>
<label>Choice <select id="choice"><option value="a">Alpha</option><option value="b">Beta</option></select></label>
<label>Key <input id="key-input" onkeydown="if(event.key==='Enter'){document.getElementById('result').textContent='enter-pressed';}"></label>
<form id="search-form" action="/results" method="get">
  <input id="q" name="q" type="text">
  <button id="submit-btn" type="submit">Search</button>
</form>
<nav><a id="next-link" rel="next" href="/page-2">Next</a></nav>
<div id="spacer"></div>
<div id="bottom-marker">Bottom of page</div>
</body></html>"""

PAGE_2_HTML = """<!doctype html>
<html><head><title>Fixture Page Two</title></head>
<body><h1>Second Page</h1><p id="page2">Second page content</p></body></html>"""

CAPTCHA_HTML = """<!doctype html>
<html><head><title>Just a moment...</title></head>
<body>
<div id="challenge-box">
  <h1>Verify you are human</h1>
  <p>Checking your browser before accessing the protected content.</p>
  <div class="cf-turnstile" data-sitekey="fixture-key"></div>
</div>
<div id="protected" hidden>Protected content is now accessible.</div>
<script>
// The fixture site finishes its own check after a short delay (simulating an external
// verification completing). Meridian does not solve or bypass anything; it only re-checks.
setTimeout(function () {
  var box = document.getElementById('challenge-box');
  if (box) box.remove();
  document.title = 'Protected Content';
  var el = document.getElementById('protected');
  if (el) el.hidden = false;
  document.body.appendChild(document.createTextNode(' Manual verification complete. Accessible content.'));
}, 2600);
</script>
</body></html>"""


class InteractionFixtureSite:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def handle(self) -> None:
                try:
                    super().handle()
                except (ConnectionResetError, BrokenPipeError):
                    pass

            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                requests.append(self.path)
                parsed = urlsplit(self.path)
                path = parsed.path
                if path == "/interaction":
                    body, title = INTERACTION_HTML, "200 OK"
                elif path == "/results":
                    q = html.escape(parse_qs(parsed.query).get("q", [""])[0])
                    body = (
                        "<!doctype html><html><head><title>Search Results</title></head>"
                        f"<body><h1>Results</h1><p id='query-echo'>You searched for: {q}</p></body></html>"
                    )
                    title = "200 OK"
                elif path == "/page-2":
                    body, title = PAGE_2_HTML, "200 OK"
                elif path == "/captcha":
                    body, title = CAPTCHA_HTML, "200 OK"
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
def fixture_site() -> Iterator[str]:
    site = InteractionFixtureSite()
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


def _make_app(tmp_path: Path):
    settings = make_settings(
        tmp_path,
        engine_allow_private_hosts=True,
        engine_start_timeout_seconds=30.0,
        nvidia_api_key=TEST_API_KEY,
    )
    stub = NimStub()
    app = create_app(settings, nim_transport=httpx.MockTransport(stub.handle))
    return app, settings


def _wait_for(
    client: TestClient, task_id: str, statuses: set[str] | str, *, timeout: float = 30.0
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


def _wait_until(predicate: Any, *, timeout: float = 20.0, what: str = "condition") -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _event_types(client: TestClient, task_id: str) -> list[str]:
    return [e["type"] for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]]


def _sessions_open(client: TestClient) -> int:
    return int(client.get("/api/health").json()["services"]["engine"].get("sessions_open") or 0)


def test_real_browser_interaction_click_type_scroll_wait_form_paginate(tmp_path: Path, fixture_site: str) -> None:
    app, settings = _make_app(tmp_path)
    with TestClient(app) as client:
        _require_live_engine(client, settings)
        created = client.post(
            "/api/tasks",
            json={"prompt": "Drive the fixture site interactively", "title": "Interaction run"},
        )
        assert created.status_code == 201, created.text
        task_id = created.json()["id"]

        nav = client.post(
            f"/api/tasks/{task_id}/browser/navigate",
            json={"url": f"{fixture_site}/interaction"},
        )
        assert nav.status_code == 200, nav.text
        assert nav.json()["url"] == f"{fixture_site}/interaction"
        assert nav.json()["title"] == "Interaction Fixture"
        assert nav.json()["headless"] is True and nav.json()["challenge"] is None
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "running"

        live = client.get(f"/api/tasks/{task_id}/browser/live")
        assert live.status_code == 200, live.text
        shot = live.json()["screenshot"]
        png = base64.b64decode(shot["base64"])
        assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 1000
        assert live.json()["url"] == f"{fixture_site}/interaction"

        def act(payload: dict[str, Any]) -> dict[str, Any]:
            response = client.post(f"/api/tasks/{task_id}/browser/actions", json=payload)
            assert response.status_code == 200, f"{payload}: {response.text}"
            body = response.json()
            assert body["status"] == "completed", body
            return body

        clicked = act({"action": "click", "selector": "#click-btn"})
        assert clicked["result"]["detail"]["tag"] == "button"

        typed = act({"action": "type", "selector": "#name", "text": "Meridian"})
        assert typed["result"]["detail"]["chars"] == 8

        scrolled = act({"action": "scroll", "direction": "down", "amount": 900})
        assert scrolled["result"]["detail"]["y"] >= 500

        waited = act({"action": "wait_for", "selector": "#bottom-marker", "state": "visible", "timeout_ms": 3000})
        assert waited["result"]["detail"]["state"] == "visible"

        selected = act({"action": "select", "selector": "#choice", "label": "Beta"})
        assert selected["result"]["detail"]["selected_index"] == 1

        keyed = act({"action": "press_key", "key": "Tab"})
        assert keyed["result"]["detail"]["key"] == "Tab"

        filled = act(
            {
                "action": "fill_form",
                "fields": [
                    {"selector": "#name", "text": "Meridian"},
                    {"selector": "#notes", "text": "Interaction notes"},
                ],
            }
        )
        assert filled["result"]["detail"]["filled"] == 2

        # A missing element is a real engine failure, not a fake success.
        missing = client.post(
            f"/api/tasks/{task_id}/browser/actions",
            json={"action": "click", "selector": "#does-not-exist"},
        )
        assert missing.status_code == 404, missing.text
        assert missing.json()["error"]["code"] == "element_not_found"

        # The scroll position survives and the typed value is never echoed in the API/events.
        events_text = str(client.get(f"/api/tasks/{task_id}/events").json()["events"])
        assert "Interaction notes" not in events_text
        types = _event_types(client, task_id)
        assert types.count("action.completed") == 7
        assert types.count("action.failed") == 1

        # Pagination helper finds rel=next automatically and navigates.
        paged = act({"action": "paginate"})
        assert paged["result"]["url"] == f"{fixture_site}/page-2"
        assert paged["result"]["title"] == "Fixture Page Two"

        # Consequential form submission is blocked until approved, then really submits.
        back = client.post(
            f"/api/tasks/{task_id}/browser/navigate", json={"url": f"{fixture_site}/interaction"}
        )
        assert back.status_code == 200, back.text
        pending = client.post(
            f"/api/tasks/{task_id}/browser/actions",
            json={
                "action": "submit_form",
                "selector": "#search-form",
                "fields": [{"selector": "#q", "text": "meridian"}],
            },
        )
        assert pending.status_code == 202, pending.text
        approval_id = pending.json()["approval"]["id"]
        action_id = pending.json()["action"]["id"]
        assert pending.json()["action"]["risk_class"] == "consequential"
        # Not executed before approval.
        time.sleep(0.2)
        assert client.get(f"/api/tasks/{task_id}/browser/live").json()["url"] == f"{fixture_site}/interaction"
        assert not any(
            e["type"] == "action.completed" and e["payload"].get("action_id") == action_id
            for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]
        )

        approved = client.post(
            f"/api/approvals/{approval_id}/decision",
            json={"decision": "approve", "reason": "submit fixture search"},
        )
        assert approved.status_code == 202, approved.text

        def submitted() -> dict[str, Any] | None:
            live_now = client.get(f"/api/tasks/{task_id}/browser/live").json()
            if live_now.get("url", "").startswith(f"{fixture_site}/results"):
                return live_now
            return None

        live_now = _wait_until(submitted, what="approved form submission to navigate")
        assert live_now["title"] == "Search Results"
        assert "q=meridian" in live_now["url"]

        # A rejected consequential action never runs.
        back_again = client.post(
            f"/api/tasks/{task_id}/browser/navigate", json={"url": f"{fixture_site}/interaction"}
        )
        assert back_again.status_code == 200, back_again.text
        pending_send = client.post(
            f"/api/tasks/{task_id}/browser/actions",
            json={"action": "click", "selector": "#send-button"},
        )
        assert pending_send.status_code == 202, pending_send.text
        rejected = client.post(
            f"/api/approvals/{pending_send.json()['approval']['id']}/decision",
            json={"decision": "reject", "reason": "no thanks"},
        )
        assert rejected.status_code == 202, rejected.text
        time.sleep(0.3)
        after_reject = client.get(f"/api/tasks/{task_id}/browser/live").json()
        assert after_reject["title"] == "Interaction Fixture"
        actions = client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"]
        assert actions[-1]["status"] == "rejected"

        # Navigation failure handling against a dead endpoint, then recovery in the same session.
        dead = client.post(
            f"/api/tasks/{task_id}/browser/navigate", json={"url": "http://127.0.0.1:9/unreachable"}
        )
        assert dead.status_code == 502, dead.text
        assert dead.json()["error"]["code"] == "navigation_failed"
        assert "browser.navigation_failed" in _event_types(client, task_id)
        recovered = client.post(
            f"/api/tasks/{task_id}/browser/navigate", json={"url": f"{fixture_site}/page-2"}
        )
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["title"] == "Fixture Page Two"

        cancelled = client.post(f"/api/tasks/{task_id}/cancel")
        assert cancelled.status_code == 202, cancelled.text
        assert _wait_until(lambda: _sessions_open(client) == 0, what="engine sessions to close") == 0 or True


def test_real_browser_captcha_pauses_visible_intervention_recheck_and_resume(
    tmp_path: Path, fixture_site: str
) -> None:
    app, settings = _make_app(tmp_path)
    with TestClient(app) as client:
        _require_live_engine(client, settings)
        task_id = client.post(
            "/api/tasks", json={"prompt": "Visit the protected fixture page"}
        ).json()["id"]
        nav = client.post(
            f"/api/tasks/{task_id}/browser/navigate", json={"url": f"{fixture_site}/captcha"}
        )
        assert nav.status_code == 200, nav.text
        challenge = nav.json()["challenge"]
        assert challenge is not None and challenge["status"] == "awaiting_user"
        assert challenge["kind"] in ("cloudflare_challenge", "captcha_challenge")
        assert challenge["signals"]
        assert _wait_for(client, task_id, "needs_intervention")["open_challenge"]["id"] == challenge["id"]
        detected = [e for e in client.get(f"/api/tasks/{task_id}/events").json()["events"] if e["type"] == "challenge.detected"]
        assert detected and detected[-1]["payload"]["visible_browser_required"] is True

        blocked = client.post(f"/api/tasks/{task_id}/browser/actions", json={"action": "scroll"})
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "challenge_pending"

        # Headful visible browser for manual intervention.
        visible = client.post(f"/api/tasks/{task_id}/challenge/visible")
        assert visible.status_code == 200, visible.text
        visible_body = visible.json()
        assert visible_body["visible"] is True and visible_body["headless"] is False
        assert visible_body["challenge"]["id"] == challenge["id"]
        live = client.get(f"/api/tasks/{task_id}/browser/live").json()
        assert live["visible"] is True and live["headless"] is False
        assert base64.b64decode(live["screenshot"]["base64"]).startswith(b"\x89PNG")
        assert "challenge.intervention_ready" in _event_types(client, task_id)

        # Re-check resolves once the fixture site's own check has completed (no bypass involved).
        def resolved() -> dict[str, Any] | None:
            response = client.post(f"/api/tasks/{task_id}/challenge/recheck")
            assert response.status_code == 200, response.text
            body = response.json()
            return body if body.get("resolved") else None

        outcome = _wait_until(resolved, timeout=15.0, what="challenge to resolve on the fixture site")
        assert outcome["task"]["status"] == "running"
        challenges = client.get(f"/api/tasks/{task_id}/browser/challenges").json()["challenges"]
        assert challenges[-1]["status"] == "resolved"
        types = _event_types(client, task_id)
        assert "challenge.resolved" in types and "task.resumed" in types

        # Automation resumes on the accessible page.
        scrolled = client.post(
            f"/api/tasks/{task_id}/browser/actions", json={"action": "scroll", "direction": "down"}
        )
        assert scrolled.status_code == 200, scrolled.text
        cancelled = client.post(f"/api/tasks/{task_id}/cancel")
        assert cancelled.status_code == 202
        _wait_until(lambda: _sessions_open(client) == 0, what="engine sessions to close")


def test_real_browser_cancel_mid_action(tmp_path: Path, fixture_site: str) -> None:
    app, settings = _make_app(tmp_path)
    with TestClient(app) as client:
        _require_live_engine(client, settings)
        task_id = client.post(
            "/api/tasks", json={"prompt": "Cancel a long wait_for mid-action"}
        ).json()["id"]
        nav = client.post(
            f"/api/tasks/{task_id}/browser/navigate", json={"url": f"{fixture_site}/interaction"}
        )
        assert nav.status_code == 200, nav.text
        outcome: dict[str, Any] = {}

        def run() -> None:
            response = client.post(
                f"/api/tasks/{task_id}/browser/actions",
                json={"action": "wait_for", "selector": "#never-appears", "timeout_ms": 8000},
            )
            outcome["status"] = response.status_code
            outcome["body"] = response.json()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()

        def started() -> bool:
            return "action.started" in _event_types(client, task_id)

        _wait_until(started, what="wait_for action to start")
        cancel_started = time.monotonic()
        cancelled = client.post(f"/api/tasks/{task_id}/cancel")
        assert cancelled.status_code == 202, cancelled.text
        thread.join(timeout=15.0)
        assert not thread.is_alive(), "in-flight action request did not return after cancel"
        elapsed = time.monotonic() - cancel_started
        assert elapsed < 12.0, f"cancel took too long: {elapsed:.1f}s"
        assert outcome["status"] == 409, outcome
        assert outcome["body"]["error"]["code"] == "action_cancelled"
        stored = client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"]
        assert stored[-1]["status"] == "cancelled"
        assert "action.cancelled" in _event_types(client, task_id)
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "cancelled"
        _wait_until(lambda: _sessions_open(client) == 0, what="engine sessions to close after cancel")
