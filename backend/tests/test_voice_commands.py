"""Voice command parsing and execution through the shared TaskRunner/approval system."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select

from meridian.db.models import AuditLog
from meridian.voice.commands import parse_voice_command, strip_wake_phrase
from tests.voice_fakes import (
    EXTRACT_FINDING,
    HIGH_RISK,
    collect_until,
    run_ptt_transcript,
    start_session,
    voice_app,
    wait_task,
)


def test_parse_voice_command_variants() -> None:
    cases = [
        ("help", "help", None, None),
        ("what can I say?", "help", None, None),
        ("hey Meridian, create task about fusion energy", "create_task", "fusion energy", None),
        ("new research task: telugu cinema history", "create_task", "telugu cinema history", None),
        ("research the latest battery news", "create_task", "the latest battery news", None),
        ("kotha task find telugu news", "create_task", "find telugu news", None),
        ("select task abc123", "select_task", "abc123", None),
        ("use task 123", "select_task", "123", None),
        ("start task abc", "start_task", "abc", None),
        ("pause task abc", "pause_task", "abc", None),
        ("pause", "pause_task", None, None),
        ("pause task", "pause_task", None, None),
        ("resume task number abc", "resume_task", "abc", None),
        ("cancel task abc", "cancel_task", "abc", None),
        ("retry task abc extra chatter", "retry_task", "abc", None),
        ("retry", "retry_task", None, None),
        ("start task task-123", "start_task", "task-123", None),
        ("approve task-1", "approve", "task-1", None),
        ("approve because it is safe", "approve", None, "it is safe"),
        ("reject task-2 because risky source", "reject", "task-2", "risky source"),
        ("approve approval abc", "approve", "abc", None),
        ("accept task abc", "approve", "abc", None),
        ("deny abc", "reject", "abc", None),
        ("pause cheyyi task abc", "pause_task", "abc", None),
        ("aapandi abc", "pause_task", "abc", None),
        ("resume cheyyi", "resume_task", None, None),
        ("cancel cheyyi task abc", "cancel_task", "abc", None),
        ("retry cheyyi abc", "retry_task", "abc", None),
        ("approve cheyyandi task-1", "approve", "task-1", None),
        ("reject cheyyandi task-2", "reject", "task-2", None),
        ("hello there friend", "unknown", None, None),
        ("", "unknown", None, None),
    ]
    for text, intent, argument, reason in cases:
        parsed = parse_voice_command(text)
        assert parsed.intent == intent, (text, parsed)
        assert parsed.argument == argument, (text, parsed)
        assert parsed.reason == reason, (text, parsed)
    assert strip_wake_phrase("OK Meridian: pause task abc") == "pause task abc"
    assert strip_wake_phrase("meridian") == ""


def test_voice_create_task_help_unknown_and_validation(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, stub, _browser, app):
        stub.set("extract", EXTRACT_FINDING)
        with client.websocket_connect("/api/voice/ws") as ws:
            ready = start_session(ws)
            assert ready["raw_audio_stored"] is False
            assert ready["remote_processing"] is False
            assert "locally" in ready["disclosure"]
            assert ready["stt_route"] == ["faster_whisper", "tinyasr"]

            # help: no side effects
            help_events = run_ptt_transcript(ws, env, "help")
            final = [e for e in help_events if e["type"] == "transcript.final"][-1]
            result = help_events[-1]
            assert final["text"] == "help" and final["unclear"] is False
            assert final["provider"] == "faster_whisper"
            assert final["processing_location"] == "local"
            assert result["type"] == "command.result" and result["ok"] is True
            assert result["intent"] == "help"
            assert client.get("/api/tasks").json()["counts"].get("completed", 0) == 0

            # unknown command: clear failure, no task changes
            unknown_events = run_ptt_transcript(ws, env, "hello there friend")
            unknown = unknown_events[-1]
            assert unknown["ok"] is False and unknown["intent"] == "unknown"
            assert unknown["error_code"] == "unrecognized_command"
            assert "didn't recognize" in unknown["speech"]
            assert client.get("/api/tasks").json()["tasks"] == []

            # too-short prompt: validation parity with the REST API
            short_events = run_ptt_transcript(ws, env, "create task hi")
            short = short_events[-1]
            assert short["ok"] is False and short["error_code"] == "invalid_prompt"
            assert short["intent"] == "create_task"
            assert "Nothing was changed" in short["speech"]

            # overly long prompt: rejected before task creation
            long_text = "create task " + ("a" * 8001)
            long_events = run_ptt_transcript(ws, env, long_text, audio_ms=160)
            assert long_events[-1]["ok"] is False
            assert long_events[-1]["error_code"] == "invalid_prompt"
            assert client.get("/api/tasks").json()["tasks"] == []

            # create a real task through the same TaskRunner API
            create_events = run_ptt_transcript(ws, env, "create task about the fixture topic")
            created = create_events[-1]
            assert created["ok"] is True and created["intent"] == "create_task"
            assert created["task_id"] and created["task"]["title"]
            assert created["context_task_id"] == created["task_id"]
            task_id = created["task_id"]
            completed = wait_task(client, task_id, "completed")
            assert completed["id"] == task_id

            # audit records the command intent, never the transcript or prompt text
            with app.state.session_factory() as session:
                rows = list(
                    session.scalars(
                        select(AuditLog).where(AuditLog.action == "voice.command")
                    )
                )
                assert rows, "voice commands must be audited"
                for row in rows:
                    assert row.resource == f"task:{task_id}" or row.resource == "voice"
                    details = json.dumps(row.details_redacted_json)
                    assert "fixture topic" not in details
                    assert "hello there friend" not in details


def test_voice_lifecycle_select_context_and_error_parity(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, stub, _browser, _app):
        stub.set("extract", EXTRACT_FINDING)
        created = client.post(
            "/api/tasks", json={"prompt": "Lifecycle task", "auto_start": False}
        )
        assert created.status_code == 201
        task_id = created.json()["id"]

        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, task_id=task_id)  # context set at session start

            # start via context (no explicit id in the command)
            events = run_ptt_transcript(ws, env, "start task")
            result = events[-1]
            assert result["ok"] is True and result["intent"] == "start_task"
            assert result["task_id"] == task_id
            wait_task(client, task_id, "completed")

            # cancelling a completed task fails cleanly and preserves state
            cancel_events = run_ptt_transcript(ws, env, "cancel task")
            cancel = cancel_events[-1]
            assert cancel["ok"] is False and cancel["error_code"] == "invalid_state"
            assert cancel["task_id"] == task_id
            still = client.get(f"/api/tasks/{task_id}").json()
            assert still["status"] == "completed"

            # unknown id fails without changing anything
            missing_events = run_ptt_transcript(ws, env, "pause task doesnotexist")
            missing = missing_events[-1]
            assert missing["ok"] is False and missing["error_code"] == "task_not_found"

            # retry via explicit task id, then select a different task for context
            retry_events = run_ptt_transcript(ws, env, f"retry task {task_id}")
            retry = retry_events[-1]
            assert retry["ok"] is True and retry["intent"] == "retry_task"
            wait_task(client, task_id, "completed")

            second = client.post(
                "/api/tasks", json={"prompt": "Second lifecycle task", "auto_start": False}
            ).json()["id"]
            select_events = run_ptt_transcript(ws, env, f"select task {second[:8]}")
            select = select_events[-1]
            assert select["ok"] is True and select["intent"] == "select_task"
            assert select["task_id"] == second and select["context_task_id"] == second
            assert "Selected task" in select["speech"]

            # lifecycle now targets the selected context task
            start_second = run_ptt_transcript(ws, env, "start task")
            assert start_second[-1]["ok"] is True
            assert start_second[-1]["task_id"] == second
            wait_task(client, second, "completed")

            # reject/approve with nothing pending fails cleanly
            approve_events = run_ptt_transcript(ws, env, "approve")
            approve = approve_events[-1]
            assert approve["ok"] is False and approve["error_code"] == "approval_not_found"
            assert "Nothing was changed" in approve["speech"]


def test_voice_mutations_require_explicit_id_or_selected_context(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, stub, _browser, _app):
        stub.set("risk", HIGH_RISK)
        stub.set("extract", EXTRACT_FINDING)

        # A nonexistent starting task context is rejected instead of kept dangling.
        with client.websocket_connect("/api/voice/ws") as ws:
            ws.send_json(
                {"type": "session.start", "mode": "ptt", "language": "en", "task_id": "missing-id"}
            )
            error = collect_until(ws, "error")[-1]
            assert error["code"] == "task_not_found"
            ws.send_json({"type": "audio.start"})
            assert collect_until(ws, "error")[-1]["code"] == "not_started"

        task_id = client.post(
            "/api/tasks", json={"prompt": "Only pending task", "auto_start": True}
        ).json()["id"]
        wait_task(client, task_id, "awaiting_approval")

        # With exactly one task/pending approval in the database, voice still refuses to
        # guess: mutations need an explicit id or a selected session task.
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws)
            cancelled = run_ptt_transcript(ws, env, "cancel task")[-1]
            assert cancelled["ok"] is False and cancelled["error_code"] == "task_id_required"
            approved = run_ptt_transcript(ws, env, "approve")[-1]
            assert approved["ok"] is False and approved["error_code"] == "approval_id_required"
        current = client.get(f"/api/tasks/{task_id}").json()
        assert current["status"] == "awaiting_approval"
        assert current["pending_approval"] is not None

        # A context deleted mid-session is cleared (not reused) by the next command.
        context_task = client.post(
            "/api/tasks", json={"prompt": "Delete me mid-session", "auto_start": False}
        ).json()["id"]
        assert client.delete(f"/api/tasks/{context_task}").status_code == 200
        # Recreate a live task and point the session at it, then delete it.
        live_task = client.post(
            "/api/tasks", json={"prompt": "Transient context", "auto_start": False}
        ).json()["id"]
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, task_id=live_task)
            assert client.delete(f"/api/tasks/{live_task}").status_code == 200
            stale = run_ptt_transcript(ws, env, "pause task")[-1]
            assert stale["ok"] is False and stale["error_code"] == "task_id_required"
            assert stale["context_task_id"] is None
            # explicit id still works for another task
            started = run_ptt_transcript(ws, env, f"pause task {context_task}")[-1]
            assert started["ok"] is False and started["error_code"] == "task_not_found"


def test_voice_commands_use_task_approval_system(tmp_path: Path) -> None:
    with voice_app(tmp_path) as (client, env, stub, _browser, app):
        stub.set("risk", HIGH_RISK)
        stub.set("extract", EXTRACT_FINDING)

        # --- reject with reason via selected task context
        task_a = client.post(
            "/api/tasks", json={"prompt": "Sensitive task A", "auto_start": True}
        ).json()["id"]
        waiting_a = wait_task(client, task_a, "awaiting_approval")
        pending_a = waiting_a["pending_approval"]
        assert pending_a is not None
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws, task_id=task_a)
            events = run_ptt_transcript(ws, env, "reject because it looks risky")
            result = events[-1]
            assert result["ok"] is True and result["intent"] == "reject"
            assert result["approval_id"] == pending_a["id"]
            assert result["approval"]["status"] == "rejected"
            assert result["approval"]["reason"] == "it looks risky"
            cancelled = wait_task(client, task_a, "cancelled")
            assert cancelled["pending_approval"] is None
            assert "Rejected by the user" in (cancelled["error"] or "")

        # --- approve via explicit approval id
        task_b = client.post(
            "/api/tasks", json={"prompt": "Sensitive task B", "auto_start": True}
        ).json()["id"]
        waiting_b = wait_task(client, task_b, "awaiting_approval")
        pending_b = waiting_b["pending_approval"]
        assert pending_b is not None
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws)
            events = run_ptt_transcript(ws, env, f"approve {pending_b['id']} because ok")
            result = events[-1]
            assert result["ok"] is True and result["intent"] == "approve"
            assert result["approval_id"] == pending_b["id"]
            assert result["approval"]["status"] == "approved"
            assert result["approval"]["reason"] == "ok"
            assert result["task_id"] == task_b
            wait_task(client, task_b, "completed")

        approvals = client.get(f"/api/tasks/{task_b}/approvals").json()["approvals"]
        assert len(approvals) == 1
        assert approvals[0]["status"] == "approved"
        assert approvals[0]["decided_by"] == "user"
        with app.state.session_factory() as session:
            actions = list(session.scalars(select(AuditLog.action)))
            assert "approval.decide" in actions
            assert "voice.command" in actions

        # pending approval for another task can be resolved by task-id shorthand
        task_c = client.post(
            "/api/tasks", json={"prompt": "Sensitive task C", "auto_start": True}
        ).json()["id"]
        wait_task(client, task_c, "awaiting_approval")
        with client.websocket_connect("/api/voice/ws") as ws:
            start_session(ws)
            events = run_ptt_transcript(ws, env, f"approve task {task_c}")
            result = events[-1]
            assert result["ok"] is True and result["intent"] == "approve"
            assert result["task_id"] == task_c
            wait_task(client, task_c, "completed")
