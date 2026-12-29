from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from meridian.db.models import AuditLog, Setting


def test_settings_defaults_stealth_off_and_key_never_returned(client: TestClient) -> None:
    response = client.get("/api/settings")
    assert response.status_code == 200
    body = response.json()
    assert body["browser"] == {"default_engine": "chromium", "stealth_compatibility_mode": False}
    assert body["ai"]["configured"] is False
    assert body["ai"]["model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert "api_key" not in body["ai"]
    assert "nvapi-" not in response.text


def test_stealth_toggle_persists_and_is_audited(isolated_client: tuple[TestClient, Path]) -> None:
    client, _ = isolated_client
    response = client.patch("/api/settings/browser", json={"stealth_compatibility_mode": True})
    assert response.status_code == 200
    assert response.json()["browser"]["stealth_compatibility_mode"] is True

    # Persisted across reads and stored in DB
    assert client.get("/api/settings").json()["browser"]["stealth_compatibility_mode"] is True
    factory = client.app.state.session_factory  # type: ignore[attr-defined]
    with factory() as session:
        stored = session.get(Setting, "browser.stealth_compatibility_mode")
        assert stored is not None and stored.value_json is True
        audits = session.query(AuditLog).filter(AuditLog.action == "settings.browser.update").all()
        assert len(audits) == 1
        assert audits[0].details_redacted_json == {"stealth_compatibility_mode": True}

    # And can be turned back off
    off = client.patch("/api/settings/browser", json={"stealth_compatibility_mode": False})
    assert off.status_code == 200
    assert off.json()["browser"]["stealth_compatibility_mode"] is False


def test_stealth_toggle_rejects_invalid_payloads(isolated_client: tuple[TestClient, Path]) -> None:
    client, _ = isolated_client
    assert client.patch("/api/settings/browser", json={"stealth_compatibility_mode": "yes"}).status_code == 422
    assert client.patch("/api/settings/browser", json={}).status_code == 422
    assert (
        client.patch(
            "/api/settings/browser",
            json={"stealth_compatibility_mode": True, "unexpected": 1},
        ).status_code
        == 422
    )


def test_settings_persist_across_app_restart(tmp_path: Path) -> None:
    from meridian.main import create_app
    from tests.conftest import make_settings

    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        assert first.patch("/api/settings/browser", json={"stealth_compatibility_mode": True}).status_code == 200

    with TestClient(create_app(settings)) as second:
        body = second.get("/api/settings").json()
        assert body["browser"]["stealth_compatibility_mode"] is True
