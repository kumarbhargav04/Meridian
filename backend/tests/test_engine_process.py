from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian.engine_client.process import EngineSupervisor
from meridian.main import create_app
from tests.conftest import make_settings


def test_engine_rejects_missing_and_wrong_token(client: TestClient) -> None:
    url = client.app.state.engine.url  # type: ignore[attr-defined]
    assert url is not None
    with httpx.Client(timeout=5.0) as http:
        assert http.get(f"{url}/v1/health").status_code == 401
        wrong = http.get(f"{url}/v1/health", headers={"X-Meridian-Token": "wrong-token-000000"})
        assert wrong.status_code == 401
        assert wrong.json()["error"]["code"] == "unauthorized"
        ok = http.get(f"{url}/v1/health", headers={"X-Meridian-Token": client.app.state.engine.token})  # type: ignore[attr-defined]
        assert ok.status_code == 200
        assert ok.json()["status"] == "ok"


def test_missing_engine_binary_reports_degraded_without_crashing(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, engine_bin=tmp_path / "does-not-exist.exe")
    with TestClient(create_app(settings)) as client:
        body = client.get("/api/health").json()
        assert body["status"] == "degraded"
        assert body["services"]["engine"]["status"] == "unavailable"
        assert "not found" in body["services"]["engine"]["detail"]
        assert body["services"]["database"]["status"] == "ok"


def test_engine_autostart_disabled(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, engine_autostart=False)
    with TestClient(create_app(settings)) as client:
        body = client.get("/api/health").json()
        assert body["status"] == "degraded"
        assert body["services"]["engine"]["status"] == "disabled"


def test_supervisor_refuses_non_loopback_host(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, engine_host="0.0.0.0")
    with pytest.raises(ValueError, match="loopback"):
        EngineSupervisor(settings)


def test_engine_process_is_stopped_after_shutdown(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        pid = client.get("/api/health").json()["services"]["engine"]["pid"]
        assert isinstance(pid, int)
    # After lifespan shutdown the supervisor must no longer hold a running process.
    assert app.state.engine._process is None  # type: ignore[attr-defined]
