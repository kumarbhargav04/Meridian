from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from meridian.core.config import REPO_ROOT, Settings


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_defaults_are_local_and_safe() -> None:
    s = _settings()
    assert s.app_name == "Meridian"
    assert s.backend_host == "127.0.0.1"
    assert s.engine_host == "127.0.0.1"
    assert s.engine_autostart is True
    assert s.origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
    assert s.resolved_engine_bin.name in ("meridian-engine", "meridian-engine.exe")
    assert "engine" in s.resolved_engine_bin.parts
    assert s.data_dir == REPO_ROOT / "data"
    assert s.sqlalchemy_url.startswith("sqlite:///")
    assert s.sqlalchemy_url.endswith("meridian.db")


def test_database_url_override(tmp_path: Path) -> None:
    s = _settings(database_url=f"sqlite:///{(tmp_path / 'custom.db').as_posix()}")
    assert s.sqlalchemy_url == f"sqlite:///{(tmp_path / 'custom.db').as_posix()}"


def test_nvidia_key_is_secret_and_blank_is_not_configured() -> None:
    assert _settings().nvidia_configured is False
    assert _settings(nvidia_api_key="").nvidia_configured is False
    assert _settings(nvidia_api_key="   ").nvidia_configured is False
    configured = _settings(nvidia_api_key=SecretStr("nvapi-test-key-value"))
    assert configured.nvidia_configured is True
    # Secret value must not appear in repr/str of settings.
    assert "nvapi-test-key-value" not in repr(configured)


def test_fallbacks_default_empty_and_parse_csv() -> None:
    assert _settings().nvidia_fallbacks == []
    s = _settings(nvidia_model_fallbacks="nvidia/model-a, nvidia/model-b ,")
    assert s.nvidia_fallbacks == ["nvidia/model-a", "nvidia/model-b"]


def test_invalid_port_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _settings(backend_port=70000)
    with pytest.raises(ValidationError):
        _settings(engine_port=-1)
