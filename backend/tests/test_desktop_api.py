"""Phase 8 desktop automation API tests with a deterministic provider adapter.

The real Windows UI Automation integration test lives in
`test_desktop_windows_integration.py`; these tests cover the approval gate, dry-run,
redaction, audit trail, failure handling and schema validation without touching the
host desktop.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from meridian.db.models import AuditLog, DesktopActionRecord
from meridian.desktop.errors import DesktopError
from meridian.main import create_app
from tests.conftest import make_settings

WINDOW = {
    "handle": 100,
    "title": "Fixture Window",
    "control_type": "Window",
    "class_name": "FixtureClass",
    "process_id": 1234,
    "rect": {"left": 10, "top": 10, "right": 400, "bottom": 300},
    "visible": True,
}

ELEMENTS = [
    {
        "path": "0",
        "depth": 1,
        "control_type": "Text",
        "name": "Label",
        "automation_id": "100",
        "class_name": "Static",
        "enabled": True,
        "visible": True,
        "rect": {"left": 1, "top": 1, "right": 50, "bottom": 20},
        "is_password": False,
        "supports": {"invoke": False, "set_text": False},
        "fingerprint": {
            "path": "0",
            "control_type": "Text",
            "name": "Label",
            "automation_id": "100",
            "class_name": "Static",
        },
    },
    {
        "path": "1",
        "depth": 1,
        "control_type": "Edit",
        "name": "Field",
        "automation_id": "101",
        "class_name": "Edit",
        "enabled": True,
        "visible": True,
        "rect": {"left": 1, "top": 30, "right": 200, "bottom": 55},
        "is_password": False,
        "supports": {"invoke": False, "set_text": True},
        "fingerprint": {
            "path": "1",
            "control_type": "Edit",
            "name": "Field",
            "automation_id": "101",
            "class_name": "Edit",
        },
    },
    {
        "path": "2",
        "depth": 1,
        "control_type": "Button",
        "name": "Run Fixture",
        "automation_id": "102",
        "class_name": "Button",
        "enabled": True,
        "visible": True,
        "rect": {"left": 1, "top": 60, "right": 120, "bottom": 90},
        "is_password": False,
        "supports": {"invoke": True, "set_text": False},
        "fingerprint": {
            "path": "2",
            "control_type": "Button",
            "name": "Run Fixture",
            "automation_id": "102",
            "class_name": "Button",
        },
    },
    {
        "path": "3",
        "depth": 1,
        "control_type": "Edit",
        "name": "Password",
        "automation_id": "103",
        "class_name": "Edit",
        "enabled": True,
        "visible": True,
        "rect": {"left": 1, "top": 100, "right": 200, "bottom": 125},
        "is_password": True,
        "supports": {"invoke": False, "set_text": True},
        "fingerprint": {
            "path": "3",
            "control_type": "Edit",
            "name": "Password",
            "automation_id": "103",
            "class_name": "Edit",
        },
    },
]


def _sel_value(selector: Any, field: str) -> Any:
    if isinstance(selector, dict):
        return selector.get(field)
    return getattr(selector, field, None)


class FakeDesktopProvider:
    id = "fake_desktop"
    backend = "fake"

    def __init__(self) -> None:
        self.available = True
        self.executed: list[dict[str, Any]] = []
        self.dry_run_calls: list[dict[str, Any]] = []
        self.execute_error: Exception | None = None
        self.windows = [dict(WINDOW)]
        self.elements = copy.deepcopy(ELEMENTS)

    def probe(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "detail": "fake desktop provider ready" if self.available else "desktop is unavailable",
            "window_count": len(self.windows) if self.available else 0,
            "probe_ms": 1.5,
        }

    def capabilities(self) -> dict[str, Any]:
        probe = self.probe()
        return {
            "product": "Meridian Desktop Automation (test provider)",
            "platform": "test",
            "supported_platform": True,
            "provider": "fake",
            "provider_id": self.id,
            "backend": self.backend,
            "available": probe["available"],
            "detail": probe["detail"],
            "probe_window_count": probe["window_count"],
            "probe_ms": probe["probe_ms"],
            "versions": {},
            "available_modules": {},
            "technologies": [{"name": "fake", "decision": "test"}],
            "limitations": ["deterministic fake provider for API tests"],
            "capabilities": {
                "inspection": True,
                "dry_run": True,
                "approval_gated_execution": True,
                "actions": ["focus_window", "invoke", "set_text", "close_window"],
                "coordinate_input": False,
                "screen_capture": False,
                "keyboard_hooks": False,
            },
        }

    def _window(self, handle: int) -> dict[str, Any]:
        for window in self.windows:
            if int(window["handle"]) == int(handle):
                return dict(window)
        raise DesktopError("window_not_found", f"window handle {handle} was not found", 404)

    def list_windows(self, *, limit: int) -> list[dict[str, Any]]:
        return [dict(w) for w in self.windows[:limit]]

    def get_window(self, handle: int) -> dict[str, Any]:
        return self._window(handle)

    def inspect_window(self, handle: int, *, max_depth: int, max_elements: int) -> dict[str, Any]:
        window = self._window(handle)
        elements = self.elements[:max_elements]
        return {
            "window": window,
            "elements": copy.deepcopy(elements),
            "element_count": len(elements),
            "truncated": len(self.elements) > max_elements,
            "max_depth": max_depth,
            "max_elements": max_elements,
        }

    def resolve_target(
        self, handle: int, selector: Any, *, max_depth: int, max_elements: int
    ) -> dict[str, Any]:
        window = self._window(handle)
        matches = []
        for element in self.elements:
            matched = True
            for field in ("control_type", "class_name"):
                wanted = _sel_value(selector, field)
                if wanted is not None and element.get(field, "").casefold() != str(wanted).casefold():
                    matched = False
            for field in ("name", "automation_id"):
                wanted = _sel_value(selector, field)
                if wanted is not None and element.get(field, "") != str(wanted):
                    matched = False
            if matched:
                matches.append(element)
        if not matches:
            raise DesktopError("target_not_found", "No desktop control matched the selector.", 422)
        index = int(_sel_value(selector, "index") or 0)
        if index >= len(matches):
            raise DesktopError(
                "target_not_found",
                f"Match index {index} is out of range; {len(matches)} control(s) matched.",
                422,
            )
        element = copy.deepcopy(matches[index])
        element["match_count"] = len(matches)
        return {
            "window": window,
            "element": element,
            "match_count": len(matches),
            "truncated": False,
        }

    def execute(
        self,
        action: str,
        request: dict[str, Any],
        *,
        window_binding: dict[str, Any],
        target_binding: dict[str, Any] | None,
        max_depth: int,
        max_elements: int,
    ) -> dict[str, Any]:
        self.executed.append(
            {
                "action": action,
                "request": copy.deepcopy(request),
                "window_binding": copy.deepcopy(window_binding),
                "target_binding": copy.deepcopy(target_binding),
                "max_depth": max_depth,
                "max_elements": max_elements,
            }
        )
        if self.execute_error is not None:
            raise self.execute_error
        if action == "set_text":
            return {
                "executed": True,
                "detail": "text_set",
                "text_chars": len(str(request.get("text") or "")),
            }
        return {"executed": True, "detail": f"{action}_done"}


def _client(tmp_path: Path, provider: FakeDesktopProvider, **overrides: Any) -> TestClient:
    settings = make_settings(tmp_path, engine_autostart=False, **overrides)
    return TestClient(create_app(settings, desktop_provider=provider))


def _audit_rows(app: Any) -> list[AuditLog]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(AuditLog).order_by(AuditLog.id)))


def _action_rows(app: Any) -> list[DesktopActionRecord]:
    with app.state.session_factory() as session:
        return list(session.scalars(select(DesktopActionRecord)))


def test_capabilities_windows_and_inspect(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    with _client(tmp_path, provider) as client:
        caps = client.get("/api/desktop/capabilities")
        assert caps.status_code == 200
        body = caps.json()
        assert body["available"] is True
        assert body["enabled"] is True
        assert body["usable"] is True
        assert body["provider_id"] == "fake_desktop"
        assert body["capabilities"]["coordinate_input"] is False
        assert body["max_depth"] == 6
        assert body["technologies"]

        windows = client.get("/api/desktop/windows")
        assert windows.status_code == 200
        assert windows.json()["window_count"] == 1
        assert windows.json()["windows"][0]["handle"] == 100

        inspected = client.get("/api/desktop/windows/100")
        assert inspected.status_code == 200
        data = inspected.json()
        assert data["window"]["title"] == "Fixture Window"
        assert data["element_count"] == 4
        assert data["truncated"] is False
        password = [e for e in data["elements"] if e["automation_id"] == "103"][0]
        assert password["is_password"] is True
        # Inspection never returns control values.
        assert all("value" not in element for element in data["elements"])

        missing = client.get("/api/desktop/windows/999")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "window_not_found"
        assert client.get("/api/desktop/windows/0").status_code == 422

        logs = _audit_rows(client.app)
        inspect_logs = [
            log
            for log in logs
            if log.action == "desktop.window.inspect" and log.outcome == "success"
        ]
        assert len(inspect_logs) == 1
        assert inspect_logs[0].details_redacted_json["element_count"] == 4
        failure_logs = [
            log for log in logs if log.action == "desktop.window.inspect" and log.outcome == "failure"
        ]
        assert len(failure_logs) == 1
        assert failure_logs[0].details_redacted_json["error_code"] == "window_not_found"


def test_disabled_and_unavailable_desktop_fail_honestly(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    with _client(tmp_path, provider, desktop_enabled=False) as client:
        caps = client.get("/api/desktop/capabilities").json()
        assert caps["enabled"] is False
        assert caps["usable"] is False
        windows = client.get("/api/desktop/windows")
        assert windows.status_code == 503
        assert windows.json()["error"]["code"] == "desktop_disabled"

    unavailable = FakeDesktopProvider()
    unavailable.available = False
    with _client(tmp_path / "unavailable", unavailable) as client:
        caps = client.get("/api/desktop/capabilities").json()
        assert caps["available"] is False
        assert caps["usable"] is False
        response = client.get("/api/desktop/windows")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "desktop_unavailable"


def test_dry_run_preview_masks_text_and_creates_no_action(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    with _client(tmp_path, provider) as client:
        focus = client.post(
            "/api/desktop/dry-run", json={"action": "focus_window", "window_handle": 100}
        )
        assert focus.status_code == 200
        preview = focus.json()
        assert preview["dry_run"] is True
        assert preview["approval_required"] is True
        assert preview["executable"] is True
        assert preview["risk_level"] == "low"
        assert "Fixture Window" in preview["predicted_effect"]
        assert "target window exists" in preview["checks"]

        invoke = client.post(
            "/api/desktop/dry-run",
            json={
                "action": "invoke",
                "window_handle": 100,
                "target": {"control_type": "Button", "name": "Run Fixture"},
            },
        )
        assert invoke.status_code == 200
        invoke_preview = invoke.json()
        assert invoke_preview["risk_level"] == "consequential"
        assert invoke_preview["target"]["fingerprint"]["automation_id"] == "102"
        assert "Run Fixture" in invoke_preview["predicted_effect"]
        assert invoke_preview["target"]["supports"]["invoke"] is True

        typed = client.post(
            "/api/desktop/dry-run",
            json={
                "action": "set_text",
                "window_handle": 100,
                "target": {"control_type": "Edit", "automation_id": "101"},
                "text": "private approval text",
            },
        )
        assert typed.status_code == 200
        typed_body = typed.text
        assert "private approval text" not in typed_body
        typed_preview = typed.json()
        assert typed_preview["text_chars"] == 21
        assert typed_preview["risk_level"] == "consequential"
        assert "control 'Field'" in typed_preview["predicted_effect"]

        password_preview = client.post(
            "/api/desktop/dry-run",
            json={
                "action": "set_text",
                "window_handle": 100,
                "target": {"control_type": "Edit", "automation_id": "103"},
                "text": "secret-password-value",
            },
        ).json()
        assert "password control" in password_preview["predicted_effect"]
        assert "secret-password-value" not in json.dumps(password_preview)

        unsupported = client.post(
            "/api/desktop/dry-run",
            json={
                "action": "invoke",
                "window_handle": 100,
                "target": {"control_type": "Text", "name": "Label"},
            },
        )
        assert unsupported.status_code == 200
        assert unsupported.json()["executable"] is False
        assert "Invoke" in unsupported.json()["reason"]

        not_found = client.post(
            "/api/desktop/dry-run",
            json={
                "action": "invoke",
                "window_handle": 100,
                "target": {"control_type": "Button", "name": "Nope"},
            },
        )
        assert not_found.status_code == 422
        assert not_found.json()["error"]["code"] == "target_not_found"
        assert client.post(
            "/api/desktop/dry-run", json={"action": "focus_window", "window_handle": 999}
        ).status_code == 404

        assert client.get("/api/desktop/actions").json()["actions"] == []
        assert provider.executed == []
        assert all(not log.details_redacted_json or "private approval text" not in json.dumps(
            log.details_redacted_json
        ) for log in _audit_rows(client.app))


def test_action_schema_validation(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    with _client(tmp_path, provider) as client:
        bad_payloads = [
            {"action": "invoke", "window_handle": 100},
            {"action": "focus_window", "window_handle": 100, "target": {"name": "Label"}},
            {"action": "set_text", "window_handle": 100, "target": {"name": "Field"}},
            {"action": "set_text", "window_handle": 100, "target": {"name": "Field"}, "text": "a\x00b"},
            {"action": "invoke", "window_handle": 100, "target": {"name": "Run Fixture"}, "text": "x"},
            {"action": "focus_window", "window_handle": 0},
            {"action": "type_keys", "window_handle": 100},
            {"action": "focus_window", "window_handle": 100, "extra": True},
            {"action": "invoke", "window_handle": 100, "target": {}},
            {"action": "set_text", "window_handle": 100, "target": {"name": "Field"}, "text": "x" * 4001},
        ]
        for payload in bad_payloads:
            response = client.post("/api/desktop/dry-run", json=payload)
            assert response.status_code == 422, payload
        assert client.get("/api/desktop/actions").json()["actions"] == []


def test_request_requires_approval_then_reject_scrubs_text(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    secret_text = "approval-only private text"
    with _client(tmp_path, provider) as client:
        response = client.post(
            "/api/desktop/actions",
            json={
                "action": "set_text",
                "window_handle": 100,
                "target": {"control_type": "Edit", "automation_id": "101"},
                "text": secret_text,
            },
        )
        assert response.status_code == 202, response.text
        body = response.json()
        assert body["approval_required"] is True
        assert "nothing was executed" in body["message"].lower()
        action = body["action"]
        assert action["status"] == "pending_approval"
        assert action["request"]["text"] == "***"
        assert action["request"]["text_chars"] == len(secret_text)
        assert secret_text not in response.text
        assert provider.executed == []

        action_id = action["id"]
        listed = client.get("/api/desktop/actions").json()["actions"]
        assert [item["id"] for item in listed] == [action_id]
        fetched = client.get(f"/api/desktop/actions/{action_id}").json()["action"]
        assert fetched["status"] == "pending_approval"
        assert secret_text not in json.dumps(fetched)
        assert fetched["request"]["text_chars"] == len(secret_text)
        # Masking is idempotent: repeated reads preserve the original character count.
        again_fetched = client.get(f"/api/desktop/actions/{action_id}").json()["action"]
        assert again_fetched["request"]["text_chars"] == len(secret_text)

        # The unmasked text is retained only server-side while pending approval.
        stored_pending = _action_rows(client.app)[0]
        assert stored_pending.request_json["text"] == secret_text

        rejected = client.post(
            f"/api/desktop/actions/{action_id}/decision",
            json={"decision": "reject", "reason": "not needed"},
        )
        assert rejected.status_code == 200, rejected.text
        decided = rejected.json()["action"]
        assert decided["status"] == "rejected"
        assert decided["decision_reason"] == "not needed"
        assert decided["decided_at"] is not None
        assert decided["finished_at"] is not None
        assert decided["request"]["text"] == "***"
        assert decided["request"]["text_chars"] == len(secret_text)
        assert secret_text not in rejected.text
        assert provider.executed == []
        stored_rejected = _action_rows(client.app)[0]
        assert stored_rejected.request_json["text"] == "***"
        assert secret_text not in json.dumps(stored_rejected.request_json)

        again = client.post(
            f"/api/desktop/actions/{action_id}/decision", json={"decision": "approve"}
        )
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "invalid_state"

        logs = _audit_rows(client.app)
        decision_logs = [log for log in logs if log.action == "desktop.action.decision"]
        assert len(decision_logs) == 1
        assert decision_logs[0].outcome == "rejected"
        assert secret_text not in json.dumps(decision_logs[0].details_redacted_json)
        request_logs = [log for log in logs if log.action == "desktop.action.request"]
        assert len(request_logs) == 1
        assert request_logs[0].details_redacted_json["text_chars"] == len(secret_text)
        assert secret_text not in json.dumps(request_logs[0].details_redacted_json)
        # Desktop actions stay completely separate from browser/task approvals.
        assert _action_rows(client.app)[0].status == "rejected"
        assert not any(log.action.startswith("browser.") for log in logs)


def test_approve_executes_bound_action_once_and_scrubs_text(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    secret_text = "typed after approval"
    with _client(tmp_path, provider) as client:
        created = client.post(
            "/api/desktop/actions",
            json={
                "action": "set_text",
                "window_handle": 100,
                "target": {"control_type": "Edit", "automation_id": "101"},
                "text": secret_text,
            },
        )
        assert created.status_code == 202
        action_id = created.json()["action"]["id"]
        approved = client.post(
            f"/api/desktop/actions/{action_id}/decision",
            json={"decision": "approve", "reason": "approved by user"},
        )
        assert approved.status_code == 200, approved.text
        record = approved.json()["action"]
        assert record["status"] == "completed"
        assert record["result"] == {
            "executed": True,
            "detail": "text_set",
            "text_chars": len(secret_text),
        }
        assert record["request"]["text"] == "***"
        assert record["request"]["text_chars"] == len(secret_text)
        assert record["finished_at"] is not None
        assert secret_text not in approved.text

        assert len(provider.executed) == 1
        call = provider.executed[0]
        assert call["action"] == "set_text"
        assert call["request"]["text"] == secret_text
        assert call["request"]["target"] == {
            "control_type": "Edit",
            "automation_id": "101",
            "index": 0,
        }
        assert call["window_binding"]["handle"] == 100
        assert call["window_binding"]["title"] == "Fixture Window"
        assert call["window_binding"]["process_id"] == 1234
        assert call["target_binding"]["fingerprint"]["automation_id"] == "101"
        assert call["target_binding"]["path"] == "1"

        stored = _action_rows(client.app)[0]
        assert stored.status == "completed"
        assert secret_text not in json.dumps(stored.request_json)
        assert stored.result_json["text_chars"] == len(secret_text)

        logs = _audit_rows(client.app)
        executed = [log for log in logs if log.action == "desktop.action.executed"]
        assert len(executed) == 1
        assert executed[0].outcome == "success"
        assert executed[0].details_redacted_json["action_id"] == action_id
        assert secret_text not in json.dumps([log.details_redacted_json for log in logs])

        again = client.post(
            f"/api/desktop/actions/{action_id}/decision", json={"decision": "approve"}
        )
        assert again.status_code == 409
        assert len(provider.executed) == 1
        assert client.get("/api/desktop/actions/missing").status_code == 404
        assert client.post(
            "/api/desktop/actions/missing/decision", json={"decision": "approve"}
        ).status_code == 404


def test_approve_invoke_window_and_close_actions(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    with _client(tmp_path, provider) as client:
        for payload in (
            {
                "action": "invoke",
                "window_handle": 100,
                "target": {"control_type": "Button", "name": "Run Fixture"},
            },
            {"action": "focus_window", "window_handle": 100},
            {"action": "close_window", "window_handle": 100},
        ):
            created = client.post("/api/desktop/actions", json=payload)
            assert created.status_code == 202, created.text
            action_id = created.json()["action"]["id"]
            approved = client.post(
                f"/api/desktop/actions/{action_id}/decision", json={"decision": "approve"}
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["action"]["status"] == "completed"
        assert [call["action"] for call in provider.executed] == [
            "invoke",
            "focus_window",
            "close_window",
        ]
        assert provider.executed[0]["target_binding"]["fingerprint"]["name"] == "Run Fixture"
        assert provider.executed[1]["target_binding"] is None
        assert provider.executed[2]["target_binding"] is None


def test_unsupported_action_request_is_rejected_without_row(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    with _client(tmp_path, provider) as client:
        response = client.post(
            "/api/desktop/actions",
            json={
                "action": "invoke",
                "window_handle": 100,
                "target": {"control_type": "Text", "name": "Label"},
            },
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "action_not_executable"
        assert _action_rows(client.app) == []
        logs = _audit_rows(client.app)
        assert any(
            log.action == "desktop.action.request" and log.outcome == "denied" for log in logs
        )


def test_approve_execution_failure_is_reported_and_scrubbed(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    provider.execute_error = DesktopError(
        "target_changed", "The selected desktop control changed after approval.", 409
    )
    secret_text = "failed typed text"
    with _client(tmp_path, provider) as client:
        created = client.post(
            "/api/desktop/actions",
            json={
                "action": "set_text",
                "window_handle": 100,
                "target": {"control_type": "Edit", "automation_id": "101"},
                "text": secret_text,
            },
        )
        action_id = created.json()["action"]["id"]
        response = client.post(
            f"/api/desktop/actions/{action_id}/decision", json={"decision": "approve"}
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "target_changed"
        assert secret_text not in response.text

        fetched = client.get(f"/api/desktop/actions/{action_id}").json()["action"]
        assert fetched["status"] == "failed"
        assert fetched["error"] == "The selected desktop control changed after approval."
        assert fetched["result"] == {"executed": False, "error_code": "target_changed"}
        assert fetched["finished_at"] is not None
        stored = _action_rows(client.app)[0]
        assert secret_text not in json.dumps(stored.request_json)
        logs = _audit_rows(client.app)
        executed = [log for log in logs if log.action == "desktop.action.executed"]
        assert len(executed) == 1
        assert executed[0].outcome == "failure"
        assert executed[0].details_redacted_json["error_code"] == "target_changed"


def test_unexpected_execution_error_returns_generic_500(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    provider.execute_error = RuntimeError("raw internal detail should not leak")
    with _client(tmp_path, provider) as client:
        created = client.post(
            "/api/desktop/actions", json={"action": "focus_window", "window_handle": 100}
        )
        action_id = created.json()["action"]["id"]
        response = client.post(
            f"/api/desktop/actions/{action_id}/decision", json={"decision": "approve"}
        )
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "action_failed"
        assert "raw internal detail" not in response.text
        fetched = client.get(f"/api/desktop/actions/{action_id}").json()["action"]
        assert fetched["status"] == "failed"
        assert fetched["error"] == "Desktop action execution failed unexpectedly."


def test_recovery_fails_interrupted_actions_and_scrubs_text(tmp_path: Path) -> None:
    provider = FakeDesktopProvider()
    with _client(tmp_path, provider) as client:
        factory = client.app.state.session_factory
        with factory() as session:
            interrupted = DesktopActionRecord(
                id=str(uuid.uuid4()),
                action="set_text",
                risk_level="consequential",
                status="executing",
                request_json={
                    "action": "set_text",
                    "window_handle": 100,
                    "target": {"control_type": "Edit", "automation_id": "101"},
                    "text": "recover secret text",
                    "window_binding": {"handle": 100},
                    "target_binding": {"path": "1"},
                },
                preview_json={"dry_run": True},
            )
            legacy_approved = DesktopActionRecord(
                id=str(uuid.uuid4()),
                action="set_text",
                risk_level="consequential",
                status="approved",
                request_json={
                    "action": "set_text",
                    "window_handle": 100,
                    "target": {"control_type": "Edit", "automation_id": "101"},
                    "text": "approved legacy secret",
                    "window_binding": {"handle": 100},
                    "target_binding": {"path": "1"},
                },
                preview_json={"dry_run": True},
            )
            pending = DesktopActionRecord(
                id=str(uuid.uuid4()),
                action="focus_window",
                risk_level="low",
                status="pending_approval",
                request_json={"action": "focus_window", "window_handle": 100},
                preview_json={"dry_run": True},
            )
            session.add_all([interrupted, legacy_approved, pending])
            session.commit()
            interrupted_id = interrupted.id
            approved_id = legacy_approved.id
            pending_id = pending.id

        recovered = client.app.state.desktop.recover_interrupted()
        assert recovered == 2
        failed = client.get(f"/api/desktop/actions/{interrupted_id}").json()["action"]
        assert failed["status"] == "failed"
        assert failed["error"] == "interrupted_by_restart"
        assert failed["result"] == {"executed": False, "error_code": "interrupted_by_restart"}
        assert failed["request"]["text"] == "***"
        assert failed["request"]["text_chars"] == len("recover secret text")
        legacy_failed = client.get(f"/api/desktop/actions/{approved_id}").json()["action"]
        assert legacy_failed["status"] == "failed"
        assert legacy_failed["error"] == "interrupted_by_restart"
        assert legacy_failed["request"]["text"] == "***"
        assert legacy_failed["request"]["text_chars"] == len("approved legacy secret")
        still_pending = client.get(f"/api/desktop/actions/{pending_id}").json()["action"]
        assert still_pending["status"] == "pending_approval"
        with factory() as session:
            row = session.get(DesktopActionRecord, interrupted_id)
            assert "recover secret text" not in json.dumps(row.request_json)
            legacy_row = session.get(DesktopActionRecord, approved_id)
            assert "approved legacy secret" not in json.dumps(legacy_row.request_json)
        logs = _audit_rows(client.app)
        recover_logs = [log for log in logs if log.action == "desktop.action.recover"]
        assert len(recover_logs) == 2
        assert all(log.outcome == "failure" for log in recover_logs)
        recover_details = json.dumps([log.details_redacted_json for log in recover_logs])
        assert "recover secret text" not in recover_details
        assert "approved legacy secret" not in recover_details
        assert provider.executed == []

def test_mask_desktop_request_counts_literal_asterisks_once() -> None:
    from meridian.desktop.repository import mask_desktop_request

    raw = {"action": "set_text", "text": "***", "target": {"control_type": "Edit"}}
    first = mask_desktop_request(raw)
    assert first["text"] == "***"
    assert first["text_chars"] == 3
    assert raw["text"] == "***"
    second = mask_desktop_request(first)
    assert second == first
    assert second["text_chars"] == 3
