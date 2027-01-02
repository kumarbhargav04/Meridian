"""FastAPI application factory for the Meridian backend."""

from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from meridian.api import (
    routes_browser,
    routes_desktop,
    routes_exports,
    routes_health,
    routes_settings,
    routes_tasks,
    routes_voice,
)
from meridian.desktop.service import DesktopService
from meridian.reports.service import ExportService
from meridian.core.config import REPO_ROOT, Settings, get_settings
from meridian.core.logging import configure_logging, get_logger, log_context, log_extra
from meridian.core.redaction import redact
from meridian.db.session import build_engine, build_session_factory, run_migrations
from meridian.engine_client.process import EngineStartError, EngineSupervisor
from meridian.tasks.runner import TaskRunner
from meridian.voice.service import VoiceService, build_voice_service

logger = get_logger("meridian.http")

# Strict policy for the served single-page app (no inline scripts, no external origins).
SPA_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
_API_DOC_PATHS = ("/docs", "/redoc", "/openapi.json")


def _apply_security_headers(response, path: str) -> None:  # type: ignore[no-untyped-def]
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(self), geolocation=()")
    is_api_doc = any(path == p or path.startswith(p + "/") for p in _API_DOC_PATHS)
    if not is_api_doc:
        response.headers.setdefault("Content-Security-Policy", SPA_CSP)


def create_app(
    settings: Settings | None = None,
    *,
    nim_transport: object | None = None,
    browser_provider: object | None = None,
    research_transport: object | None = None,
    voice_backend: object | None = None,
    desktop_provider: object | None = None,
) -> FastAPI:
    """Build the FastAPI app.

    `nim_transport`, `browser_provider` and `research_transport` are test-only hooks
    injected into the task runner: an `httpx.AsyncBaseTransport` for deterministic NIM
    stub responses, an engine-client stand-in for API flow tests that do not need to
    launch Chrome, and an `httpx.AsyncBaseTransport` for deterministic source-adapter
    responses (Phase 5). `voice_backend` is a test-only hook: either a `VoiceService`
    instance or a factory `(settings, runner, session_factory) -> VoiceService` used to
    inject deterministic fake STT/TTS/VAD providers.
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    frontend_dist = REPO_ROOT / "frontend" / "dist"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        run_migrations(settings)

        db_engine = build_engine(settings.sqlalchemy_url)
        app.state.session_factory = build_session_factory(db_engine)
        app.state.engine_db = db_engine

        supervisor = EngineSupervisor(settings)
        app.state.engine = supervisor
        try:
            await supervisor.start()
        except EngineStartError as exc:
            # Stay up in degraded mode and report the real reason via /api/health.
            logger.error("engine_start_failed", extra=log_extra(error=redact(str(exc))))

        runner = TaskRunner(
            settings,
            app.state.session_factory,
            supervisor,
            nim_transport=nim_transport,
            browser_provider=browser_provider,
            research_transport=research_transport,
        )
        app.state.tasks = runner
        app.state.exports = ExportService(settings, app.state.session_factory)
        app.state.desktop = DesktopService(
            settings,
            app.state.session_factory,
            provider=desktop_provider,
        )
        app.state.desktop.recover_interrupted()
        await runner.start()
        if voice_backend is None:
            app.state.voice = build_voice_service(settings, runner, app.state.session_factory)
        elif callable(voice_backend) and not isinstance(voice_backend, VoiceService):
            app.state.voice = voice_backend(settings, runner, app.state.session_factory)
        elif isinstance(voice_backend, VoiceService):
            if voice_backend.commands is None:
                from meridian.voice.commands import VoiceCommandExecutor

                voice_backend.runner = runner
                voice_backend.session_factory = app.state.session_factory
                voice_backend.commands = VoiceCommandExecutor(runner, app.state.session_factory)
            app.state.voice = voice_backend
        else:  # pragma: no cover - defensive test hook misuse
            raise TypeError("voice_backend must be a VoiceService or a factory callable")
        logger.info(
            "backend_started",
            extra=log_extra(env=settings.app_env, port=settings.backend_port, data_dir=str(settings.data_dir)),
        )
        try:
            yield
        finally:
            try:
                await runner.stop()
            except Exception:  # noqa: BLE001 - shutdown must still stop the engine/db
                logger.exception("task_runner_stop_failed")
            await supervisor.stop()
            db_engine.dispose()
            logger.info("backend_stopped")

    app = FastAPI(
        title="Meridian API",
        version=settings.app_version,
        description="Meridian intelligence and orchestration layer",
        lifespan=lifespan,
    )
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Correlation-ID", "Idempotency-Key", "Last-Event-ID"],
        expose_headers=["X-Correlation-ID"],
    )

    @app.middleware("http")
    async def request_logging(request: Request, call_next):  # type: ignore[no-untyped-def]
        correlation_id = request.headers.get("x-correlation-id") or uuid.uuid4().hex[:16]
        with log_context(correlation_id=correlation_id):
            started = time.perf_counter()
            try:
                response = await call_next(request)
            except Exception:  # noqa: BLE001 - log and return a safe generic error
                logger.exception("unhandled_request_error", extra=log_extra(path=request.url.path))
                return JSONResponse(
                    status_code=500,
                    content={"error": {"code": "internal_error", "message": "Internal server error"}},
                    headers={"X-Correlation-ID": correlation_id},
                )
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            response.headers["X-Correlation-ID"] = correlation_id
            _apply_security_headers(response, request.url.path)
            if request.url.path != "/api/health":
                logger.info(
                    "http_request",
                    extra=log_extra(
                        method=request.method,
                        path=request.url.path,
                        status=response.status_code,
                        duration_ms=duration_ms,
                    ),
                )
            return response

    app.include_router(routes_health.router, prefix="/api")
    app.include_router(routes_settings.router, prefix="/api")
    app.include_router(routes_tasks.router, prefix="/api")
    app.include_router(routes_browser.router, prefix="/api")
    app.include_router(routes_voice.router, prefix="/api")
    app.include_router(routes_exports.router, prefix="/api")
    app.include_router(routes_desktop.router, prefix="/api")

    @app.get("/api", include_in_schema=False)
    async def api_root() -> dict[str, str]:
        return {"service": settings.app_name, "version": settings.app_version, "docs": "/docs"}

    # Serve the built frontend when present (production-style single process).
    if frontend_dist.is_dir():
        assets_dir = frontend_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
        async def spa_fallback(full_path: str) -> Response:
            decoded = full_path.replace("\\", "/")
            if ".." in decoded.split("/"):
                return JSONResponse(
                    status_code=404, content={"error": {"code": "not_found", "message": "Not found"}}
                )
            candidate = (frontend_dist / decoded).resolve()
            if decoded and candidate.is_file() and frontend_dist.resolve() in candidate.parents:
                return FileResponse(str(candidate))
            index = frontend_dist / "index.html"
            if index.is_file() and not decoded.startswith("api"):
                return FileResponse(str(index))
            return JSONResponse(status_code=404, content={"error": {"code": "not_found", "message": "Not found"}})

    logger.info("app_created", extra=log_extra(version=settings.app_version, env=settings.app_env))
    return app


app = create_app()
