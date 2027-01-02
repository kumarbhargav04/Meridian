"""Phase 9 end-to-end test: real browser (Playwright) -> real backend -> real Rust engine.

The backend runs under a real uvicorn HTTP server serving the built frontend (`frontend/dist`),
launches the real `meridian-engine.exe` and drives real headless Chromium against a local
fixture website. The NVIDIA NIM transport is the deterministic local stub (no network). The
test exercises the visible UI controls end to end: create a task, approve it, observe
completion, inspect results and evidence, generate/download/open/delete an export, reject a
second task, and smoke every navigation section with no uncaught JS errors.

Skips honestly when the engine binary, built frontend, Playwright package or Chromium browser
is unavailable.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from meridian.core.config import REPO_ROOT
from meridian.main import create_app
from tests.conftest import make_settings
from tests.fakes import TEST_API_KEY, NimStub

pytestmark = pytest.mark.integration

FIXTURE_HTML = """<!doctype html>
<html><head><title>E2E Fixture Page</title></head>
<body>
<h1>Testland Research</h1>
<p>The capital of Testland is Fixture City. This sentence is present in the rendered DOM.</p>
</body></html>"""

EVIDENCE_SENTENCE = "The capital of Testland is Fixture City. This sentence is present in the rendered DOM."


class _FixtureSite:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        pages = {"/page-1": FIXTURE_HTML}
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def handle(self) -> None:
                try:
                    super().handle()
                except (ConnectionResetError, BrokenPipeError):
                    pass

            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                path = self.path.split("?", 1)[0]
                requests.append(path)
                body = pages.get(path)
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


@contextmanager
def _fixture_server() -> Iterator[tuple[str, _FixtureSite]]:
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


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _serve(app: Any) -> Iterator[str]:
    """Run the FastAPI app under a real uvicorn HTTP server in a background thread."""

    import uvicorn

    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        try:
            response = httpx.get(f"{base_url}/api/health", timeout=1.0)
            if response.status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    else:  # pragma: no cover - startup failure guard
        server.should_exit = True
        thread.join(timeout=10)
        raise AssertionError("backend server did not become healthy")
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=20.0)


@pytest.fixture()
def e2e_app(tmp_path: Path) -> Iterator[tuple[str, NimStub, _FixtureSite]]:
    """Real app + real engine + local fixture site + NIM stub, served over HTTP."""

    frontend_dist = REPO_ROOT / "frontend" / "dist"
    if not (frontend_dist / "index.html").is_file():
        pytest.skip("frontend/dist is not built; run `npm run build` in frontend/ first")
    settings = make_settings(
        tmp_path,
        engine_allow_private_hosts=True,
        engine_start_timeout_seconds=30.0,
        nvidia_api_key=TEST_API_KEY,
        task_max_recovery_attempts=0,
    )
    if not settings.resolved_engine_bin.is_file():
        pytest.skip(f"engine binary not built at {settings.resolved_engine_bin}")

    with _fixture_server() as (site_url, site):
        stub = NimStub()
        stub.set("risk", {"risk_level": "high", "reasons": ["Approval gate fixture"], "requires_approval": True})
        stub.set(
            "sites",
            {"sites": [{"url": f"{site_url}/page-1", "reason": "Primary fixture page"}]},
        )
        stub.set(
            "extract",
            {
                "records": [
                    {
                        "values": {"finding": "The capital of Testland is Fixture City."},
                        "evidence": [
                            {"field": "finding", "quote": EVIDENCE_SENTENCE, "confidence": 0.95}
                        ],
                    }
                ]
            },
        )
        app = create_app(settings, nim_transport=httpx.MockTransport(stub.handle))
        with _serve(app) as base_url:
            health = httpx.get(f"{base_url}/api/health", timeout=5.0).json()
            engine = health["services"]["engine"]
            if engine.get("status") != "ok":
                pytest.skip(f"engine not running: {engine.get('detail')}")
            if not engine.get("browser", {}).get("found"):
                pytest.skip("no Chromium-based browser installed on this machine")
            yield base_url, stub, site


def _open_page(playwright: Any, base_url: str) -> tuple[Any, Any, list[str]]:
    try:
        browser = playwright.chromium.launch(headless=True)
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"Playwright Chromium is unavailable: {exc}")
    try:
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.goto(base_url + "/", wait_until="networkidle")
    except Exception:
        # Never leak the launched browser if context/page creation or navigation fails.
        try:
            browser.close()
        except Exception:  # pragma: no cover - cleanup guard
            pass
        raise
    return browser, page, errors


def test_full_ui_flow(tmp_path: Path, e2e_app: tuple[str, NimStub, _FixtureSite]) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    from openpyxl import load_workbook

    base_url, stub, site = e2e_app
    with sync_api.sync_playwright() as playwright:
        browser, page, errors = _open_page(playwright, base_url)
        try:
            expect = sync_api.expect
            # Dashboard loads real health status.
            expect(page.get_by_role("heading", name="Command overview")).to_be_visible()
            expect(page.get_by_text("Operational").first).to_be_visible(timeout=15000)
            nav = page.get_by_role("complementary", name="Primary navigation")
            expect(nav).to_be_visible()

            # --- create a task through the UI; risk stub requires approval ---
            nav.get_by_role("button", name="New Task", exact=True).click()
            expect(page.get_by_role("heading", name="New Task", exact=True)).to_be_visible()
            page.locator("#task-prompt").fill("What is the capital of Testland?")
            page.locator("#task-title").fill("E2E Testland research")
            page.get_by_role("button", name="Create task").click()

            approval = page.get_by_role("region", name="Pending approval")
            expect(approval).to_be_visible(timeout=20000)
            expect(approval.get_by_text("Human approval required")).to_be_visible()
            expect(approval).to_contain_text("Approval gate fixture")
            approval.locator("input").fill("Verified by E2E")
            approval.get_by_role("button", name="Approve action").click()

            # Task completes after approval; event timeline shows persisted events.
            expect(page.get_by_role("button", name="Retry task")).to_be_visible(timeout=60000)
            expect(page.locator(".task-head")).to_contain_text("completed")
            expect(page.get_by_role("list", name="Execution events")).to_contain_text("task.completed")

            # --- results page (shared selected task) ---
            nav.get_by_role("button", name="Research Results", exact=True).click()
            expect(page.get_by_role("heading", name="Research Results")).to_be_visible()
            expect(page.get_by_role("heading", name="Task summary")).to_be_visible(timeout=15000)
            expect(page.get_by_text("1 verified", exact=False).first).to_be_visible()
            expect(page.get_by_text("The capital of Testland is Fixture City.").first).to_be_visible()
            expect(page.locator(".report-markdown")).to_contain_text(
                "The capital of Testland is Fixture City."
            )

            # --- generate, download, open and delete an xlsx export ---
            page.locator("#export-format").select_option("xlsx")
            page.get_by_role("button", name="Create export").click()
            export_table = page.get_by_role("table", name="Generated exports")
            expect(export_table).to_be_visible(timeout=15000)
            expect(export_table).to_contain_text(".xlsx")
            download_link = export_table.get_by_role("link", name="Download")
            expect(download_link).to_be_visible()
            download_path = tmp_path / "downloaded-export.xlsx"
            with page.expect_download() as download_info:
                download_link.click()
            download = download_info.value
            download.save_as(str(download_path))
            assert download_path.is_file() and download_path.stat().st_size > 1000
            workbook = load_workbook(download_path)
            assert "Records" in workbook.sheetnames
            assert any(
                "The capital of Testland is Fixture City." in str(value)
                for sheet in workbook.worksheets
                for row in sheet.iter_rows(values_only=True)
                for value in row
                if value is not None
            )
            export_table.get_by_role("button", name="Delete").click()
            expect(page.get_by_text("No exports generated for this task yet.")).to_be_visible(
                timeout=15000
            )

            # --- evidence viewer shows provenance and checks ---
            nav.get_by_role("button", name="Evidence Viewer", exact=True).click()
            expect(page.get_by_role("heading", name="Evidence Viewer")).to_be_visible()
            expect(page.get_by_role("heading", name="Verification overview")).to_be_visible(timeout=15000)
            expect(page.get_by_text("The capital of Testland is Fixture City.").first).to_be_visible()
            expect(page.get_by_text("Verification checks", exact=False).first).to_be_visible()

            # --- second task: reject the approval through the UI ---
            nav.get_by_role("button", name="New Task", exact=True).click()
            expect(page.get_by_role("heading", name="New Task", exact=True)).to_be_visible()
            page.locator("#task-prompt").fill("Second task that should be rejected")
            page.locator("#task-title").fill("E2E rejected research")
            page.get_by_role("button", name="Create task").click()
            rejection = page.get_by_role("region", name="Pending approval")
            expect(rejection).to_be_visible(timeout=20000)
            rejection.get_by_role("button", name="Reject action").click()
            expect(page.get_by_role("button", name="Retry task")).to_be_visible(timeout=30000)
            expect(page.locator(".task-head")).to_contain_text("cancelled")
            expect(page.get_by_role("list", name="Execution events")).to_contain_text("task.cancelled")
            # Rejection never fetched the page: the fixture server recorded exactly one page
            # request (from the first task) across both tasks.
            assert "task.completed" not in page.get_by_role("list", name="Execution events").inner_text()
            assert [path for path in site.requests if path != "/favicon.ico"] == ["/page-1"]

            # --- smoke every remaining navigation section ---
            for label in [
                "Task History",
                "Live Browser",
                "Voice Assistant",
                "Desktop Automation",
                "Settings",
                "System Health",
            ]:
                nav.get_by_role("button", name=label, exact=True).click()
                expect(page.locator(".topbar-title")).to_have_text(label)
                expect(page.get_by_role("heading", name=label, exact=True).first).to_be_visible(
                    timeout=15000
                )
            assert errors == [], errors
        finally:
            try:
                browser.close()
            except Exception:  # pragma: no cover - cleanup guard
                pass

    # The screenshot endpoint was never hit by this test; assert real backend ran the stub.
    assert len(stub.calls_for("extract")) == 1
    assert len(stub.calls_for("sites")) == 1
