# Meridian — Phase Plan (one phase per day) & Acceptance Criteria

Plan basis: **one phase per working day**, starting 2026-12-28. A phase only advances when its
gate decision is `PASS` (or `PASS WITH KNOWN LIMITATIONS` accepted by the user). If a gate is
`FAIL`, the phase rolls to the next day and the schedule shifts. `BLOCKED` items must be listed
explicitly and never reported as passed.

## Schedule

| Phase | Name | Planned day | Prerequisites / expected blockers |
|---|---|---|---|
| 0 | Requirements & Architecture | Mon 2026-12-28 | None. **Done (this session).** |
| 1 | Application Foundation | Tue 2026-12-29 | Install Rust toolchain; git init + user config; create structure; Node/npm via `cmd /c npm` |
| 2 | Rust Browser Engine | Wed 2026-12-30 | Phase 1; Chrome/Edge present; Obscura evaluation may be blocked (network/binary/build time) |
| 3 | Python Intelligence Layer | Thu 2026-12-31 | Phase 1–2; **NVIDIA_API_KEY** for live tests (else stub tests + live BLOCKED) |
| 4 | Browser Interaction | Fri 2027-01-01 (completed 2026-12-30) | Phase 2–3 |
| 5 | Multi-Website Research | Sat 2027-01-02 | Phase 4; some sites may be gated (reported unavailable) |
| 6 | Extraction & Verification | Sun 2027-01-03 | Phase 3–5 |
| 7 | Voice | Mon 2027-01-04 | Phase 3; audio models download; ffmpeg may be needed; Telugu model support must be tested |
| 8 | Desktop Automation & Exports | Tue 2027-01-05 | Phase 6 |
| 9 | End-to-End Testing & Hardening | Wed 2027-01-06 | All phases 1–8 |
| 10 | Final Release | Thu 2027-01-07 | Phase 9 PASS |

> Pace risk: Phases 2, 3, 7 and 9 are substantial. If a day's gate fails, the phase is completed
> properly the following day — phases are never marked PASS without evidence.

## Acceptance criteria per phase

### Phase 0 — Requirements and Architecture
- [x] Development environment inspected and recorded (OS, CPU/RAM/disk, Python, Node, Rust, Git, browsers, network, env keys).
- [x] Complete project understanding documented (`README.md`, `REQUIREMENTS.md`).
- [x] Functional and non-functional requirements enumerated.
- [x] Final proposed architecture with diagram (`ARCHITECTURE.md`).
- [x] Python–Rust communication design documented (endpoints, auth, errors, SSE).
- [x] Browser engine feasibility assessment (Chromium CDP vs Obscura) documented.
- [x] AI model integration plan (NVIDIA NIM) + voice integration plan + DB design + folder structure.
- [x] Security & safety plan (`SECURITY.md`) and testing strategy (`TEST_PLAN.md`).
- [x] Phase schedule and acceptance criteria (`docs/PHASE_PLAN.md`); risks and open decisions listed.
- [x] Persistent docs created: `DEVELOPMENT_STATUS.md`, `ARCHITECTURE.md`, `REQUIREMENTS.md`, `TEST_PLAN.md`, `SECURITY.md`, `CHANGELOG.md`; Phase 0 report delivered.
- Gate: complete; awaiting user approval to start Phase 1.

### Phase 1 — Application Foundation
- [x] Git repository initialized (`.gitignore` excludes `.env`, `data/`, `node_modules/`, build outputs, `target/`).
- [x] Rust toolchain installed; `engine/` Cargo workspace builds (`cargo check`, `cargo test`, `cargo fmt --check`, `cargo clippy -- -D warnings`).
- [x] Rust engine skeleton exposes `GET /v1/health` on loopback with token auth.
- [x] Python `backend/` (FastAPI + pydantic-settings + SQLAlchemy + Alembic) starts; `GET /api/health` reports real status of Python, DB, engine process and whether NIM is configured (no secrets).
- [x] Structured JSON logging with task_id/correlation_id and secret redaction; `.env.example` present; config validation.
- [x] SQLite database created via migration; base tables from `ARCHITECTURE.md` §8 created (tasks, task_events, audit_logs, settings).
- [x] Engine lifecycle: Python spawns/health-checks/stops the Rust engine with per-launch token.
- [x] Frontend (React + TS + Vite) builds, typechecks, initial app shell with navigation for the 9 sections and a real System Health page fed by `/api/health`.
- [x] Tests pass: pytest (health, config, logging/redaction, engine handshake), cargo tests, frontend unit tests + production build.
- [x] Scripts to run engine/backend/frontend/tests exist and were executed.
- [x] Independent review done; findings fixed; report + status updated.

### Phase 2 — Rust Browser Engine
- [x] `BrowserEngine` trait implemented per `ARCHITECTURE.md` §2.2 with typed errors.
- [x] `ChromiumCdpEngine`: launch (installed Chrome/Edge, isolated temp profile, loopback debugging port), navigate, wait_for_navigation, DOM inspection, accessibility inspection, screenshot (valid PNG), page state, close.
- [x] Engine HTTP API + SSE events for sessions/navigate/dom/accessibility/screenshot/state implemented and documented.
- [x] Python `engine_client` covers the endpoints with timeout/error mapping and tests.
- [x] Obscura evaluated with real tests (launch/version, navigate, DOM, AX, screenshot, click); results table = pass/fail/blocked; `ObscuraEngine` wired where capabilities pass, otherwise typed `Unsupported` + safe Chromium fallback.
- [x] Stealth Compatibility Mode flag plumbed (default OFF) and logged per session; never bypasses protections.
- [x] URL policy enforced (http/https only; block file://, javascript:, private/loopback/metadata unless test allow-list).
- [x] Browser reliability tests pass against real Chromium on local fixture pages; screenshots saved and inspected.
- [x] Independent review done; report + status updated.

### Phase 3 — Python Intelligence Layer
- [x] Task API: create (idempotency), list, get, start, pause, resume, cancel, retry, delete; DB persisted.
- [x] NVIDIA NIM client: env config, timeouts, retry/backoff for 429/5xx/network, JSON extraction/repair, Pydantic validation, `llm_calls` logging (no prompts/secrets), explicit-only fallback policy.
- [x] LangGraph graph with nodes for intent, planning, risk assessment, website selection, observation/action/extraction/verification/validation/recovery/approval/report/completion; bounded steps/retries/timeouts; SQLite checkpointer; resume from checkpoint.
- [x] Task state and execution events persisted and streamed (SSE) to clients.
- [x] Queue/worker with concurrency limit and cancellation.
- [x] Tests: API tests; NIM stub tests for success/429/500/timeout/malformed JSON/incomplete args; graph run with stub; checkpoint/resume test. Live NIM minimal call: **BLOCKED** (no `NVIDIA_API_KEY`; test skips with explicit reason).
- [x] Independent review done (incl. prompt-injection channel separation tests); report + status updated. *(Self-review by the implementing assistant; subagent reviewer unavailable — free usage limit. Documented in report §11.)*

### Phase 4 — Browser Interaction
- [x] Engine actions: click, type, scroll, wait_for element, form helpers, pagination helper, navigation failure handling, select/press key where needed.
- [x] Low-RAM browser optimizations inspired by MIT-licensed `context-dot-dev/blood-browser` (evaluated for design ideas only, not replacing Chromium): lean HTML-to-Markdown/structured extraction in Rust, optional blocking of non-essential assets in read-only mode, and bounded page/session lifecycle cleanup.
- [x] Action validation + policy gate (allow-list, argument schemas, risk class) in Python before engine calls.
- [x] Visible execution events for each action/outcome; live browser view shows real screenshot/URL.
- [x] Human approval flow blocks consequential actions until approved; rejection prevents execution.
- [x] CAPTCHA/challenge detection → checkpoint, pause, notify, visible browser for manual intervention, re-check, resume/unavailable.
- [x] Integration tests on local fixture site (click, type, scroll, wait, form, pagination, failure, cancel mid-action) pass with real Chromium.
- [x] Independent review done; report + status updated.

### Phase 5 — Multi-Website Research
- [x] Shared normalized research result model (source, url, title, snippet, content, retrieved_at, adapter, evidence).
- [x] Adapters: general web, GitHub (public API), YouTube, Reddit, X — each with documented method and access constraints.
- [x] Browser-based research path for pages requiring real rendering; gated/unavailable sources reported honestly.
- [x] Fixture tests for adapters + live smoke checks recorded (inaccessible → `Source Unavailable`/BLOCKED, not faked).
- [x] Research execution node integrated into agent workflow.
- [x] Independent review done; report + status updated.

### Phase 6 — Extraction and Verification
- [x] LLM-generated task-specific extraction schema (Pydantic/JSON Schema) — no hardcoded per-task schema.
- [x] Claim/evidence extraction with all required fields (value, source URL, evidence text, retrieved_at, method, status, confidence).
- [x] Verification engine: URL validation, evidence association, dedup, cross-source compare, contradiction detection, missing fields, freshness, schema validation, availability tracking, quality checks; states exactly as specified.
- [x] Unit tests prove each verification state and that LLM assertion alone never yields Verified.
- [x] Results + Evidence Viewer UI pages with real data.
- [x] Report generation using only verified/attributed data.
- [x] Independent review done; report + status updated.

### Phase 7 - Voice
- [x] STT evaluation with **Telegram TinyASR** (`dkaraush/tinyasr` + `TelegramMessenger/TinyASR`, Apache 2.0, Rust + bundled Silero VAD) as the primary English/Telugu candidate, benchmarked alongside Moonshine Voice and `faster-whisper` (Tenglish/code-switching fallback) - with real audio tests (90-utterance EN/TE/Tenglish set) and documented results (unsupported → documented).
- [x] Push-to-talk and live-streaming sessions over WebSocket with live transcript and listening status UI.
- [x] TTS: English (Moonshine TTS) and Telugu (Piper Telugu candidate) + Tenglish language-aware segmentation; licence notes recorded.
- [x] Interruption, mute, stop, cancel; unclear speech handled safely; no raw audio stored by default; remote processing disclosed if any.
- [x] Voice commands go through the same task API and approval system.
- [x] Voice tests executed; report + status updated.

### Phase 8 — Desktop Automation & Exports
- [x] Desktop automation module (Windows UI Automation / pywinauto evaluation) with inspection/dry-run, explicit approval gate, audit logging, separate from browser.
- [x] Excel (.xlsx), CSV, JSON exports and readable document generation; verified by reopening files and checking content.
- [x] No cookies/tokens/secrets in exports; tests prove it.
- [x] UI export controls work; approval UI for desktop actions works.
- [x] Independent review done; report + status updated.

### Phase 9 — End-to-End Testing & Hardening
- [x] Functional, integration, security, recovery (restart/resume, engine crash), performance, voice, real-website and human-intervention (local challenge page) tests executed with recorded results.
- [x] Prompt-injection fixture tests pass; secret scan clean; dependency audit reviewed.
- [x] Defects found are fixed and retested.
- [x] Independent review done; report + status updated.

### Phase 10 — Final Release
- [ ] Packaging + install/run instructions; environment configuration guide (`.env.example`, prerequisites).
- [ ] User documentation, architecture documentation, demo scenarios, release checklist.
- [ ] Clean-environment verification run of the documented steps.
- [ ] Final report + status updated; all docs consistent with the delivered code.
