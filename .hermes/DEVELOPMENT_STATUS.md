# Meridian — Development Status

Last updated: 2027-01-02 (Phase 9 completed)

## Current phase
- **Phase 10 — Final Release** next. Last gate: Phase 9 **PASS** (real-stack Playwright UI E2E,
  recovery engine-crash + graceful lifespan restart/resume, security prompt-injection/secret-leak
  suite, secret scanner incl. untracked files, performance probe with explicit bounds, voice
  smoke + CUDA→CPU runtime fallback, opt-in live research, dependency audits; independent reviewer
  verdict changes requested 1 Blocking + 6 Should-fix + 4 Nits — all fixed with tests and
  re-verified; full gate exit 0: pytest 347 passed / 3 skipped, Rust 44 passed, vitest 60 passed
  (11 files) + build; live NVIDIA NIM **BLOCKED** — no `NVIDIA_API_KEY`).

## Phase log
| Phase | Gate | Date | Report | Notes |
|---|---|---|---|---|
| 0 — Requirements & Architecture | PASS | 2026-12-28 | `docs/PHASE_0_REPORT.md` | Docs only |
| 1 — Application Foundation | PASS | 2026-12-29 | `docs/PHASE_1_REPORT.md` | Rust GNU toolchain + WinLibs; 35 pytest, 10 cargo, 11 vitest |
| 2 — Rust Browser Engine | PASS | 2026-12-29 | `docs/PHASE_2_REPORT.md` | Real Chrome 159 via CDP; 39 pytest (4 real-browser integration), 28 cargo; Obscura BLOCKED |
| 3 — Python Intelligence Layer | PASS | 2026-12-30 | `docs/PHASE_3_REPORT.md` | Task API + SSE, NIM client, LangGraph 12-node pipeline + SQLite checkpoints/approvals; 118 pytest passed / 1 skipped (live NIM BLOCKED), 28 cargo, 11 vitest |
| 4 — Browser Interaction | PASS | 2026-12-30 | `docs/PHASE_4_REPORT.md` | Engine actions + Python policy/approval gate, challenge detection/manual intervention, New Task/Live Browser/History UI, low-RAM Rust extraction/read-only asset blocking/bounded lifecycle; 176 pytest passed / 1 skipped (live NIM BLOCKED), 43 cargo, 26 vitest |
| 5 — Multi-Website Research | PASS WITH KNOWN LIMITATIONS | 2026-12-31 | `docs/PHASE_5_REPORT.md` | Source adapters (general browser-rendered, GitHub REST, YouTube oEmbed+rendered, Reddit public JSON, X API v2) + shared normalized result model + `research` workflow node; 218 pytest passed / 3 skipped (live NIM BLOCKED + opt-in live research BLOCKED; real-Chromium research integration passed; live GitHub ok, Reddit 403/X no-token Source Unavailable), 43 cargo, 26 vitest |
| 6 — Extraction & Verification | PASS | 2027-01-01 | `docs/PHASE_6_REPORT.md` | LLM-generated task-specific schema (Pydantic + JSON Schema), structured records/claims with full provenance, deterministic six-state verification engine, Results + Evidence Viewer UI, `/results` + `/evidence` APIs, report from verified/attributed data only; 245 pytest passed / 3 skipped (live NIM + opt-in live research BLOCKED), 43 cargo, 34 vitest; independent reviewer 0 Blocking + 6 Should-fix all fixed |
| 7 - Voice | PASS | 2027-01-02 | `docs/PHASE_7_REPORT.md` | Telegram TinyASR primary EN/TE (real 90-utterance EN/TE/Tenglish eval: TinyASR TE 18.57% WER, EN 12.88%; faster-whisper base TE 108.96% documented warning; Moonshine EN-only); Silero VAD; PTT+live WebSocket; Moonshine/Piper TTS + Tenglish segmentation; interrupt/mute/stop/cancel; no raw audio stored; remote disclosure; same task/approval API; reviewer 1 Blocking + 3 Should-fix + 4 Nits all fixed; pytest 310 passed / 3 skipped, Rust 43, vitest 51 (10 files) |
| 8 — Desktop Automation & Exports | PASS | 2027-01-02 | `docs/PHASE_8_REPORT.md` | Separate Windows UIA/pywinauto desktop automation (inspection/dry-run, conditional single-use approval, changed-window fail-closed, typed-text masking/scrubbing, audit, recovery) + redacted xlsx/csv/json/docx exports (reopen-verified + decompressed XML secret scans, formula/path safety) + Desktop/Export UI; reviewer 1 Blocking + 8 Should-fix + 9 Nits all fixed + follow-up 2 UI Should-fix fixed; pytest 333 passed / 3 skipped, Rust 43, vitest 60 (11 files) |
| 9 — End-to-End Testing & Hardening | PASS | 2027-01-02 | `docs/PHASE_9_REPORT.md` | Real-stack Playwright E2E, engine-crash + graceful lifespan-restart recovery, prompt-injection/secret containment, secret scan (tracked+untracked), perf probe w/ bounds, voice CUDA→CPU fallback, live research opt-in (GitHub ok, Reddit 403/X no-token honest unavailable), dependency audits (npm 0; pip only orjson advisories no fix; OSV 124 crates 0); reviewer 1 Blocking + 6 Should-fix + 4 Nits all fixed; pytest 347 passed / 3 skipped, Rust 44, vitest 60 (11 files), gate 8/8 |
| 10 — Final Release | pending | — | — | |

## Known bugs
- None open.

## Key technical decisions (full detail in `ARCHITECTURE.md`)
- D1: Python 3.11 + FastAPI + LangGraph + SQLAlchemy 2.0 + Alembic + SQLite.
- D2: Rust workspace: `meridian-browser` (BrowserEngine trait, ChromiumCdpEngine with custom CDP
  client, ObscuraEngine returning typed Unsupported, URL/SSRF policy) and `meridian-engine` (Axum).
- D3: Loopback HTTP/JSON `/v1` + SSE, per-launch `X-Meridian-Token` (constant-time) on every
  route, including `/v1/shutdown`; engine loopback-only.
- D4: Frontend React 19 + TS 7 + Vite 8, hash navigation, served by FastAPI from `frontend/dist`.
- D5: NVIDIA NIM OpenAI-compatible REST via httpx; primary `nvidia/nemotron-3.5-lightning-30b-a3b`;
  fallback only when explicitly configured.
- D6: Evidence-first verification; the LLM is never the basis for "Verified".
- D7: One phase per day with honest gates.
- D8: Stealth Compatibility Mode OFF by default, persisted + audit-logged; compatibility-only UA
  override (never hides `navigator.webdriver`, never bypasses protections).
- D9: Rust toolchain `stable-x86_64-pc-windows-gnu` 1.101.0 + WinLibs MinGW-w64 16.2.0 (no MSVC
  Build Tools installed); workspace MSRV 1.85.
- D10: Private/loopback navigation blocked by default; test fixtures opt in via process env
  `ENGINE_ALLOW_PRIVATE_HOSTS=true` (cloud metadata always blocked).
- D11: Graceful engine shutdown via `POST /v1/shutdown` so browser sessions close before exit.
- D12: LangGraph checkpoints in `data/checkpoints.sqlite` (`thread_id = task_id`); approval
  decisions live in the `approvals` DB table (DB is source of truth, resume payload alone cannot
  approve); LLM `llm_calls` metadata only (no prompts/completions/secrets).
- D13: Prompt-injection channel separation via `<untrusted_content>` envelopes + static system
  prompts; verification is deterministic quote-substring matching against fetched page text.
- D14: Browser actions validated in Python (strict Pydantic) and Rust (serde/validation); policy
  gate (allow-list actions/hosts, deterministic risk class) runs before engine calls; consequential
  actions require an approved `approvals` row (`action_type="browser_action"`), rejection never
  executes; typed values masked in API/events/detail.
- D15: CAPTCHA/access challenges are detected deterministically from page snapshot signals only;
  task → `needs_intervention`, headful Chromium opened for manual user verification, re-check
  resolves and resumes or source marked unavailable (`source_unavailable`); no solving/bypass.
- D16: Interactive browser sessions are task-scoped and exclusive with the research worker
  (`task_busy`); live view returns real engine screenshot/URL; UI pages poll every 2–4 s (backend
  SSE remains available).
- D17: Phase 4 review hardening: Enter/Space keys always consequential; low-risk click/paginate
  targets inspected read-only in the live DOM and escalated when consequential (fail closed);
  selector-less paginate only follows `rel=next`; approvals bound to action/session/page/URL and
  navigation blocked while pending; `allowed_hosts` enforced on navigation and final URL;
  stored action requests scrubbed after settlement; challenge flow pinned to challenged
  URL/session/page; frontend stale-response guards + disabled picker while busy.
- D18: Low-RAM browser optimizations (design ideas from MIT-licensed `context-dot-dev/blood-browser`;
  Chromium CDP remains the runtime): dependency-free Rust HTML→Markdown/structured extractor
  (bounded 200k default / 500k hard chars, script/style stripped, `http`/`https`/`mailto`/
  relative links only after stripping whitespace/control chars, Markdown link escaping, raw
  title/table-cell handling, DOM truncation propagated via `truncated`/`dom_truncated`);
  optional read-only non-essential asset blocking (`Network.setBlockedURLs` extension patterns
  for images/fonts/media only, off by default, documented pattern limitation, session
  reconfigured when `read_only`/`headless` changes); bounded lifecycle (`EngineLimits` defaults
  4 sessions / 4 pages / 900 s session TTL / 300 s page TTL / 30 s reap interval, clamped env
  overrides, serialized creation, pre-launch LRU session eviction preferring idle headless
  sessions and skipping busy ones, LRU page eviction after successful target creation,
  background idle reaper sparing visible/busy sessions, backend one-shot recovery from evicted
  page/session including `new_page` session expiry and challenge re-check expiry).
- D20: Phase 6 extraction & verification: dedicated NIM `schema` purpose generates a
  task-specific `TaskSchemaOut` (1–12 fields, strict types, reserved + Pydantic-reserved names
  rejected) persisted in `tasks.output_schema_json` and materialised as dynamic Pydantic model
  (`extra="forbid"`) + JSON Schema; extraction returns `records[{values, evidence[{field,
  quote, confidence}]}]` validated against it (missing required fields retain present values for
  missing-field detection), source URL pinned to fetched page, honest `Extraction Failed`
  placeholders. Deterministic `verify_extraction()` (no LLM/network) checks URL policy,
  availability, schema membership, meaningful verbatim quote in fetched page text, value
  quality incl. calendar-valid ISO dates, freshness (future timestamps rejected), confidence
  (downgrade-only), duplicate signatures, cross-source corroboration and conflicts (same-source
  disagreements labelled `same_source`), missing required fields, extraction quality; emits
  exactly Verified / Partially Verified / Conflicting Evidence / Unverified / Source
  Unavailable / Extraction Failed. LLM assertion/confidence alone can never yield Verified.
  Unique (non-duplicate) claims counted consistently across summary, report and results.
  `/results` + `/evidence` APIs; Results and Evidence Viewer UI. Config
  `VERIFICATION_MAX_AGE_DAYS` / `VERIFICATION_MIN_CONFIDENCE`.
- D19: Phase 5 multi-website research: `meridian.research` package with shared
  `ResearchResult`/`Evidence` model (required fields source/url/title/snippet/content/
  retrieved_at/adapter/evidence; `ok`/`source_unavailable`/`failed` honesty states), adapters
  for general web (browser-rendered real Chromium; final-URL policy re-check, challenge/empty →
  Source Unavailable), GitHub (public REST `/repos` + raw `/readme` + `/search/repositories`,
  root URLs only, optional `GITHUB_TOKEN`), YouTube (public oEmbed + rendered watch page, no
  unofficial transcript scraping), Reddit (public `.json` endpoints, descriptive UA, 403/429/
  non-JSON → Source Unavailable), X (API v2 `GET /2/tweets/{id}`, optional `X_BEARER_TOKEN`,
  no token/non-post → Source Unavailable without network call), registry routing/describe,
  `research` node before `observation`, migration `0004_phase5_research` adding
  `source_adapter`/`source`/`snippet` to `visited_pages`, `result_json["research_results"]`
  with evidence, secret-free settings metadata, and opt-in live smoke checks.
- D21: Phase 7 voice: `meridian.voice` package + `/api/voice/*` REST/WS; Telegram TinyASR (pinned
  language packs `en-es-it-pt`/`ta-te-kn-ml`, CLI over stdin PCM, `--vad` local ONNX) primary
  EN/TE, faster-whisper base fallback/Tenglish (Telugu accuracy documented as unreliable:
  WER 108.96%), Moonshine EN-only (TE/Tenglish rejected `unsupported_language`); Silero VAD
  with honest fallback; Moonshine TTS en → Piper en fallback, Piper te, Tenglish language-aware
  segmentation; in-memory raw audio only, no transcript/audio in audit, remote processing
  disclosure; deterministic voice commands through shared `TaskRunner`/approvals with
  explicit-id/selected-context requirement (no global auto-selection), validated task context,
  unclear-speech guard; WS Stop graceful / Cancel discard / Interrupt abort, epoch staleness,
  one in-flight `speak` per session, cancellable Moonshine TTS/TinyASR subprocesses
  (in-process STT/Piper workers finish their native call but discard results); frontend
  `AbortSignal`/generation-token guard against stale synthesis playback; evaluation outputs
  `docs/VOICE_EVALUATION.md` + `docs/voice_eval_results.json` (30 FLEURS EN + 30 FLEURS TE
  human + 30 clearly labelled synthetic Tenglish; content-hash fingerprinted cache; local
  paths sanitised).

- D22: Phase 8 desktop automation & exports: `meridian.desktop` separate module + `desktop_actions`
  table (`/api/desktop/*`, no browser/task approval reuse); pywinauto 0.6.9 UIA backend chosen
  (uiautomation evaluated; pyautogui/AutoHotkey/AutoIt rejected; WinAppDriver not adopted); only
  semantic actions `focus_window`/`invoke`/`set_text`/`close_window` (no coordinate input/screen
  capture/keyboard hooks/direct execute endpoint); inspection/dry-run read-only (no control
  values); every action persisted `pending_approval`; conditional DB UPDATE `pending_approval ->
  executing` single-use approval then provider re-verifies window (handle/pid/class/title/
  control_type) + target fingerprint (path/type/name/automation id/class/is_password), failing
  closed 409 on changes; reject never executes; typed text masked `***` + `text_chars`
  (idempotent) and scrubbed from DB on settlement/recovery; recovery fails `executing`/`approved`
  rows; audit inspect/dry-run/request/decision/executed/recover. Exports: `meridian.reports`
  xlsx/csv/json/docx from whitelisted task result fields/pages through `redact_mapping`; formula
  safety (xlsx `data_type="s"`, csv `'` prefix on cells/headers), unique headers, XML safe;
  server-generated basenames under `EXPORT_DIR` (`data/exports`), atomic temp+replace, path
  traversal guards, sync threadpool routes, file-first delete, task-delete file cleanup; real
  xlsx/docx reopened and decompressed XML scanned for secrets; readable format resolved to
  `.docx` via python-docx (client `.md` download remains).

- D23: Phase 9 testing/hardening: pooled `httpx.AsyncClient` per event loop in `EngineClient`
  (shared `EngineSupervisor` caches per `(loop, timeout)`, closes on start/terminate; per-request
  `httpx.HTTPError` never closes the shared pool), cached Rust `probe_browser()` (`OnceLock`,
  env overrides read on first call; session launch resolves live), faster-whisper `auto`
  transcribe-time CUDA→CPU `int8` fallback (cached, one retry, explicit `cuda` never downgrades);
  reusable test tooling `scripts/secret_scan.py` (tracked + untracked non-ignored files,
  env template allowlist) and `scripts/performance_check.py` (warm-up separated, explicit smoke
  bounds); real-stack tests (Playwright E2E against built SPA + real engine/Chromium, engine
  kill + graceful lifespan restart recovery, prompt-injection/secret containment incl. logs and
  all export formats). Honest limits: no live NIM key (BLOCKED), OS-level backend kill/restart
  not tested (in-process lifespan restart only), real GPU success pass not tested, real
  third-party CAPTCHA/Cloudflare/local challenge fixture only.

## Test results
| Phase | Python (pytest) | Rust (cargo test) | Frontend (vitest) | Other | Result |
|---|---|---|---|---|---|
| 0 | n/a | n/a | n/a | env probes | PASS |
| 1 | 35 passed | 10 passed | 11 passed | `test_all.ps1` 7/7 | PASS |
| 2 | 39 passed (4 real Chrome) | 28 passed | 11 passed (unchanged) | fmt + clippy clean | PASS |
| 3 | 118 passed, 1 skipped (live NIM BLOCKED; 2 real Chrome) | 28 passed | 11 passed | `test_all.ps1` 7/7 (exit 0), frontend build | PASS |
| 4 | 176 passed, 1 skipped (live NIM BLOCKED; real Chrome integration + engine integration) | 43 passed | 26 passed | `test_all.ps1` 7/7 (exit 0), frontend build | PASS |
| 5 | 218 passed, 3 skipped (live NIM BLOCKED; opt-in live research BLOCKED ×2; real-Chromium research integration passed; 41 focused research tests passed when run directly; opt-in live smoke 2 passed with real network) | 43 passed | 26 passed | `test_all.ps1` 7/7 (exit 0), frontend build | PASS WITH KNOWN LIMITATIONS |
| 6 | 245 passed, 3 skipped (live NIM BLOCKED; opt-in live research BLOCKED ×2; 42 focused Phase 6/engine/schema tests; real-Chromium integration passed) | 43 passed | 34 passed | `test_all.ps1` 7/7 (exit 0), frontend build | PASS |
| 7 | 310 passed, 3 skipped (live NIM BLOCKED; opt-in live research BLOCKED ×2; 65 focused voice tests incl. real Silero VAD + real Moonshine CLI cancellation; real-Chromium integration passed) | 43 passed | 51 passed (10 files; 17 voice tests) | `test_all.ps1` 7/7 (exit 0), frontend build; real 90-utterance STT + TTS evaluation | PASS |
| 8 | 333 passed, 3 skipped (live NIM BLOCKED; opt-in live research BLOCKED ×2; 23 focused Phase 8 tests incl. real Windows pywinauto UIA fixture integration; real-Chromium integration passed) | 43 passed | 60 passed (11 files; 9 DesktopPage + export tests) | `test_all.ps1` 7/7 (exit 0), frontend build; real Win32 UIA fixture | PASS |
| 9 | 347 passed, 3 skipped (live NIM BLOCKED; opt-in live research BLOCKED ×2; 18 focused Phase 9 tests incl. real-stack Playwright E2E, recovery, security, scanner, engine pooling, voice runtime; focused voice 68; challenge integration 4; opt-in live research 2) | 44 passed | 60 passed (11 files) | `test_all.ps1` 8/8 (exit 0), secret scan clean 217 files, perf probe all bounds pass, voice smoke, dependency audits | PASS |

## Environment
- Python 3.11.9 (system), Node 26.13.0 / npm 11.20.0 (`cmd /c npm`), Git 2.56.0.
- Rustup 1.29.4 · `stable-x86_64-pc-windows-gnu` 1.101.0 · WinLibs MinGW-w64 16.2.0.
- Chrome 159.0.8154.113 (used for integration tests), Edge 159.0.4402.78. Obscura not installed.
- Git repo on `main`; repo-local identity `Meridian Developer <dev@meridian.local>`.
- Python deps added in Phase 3: langgraph 1.2.25, langgraph-checkpoint-sqlite 3.2.0, aiosqlite 0.22.1.
- Voice deps added in Phase 7 (`backend[voice]`): faster-whisper 1.2.1, moonshine-voice 0.1.6,
  piper-tts 1.9.3, silero-vad 6.3, sounddevice 0.5.6, ctranslate2 4.9.5, torch 2.15.0+cpu,
  onnxruntime, numpy, scipy, av, huggingface_hub; `tinyasr` 0.3.0 CLI (uv tool, separate
  GPL-3.0-or-later tool). Models/eval data under gitignored `data/voice-models/` and
  `data/voice-eval/`; no physical microphone/audio device on this machine.
- Desktop/export deps added in Phase 8: openpyxl 3.1.5, python-docx 1.2.0, pywinauto
  0.6.9 (uia), uiautomation 2.0.29 (evaluated, not adopted), comtypes 1.5.1, pywin32 312
  (real Windows 10.0.26300 interactive desktop available); reportlab 5.1.3 installed but unused
  (PDF not implemented).
- Phase 9 test tooling: Playwright Python 1.65.3 + Chromium 1255, psutil 7.2.2, pip-audit 2.10.1;
  full Python 347 passed / 3 skipped; performance probe on debug engine build; dependency
  audits: npm 0 vulnerabilities, pip-audit only `orjson 3.13.0` (PYSEC-2026-4403/4404/4405/4406,
  no fix; transitive via langgraph-sdk/langsmith), Rust OSV.dev 124 crates 0 findings (`cargo
  audit` CLI not installed).

## Blockers / open items
- **OBSCURA (Phase 2):** not installed / adapter not implemented → typed `Unsupported`. Documented.
- **OPEN (input):** `.hermes/Prompt.md` truncated at line 932 (mid §6 "- DOC") — remaining
  requirements unknown.
- **LIVE NIM (Phase 3):** `NVIDIA_API_KEY` not set → live NIM call **BLOCKED** (skipped honestly);
  client/graph tested against a local stub transport.
- **PROCESS:** independent-review subagent was unavailable in Phase 3 (free usage limit) → review
  done as a separate QA/security pass by the implementer. Phase 4 independent reviewer subagents
  completed: implementation review (1 High, 3 Medium, 3 Low → all fixed, tested and re-verified)
  and low-RAM additions review (6 Medium, 8 Low → all fixed, tested and re-verified before
  commit; see `.hermes/Handoff.md`, `docs/PHASE_4_REPORT.md` §8/§9/§11). Phase 5 independent
  reviewer subagent was again **UNAVAILABLE** (provider `Free usage limit reached`) → separate
  QA/security review pass by implementer found/fixed 2 Medium + 3 Low issues (browser redirect
  URL-policy re-check, over-broad GitHub subpage routing, empty-page status/http_status, dead
  code, duplicate final URLs); see `docs/PHASE_5_REPORT.md` §11.
  Phase 6 independent reviewer subagent **COMPLETED**: 0 Blocking, 6 Should-fix, 5 Nits — all
  6 Should-fix fixed with tests (Pydantic-reserved schema field names rejected, same-source
  disagreement distinguished from cross-source conflict, duplicate/conflict API payload aligned
  with UI, missing required field retains present values + missing-field check, EvidencePage
  guards legacy claims, synthetic unavailable claim runs URL validation); nits addressed (unique
  claim counts consistent, future timestamps rejected, calendar-valid ISO dates, report/origin
  notes); see `docs/PHASE_6_REPORT.md` §11.
  Phase 7 independent reviewer subagent **COMPLETED** with verdict changes requested: 1
  Blocking (docs/report inaccurate, stale counts/placeholders), 3 Should-fix (global
  auto-selection of sole task/approval, non-cancellable/unbounded synthesis with stale playback,
  interrupt not stopping in-flight REST TTS), 4 Nits (unvalidated `task_id` on start, CLI
  stderr paths in errors, Stop semantics wording, legacy eval-cache migration/non-content-hash
  TTS fingerprints) — all fixed with regression tests and re-verified; see
  `docs/PHASE_7_REPORT.md` §11.
  Phase 9 independent reviewer subagent **COMPLETED** with verdict changes requested: 1 Blocking
  (shared pooled `EngineClient` closed by any single failed/timed-out request, tearing down
  concurrent tasks' connections — fixed by not calling `aclose()` on per-request errors plus
  concurrent-request regression test), 6 Should-fix (untracked-file secret scanning, secret-leak
  assertions for prompts/logs/non-JSON exports, honest lifespan-restart naming, crash
  failure-cause assertions, Playwright browser cleanup + recorded request assertion, perf
  warm-up/bounds) and 4 Nits — all fixed and re-verified; see `docs/PHASE_9_REPORT.md` §11.
- **PHASE 5 LIVE PLATFORMS:** real GitHub repo/search succeeded (HTTP 200, evidence captured);
  Reddit public JSON returned HTTP 403 from this network → Source Unavailable (no bypass); X
  live not tested (no `X_BEARER_TOKEN`) → no-token Source Unavailable path tested offline;
  YouTube live watch-page rendering not exercised on real site (oEmbed + rendered path fixture
  tested; real Chromium path verified on example.com and local JS/challenge fixtures).
- **PHASE 5 LIMITS:** anonymous GitHub rate limits (60/h core, 10/min search; optional
  `GITHUB_TOKEN`); X requires `X_BEARER_TOKEN`; Reddit success only fixture-tested from this
  network; per-source adapter choices not exposed in UI yet (settings metadata API only).
- **REAL CAPTCHA (Phase 4):** real third-party CAPTCHA/Cloudflare pages NOT TESTED; local fixture
  challenge page tested (manual-intervention path, re-check, resume). No solving/bypass code.
- **LOW-RAM LIMITS (Phase 4):** extractor is a lightweight tag scanner (not a full HTML5 parser);
  read-only mode/extraction are API/engine features with no UI control yet; asset blocking covers
  images/fonts/media URL patterns only (pattern-based, off by default, not an access-control
  boundary; extensionless/unusual asset URLs may load and substring patterns may over-block);
  visible/headful sessions are never auto-reaped (closed by task cleanup/shutdown); engine
  lifecycle limits are configurable via `MERIDIAN_ENGINE_*` env vars.
- **PHASE 6 LIMITS:** live NIM schema/extraction quality NOT TESTED live (no `NVIDIA_API_KEY`;
  stub transport only); verification requires verbatim quote containment (12+ normalised chars),
  so paraphrased evidence is Unverified by design; conflict grouping normalises entity
  case/whitespace only; verification thresholds env-only (no UI control); task with zero Verified
  claims is marked `failed` (conflict-only research is not promoted as verified).
- **PHASE 7 LIMITS:** no physical microphone/audio device — browser capture/playback/WS tested
  with mocked WebSocket/AudioContext + deterministic PCM; Tenglish evaluation set is synthetic
  Piper TTS audio (not human speech); Moonshine Voice has no Telugu support (probed
  `unsupported_language`); faster-whisper `base` Telugu unreliable (WER 108.96%, mixed-script
  gibberish and long stalls); larger Whisper models not benchmarked (small probe stalled >9 min
  on Telugu, not adopted); optional whisper.cpp and AI4Bharat IndicF5 NOT TESTED; TTS latency
  measured warm-up excluded (Moonshine ~2.2 s, Piper ~0.1 s); TinyASR per-call CLI startup
  yields ~11-17 s mean EN/TE latency; in-process STT/Piper native calls cannot be interrupted
  mid-call (result discarded); destination audio devices absent.
- **PHASE 8 LIMITS:** real desktop provider is Windows-only (non-Windows/unavailable reports
  honest `available=false`); UIA exposes accessible controls only (custom-drawn apps may show
  few/no elements); real-provider integration needs an interactive Windows desktop (test skips
  otherwise); no coordinate clicking/keyboard hooks/screen capture by design; desktop actions are
  explicit manual/API workflows not reachable from LLM/task pipeline; typed text is kept raw in
  SQLite only while pending/executing (required for execution) then scrubbed; multi-process
  concurrent-decision race is defended by conditional UPDATE but no multi-process race harness;
  readable export format is `.docx` (PDF not implemented); live NIM schema/extraction quality
  still NOT TESTED live (no `NVIDIA_API_KEY`).
- **PHASE 9 LIMITS:** live NVIDIA NIM still **BLOCKED** (no `NVIDIA_API_KEY`); real
  third-party CAPTCHA/Cloudflare pages NOT TESTED (local fixture only, no solving/bypass); X
  live API NOT TESTED (no `X_BEARER_TOKEN`); Reddit success path returned HTTP 403 from this
  network (honest Source Unavailable); YouTube watch-page/general-web live rendering not in
  opt-in smoke; physical microphone/audio devices, real human Tenglish speech, whisper.cpp/
  AI4Bharat IndicF5/larger Whisper models, real CUDA GPU success pass NOT TESTED; restart test
  is graceful in-process app lifespan restart (OS-level backend kill not tested); `cargo audit`
  CLI not installed (OSV.dev querybatch used); `orjson 3.13.0` transitive advisories have no fix.
- **NEXT:** Phase 10 — Final Release (packaging/install/run instructions, environment
  configuration guide, user/architecture docs, demo scenarios, release checklist, clean-
  environment verification of documented steps, final report/status consistency, commit/push).
