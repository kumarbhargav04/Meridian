from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meridian.core.config import Settings
from meridian.main import create_app


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    """Test settings: temp data dir, no .env, random engine port, no API key."""
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "engine_port": 0,
        "engine_autostart": True,
        "engine_start_timeout_seconds": 20.0,
        "log_level": "WARNING",
        "nvidia_api_key": None,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    return make_settings(tmp_path_factory.mktemp("meridian-session"))


@pytest.fixture(scope="session")
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def isolated_client(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client, tmp_path
