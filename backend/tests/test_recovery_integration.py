"""Phase 9 recovery integration tests against the real Rust engine + real Chromium.

1. Engine crash mid-task: the real engine process is force-killed; the backend stays up,
   reports the engine unavailable, the task fails honestly with an engine-unavailable failure
   (not a stub timeout, no hang, no fabricated result), and later requests still work.
2. App lifespan restart: a task interrupted while an extraction node is in flight is left
   `paused` with its LangGraph checkpoint on disk after the first app's lifespan shuts down;
   a brand-new app instance on the same data directory (new engine process) resumes it and
   completes with verified evidence. This is a graceful in-process app restart, not an
   OS-level backend process kill (see report limitations).

Skips honestly when the engine binary or Chromium is unavailable.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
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

PAGE_TEXT = "The capital of Testland is Fixture City."
PAGE_HTML = (
    "<!doctype html><html><head><title>Recovery Fixture</title></head><body>"
    "<h1>Recovery Fixture</h1>"
    f"<p>{PAGE_TEXT}</p>"
    "</body></html>"
)


class _FixtureSite:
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
                if self.path.split("?", 1)[0] != "/page":
                    self.send_response(404)
                    self.end_headers()
                    return
                payload = PAGE_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: object) -> None:
                return

        return Handler


@contextmanager
def _fixture_site() -> Iterator[tuple[str, _FixtureSite]]:
    site = _FixtureSite()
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


def _wait(predicate: Any, *, timeout: float = 45.0, what: str = "condition") -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}; last={last!r}")


def _wait_task(client: TestClient, task_id: str, statuses: set[str], timeout: float = 45.0) -> dict[str, Any]:
    def check() -> dict[str, Any] | None:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        return data if data["status"] in statuses else None

    return _wait(check, timeout=timeout, what=f"task {task_id} to reach {statuses}")


def _force_kill(pid: int) -> None:
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/F", "/PID", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    else:  # pragma: no cover - Windows is the primary platform
        os.kill(pid, signal.SIGKILL)


def _stub_with_page(stub: NimStub, page_url: str) -> None:
    stub.set("sites", {"sites": [{"url": page_url, "reason": "Recovery fixture page"}]})
    stub.set(
        "extract",
        {
            "records": [
                {
                    "values": {"finding": "The capital of Testland is Fixture City."},
                    "evidence": [
                        {"field": "finding", "quote": PAGE_TEXT, "confidence": 0.9}
                    ],
                }
            ]
        },
    )


def test_engine_crash_mid_task_fails_honestly_and_backend_stays_up(tmp_path: Path) -> None:
    with _fixture_site() as (site_url, _site):
        settings = make_settings(
            tmp_path,
            engine_allow_private_hosts=True,
            engine_start_timeout_seconds=30.0,
            nvidia_api_key=TEST_API_KEY,
            task_max_recovery_attempts=0,
        )
        _require_engine(settings)
        stub = NimStub()
        _stub_with_page(stub, f"{site_url}/page")
        stub.block("sites")
        app = create_app(settings, nim_transport=httpx.MockTransport(stub.handle))
        with TestClient(app) as client:
            _require_live_engine(client)
            engine_pid = client.get("/api/health").json()["services"]["engine"]["pid"]
            assert isinstance(engine_pid, int)

            created = client.post(
                "/api/tasks",
                json={"prompt": "Research the recovery fixture", "title": "Crash task", "auto_start": True},
            )
            assert created.status_code == 201, created.text
            task_id = created.json()["id"]
            _wait(lambda: len(stub.calls_for("sites")) >= 1, timeout=20.0, what="sites LLM call")

            # Kill the Rust engine process while the task is mid-flight.
            _force_kill(engine_pid)
            engine_health = _wait(
                lambda: (
                    state
                    if (state := client.get("/api/health").json()["services"]["engine"]).get("status")
                    == "unavailable"
                    else None
                ),
                timeout=15.0,
                what="engine health to report unavailable",
            )
            assert engine_health.get("detail")

            # Let the blocked sites LLM call finish promptly; the task must then fail because
            # the engine is unavailable, not because of the stub's own gate timeout.
            stub.release("sites")
            task = _wait_task(client, task_id, {"failed", "completed", "cancelled"}, timeout=30.0)
            assert task["status"] == "failed", task
            assert task["error"]
            error_lower = task["error"].lower()
            assert "engine" in error_lower and (
                "not available" in error_lower
                or "engineunavailable" in error_lower
                or "connecterror" in error_lower
            ), task["error"]
            assert "gate timed out" not in error_lower
            events = client.get(f"/api/tasks/{task_id}/events").json()["events"]
            types = [event["type"] for event in events]
            assert types[-1] == "task.failed"
            assert "task.completed" not in types
            failed_payload = events[-1].get("payload", {})
            assert "engine" in str(failed_payload.get("error", "")).lower()
            assert len(stub.calls_for("sites")) == 1
            assert not stub.calls_for("extract")
            # No result/report was fabricated for a task whose browser engine died.
            assert task.get("result") is None

            # The backend itself remains responsive after the engine crash.
            health = client.get("/api/health").json()
            assert health["status"] == "degraded"
            assert health["services"]["database"]["status"] == "ok"
            assert health["services"]["engine"]["status"] == "unavailable"

            # Another task can still be created and managed (no wedged runner/semaphore).
            second = client.post(
                "/api/tasks",
                json={"prompt": "Second task after crash", "title": "After crash"},
            )
            assert second.status_code == 201, second.text
            second_id = second.json()["id"]
            assert client.post(f"/api/tasks/{second_id}/start").status_code == 200
            second_failed = _wait_task(client, second_id, {"failed", "completed", "cancelled"}, timeout=30.0)
            assert second_failed["status"] == "failed"
            assert client.get("/api/tasks").status_code == 200


def test_lifespan_restart_leaves_task_paused_and_resume_completes_from_checkpoint(
    tmp_path: Path,
) -> None:
    with _fixture_site() as (site_url, site):
        settings = make_settings(
            tmp_path,
            engine_allow_private_hosts=True,
            engine_start_timeout_seconds=30.0,
            nvidia_api_key=TEST_API_KEY,
            task_max_recovery_attempts=0,
        )
        _require_engine(settings)
        page_url = f"{site_url}/page"

        stub1 = NimStub()
        _stub_with_page(stub1, page_url)
        stub1.block("extract")
        app1 = create_app(settings, nim_transport=httpx.MockTransport(stub1.handle))
        with TestClient(app1) as client1:
            _require_live_engine(client1)
            created = client1.post(
                "/api/tasks",
                json={"prompt": "Research the restart fixture", "title": "Restart task", "auto_start": True},
            )
            assert created.status_code == 201, created.text
            task_id = created.json()["id"]
            # Wait until the page was fetched and the extraction node is actually in flight.
            _wait(lambda: len(stub1.calls_for("extract")) >= 1, timeout=45.0, what="extract in flight")
            in_flight = client1.get(f"/api/tasks/{task_id}").json()
            assert in_flight["status"] == "running"
            assert in_flight["current_phase"] == "extraction"
            assert [path for path in site.requests if path != "/favicon.ico"] == ["/page"]
            # Leaving the TestClient context shuts this app's lifespan/runner down (graceful
            # in-process restart, not an OS-level kill) while the worker is blocked inside
            # the extraction LLM call.
        stub1.release_all()

        # A brand-new app instance on the same data directory (new engine process).
        stub2 = NimStub()
        _stub_with_page(stub2, page_url)
        app2 = create_app(settings, nim_transport=httpx.MockTransport(stub2.handle))
        with TestClient(app2) as client2:
            _require_live_engine(client2)
            paused = client2.get(f"/api/tasks/{task_id}").json()
            assert paused["status"] == "paused", paused
            events = client2.get(f"/api/tasks/{task_id}/events").json()["events"]
            paused_events = [event for event in events if event["type"] == "task.paused"]
            assert paused_events
            assert paused_events[-1]["payload"]["reason"] in {
                "interrupted_by_shutdown",
                "interrupted_by_restart",
            }
            assert paused["result"] is None

            resumed = client2.post(f"/api/tasks/{task_id}/resume")
            assert resumed.status_code == 202, resumed.text
            done = _wait_task(client2, task_id, {"completed", "failed", "cancelled"}, timeout=45.0)
            assert done["status"] == "completed", done
            assert done["result"]["verified_count"] == 1
            assert PAGE_TEXT in done["result"]["report_markdown"]
            # The resumed run continued from the checkpointed observation state: the page was
            # fetched once before the restart and not re-fetched after resume.
            assert [path for path in site.requests if path != "/favicon.ico"] == ["/page"]
            assert stub2.calls_for("extract")
            event_types = [event["type"] for event in client2.get(f"/api/tasks/{task_id}/events").json()["events"]]
            assert "task.resumed" in event_types and "task.completed" in event_types
