"""Lifecycle management for the local Rust engine child process.

The supervisor:
- generates a fresh per-launch auth token,
- picks a free loopback port when `ENGINE_PORT=0`,
- spawns `meridian-engine` with the token only in its environment,
- waits for a real authenticated health response,
- captures engine stderr/stdout into structured logs,
- terminates the process on shutdown.
"""

from __future__ import annotations

import asyncio
import os
import socket
import time
from collections import deque
from typing import Any

from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.core.redaction import redact
from meridian.core.security import generate_engine_token, is_loopback_host
from meridian.engine_client.client import EngineClient, EngineError

logger = get_logger(__name__)


class EngineStartError(Exception):
    """Raised when the engine process cannot be started or fails its health check."""


def _find_free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


class EngineSupervisor:
    def __init__(self, settings: Settings) -> None:
        if not is_loopback_host(settings.engine_host):
            raise ValueError("ENGINE_HOST must be a loopback address (e.g. 127.0.0.1)")
        self._settings = settings
        self._token = generate_engine_token()
        self._process: asyncio.subprocess.Process | None = None
        self._url: str | None = None
        self._port: int | None = None
        self._last_error: str | None = None
        self._stopping = False
        self._output_task: asyncio.Task[None] | None = None
        self._recent_output: deque[str] = deque(maxlen=20)
        # One pooled EngineClient per (event loop, default timeout) so loopback calls
        # reuse keep-alive connections instead of reconnecting on every request.
        self._clients: dict[tuple[asyncio.AbstractEventLoop, float], EngineClient] = {}

    # --- properties ---
    @property
    def url(self) -> str | None:
        return self._url

    @property
    def token(self) -> str:
        return self._token

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process is not None else None

    def build_client(self, *, default_timeout: float = 5.0) -> EngineClient:
        if self._url is None:
            raise EngineStartError("engine has not been started")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return EngineClient(self._url, self._token, default_timeout=default_timeout)
        key = (loop, float(default_timeout))
        client = self._clients.get(key)
        if client is None:
            # Drop entries for closed loops so test suites creating many app instances
            # do not accumulate stale clients.
            for stale_key in [k for k, c in self._clients.items() if k[0].is_closed()]:
                self._clients.pop(stale_key, None)
            client = EngineClient(self._url, self._token, default_timeout=default_timeout)
            self._clients[key] = client
        return client

    async def _close_clients(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            await client.aclose()

    # --- lifecycle ---
    async def start(self) -> None:
        await self._close_clients()
        if not self._settings.engine_autostart:
            self._last_error = "engine autostart is disabled (ENGINE_AUTOSTART=false)"
            logger.info("engine_autostart_disabled")
            return

        binary = self._settings.resolved_engine_bin
        if not binary.is_file():
            self._last_error = (
                f"engine binary not found at {binary}. Build it with: cargo build --manifest-path engine/Cargo.toml"
            )
            raise EngineStartError(self._last_error)

        host = self._settings.engine_host
        port = self._settings.engine_port or _find_free_port(host)
        self._port = port
        self._url = f"http://{host}:{port}"

        env = os.environ.copy()
        env["MERIDIAN_ENGINE_TOKEN"] = self._token
        env["MERIDIAN_ENGINE_HOST"] = host
        env["MERIDIAN_ENGINE_PORT"] = str(port)
        if self._settings.engine_allow_private_hosts:
            env["MERIDIAN_ENGINE_ALLOW_PRIVATE_HOSTS"] = "1"
        else:
            env.pop("MERIDIAN_ENGINE_ALLOW_PRIVATE_HOSTS", None)
        env.setdefault("RUST_LOG", "info")

        self._stopping = False
        try:
            self._process = await asyncio.create_subprocess_exec(
                str(binary),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
            )
        except OSError as exc:
            self._last_error = f"failed to spawn engine process: {exc}"
            raise EngineStartError(self._last_error) from exc

        self._output_task = asyncio.create_task(self._pump_output())
        client = self.build_client(default_timeout=2.0)
        deadline = time.monotonic() + self._settings.engine_start_timeout_seconds
        last_error = "no response"
        while time.monotonic() < deadline:
            if self._process.returncode is not None:
                break
            try:
                await client.health(timeout=1.5)
                logger.info("engine_started", extra=log_extra(pid=self._process.pid, url=self._url))
                self._last_error = None
                return
            except EngineError as exc:
                last_error = str(exc)
                await asyncio.sleep(0.15)

        tail = " | ".join(self._recent_output)[-500:]
        await self._terminate()
        self._last_error = redact(f"engine failed health check: {last_error}; output: {tail}")
        raise EngineStartError(self._last_error)

    async def stop(self) -> None:
        self._stopping = True
        await self._terminate()
        if self._output_task is not None:
            # Give the output pump a moment to drain the final lines before cancelling,
            # otherwise shutdown log lines are lost.
            try:
                await asyncio.wait_for(asyncio.shield(self._output_task), timeout=1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            except Exception:  # noqa: BLE001 - never let log pump errors break shutdown
                pass
            if not self._output_task.done():
                self._output_task.cancel()
                try:
                    await self._output_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            self._output_task = None

    async def _terminate(self) -> None:
        proc = self._process
        if proc is None:
            return
        if proc.returncode is None:
            # Ask the engine to shut down gracefully first so it closes browser
            # sessions and child browsers. Fall back to terminate/kill.
            if self._url is not None:
                try:
                    await asyncio.wait_for(
                        self.build_client(default_timeout=2.0).shutdown(timeout=2.0),
                        timeout=2.5,
                    )
                    await asyncio.wait_for(proc.wait(), timeout=8.0)
                except (EngineError, asyncio.TimeoutError, ProcessLookupError):
                    pass
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except ProcessLookupError:
                    pass
                except asyncio.TimeoutError:
                    try:
                        proc.kill()
                        await proc.wait()
                    except ProcessLookupError:
                        pass
        logger.info("engine_stopped", extra=log_extra(pid=proc.pid))
        self._process = None
        self._url = None
        await self._close_clients()

    async def _pump_output(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            return
        try:
            while True:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break
                line = redact(line_bytes.decode("utf-8", errors="replace").rstrip())
                if line:
                    self._recent_output.append(line)
                    logger.info("engine_output", extra=log_extra(line=line))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never let log pump crash the app
            logger.warning("engine_output_pump_failed", extra=log_extra(error=str(exc)))

    # --- status ---
    async def health(self) -> dict[str, Any]:
        """Perform a live, authenticated health check of the engine."""
        if self._process is None or self._url is None:
            state = "disabled" if not self._settings.engine_autostart else "unavailable"
            return {"status": state, "detail": self._last_error or "engine is not running"}
        if self._process.returncode is not None:
            return {
                "status": "unavailable",
                "detail": f"engine process exited with code {self._process.returncode}",
            }
        try:
            data = await self.build_client(default_timeout=3.0).health(timeout=3.0)
        except EngineError as exc:
            return {"status": "unavailable", "detail": redact(str(exc))}
        return {
            "status": "ok",
            "version": data.get("version"),
            "service": data.get("service"),
            "uptime_seconds": data.get("uptime_seconds"),
            "capabilities": data.get("capabilities", []),
            "sessions_open": data.get("sessions_open"),
            "browser": data.get("browser", {}),
            "url": self._url,
            "pid": self.pid,
        }
