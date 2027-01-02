from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian.engine_client.client import EngineClient, EngineUnavailable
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


async def test_supervisor_caches_pooled_clients_per_loop_and_timeout(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, engine_autostart=False)
    supervisor = EngineSupervisor(settings)
    supervisor._url = "http://127.0.0.1:9"  # type: ignore[attr-defined]
    first = supervisor.build_client(default_timeout=5.0)
    second = supervisor.build_client(default_timeout=5.0)
    other_timeout = supervisor.build_client(default_timeout=30.0)
    assert first is second
    assert first is not other_timeout
    assert len(supervisor._clients) == 2  # type: ignore[attr-defined]
    await supervisor._close_clients()  # type: ignore[attr-defined]
    assert supervisor._clients == {}  # type: ignore[attr-defined]


async def test_engine_client_reuses_http_pool_within_a_loop() -> None:
    client = EngineClient("http://127.0.0.1:9", "token")
    first = client._http_client()
    second = client._http_client()
    assert first is second
    await client.aclose()
    assert client._http is None


async def test_request_error_does_not_close_shared_pool_for_concurrent_requests() -> None:
    """A timed-out request must not tear down the pool used by another in-flight request."""

    slow_started = asyncio.Event()
    fast_started = asyncio.Event()
    allow_slow_error = asyncio.Event()
    allow_fast_finish = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/slow":
            slow_started.set()
            await allow_slow_error.wait()
            raise httpx.ReadTimeout("simulated timeout", request=request)
        fast_started.set()
        await allow_fast_finish.wait()
        return httpx.Response(200, json={"ok": True})

    client = EngineClient("http://engine.test", "token")
    pool = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client._http = pool
    client._http_loop = asyncio.get_running_loop()
    try:
        slow_task = asyncio.create_task(client._request("GET", "/slow"))
        await slow_started.wait()
        fast_task = asyncio.create_task(client._request("GET", "/fast"))
        await fast_started.wait()
        allow_slow_error.set()
        with pytest.raises(EngineUnavailable):
            await slow_task
        # The shared pool must remain the same live client for the concurrent request.
        assert client._http is pool
        allow_fast_finish.set()
        assert await fast_task == {"ok": True}
        assert client._http is pool
    finally:
        await client.aclose()
        assert client._http is None
