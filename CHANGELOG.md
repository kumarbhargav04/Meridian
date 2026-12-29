# Changelog

All notable changes per phase. Dates are UTC+5:30 local session dates.

## [Phase 2] — 2026-12-29 — Rust Browser Engine
### Added
- `BrowserEngine` trait + `ChromiumCdpEngine` (real Chrome/Edge via CDP, temp profile, 1440×900
  viewport, navigate/wait, evaluate, DOM, accessibility tree, PNG screenshot, page state, close).
- Custom async CDP WebSocket client, URL/SSRF policy module, `ObscuraEngine` (typed `Unsupported`),
  Stealth Compatibility Mode = regular desktop UA only (verified `navigator.webdriver` stays true).
- Engine `/v1` API: sessions, pages, navigate, evaluate, dom, accessibility, screenshot,
  SSE events, authenticated `/v1/shutdown`; JSON error envelopes for all failure modes.
- Python `EngineClient` methods + SSE stream parser; supervisor passes private-host test flag,
  drains output on stop, performs graceful shutdown.
- 4 real-browser integration tests (lifecycle/DOM/AX/screenshot/SSE, stealth UA, graceful
  shutdown, Obscura unsupported) + 18 new Rust unit tests.
### Fixed
- Headless screenshot was 1422×804 → explicit `Emulation.setDeviceMetricsOverride` gives 1440×900.
- Shutdown race that could skip session cleanup; output pump could drop final log lines;
  Windows `TerminateProcess` could orphan Chrome — now graceful `/v1/shutdown` first.
### Docs
- `docs/PHASE_2_REPORT.md`, status, changelog, `.env.example` (`ENGINE_ALLOW_PRIVATE_HOSTS`).

## [Phase 1] — 2026-12-29 — Application Foundation
### Added
- Git repository (`main`), `.gitignore`, `.env.example`, dev scripts in `scripts/`.
- Rust workspace: `meridian-browser` (EngineKind, LaunchConfig, EngineError) and `meridian-engine`
  (Axum service, `GET /v1/health` with constant-time token auth, loopback-only, JSON errors).
- Python backend: FastAPI app factory, pydantic-settings config, structured JSON logging with
  correlation context and redaction, SQLAlchemy models + Alembic migration `0001_initial`
  (tasks, task_events, audit_logs, settings), engine supervisor/client, `/api/health`,
  `/api/settings`, `PATCH /api/settings/browser`, security headers, CORS, SPA serving.
- Frontend: React 19 + TS 7 + Vite 8 shell with 9 sections, live System Health page, Settings
  page with persisted Stealth Compatibility Mode switch, Dashboard snapshot, honest roadmap
  placeholders, Vitest tests.
- Backend tests (35) and Rust tests (10).
- Tooling installed on the dev machine: Rust `stable-x86_64-pc-windows-gnu` + WinLibs MinGW-w64.
### Fixed
- Logging redaction filter now preserves tuple args (regression test added).
- SPA fallback registration with built frontend (`response_model=None`, traversal rejection).
- Frontend: added missing `@testing-library/user-event` dependency.
### Docs
- `docs/PHASE_1_REPORT.md`, `docs/PHASE_PLAN.md` checkboxes, `README.md` quick start,
  `ARCHITECTURE.md` §11 Phase 1 notes, `DEVELOPMENT_STATUS.md`.

## [Phase 0] — 2026-12-28 — Requirements & Architecture
### Added
- `README.md` — project overview, layout, environment snapshot, doc index.
- `REQUIREMENTS.md` — functional (task lifecycle, agent workflow, browser engine, research,
  extraction/verification, voice, desktop/exports, observability/UI) and non-functional
  requirements, non-goals, open questions.
- `ARCHITECTURE.md` — system architecture with diagrams, component responsibilities, Rust
  `BrowserEngine` design, Chromium vs Obscura feasibility, Python–Rust HTTP/SSE protocol,
  LangGraph workflow, NVIDIA NIM integration plan, voice plan, database design, folder structure,
  risk register.
- `TEST_PLAN.md` — test layers, phase-wise test requirements, independent review checklist,
  evidence standard, controlled fixtures.
- `SECURITY.md` — threat model, prompt-injection protection, secrets, browser/session security,
  approval policy, stealth mode policy, desktop & voice safety.
- `docs/PHASE_PLAN.md` — one-phase-per-day schedule and acceptance criteria for Phases 0–10.
- `DEVELOPMENT_STATUS.md` — status tracker.
- `docs/PHASE_0_REPORT.md` — Phase 0 completion report.
- `CHANGELOG.md` — this file.
### Notes
- Environment inspected: Windows 11, Python 3.11.9, Node 26.13.0, Chrome/Edge 159, no Rust
  toolchain, no NVIDIA_API_KEY.
- `.hermes/Prompt.md` found truncated at line 932; flagged in requirements.
