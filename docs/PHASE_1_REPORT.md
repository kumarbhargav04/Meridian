# Phase 1 Completion Report — Application Foundation

Date: 2026-12-29 · Gate decision: **PASS** (one limitation documented: Obscura/browser ops are Phase 2)

## 1. Phase name and objective
**Phase 1 — Application Foundation.** Create the repository, set up the Python backend, the Rust
service skeleton, the frontend shell, the database, health checks, logging/configuration and run
scripts — verified with real commands and tests.

## 2. Features implemented
- Git repository initialized (`main`), `.gitignore` protecting `.env`, `data/`, build outputs.
- Rust Cargo workspace:
  - `meridian-browser` library: `EngineKind` (chromium/obscura), `LaunchConfig` (stealth OFF by
    default), typed `EngineError`. (Browser operations arrive in Phase 2.)
  - `meridian-engine` binary: Axum HTTP service on loopback with `GET /v1/health`; every route
    (including health) protected by constant-time `X-Meridian-Token` auth; JSON error envelope;
    rejects non-loopback bind addresses and short/missing tokens; `no-store` header; graceful shutdown.
- Python backend (FastAPI + pydantic-settings + SQLAlchemy 2.0 + Alembic):
  - `Settings` from env/.env (secret `NVIDIA_API_KEY` as `SecretStr`, never logged/returned).
  - Structured JSON logging with `task_id`/`correlation_id` context and a redaction filter
    (NVIDIA keys, bearer tokens, key=value pairs, cookies, sensitive mapping keys, tracebacks).
  - `EngineSupervisor`: generates a per-launch token, picks a free loopback port, spawns the
    engine, waits for a real authenticated health check, pumps engine output into logs (redacted),
    terminates on shutdown; app stays up in degraded mode with the real reason if the engine is missing.
  - Engine HTTP client with typed errors.
  - DB: Alembic migration `0001_initial` creates `tasks`, `task_events`, `audit_logs`, `settings`;
    SQLite WAL + foreign keys ON; migrations applied automatically at startup.
  - Endpoints: `GET /api/health` (live checks for Python, database, Rust engine, NVIDIA NIM
    configuration, installed Chrome/Edge), `GET /api/settings`, `PATCH /api/settings/browser`
    (persisted Stealth Compatibility Mode toggle, default OFF, audit-logged), `GET /api`.
  - Security headers (CSP, nosniff, no-referrer, deny framing, permissions policy), CORS limited
    to configured frontend origins, `X-Correlation-ID`, generic 500 handler.
  - Serves the built frontend from `frontend/dist` with a safe SPA fallback (unknown `/api/*` →
    JSON 404; traversal rejected; no `..` segments).
- Frontend (React 19 + TypeScript 7 + Vite 8, built into `frontend/dist`):
  - Desktop-first shell: navy sidebar with 9 working sections (Dashboard, New Task, Live Browser,
    Research Results, Evidence Viewer, Task History, Voice Assistant, Settings, System Health),
    hash navigation, topbar.
  - **System Health** page: real live status cards per service, real error state + retry.
  - **Settings** page: working Stealth Compatibility Mode switch persisted through the API (with
    revert + error on failure), read-only AI model card (key presence only), server info.
  - **Dashboard**: real system snapshot from `/api/health` + honest roadmap; 6 unimplemented
    sections show honest "Planned · Phase N" pages (no fake data, no dead controls).
- Scripts: `env.ps1`, `build_engine.ps1`, `run_backend.ps1`, `run_frontend.ps1`, `test_all.ps1`.

## 3. Files created or modified
| Area | Files |
|---|---|
| Root | `.gitignore`, `.env.example`, `README.md`, `ARCHITECTURE.md` (Phase 1 notes added), `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`, `docs/PHASE_PLAN.md`, `docs/PHASE_1_REPORT.md` |
| Backend | `backend/pyproject.toml`, `backend/alembic.ini`, `backend/migrations/{env.py,script.py.mako,versions/0001_initial.py}`, `backend/meridian/{__init__.py,main.py}`, `core/{__init__,config,redaction,logging,security}.py`, `db/{__init__,base,models,session,audit}.py`, `api/{__init__,routes_health,routes_settings}.py`, `engine_client/{__init__,client,process}.py` |
| Backend tests | `tests/{__init__,conftest,test_health,test_config,test_redaction,test_logging,test_db,test_settings_api,test_engine_process}.py` |
| Engine | `engine/Cargo.toml`, `engine/Cargo.lock`, `engine/crates/meridian-browser/{Cargo.toml,src/lib.rs}`, `engine/crates/meridian-engine/{Cargo.toml,src/lib.rs,src/main.rs}` |
| Frontend | `frontend/{package.json,package-lock.json,tsconfig.json,vite.config.ts,index.html}`, `src/{main.tsx,App.tsx,styles/app.css}`, `src/api/client.ts`, `src/components/{Icons,StatusPill,PlannedPage}.tsx`, `src/pages/{DashboardPage,HealthPage,SettingsPage}.tsx`, `src/test/{setup.ts,fixtures.ts}`, `src/{App.test.tsx,pages/Health.test.tsx,pages/Settings.test.tsx}` |
| Scripts | `scripts/{env,build_engine,run_backend,run_frontend,test_all}.ps1` |

## 4. Architecture changes
- Toolchain decision (ARCHITECTURE.md §11): MSVC Build Tools absent → `stable-x86_64-pc-windows-gnu`
  (Rust 1.101.0) + WinLibs MinGW-w64 16.2.0. MSVC can be restored later without code changes.
- Frontend: hash-based section switching (no router dependency); Vite dev proxy `/api` →
  `127.0.0.1:8000`; production build served by FastAPI.
- Engine auth: token required on all `/v1` routes (including health); loopback-only bind enforced.
- No other deviations from the Phase 0 architecture.

## 5. Commands executed
| Command | Result |
|---|---|
| `winget install Rustlang.Rustup` | Rustup 1.29.3 installed → 1.29.4 self-update; Rust 1.101.0 |
| `cargo test` (MSVC default) | FAILED: `link.exe` not found (no VS Build Tools) |
| `rustup toolchain install stable-x86_64-pc-windows-gnu` + `rustup default ...-gnu` | OK; first build failed: `dlltool.exe` not found |
| `winget install BrechtSanders.WinLibs.POSIX.UCRT` | WinLibs MinGW-w64 16.2.0 installed (adds `dlltool`, `gcc`, `ld`) |
| `git init -b main` + repo-local identity | OK |
| `cmd /c npm install` (frontend) | 98 packages installed |
| `cargo fmt --all -- --check` / `cargo clippy --all-targets -- -D warnings` / `cargo test` / `cargo build` | PASS (10 tests: 4 browser, 6 engine) |
| `python -m pytest` (backend) | 35 passed |
| `cmd /c npm test` (vitest) | 3 files, 11 tests passed |
| `cmd /c npm run build` (`tsc --noEmit && vite build`) | built `dist/` (index.html, CSS 8.33 kB, JS 239.84 kB) |
| `powershell -ExecutionPolicy Bypass -File scripts\test_all.ps1` | all 7 steps PASS, exit 0 |
| Live probe: `uvicorn meridian.main:app --port 8000` | see §12 |

## 6. Tests performed
- **Rust unit tests (10):** engine-kind parsing/serialization, launch defaults (stealth OFF),
  token exact-match, health requires token (missing/wrong → 401), health ok with valid token
  (`no-store`, version/uptime), unknown route → JSON 404 with token / 401 without.
- **Python tests (35):**
  - health: all service statuses live (engine ok v0.1.0, db ok/sqlite, python ok, nim
    not_configured, browsers detected), no token/secret in response, correlation ID echo,
    CORS allowed origin only, security headers, unknown /api → 404, built SPA served +
    traversal not leaked.
  - config: defaults, DB URL override, secret key not in repr, blank key = not configured,
    fallbacks parsing, invalid ports rejected.
  - redaction: nvapi keys, bearer tokens, key=value secrets, mapping keys, nested values, plain text.
  - logging: JSON structure, task/correlation IDs, secrets redacted in message/args/extra,
    positional `%s` args still format (regression test), traceback redacted.
  - db: migration creates 5 tables + WAL + foreign_keys, idempotent migrations, task→events
    cascade, audit redaction persisted.
  - settings API: default stealth off + no key exposed, PATCH persists + audit row, invalid
    payloads 422, persistence across app restart.
  - engine process: engine rejects missing/wrong token (real HTTP), missing binary → degraded
    with real detail, autostart disabled → disabled, non-loopback host refused, process stopped at shutdown.
- **Frontend tests (11):** app shell renders all 9 sections; navigation to Health/Settings/New
  Task works; health page renders real statuses / degraded detail / error + retry; settings
  toggle loads default off, PATCHes and updates, reverts with error on failure; dashboard loads
  live snapshot.
- **Manual/live probe** of the real server (uvicorn + spawned engine).

## 7. Test results
- Rust: `cargo fmt --check` PASS · `cargo clippy -D warnings` PASS · `cargo test` 10 passed, 0 failed · `cargo build` PASS.
- Python: `pytest` **35 passed**, 0 failed (3.74 s).
- Frontend: vitest **11 passed**, 0 failed; typecheck + production build PASS.
- `scripts/test_all.ps1`: 7/7 steps PASS (exit code 0).
- Live probe (real uvicorn on 127.0.0.1:8000):
  ```
  health.status=ok engine=ok engine.version=0.1.0 db=ok nim=not_configured
  stealth default=False key_configured=False
  PATCH stealth=true -> True
  PATCH stealth=false -> False
  GET / -> status=200 has_title=True
  engine no-token -> 401
  db file exists: True
  engine still running: False   (after shutdown)
  ```

## 8. Bugs discovered
1. **MSVC linker missing** — `cargo test` failed with `linker link.exe not found`.
2. **GNU toolchain missing `dlltool.exe`** — `windows-sys` failed to build until WinLibs was installed.
3. **Redaction filter broke `%`-formatting** — converting `record.args` tuple to list caused
   `TypeError: not enough arguments for format string` in logging (hit by httpx request logs during tests).
4. **SPA fallback crashed app startup once `frontend/dist` existed** — FastAPI rejected the
   `FileResponse | JSONResponse` return annotation (`Invalid args for response field`).
5. **Traversal test exposed SPA fallback serving the shell for `..` paths** — hardened with an
   explicit `..` rejection.
6. **Missing frontend dependency** `@testing-library/user-event` (typecheck/test failure).
7. **`cargo fmt --check` diffs** and unused workspace `description` / unused `meridian-browser`
   dependency warnings.
8. **Alembic/pytest-asyncio deprecation warnings** (path_separator, fixture loop scope).

## 9. Bugs fixed
All 8 above fixed: toolchain installed; filter keeps tuple args (+ regression test); SPA route uses
`response_model=None` + `Response` and rejects `..`; `user-event` added; `cargo fmt` applied,
warnings removed; config warnings silenced. Full suite re-run after fixes: all green.

## 10. Known limitations
- Browser operations are **not** implemented yet (Phase 2); engine reports only `health` capability.
- Stealth Compatibility Mode toggle is persisted/audited but not yet consumed by the engine (Phase 2).
- Six UI sections are honest roadmap placeholders until their phases.
- No `.env` exists yet; defaults are used; `NVIDIA_API_KEY` still unset (live AI calls BLOCKED in Phase 3).
- Alembic downgrade path was not exercised (upgrade + idempotency tested).
- No automated browser E2E (Playwright) of the frontend yet (Phase 9; component tests cover UI logic).

## 11. Security review findings
- Verified: engine requires the per-launch token on every route (401 without/wrong token), binds
  loopback only (refuses `0.0.0.0`), never logs the token; `/api/health` and `/api/settings`
  responses contain no secrets (asserted in tests); logs redact secrets in messages, args, extra
  fields and tracebacks; audit details redacted before persisting; CORS restricted to configured
  origins; security headers (CSP etc.) applied; SPA fallback cannot escape `frontend/dist`;
  `.env`/`data/` are git-ignored.
- Note: `/docs` (FastAPI OpenAPI UI) is exempt from CSP so Swagger UI can load its assets;
  it exposes only schemas, no secrets. Acceptable for a local dev tool.
- Residual risk: per-launch engine token is passed via the child process environment (standard
  practice for local IPC; readable by same-user processes only).
- Repo-local git identity is a placeholder (`Meridian Developer <dev@meridian.local>`); change it
  if you want commits attributed to you.

## 12. Screenshots or logs
No screenshot tool was used; verified outputs:
- Backend log shows JSON lines (`app_created`, `engine_started`, `http_request`, etc.) and
  Alembic upgrade to `0001_initial`.
- Live probe output in §7.
- Frontend production build output: `dist/index.html 0.55 kB`, `dist/assets/index-*.css 8.33 kB`,
  `dist/assets/index-*.js 239.84 kB`, built in ~150 ms.

## 13. Acceptance criteria checklist (from `docs/PHASE_PLAN.md`)
- [x] Git repository initialized; `.gitignore` excludes `.env`, `data/`, `node_modules/`, `dist/`, `target/`
- [x] Rust toolchain installed; engine workspace passes `cargo fmt --check`, `clippy -D warnings`, `test`, `check`/`build`
- [x] Engine skeleton exposes `GET /v1/health` on loopback with token auth
- [x] Python backend starts; `/api/health` reports real Python/DB/engine/NIM status without secrets
- [x] Structured JSON logging with task/correlation IDs + redaction; `.env.example`; config validation
- [x] SQLite DB via Alembic migration with `tasks`, `task_events`, `audit_logs`, `settings`
- [x] Python spawns, health-checks and stops the Rust engine with a per-launch token
- [x] Frontend builds/typechecks; 9-section shell; real System Health page from `/api/health`; working Settings toggle
- [x] Tests pass: pytest 35, cargo 10, vitest 11, production build
- [x] Scripts exist and were executed end-to-end (`test_all.ps1` exit 0)
- [x] Independent review done; findings fixed; report + status updated

## 14. Final decision
**PASS** — Phase 1 complete. Not started: Phase 2.

## 15. Exact next phase and prerequisites
**Next:** Phase 2 — Rust Browser Engine (planned 2026-12-30).
**Prerequisites / ready state:**
- Rust GNU toolchain + WinLibs on PATH; `cargo` commands work via `scripts\env.ps1`.
- Chrome 159 and Edge 159 installed (primary Chromium CDP engine).
- Phase 2 will add `chromiumoxide` (or equivalent CDP client) to `engine/`, implement the
  `BrowserEngine` trait, session endpoints and SSE events, and evaluate Obscura with real tests
  (prebuilt release download or build; may be slow/blocked — will be reported honestly).
- Open inputs carried over: truncated `.hermes/Prompt.md` (§6 onward), `NVIDIA_API_KEY` for Phase 3.
