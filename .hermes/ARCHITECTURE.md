# Meridian — Architecture

Version: 0.1 (Phase 0) · Date: 2026-12-28

## 1. Architectural overview

Meridian is a local, desktop-first application made of three processes plus storage:

1. **Python intelligence & orchestration layer** (FastAPI, LangGraph, SQLAlchemy) — owns tasks,
   planning, LLM calls (NVIDIA NIM), evidence verification, reports, DB, approvals, voice and
   desktop automation.
2. **Rust browser & research engine** (Axum, Tokio, CDP) — owns browser processes, navigation,
   DOM/accessibility inspection, screenshots, interactions and research extraction. Exposes a
   local HTTP API to Python. Python never talks to a browser implementation directly.
3. **Frontend** (React + TypeScript + Vite, served locally) — desktop-first UI that talks to the
   Python API only. Never talks to the Rust engine and never sees secrets.
4. **Storage** — SQLite database, evidence/screenshot artifacts, browser profiles, exports.

```mermaid
flowchart LR
    subgraph UI["Frontend (React + TS, localhost)"]
        P[Pages: Dashboard, New Task, Live Browser,<br/>Results, Evidence, History, Voice, Settings, Health]
    end
    subgraph PY["Python Orchestration (FastAPI :8000)"]
        API[REST + SSE/WS API]
        AG[LangGraph agent<br/>planning / actions / recovery]
        LLM[NIM client +<br/>fallback policy]
        VER[Extraction &<br/>Verification engine]
        Q[Task queue +<br/>worker]
        VO[Voice pipeline]
        DSK[Desktop automation]
        REP[Report / export]
    end
    subgraph RS["Rust Engine (Axum :8765, loopback)"]
        ENG[HTTP API + SSE]
        TR[BrowserEngine trait]
        CH[ChromiumCdpEngine]
        OB[ObscuraEngine]
    end
    DB[(SQLite)]
    FS[(Artifacts: screenshots,<br/>exports, profiles)]
    NIM[[NVIDIA NIM API]]
    CHR[[Chrome / Edge<br/>via CDP]]
    OBS[[Obscura process<br/>via CDP]]

    UI <-->|REST + SSE| API
    API --> Q --> AG
    AG --> LLM --> NIM
    AG --> VER
    API --> VO
    API --> DSK
    API --> REP
    AG -->|local HTTP /v1| ENG
    ENG --> TR
    TR --> CH --> CHR
    TR --> OB --> OBS
    API --> DB
    AG --> DB
    VER --> DB
    REP --> FS
    ENG -->|screenshots/artifacts| FS
```

### Key boundary rules
- Frontend → Python only. Rust engine and NIM are never called from the browser.
- Python → Rust only through the versioned local HTTP interface (§4). Python has no browser code.
- All LLM output is treated as untrusted **proposals**: allow-listed tool names + Pydantic-validated
  arguments + policy check before any execution.
- All page content is untrusted data, never instructions.

## 2. Component responsibilities

### 2.1 Python layer (`backend/`)
| Module | Responsibility |
|---|---|
| `core/` | Settings (pydantic-settings), structured JSON logging, secret redaction, security helpers (URL validation, SSRF guard, token auth), error types. |
| `api/` | FastAPI routers: tasks, events (SSE), results, evidence, approvals, exports, settings, profiles, health, voice, browser (live view). |
| `db/` | SQLAlchemy 2.0 models, session factory, Alembic migrations. |
| `agent/` | LangGraph graph, state schema, nodes, prompts, checkpointer, risk/permission policy, step limits. |
| `llm/` | Async NIM client (httpx) — timeout, retry/backoff, JSON repair, schema validation, configured fallback policy, usage logging. |
| `engine_client/` | Typed async client for the Rust engine API + SSE event consumption. |
| `research/` | Source adapters (general, github, youtube, reddit, x) producing a shared normalized result. |
| `extraction/` | Task-specific schema generation, claim/evidence extraction, normalization. |
| `verification/` | Claim checks, dedup, contradiction, freshness, schema validation, status assignment. |
| `queue/` | Task queue, concurrency limit, worker lifecycle, resumable tasks. |
| `approvals/` | Approval requests, decisions, timeout handling. |
| `voice/` | STT/TTS orchestration, VAD, language detection, audio session WebSocket. |
| `desktop/` | Windows UI Automation / pywinauto adapter, always approval-gated. |
| `reports/` | Excel/CSV/JSON/document generation. |

### 2.2 Rust engine (`engine/`)
Workspace with two crates:

- **`meridian-browser`** (library) — `BrowserEngine` trait and implementations.
  - `ChromiumCdpEngine`: launches Chrome/Edge with an isolated `--user-data-dir` and a loopback
    `--remote-debugging-port`, connects via `chromiumoxide` (CDP/WebSocket).
  - `ObscuraEngine`: spawns `obscura serve --port 0 --ready-file …` (or connects to configured
    endpoint) and uses the same CDP client; feature-parity gaps detected by the compatibility
    suite are surfaced as explicit `Unsupported` errors and routed to Chromium.
  - Stealth Compatibility Mode: only the `ObscuraEngine` launch args change (approved stealth-build
    configuration); choice is logged per session.
- **`meridian-engine`** (binary) — Axum HTTP service exposing `/v1` API, SSE event stream,
  session registry (one browser context per Meridian task), artifact directory, health endpoint.

Trait sketch:

```rust
#[async_trait]
pub trait BrowserEngine: Send + Sync {
    async fn launch(&mut self, cfg: LaunchConfig) -> Result<()>;
    async fn open_url(&mut self, url: &str, wait: WaitUntil) -> Result<NavOutcome>;
    async fn wait_for_navigation(&mut self, timeout: Duration) -> Result<NavOutcome>;
    async fn inspect_dom(&self, opts: DomOptions) -> Result<DomSnapshot>;
    async fn inspect_accessibility(&self, opts: AxOptions) -> Result<AxSnapshot>;
    async fn capture_screenshot(&self, opts: ShotOptions) -> Result<Vec<u8>>;
    async fn click(&mut self, target: Target) -> Result<ActionResult>;
    async fn type_text(&mut self, target: Target, text: &str) -> Result<ActionResult>;
    async fn scroll(&mut self, delta: ScrollDelta) -> Result<ActionResult>;
    async fn wait_for_element(&mut self, selector: &str, timeout: Duration) -> Result<ElementInfo>;
    async fn extract(&self, req: ExtractRequest) -> Result<ExtractResult>;
    async fn get_page_state(&self) -> Result<PageState>;
    async fn save_session(&self) -> Result<SessionRef>;
    async fn pause_for_human(&mut self) -> Result<()>;
    async fn resume(&mut self) -> Result<()>;
    async fn close(&mut self) -> Result<()>;
}
```

Trait boundaries are validated in Phase 2 against the real Chromium and Obscura capabilities;
methods Obscura cannot support return a typed `EngineError::Unsupported`, never a silent fallback.

### 2.3 Frontend (`frontend/`)
React 18+ + TypeScript + Vite, strict mode. No CSS framework bloat; a small custom design system
(tokens, typography, layout) so it looks like a real product. State via TanStack Query for server
state and a lightweight store for live streams. SSE subscription per task. Pages per FR-UI-01.
The dev server proxies `/api` to FastAPI; production build is served as static files by FastAPI.

## 3. Browser engine feasibility assessment

| Aspect | Chromium via CDP | Obscura |
|---|---|---|
| What it is | Google Chrome 159 / Edge 159 already installed locally | Independent Rust headless browser engine (V8 via deno_core, own DOM/render/network), CDP endpoint, CLI `obscura serve`; Apache-2.0; not on crates.io (git dependency); created Apr 2026 |
| Compatibility | De facto standard; full CDP surface, real rendering, visible mode for humans | Partial CDP emulation (Puppeteer/Playwright connect over CDP); docs state release builds vary; PDF is raster-only, no selectable text; not every CDP domain/edge case guaranteed |
| Visible interaction (human CAPTCHA help) | Native (headed window) | Headless only → needs session hand-off / user-approved continuation (safe fallback: pause, preserve state, reopen URL in Chromium session for the human, re-check) |
| Stealth build | n/a | Has `--stealth` build; Meridian exposes it only as OFF-by-default "Stealth Compatibility Mode", never to bypass protections |
| Install cost | Zero (installed) | Large first build (embedded V8) or prebuilt release download; adds an external process |
| Verdict | **Primary engine** | **Evaluated in Phase 2** via the same compatibility suite; supported where tests pass |

Decision: implement `BrowserEngine` with Chromium CDP first because it is the most reliable and
already available; evaluate Obscura's real compatibility in Phase 2 (download/launch, run the same
navigation/DOM/AX/screenshot/interaction tests) and document which capabilities pass, fail or are
blocked (e.g. no network access to release binaries). Obscura is **not** assumed compatible.

Other Rust crates considered: `chromiumoxide` (CDP client, chosen), `tokio` (runtime), `axum`
(HTTP service), `serde`/`serde_json` (serialization), `tracing` (logging), `thiserror`/`anyhow`
(errors). gRPC is rejected for now: HTTP+JSON+SSE is simpler, debuggable and sufficient.

## 4. Python–Rust communication design

- Transport: HTTP/1.1 JSON on `127.0.0.1:<engine_port>` (default `8765`), loopback bind only.
- Auth: random per-launch shared secret generated by Python, passed to the Rust process via env
  var `MERIDIAN_ENGINE_TOKEN`; every request must send `X-Meridian-Token`; compared in constant
  time. Prevents other local processes/web pages from driving the engine.
- Versioning: `/v1/...`; `GET /v1/health` returns `{status, version, engines, browsers_detected}`.
- Python starts/stops the engine process (or attaches to configured URL in dev) and waits for
  health with timeout.
- Errors: uniform JSON error envelope `{ "error": { "code", "message", "retryable", "details?" } }`
  mapped to typed Python exceptions. Unsupported operations → `code: "unsupported"`.
- Timeouts: every client call has a timeout; navigation/action timeouts are explicit request fields.

### 4.1 Endpoint sketch
| Method & path | Purpose |
|---|---|
| `GET /v1/health` | Liveness + engine availability |
| `POST /v1/sessions` | Create session `{engine: "chromium"\|"obscura", headless, stealth_mode?, profile_path?, task_id}` → `{session_id, engine, mode, cdp_ws? (never exposed to frontend)}` |
| `DELETE /v1/sessions/{id}` | Close browser/context, clean temp profile |
| `POST /v1/sessions/{id}/navigate` | `{url, wait_until, timeout_ms}` → `{final_url, title, status, nav_events[]}` |
| `GET /v1/sessions/{id}/state` | Current URL, title, loading state, viewport, active engine |
| `GET /v1/sessions/{id}/dom` | Bounded, structured DOM + interactive elements (refs) |
| `GET /v1/sessions/{id}/accessibility` | Bounded accessibility tree |
| `POST /v1/sessions/{id}/screenshot` | PNG bytes or saved artifact path |
| `POST /v1/sessions/{id}/actions` | `{action: click\|type\|scroll\|wait_for\|select\|press_key\|hover, ...}` → `{ok, page_state}` |
| `POST /v1/sessions/{id}/extract` | Text/links/tables/structured read for selectors or a generic page read |
| `POST /v1/sessions/{id}/pause` / `resume` | Human-intervention pause / resume |
| `GET /v1/sessions/{id}/events` | SSE stream: `nav`, `dom`, `dialog`, `challenge_detected`, `download`, `error`, `closed` |

Events carry `session_id`, `seq`, `ts`, `type`, `data`. Python relays relevant events to frontend
SSE with `task_id` + `correlation_id` and persists them as `task_events`.

### 4.2 Why HTTP+JSON+SSE (beginner-friendly)
It is the same mechanism as a normal website API. It is easy to test with curl/pytest, it keeps
the browser implementation replaceable, and streaming events (SSE) give live observation without
extra protocol machinery. A future switch to gRPC would only replace the transport inside
`engine_client/` and the Axum layer — neither the agent nor the UI would change.

## 5. Agent workflow (LangGraph)

```mermaid
flowchart TD
    S([Task Input]) --> IU[Intent Understanding]
    IU --> TP[Task Planning]
    TP --> RP[Risk & Permission Assessment]
    RP --> WS[Website Selection]
    WS --> OBS[Browser Observation]
    OBS --> AD[Action Decision]
    AD -->|read / navigate| BA[Browser Action]
    BA --> OBS
    AD -->|extract| EX[Information Extraction]
    EX --> EV[Evidence Verification]
    EV --> RV[Result Validation]
    RV -->|missing info & steps left| OBS
    RV -->|done| RG[Report Generation]
    OBS -->|error| ER[Error Recovery]
    ER -->|retry allowed| OBS
    ER -->|retry exhausted| RG
    AD -->|needs approval| HA[Human Approval]
    HA -->|approved| BA
    HA -->|rejected| RV
    RP -->|challenge detected| HA
    RG --> DONE([Task Completion])
```

State (`AgentState`, TypedDict/Pydantic): `task_id`, `request`, `intent`, `output_schema`,
`plan`, `completed_steps`, `pending_steps`, `risk_level`, `visited_pages[]`, `sources[]`,
`source_failures[]`, `claims[]`, `needs_verification[]`, `approval_request`, `step_count`,
`retry_counts`, `errors[]`, `result`, `report_path`. Bounds: `MAX_STEPS` (default 40),
`MAX_STEP_RETRIES` (2), `MAX_SOURCE_FAILURES` (3 per domain), task timeout (default 15 min),
LLM timeout (default 60 s). Checkpointer: LangGraph SQLite saver in the same DB file, keyed by
`task_id`/thread. Cancellation checked between nodes and via task cancellation token; pause/resume
via checkpoints + queue state.

Risk & permission classification (deterministic first, LLM only for description): actions mapped
to `read_only` (navigate, inspect, screenshot, scroll, search), `interactive` (click non-submit,
type into search), `consequential` (submit form, send message, delete, purchase, settings change,
desktop actions) → the last class always requires explicit approval, regardless of LLM opinion.

LLM usage policy: NIM for intent parsing, planning, extraction-schema generation, page-content
claim extraction, report narrative. No LLM for: URL normalization/validation, dedup, verification
status computation, retry counting, stopping rules, approval decisions.

## 6. AI model integration plan (NVIDIA NIM)

- Endpoint: `https://integrate.api.nvidia.com/v1/chat/completions` (OpenAI-compatible REST), auth
  `Authorization: Bearer $NVIDIA_API_KEY`, key only in `.env`/process env, never sent to frontend,
  never logged (redaction middleware).
- Default model: `nvidia/nemotron-3.5-lightning-30b-a3b` (30B A3B MoE, 1M context, function
  calling + structured output + reasoning). Alternate/configurable via `NVIDIA_MODEL` (e.g.
  `nvidia/nemotron-3-nano-30b-a3b`). Config also supports `NVIDIA_MODEL_FALLBACKS` — empty by
  default (no silent switching).
- Client (`llm/nim_client.py`): async httpx, connect/read timeouts, retry with exponential
  backoff + jitter for 429/5xx/network errors (max 2 retries, honoring `Retry-After`), no retry
  for 400/401/403/404. Streaming optional (off initially for structured calls).
- Structured output: request JSON (prompt + optional `response_format` json_schema), extract JSON
  from content/reasoning, Pydantic-validate; on parse/validation failure, one repair round with
  the validation error; still failing → typed `LLMResponseInvalid`, task records an honest error
  and checkpoints state. Never fabricate a model response.
- Fallback: only if `NVIDIA_MODEL_FALLBACKS` configured; each switch logged as an event with
  reason; if none, error surfaced and task state preserved.
- Cost/safety: bounded `max_tokens`, prompt content truncated with explicit markers, untrusted
  content isolated in data blocks, usage logged per call (no raw secrets).
- Key management: `NVIDIA_API_KEY` in `.env` (git-ignored, `chmod`-equivalent ACL note in
  SECURITY.md); Settings UI shows configured/not configured + "Test connection" that performs a
  real minimal call and reports the real result.
- Testing without key: tests use a local mock NIM HTTP server (clearly marked as a test fixture,
  not production functionality). Live calls are reported BLOCKED until a key is supplied.

## 7. Voice integration plan (Phase 7)

```mermaid
flowchart LR
    MIC[Browser mic] -->|WebSocket PCM chunks| VAD[Silero VAD]
    VAD --> LANG[Language router<br/>EN / TE / Tenglish]
    LANG -->|English| MS[Moonshine streaming STT]
    LANG -->|Telugu / Tenglish| FW[faster-whisper fallback<br/>whisper.cpp optional]
    MS --> TXT[Transcript + live status] --> TASK[Same task API<br/>same permissions/approvals]
    TASK --> RESP[Response text]
    RESP -->|English| MTTS[Moonshine TTS]
    RESP -->|Telugu| PTTS[Piper Telugu candidate voice]
    RESP -->|Tenglish| SEG[Language-aware segmentation] --> MTTS & PTTS
```

- Transport: frontend captures mic, streams 16 kHz mono PCM over WebSocket; Python runs VAD,
  STT, language routing. Modes: push-to-talk (start/stop) and live streaming with endpointing.
- Interruption: TTS playback cancellable; playback stop cancels synthesis; "stop/cancel/mute"
  commands handled locally without LLM. Unclear speech → ask to repeat, never guess.
- Tenglish: romanized Telugu detected (script + heuristics + acoustic language ID); STT via
  faster-whisper (multilingual, language auto), TTS via mixed EN/TE segments.
- Evaluation in Phase 7: install/vet Moonshine, faster-whisper, Silero VAD, Piper Telugu voices;
  record licence + measured quality/performance on test phrases; if a model is unavailable or
  fails (e.g. Moonshine Telugu not supported — must be tested, not assumed), document and use the
  tested fallback. AI4Bharat IndicF5 is optional benchmark only.
- Privacy: raw audio not persisted by default (in-memory buffers only); UI shows whether
  processing is local or remote; STT models run locally.
- Phase 7 prerequisite note: `ffmpeg` not installed (may be needed by some audio toolchains).

## 8. Database design (SQLite via SQLAlchemy 2.0 + Alembic)

```mermaid
erDiagram
    TASKS ||--o{ TASK_EVENTS : emits
    TASKS ||--o{ PLANS : has
    TASKS ||--o{ VISITED_PAGES : visits
    TASKS ||--o{ CLAIMS : produces
    TASKS ||--o{ SOURCES : uses
    TASKS ||--o{ APPROVALS : requests
    TASKS ||--o{ EXPORTS : creates
    VISITED_PAGES ||--o{ CLAIMS : supports
    CLAIMS ||--o{ CLAIM_VERIFICATIONS : checked_by
```

| Table | Key columns |
|---|---|
| `tasks` | id (uuid), title, prompt, status, current_phase, risk_level, output_schema_json, idempotency_key, config_json, error, created_at, started_at, finished_at, updated_at |
| `task_events` | id, task_id FK, seq, type, phase, correlation_id, payload_json, created_at (append-only execution/audit timeline) |
| `plans` | id, task_id FK, version, plan_json, created_at |
| `visited_pages` | id, task_id FK, url, final_url, title, http_status, source_adapter, content_hash, screenshot_path, status, visited_at |
| `sources` | id, task_id FK, adapter, url, canonical_url, availability, last_checked_at, failure_reason |
| `claims` | id, task_id FK, page_id FK(null), entity_key, field_name, value_json, source_url, evidence_text, retrieved_at, extraction_method, verification_status, confidence, created_at |
| `claim_verifications` | id, claim_id FK, check_type, result, details_json, created_at |
| `approvals` | id, task_id FK, action_type, description, payload_json, risk_level, status, requested_at, decided_at, decided_by |
| `browser_profiles` | id, name, kind (temporary/persistent), path, task_id?, created_at, expires_at, last_used_at (no credentials stored) |
| `exports` | id, task_id FK, format, file_path, created_at |
| `audit_logs` | id, ts, actor, action, resource, outcome, correlation_id, details_redacted_json |
| `settings` | key PK, value_json (non-secret settings only; secrets stay in env) |
| `llm_calls` | id, task_id?, purpose, model, prompt_tokens, completion_tokens, latency_ms, status, error_code, created_at (no prompts/secrets) |

LangGraph checkpoints use LangGraph's SQLite checkpointer tables in the same database file.
Foreign keys enabled (`PRAGMA foreign_keys=ON`), WAL mode. PostgreSQL remains a deployment option
since all access goes through SQLAlchemy. All timestamps UTC ISO-8601.

## 9. Repository folder structure (target after Phase 1)

```
Meridian/
├── .hermes/Prompt.md
├── .env.example
├── .gitignore
├── README.md  REQUIREMENTS.md  ARCHITECTURE.md  TEST_PLAN.md  SECURITY.md
├── DEVELOPMENT_STATUS.md  CHANGELOG.md
├── docs/
│   ├── PHASE_PLAN.md
│   └── PHASE_0_REPORT.md ... PHASE_N_REPORT.md
├── backend/
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── migrations/
│   ├── meridian/
│   │   ├── main.py  core/  api/  db/  agent/  llm/  engine_client/
│   │   ├── research/  extraction/  verification/  queue/  approvals/
│   │   ├── voice/  desktop/  reports/
│   └── tests/  (unit/ integration/ fixtures/)
├── engine/
│   ├── Cargo.toml (workspace)
│   └── crates/
│       ├── meridian-browser/  (src/lib.rs, trait, chromium.rs, obscura.rs, error.rs)
│       └── meridian-engine/   (src/main.rs, routes/, state.rs, events.rs)
├── frontend/
│   ├── package.json  vite.config.ts  tsconfig.json  index.html
│   └── src/ (app/ pages/ components/ lib/ styles/ test/)
├── scripts/  (dev.ps1/sh, run_backend, run_engine, run_frontend, test_all)
└── data/     (git-ignored runtime data)
```

## 10. Risks and unresolved technical decisions

| # | Risk / decision | Impact | Mitigation / plan |
|---|---|---|---|
| R1 | **Rust toolchain not installed** | Blocks Phase 1/2 | Install rustup stable-msvc (winget or rustup-init) at start of Phase 1; record version. |
| R2 | **Prompt.md truncated** at §6 | Unknown requirements from §6 onward | Flagged to user; Phase 0 docs cover what exists; incorporate missing text when provided. |
| R3 | **No NVIDIA_API_KEY** | Live LLM tests blocked | Build client + tests against local stub; user supplies key by Phase 3; report live calls BLOCKED otherwise. |
| R4 | Obscura compatibility uncertain (new engine, CDP partial, no crates.io release, heavy V8 build; Windows support unverified) | Obscura engine may be unavailable | Chromium CDP is primary; Phase 2 evaluates Obscura with real tests; blocked parts documented, not assumed. |
| R5 | Anti-bot / login-gated sites (X, Reddit, YouTube) | Some sources unavailable | Adapters use documented APIs/public endpoints where possible; honest `Source Unavailable` status; human-intervention workflow; never bypass. |
| R6 | Prompt injection via web pages | Security | Data/instruction separation, allow-listed actions, approvals, malicious fixtures in tests. |
| R7 | LLM cost/latency/rate limits | Reliability | Bounded calls, retries with backoff, checkpoints, optional configured fallback only. |
| R8 | Voice models: Telugu support for Moonshine unproven; Piper Telugu voices/licences to verify; no ffmpeg installed | Phase 7 scope | Evaluate with real tests in Phase 7; fallback faster-whisper; check licences; missing models documented. |
| R9 | One phase per day pace | Quality risk | Gate decisions are honest; FAIL rolls to next day; scope within a phase is fixed by its acceptance criteria. |
| R10 | PowerShell script policy blocks npm.ps1 | Dev friction | Use `cmd /c npm ...` or `npm.cmd` in scripts; documented. |
| R11 | Single-user local app vs. future multi-user | Security | Loopback binding + engine token + no auth scope (Google login/OTP out of scope); note in SECURITY.md. |
| R12 | Windows UI automation focus stealing / permissions | Phase 8 | Approval-gated, dry-run inspection first, no destructive defaults. |

Resolved decisions: readable document export format is `.docx` via `python-docx` (client-side `.md` download remains) — confirmed in Phase 8; frontend component/E2E test stack (Vitest + Testing Library + Playwright) — confirmed in Phase 1; default LLM model — confirmed in Phase 3.

## 11. Phase 1 implementation notes (decisions made during build)

- **Rust toolchain on this machine:** MSVC Build Tools are not installed (`link.exe` missing), so
  the project uses the self-contained **`stable-x86_64-pc-windows-gnu`** toolchain (Rust 1.101.0)
  with **WinLibs MinGW-w64** (installed via `winget install BrechtSanders.WinLibs.POSIX.UCRT`)
  providing `dlltool.exe`/`gcc`/`ld`. If MSVC Build Tools are installed later, `rustup default
  stable-x86_64-pc-windows-msvc` restores the default MSVC target without code changes.
- **Frontend stack confirmed:** React 19 + TypeScript 7 + Vite 8; tests with Vitest 5 + Testing
  Library + jsdom. No router dependency: hash-based section switching in `App.tsx`.
- **Frontend serving:** during development Vite (127.0.0.1:5173) proxies `/api` to FastAPI
  (127.0.0.1:8000). For a single-process run, a production build in `frontend/dist` is served by
  FastAPI at `/`.
- **Python environment:** system Python 3.11.9 with preinstalled dependencies (no venv created);
  `backend/pyproject.toml` documents dependencies and pytest settings.
- **Database in Phase 1:** `tasks`, `task_events`, `audit_logs`, `settings` tables created by
  Alembic revision `0001_initial`; migrations run automatically at backend startup.
- **Engine auth:** every `/v1` route (including `/v1/health`) requires `X-Meridian-Token`
  (constant-time comparison); the token is generated per backend launch and passed to the child
  process via environment only. The engine refuses to bind non-loopback addresses.
- **Settings API:** `GET /api/settings` and `PATCH /api/settings/browser` persist the Stealth
  Compatibility Mode flag (default `false`) and write an audit-log entry on change. The engine
  consumes the flag as of Phase 2.

## 12. Phase 2 implementation notes (engine)

- **CDP client:** custom `cdp.rs` (tokio-tungstenite, request-id → oneshot map, broadcast events,
  30 s call timeout, pending calls failed on close). No `chromiumoxide` dependency.
- **Launch:** Chrome/Edge located via `MERIDIAN_CHROMIUM_PATH`, `CHROME_PATH` then standard
  install paths; `--headless=new --remote-debugging-port=0 --user-data-dir=<temp>`; console
  window suppressed on Windows; `DevToolsActivePort` read from the profile directory.
- **Pages:** `Target.createTarget` + `Target.attachToTarget(flatten)`; `Page.enable`,
  `Runtime.enable`; `Emulation.setDeviceMetricsOverride` 1440×900. Page ids are `page-N`.
- **Waiting:** `document.readyState` polling for `dom_content_loaded`/`load`; `network_idle`
  adds a 600 ms quiet period on `performance.getEntriesByType('resource').length` (≤ 6 s extra).
- **URL policy:** http/https only, no URL credentials, private/loopback/link-local/metadata
  targets blocked unless the engine process was started with `MERIDIAN_ENGINE_ALLOW_PRIVATE_HOSTS`
  (test fixtures only; metadata stays blocked). Enforced before every navigation.
- **Stealth Compatibility Mode:** compatibility only — regular desktop UA override; never hides
  `navigator.webdriver`, never bypasses CAPTCHA/bot detection/rate limits.
- **Obscura:** not installed; adapter returns typed `Unsupported` (HTTP 501). Chromium is the
  supported engine.
- **Engine API surface:** `GET /v1/health`, `POST /v1/shutdown`, `GET|POST /v1/sessions`,
  `GET|DELETE /v1/sessions/{id}`, `GET /v1/sessions/{id}/events` (SSE),
  `POST /v1/sessions/{id}/pages`, `GET|DELETE /v1/sessions/{id}/pages/{pid}`,
  `POST .../navigate|evaluate|dom|accessibility|screenshot`.
- **Lifecycle:** supervisor stops via authenticated `/v1/shutdown`; engine emits
  `session.closed` to end SSE streams, closes sessions/browsers, and exits; main calls
  `shutdown_all` once after the HTTP server returns.

## 13. Phase 3 implementation notes (Python intelligence layer)

- **Modules:** `meridian/ai/` (`nim_client.py`, `schemas.py`, `prompts.py`, `json_utils.py`,
  `errors.py`), `meridian/agents/` (`state.py`, `control.py`, `graph.py`), `meridian/tasks/`
  (`repository.py`, `events.py`, `runner.py`), `meridian/api/routes_tasks.py`.
- **Task lifecycle:** `created → queued → running ↔ paused / awaiting_approval → completed |
  failed | cancelled`. Commands never run work in a request; `TaskRunner` schedules background
  asyncio workers bounded by a semaphore (`TASK_MAX_CONCURRENT`, default 2). Workers use a fresh
  compiled graph per run with a shared `AsyncSqliteSaver` (`data/checkpoints.sqlite`,
  `thread_id = task_id`, `recursion_limit = 120`).
- **Graph:** 12 nodes (`intent`, `planning`, `risk_assessment`, `approval`, `website_selection`,
  `observation`, `extraction`, `verification`, `validation`, `recovery`, `report`, `completion`).
  Node wrapper enforces `TASK_NODE_TIMEOUT_SECONDS`, emits `node.started`/`node.completed`/
  `node.failed` and checks pause/cancel at every boundary (`TaskPaused` / `CancelledError`).
- **Verification:** deterministic evidence-first: normalized quote (≥ 12 chars) must be a verbatim
  substring of the fetched page text; extraction forces `source_url` to the fetched page; the LLM
  never assigns verification status. Completed only with ≥ 1 verified claim, else failed (report
  still saved).
- **Approvals:** `interrupt()` inside the `approval` node; the API records the decision in the
  `approvals` table and resumes with `Command(resume=...)`. On re-run the node reads the decided
  DB row (source of truth); if still pending it fails closed with a `system` rejection.
- **Prompt-injection separation:** static system prompts include `CHANNEL_RULE`; untrusted text is
  wrapped in `<untrusted_content source="…">` with case/whitespace-tolerant delimiter defanging;
  the extract prompt places task text, URL, title and page text inside one untrusted envelope.
- **LLM client:** `NimClient` (httpx) retries 429/5xx/network errors with exponential backoff
  (cap 5 s, `Retry-After` honoured); no retry on timeout; 401/403 stops; explicit-only
  `NVIDIA_MODEL_FALLBACKS`; `complete_json` does one repair call; `llm_calls` stores metadata only.
- **Events/SSE:** `task_events` append-only with locked `seq = max+1` and redacted payloads;
  in-process `TaskEventHub` for live SSE; stream replays persisted events after `after_seq`/
  `Last-Event-ID` in 500-event pages, dedupes by `seq`, heartbeats every 15 s and ends on terminal
  events. Single backend process only.
- **Restart behavior:** `mark_interrupted_tasks_paused` converts leftover queued/running tasks to
  `paused` (`interrupted_by_restart`); resume is manual from the checkpoint. Approval-waiting
  tasks survive restart because the decision is in the DB and the graph checkpoints the interrupt.
- **Database:** migration `0002_phase3` adds `tasks.result_json`, `plans`, `llm_calls`, `approvals`,
  `visited_pages`. Checkpoints live in a separate `data/checkpoints.sqlite`.

## 14. Phase 4 implementation notes (browser interaction)
- **Engine actions:** `meridian-browser` adds `BrowserAction` (tagged enum, `deny_unknown_fields`)
  with independent Rust validation (selector ≤400 chars/no control chars/no `javascript:`; text
  ≤10,000; form fields 1–50; wait timeout 100–30,000 ms; scroll 1–20,000; named keys or single
  printable ASCII). `ChromiumCdpEngine::perform_action` runs CDP/JS helpers (`js_click`,
  `js_type`, `js_scroll`, `wait_for_element`, `js_select`, `press_key` via
  `Input.dispatchKeyEvent`, `fill_form`, `js_submit_form`, `js_paginate`,
  `settle_after_navigation`), returns `{page_id, action, url, title, elapsed_ms, detail}` without
  echoing typed values, and maps failures to `ElementNotFound` (404 `element_not_found`) /
  `ActionFailed` (400 `action_failed`). Selector-less `js_paginate` only follows `rel=next`
  links. New route `POST /v1/sessions/{id}/pages/{page_id}/actions`; capabilities include
  `"actions"`; events `action.completed`/`action.failed`.
- **Python action layer:** `meridian/actions/schema.py` (strict Pydantic union, `parse_action`,
  `action_to_engine_dict`, `InteractionConfig{allowed_actions, allowed_hosts}`),
  `meridian/actions/policy.py` (deterministic `classify_risk`, `evaluate_policy`,
  `build_target_inspection_script`/`assess_target_risk`, `host_allowed`). Risk classes: `low`
  vs `consequential`; `submit_form`, Enter/Space key presses (with or without selector),
  consequential click/paginate selectors, and low-risk click/paginate targets whose read-only
  DOM inspection shows submit/reset controls, consequential text/form action or `javascript:`
  links are `consequential` and require human approval. Inspection failure fails closed.
- **Interaction service:** `BrowserInteractionService` owns per-task in-memory
  `BrowserSessionState` (session id, page id, URL, title, headless flag) with per-task locks and
  tracked action tasks; exclusive with an active research worker (`task_busy`). `navigate`
  validates URL policy, enforces `allowed_hosts` before session creation and on the final URL
  after navigation, blocks navigation while a browser-action approval is pending
  (`approval_pending`), blocks non-challenge navigation during an open challenge, emits
  `browser.session_started`/`browser.navigated`/`browser.navigation_failed`, and checks for a
  challenge. Low-risk actions execute inline (`action.requested`/`started`/`completed`/`failed`/
  `cancelled`); consequential actions persist `browser_actions` (`awaiting_approval`) and an
  `approvals` row (`action_type="browser_action"`, payload bound to action id, session id, page
  id, URL) and return 202 without an engine call. Approval release always re-reads the approvals
  row and requires matching action/session/page/URL context (else fails closed with
  `page_changed`/`approval_required`). Typed/selected values are masked in views/events and the
  stored request is scrubbed to its masked form once the action settles.
- **Challenge flow:** `meridian/browser/challenge.py` deterministically detects
  `cloudflare_challenge`/`captcha_challenge`/`access_challenge` from page snapshot signals
  (URL tokens only supplement content evidence). Detection only — no solving/token
  extraction/bypass/stealth. Task goes `needs_intervention`; `open_visible_for_challenge` opens a
  headful Chromium session pinned to the challenged URL/session/page; `recheck_challenge`
  requires the same session/page, re-snapshots and either keeps `needs_intervention` or resolves
  and resumes; `mark_challenge_unavailable` closes the session and fails the task with
  `source_unavailable`. While open, only the exact challenged URL can be opened for manual
  intervention.
- **Persistence/API/UI:** migration `0003_phase4_interaction` adds `browser_actions` and
  `browser_challenges`; `needs_intervention` task status; `routes_browser.py` exposes live view,
  navigate, actions, action/challenge lists and challenge visible/recheck/unavailable;
  `TaskRunner` handles `browser_action` approvals and cleans browser state on cancel/delete/
  retry/shutdown. Frontend adds real New Task, Live Browser and Task History pages backed only by
  the API, with polling (2–4 s), stale-response guards and disabled controls while busy.

## 15. Phase 4 low-RAM browser optimizations (inspired by `context-dot-dev/blood-browser`)
Evaluated for design ideas only (MIT-licensed, ~26 MB headless browser in the Blood language);
Chromium CDP remains the primary runtime (blood-browser is not a Windows-native drop-in and has
no visible window for manual CAPTCHA handoff).
- **Lean Rust HTML → Markdown + structured extraction:** new dependency-free
  `meridian-browser/src/extract.rs` (`extract_html(html, max_chars) -> ExtractedPage{markdown,
  length, truncated, structured{title, description, headings, links, text_length, word_count}}`;
  default 200,000 chars / hard cap 500,000). Strips `script`/`style`/`noscript`/`template`/`svg`,
  converts headings/paragraphs/links/lists/bold/italic/code, allows only `http`/`https`/`mailto`/
  relative links (scheme resolved after stripping ASCII whitespace/control chars) with Markdown
  escaping of link text/destination, parses `<title>` as raw text, separates table cells, decodes
  basic entities with bounded lookahead. Engine route
  `POST /v1/sessions/{id}/pages/{page_id}/extract` (`{selector?, max_chars?}`, selector
  validated ≤400 chars/no control chars) fetches HTML via `dom_html` (500k HTML cap) and extracts
  in Rust, propagating `dom_truncated` into `truncated` and exposing both; invalid CSS selectors
  are caught and mapped to `400 invalid_configuration`; emits `extraction.completed`, capability
  `"extract"` (10 capabilities total). Python `EngineClient.extract` +
  `BrowserInteractionService.extract` + API route `POST /api/tasks/{id}/browser/extract`
  emitting `browser.extracted` (engine invalid selector → `422 invalid_selector`).
- **Optional non-essential asset blocking in read-only mode:** `LaunchConfig.block_non_essential_assets`
  (default false); engine `CreateSessionRequest.block_non_essential_assets`; Chromium sends
  `Network.enable` + `Network.setBlockedURLs` for image/font/media URL patterns
  (`*.png*`, `*.woff*`, `*.mp4*`, etc. — 21 patterns) when enabled while HTML/CSS/JS still load.
  The blocking is pattern-based (documented limitation: extensionless/unusual asset URLs may
  load and substring patterns may over-block; a resource optimization, not an access-control
  boundary). Backend `NavigateRequest.read_only` maps to session `block_non_essential_assets`
  (reconfigures session when `read_only` or `headless` changes); `BrowserSessionState.read_only`;
  live/navigate responses and `browser.session_started`/`browser.navigated` events expose
  `read_only`.
- **Bounded page/session lifecycle cleanup:** engine `EngineLimits` defaults `max_sessions=4`,
  `max_pages_per_session=4`, `session_idle_ttl_seconds=900`, `page_idle_ttl_seconds=300`,
  `reap_interval_seconds=30`, overridable via env `MERIDIAN_ENGINE_MAX_SESSIONS`,
  `MERIDIAN_ENGINE_MAX_PAGES_PER_SESSION`, `MERIDIAN_ENGINE_SESSION_IDLE_TTL_SECONDS`,
  `MERIDIAN_ENGINE_PAGE_IDLE_TTL_SECONDS`, `MERIDIAN_ENGINE_REAP_INTERVAL_SECONDS` (clamped;
  `/v1/health` exposes `limits`). Session creation is serialized (`create_lock`) and evicts
  least-recently-active idle sessions before launching (headless preferred, busy skipped;
  `session.closed` reason `evicted`, 2 s close timeout); Chromium evicts the least-recently-active
  page (activity timestamp, then creation order) via `Target.closeTarget` only after the new
  target exists; page/session activity timestamps are touched on use; `main.rs` runs a background
  reaper closing idle pages/sessions (`idle_timeout`, 2 s close timeout) that skips busy sessions
  (engine lock held) and never auto-reaps visible/headful sessions (manual challenge intervention).
  Backend `navigate` uses one two-attempt loop over `navigate`/`new_page` for `page_not_found`
  and `session_not_found`; `recheck_challenge` clears/closes stale state on expiry (409);
  `extract`/actions map expired pages/sessions to honest 409s.

## 16. Phase 5 multi-website research
- **Shared normalized result model:** `backend/meridian/research/models.py` defines
  `ResearchResult` (required normalized fields: `source`, `adapter`, `url`, `canonical_url`,
  `title`, `snippet`, `content`, `retrieved_at`, `evidence`, `status`, `error`, `metadata`,
  `content_hash`, `http_status`) and `Evidence{text, source_url, kind, retrieved_at}`. Statuses:
  `ok`, `source_unavailable` (`display_status="Source Unavailable"`, empty content/evidence, no
  hash) and `failed`. `ok_result` computes `content_hash` (sha256 of stripped content), bounds
  title/snippet/content/evidence, and adapters validate all excerpts through `make_evidence`.
- **Adapters (`backend/meridian/research/`):**
  - `general.py` (`general_web`): browser-rendered path through the task's real Chromium
    session (`ResearchDeps.browser_fetch`: `new_page` + `CHALLENGE_SNAPSHOT_SCRIPT` +
    deterministic `detect_challenge`, page closed in `finally`). The final URL after redirects is
    re-validated against URL policy (loopback/private/metadata rejected, fixture override
    respected). Challenges → Source Unavailable; URL-policy block (`invalid_url`) → Source
    Unavailable with `BLOCKED`; empty rendered text → Source Unavailable; other engine failures
    → failed. Content bounded by `task_page_text_limit`; `http_status` is unknown (`None`) for
    browser-rendered pages.
  - `github.py` (`github`): public REST API `/repos/{owner}/{repo}` + `/readme` raw, or
    `/search/repositories` for `type=repositories` searches; only repository root URLs are
    claimed (issues/blob/tree/other GitHub subpages fall back to browser-rendered general web).
    Optional `GITHUB_TOKEN` bearer,
    `X-GitHub-Api-Version: 2022-11-28`; 401/403/404/410/429/451 (incl. rate limit) → Source
    Unavailable; 5xx → failed; missing README stays ok with `readme_status` metadata.
  - `youtube.py` (`youtube`): documented public oEmbed metadata + browser-rendered public watch
    page (`watch`, `youtu.be`, `shorts`, `embed`, `live` video IDs); no unofficial transcript
    endpoints, no login/consent bypass; challenge/empty page/oEmbed 4xx → Source Unavailable.
  - `reddit.py` (`reddit`): public `.json` endpoints (post with top comments, subreddit hot,
    search) with descriptive User-Agent and `Accept: application/json`; 401/403/404/410/429/451,
    non-JSON block pages and removed/empty posts → Source Unavailable; 5xx → failed.
  - `x_adapter.py` (`x`): documented X API v2 `GET /2/tweets/{id}` with author expansion and
    public metrics, bearer token from `X_BEARER_TOKEN`; no token or non-post URL → Source
    Unavailable without any network call; 401/403/404/429/451 → Source Unavailable.
- **Registry (`registry.py`):** `AdapterRegistry` routes URL → specialized adapter or general web
  fallback (`adapter_for`), exposes metadata without secrets (`describe()`), and converts
  `SourceUnavailableError`/`SourceFetchError`/unexpected exceptions into honest normalized
  results (cancellation propagates). `GET /api/settings` includes `research` adapter metadata and
  token-configured booleans (never secret values).
- **Workflow integration (`agents/graph.py`):** new `research` node runs platform adapters
  (GitHub/YouTube/Reddit/X) before `observation`, which runs the browser-rendered general web
  path; both write through shared `record_research_result` (persist `visited_pages` with
  `source_adapter`/`source`/`snippet`; emit `page.fetching`/`page.fetched`/`page.failed`/
  `research.result` and `source.unavailable`; loaded results feed extraction/verification).
  Recovery returns to `research`. Full normalized results (including evidence) are stored in
  `tasks.result_json["research_results"]`; report marks unavailable/blocked sources and adapter
  provenance. If every attempted source is unavailable/failed the task still fails honestly with
  `no page could be fetched: ... Source Unavailable ...`.
- **Persistence:** migration `0004_phase5_research` adds nullable `source_adapter`, `source`,
  `snippet` to `visited_pages`; `VisitedPage` model and task repository return them.
- **Config:** `GITHUB_TOKEN`, `X_BEARER_TOKEN` (SecretStr, env/.env only) and
  `RESEARCH_HTTP_TIMEOUT_SECONDS` (default 20 s, 1–120).
- **Tests:** fixture suites `test_research_adapters.py` (normalized model, routing, per-adapter
  success/unavailable/failure/bounds, no secret leakage), `test_research_workflow.py` (graph with
  all adapters, mixed general/platform sources, all-unavailable honest failure, settings API),
  `test_research_integration.py` (real Rust engine + Chromium: JS-rendered fixture page verified,
  fixture challenge reported Source Unavailable), and opt-in `test_live_research.py`
  (`MERIDIAN_RUN_LIVE_RESEARCH=1`; honesty invariants for real network calls, default skipped).

## 17. Phase 6 extraction and verification

- **LLM-generated task-specific schema (`meridian.extraction`):** a dedicated NIM call
  (`purpose="schema"`, system prompt marked as the schema generation node, fetched prompt/refined
  question/key questions wrapped in one `<untrusted_content>` envelope) produces a
  `TaskSchemaOut` (`name`, `description`, `identifier_field`, `fields[{name, description, type,
  required}]`, 1–12 unique snake_case fields, allowed types `string|url|date|number|integer|
  boolean|list_string`, reserved names rejected). `schema.py` materialises it into a dynamic
  Pydantic model (`extra="forbid"`, `Strict*` types, optional fields default `None`) and a JSON
  Schema payload persisted in `tasks.output_schema_json` (also stored in result/state and
  returned by `GET /api/tasks/{id}/results`). There is no hardcoded per-task schema; failure to
  generate a schema marks a task `Extraction Failed` honestly (no crash, no verified output).
- **Extraction models/pipeline:** the extraction prompt receives the generated schema JSON and
  must return `{"records":[{"values": {field: value}, "evidence": [{"field", "quote",
  "confidence"}]}]}`. `ExtractionOut` validates the outer shape; each record's `values` is
  validated against the dynamic Pydantic model. `build_records_and_claims` builds normalized
  records plus claims carrying `field`, `value`, `entity`, `quote`/`evidence_text`,
  `source_url` (pinned to the fetched page), `retrieved_at`, extraction method,
  `confidence`/`uncertainty`; malformed records/LLM failures emit honest `extraction.failed`
  placeholders (`extraction_failed`) instead of dropping data silently.
- **Deterministic verification engine (`meridian.verification.engine.verify_extraction`):**
  pure function over claims, records, generated schema, visited pages and clock. Checks:
  URL validation (public URL policy unless fixture override), source availability tracking,
  evidence-quote presence/quality (12–2000 normalized chars), verbatim quote containment in
  fetched page text, schema field membership, value quality by field type (URL/date/number/
  boolean/list), freshness against `VERIFICATION_MAX_AGE_DAYS`, confidence threshold
  (`VERIFICATION_MIN_CONFIDENCE`) as a downgrade-only check, duplicate detection
  (source+entity+field+value+quote signature), cross-source comparison (distinct-source
  corroboration and conflicting normalized values for the same entity/field → all involved
  claims become `Conflicting Evidence`), and missing required fields (synthetic `Unverified`
  missing-field claims; record `missing_fields`). Exact states/labels: `verified` ("Verified"),
  `partially_verified` ("Partially Verified"), `conflicting_evidence` ("Conflicting Evidence"),
  `unverified` ("Unverified"), `source_unavailable` ("Source Unavailable"),
  `extraction_failed` ("Extraction Failed"). Only all-passing evidence yields `Verified`; the
  LLM assertion/confidence alone can never verify anything. Unavailable pages without claims
  get synthetic `Source Unavailable` claim+record entries; record status aggregates its field
  claims with severity precedence.
- **Workflow (`agents/graph.py`):** `extraction` node generates/persists the schema once per
  task, calls extraction per loaded page, validates and persists records/claims, emits
  `schema.generated`/`schema.failed`, `extraction.failed`, `claims.extracted`; verification node
  calls `verify_extraction` and emits `claims.verified` with per-state counts; report node
  renders markdown only from verified/attributed data plus honest unverified/unavailable
  sections, an optional verified-records table, schema name and verification-state summary;
  result includes `schema`, `records`, `verification_summary`, `unavailable_sources`,
  `duplicates`, `conflicts`, enriched `claims`, `sources` with `retrieved_at`. Retry resets
  `output_schema_json`.
- **APIs (`api/routes_tasks.py`):** `GET /api/tasks/{id}/results` (status, question,
  generated_at, schema, records, verification_summary, report_markdown, verified/unverified
  counts, error; empty safe defaults) and `GET /api/tasks/{id}/evidence` (claims, records,
  sources, visited pages, unavailable_sources, duplicates, conflicts, research_results,
  verification_summary, report_markdown). Both return 404 `task_not_found` for unknown tasks.
- **Frontend:** `ResultsPage` (task picker, summary badges, task-specific schema field table +
  JSON Schema toggle, dynamic-column records table with per-field verification pills, report
  viewer + Markdown download) and `EvidencePage` (status/search filters, claim cards with
  quote, source link, retrieval time, extraction/verification method, confidence/uncertainty,
  expandable deterministic checks, conflicts, duplicates, sources/unavailable sources, visited
  pages). Both use real `/results` and `/evidence` API data and every visible control works.
- **Config:** `VERIFICATION_MAX_AGE_DAYS` (default 30, 1–3650) and
  `VERIFICATION_MIN_CONFIDENCE` (default 0.5, 0–1).

## 18. Phase 7 voice assistant

- **Package `meridian.voice`:**
  - `text.py`: script detection (Telugu Unicode block), romanised-Telugu lexicon
    (`TELUGU_ROMANIZED_WORDS`) and input style detection (`en`/`te`/`tenglish`),
    `segment_for_tts` language-aware segmentation (Telugu script and romanised Telugu words vs
    English words, punctuation-aware), and `assess_transcript` (empty / too short /
    low-confidence / high no-speech probability -> unclear with safe user message).
  - `vad.py`: `SileroVad` (MIT, bundled ONNX via `silero-vad`; 16 kHz, 512-sample/32 ms frames),
    `VadConfig` from settings, and `VadSegmenter` frame state machine emitting `speech_start`,
    `speech_end` (with min-speech/pad/silence windowing) and `speech_discard` for too-short
    speech. If Silero cannot load the session emits `vad.fallback` and processes audio without
    automatic segmentation (honest fallback, never pretends VAD works).
  - `stt.py`: providers behind a common protocol (`available()`, `transcribe(pcm, language)` ->
    `STTResult` with text/language/provider/latency/confidence/no_speech_prob/attempts):
    - `TinyAsrProvider`: Telegram TinyASR (`dkaraush/tinyasr` Apache-2.0 engine/models + PyPI
      GPL-3.0-or-later `tinyasr` CLI as separate tool) via `tinyasr stream` over stdin 16 kHz mono
      s16le PCM (no temp audio files), JSON-lines `commit` events joined with `join` flags;
      pinned language packs `en-es-it-pt` (language `en`) and `ta-te-kn-ml` (language `te`);
      optional local Silero VAD path via `VOICE_TINYASR_VAD_PATH` / default under data dir.
    - `FasterWhisperProvider`: local CTranslate2 `base` model (CPU/int8), Telugu decoding for
      `te`/`tenglish`, confidence from `exp(avg_logprob)`, no-speech probability.
    - `MoonshineSttProvider`: English-only Tiny Streaming model via `moonshine-voice`; explicitly
      rejects Telugu/Tenglish (`unsupported_language`) after testing rather than assuming support.
    - `SttRouter`: ordered route per style (`en`: tinyasr -> faster_whisper; `te`: tinyasr ->
      faster_whisper; `tenglish`: faster_whisper) with honest attempts trace and
      `fallback_used` flag; never returns fabricated text on failure.
  - `tts.py`: `MoonshineTtsProvider` (English via `moonshine-voice tts` CLI, ephemeral OS temp
    output removed immediately, `PYTHONIOENCODING=utf-8`), `PiperVoiceProvider` (ONNX voices via
    `piper-tts`: `en_US-amy-medium`, `te_IN-venkatesh-medium`), and `TtsService` route with
    `segment_for_tts`, per-segment provider attempts/fallback, 16 kHz resampling, 60 ms
    inter-segment silence, duration/latency/segments metadata. English route: moonshine_tts ->
    piper_en; Telugu: piper_te; Tenglish: segmented en/te synthesis.
  - `schemas.py`/`audio.py`: dataclasses/Pydantic schemas, PCM<->WAV helpers, resampling,
    duration, silence, base64; nothing writes raw audio to disk.
  - `commands.py`: deterministic parser for voice commands with optional wake phrase ("hey
    meridian", "ok meridian", "meridian"), English and romanised Telugu verbs:
    - `create_task`: "create/new/add [research] task ...", "research/look into/find out about/
      investigate ...", "kotha task ...";
    - lifecycle: `start_task`, `pause_task`, `resume_task`, `cancel_task`, `retry_task` with a
      task id (or selected session task), including romanised Telugu phrases ("pause cheyyi",
      "start cheyyi", "approve cheyyandi", ...);
    - `approve` / `reject` (also accept/deny) with an approval id or task id shorthand and
      optional "because <reason>";
    - `select_task`; `help`; `unknown` (`error_code="unrecognized_command"`).
    `VoiceCommandExecutor` reuses the same `TaskRunner` methods and approval service as typed
    commands and returns `CommandResult` (intent, ok, speech, task_id, approval_id,
    error_code). Mutations require an explicit id or a selected session task; there is no
    global auto-selection of a sole task/approval. The starting/selected task context is
    validated on session start and reconciled if deleted mid-session
    (`task_not_found`/`task_id_required`/`approval_id_required`, no mutation).
    `intent="unclear"` is emitted by the session `assess_transcript` guard (empty / too short /
    low confidence / high no-speech), never by the parser, and never changes task state.
  - `service.py`: `VoiceService` builds providers from settings, exposes `status()` (enabled,
    processing_location/remote disclosure, modes/languages, STT/TTS routes and provider
    availability/licences, VAD info, limits), `session_info()`, sync `synthesize()` and
    awaitable `synthesize_async()` (used by REST and WebSocket paths); computes disclosure
    text from provider `processing_location`; alias `moonshine` -> `moonshine_tts`.
  - `tts.py` cancellation: `MoonshineTtsProvider.synthesize_async` runs the CLI via
    `asyncio.create_subprocess_exec` and terminates/kills/reaps it on timeout or cancellation.
    Piper synthesis is in-process native ONNX (lock-serialised) run via `asyncio.to_thread`;
    cancellation discards the result immediately but cannot interrupt the native call mid-call.
  - `session.py`: `VoiceSession` WebSocket state machine: `session.start {mode, language,
    task_id?}` (validates that `task_id` exists) -> `session.ready` + `status idle`;
    `audio.start` -> `status listening`; `audio.chunk` base64 PCM16 (resampled to 16 kHz if
    needed, <=64 KB/message); `audio.stop`; PTT buffers + VAD speech_end (or `audio.stop`
    finalize / max utterance limit); live VAD segmentation with interim
    `transcript.partial` at `VOICE_INTERIM_INTERVAL_MS` and final utterance processing;
    `mute`, `stop`, `cancel`, `interrupt`, `speak {text, language?}`, `session.end`.
    `stop` is graceful (finishes listening and processes any buffered speech), `cancel`
    discards buffered/in-flight work and bumps the epoch, `interrupt` cancels in-flight
    STT/TTS and audio playback. Epoch/generation tokens discard stale interim/final results
    and TTS audio. Synthesis over WS is bounded to one in-flight `speak` per session (a newer
    request cancels the previous one); TinyASR and Moonshine TTS subprocesses are killed and
    reaped on cancellation, while in-process faster-whisper/Moonshine STT and Piper workers
    discard their result on cancellation after the native call finishes in the worker thread.
    Final clear transcript goes through `VoiceCommandExecutor` (TaskRunner + approvals), audit
    log `voice.command` records intent/ok/mode/language/session only (never transcript/audio),
    then `command.result`. Unclear speech emits `transcript.final` (unclear) +
    `command.result` (intent unclear, ok false) without touching task state. TTS over WS emits
    `tts.audio` (16 kHz PCM16 base64, provider/processing/segments metadata) or `tts.error`.
    Raw audio never persisted or logged.
- **API `api/routes_voice.py`:** `GET /api/voice/status`, `POST /api/voice/synthesize {text,
  language}` (awaits `VoiceService.synthesize_async`), `WS /api/voice/ws` (Origin allow-list:
  configured frontend origins + same-host origin; protocol validation; session runs until
  `session.end`/disconnect; closed cleanly after session loop). `main.py` creates
  `app.state.voice` in lifespan and supports `voice_backend` factory/instance injection for
  tests. CSP `connect-src 'self'` permits same-origin WS; `Permissions-Policy
  microphone=(self)` allows browser capture only on this origin.
- **Frontend:** `src/voice/audio.ts` (`Pcm16StreamEncoder` streaming linear resampler to 16 kHz
  PCM16 base64, `VoiceAudioCapture` using `getUserMedia` + AudioWorklet
  `/voice-worklet.js` with ScriptProcessor fallback, `Pcm16Player` in-memory Web Audio playback
  with stop/interrupt), `src/pages/VoicePage.tsx` (status/disclosure/provider/licence panel,
  language/mode/task context selection, connect/disconnect, PTT hold button with pointer +
  Space/Enter keys, live start/stop, mute, stop, cancel, interrupt, TTS speak form with
  AbortSignal + generation-token guard so interrupt/cancel/disconnect abort in-flight synthesis
  and never start stale playback, live transcript partial/final/unclear, listening status
  indicator, activity timeline, every visible control wired to real endpoints/WS),
  `public/voice-worklet.js`; `api/client.ts` adds voice types, `getVoiceStatus`,
  `synthesizeSpeech(text, language, signal?)`, `voiceWebSocketUrl` (abort errors preserve
  `AbortError`); Vite proxy `/api` has `ws: true`; `App.tsx` routes the Voice page (placeholder
  removed) and footer badge Phase 7.
- **Config:** `VOICE_*` settings (enabled/model dir/STT routes/TinyASR/whisper/Moonshine/whisper
  model cache/TTS routes/Piper/Moonshine TTS/VAD thresholds/unclear confidence/max utterance/
  interim interval) with resolved path properties; optional `backend[voice]` extras.
- **Evaluation:** `scripts/voice_setup.ps1` (idempotent pinned downloads: TinyASR VAD/LID/model
  packs with SHA-256, Piper en/te voices, faster-whisper/Moonshine caches, FLEURS EN/TE test
  TSV + 30 audio files); `scripts/voice_eval.py` (90-utterance set: 30 FLEURS EN + 30 FLEURS
  TE real human audio + 30 SYNTHETIC Piper-rendered Tenglish clearly labelled; WER/CER/latency
  per engine/language; unsupported language probes actually executed; TTS provider + route
  latency/RTF/non-silent/segmentation; resumable cache keyed by model configuration with
  content-hash fingerprints for local model files and no legacy-key migration; outputs
  `docs/voice_eval_results.json` (local paths sanitised) and `docs/VOICE_EVALUATION.md`). Not
  tested/documented: whisper.cpp, AI4Bharat IndicF5, real Tenglish human speech, physical
  microphone.

## 19. Phase 8 desktop automation and exports
- **Technology evaluation** (`backend/meridian/desktop/provider.py`, exposed via
  `GET /api/desktop/capabilities` and the Desktop Automation UI): Windows UI Automation is the
  chosen OS accessibility API; `pywinauto` 0.6.9 `uia` backend is the primary adapter (live
  probe, ~ms, real window/control inspection, Invoke/Value patterns); `uiautomation` 2.0.29 is
  evaluated as an alternative (not adopted, fewer high-level wrappers); `pyautogui` coordinate
  input/screenshots, AutoHotkey/AutoIt and WinAppDriver are recorded as rejected/not adopted
  (no coordinate/keyboard-hook/screen-capture surface). Capabilities report live
  `available`/`usable`, package versions, probe latency/window count, limits and limitations.
- **Backend module** (`backend/meridian/desktop/{errors,schemas,provider,repository,service}.py`,
  `api/routes_desktop.py`, migration `0005_phase8_desktop_exports.py`): separate `desktop_actions`
  table and `/api/desktop/*` routes, independent of browser actions/tasks/approvals. Strict
  Pydantic schemas: `focus_window`, `invoke`, `set_text`, `close_window` with target selector
  (`control_type`/`name`/`automation_id`/`class_name`/`index`), text limits/control-char checks,
  `extra="forbid"`. Read-only `GET windows`, `GET windows/{handle}` inspection returns UIA
  metadata only (never control values; password flag included) and `POST dry-run` previews
  effect/risk/checks/masks text. `POST /api/desktop/actions` persists `pending_approval` only;
  `POST /api/desktop/actions/{id}/decision` approves/rejects. Approval is a conditional DB
  UPDATE `pending_approval -> executing` (single-use across processes) then provider execution
  re-verifies window binding (handle/pid/class/title/control_type) and target fingerprint
  (path/control_type/name/automation_id/class_name/is_password), failing closed (`window_changed`/
  `target_changed` 409) if anything changed; `close_window`/`focus_window` supported with
  honest provider errors. Reject never executes; both settle and scrub typed text from SQLite
  (API always masks `text` as `***` with `text_chars` preserved idempotently). Startup recovery
  fails `executing`/`approved` rows (`interrupted_by_restart`) and scrubs text. Audit actions:
  `desktop.window.inspect`, `desktop.action.dry_run`, `desktop.action.request`,
  `desktop.action.decision`, `desktop.action.executed`, `desktop.action.recover`.
- **Exports module** (`backend/meridian/reports/{errors,builders,service}.py`,
  `api/routes_exports.py`, `Export` model): whitelisted task result fields + visited pages,
  recursively `redact_mapping`-redacted; `xlsx` (Summary/Records/Claims/Sources/Report via
  openpyxl), `csv` (record rows via stdlib csv, UTF-8 BOM, formula prefix neutralized on cells
  and headers, unique headers), `json` (full redacted structured dataset) and readable `docx`
  (report markdown → headings/lists, metadata, verification summary, records/claims/sources
  tables via python-docx). Formula-like strings in xlsx forced to text `data_type="s"`;
  XML-illegal chars stripped. Files are stored under `EXPORT_DIR` (default `data/exports`) with
  server-generated basenames, written atomically via temp file + `os.replace`, served with
  attachment media types and validated against path traversal (strict basename + resolved parent
  check) on download/delete. Delete removes file before DB row (honest failure); task delete
  cleans up export files before cascade; `export.create`/`export.delete` audited. Endpoints are
  sync `def` (FastAPI threadpool): `GET /api/export-formats`, `POST/GET /api/tasks/{id}/exports`,
  `GET /api/exports/{id}/download`, `DELETE /api/exports/{id}`.
- **Config:** `DESKTOP_ENABLED` (default true; false -> 503 `desktop_disabled`),
  `DESKTOP_MAX_WINDOWS`, `DESKTOP_MAX_ELEMENTS`, `EXPORT_DIR`; migration `0005` creates `exports`
  and `desktop_actions` tables/indexes; backend dependencies `openpyxl`, `python-docx`,
  `pywinauto` (Windows marker).
- **Frontend:** `DesktopPage.tsx` (capabilities/technology evaluation/limitations, live window
  list + control tree inspection with password flags, target selector populated with duplicate
  index, dry-run preview, request-approval workflow gated on fresh executable dry-run, pending
  desktop action cards with optional reason + Approve/Reject, masked typed-text count only,
  stale-response guard, honest unavailable/disabled states); `ResultsPage.tsx` adds server-side
  export format select, create, list with size, download link, delete with per-task stale-response
  guard; `App.tsx` adds Desktop Automation nav section and Phase 8 footer; `Icons.tsx` desktop
  icon; CSS additions; new `DesktopPage.test.tsx`, updated `App.test.tsx`, `ResultsPage.test.tsx`,
  fixtures.
- **Tests:** `backend/tests/test_exports_api.py` (formats/validation, parametrized xlsx/csv/json/
  docx roundtrip reopening + decompressed XML secret scan + formula safety + delete + audit +
  traversal/missing file + empty results + formula-safe/unique CSV headers + task-delete cleanup),
  `test_desktop_api.py` (fake provider: capabilities, honest disabled/unavailable, dry-run
  masking, schema validation, pending->reject/approve, binding/masking/scrub/audit, failure
  mapping, recovery incl. legacy `approved`), `test_desktop_windows_integration.py` (real Win32
  fixture via real pywinauto UIA: inspect, dry-run, approve set_text/invoke, renamed-window and
  closed-window fail-closed, close); frontend `DesktopPage.test.tsx` + Results/App updates.
- **Known limitations:** Windows-only real provider (non-Windows/tests use fake provider; honest
  unavailable UI); inspection returns accessible UIA metadata only (custom-drawn apps expose
  little); real provider integration test requires interactive Windows desktop; no coordinate
  clicking/keyboard hooks/screen capture by design; desktop actions are not reachable from
  LLM/task workflow (manual/explicit API only); `DOCX` is the readable document format (PDF not
  implemented); export deletion of legacy orphaned files/failed unlink logged; live NIM still
  BLOCKED without `NVIDIA_API_KEY`.

## 20. Phase 9 end-to-end testing and hardening
- **Engine client pooling:** `EngineClient` lazily creates and reuses one pooled
  `httpx.AsyncClient` per running event loop (`_http_client()`), exposing `aclose()`;
  `EngineSupervisor` caches clients per `(event loop, default timeout)` and closes them before
  engine start and on shutdown/terminate. Per-request `httpx.HTTPError` (including timeouts)
  raises `EngineUnavailable` without closing the shared pool, so concurrent tasks sharing the
  client are never torn down by another request's failure.
- **Rust health probe cache:** `meridian-browser` caches `probe_browser()` in a process-wide
  `OnceLock<Value>` so `/v1/health` does not spawn Chrome `--version` per call; environment
  overrides are resolved on first call only (session launch still resolves browser path/args
  live).
- **Voice runtime fallback:** `FasterWhisperProvider` builds models through `_build_model`;
  with `device=auto`, if CUDA model load/inference fails at transcribe time it rebuilds and
  caches a CPU `int8` model and retries once under the provider lock; explicit `device=cuda`
  surfaces the failure (`stt_failed`), never silently downgrading.
- **Test tooling:** `scripts/secret_scan.py` (git `--cached --others --exclude-standard` file
  list or filesystem fallback, credential patterns + configured env secret values, `.env`
  detection with env-template allowlist, exit code 1 on findings) and
  `scripts/performance_check.py` (real backend/engine/Chromium probe: health cold+40 warm,
  warm-up+3 small tasks, 300 KB page text/prompt bounds, live navigate/state/screenshot, RSS via
  psutil; explicit `PERF_BOUNDS` with pass/fail JSON). `scripts/test_all.ps1` order: Rust
  fmt/clippy/test/build → frontend vitest → frontend typecheck+build → secret scan → pytest.
- **Real-stack tests:** Playwright UI E2E (`test_e2e_playwright.py`), recovery
  (`test_recovery_integration.py` — real engine kill + graceful app lifespan restart/resume),
  security (`test_security_integration.py` — prompt-injection fixture, secret containment across
  prompts/logs/exports, headers/CORS/traversal), secret scanner and voice runtime tests.
- **Known limitations:** OS-level backend process kill/restart not tested (in-process lifespan
  restart only); live NIM BLOCKED; real GPU success path not tested; dependency advisory
  `orjson 3.13.0` transitive with no fix.
