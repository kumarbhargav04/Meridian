"""Small security helpers (constant-time comparisons, token generation, loopback checks)."""

from __future__ import annotations

import hmac
import ipaddress
import secrets


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two strings without leaking timing information."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def generate_engine_token() -> str:
    """Create a high-entropy per-launch token for the local Rust engine."""
    return secrets.token_urlsafe(32)


def is_loopback_host(host: str) -> bool:
    """True when `host` is localhost or a loopback IP address."""
    candidate = host.strip().strip("[]").lower()
    if candidate == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False
