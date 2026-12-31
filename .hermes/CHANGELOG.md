# Changelog

All notable changes per phase. Dates are UTC+5:30 local session dates.

## [Phase 4] — 2026-12-30 — Browser Interaction
### Added
- Rust engine actions: `BrowserAction` schema + validation (click, type, scroll, wait_for, select,
  press_key, fill_form, submit_form, paginate), CDP/JS helpers, navigation settle, typed
  `ElementNotFound`/`ActionFailed` errors, `POST /v1/sessions/{id}/pages/{page_id}/actions`,
  `action.completed`/`action.failed` events, `"actions"` capability.
- Low-RAM browser optimizations (design ideas from MIT-licensed `context-dot-dev/blood-browser`;
  Chromium CDP remains the runtime): dependency-free Rust HTML→Markdown + structured extractor
  (`extract.rs`, `POST /v1/sessions/{id}/pages/{page_id}/extract`, capability `"extract"`,
  Python `extract` client/service + `POST /api/tasks/{id}/browser/extract`, `browser.extracted`
  event, DOM truncation via `truncated`/`dom_truncated`, allow-listed/escaped links, raw title
  and table-cell handling); optional non-essential asset blocking
  (`LaunchConfig.block_non_essential_assets`, `Network.setBlockedURLs` for image/font/media
  patterns, `NavigateRequest.read_only` session reconfiguration; documented pattern-based
  limitation); bounded session/page lifecycle (`EngineLimits` defaults 4 sessions / 4 pages /
  900 s session TTL / 300 s page TTL / 30 s reap interval, env overrides, serialized creation,
  pre-launch LRU session eviction, LRU page eviction after target creation, background idle
  reaper sparing visible/busy sessions, selector validation on extract/dom, backend recovery
  from `page_not_found`/`session_not_found` including `new_page` expiry and challenge re-check
  expiry).
- Python action layer: strict Pydantic action models (`meridian/actions/schema.py`),
  deterministic risk classification + allow-list/host policy gate (`policy.py`),
  per-task `interaction` config on task create.
- Challenge detection (`meridian/browser/challenge.py`): Cloudflare/CAPTCHA/access signals over
  page snapshot; detection only — no solving/bypass.
- `BrowserInteractionService` (`meridian/browser/interaction.py`): task-scoped headless/headful
  sessions, live screenshot/URL view, low-risk execution, consequential-action approvals
  (`browser_actions` + `approvals` rows, DB source of truth, rejection never executes), challenge
  pause/visible-browser/re-check/resume/unavailable flow, mid-action cancellation, session cleanup.
- API `routes_browser.py`: live view, navigate (`visible`, `read_only`), extract, actions (202
  awaiting approval), action/challenge lists, challenge visible/recheck/unavailable;
  `needs_intervention` task status; migration `0003_phase4_interaction` (`browser_actions`,
  `browser_challenges`).
- Frontend: real New Task page (form, lifecycle controls, approvals, event timeline), Live Browser
  page (real screenshot/URL, navigate, all nine action controls, challenge controls, action and
  challenge history), Task History page (filter, lifecycle actions, delete/retry); dashboard/
  sidebar updated to Phase 4; typed API client + shared task selection.
- Tests: 4 new interaction API tests + 2 new real-engine integration tests (extract, asset
  blocking, lifecycle bounds) + 8 Rust extractor tests + 1 LRU page-victim test + 4 Rust
  limits/selector-validation/reaper/extract tests; `test_engine_integration.py` extract
  assertions.
### Fixed
- Selector control-character validation order in Python and Rust; URL-only challenge false
  positive; unknown-task error precedence in challenge endpoints; History error cleared by
  refresh; typed values/selected labels masked/removed from API views, events and detail.
- Independent review findings (1 High, 3 Medium, 3 Low): Enter/Space always consequential;
  read-only DOM target inspection for low-risk click/paginate + `rel=next`-only auto-pagination;
  approval context binding (re-read approvals row, session/page/URL match, no stale page restore,
  navigation blocked while pending); `allowed_hosts` enforced on navigation and final URL;
  `select.label` masked + stored request scrubbed after settlement; challenge flow pinned to
  challenged URL/session/page; frontend stale-response guards + disabled TaskPicker while busy.
- Extractor heading prefix bug (heading text emitted without `# ` prefix); low-RAM independent
  review findings (6 Medium, 8 Low) fixed: challenge re-check expiry handling, busy/visible
  session reaper protection with bounded close, link scheme allow-list/Markdown escaping,
  DOM truncation propagation, LRU page eviction after create, serialized session creation,
  extractor raw-text/title/table/inline-spacing/perf/entity edge cases, engine selector
  validation, and navigate `new_page` session-expiry retry (see `docs/PHASE_4_REPORT.md`).
### Docs
- `docs/PHASE_4_REPORT.md`, `docs/PHASE_PLAN.md` Phase 4 checkboxes, `README.md`; `.hermes/`
  `ARCHITECTURE.md` §14–§15, status, changelog, security/test plan notes.
### Known limitations / blocked
- Live NIM **BLOCKED** (no `NVIDIA_API_KEY`); real third-party CAPTCHA **NOT TESTED** (local
  fixture only); interactive browser unavailable while research worker active; per-task
  interaction policy API-only (not in New Task form); UI polls every 2–4 s (SSE available);
  extractor is a lightweight tag scanner (not a full HTML5 parser); read-only extraction has no
  UI control yet (API/engine only); asset blocking covers images/fonts/media URL patterns only
  (pattern-based, off by default, not an access-control boundary; extensionless/unusual asset
  URLs may load and substring patterns may over-block); visible/headful sessions are never
  auto-reaped (closed by task cleanup/shutdown).

## [Phase 3] — 2026-12-30 — Python Intelligence Layer
### Added
- Task API: create (idempotency + `auto_start`), list/get, start/pause/resume/cancel/retry/delete,
  events/plan/pages/llm-calls/approvals, approval decision, SSE stream with paginated replay,
  `Last-Event-ID`, keep-alive and terminal close; DB migration `0002_phase3` (`plans`, `llm_calls`,
  `approvals`, `visited_pages`, `tasks.result_json`).
- NVIDIA NIM client: env config, timeout, 429/5xx/network retry+backoff (cap, `Retry-After`),
  explicit-only fallback, JSON extraction/repair, strict Pydantic validation with one repair retry,
  metadata-only `llm_calls` (no prompts/completions/secrets) and key redaction.
- LangGraph pipeline (12 nodes, bounded steps/timeouts/sites/recovery) with SQLite checkpointer
  (`data/checkpoints.sqlite`), `interrupt()` approval gate, pause/resume, deterministic
  evidence-first verification and report generation; prompt-injection envelope separation.
- `TaskRunner`: background queue with concurrency semaphore, pause/resume/cancel/retry, restart
  recovery (`interrupted_by_restart` → paused, manual resume), in-process event hub.
- 79 new backend tests (NIM 29, prompts/schemas 10, graph 20, API 18, real-browser integration 2,
  live NIM skip) + `tests/fakes.py`.
### Fixed
- Recovery exhausted reason, SSE >500-event replay gap, transient 409 during worker cleanup,
  approval fail-closed (resume payload cannot approve), extract prompt envelope, tolerant
  delimiter defanging, empty model-list crash, event seq race, CORS headers, escape warning.
### Docs
- `docs/PHASE_3_REPORT.md`, status, changelog, architecture §13, security/test plan notes,
  `.env.example`, `docs/PHASE_PLAN.md` Phase 3 checkboxes.
### Known limitations / blocked
- Live NIM call **BLOCKED** (no `NVIDIA_API_KEY`); site discovery LLM-proposed (no search);
  serial observation; page text truncated (8000 chars default); manual resume after restart.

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
