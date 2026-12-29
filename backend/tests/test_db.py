from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect, text

from meridian.db.audit import write_audit
from meridian.db.models import Task, TaskEvent
from meridian.db.session import build_engine, build_session_factory, run_migrations
from tests.conftest import make_settings


def test_migrations_create_phase1_tables_and_pragmas(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    run_migrations(settings)
    engine = build_engine(settings.sqlalchemy_url)
    try:
        names = set(inspect(engine).get_table_names())
        assert {"tasks", "task_events", "audit_logs", "settings", "alembic_version"} <= names
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
            assert conn.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
    finally:
        engine.dispose()


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    run_migrations(settings)
    run_migrations(settings)  # second run must be a no-op
    assert (settings.data_dir / "meridian.db").is_file()


def test_task_event_relationship_and_cascade(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    run_migrations(settings)
    engine = build_engine(settings.sqlalchemy_url)
    factory = build_session_factory(engine)
    try:
        with factory() as session:
            task = Task(id="t-1", title="Example", prompt="Research something")
            task.events.append(TaskEvent(seq=1, type="task_created", payload_json={"ok": True}))
            session.add(task)
            session.commit()

        with factory() as session:
            loaded = session.get(Task, "t-1")
            assert loaded is not None
            assert [e.seq for e in loaded.events] == [1]
            session.delete(loaded)
            session.commit()

        with factory() as session:
            assert session.get(Task, "t-1") is None
            count = session.execute(text("SELECT COUNT(*) FROM task_events")).scalar()
            assert count == 0
    finally:
        engine.dispose()


def test_audit_log_redacts_details_before_saving(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    run_migrations(settings)
    engine = build_engine(settings.sqlalchemy_url)
    factory = build_session_factory(engine)
    try:
        with factory() as session:
            write_audit(
                session,
                actor="tester",
                action="settings.browser.update",
                details={"api_key": "nvapi-SHOULDNOTPERSIST", "note": "token=abc123456"},
            )
            session.commit()
            row = session.execute(text("SELECT details_redacted_json FROM audit_logs")).scalar_one()
            assert "SHOULDNOTPERSIST" not in row
            assert "abc123456" not in row
            assert "***REDACTED***" in row
    finally:
        engine.dispose()
