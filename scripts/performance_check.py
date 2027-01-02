"""Phase 9 performance probe against the real backend, real Rust engine and real Chromium.

Measures (with a deterministic local NIM stub and local fixture website, no external network):

* `/api/health` latency distribution over sequential requests.
* Full research task latency on a small fixture page: one warm-up task (reported separately)
  followed by three measured runs.
* A large-page run (300 KB of visible text): latency, bounded extracted text length
  (`task_page_text_limit`) and bounded extraction prompt (tail sentinel absent).
* Live browser navigation latency plus screenshot byte size and PNG dimensions.
* Process-tree RSS (backend + engine + browser children) before and after the runs.

Explicit generous smoke bounds (documented in the output JSON) fail the probe on gross
regressions: warm health p50 <= 50 ms / p95 <= 150 ms, small-task median <= 2000 ms,
large-page task <= 4000 ms, live navigate <= 3000 ms, RSS delta <= 2500 MB, plus the
large-page/prompt/screenshot content bounds.

Usage:

    python scripts/performance_check.py [--output results.json] [--health-samples 40]

Exits 0 when every bound holds, 1 on a failed bound or missing engine/Chromium.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import shutil
import statistics
import struct
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import httpx  # noqa: E402
import psutil  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from meridian.main import create_app  # noqa: E402
from tests.conftest import make_settings  # noqa: E402
from tests.fakes import TEST_API_KEY, NimStub  # noqa: E402

EVIDENCE_SENTENCE = "The capital of Testland is Fixture City. This sentence is present in the rendered DOM."

# Generous regression-smoke ceilings (not hardware-independent SLOs).
PERF_BOUNDS = {
    "health_p50_ms": 50.0,
    "health_p95_ms": 150.0,
    "small_task_median_ms": 2000.0,
    "large_task_latency_ms": 4000.0,
    "live_navigate_ms": 3000.0,
    "rss_delta_after_tasks_mb": 2500.0,
}
SMALL_HTML = f"""<!doctype html>
<html><head><title>Perf Fixture Page</title></head>
<body><h1>Testland Research</h1><p>{EVIDENCE_SENTENCE}</p></body></html>"""

LARGE_FILLER_CHARS = 300_000
TAIL_SENTINEL = "TAIL_SENTINEL_SHOULD_NOT_REACH_THE_LLM"
LARGE_HTML = (
    "<!doctype html><html><head><title>Large Fixture Page</title></head><body>"
    "<h1>Large Page</h1>"
    f"<p>{EVIDENCE_SENTENCE}</p>"
    f"<p>{'filler text about nothing in particular. ' * (LARGE_FILLER_CHARS // 40)}</p>"
    f"<p>{TAIL_SENTINEL}</p>"
    "</body></html>"
)


class _FixtureSite:
    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        pages = {"/page": SMALL_HTML, "/large": LARGE_HTML}

        class Handler(BaseHTTPRequestHandler):
            def handle(self) -> None:
                try:
                    super().handle()
                except (ConnectionResetError, BrokenPipeError):
                    pass

            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                body = pages.get(self.path.split("?", 1)[0])
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                payload = body.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: object) -> None:
                return

        return Handler


@contextmanager
def _fixture_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureSite().make_handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile (deterministic, no interpolation)."""

    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _latency_ms(samples: list[float]) -> dict[str, float]:
    return {
        "count": len(samples),
        "min_ms": round(min(samples), 2),
        "mean_ms": round(statistics.fmean(samples), 2),
        "p50_ms": round(_percentile(samples, 0.50), 2),
        "p95_ms": round(_percentile(samples, 0.95), 2),
        "max_ms": round(max(samples), 2),
    }


def _tree_rss_mb(root_pid: int | None = None) -> float:
    try:
        root = psutil.Process(root_pid or os.getpid())
    except psutil.Error:
        return 0.0
    total = 0
    try:
        total += root.memory_info().rss
    except psutil.Error:
        pass
    for child in root.children(recursive=True):
        try:
            total += child.memory_info().rss
        except psutil.Error:
            continue
    return round(total / (1024 * 1024), 1)


def _png_dimensions(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("screenshot is not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _stub_for(stub: NimStub, page_url: str) -> None:
    stub.set("sites", {"sites": [{"url": page_url, "reason": "Performance fixture page"}]})
    stub.set(
        "extract",
        {
            "records": [
                {
                    "values": {"finding": "The capital of Testland is Fixture City."},
                    "evidence": [
                        {"field": "finding", "quote": EVIDENCE_SENTENCE, "confidence": 0.95}
                    ],
                }
            ]
        },
    )


def _wait_task(client: TestClient, task_id: str, timeout: float = 60.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        if response.status_code == 200:
            last = response.json()
            if last["status"] in {"completed", "failed", "cancelled"}:
                return last
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not finish within {timeout}s: {last}")


def _run_task(client: TestClient, prompt: str, title: str) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    created = client.post(
        "/api/tasks",
        json={"prompt": prompt, "title": title, "auto_start": True},
    )
    if created.status_code != 201:
        raise AssertionError(f"task creation failed: {created.status_code} {created.text}")
    task_id = created.json()["id"]
    task = _wait_task(client, task_id)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if task["status"] != "completed":
        raise AssertionError(f"task {task_id} did not complete: {task}")
    return task, elapsed_ms


def run_probe(health_samples: int) -> dict[str, Any]:
    data_dir = Path(tempfile.mkdtemp(prefix="meridian-perf-"))
    try:
        with _fixture_server() as site_url:
            settings = make_settings(
                data_dir,
                engine_allow_private_hosts=True,
                engine_start_timeout_seconds=30.0,
                nvidia_api_key=TEST_API_KEY,
                task_max_recovery_attempts=0,
            )
            if not settings.resolved_engine_bin.is_file():
                raise RuntimeError(f"engine binary not built at {settings.resolved_engine_bin}")
            stub = NimStub()
            _stub_for(stub, f"{site_url}/page")
            app = create_app(settings, nim_transport=httpx.MockTransport(stub.handle))
            with TestClient(app) as client:
                started = time.perf_counter()
                health_response = client.get("/api/health")
                health_cold_ms = (time.perf_counter() - started) * 1000.0
                if health_response.status_code != 200:
                    raise AssertionError(f"/api/health returned {health_response.status_code}")
                health = health_response.json()
                engine = health["services"]["engine"]
                if engine.get("status") != "ok":
                    raise RuntimeError(f"engine not running: {engine.get('detail')}")
                if not engine.get("browser", {}).get("found"):
                    raise RuntimeError("no Chromium-based browser installed on this machine")
                rss_baseline = _tree_rss_mb()

                # 1. Health endpoint latency over sequential requests.
                health_latencies: list[float] = []
                for _ in range(health_samples):
                    started = time.perf_counter()
                    response = client.get("/api/health")
                    elapsed = (time.perf_counter() - started) * 1000.0
                    if response.status_code != 200:
                        raise AssertionError(f"/api/health returned {response.status_code}")
                    health_latencies.append(elapsed)

                # 2. Small-page task latency: one warm-up task (pays lazy engine/browser
                # warm-up and is reported separately), then three measured runs.
                _stub_for(stub, f"{site_url}/page")
                warmup_task, warmup_ms = _run_task(
                    client,
                    "What is the capital of Testland?",
                    "Perf warm-up task",
                )
                if warmup_task["result"]["verified_count"] != 1:
                    raise AssertionError(
                        f"warm-up task verified_count={warmup_task['result']['verified_count']}"
                    )
                small_runs: list[float] = []
                for index in range(3):
                    _stub_for(stub, f"{site_url}/page")
                    task, elapsed_ms = _run_task(
                        client,
                        "What is the capital of Testland?",
                        f"Perf small task {index + 1}",
                    )
                    result = task["result"]
                    if result["verified_count"] != 1:
                        raise AssertionError(f"small task verified_count={result['verified_count']}")
                    small_runs.append(elapsed_ms)
                rss_after_small = _tree_rss_mb()

                # 3. Large-page task: bounded text length and bounded extraction prompt.
                stub.calls.clear()
                _stub_for(stub, f"{site_url}/large")
                large_task, large_elapsed_ms = _run_task(
                    client,
                    "Summarise the large fixture page",
                    "Perf large page task",
                )
                large_result = large_task["result"]
                if large_result["verified_count"] != 1:
                    raise AssertionError(f"large task verified_count={large_result['verified_count']}")
                large_source = next(s for s in large_result["sources"] if s["url"].endswith("/large"))
                extract_calls = stub.calls_for("extract")
                if not extract_calls:
                    raise AssertionError("no extract call recorded for large page")
                extract_prompt = extract_calls[0]["messages"][1]["content"]
                large_bounds = {
                    "page_text_limit_setting": settings.task_page_text_limit,
                    "source_text_length": large_source["text_length"],
                    "source_text_length_bounded": large_source["text_length"]
                    <= settings.task_page_text_limit,
                    "extract_prompt_chars": len(extract_prompt),
                    "extract_prompt_contains_evidence": EVIDENCE_SENTENCE in extract_prompt,
                    "extract_prompt_contains_tail_sentinel": TAIL_SENTINEL in extract_prompt,
                }
                if not large_bounds["source_text_length_bounded"]:
                    raise AssertionError(f"large page text not bounded: {large_bounds}")
                if not large_bounds["extract_prompt_contains_evidence"]:
                    raise AssertionError(f"large page evidence missing from prompt: {large_bounds}")
                if large_bounds["extract_prompt_contains_tail_sentinel"]:
                    raise AssertionError(f"large page tail reached the LLM prompt: {large_bounds}")
                if large_bounds["extract_prompt_chars"] > 25_000:
                    raise AssertionError(f"extraction prompt unexpectedly large: {large_bounds}")
                rss_after_large = _tree_rss_mb()

                # 4. Live browser navigation + screenshot (idle task, read-only navigation).
                idle = client.post(
                    "/api/tasks",
                    json={"prompt": "Idle task for live browser probe", "title": "Perf live browser", "auto_start": False},
                )
                if idle.status_code != 201:
                    raise AssertionError(f"idle task creation failed: {idle.status_code} {idle.text}")
                idle_id = idle.json()["id"]
                started = time.perf_counter()
                nav = client.post(
                    f"/api/tasks/{idle_id}/browser/navigate",
                    json={"url": f"{site_url}/page", "visible": False, "read_only": True},
                )
                navigate_ms = (time.perf_counter() - started) * 1000.0
                if nav.status_code != 200:
                    raise AssertionError(f"live navigate failed: {nav.status_code} {nav.text}")
                started = time.perf_counter()
                live = client.get(f"/api/tasks/{idle_id}/browser/live")
                live_ms = (time.perf_counter() - started) * 1000.0
                if live.status_code != 200:
                    raise AssertionError(f"live browser state failed: {live.status_code} {live.text}")
                live_data = live.json()
                screenshot = live_data.get("screenshot")
                if not screenshot or not screenshot.get("base64"):
                    raise AssertionError(
                        f"live screenshot missing: error={live_data.get('screenshot_error')}"
                    )
                decoded = base64.b64decode(screenshot["base64"])
                width, height = _png_dimensions(decoded)
                screenshot_info = {
                    "format": screenshot.get("format"),
                    "reported_bytes": screenshot.get("bytes"),
                    "decoded_bytes": len(decoded),
                    "width": width,
                    "height": height,
                    "url": live_data.get("url"),
                    "title": live_data.get("title"),
                    "navigate_ms": round(navigate_ms, 2),
                    "live_state_ms": round(live_ms, 2),
                }
                if len(decoded) < 1000 or width < 100 or height < 100:
                    raise AssertionError(f"screenshot looks empty: {screenshot_info}")

                health_stats = _latency_ms(health_latencies)
                small_median_ms = round(statistics.median(small_runs), 2)
                rss_delta_mb = round(rss_after_large - rss_baseline, 1)
                measured = {
                    "health_p50_ms": round(health_stats["p50_ms"], 2),
                    "health_p95_ms": round(health_stats["p95_ms"], 2),
                    "small_task_median_ms": small_median_ms,
                    "large_task_latency_ms": round(large_elapsed_ms, 2),
                    "live_navigate_ms": round(navigate_ms, 2),
                    "rss_delta_after_tasks_mb": rss_delta_mb,
                }
                bounds = {
                    name: {
                        "value": measured[name],
                        "max": limit,
                        "pass": measured[name] <= limit,
                    }
                    for name, limit in PERF_BOUNDS.items()
                }
                failed = [name for name, check in bounds.items() if not check["pass"]]
                if failed:
                    details = ", ".join(
                        f"{name}={measured[name]} > {PERF_BOUNDS[name]}" for name in failed
                    )
                    raise AssertionError(f"performance bounds failed: {details}")

                return {
                    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "environment": {
                        "python": sys.version.split()[0],
                        "platform": sys.platform,
                        "engine_binary": str(settings.resolved_engine_bin),
                    },
                    "health_latency": {
                        "cold_first_call_ms": round(health_cold_ms, 2),
                        **health_stats,
                    },
                    "small_task_latency": {
                        "warmup_ms": round(warmup_ms, 2),
                        "runs_ms": [round(value, 2) for value in small_runs],
                        "median_ms": small_median_ms,
                        "min_ms": round(min(small_runs), 2),
                        "max_ms": round(max(small_runs), 2),
                    },
                    "large_page_task": {
                        "latency_ms": round(large_elapsed_ms, 2),
                        **large_bounds,
                    },
                    "live_browser": screenshot_info,
                    "rss_mb": {
                        "baseline": rss_baseline,
                        "after_small_tasks": rss_after_small,
                        "after_large_task": rss_after_large,
                        "delta_after_tasks": rss_delta_mb,
                    },
                    "bounds": bounds,
                }
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Meridian Phase 9 performance probe")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--health-samples", type=int, default=40)
    args = parser.parse_args(argv)
    try:
        result = run_probe(args.health_samples)
    except Exception as exc:  # noqa: BLE001 - CLI reports failure honestly
        print(f"Performance probe FAILED: {exc}")
        return 1
    text = json.dumps(result, indent=2)
    print(text)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
