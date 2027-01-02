"""Real Windows UI Automation integration test (Phase 8).

Launches a tiny native Win32 window and drives it through the real API + pywinauto UIA
provider: inspect, dry-run, approval-gated set_text, invoke and close. Skipped on
non-Windows hosts or when no interactive Windows UI Automation session is available.
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from meridian.db.models import AuditLog, DesktopActionRecord
from meridian.main import create_app
from tests.conftest import make_settings

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows UI Automation integration test requires Windows"
)

FIXTURE_SCRIPT = r'''
import ctypes, ctypes.wintypes as wt, json, pathlib, sys

out = pathlib.Path(sys.argv[1])
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_longlong

class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON),
    ]

state = {"clicks": 0}

def edit_text(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value

def wndproc(hwnd, msg, wparam, lparam):
    if msg == 0x0111:
        ctrl_id = wparam & 0xFFFF
        if ctrl_id == 102:
            state["clicks"] += 1
            edit = user32.GetDlgItem(hwnd, 101)
            payload = {"clicks": state["clicks"], "text": edit_text(edit)}
            out.write_text(json.dumps(payload), encoding="utf-8")
        return 0
    if msg == 0x0002:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

wc = WNDCLASSEXW()
wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
wc.lpfnWndProc = WNDPROC(wndproc)
wc.hInstance = kernel32.GetModuleHandleW(None)
wc.lpszClassName = "MeridianDesktopEvalFixture"
wc.hCursor = user32.LoadCursorW(None, 32512)
user32.RegisterClassExW(ctypes.byref(wc))
h = user32.CreateWindowExW(
    0, wc.lpszClassName, "Meridian Desktop Eval Fixture", 0x00CF0000,
    140, 140, 560, 300, None, None, wc.hInstance, None,
)
WS_CHILD_VISIBLE = 0x50000000
user32.CreateWindowExW(0, "STATIC", "Fixture value:", WS_CHILD_VISIBLE, 20, 24, 120, 24, h, None, wc.hInstance, None)
user32.CreateWindowExW(
    0, "EDIT", "initial", WS_CHILD_VISIBLE | 0x00000080, 180, 24, 320, 28, h, 101, wc.hInstance, None,
)
user32.CreateWindowExW(
    0, "EDIT", "pw", WS_CHILD_VISIBLE | 0x00000080 | 0x0020, 180, 60, 320, 28, h, 104, wc.hInstance, None,
)
user32.CreateWindowExW(
    0, "BUTTON", "Run Fixture", WS_CHILD_VISIBLE | 0x00000001, 120, 116, 180, 38, h, 102, wc.hInstance, None,
)
user32.ShowWindow(h, 5)
user32.UpdateWindow(h)
out.with_suffix(".ready").write_text(str(h), encoding="utf-8")
msg = wt.MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))
'''


def _wait_for(predicate: Any, *, timeout: float = 10.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _set_window_title(handle: int, title: str) -> None:
    user32 = ctypes.windll.user32
    user32.SetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    user32.SetWindowTextW.restype = ctypes.c_int
    if not user32.SetWindowTextW(ctypes.c_void_p(handle), title):
        raise AssertionError("failed to change fixture window title")


def _set_control_text(handle: int, control_id: int, text: str) -> None:
    user32 = ctypes.windll.user32
    user32.GetDlgItem.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.GetDlgItem.restype = ctypes.c_void_p
    user32.SetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    user32.SetWindowTextW.restype = ctypes.c_int
    control = user32.GetDlgItem(ctypes.c_void_p(handle), control_id)
    if not control or not user32.SetWindowTextW(ctypes.c_void_p(control), text):
        raise AssertionError("failed to change fixture control text")


def test_real_windows_uia_inspect_dry_run_approve_and_execute(tmp_path: Path) -> None:
    pytest.importorskip("pywinauto")
    script = tmp_path / "fixture.py"
    script.write_text(FIXTURE_SCRIPT, encoding="utf-8")
    out_file = tmp_path / "fixture_result.json"
    ready_file = out_file.with_suffix(".ready")
    proc = subprocess.Popen([sys.executable, str(script), str(out_file)])

    settings = make_settings(tmp_path / "app", engine_autostart=False)
    app = create_app(settings)
    try:
        with TestClient(app) as client:
            caps = client.get("/api/desktop/capabilities")
            assert caps.status_code == 200
            capability = caps.json()
            if not capability["available"]:
                pytest.skip(f"Windows UI Automation unavailable: {capability['detail']}")
            assert capability["enabled"] is True
            assert capability["usable"] is True
            assert capability["provider"] == "pywinauto"
            assert capability["backend"] == "uia"
            assert capability["capabilities"]["coordinate_input"] is False
            assert any(item["decision"] == "selected" for item in capability["technologies"])

            _wait_for(ready_file.exists, timeout=10.0, what="fixture window ready")
            _wait_for(
                lambda: any(
                    w["title"] == "Meridian Desktop Eval Fixture"
                    for w in client.get("/api/desktop/windows").json()["windows"]
                ),
                timeout=10.0,
                what="fixture window in UIA window list",
            )
            windows = client.get("/api/desktop/windows").json()["windows"]
            fixture = [w for w in windows if w["title"] == "Meridian Desktop Eval Fixture"][0]
            handle = fixture["handle"]
            assert handle > 0
            assert fixture["visible"] is True

            inspected = client.get(f"/api/desktop/windows/{handle}")
            assert inspected.status_code == 200, inspected.text
            tree = inspected.json()
            elements = tree["elements"]
            by_id = {e["automation_id"]: e for e in elements if e["automation_id"]}
            assert "101" in by_id and by_id["101"]["control_type"] == "Edit"
            assert by_id["101"]["supports"]["set_text"] is True
            assert "102" in by_id and by_id["102"]["supports"]["invoke"] is True
            assert by_id["102"]["name"] == "Run Fixture"
            assert "104" in by_id and by_id["104"]["is_password"] is True
            assert all("value" not in element for element in elements)

            # Dry-run passes, masks the text and executes nothing.
            dry = client.post(
                "/api/desktop/dry-run",
                json={
                    "action": "set_text",
                    "window_handle": handle,
                    "target": {"control_type": "Edit", "automation_id": "101", "index": 0},
                    "text": "meridian-real-desktop",
                },
            )
            assert dry.status_code == 200, dry.text
            assert dry.json()["executable"] is True
            assert dry.json()["risk_level"] == "consequential"
            assert dry.json()["text_chars"] == len("meridian-real-desktop")
            assert "meridian-real-desktop" not in dry.text
            assert client.get("/api/desktop/actions").json()["actions"] == []
            assert not out_file.exists()

            # Password control preview is flagged and text is masked.
            pw_dry = client.post(
                "/api/desktop/dry-run",
                json={
                    "action": "set_text",
                    "window_handle": handle,
                    "target": {"control_type": "Edit", "automation_id": "104", "index": 0},
                    "text": "do-not-log-this-password",
                },
            )
            assert pw_dry.status_code == 200, pw_dry.text
            assert "password control" in pw_dry.json()["predicted_effect"]
            assert "do-not-log-this-password" not in pw_dry.text

            # Requesting set_text creates a pending approval; nothing executes yet.
            created = client.post(
                "/api/desktop/actions",
                json={
                    "action": "set_text",
                    "window_handle": handle,
                    "target": {"control_type": "Edit", "automation_id": "101", "index": 0},
                    "text": "meridian-real-desktop",
                },
            )
            assert created.status_code == 202, created.text
            action = created.json()["action"]
            action_id = action["id"]
            assert action["status"] == "pending_approval"
            assert action["request"]["text"] == "***"
            assert "meridian-real-desktop" not in created.text
            assert not out_file.exists()

            approved = client.post(
                f"/api/desktop/actions/{action_id}/decision", json={"decision": "approve"}
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["action"]["status"] == "completed"
            assert approved.json()["action"]["result"]["detail"] == "text_set"
            assert "meridian-real-desktop" not in approved.text
            with app.state.session_factory() as session:
                row = session.get(DesktopActionRecord, action_id)
                assert "meridian-real-desktop" not in json.dumps(row.request_json)

            # Approved invoke triggers the real button; the fixture writes the edited text.
            invoke_created = client.post(
                "/api/desktop/actions",
                json={
                    "action": "invoke",
                    "window_handle": handle,
                    "target": {"control_type": "Button", "name": "Run Fixture", "index": 0},
                },
            )
            assert invoke_created.status_code == 202, invoke_created.text
            invoke_id = invoke_created.json()["action"]["id"]
            invoke_approved = client.post(
                f"/api/desktop/actions/{invoke_id}/decision", json={"decision": "approve"}
            )
            assert invoke_approved.status_code == 200, invoke_approved.text
            assert invoke_approved.json()["action"]["status"] == "completed"
            assert invoke_approved.json()["action"]["result"]["detail"] == "control_invoked"
            _wait_for(out_file.exists, timeout=5.0, what="fixture result file")
            result = json.loads(out_file.read_text(encoding="utf-8"))
            assert result == {"clicks": 1, "text": "meridian-real-desktop"}

            # Fail-closed: a target control renamed after request/approval is detected and
            # nothing executes (the button would otherwise increment clicks).
            target_created = client.post(
                "/api/desktop/actions",
                json={
                    "action": "invoke",
                    "window_handle": handle,
                    "target": {"control_type": "Button", "name": "Run Fixture", "index": 0},
                },
            )
            assert target_created.status_code == 202, target_created.text
            target_id = target_created.json()["action"]["id"]
            _set_control_text(handle, 102, "Renamed Action")
            try:
                target_approved = client.post(
                    f"/api/desktop/actions/{target_id}/decision", json={"decision": "approve"}
                )
            finally:
                _set_control_text(handle, 102, "Run Fixture")
            assert target_approved.status_code == 409, target_approved.text
            assert target_approved.json()["error"]["code"] == "target_changed"
            target_action = client.get(f"/api/desktop/actions/{target_id}").json()["action"]
            assert target_action["status"] == "failed"
            assert target_action["result"]["error_code"] == "target_changed"
            assert json.loads(out_file.read_text(encoding="utf-8")) == {
                "clicks": 1,
                "text": "meridian-real-desktop",
            }

            # Fail-closed: a window renamed after approval is detected and nothing executes.
            rename_created = client.post(
                "/api/desktop/actions",
                json={"action": "focus_window", "window_handle": handle},
            )
            assert rename_created.status_code == 202, rename_created.text
            rename_id = rename_created.json()["action"]["id"]
            original_title = "Meridian Desktop Eval Fixture"
            _set_window_title(handle, original_title + " RENAMED")
            try:
                rename_approved = client.post(
                    f"/api/desktop/actions/{rename_id}/decision", json={"decision": "approve"}
                )
            finally:
                _set_window_title(handle, original_title)
            assert rename_approved.status_code == 409, rename_approved.text
            assert rename_approved.json()["error"]["code"] == "window_changed"
            rename_action = client.get(f"/api/desktop/actions/{rename_id}").json()["action"]
            assert rename_action["status"] == "failed"
            assert rename_action["result"]["error_code"] == "window_changed"
            assert out_file.exists()
            assert json.loads(out_file.read_text(encoding="utf-8")) == {
                "clicks": 1,
                "text": "meridian-real-desktop",
            }

            # Fail-closed: a request pending when the window closes is never executed later.
            pending_created = client.post(
                "/api/desktop/actions",
                json={
                    "action": "set_text",
                    "window_handle": handle,
                    "target": {"control_type": "Edit", "automation_id": "101", "index": 0},
                    "text": "must-not-run-after-close",
                },
            )
            assert pending_created.status_code == 202, pending_created.text
            pending_id = pending_created.json()["action"]["id"]

            # Approved close_window closes the fixture process.
            close_created = client.post(
                "/api/desktop/actions",
                json={"action": "close_window", "window_handle": handle},
            )
            assert close_created.status_code == 202, close_created.text
            close_id = close_created.json()["action"]["id"]
            close_approved = client.post(
                f"/api/desktop/actions/{close_id}/decision", json={"decision": "approve"}
            )
            assert close_approved.status_code == 200, close_approved.text
            assert close_approved.json()["action"]["status"] == "completed"
            _wait_for(lambda: proc.poll() is not None, timeout=8.0, what="fixture process exit")

            pending_approved = client.post(
                f"/api/desktop/actions/{pending_id}/decision", json={"decision": "approve"}
            )
            assert pending_approved.status_code == 409, pending_approved.text
            assert pending_approved.json()["error"]["code"] == "window_changed"
            pending_action = client.get(f"/api/desktop/actions/{pending_id}").json()["action"]
            assert pending_action["status"] == "failed"
            assert pending_action["request"]["text"] == "***"
            assert pending_action["request"]["text_chars"] == len("must-not-run-after-close")
            assert "must-not-run-after-close" not in pending_approved.text

            # Rejecting a request never executes it (window is already closed anyway).
            with app.state.session_factory() as session:
                logs = list(session.scalars(select(AuditLog)))
                actions = [
                    log.action for log in logs if log.action.startswith("desktop.")
                ]
                assert "desktop.window.inspect" in actions
                assert "desktop.action.dry_run" in actions
                assert "desktop.action.request" in actions
                assert "desktop.action.decision" in actions
                assert "desktop.action.executed" in actions
                details = json.dumps([log.details_redacted_json for log in logs])
                assert "meridian-real-desktop" not in details
                assert "do-not-log-this-password" not in details
                assert "must-not-run-after-close" not in details
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
