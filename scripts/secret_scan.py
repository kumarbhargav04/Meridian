"""Phase 9 secret scan: inspect repository files for leaked credentials.

Run from the repository root:

    python scripts/secret_scan.py

Scans files listed by `git ls-files --cached --others --exclude-standard` (tracked files plus
new untracked files that are not gitignored, so new work is covered before commit; falls back
to a filesystem walk when git is not available). Flags common real-credential shapes and any
literal value of the secret-bearing environment variables currently configured on this
machine, and fails if a `.env` file is present (`.env.example` / `.env.template` / `.env.*.example`
/ `.env.sample` templates are allowed). Exit code 0 = clean, 1 = findings.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SECRET_ENV_KEYS = ("NVIDIA_API_KEY", "GITHUB_TOKEN", "X_BEARER_TOKEN")

# Patterns are assembled from pieces so this scanner's own source never matches itself.
_RAW_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "nvidia_api_key",
        r"nvapi-(?!test|example|dummy|placeholder)[A-Za-z0-9_-]{24,}",
    ),
    (
        "private_key",
        "-----BEGIN " + r"(?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    ),
    ("github_pat", r"ghp_[A-Za-z0-9]{36}"),
    ("github_fine_grained_pat", r"github_pat_[A-Za-z0-9_]{30,}"),
    ("gitlab_pat", r"glpat-[A-Za-z0-9_-]{20,}"),
    ("slack_token", r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    ("aws_access_key", r"AKIA[0-9A-Z]{16}"),
    ("google_api_key", r"AIza[0-9A-Za-z_-]{35}"),
    ("npm_token", r"npm_[A-Za-z0-9]{36}"),
)

_COMPILED = tuple((name, re.compile(pattern)) for name, pattern in _RAW_PATTERNS)


@dataclass
class Finding:
    path: str
    line: int
    kind: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def scan_content(rel_path: str, text: str, *, env_secrets: dict[str, str] | None = None) -> list[Finding]:
    """Return findings for one text blob (pure function, used by tests and the CLI)."""

    findings: list[Finding] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for name, regex in _COMPILED:
            if regex.search(line):
                findings.append(Finding(rel_path, line_no, name))
        for env_key, value in (env_secrets or {}).items():
            if value and len(value) >= 8 and value in line:
                findings.append(Finding(rel_path, line_no, f"env:{env_key}"))
    return findings


def _env_secrets() -> dict[str, str]:
    secrets: dict[str, str] = {}
    for key in SECRET_ENV_KEYS:
        value = (os.environ.get(key) or "").strip()
        if value:
            secrets[key] = value
    return secrets


def _listed_files(repo_root: Path) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=repo_root,
            capture_output=True,
            check=True,
        )
        entries = [item for item in result.stdout.decode("utf-8", errors="replace").split("\0") if item]
        return sorted(entries)
    except (OSError, subprocess.CalledProcessError):
        ignored = {".git", "node_modules", "data", "dist", "target", ".venv", "venv", "exports", "logs"}
        files: list[str] = []
        for path in repo_root.rglob("*"):
            if not path.is_file():
                continue
            if any(part in ignored or part.startswith(".pytest_cache") for part in path.parts):
                continue
            files.append(path.relative_to(repo_root).as_posix())
        return sorted(files)


_ALLOWED_ENV_TEMPLATES = (".env.example", ".env.template", ".env.sample")


def _is_tracked_env_file(rel_path: str) -> bool:
    name = Path(rel_path).name
    if name in _ALLOWED_ENV_TEMPLATES:
        return False
    if name.startswith(".env.") and name.endswith((".example", ".template", ".sample")):
        return False
    return name == ".env" or name.startswith(".env.")


def scan_repository(repo_root: Path, *, env_secrets: dict[str, str] | None = None) -> dict[str, Any]:
    """Scan every listed text file (tracked + untracked non-ignored) and return a report."""

    secrets = _env_secrets() if env_secrets is None else env_secrets
    files = _listed_files(repo_root)
    findings: list[Finding] = []
    scanned = 0
    for rel_path in files:
        if _is_tracked_env_file(rel_path):
            findings.append(Finding(rel_path, 1, "tracked_env_file"))
            continue
        path = repo_root / rel_path
        try:
            if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue  # binary file
        scanned += 1
        text = raw.decode("utf-8", errors="replace")
        findings.extend(scan_content(rel_path, text, env_secrets=secrets))
    return {
        "repo_root": str(repo_root),
        "listed_files": len(files),
        "files_scanned": scanned,
        "findings": [finding.as_dict() for finding in findings],
    }


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(argv[0]).resolve() if argv else Path(__file__).resolve().parents[1]
    report = scan_repository(repo_root)
    if report["findings"]:
        print(
            f"Secret scan FAILED: {len(report['findings'])} finding(s) across "
            f"{report['files_scanned']} listed text files:"
        )
        for item in report["findings"]:
            print(f"  {item['path']}:{item['line']} [{item['kind']}]")
        return 1
    print(
        f"Secret scan clean: {report['files_scanned']} listed text files scanned "
        f"({report['listed_files']} listed entries), 0 findings."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
