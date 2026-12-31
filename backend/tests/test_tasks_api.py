"""Task API tests: CRUD, idempotency, lifecycle commands, approvals, SSE, worker queue.

Uses the real FastAPI app + SQLite + LangGraph checkpointer, with a stub NIM transport and
an in-memory fake browser (no network, no Chrome). A real-browser integration test lives in
`test_tasks_integration.py`.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx
from fastapi.testclient import TestClient

from meridian.db.session import build_engine, build_session_factory, run_migrations
from meridian.main import create_app
from meridian.tasks import repository as repo
from tests.conftest import make_settings
from tests.fakes import TEST_API_KEY, FakeBrowser, NimStub

PAGE_1 = "https://fixture.example/page-1"
TEXT_1 = "The capital of Testland is Fixture City. Fixture pages never touch the network."
FINDING_1 = "The capital of Testland is Fixture City."
QUOTE_1 = "The capital of Testland is Fixture City."
FABRICATED = "Fixture City is on Mars."
FABRICATED_QUOTE = "Fixture City is on Mars and has canals."


def rec(finding: str, quote: str, confidence: float = 0.9) -> dict[str, Any]:
    return {
        "values": {"finding": finding},
        "evidence": [{"field": "finding", "quote": quote, "confidence": confidence}],
    }


def findings(*records: dict[str, Any]) -> dict[str, Any]:
    return {"records": list(records)}
HIGH_RISK = {"risk_level": "high", "reasons": ["Touches an account"], "requires_approval": True}


@contextmanager
def api_app(
    tmp_path: Path,
    *,
    stub: NimStub | None = None,
    browser: FakeBrowser | None = None,
    api_key: str | None = TEST_API_KEY,
    **overrides: Any,
) -> Iterator[tuple[TestClient, NimStub, FakeBrowser, Any]]:
    stub = stub or NimStub()
    browser = browser or FakeBrowser({PAGE_1: {"title": "Fixture One", "text": TEXT_1}})
    values: dict[str, Any] = {
        "engine_autostart": False,
        "nvidia_api_key": api_key,
        "task_max_concurrent": 2,
    }
    values.update(overrides)
    settings = make_settings(tmp_path, **values)
    app = create_app(
        settings,
        nim_transport=httpx.MockTransport(stub.handle) if api_key else None,
        browser_provider=browser,
    )
    with TestClient(app) as client:
        yield client, stub, browser, app


def wait_for(
    client: TestClient, task_id: str, statuses: set[str] | str, *, timeout: float = 15.0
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
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} did not reach {wanted} in {timeout}s; last={last}")


def wait_until(predicate: Any, *, timeout: float = 10.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def create(client: TestClient, prompt: str = "Research the fixture topic", **extra: Any) -> dict[str, Any]:
    response = client.post("/api/tasks", json={"prompt": prompt, **extra})
    assert response.status_code in (200, 201), response.text
    return response.json()


def event_types(client: TestClient, task_id: str) -> list[str]:
    return [e["type"] for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]]


def read_sse(client: TestClient, url: str, *, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    with client.stream("GET", url, headers=headers or {}) as response:
        assert response.status_code == 200, response.status_code
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line == "":
                if current:
                    events.append(current)
                    current = {}
                continue
            if line.startswith("id: "):
                current["id"] = int(line[4:])
            elif line.startswith("event: "):
                current["event"] = line[7:]
            elif line.startswith("data: "):
                current["data"] = json.loads(line[6:])
    return events


# --------------------------------------------------------------------------- create / validation
def test_create_validation(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, *_):
        assert client.post("/api/tasks", json={}).status_code == 422
        assert client.post("/api/tasks", json={"prompt": "  "}).status_code == 422
        assert client.post("/api/tasks", json={"prompt": "ab"}).status_code == 422
        assert client.post("/api/tasks", json={"prompt": "x" * 8001}).status_code == 422
        assert client.post("/api/tasks", json={"prompt": "valid prompt", "bogus": 1}).status_code == 422
        assert client.post("/api/tasks", json={"prompt": "valid prompt", "auto_start": "yes"}).status_code == 422
        assert client.post("/api/tasks", json={"prompt": 123}).status_code == 422


def test_create_task_persists_and_derives_title(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, _stub, _browser, app):
        response = client.post(
            "/api/tasks", json={"prompt": "  What is   the capital of Testland?  "}
        )
        assert response.status_code == 201
        task = response.json()
        assert task["status"] == "created"
        assert task["prompt"] == "What is   the capital of Testland?"
        assert task["title"] == "What is the capital of Testland?"
        assert task["current_phase"] is None and task["result"] is None and task["error"] is None
        assert uuid.UUID(task["id"])
        # row is really in SQLite
        with app.state.session_factory() as session:
            row = repo.get_task(app.state.session_factory, task["id"])
            assert row is not None and row.prompt == task["prompt"]
        assert event_types(client, task["id"]) == ["task.created"]
        # explicit title and no auto-start: nothing runs, no LLM calls
        explicit = client.post(
            "/api/tasks", json={"prompt": "Another prompt", "title": "  My   Title "}
        ).json()
        assert explicit["title"] == "My Title"
        assert _stub.calls == []
        assert client.get(f"/api/tasks/{explicit['id']}").json()["running"] is False


def test_idempotency_body_and_header(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, *_):
        first = client.post("/api/tasks", json={"prompt": "Idempotent prompt", "idempotency_key": "key-1"})
        assert first.status_code == 201
        replay = client.post("/api/tasks", json={"prompt": "Different text now", "idempotency_key": "key-1"})
        assert replay.status_code == 200
        assert replay.headers.get("Idempotent-Replayed") == "true"
        assert replay.json()["id"] == first.json()["id"]
        assert replay.json()["prompt"] == "Idempotent prompt"

        by_header = client.post(
            "/api/tasks", json={"prompt": "Header idempotent"}, headers={"Idempotency-Key": "key-2"}
        )
        assert by_header.status_code == 201
        header_replay = client.post(
            "/api/tasks", json={"prompt": "Header idempotent"}, headers={"Idempotency-Key": "key-2"}
        )
        assert header_replay.status_code == 200
        assert header_replay.json()["id"] == by_header.json()["id"]
        # body key takes precedence and header can replay a body-key task
        mixed = client.post(
            "/api/tasks",
            json={"prompt": "mixed", "idempotency_key": "key-1"},
            headers={"Idempotency-Key": "ignored"},
        )
        assert mixed.status_code == 200 and mixed.json()["id"] == first.json()["id"]

        listed = client.get("/api/tasks").json()
        ids = {t["id"] for t in listed["tasks"]}
        assert first.json()["id"] in ids and by_header.json()["id"] in ids
        assert listed["counts"]["created"] == 2 and listed["counts"]["total"] == 2
        assert len(client.get("/api/tasks", params={"status": "created"}).json()["tasks"]) == 2
        assert client.get("/api/tasks", params={"status": "completed"}).json()["tasks"] == []


def test_get_list_delete_and_not_found_envelopes(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, *_):
        missing = "00000000-0000-0000-0000-000000000000"
        r = client.get(f"/api/tasks/{missing}")
        assert r.status_code == 404 and r.json()["error"]["code"] == "task_not_found"
        for method, path in [
            ("delete", f"/api/tasks/{missing}"),
            ("post", f"/api/tasks/{missing}/start"),
            ("post", f"/api/tasks/{missing}/pause"),
            ("post", f"/api/tasks/{missing}/resume"),
            ("post", f"/api/tasks/{missing}/cancel"),
            ("post", f"/api/tasks/{missing}/retry"),
            ("get", f"/api/tasks/{missing}/events"),
            ("get", f"/api/tasks/{missing}/plan"),
            ("get", f"/api/tasks/{missing}/pages"),
            ("get", f"/api/tasks/{missing}/results"),
            ("get", f"/api/tasks/{missing}/evidence"),
            ("get", f"/api/tasks/{missing}/llm-calls"),
            ("get", f"/api/tasks/{missing}/approvals"),
            ("get", f"/api/tasks/{missing}/events/stream"),
        ]:
            resp = getattr(client, method)(path)
            assert resp.status_code == 404, (method, path, resp.status_code)
            assert resp.json()["error"]["code"] == "task_not_found"
        # task artifacts exist and are empty before running
        task = create(client)
        assert client.get(f"/api/tasks/{task['id']}/plan").json() == {"plan": None}
        assert client.get(f"/api/tasks/{task['id']}/pages").json() == {"pages": []}
        empty_results = client.get(f"/api/tasks/{task['id']}/results").json()
        assert empty_results["schema"] is None and empty_results["records"] == []
        assert empty_results["report_markdown"] is None and empty_results["verified_count"] == 0
        empty_evidence = client.get(f"/api/tasks/{task['id']}/evidence").json()
        assert empty_evidence["claims"] == [] and empty_evidence["sources"] == []
        assert client.get(f"/api/tasks/{task['id']}/llm-calls").json() == {"calls": []}
        assert client.get(f"/api/tasks/{task['id']}/approvals").json() == {"approvals": []}
        # lifecycle commands are rejected in the wrong state
        for action in ("pause", "resume", "retry"):
            resp = client.post(f"/api/tasks/{task['id']}/{action}")
            assert resp.status_code == 409, (action, resp.text)
            assert resp.json()["error"]["code"] == "invalid_state"
        # cancelling a task that has not started marks it cancelled without running anything
        cancel = client.post(f"/api/tasks/{task['id']}/cancel")
        assert cancel.status_code == 202 and cancel.json()["status"] == "cancelled"
        assert cancel.json()["error"] is None
        assert event_types(client, task["id"])[-1] == "task.cancelled"
        assert client.post(f"/api/tasks/{task['id']}/cancel").status_code == 409
        # delete works for a finished task and cascades
        deleted = client.delete(f"/api/tasks/{task['id']}")
        assert deleted.status_code == 200 and deleted.json() == {"deleted": True, "task_id": task["id"]}
        assert client.get(f"/api/tasks/{task['id']}").status_code == 404
        assert client.delete(f"/api/tasks/{task['id']}").status_code == 404


# --------------------------------------------------------------------------- not configured
def test_start_without_api_key_fails_honestly_with_not_configured(tmp_path: Path) -> None:
    with api_app(tmp_path, api_key=None) as (client, stub, browser, app):
        response = client.post("/api/tasks", json={"prompt": "Research the fixture topic", "auto_start": True})
        assert response.status_code == 201
        task = wait_for(client, response.json()["id"], "failed")
        assert task["error"] == "not_configured: NVIDIA_API_KEY is not configured; live LLM calls are unavailable"
        assert task["finished_at"] is not None
        assert task["result"] is None
        types = event_types(client, task["id"])
        assert types[:3] == ["task.created", "task.queued", "task.started"]
        failed_node = [e for e in client.get(f"/api/tasks/{task['id']}/events").json()["events"] if e["type"] == "node.failed"]
        assert failed_node[0]["payload"]["node"] == "intent"
        assert "not_configured" in failed_node[0]["payload"]["error"]
        assert types[-1] == "task.failed"
        calls = client.get(f"/api/tasks/{task['id']}/llm-calls").json()["calls"]
        assert len(calls) == 1
        assert calls[0]["status"] == "error" and calls[0]["error_code"] == "not_configured"
        assert calls[0]["requested_model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
        assert calls[0]["model"] is None and calls[0]["attempts"] == 0
        assert stub.calls == []
        assert browser.calls == []
        # the failure is visible via health (configuration status is reported honestly)
        health = client.get("/api/health").json()
        assert health["services"]["nvidia_nim"]["status"] == "not_configured"


# --------------------------------------------------------------------------- full flow
def test_full_stub_flow_with_artifacts_and_sse_replay(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, stub, browser, app):
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1), rec(FABRICATED, FABRICATED_QUOTE)))
        created = client.post(
            "/api/tasks",
            json={"prompt": "What is the capital of Testland?", "title": "Testland research", "auto_start": True},
        )
        assert created.status_code == 201
        task_id = created.json()["id"]
        task = wait_for(client, task_id, "completed")

        assert task["title"] == "Testland research"
        assert task["error"] is None and task["finished_at"] is not None
        assert task["current_phase"] == "completed"
        assert task["risk_level"] == "low"
        result = task["result"]
        assert result["verified_count"] == 1 and result["unverified_count"] == 1
        assert result["claims"][0]["status"] == "verified"
        assert "The capital of Testland is Fixture City." in result["report_markdown"]

        plan = client.get(f"/api/tasks/{task_id}/plan").json()["plan"]
        assert plan["version"] == 1 and plan["plan"]["steps"][0]["step"] == "Find primary sources"
        pages = client.get(f"/api/tasks/{task_id}/pages").json()["pages"]
        assert len(pages) == 1 and pages[0]["url"] == PAGE_1 and pages[0]["status"] == "loaded"
        calls = client.get(f"/api/tasks/{task_id}/llm-calls").json()["calls"]
        assert [c["purpose"] for c in calls] == ["intent", "plan", "risk", "sites", "schema", "extract"]
        assert all(c["status"] == "ok" for c in calls)
        assert client.get(f"/api/tasks/{task_id}/approvals").json()["approvals"] == []
        assert task["pending_approval"] is None and task["running"] is False

        stored_events = client.get(f"/api/tasks/{task_id}/events").json()["events"]
        stored_types = [e["type"] for e in stored_events]
        assert stored_types[0] == "task.created"
        assert stored_types[-1] == "task.completed"
        assert [e["seq"] for e in stored_events] == list(range(1, len(stored_events) + 1))
        # artifact JSON never exposes secrets
        assert TEST_API_KEY not in json.dumps([task, pages, calls, stored_events])

        # SSE replay of a finished task yields the full persisted history and closes.
        streamed = read_sse(client, f"/api/tasks/{task_id}/events/stream")
        assert [e["event"] for e in streamed] == stored_types
        assert [e["id"] for e in streamed] == [e["seq"] for e in stored_events]
        assert streamed[-1]["data"]["type"] == "task.completed"
        assert streamed[-1]["data"]["payload"] == {"verified": 1, "unverified": 1, "sources": 1}
        assert all(e["data"]["task_id"] == task_id for e in streamed)

        # Resume from a cursor: only events after that seq are sent.
        cursor = next(e["seq"] for e in stored_events if e["type"] == "sites.selected")
        tail = read_sse(client, f"/api/tasks/{task_id}/events/stream", headers={"Last-Event-ID": str(cursor)})
        assert tail[0]["id"] == cursor + 1
        assert all(e["id"] > cursor for e in tail)
        assert tail[-1]["event"] == "task.completed"
        by_query = read_sse(client, f"/api/tasks/{task_id}/events/stream?after_seq={cursor}")
        assert [e["id"] for e in by_query] == [e["id"] for e in tail]

        # Paginated event replay via REST honors after_seq.
        page = client.get(f"/api/tasks/{task_id}/events", params={"after_seq": cursor}).json()["events"]
        assert page[0]["seq"] == cursor + 1

        assert not any(name == "new_page" and url != PAGE_1 for name, url in browser.calls)
        assert ("create_session", {"stealth": False}) in browser.calls
        assert len(browser.sessions) == 0  # browser session was closed after the run


def test_live_sse_stream_receives_events_while_task_runs(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, stub, _browser, _app):
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        stub.block("extract")
        task_id = create(client, auto_start=True)["id"]
        wait_until(lambda: len(stub.calls_for("extract")) == 1, what="extract call in flight")

        collected: list[dict[str, Any]] = []
        errors: list[BaseException] = []

        def consume() -> None:
            try:
                collected.extend(read_sse(client, f"/api/tasks/{task_id}/events/stream"))
            except BaseException as exc:  # noqa: BLE001 - surfaced in the main thread
                errors.append(exc)

        reader = threading.Thread(target=consume, daemon=True)
        reader.start()
        # The stream is live while the task is still blocked inside extraction: the task
        # is not finished yet, so the stream cannot have completed.
        deadline = time.monotonic() + 5.0
        while not collected and time.monotonic() < deadline:
            time.sleep(0.02)
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "running"
        stub.release("extract")
        reader.join(timeout=10.0)
        assert not reader.is_alive()
        assert errors == []
        assert collected[-1]["event"] == "task.completed"
        ids = [e["id"] for e in collected]
        assert ids == sorted(ids) and len(ids) == len(set(ids))
        events = [e["event"] for e in collected]
        assert events[0] == "task.created" and "task.started" in events
        assert "task.completed" in events
        assert wait_for(client, task_id, "completed")["result"]["verified_count"] == 1


# --------------------------------------------------------------------------- pause / resume
def test_pause_and_resume_via_api_preserves_progress(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, stub, browser, _app):
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        stub.block("sites")
        task_id = create(client, auto_start=True)["id"]
        wait_until(lambda: len(stub.calls_for("sites")) == 1, what="sites call in flight")
        wait_for(client, task_id, "running")

        paused_request = client.post(f"/api/tasks/{task_id}/pause")
        assert paused_request.status_code == 202
        assert paused_request.json()["status"] == "running"  # still finishing the current node
        stub.release("sites")

        paused = wait_for(client, task_id, "paused")
        assert paused["error"] is None and paused["finished_at"] is None
        assert paused["result"] is None
        assert paused["current_phase"] == "website_selection"
        types = event_types(client, task_id)
        assert "task.pause_requested" in types
        paused_event = [e for e in client.get(f"/api/tasks/{task_id}/events").json()["events"] if e["type"] == "task.paused"]
        assert paused_event[-1]["payload"] == {"reason": "paused_by_user"}
        assert types[-1] == "task.paused"
        # observation/extraction did not run while paused
        assert len(stub.calls_for("extract")) == 0
        assert not any(name == "new_page" for name, _ in browser.calls)

        # commands valid only in the wrong states
        assert client.post(f"/api/tasks/{task_id}/start").status_code == 409
        assert client.post(f"/api/tasks/{task_id}/pause").status_code == 409

        resumed = client.post(f"/api/tasks/{task_id}/resume")
        assert resumed.status_code == 202 and resumed.json()["status"] == "queued"
        completed = wait_for(client, task_id, "completed")
        assert completed["result"]["verified_count"] == 1
        # resumed from checkpoint: sites was called once, extraction once, page fetched once
        assert len(stub.calls_for("sites")) == 1
        assert len(stub.calls_for("extract")) == 1
        assert len(stub.calls_for("intent")) == 1
        assert [url for name, url in browser.calls if name == "new_page"] == [PAGE_1]
        assert len(client.get(f"/api/tasks/{task_id}/pages").json()["pages"]) == 1
        types = event_types(client, task_id)
        assert types.count("task.resumed") == 1
        assert types[-1] == "task.completed"


# --------------------------------------------------------------------------- cancel
def test_cancel_running_task_stops_and_is_not_resumable(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, stub, browser, _app):
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        stub.block("extract")
        task_id = create(client, auto_start=True)["id"]
        wait_until(lambda: len(stub.calls_for("extract")) == 1, what="extract call in flight")
        response = client.post(f"/api/tasks/{task_id}/cancel")
        assert response.status_code == 202
        cancelled = wait_for(client, task_id, "cancelled")
        assert cancelled["error"] is None and cancelled["result"] is None
        assert cancelled["finished_at"] is not None
        types = event_types(client, task_id)
        assert types[-1] == "task.cancelled"
        last = client.get(f"/api/tasks/{task_id}/events").json()["events"][-1]
        assert last["payload"] == {"reason": "cancelled_by_user"}
        # the page fetched before extraction stays recorded, but the session is cleaned up
        assert len(client.get(f"/api/tasks/{task_id}/pages").json()["pages"]) == 1
        assert len(browser.sessions) == 0  # browser session cleaned up on cancel
        assert client.post(f"/api/tasks/{task_id}/cancel").status_code == 409
        assert client.post(f"/api/tasks/{task_id}/resume").status_code == 409
        stub.release("extract")


def test_cancel_paused_queued_and_awaiting_approval(tmp_path: Path) -> None:
    with api_app(tmp_path, task_max_concurrent=1) as (client, stub, browser, _app):
        # --- paused task
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        stub.block("sites")
        first = create(client, prompt="First paused task", auto_start=True)["id"]
        wait_until(lambda: len(stub.calls_for("sites")) == 1, what="sites in flight")
        client.post(f"/api/tasks/{first}/pause")
        stub.release("sites")
        wait_for(client, first, "paused")
        assert client.post(f"/api/tasks/{first}/cancel").status_code == 202
        assert wait_for(client, first, "cancelled")["error"] is None

        # --- queued task (blocked behind the single concurrency slot)
        stub.block("sites")
        blocker = create(client, prompt="Blocker task", auto_start=True)["id"]
        wait_until(lambda: len(stub.calls_for("sites")) == 1, what="blocker sites in flight")
        queued = create(client, prompt="Queued task", auto_start=True)["id"]
        wait_for(client, queued, "queued")
        assert client.post(f"/api/tasks/{queued}/cancel").status_code == 202
        assert wait_for(client, queued, "cancelled")["error"] is None
        queued_types = event_types(client, queued)
        assert "task.started" not in queued_types and queued_types[-1] == "task.cancelled"
        # blocker still running and unaffected
        assert client.get(f"/api/tasks/{blocker}").json()["status"] == "running"
        stub.release("sites")
        assert wait_for(client, blocker, "completed")["result"]["verified_count"] == 1

        # --- awaiting approval task
        stub.set("risk", HIGH_RISK)
        stub.block("sites")
        approval_task = create(client, prompt="Needs approval", auto_start=True)["id"]
        wait_for(client, approval_task, "awaiting_approval")
        approvals = client.get(f"/api/tasks/{approval_task}/approvals").json()["approvals"]
        assert len(approvals) == 1 and approvals[0]["status"] == "pending"
        assert client.get(f"/api/tasks/{approval_task}").json()["pending_approval"]["id"] == approvals[0]["id"]
        # a decision on a cancelled task is rejected once the task is cancelled
        assert client.post(f"/api/tasks/{approval_task}/cancel").status_code == 202
        cancelled = wait_for(client, approval_task, "cancelled")
        assert cancelled["pending_approval"] is None
        cancelled_approvals = client.get(f"/api/tasks/{approval_task}/approvals").json()["approvals"]
        assert cancelled_approvals[0]["status"] == "cancelled"
        decision = client.post(
            f"/api/approvals/{approvals[0]['id']}/decision", json={"decision": "approve"}
        )
        assert decision.status_code == 409
        assert decision.json()["error"]["code"] == "invalid_state"
        stub.release("sites")


# --------------------------------------------------------------------------- retry
def test_retry_failed_task_resets_evidence_and_reruns(tmp_path: Path) -> None:
    with api_app(tmp_path, task_max_recovery_attempts=0) as (client, stub, browser, _app):
        stub.set("extract", findings(rec(FABRICATED, FABRICATED_QUOTE)))
        task_id = create(client, auto_start=True)["id"]
        failed = wait_for(client, task_id, "failed")
        assert failed["result"]["verified_count"] == 0
        assert len(client.get(f"/api/tasks/{task_id}/pages").json()["pages"]) == 1

        # retry with better evidence available
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        response = client.post(f"/api/tasks/{task_id}/retry")
        assert response.status_code == 202 and response.json()["status"] == "queued"
        completed = wait_for(client, task_id, "completed")
        assert completed["error"] is None
        assert completed["result"]["verified_count"] == 1
        # fresh run: evidence reset, plan versioned, all nodes re-ran
        pages = client.get(f"/api/tasks/{task_id}/pages").json()["pages"]
        assert len(pages) == 1 and pages[0]["status"] == "loaded"
        assert client.get(f"/api/tasks/{task_id}/plan").json()["plan"]["version"] == 2
        assert len(stub.calls_for("intent")) == 2
        assert [url for name, url in browser.calls if name == "new_page"] == [PAGE_1, PAGE_1]
        types = event_types(client, task_id)
        assert "task.retried" in types
        assert types[-1] == "task.completed"
        assert client.post(f"/api/tasks/{task_id}/retry").status_code == 202
        assert wait_for(client, task_id, "completed")["result"]["verified_count"] == 1  # completed tasks may be retried


# --------------------------------------------------------------------------- approvals
def test_approval_approve_and_reject_flows_via_api(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, stub, browser, app):
        stub.set("risk", HIGH_RISK)
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))

        # --- approve
        task_id = create(client, prompt="Open pages for research", auto_start=True)["id"]
        waiting = wait_for(client, task_id, "awaiting_approval")
        pending = waiting["pending_approval"]
        assert pending is not None and pending["status"] == "pending"
        assert pending["description"].startswith("Approve opening web pages for:")
        assert pending["risk_level"] == "high"
        assert waiting["risk_level"] == "high"
        assert waiting["running"] is False
        assert not any(name == "new_page" for name, _ in browser.calls)  # blocked before browsing
        assert len(stub.calls_for("sites")) == 0
        assert "approval.requested" in event_types(client, task_id)
        assert "task.awaiting_approval" in event_types(client, task_id)

        bad = client.post(f"/api/approvals/{pending['id']}/decision", json={"decision": "maybe"})
        assert bad.status_code == 422
        unknown = client.post(
            f"/api/approvals/{uuid.uuid4()}/decision", json={"decision": "approve"}
        )
        assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "approval_not_found"

        approved = client.post(
            f"/api/approvals/{pending['id']}/decision", json={"decision": "approve", "reason": "ok to browse"}
        )
        assert approved.status_code == 202
        assert approved.json()["approval"]["status"] == "approved"
        completed = wait_for(client, task_id, "completed")
        assert completed["result"]["verified_count"] == 1
        approvals = client.get(f"/api/tasks/{task_id}/approvals").json()["approvals"]
        assert len(approvals) == 1
        assert approvals[0]["status"] == "approved" and approvals[0]["reason"] == "ok to browse"
        assert approvals[0]["decided_by"] == "user" and approvals[0]["decided_at"] is not None
        # deciding twice conflicts
        again = client.post(f"/api/approvals/{pending['id']}/decision", json={"decision": "reject"})
        assert again.status_code == 409
        assert "approval.decided" in event_types(client, task_id)
        with app.state.session_factory() as session:
            from sqlalchemy import select
            from meridian.db.models import AuditLog

            actions = list(session.scalars(select(AuditLog.action)))
            assert "approval.decide" in actions and "task.create" in actions

        # --- reject
        browser.calls.clear()
        stub.calls.clear()
        task_b = create(client, prompt="Reject me", auto_start=True)["id"]
        waiting_b = wait_for(client, task_b, "awaiting_approval")
        approval_b = waiting_b["pending_approval"]
        rejected = client.post(
            f"/api/approvals/{approval_b['id']}/decision", json={"decision": "reject", "reason": "No thanks"}
        )
        assert rejected.status_code == 202
        assert rejected.json()["approval"]["status"] == "rejected"
        cancelled = wait_for(client, task_b, "cancelled")
        assert "Rejected by the user" in (cancelled["error"] or "")
        assert cancelled["result"] is None
        assert browser.calls == []  # nothing was opened
        assert len(stub.calls_for("sites")) == 0  # site selection never ran
        types = event_types(client, task_b)
        assert types[-1] == "task.cancelled"
        assert "task.completed" not in types and "report.generated" not in types


# --------------------------------------------------------------------------- queue / concurrency
def test_queue_respects_concurrency_limit(tmp_path: Path) -> None:
    with api_app(tmp_path, task_max_concurrent=1) as (client, stub, _browser, _app):
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        stub.block("extract")
        first = create(client, prompt="First task", auto_start=True)["id"]
        wait_until(lambda: len(stub.calls_for("extract")) == 1, what="first task in extraction")
        second = create(client, prompt="Second task", auto_start=True)["id"]
        wait_for(client, second, "queued")
        time.sleep(0.15)
        assert client.get(f"/api/tasks/{second}").json()["status"] == "queued"
        assert "task.started" not in event_types(client, second)
        assert len(stub.calls_for("intent")) == 1  # second task has not called the LLM yet

        stub.release("extract")
        assert wait_for(client, first, "completed")["result"]["verified_count"] == 1
        assert wait_for(client, second, "completed")["result"]["verified_count"] == 1
        first_events = client.get(f"/api/tasks/{first}/events").json()["events"]
        second_events = client.get(f"/api/tasks/{second}/events").json()["events"]
        first_done_at = next(e["created_at"] for e in first_events if e["type"] == "task.completed")
        second_start_at = next(e["created_at"] for e in second_events if e["type"] == "task.started")
        assert second_start_at >= first_done_at


def test_delete_active_task_is_conflict_but_paused_task_can_be_deleted(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, stub, _browser, app):
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        stub.block("extract")
        task_id = create(client, auto_start=True)["id"]
        wait_until(lambda: len(stub.calls_for("extract")) == 1, what="extract in flight")
        conflict = client.delete(f"/api/tasks/{task_id}")
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "task_active"
        client.post(f"/api/tasks/{task_id}/pause")
        stub.release("extract")
        wait_for(client, task_id, "paused")
        deleted = client.delete(f"/api/tasks/{task_id}")
        assert deleted.status_code == 200
        assert client.get(f"/api/tasks/{task_id}").status_code == 404
        assert repo.list_events(app.state.session_factory, task_id) == []
        # awaiting-approval tasks are also protected from deletion
        stub.set("risk", HIGH_RISK)
        waiting = create(client, prompt="Needs approval", auto_start=True)["id"]
        wait_for(client, waiting, "awaiting_approval")
        assert client.delete(f"/api/tasks/{waiting}").status_code == 409


# --------------------------------------------------------------------------- restart recovery
def test_tasks_interrupted_by_restart_become_paused_and_can_resume(tmp_path: Path) -> None:
    stub = NimStub()
    stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
    browser = FakeBrowser({PAGE_1: {"title": "Fixture One", "text": TEXT_1}})
    settings = make_settings(
        tmp_path, engine_autostart=False, nvidia_api_key=TEST_API_KEY, task_max_concurrent=2
    )
    run_migrations(settings)
    engine = build_engine(settings.sqlalchemy_url)
    factory = build_session_factory(engine)
    created, _ = repo.create_task(factory, prompt="Interrupted running task")
    repo.update_task(factory, created.id, status=repo.STATUS_RUNNING, current_phase="observation")
    queued, _ = repo.create_task(factory, prompt="Interrupted queued task")
    repo.update_task(factory, queued.id, status=repo.STATUS_QUEUED)
    done, _ = repo.create_task(factory, prompt="Already done task")
    repo.update_task(factory, done.id, status=repo.STATUS_COMPLETED)
    # simulate a worker/approval leftover from the previous process
    approval = repo.create_approval(factory, created.id, action_type="browse_research", description="x", risk_level="high")
    assert approval["status"] == "pending"
    engine.dispose()

    app = create_app(
        settings,
        nim_transport=httpx.MockTransport(stub.handle),
        browser_provider=browser,
    )
    with TestClient(app) as client:
        paused = client.get(f"/api/tasks/{created.id}").json()
        assert paused["status"] == "paused" and paused["error"] is None
        paused_events = [e for e in client.get(f"/api/tasks/{created.id}/events").json()["events"] if e["type"] == "task.paused"]
        assert paused_events[-1]["payload"] == {"reason": "interrupted_by_restart"}
        assert client.get(f"/api/tasks/{queued.id}").json()["status"] == "paused"
        assert client.get(f"/api/tasks/{done.id}").json()["status"] == "completed"

        # the running task had no checkpoint on disk (first run died early) -> resume restarts cleanly
        assert client.post(f"/api/tasks/{created.id}/resume").status_code == 202
        completed = wait_for(client, created.id, "completed")
        assert completed["result"]["verified_count"] == 1
        # pending approvals from the dead run remain visible and are not silently approved
        approvals = client.get(f"/api/tasks/{created.id}/approvals").json()["approvals"]
        assert approvals[0]["status"] == "pending"

        # the queued task resumes its paused state too
        assert client.post(f"/api/tasks/{queued.id}/resume").status_code == 202
        assert wait_for(client, queued.id, "completed")["result"]["verified_count"] == 1


def test_sse_replay_covers_more_than_one_page_of_persisted_events(tmp_path: Path) -> None:
    """Replay paginates past the 500-event page size instead of silently dropping events."""
    with api_app(tmp_path) as (client, _stub, _browser, app):
        task_id = create(client)["id"]
        factory = app.state.session_factory
        for index in range(650):
            repo.add_event(factory, task_id, "test.ping", payload={"index": index})
        repo.update_task(factory, task_id, status=repo.STATUS_CANCELLED)
        repo.add_event(factory, task_id, "task.cancelled", payload={"reason": "test"})
        stored = client.get(f"/api/tasks/{task_id}/events", params={"limit": 1000}).json()["events"]
        assert len(stored) == 1 + 650 + 1
        streamed = read_sse(client, f"/api/tasks/{task_id}/events/stream")
        assert [e["id"] for e in streamed] == [e["seq"] for e in stored]
        assert streamed[-1]["event"] == "task.cancelled"
        tail = read_sse(client, f"/api/tasks/{task_id}/events/stream?after_seq=600")
        assert [e["id"] for e in tail] == list(range(601, len(stored) + 1))


def test_decision_waits_for_worker_cleanup_instead_of_transient_conflict(tmp_path: Path) -> None:
    """A decision arriving while the worker is still finishing must not 409."""
    stub = NimStub()
    stub.set("risk", HIGH_RISK)
    stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
    browser = FakeBrowser({PAGE_1: {"title": "Fixture One", "text": TEXT_1}})
    app = create_app(
        make_settings(tmp_path, engine_autostart=False, nvidia_api_key=TEST_API_KEY),
        nim_transport=httpx.MockTransport(stub.handle),
        browser_provider=browser,
    )
    with TestClient(app) as client:
        runner = app.state.tasks
        original_after = runner._after_invoke

        async def slow_after(task_id: str, graph: Any, config: dict[str, Any]) -> None:
            # Persists the new status, then keeps the worker alive a little longer
            # (the real worker still has to close its browser session in `finally`).
            await original_after(task_id, graph, config)
            await asyncio.sleep(0.5)

        runner._after_invoke = slow_after  # type: ignore[method-assign]
        task_id = create(client, prompt="Needs approval", auto_start=True)["id"]
        waiting = wait_for(client, task_id, "awaiting_approval")
        # The worker is still finishing at this point.
        assert client.get(f"/api/tasks/{task_id}").json()["running"] is True
        approval_id = waiting["pending_approval"]["id"]
        decided = client.post(
            f"/api/approvals/{approval_id}/decision", json={"decision": "approve", "reason": "ok"}
        )
        assert decided.status_code == 202, decided.text
        assert wait_for(client, task_id, "completed")["result"]["verified_count"] == 1
        # Terminal status reached while the worker may still be finishing: retry waits instead of 409.
        retried = client.post(f"/api/tasks/{task_id}/retry")
        assert retried.status_code == 202, retried.text
        # A retry starts a fresh run, which asks for high-risk approval again.
        again = wait_for(client, task_id, "awaiting_approval")
        assert again["pending_approval"]["id"] != approval_id
        assert again["pending_approval"]["status"] == "pending"


def test_events_stream_for_awaiting_approval_stays_open_until_terminal(tmp_path: Path) -> None:
    """A client reconnecting while a task waits for approval gets history, then the rest."""
    with api_app(tmp_path) as (client, stub, _browser, _app):
        stub.set("risk", HIGH_RISK)
        stub.set("extract", findings(rec(FINDING_1, QUOTE_1)))
        task_id = create(client, prompt="Needs approval", auto_start=True)["id"]
        wait_for(client, task_id, "awaiting_approval")
        history = client.get(f"/api/tasks/{task_id}/events").json()["events"]
        last_seq = history[-1]["seq"]

        collected: list[dict[str, Any]] = []
        reader = threading.Thread(
            target=lambda: collected.extend(
                read_sse(client, f"/api/tasks/{task_id}/events/stream?after_seq={last_seq - 2}")
            ),
            daemon=True,
        )
        reader.start()
        time.sleep(0.2)  # stream is connected and waiting; task is not terminal yet
        assert reader.is_alive()
        approval_id = client.get(f"/api/tasks/{task_id}").json()["pending_approval"]["id"]
        client.post(f"/api/approvals/{approval_id}/decision", json={"decision": "approve"})
        reader.join(timeout=10.0)
        assert not reader.is_alive()
        events = [e["event"] for e in collected]
        assert events[-1] == "task.completed"
        assert "approval.decided" in events and "task.awaiting_approval" in events
        assert [e["id"] for e in collected] == list(range(last_seq - 1, last_seq - 1 + len(collected)))
