"""Safe, rate-limit-respecting benchmark script for NVIDIA NIM general-purpose LLMs.

Usage (from repo root, with NVIDIA_API_KEY set in `.env` or environment):
    python scripts/benchmark_nim_models.py --list
    python scripts/benchmark_nim_models.py
    python scripts/benchmark_nim_models.py --models meta/llama-3.3-70b-instruct nvidia/nemotron-3.5-lightning-30b-a3b

Design notes:
- Never prints or logs NVIDIA_API_KEY.
- Sends at most ONE small JSON request per model, spaced by `--min-interval` seconds
  (default 2.5s = 24 RPM) to stay safely under 32-40 RPM free-tier limits.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from meridian.core.config import get_settings  # noqa: E402

DEFAULT_CANDIDATES = [
    "meta/llama-3.3-70b-instruct",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "deepseek-ai/deepseek-r1-distill-qwen-32b",
    "qwen/qwen2.5-72b-instruct",
    "nvidia/llama-3.1-nemotron-70b-instruct",
]

TEST_MESSAGES = [
    {
        "role": "system",
        "content": "Respond with ONLY a valid JSON object matching {\"ok\": true, \"sum\": 4}. No prose.",
    },
    {"role": "user", "content": "Compute 2 + 2 and return the JSON object."},
]


def _check_json(text: str) -> bool:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        stripped = "\n".join(lines[1:-1] if len(lines) >= 3 else lines).strip()
    try:
        parsed = json.loads(stripped)
        return isinstance(parsed, dict) and parsed.get("ok") is True and parsed.get("sum") == 4
    except (ValueError, TypeError):
        return False


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def list_models(base_url: str, api_key: str, timeout: float) -> list[str]:
    url = f"{base_url.rstrip('/')}/models"
    with httpx.Client(timeout=timeout) as client:
        resp = client.get(url, headers=_headers(api_key))
    resp.raise_for_status()
    data = resp.json().get("data", [])
    return sorted(str(item.get("id")) for item in data if isinstance(item, dict) and item.get("id"))


def probe_model(
    base_url: str,
    api_key: str,
    model: str,
    timeout: float,
) -> dict[str, object]:
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": TEST_MESSAGES,
        "temperature": 0.0,
        "max_tokens": 64,
        "stream": False,
    }
    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=_headers(api_key), json=payload)
        latency_ms = int((time.perf_counter() - started) * 1000)
    except httpx.TimeoutException:
        return {"model": model, "status": "TIMEOUT", "latency_ms": int(timeout * 1000), "json_ok": False, "tokens": "-", "note": f">{timeout:g}s"}
    except httpx.HTTPError as exc:
        return {"model": model, "status": "NET_ERR", "latency_ms": int((time.perf_counter() - started) * 1000), "json_ok": False, "tokens": "-", "note": exc.__class__.__name__}

    if resp.status_code != 200:
        note = ""
        try:
            err = resp.json().get("error", {})
            if isinstance(err, dict):
                note = str(err.get("message") or "")[:60]
        except Exception:
            note = resp.text[:60].replace("\n", " ")
        return {"model": model, "status": f"HTTP {resp.status_code}", "latency_ms": latency_ms, "json_ok": False, "tokens": "-", "note": note}

    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        tokens = usage.get("total_tokens", "-") if isinstance(usage, dict) else "-"
        json_ok = isinstance(content, str) and _check_json(content)
        note = content.strip().replace("\n", " ")[:48] if isinstance(content, str) else "empty"
        return {"model": model, "status": "OK", "latency_ms": latency_ms, "json_ok": json_ok, "tokens": tokens, "note": note}
    except (ValueError, KeyError, IndexError, TypeError):
        return {"model": model, "status": "BAD_ENV", "latency_ms": latency_ms, "json_ok": False, "tokens": "-", "note": "malformed response"}


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely benchmark NVIDIA NIM models under RPM limits.")
    parser.add_argument("--list", action="store_true", help="List available model IDs from /v1/models and exit.")
    parser.add_argument("--models", nargs="+", default=DEFAULT_CANDIDATES, help="Model IDs to benchmark.")
    parser.add_argument("--min-interval", type=float, default=2.5, help="Minimum seconds between requests (default 2.5s = 24 RPM).")
    parser.add_argument("--timeout", type=float, default=30.0, help="Per-request timeout in seconds.")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.nvidia_configured:
        print("BLOCKED: NVIDIA_API_KEY is not configured. Copy .env.example to .env and set NVIDIA_API_KEY first.")
        return 2

    api_key = settings.nvidia_api_key.get_secret_value().strip()  # type: ignore[union-attr]
    base_url = settings.nvidia_base_url

    if args.list:
        try:
            ids = list_models(base_url, api_key, args.timeout)
        except Exception as exc:
            print(f"ERROR listing models: {exc.__class__.__name__}: {exc}")
            return 1
        print(f"Available models ({len(ids)}):")
        for mid in ids:
            print(f"  - {mid}")
        return 0

    print(f"Probing {len(args.models)} model(s) at <= {60.0 / max(args.min_interval, 0.1):.1f} RPM (min_interval={args.min_interval}s)...")
    print(f"{'MODEL':<44} {'STATUS':<10} {'LATENCY':>8} {'JSON':>6} {'TOKENS':>7}  NOTE")
    print("-" * 110)

    results = []
    for i, model in enumerate(args.models):
        if i > 0:
            time.sleep(max(0.0, args.min_interval))
        row = probe_model(base_url, api_key, model, args.timeout)
        results.append(row)
        print(
            f"{str(row['model']):<44} {str(row['status']):<10} {str(row['latency_ms']) + ' ms':>8} "
            f"{('YES' if row['json_ok'] else 'NO'):>6} {str(row['tokens']):>7}  {row['note']}"
        )

    ok_json = [r for r in results if r["status"] == "OK" and r["json_ok"]]
    if ok_json:
        best = min(ok_json, key=lambda r: int(r["latency_ms"]))
        print(f"\nFastest working JSON-valid model: {best['model']} ({best['latency_ms']} ms)")
    else:
        print("\nNo model returned both HTTP 200 and valid JSON. Run with --list to check live model IDs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
