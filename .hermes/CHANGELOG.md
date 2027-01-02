# Changelog

All notable changes per phase. Dates are UTC+5:30 local session dates.

## [Phase 9] - 2027-01-02 - End-to-End Testing & Hardening
### Added
- Real-stack tests: `backend/tests/test_e2e_playwright.py` (uvicorn serving built SPA + real
  Rust engine + real Chromium + local fixture + NIM stub; create/approve/complete/Results/
  Evidence/xlsx export download-validate-delete/reject second task/nav smoke, browser cleanup
  on setup failure, fixture request-count assertion), `test_recovery_integration.py` (real
  engine process force-kill mid-task → honest engine-unavailable failure/no fabricated result;
  graceful app lifespan restart while extraction in flight → new app sees `paused`, resume
  completes with verified evidence and one page fetch), `test_security_integration.py`
  (real-browser prompt-injection fixture containment/escaped envelope/unverified fabricated
  claim; secret absent from outbound NIM messages, captured redacted logs, task/events/results/
  evidence and json/xlsx/csv/docx exports incl. decompressed XML; security headers/CORS/
  strengthened traversal checks), `test_secret_scan.py`, `test_voice_stt_runtime.py`.
- `scripts/secret_scan.py` (tracked + untracked non-ignored files via
  `git ls-files --cached --others --exclude-standard`, nvapi/private-key/PAT/GitLab/Slack/AWS/
  Google/npm/env-value patterns, env templates allowlist, exit 1 on findings) and
  `scripts/performance_check.py` (health cold+warm latency, warm-up+3 small tasks, 300 KB page
  bounded text/prompt, live navigate/screenshot, RSS; explicit `PERF_BOUNDS` pass/fail JSON).
- Dev extras: `playwright>=1.50`, `psutil>=5.9`; `scripts/test_all.ps1` runs frontend build
  before pytest and adds the secret scan gates.
### Changed / Fixed
- Rust `probe_browser()` cached process-wide (`OnceLock`) so `/v1/health` no longer spawns
  Chrome `--version` per call (test added; env overrides read on first call only).
- `EngineClient` reuses a pooled `httpx.AsyncClient` per event loop; `EngineSupervisor` caches
  clients per `(loop, timeout)` and closes on start/terminate; per-request `httpx.HTTPError` no
  longer closes the shared pool (concurrent-request regression test added).
- faster-whisper `auto` device falls back at transcribe time to cached CPU `int8` after a CUDA
  load/inference failure; explicit `cuda` still fails honestly.
- Independent review: 1 Blocking + 6 Should-fix + 4 Nits all fixed with tests (pool tear-down,
  untracked-file secret scan, secret leak assertions, honest lifespan restart naming, crash
  failure-cause assertions, browser cleanup/request assertions, perf warm-up/bounds, nits).
### Docs
- `docs/PHASE_9_REPORT.md`, Phase 9 checkboxes in `docs/PHASE_PLAN.md`, `README.md`,
  `.hermes/{ARCHITECTURE,SECURITY,TEST_PLAN,DEVELOPMENT_STATUS,Handoff}.md`. `.env.example`
  unchanged (Phase 9 adds no env vars).

## [Phase 8] - 2027-01-02 - Desktop Automation & Exports
### Added
- `backend/meridian/desktop/` package (`errors`, `schemas`, `provider`, `repository`, `service`)
  + `api/routes_desktop.py`: separate Windows desktop automation with UIA/pywinauto technology
  evaluation, read-only window/control inspection (no control values), dry-run preview, strict
  action schemas (`focus_window`, `invoke`, `set_text`, `close_window`), persisted
  `pending_approval` gate, conditional single-use approve/reject decision, window/target binding
  re-verification at execution (fail closed on changed/closed window or changed fingerprint
  including `is_password`/`control_type`), typed-text masking (`***` + preserved `text_chars`)
  and DB scrubbing after settlement, startup recovery for `executing`/`approved` rows, audit
  logging for inspect/dry-run/request/decision/executed/recover, no coordinate input/screenshots/
  keyboard hooks/direct execute endpoint.
- `backend/meridian/reports/` package (`errors`, `builders`, `service`) + `api/routes_exports.py`
  + `Export` model: real xlsx (Summary/Records/Claims/Sources/Report), csv (records, formules
  neutralized in cells and headers, unique headers), json and readable docx exports; whitelisted
  task result fields + pages, recursive redaction, formula/XML safety, server-generated filenames
  under `EXPORT_DIR` (`data/exports`), atomic writes, strict path-traversal validation, download/
  delete/list endpoints (sync threadpool routes), delete file-first, cleanup of export files on
  task deletion, audit `export.create`/`export.delete`.
- Migration `0005_phase8_desktop_exports.py` (`exports`, `desktop_actions` tables/indexes);
  config `DESKTOP_ENABLED`, `DESKTOP_MAX_WINDOWS`, `DESKTOP_MAX_ELEMENTS`, `EXPORT_DIR`;
  backend dependencies `openpyxl>=3.1`, `python-docx>=1.1`, `pywinauto>=0.6.9` (Windows marker).
- Frontend: `DesktopPage.tsx` (capabilities/technology evaluation/limitations, live window list,
  control tree inspection with password flags, target selection with duplicate-match index,
  dry-run preview + fresh-preview requirement, request approval, pending action approve/reject
  UI with masked text count, stale-response guard, honest unavailable/disabled states),
  server-side export controls on `ResultsPage.tsx` (format select, create, list with size,
  download, delete, stale-task guards), Desktop nav/icon/footer Phase 8, CSS.
- Tests: `test_exports_api.py` (reopen all four formats, decompressed XML secret scan, formula
  safety, empty task, traversal/missing file, audit, task-delete cleanup), `test_desktop_api.py`
  (fake provider approval/dry-run/masking/recovery/audit/validation/failure), real
  `test_desktop_windows_integration.py` (native Win32 fixture inspect/set_text/invoke/close +
  renamed/closed fail-closed), `DesktopPage.test.tsx`, updated App/Results tests/fixtures.
### Docs
- `docs/PHASE_8_REPORT.md`, Phase 8 checkboxes in `docs/PHASE_PLAN.md`, `README.md` and
  `.env.example` (Phase 8 settings), `.hermes/{ARCHITECTURE,SECURITY,TEST_PLAN,
  DEVELOPMENT_STATUS,Handoff}.md` updated; readable document export decision resolved to `.docx`.
### Fixed (from independent Phase 8 review)
- Approval no longer leaves `approved` rows with raw typed text on crash: pending->executing in
  one conditional UPDATE, recovery covers `executing`/`approved` and scrubs text.
- CSV headers formula-neutralized; duplicate/fixed-column header collisions disambiguated;
  xlsx/docx secret tests scan decompressed XML; masking text_chars idempotent; export delete
  reports unlink failure and deletes file first; task delete cleans export files; export routes
  run in threadpool; frontend duplicate-target index + stale-response guards + null size display.
- Follow-up re-review fixes: dry-run busy state clears when inputs invalidate an in-flight preview
  (no wedged UI); duplicate-control index computed from effective trimmed/omitted selector fields;
  Edit targets default to `set_text`; literal `***` typed text counted correctly; TS
  `size_bytes` accepts null; real UIA integration test for target-control rename fail-closed.

## [Phase 7] - 2027-01-02 - Voice
### Added
- `backend/meridian/voice/` package: script/style detection + TTS segmentation + unclear-speech
  assessment (`text.py`), PCM/WAV/resampling helpers (`audio.py`), Silero VAD wrapper +
  `VadSegmenter` (`vad.py`), Telegram TinyASR/faster-whisper/Moonshine STT providers + router
  (`stt.py`), Moonshine TTS/Piper providers + TTS service with cancellable async path
  (`tts.py`), `VoiceService` status/disclosure/synthesis (`service.py`), deterministic voice
  command parser/executor through the shared `TaskRunner`/approvals (`commands.py`), and
  WebSocket session state machine (`session.py`).
- APIs: `GET /api/voice/status`, `POST /api/voice/synthesize`, `WS /api/voice/ws` (Origin
  allow-list, validation, clean close, PTT + live streaming, mute/stop/cancel/interrupt/speak,
  live transcript partial/final/unclear, no raw audio persisted, no transcript/audio in audit).
- `VOICE_*` settings + resolved model paths, `backend[voice]` optional extras, CSP/Permissions-
  Policy voice support, Vite WS proxy.
- Frontend Voice Assistant page + browser audio pipeline (AudioWorklet capture with
  ScriptProcessor fallback, in-memory Web Audio playback, PCM16 streaming resampler,
  interrupt/cancel aborting in-flight REST synthesis, real provider/licence/disclosure tables,
  listening status, transcript/timeline); placeholder removed, footer Phase 7.
- Evaluation tooling/outputs: `scripts/voice_setup.ps1` (pinned SHA-256 TinyASR/Piper models,
  provider caches, FLEURS data), `scripts/voice_eval.py` (resumable fingerprinted cache, path
  sanitisation), `docs/VOICE_EVALUATION.md`, `docs/voice_eval_results.json` - 30 FLEURS EN +
  30 FLEURS TE human utterances + 30 clearly labelled synthetic Tenglish utterances; TinyASR
  EN WER 12.88% / TE 18.57% (primary EN/TE), faster-whisper base EN 10.20% / TE 108.96%
  (documented warning) / Tenglish 40.69%, Moonshine EN 25.75% (TE/Tenglish rejected as
  unsupported); TTS Moonshine 2,158 ms / Piper en 108 ms / Piper te 94 ms warm, routes 2,134 /
  96 / 2,413 ms, all non-silent; full licence register + NOT TESTED list.
- Tests: voice backend suite 65 passed (incl. real Silero VAD + real Moonshine CLI subprocess
  cancellation, explicit-id/context security, bounded synthesis/interrupt); frontend 17 new
  voice tests (10 files / 51 total); Rust unchanged 43 passed.
### Fixed
- Independent review fixes: docs/report accuracy and counts; no global auto-selection of a sole
  task/pending approval and explicit context validation/reconciliation; cancellable Moonshine
  TTS subprocess + single in-flight `speak` bound + cancellation tests; frontend abort/token
  guard preventing stale REST TTS playback; `session.start` task existence check; CLI/provider
  stderr kept server-side with generic client errors; Stop/Cancel/Interrupt semantics documented
  and aligned in UI; eval legacy-cache migration removed and local model content-hash
  fingerprints; `--skip-stt`/`--skip-tts` log call fixed.
### Docs
- `docs/PHASE_7_REPORT.md`, `docs/VOICE_EVALUATION.md`, `docs/voice_eval_results.json`,
  `docs/PHASE_PLAN.md` Phase 7 checkboxes, `README.md`, `.env.example`; `.hermes/ARCHITECTURE.md`
  §18, `SECURITY.md` §9, `TEST_PLAN.md` §11, `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`,
  `Handoff.md`.
### Known limitations / blocked
- No physical microphone/audio device: browser capture/playback tested with mocked
  WebSocket/AudioContext + deterministic PCM; Tenglish eval set is synthetic Piper audio; no
  prebuilt Moonshine Telugu; faster-whisper `base` Telugu unreliable; optional whisper.cpp and
  AI4Bharat IndicF5 NOT TESTED; in-process STT/Piper calls cannot be interrupted mid-call
  (results discarded); live NIM BLOCKED (no `NVIDIA_API_KEY`); `.hermes/Prompt.md` truncated at
  line 932.

## [Phase 6] - 2027-01-01 - Extraction and Verification
### Added
- `backend/meridian/extraction/` package: strict generated-schema models (`TaskSchemaOut`,
  `FieldSpec`, `ExtractionOut`, typed values, reserved + Pydantic-reserved names rejected),
  dynamic Pydantic model + JSON Schema materialisation (`schema.py`), extraction output pipeline
  building records/claims with value, source URL, quote/evidence, retrieved_at, extraction
  method, confidence/uncertainty (`pipeline.py`), missing required fields retained for
  verification checks.
- `backend/meridian/verification/engine.py`: deterministic LLM-free verification engine with
  URL validation, source availability, evidence-to-claim association, verbatim quote
  containment, schema/value quality (calendar-valid dates), freshness (future rejected),
  downgrade-only confidence, duplicate signatures, cross-source corroboration/conflicts
  (`cross_source` vs `same_source`), missing-field detection, extraction quality; exactly six
  states Verified / Partially Verified / Conflicting Evidence / Unverified / Source Unavailable
  / Extraction Failed.
- Workflow schema generation (`purpose="schema"`) + extraction against generated schema,
  `schema.generated`/`schema.failed`/`extraction.failed`/`claims.extracted`/`claims.verified`
  events, six-state verification summary, report from verified/attributed data only, persisted
  `output_schema_json` (reset on retry).
- APIs `GET /api/tasks/{id}/results` and `GET /api/tasks/{id}/evidence`; settings
  `VERIFICATION_MAX_AGE_DAYS` / `VERIFICATION_MIN_CONFIDENCE`.
- Frontend Results page (summary badges, schema table + JSON Schema toggle, dynamic-column
  records table, report + Markdown download) and Evidence Viewer (filters/search, claim cards
  with provenance and expandable checks, conflicts, duplicates, sources, unavailable sources,
  visited pages); `VerificationBits` shared helpers.
- Tests: `test_verification_engine.py` (19), `test_extraction_verification.py` (6), updated
  prompts/schemas + workflow/API/research tests; `ResultsPage.test.tsx` (4),
  `EvidencePage.test.tsx` (3), updated App shell tests.
### Fixed
- Review fixes: Pydantic-reserved field names rejected at schema validation; same-source
  disagreement no longer labelled cross-source; duplicate payload includes `id`/`entity` and
  conflicts include `detail`; missing required field retains present values (missing-field
  check reachable in workflow); EvidencePage guards legacy claims; synthetic unavailable claim
  validates URL; unique-claim verified counts consistent across summary/report/results; future
  retrieval timestamps fail freshness; ISO dates calendar-validated.
### Docs
- `docs/PHASE_6_REPORT.md`, `docs/PHASE_PLAN.md` Phase 6 checkboxes, `README.md`,
  `.env.example`; `.hermes/ARCHITECTURE.md` §17, `SECURITY.md`, `TEST_PLAN.md` §10,
  `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`, `Handoff.md`.
### Known limitations / blocked
- Reviewer subagent completed (0 Blocking, 6 Should-fix, 5 Nits; all addressed); live NIM
  schema/extraction BLOCKED (no `NVIDIA_API_KEY`, stub-tested); verification requires verbatim
  quote (12+ normalised chars); thresholds env-only; `.hermes/Prompt.md` still truncated at
  line 932.

## [Phase 5] — 2026-12-31 — Multi-Website Research
### Added
- `backend/meridian/research/` package: shared normalized `ResearchResult`/`Evidence` model
  (`models.py`), bounded HTTP/browser primitives (`base.py`), source adapters — general web
  browser-rendered path (`general.py`), GitHub public REST API + raw README + repo search
  (`github.py`), YouTube public oEmbed + browser-rendered watch page (`youtube.py`), Reddit
  public JSON post/subreddit/search (`reddit.py`), X API v2 post lookup with optional bearer
  token (`x_adapter.py`), and `AdapterRegistry` routing/describe/honest failure conversion
  (`registry.py`).
- Explicit `Source Unavailable` reporting (empty content/evidence, no hash) for gated,
  rate-limited, login-walled, removed, challenged or policy-blocked sources; no login/CAPTCHA/
  stealth bypass; browser path re-validates final URL after redirects and blocks loopback/
  private/metadata targets.
- LangGraph `research` execution node before `observation` with shared persistence/emission
  (`research.result`, `source.unavailable`, adapter/source fields on visited pages), full
  normalized results incl. evidence stored in `tasks.result_json["research_results"]`, report
  adapter provenance + unavailable/blocked summary, recovery routing to `research`.
- Migration `0004_phase5_research` (`visited_pages.source_adapter`, `source`, `snippet`);
  `VisitedPage` model/repository fields; `GITHUB_TOKEN`/`X_BEARER_TOKEN` SecretStr settings and
  `RESEARCH_HTTP_TIMEOUT_SECONDS`; `/api/settings` research adapter metadata (no secrets);
  `research_transport` test injection in `create_app`/`TaskRunner`.
- Tests: `test_research_adapters.py` (34), `test_research_workflow.py` (6),
  `test_research_integration.py` (real engine + Chromium), opt-in `test_live_research.py`
  (real-network honesty smoke checks, default skipped BLOCKED).
### Fixed
- Reddit post fixture dual-listing shape + non-JSON response `http_status` metadata.
- Pre-existing Phase 4 low-RAM lifecycle integration test split into deterministic LRU and
  idle-reaper tests (Chromium launch time no longer races short TTLs).
- QA review fixes: GitHub adapter claims only exact repo root/search URLs (subpages fall back
  to browser-rendered general web); empty rendered general page → Source Unavailable with
  `http_status=None`; browser redirect final-URL policy re-check; removed dead
  `PAGE_SNAPSHOT_SCRIPT`/unused `allow_private_urls`; duplicate final URLs deduped per round.
### Docs
- `docs/PHASE_5_REPORT.md`, `docs/PHASE_PLAN.md` Phase 5 checkboxes, `README.md`,
  `.env.example`; `.hermes/ARCHITECTURE.md` §16, `SECURITY.md`, `TEST_PLAN.md` §9,
  `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`, `Handoff.md`.
### Known limitations / blocked
- Independent reviewer subagent UNAVAILABLE (provider free usage limit) → documented
  implementer QA/security review pass; live NIM BLOCKED (no `NVIDIA_API_KEY`); live Reddit
  returned HTTP 403 → Source Unavailable; live X requires `X_BEARER_TOKEN`; real YouTube watch
  rendering not exercised live (fixtures + real Chromium general/challenge paths tested);
  `.hermes/Prompt.md` still truncated at line 932.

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
