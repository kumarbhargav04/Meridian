from __future__ import annotations

from fastapi.testclient import TestClient


def test_health_reports_all_services_real_status(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()

    assert body["status"] == "ok"
    assert body["version"] == "0.1.0"
    assert body["services"]["python"]["status"] == "ok"
    assert body["services"]["database"]["status"] == "ok"
    assert body["services"]["database"]["dialect"] == "sqlite"

    engine = body["services"]["engine"]
    assert engine["status"] == "ok", engine
    assert engine["version"] == "0.1.0"
    assert engine["service"] == "meridian-engine"
    assert engine["url"].startswith("http://127.0.0.1:")
    assert isinstance(engine["pid"], int)

    assert body["services"]["nvidia_nim"]["status"] == "not_configured"
    assert body["services"]["nvidia_nim"]["model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"

    browsers = body["services"]["browsers"]["installed"]
    assert set(browsers) == {"chrome", "edge"}
    assert isinstance(browsers["chrome"]["found"], bool)


def test_health_never_exposes_secrets(client: TestClient) -> None:
    app = client.app
    token = app.state.engine.token  # type: ignore[attr-defined]
    raw = client.get("/api/health").text
    assert token not in raw
    assert "nvapi-" not in raw


def test_correlation_id_is_echoed_and_generated(client: TestClient) -> None:
    response = client.get("/api", headers={"X-Correlation-ID": "corr-test-123"})
    assert response.status_code == 200
    assert response.headers["X-Correlation-ID"] == "corr-test-123"

    other = client.get("/api")
    assert other.headers["X-Correlation-ID"]


def test_security_headers_are_applied(client: TestClient) -> None:
    response = client.get("/api")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Frame-Options"] == "DENY"
    csp = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "script-src 'self'" in csp


def test_cors_allows_configured_frontend_origin_only(client: TestClient) -> None:
    allowed = client.get("/api", headers={"Origin": "http://localhost:5173"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"

    denied = client.get("/api", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in denied.headers


def test_unknown_api_route_returns_json_404(client: TestClient) -> None:
    # Unknown /api/* paths must never fall through to the SPA HTML.
    response = client.get("/api/this-does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_built_frontend_is_served_when_present(client: TestClient) -> None:
    from meridian.core.config import REPO_ROOT

    dist = REPO_ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        return  # NOT TESTED condition: production build not present
    root = client.get("/")
    assert root.status_code == 200
    assert "<title>Meridian</title>" in root.text
    # Client-side routes return the SPA shell
    spa = client.get("/settings")
    assert spa.status_code == 200
    assert '<div id="root">' in spa.text
    # Path traversal outside dist is never served as a file
    for traversal_path in ("/%2e%2e/backend/meridian/main.py", "/..%2f..%2fbackend/meridian/main.py"):
        traversal = client.get(traversal_path)
        assert "def create_app" not in traversal.text
        if traversal.status_code == 200:
            assert '<div id="root">' in traversal.text  # SPA shell only, never the file
