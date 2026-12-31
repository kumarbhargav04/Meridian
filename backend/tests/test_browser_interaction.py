"""Phase 4 tests: action schemas, policy gate, challenge detection and interaction API flows.

Uses the real FastAPI app + SQLite + migrations with the in-memory `FakeBrowser`; real
Chromium coverage lives in `test_interaction_integration.py`.
"""

from __future__ import annotations

import asyncio
import base64
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from meridian.actions.policy import (
    RISK_CONSEQUENTIAL,
    RISK_LOW,
    PolicyDenied,
    TaskPolicyConfig,
    assess_target_risk,
    classify_risk,
    evaluate_policy,
    policy_config_from_task,
)
from meridian.actions.schema import InteractionConfig, parse_action
from meridian.browser.challenge import detect_challenge
from meridian.db.models import BrowserActionRecord
from meridian.main import create_app
from meridian.tasks import repository as repo
from tests.conftest import make_settings
from tests.fakes import TEST_API_KEY, FakeBrowser, FakeEngineError, NimStub

HOME = "https://fixture.example/home"
RESULTS = "https://fixture.example/results"
CAPTCHA = "https://fixture.example/captcha"
PROTECTED = "https://fixture.example/protected"
SENSITIVE = "https://fixture.example/sensitive"
REDIRECT = "https://fixture.example/redirect"


def _pages() -> dict[str, Any]:
    return {
        HOME: {
            "title": "Interaction Home",
            "text": "Home page with a search form and links.",
            "html": "<html><body><form id='search'><input id='q'></form></body></html>",
        },
        RESULTS: {"title": "Search Results", "text": "You searched for: fixture"},
        PROTECTED: {"title": "Protected Content", "text": "Accessible after manual verification."},
        CAPTCHA: {
            "title": "Just a moment...",
            "text": "Verify you are human to continue",
            "html": "<div class='cf-turnstile' data-sitekey='x'></div>",
            "challenge_dom": True,
        },
        SENSITIVE: {"title": "Sensitive Page", "text": "Account settings page"},
        REDIRECT: {
            "title": "Redirected",
            "text": "Landed elsewhere",
            "final_url": "https://evil.example/landing",
        },
    }


@contextmanager
def api_app(
    tmp_path: Path, *, browser: FakeBrowser | None = None, **overrides: Any
) -> Iterator[tuple[TestClient, FakeBrowser, Any]]:
    browser = browser or FakeBrowser(_pages())
    values: dict[str, Any] = {
        "engine_autostart": False,
        "nvidia_api_key": TEST_API_KEY,
        "task_max_concurrent": 2,
    }
    values.update(overrides)
    settings = make_settings(tmp_path, **values)
    stub = NimStub()
    app = create_app(
        settings,
        nim_transport=httpx.MockTransport(stub.handle),
        browser_provider=browser,
    )
    with TestClient(app) as client:
        yield client, browser, app


def create_task(client: TestClient, **extra: Any) -> dict[str, Any]:
    response = client.post("/api/tasks", json={"prompt": "Inspect the fixture site", **extra})
    assert response.status_code == 201, response.text
    return response.json()


def navigate(
    client: TestClient, task_id: str, url: str, *, visible: bool = False, read_only: bool = False
) -> Any:
    return client.post(
        f"/api/tasks/{task_id}/browser/navigate",
        json={"url": url, "visible": visible, "read_only": read_only},
    )


def action(client: TestClient, task_id: str, payload: dict[str, Any]) -> Any:
    return client.post(f"/api/tasks/{task_id}/browser/actions", json=payload)


def events(client: TestClient, task_id: str) -> list[dict[str, Any]]:
    return client.get(f"/api/tasks/{task_id}/events").json()["events"]


def event_types(client: TestClient, task_id: str) -> list[str]:
    return [e["type"] for e in events(client, task_id)]


def wait_until(predicate: Any, *, timeout: float = 5.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


# --------------------------------------------------------------------------- schemas
def test_action_schema_accepts_all_supported_actions() -> None:
    samples = [
        {"action": "click", "selector": "#go"},
        {"action": "type", "selector": "#q", "text": "hello", "clear": True},
        {"action": "scroll", "direction": "bottom"},
        {"action": "wait_for", "selector": "#x", "state": "visible", "timeout_ms": 500},
        {"action": "select", "selector": "#s", "value": "a"},
        {"action": "select", "selector": "#s", "label": "Alpha"},
        {"action": "select", "selector": "#s", "index": 1},
        {"action": "press_key", "key": "Enter", "selector": "#q"},
        {"action": "fill_form", "fields": [{"selector": "#q", "text": "abc"}]},
        {"action": "submit_form", "selector": "#search", "fields": [{"selector": "#q", "text": "x"}]},
        {"action": "paginate"},
        {"action": "paginate", "selector": "a.next"},
    ]
    for sample in samples:
        parsed = parse_action(sample)
        assert parsed.action == sample["action"]


@pytest.mark.parametrize(
    "bad",
    [
        {"action": "click", "selector": "#go", "extra": 1},
        {"action": "click", "selector": "   "},
        {"action": "click", "selector": "#go\n"},
        {"action": "click", "selector": "x" * 401},
        {"action": "click", "selector": "javascript:alert(1)"},
        {"action": "type", "selector": "#q", "text": "x" * 10_001},
        {"action": "scroll", "amount": 0},
        {"action": "scroll", "amount": 99_999},
        {"action": "wait_for", "selector": "#x", "timeout_ms": 10},
        {"action": "wait_for", "selector": "#x", "timeout_ms": 60_000},
        {"action": "select", "selector": "#s"},
        {"action": "select", "selector": "#s", "value": "a", "index": 0},
        {"action": "press_key", "key": "F13"},
        {"action": "press_key", "key": "Enter\n"},
        {"action": "fill_form", "fields": []},
        {"action": "fill_form", "fields": [{"selector": "#q", "text": "x", "nope": 1}]},
        {"action": "navigate", "url": "https://example.com"},
        {"action": "eval", "script": "1+1"},
        "not-an-object",
    ],
)
def test_action_schema_rejects_invalid_payloads(bad: Any) -> None:
    with pytest.raises((ValidationError, ValueError)):
        parse_action(bad)


def test_interaction_config_validates_hosts_and_actions() -> None:
    cfg = InteractionConfig(allowed_actions=["click", "scroll"], allowed_hosts=["Example.COM."])
    assert cfg.allowed_hosts == ["example.com"]
    with pytest.raises(ValidationError):
        InteractionConfig(allowed_hosts=["https://example.com/path"])
    with pytest.raises(ValidationError):
        InteractionConfig(allowed_actions=["eval"])  # type: ignore[list-item]
    assert policy_config_from_task({"allowed_actions": ["click"], "allowed_hosts": ["a.test"]}).allowed_actions == frozenset({"click"})


# --------------------------------------------------------------------------- policy
def test_risk_classification() -> None:
    assert classify_risk(parse_action({"action": "click", "selector": "#next"}))[0] == RISK_LOW
    assert classify_risk(parse_action({"action": "click", "selector": "#send-button"}))[0] == RISK_CONSEQUENTIAL
    assert classify_risk(parse_action({"action": "click", "selector": "button[type=submit]"}))[0] == RISK_CONSEQUENTIAL
    assert classify_risk(parse_action({"action": "click", "selector": "#delete-account"}))[0] == RISK_CONSEQUENTIAL
    assert classify_risk(parse_action({"action": "submit_form", "selector": "#search"}))[0] == RISK_CONSEQUENTIAL
    assert classify_risk(parse_action({"action": "press_key", "key": "Enter", "selector": "#q"}))[0] == RISK_CONSEQUENTIAL
    # Enter/Space can submit a focused form or activate a focused control even without a selector.
    assert classify_risk(parse_action({"action": "press_key", "key": "Enter"}))[0] == RISK_CONSEQUENTIAL
    assert classify_risk(parse_action({"action": "press_key", "key": "Space"}))[0] == RISK_CONSEQUENTIAL
    assert classify_risk(parse_action({"action": "press_key", "key": "Tab"}))[0] == RISK_LOW
    assert classify_risk(parse_action({"action": "type", "selector": "#q", "text": "x"}))[0] == RISK_LOW
    assert classify_risk(parse_action({"action": "fill_form", "fields": [{"selector": "#q", "text": "x"}]}))[0] == RISK_LOW
    assert classify_risk(parse_action({"action": "scroll"}))[0] == RISK_LOW
    assert classify_risk(parse_action({"action": "wait_for", "selector": "#x"}))[0] == RISK_LOW
    assert classify_risk(parse_action({"action": "paginate"}))[0] == RISK_LOW
    assert classify_risk(parse_action({"action": "paginate", "selector": "#delete"}))[0] == RISK_CONSEQUENTIAL


def test_target_risk_assessment_escalates_opaque_selectors() -> None:
    submit = {
        "ok": True,
        "tag": "button",
        "type": "submit",
        "text": "Go",
        "attrs": {"id": "btn-1"},
        "inside_form": True,
        "form_action": "/search",
        "is_submit": True,
    }
    risk, reason = assess_target_risk("click", submit)
    assert risk == RISK_CONSEQUENTIAL and "submit" in reason
    reset = {"ok": True, "tag": "input", "type": "reset", "text": "", "attrs": {}}
    assert assess_target_risk("click", reset)[0] == RISK_CONSEQUENTIAL
    text = {"ok": True, "tag": "button", "type": "button", "text": "Delete record", "attrs": {}}
    assert assess_target_risk("click", text)[0] == RISK_CONSEQUENTIAL
    form_action = {
        "ok": True,
        "tag": "button",
        "type": "button",
        "text": "Go",
        "attrs": {},
        "form_action": "/logout",
    }
    assert assess_target_risk("click", form_action)[0] == RISK_CONSEQUENTIAL
    js_link = {"ok": True, "tag": "a", "type": "", "text": "Open", "attrs": {"href": "javascript:void(0)"}}
    assert assess_target_risk("click", js_link)[0] == RISK_CONSEQUENTIAL
    ordinary = {"ok": True, "tag": "button", "type": "button", "text": "Refresh", "attrs": {"id": "btn-1"}}
    assert assess_target_risk("click", ordinary)[0] == RISK_LOW
    assert assess_target_risk("click", {"ok": False, "error": "element_not_found"})[0] == RISK_LOW
    assert assess_target_risk("click", {"ok": False, "error": "inspection_failed"})[0] == RISK_CONSEQUENTIAL
    assert assess_target_risk("click", None)[0] == RISK_CONSEQUENTIAL


def test_mask_action_request_masks_select_label() -> None:
    masked = repo.mask_action_request({"action": "select", "selector": "#s", "label": "Secret label"})
    assert masked["label"] == "***" and "Secret label" not in str(masked)
    # Re-masking is idempotent and preserves the original text length.
    once = repo.mask_action_request({"action": "type", "selector": "#q", "text": "hello"})
    twice = repo.mask_action_request(once)
    assert twice["text"] == "***" and twice["text_chars"] == 5


def test_policy_gate_allow_lists_and_hosts() -> None:
    click = parse_action({"action": "click", "selector": "#go"})
    decision = evaluate_policy(click, current_url=HOME)
    assert decision.risk_class == RISK_LOW and not decision.requires_approval
    assert decision.engine_action == {"action": "click", "selector": "#go"}

    restricted = TaskPolicyConfig(allowed_actions=frozenset({"scroll"}))
    with pytest.raises(PolicyDenied) as exc:
        evaluate_policy(click, current_url=HOME, config=restricted)
    assert exc.value.code == "action_not_allowed" and exc.value.status_code == 403

    hosts = TaskPolicyConfig(allowed_hosts=("fixture.example",))
    assert evaluate_policy(click, current_url=HOME, config=hosts).action_name == "click"
    with pytest.raises(PolicyDenied) as exc2:
        evaluate_policy(click, current_url="https://other.example/x", config=hosts)
    assert exc2.value.code == "url_not_allowed"
    with pytest.raises(PolicyDenied):
        evaluate_policy(click, current_url=None, config=hosts)


# --------------------------------------------------------------------------- challenge detection
def test_challenge_detection_signals() -> None:
    assert not detect_challenge(url=HOME, title="Interaction Home", text="Hello", html="<p>ok</p>").detected
    cf = detect_challenge(
        url="https://x.test/?__cf_chl_tk=1",
        title="Just a moment...",
        text="Checking your browser before accessing",
        html="<div id='cf-chl'></div>",
    )
    assert cf.detected and cf.kind == "cloudflare_challenge" and cf.signals
    cap = detect_challenge(title="Security check", text="Please complete the CAPTCHA", html="<div class='g-recaptcha'></div>")
    assert cap.detected and cap.kind == "captcha_challenge"
    dom = detect_challenge(challenge_dom=True)
    assert dom.detected and dom.kind == "captcha_challenge"
    # A URL token alone is not enough: after manual verification the same URL may serve
    # accessible content.
    assert not detect_challenge(url="https://x.test/captcha", title="Protected Content", text="Welcome").detected
    with_url = detect_challenge(url="https://x.test/captcha", title="Security check")
    assert with_url.detected and any(s.startswith("url:") for s in with_url.signals)


# --------------------------------------------------------------------------- API flow
def test_navigate_live_and_low_risk_actions(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task = create_task(client)
        task_id = task["id"]
        nav = navigate(client, task_id, HOME)
        assert nav.status_code == 200, nav.text
        body = nav.json()
        assert body["url"] == HOME and body["title"] == "Interaction Home"
        assert body["visible"] is False and body["headless"] is True
        assert body["challenge"] is None
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "running"

        live = client.get(f"/api/tasks/{task_id}/browser/live")
        assert live.status_code == 200
        live_body = live.json()
        assert live_body["active"] is True and live_body["url"] == HOME
        assert base64.b64decode(live_body["screenshot"]["base64"]).startswith(b"\x89PNG")
        assert browser.screenshot_calls

        # click (low risk) executes immediately
        res = action(client, task_id, {"action": "click", "selector": "#next"})
        assert res.status_code == 200, res.text
        result = res.json()
        assert result["status"] == "completed"
        assert result["action"]["risk_class"] == "low"
        assert result["action"]["status"] == "executed"
        assert browser.action_calls[-1]["action"] == {"action": "click", "selector": "#next"}

        # type hides the typed value from the API record and events
        res = action(client, task_id, {"action": "type", "selector": "#q", "text": "secret query"})
        assert res.status_code == 200, res.text
        stored = res.json()["action"]
        assert stored["request"]["text"] == "***"
        assert stored["request"]["text_chars"] == len("secret query")
        # The stored SQLite row is scrubbed after execution (no plaintext typed value at rest).
        with _app.state.session_factory() as session:
            row = session.get(BrowserActionRecord, stored["id"])
            assert row is not None
            assert row.request_json["text"] == "***"
            assert "secret query" not in str(row.request_json)
        all_events = events(client, task_id)
        serialized = str(all_events)
        assert "secret query" not in serialized
        types = [e["type"] for e in all_events]
        assert types.count("action.started") >= 2
        assert types.count("action.completed") >= 2
        assert "browser.navigated" in types and "browser.session_started" in types

        listed = client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"]
        assert len(listed) == 2 and all(a["status"] == "executed" for a in listed)

        # navigation to an unknown page is reported as a real failure
        bad_nav = navigate(client, task_id, "https://fixture.example/missing")
        assert bad_nav.status_code == 502
        assert bad_nav.json()["error"]["code"] == "navigation_failed"
        assert "browser.navigation_failed" in event_types(client, task_id)

        # invalid action never reaches the engine
        calls_before = len(browser.action_calls)
        invalid = action(client, task_id, {"action": "click"})
        assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "invalid_action"
        assert len(browser.action_calls) == calls_before

        # element failure from the engine is surfaced
        browser.on_action = lambda _page, _act: {"error": (404, "element_not_found", "no element matches selector")}
        missing = action(client, task_id, {"action": "click", "selector": "#nope"})
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "element_not_found"
        assert "action.failed" in event_types(client, task_id)
        browser.on_action = None


def test_policy_denial_blocks_before_engine_call(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task = create_task(
            client,
            interaction={"allowed_actions": ["scroll"], "allowed_hosts": ["fixture.example"]},
        )
        task_id = task["id"]
        assert navigate(client, task_id, HOME).status_code == 200
        denied = action(client, task_id, {"action": "click", "selector": "#next"})
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "action_not_allowed"
        assert browser.action_calls == []
        assert "action.denied" in event_types(client, task_id)

        # allowed action works
        ok = action(client, task_id, {"action": "scroll", "direction": "down", "amount": 300})
        assert ok.status_code == 200, ok.text
        assert len(browser.action_calls) == 1

        # host restriction is enforced on navigation itself (before any engine session/page)
        sessions_before = set(browser.sessions)
        other = create_task(client, interaction={"allowed_hosts": ["only.example"]})
        blocked_nav = navigate(client, other["id"], HOME)
        assert blocked_nav.status_code == 403
        assert blocked_nav.json()["error"]["code"] == "url_not_allowed"
        assert set(browser.sessions) == sessions_before
        blocked = action(client, other["id"], {"action": "scroll"})
        assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "no_browser_page"
        assert len(browser.action_calls) == 1

        # A redirect that leaves the allowed hosts list is rejected and the session is closed.
        redirected = navigate(client, task_id, REDIRECT)
        assert redirected.status_code == 403
        assert redirected.json()["error"]["code"] == "url_not_allowed"
        assert "browser.navigation_failed" in event_types(client, task_id)
        # The original allowed session was closed by the redirect rejection.
        assert browser.sessions == {}


def test_consequential_action_requires_approval_and_rejection_prevents_execution(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, HOME).status_code == 200

        pending = action(client, task_id, {"action": "click", "selector": "#send-button"})
        assert pending.status_code == 202, pending.text
        pending_body = pending.json()
        assert pending_body["status"] == "awaiting_approval"
        assert pending_body["action"]["risk_class"] == "consequential"
        assert pending_body["approval"]["status"] == "pending"
        assert browser.action_calls == []  # blocked until approved
        assert "action.awaiting_approval" in event_types(client, task_id)

        detail = client.get(f"/api/tasks/{task_id}").json()
        assert detail["pending_approval"]["id"] == pending_body["approval"]["id"]

        # Reject: no engine call, action rejected
        rejected = client.post(
            f"/api/approvals/{pending_body['approval']['id']}/decision",
            json={"decision": "reject", "reason": "not allowed"},
        )
        assert rejected.status_code == 202, rejected.text
        assert rejected.json()["approval"]["status"] == "rejected"
        assert browser.action_calls == []
        actions = client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"]
        assert actions[0]["status"] == "rejected" and "not allowed" in actions[0]["error"]
        assert "action.rejected" in event_types(client, task_id)
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "running"

        # Deciding the same approval again is rejected
        again = client.post(
            f"/api/approvals/{pending_body['approval']['id']}/decision", json={"decision": "approve"}
        )
        assert again.status_code == 409

        # Approve a new request: engine call runs and completes
        second = action(client, task_id, {"action": "submit_form", "selector": "#search"}).json()
        assert second["status"] == "awaiting_approval"
        approved = client.post(
            f"/api/approvals/{second['approval']['id']}/decision",
            json={"decision": "approve", "reason": "ok to submit"},
        )
        assert approved.status_code == 202, approved.text
        assert approved.json()["approval"]["status"] == "approved"
        wait_until(lambda: len(browser.action_calls) == 1, what="approved action to run")
        assert browser.action_calls[0]["action"]["action"] == "submit_form"
        wait_until(
            lambda: client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"][-1]["status"]
            == "executed",
            what="approved action to complete",
        )
        types = event_types(client, task_id)
        assert "action.approved" in types and "action.started" in types and "action.completed" in types


def test_approved_action_can_navigate_and_is_visible_in_live_view(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, HOME).status_code == 200
        browser.on_action = lambda _page, _act: {"navigate_to": RESULTS, "detail": {"ok": True}}
        pending = action(client, task_id, {"action": "submit_form", "selector": "#search"}).json()
        client.post(f"/api/approvals/{pending['approval']['id']}/decision", json={"decision": "approve"})
        wait_until(
            lambda: client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"][-1]["status"]
            == "executed",
            what="approved action to complete",
        )
        live = client.get(f"/api/tasks/{task_id}/browser/live").json()
        assert live["url"] == RESULTS and live["title"] == "Search Results"


def test_challenge_pauses_and_visible_browser_recheck_resumes(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        nav = navigate(client, task_id, CAPTCHA)
        assert nav.status_code == 200, nav.text
        body = nav.json()
        assert body["challenge"] is not None and body["challenge"]["status"] == "awaiting_user"
        assert body["challenge"]["kind"] == "cloudflare_challenge"
        task = client.get(f"/api/tasks/{task_id}").json()
        assert task["status"] == "needs_intervention"
        assert task["open_challenge"]["id"] == body["challenge"]["id"]
        detected = [e for e in events(client, task_id) if e["type"] == "challenge.detected"]
        assert detected and detected[-1]["payload"]["visible_browser_required"] is True
        assert "title:just a moment" in detected[-1]["payload"]["signals"]

        # Actions are blocked while the challenge is pending.
        blocked = action(client, task_id, {"action": "scroll"})
        assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "challenge_pending"
        assert browser.action_calls == []
        # A headless navigation is also blocked; even a visible navigation may not wander off
        # to another URL while a challenge is open (only the challenged URL is opened for
        # manual intervention via the dedicated endpoint).
        headless_again = navigate(client, task_id, CAPTCHA)
        assert headless_again.status_code == 409
        assert headless_again.json()["error"]["code"] == "challenge_pending"
        stray = navigate(client, task_id, HOME, visible=True)
        assert stray.status_code == 409
        assert stray.json()["error"]["code"] == "challenge_pending"

        visible = client.post(f"/api/tasks/{task_id}/challenge/visible")
        assert visible.status_code == 200, visible.text
        visible_body = visible.json()
        assert visible_body["visible"] is True and visible_body["headless"] is False
        assert browser.sessions[visible_body["session_id"]]["headless"] is False
        assert "challenge.intervention_ready" in event_types(client, task_id)
        live = client.get(f"/api/tasks/{task_id}/browser/live").json()
        assert live["visible"] is True and live["headless"] is False
        assert live["challenge"]["id"] == body["challenge"]["id"]
        stray_after = navigate(client, task_id, HOME, visible=True)
        assert stray_after.status_code == 409
        assert stray_after.json()["error"]["code"] == "challenge_pending"

        # Re-check is pinned to the challenged session/page context.
        interaction = _app.state.tasks.interaction
        state = interaction._states[task_id]
        original_page = state.page_id
        state.page_id = "page-other"
        mismatch = client.post(f"/api/tasks/{task_id}/challenge/recheck")
        assert mismatch.status_code == 409
        assert mismatch.json()["error"]["code"] == "challenge_context_changed"
        state.page_id = original_page

        # Re-check while the challenge is still present keeps the task paused.
        still = client.post(f"/api/tasks/{task_id}/challenge/recheck")
        assert still.status_code == 200, still.text
        assert still.json()["resolved"] is False
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "needs_intervention"
        assert "challenge.recheck_failed" in event_types(client, task_id)

        # The site becomes accessible (manual verification completed outside Meridian) -> resume.
        browser.pages[CAPTCHA].clear()
        browser.pages[CAPTCHA].update(_pages()[PROTECTED])
        resolved = client.post(f"/api/tasks/{task_id}/challenge/recheck")
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["resolved"] is True
        assert resolved.json()["task"]["status"] == "running"
        challenges = client.get(f"/api/tasks/{task_id}/browser/challenges").json()["challenges"]
        assert challenges[-1]["status"] == "resolved"
        types = event_types(client, task_id)
        assert "challenge.resolved" in types and "task.resumed" in types
        # automation is usable again
        ok = action(client, task_id, {"action": "scroll"})
        assert ok.status_code == 200, ok.text

        # cancelling cleans up the browser session
        session_id = visible_body["session_id"]
        cancelled = client.post(f"/api/tasks/{task_id}/cancel")
        assert cancelled.status_code == 202
        assert session_id not in browser.sessions


def test_challenge_can_be_reported_source_unavailable(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, CAPTCHA).status_code == 200
        result = client.post(
            f"/api/tasks/{task_id}/challenge/unavailable", json={"reason": "user could not verify"}
        )
        assert result.status_code == 200, result.text
        task = result.json()["task"]
        assert task["status"] == "failed"
        assert "source_unavailable" in task["error"]
        challenges = client.get(f"/api/tasks/{task_id}/browser/challenges").json()["challenges"]
        assert challenges[-1]["status"] == "unavailable"
        types = event_types(client, task_id)
        assert "challenge.unavailable" in types and "task.failed" in types
        # no browser session remains open
        assert browser.sessions == {}
        # terminal tasks reject further browser actions
        after = navigate(client, task_id, HOME)
        assert after.status_code == 409


def test_cancel_mid_action_cancels_action_and_closes_session(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, HOME).status_code == 200
        release = threading.Event()

        async def slow_action(_page: dict[str, Any], _action: dict[str, Any]) -> dict[str, Any]:
            for _ in range(300):
                if release.is_set():
                    break
                await asyncio.sleep(0.02)
            return {"detail": {"ok": True}}

        browser.on_action = slow_action
        outcome: dict[str, Any] = {}

        def run() -> None:
            response = action(client, task_id, {"action": "wait_for", "selector": "#slow", "timeout_ms": 5000})
            outcome["status"] = response.status_code
            outcome["body"] = response.json()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        wait_until(lambda: len(browser.action_calls) == 1, what="slow action to start")
        cancelled = client.post(f"/api/tasks/{task_id}/cancel")
        assert cancelled.status_code == 202
        thread.join(timeout=8.0)
        assert not thread.is_alive(), "in-flight action request did not return after cancel"
        release.set()
        assert outcome["status"] == 409
        assert outcome["body"]["error"]["code"] == "action_cancelled"
        stored = client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"]
        assert stored[-1]["status"] == "cancelled"
        assert "action.cancelled" in event_types(client, task_id)
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "cancelled"
        assert browser.sessions == {}


def test_pending_browser_approval_is_cancelled_with_task(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, HOME).status_code == 200
        pending = action(client, task_id, {"action": "click", "selector": "#send-button"}).json()
        assert pending["status"] == "awaiting_approval"
        cancelled = client.post(f"/api/tasks/{task_id}/cancel")
        assert cancelled.status_code == 202
        assert browser.action_calls == []
        approvals = client.get(f"/api/tasks/{task_id}/approvals").json()["approvals"]
        assert approvals[-1]["status"] == "cancelled"
        stored = client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"]
        assert stored[-1]["status"] == "cancelled"
        # deciding a cancelled approval is rejected and never executes
        decide = client.post(
            f"/api/approvals/{pending['approval']['id']}/decision", json={"decision": "approve"}
        )
        assert decide.status_code == 409
        assert browser.action_calls == []


def test_task_busy_with_research_worker_rejects_interaction(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        app = _app
        # Simulate an active research worker for the task.
        task = create_task(client)
        task_id = task["id"]

        class _DummyWorker:
            def done(self) -> bool:
                return False

        app.state.tasks._workers[task_id] = _DummyWorker()  # type: ignore[assignment]
        try:
            response = navigate(client, task_id, HOME)
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "task_busy"
        finally:
            app.state.tasks._workers.pop(task_id, None)
            assert browser.sessions == {}


def test_interaction_endpoints_404_for_unknown_task(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, _browser, _app):
        assert client.get("/api/tasks/nope/browser/live").status_code == 404
        assert client.get("/api/tasks/nope/browser/actions").status_code == 404
        assert client.get("/api/tasks/nope/browser/challenges").status_code == 404
        assert client.post("/api/tasks/nope/challenge/recheck").status_code == 404
        assert navigate(client, "nope", HOME).status_code == 404


def test_press_key_enter_or_space_requires_approval_without_selector(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, HOME).status_code == 200
        typed = action(client, task_id, {"action": "type", "selector": "#q", "text": "draft"})
        assert typed.status_code == 200, typed.text
        assert len(browser.action_calls) == 1
        for key in ("Enter", "Space"):
            pending = action(client, task_id, {"action": "press_key", "key": key})
            assert pending.status_code == 202, pending.text
            body = pending.json()
            assert body["status"] == "awaiting_approval"
            assert body["action"]["risk_class"] == "consequential"
            assert len(browser.action_calls) == 1  # never reaches the engine before approval
            rejected = client.post(
                f"/api/approvals/{body['approval']['id']}/decision",
                json={"decision": "reject", "reason": "no submission"},
            )
            assert rejected.status_code == 202
            assert len(browser.action_calls) == 1


def test_opaque_click_selector_is_inspected_before_execution(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        browser.pages[HOME]["targets"] = {
            "#btn-1": {
                "ok": True,
                "tag": "button",
                "type": "submit",
                "text": "Delete record",
                "attrs": {"id": "btn-1"},
                "inside_form": True,
                "form_action": "/delete",
                "is_submit": True,
            }
        }
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, HOME).status_code == 200
        pending = action(client, task_id, {"action": "click", "selector": "#btn-1"})
        assert pending.status_code == 202, pending.text
        assert pending.json()["action"]["risk_class"] == "consequential"
        assert browser.action_calls == []
        rejected = client.post(
            f"/api/approvals/{pending.json()['approval']['id']}/decision",
            json={"decision": "reject", "reason": "looks destructive"},
        )
        assert rejected.status_code == 202
        assert browser.action_calls == []

        # The same opaque selector on an ordinary button executes immediately as low risk.
        browser.pages[HOME]["targets"] = {
            "#btn-1": {
                "ok": True,
                "tag": "button",
                "type": "button",
                "text": "Refresh",
                "attrs": {"id": "btn-1"},
                "inside_form": False,
                "form_action": "",
                "is_submit": False,
            }
        }
        ok = action(client, task_id, {"action": "click", "selector": "#btn-1"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["action"]["risk_class"] == "low"
        assert len(browser.action_calls) == 1


def test_pending_approval_blocks_navigation_and_binds_page_context(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, app):
        task_id = create_task(client)["id"]
        assert navigate(client, task_id, HOME).status_code == 200
        pending = action(client, task_id, {"action": "click", "selector": "#send-button"})
        assert pending.status_code == 202, pending.text
        pending_body = pending.json()
        blocked_nav = navigate(client, task_id, HOME)
        assert blocked_nav.status_code == 409
        assert blocked_nav.json()["error"]["code"] == "approval_pending"

        # Simulate the page/session changing while the approval is pending: the approved action
        # must fail closed instead of running against a different page.
        state = app.state.tasks.interaction._states[task_id]
        state.url = "https://fixture.example/other"
        approved = client.post(
            f"/api/approvals/{pending_body['approval']['id']}/decision",
            json={"decision": "approve", "reason": "go"},
        )
        assert approved.status_code == 202, approved.text
        wait_until(
            lambda: client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"][-1][
                "status"
            ]
            == "failed",
            what="approved action to fail closed after page change",
        )
        assert browser.action_calls == []
        failed = client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"][-1]
        assert "no longer active" in failed["error"]

        # A record marked approved without an approved approvals row must not execute.
        second = action(client, task_id, {"action": "click", "selector": "#send-button"})
        assert second.status_code == 202, second.text
        second_body = second.json()
        rejected = client.post(
            f"/api/approvals/{second_body['approval']['id']}/decision",
            json={"decision": "reject", "reason": "no"},
        )
        assert rejected.status_code == 202
        action_id = second_body["action"]["id"]
        repo.update_browser_action(app.state.session_factory, action_id, status="approved")
        portal = getattr(client, "portal", None)
        assert portal is not None
        portal.call(app.state.tasks.interaction.start_approved_action, task_id, action_id)
        wait_until(
            lambda: client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"][-1][
                "status"
            ]
            == "failed",
            what="unapproved record to fail closed",
        )
        assert browser.action_calls == []
        assert (
            "approval" in client.get(f"/api/tasks/{task_id}/browser/actions").json()["actions"][-1]["error"]
        )


def test_navigation_failure_is_emitted_and_session_kept_for_retry(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        browser.pages[HOME] = FakeEngineError(502, "navigation_failed", "net::ERR_CONNECTION_REFUSED")
        failed = navigate(client, task_id, HOME)
        assert failed.status_code == 502
        assert failed.json()["error"]["code"] == "navigation_failed"
        failed_events = [e for e in events(client, task_id) if e["type"] == "browser.navigation_failed"]
        assert failed_events and failed_events[-1]["payload"]["url"] == HOME
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "created"
        # fixing the site lets the same session retry successfully
        browser.pages[HOME] = _pages()[HOME]
        ok = navigate(client, task_id, HOME)
        assert ok.status_code == 200
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "running"


def test_read_only_navigation_blocks_non_essential_assets_and_reconfigures(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        first = navigate(client, task_id, HOME, read_only=True)
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["read_only"] is True
        first_sid = body["session_id"]
        assert browser.sessions[first_sid]["block_non_essential_assets"] is True
        live = client.get(f"/api/tasks/{task_id}/browser/live").json()
        assert live["read_only"] is True
        started = [e for e in events(client, task_id) if e["type"] == "browser.session_started"]
        assert started[-1]["payload"]["read_only"] is True
        assert started[-1]["payload"]["block_non_essential_assets"] is True
        navigated = [e for e in events(client, task_id) if e["type"] == "browser.navigated"]
        assert navigated[-1]["payload"]["read_only"] is True

        # Switching out of read-only mode reconfigures the session (old session closed).
        second = navigate(client, task_id, RESULTS, read_only=False)
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["read_only"] is False
        assert second_body["session_id"] != first_sid
        assert first_sid not in browser.sessions
        assert browser.sessions[second_body["session_id"]]["block_non_essential_assets"] is False
        closed = [e for e in events(client, task_id) if e["type"] == "browser.session_closed"]
        assert closed[-1]["payload"]["reason"] == "session_reconfigured"
        assert client.get(f"/api/tasks/{task_id}/browser/live").json()["read_only"] is False


def test_extract_endpoint_returns_lean_markdown_and_structured_metadata(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        missing = client.post(f"/api/tasks/{task_id}/browser/extract", json={})
        assert missing.status_code == 409
        assert missing.json()["error"]["code"] == "no_active_page"
        assert navigate(client, task_id, HOME).status_code == 200
        live = client.get(f"/api/tasks/{task_id}/browser/live").json()

        response = client.post(
            f"/api/tasks/{task_id}/browser/extract", json={"selector": "body", "max_chars": 40}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["page_id"] == live["page_id"]
        assert body["markdown"].startswith("# Interaction Home")
        assert len(body["markdown"]) <= 40
        assert body["length"] == len(body["markdown"])
        assert body["truncated"] is True
        assert body["structured"]["title"] == "Interaction Home"
        assert body["structured"]["word_count"] > 0
        assert ("extract", {"selector": "body", "max_chars": 40}) in browser.calls
        extracted = [e for e in events(client, task_id) if e["type"] == "browser.extracted"]
        assert extracted and extracted[-1]["payload"]["selector"] == "body"
        assert extracted[-1]["payload"]["length"] == body["length"]
        assert extracted[-1]["payload"]["truncated"] is True
        assert extracted[-1]["payload"]["word_count"] == body["structured"]["word_count"]

        assert (
            client.post(f"/api/tasks/{task_id}/browser/extract", json={"max_chars": 0}).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/tasks/{task_id}/browser/extract", json={"selector": "x" * 401}
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/tasks/{task_id}/browser/extract", json={"unexpected": True}
            ).status_code
            == 422
        )
        assert (
            client.post("/api/tasks/task-missing/browser/extract", json={}).status_code == 404
        )

        # Engine-side selector validation failure (e.g. invalid CSS syntax) maps to an
        # honest 422 rather than a 500.
        original_extract = browser.extract

        async def rejecting_extract(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise FakeEngineError(400, "invalid_configuration", "invalid CSS selector")

        browser.extract = rejecting_extract
        invalid = client.post(f"/api/tasks/{task_id}/browser/extract", json={"selector": "["})
        assert invalid.status_code == 422, invalid.text
        assert invalid.json()["error"]["code"] == "invalid_selector"
        browser.extract = original_extract

        # Evicted page: honest 409 and the stale page reference is cleared.
        browser.open_pages.clear()
        expired = client.post(f"/api/tasks/{task_id}/browser/extract", json={})
        assert expired.status_code == 409
        assert expired.json()["error"]["code"] == "page_expired"
        assert client.get(f"/api/tasks/{task_id}/browser/live").json()["active"] is False

        # Evicted session: honest 409 and the dead session state is closed.
        assert navigate(client, task_id, HOME).status_code == 200
        sid = client.get(f"/api/tasks/{task_id}/browser/live").json()["session_id"]
        browser.sessions.pop(sid)
        browser.open_pages.clear()
        gone = client.post(f"/api/tasks/{task_id}/browser/extract", json={})
        assert gone.status_code == 409
        assert gone.json()["error"]["code"] == "session_expired"
        assert client.get(f"/api/tasks/{task_id}/browser/live").json()["active"] is False


def test_navigation_recovers_from_evicted_page_or_session(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        task_id = create_task(client)["id"]
        first = navigate(client, task_id, HOME)
        assert first.status_code == 200
        first_sid = first.json()["session_id"]
        first_page = first.json()["page_id"]

        # Bounded page cleanup closed the page while the session is still alive.
        browser.open_pages.clear()
        second = navigate(client, task_id, RESULTS)
        assert second.status_code == 200, second.text
        assert second.json()["session_id"] == first_sid
        assert second.json()["page_id"] != first_page
        assert second.json()["title"] == "Search Results"

        # Bounded session cleanup closed the whole session: a fresh session is started.
        browser.sessions.pop(first_sid)
        browser.open_pages.clear()
        third = navigate(client, task_id, HOME)
        assert third.status_code == 200, third.text
        new_sid = third.json()["session_id"]
        assert new_sid != first_sid
        assert new_sid in browser.sessions
        types = event_types(client, task_id)
        assert "browser.session_closed" in types and "browser.session_started" in types
        closed = [e for e in events(client, task_id) if e["type"] == "browser.session_closed"]
        assert any(e["payload"].get("reason") == "session_expired" for e in closed)

        # Cleared page (page_id None) followed by session expiry: new_page itself raises
        # session_not_found and must still trigger one fresh-session attempt.
        assert navigate(client, task_id, HOME).status_code == 200
        sid = client.get(f"/api/tasks/{task_id}/browser/live").json()["session_id"]
        browser.open_pages.clear()
        expired_extract = client.post(f"/api/tasks/{task_id}/browser/extract", json={})
        assert expired_extract.status_code == 409
        assert expired_extract.json()["error"]["code"] == "page_expired"
        browser.sessions.pop(sid, None)
        fourth = navigate(client, task_id, RESULTS)
        assert fourth.status_code == 200, fourth.text
        assert fourth.json()["session_id"] != sid
        assert fourth.json()["title"] == "Search Results"


def test_challenge_recheck_handles_expired_page_and_session(tmp_path: Path) -> None:
    with api_app(tmp_path) as (client, browser, _app):
        interaction = _app.state.tasks.interaction

        # The challenged page was closed by lifecycle cleanup -> 409 page_expired and the
        # stale page reference is cleared (no raw 500).
        page_task = create_task(client)["id"]
        assert navigate(client, page_task, CAPTCHA).status_code == 200
        visible = client.post(f"/api/tasks/{page_task}/challenge/visible")
        assert visible.status_code == 200, visible.text
        page_state = interaction._states[page_task]
        browser.open_pages.pop(page_state.page_id, None)
        expired = client.post(f"/api/tasks/{page_task}/challenge/recheck")
        assert expired.status_code == 409, expired.text
        assert expired.json()["error"]["code"] == "page_expired"
        assert page_state.page_id is None

        # The challenged session itself expired -> 409 session_expired and state closed.
        session_task = create_task(client)["id"]
        assert navigate(client, session_task, CAPTCHA).status_code == 200
        visible2 = client.post(f"/api/tasks/{session_task}/challenge/visible")
        assert visible2.status_code == 200, visible2.text
        session_state = interaction._states[session_task]
        browser.sessions.pop(session_state.session_id, None)
        browser.open_pages.clear()
        gone = client.post(f"/api/tasks/{session_task}/challenge/recheck")
        assert gone.status_code == 409, gone.text
        assert gone.json()["error"]["code"] == "session_expired"
        assert client.get(f"/api/tasks/{session_task}/browser/live").json()["active"] is False
