"""Phase 9 secret-scan tests: repository clean, planted secrets detected, CLI exit codes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from meridian.core.config import REPO_ROOT

SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import secret_scan  # noqa: E402


def test_repository_secret_scan_is_clean() -> None:
    report = secret_scan.scan_repository(REPO_ROOT, env_secrets={})
    assert report["findings"] == []
    assert report["files_scanned"] >= 100
    assert report["listed_files"] > 0
    # The real environment-secret path returns a report too (no configured value may leak).
    env_report = secret_scan.scan_repository(REPO_ROOT)
    assert env_report["findings"] == []
    assert env_report["files_scanned"] == report["files_scanned"]


def test_scanner_detects_planted_secret_shapes_and_env_values() -> None:
    # Constructed at runtime so no real-looking secret is stored in the repository.
    fake_nvapi = "nvapi-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
    fake_private_key = "-----BEGIN " + "PRIVATE KEY-----\nMIIE..."
    fake_ghp = "ghp_" + "a" * 36
    fake_gitlab = "glpat-" + "b" * 20
    fake_google = "AIza" + "C" * 35
    fake_npm = "npm_" + "d" * 36
    text = "\n".join(
        [
            "safe line",
            f"key = {fake_nvapi}",
            fake_private_key,
            f"token: {fake_ghp}",
            fake_gitlab,
            fake_google,
            fake_npm,
            "env value: super-secret-value-123",
        ]
    )
    findings = secret_scan.scan_content(
        "sample.txt", text, env_secrets={"NVIDIA_API_KEY": "super-secret-value-123"}
    )
    kinds = {finding.kind for finding in findings}
    assert "nvidia_api_key" in kinds
    assert "private_key" in kinds
    assert "github_pat" in kinds
    assert "gitlab_pat" in kinds
    assert "google_api_key" in kinds
    assert "npm_token" in kinds
    assert "env:NVIDIA_API_KEY" in kinds
    # The allowed test fixture key shape is not flagged as a real credential.
    assert secret_scan.scan_content("fixture.txt", "nvapi-test-only-key-0000000000000000") == []
    # A tracked .env file is itself a finding; templates/examples are allowed.
    assert secret_scan._is_tracked_env_file(".env")
    assert secret_scan._is_tracked_env_file("backend/.env.local")
    assert not secret_scan._is_tracked_env_file(".env.example")
    assert not secret_scan._is_tracked_env_file(".env.template")
    assert not secret_scan._is_tracked_env_file("backend/.env.test.example")
    assert not secret_scan._is_tracked_env_file(".env.sample")


def _git(cwd: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_repository_scan_covers_untracked_files_and_fails_via_cli(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "scan-test@example.invalid")
    _git(tmp_path, "config", "user.name", "Scan Test")
    (tmp_path / "clean.txt").write_text("nothing sensitive here\n", encoding="utf-8")
    _git(tmp_path, "add", "clean.txt")
    _git(tmp_path, "commit", "-q", "-m", "init")

    # An untracked, non-ignored file with a planted credential must be found.
    planted = tmp_path / "new_untracked.py"
    planted.write_text("token = '" + "ghp_" + "z" * 36 + "'\n", encoding="utf-8")
    report = secret_scan.scan_repository(tmp_path, env_secrets={})
    assert [f["path"] for f in report["findings"]] == ["new_untracked.py"]
    assert report["findings"][0]["kind"] == "github_pat"
    # Exercise the real CLI as a subprocess: findings must exit 1 with a FAILED message.
    cli = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "secret_scan.py"), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli.returncode == 1, cli.stdout + cli.stderr
    assert "Secret scan FAILED" in cli.stdout
    assert "new_untracked.py" in cli.stdout

    # A tracked .env file is reported; an env template is not.
    planted.unlink()
    (tmp_path / ".env").write_text("NVIDIA_API_KEY=\n", encoding="utf-8")
    _git(tmp_path, "add", ".env")
    report = secret_scan.scan_repository(tmp_path, env_secrets={})
    assert any(f["kind"] == "tracked_env_file" for f in report["findings"])
    _git(tmp_path, "rm", "-q", "--cached", ".env")
    (tmp_path / ".env").unlink()
    (tmp_path / ".env.example").write_text("NVIDIA_API_KEY=\n", encoding="utf-8")
    _git(tmp_path, "add", ".env.example")
    _git(tmp_path, "commit", "-q", "-m", "template")
    assert secret_scan.scan_repository(tmp_path, env_secrets={})["findings"] == []
