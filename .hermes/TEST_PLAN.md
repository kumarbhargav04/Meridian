# Meridian — Test Plan & Independent Verification Strategy

Version: 0.1 (Phase 0) · Date: 2026-12-28

## 1. Principles

1. Never claim a feature works because code compiles. Each PASS needs executed tests/logs.
2. Never fabricate test results. Missing credentials/hardware/services → `BLOCKED` or `NOT TESTED`.
3. Tests must be repeatable: controlled local fixture websites (served by a small local test
   server) for browser tests; real websites tested separately and clearly labelled.
4. Independent review is a separate step with a reviewer mindset (QA + security) before a gate.
5. Test output is captured into the phase report (counts, pass/fail, relevant logs).

## 2. Test layers

| Layer | Tooling | Scope |
|---|---|---|
| Python unit | pytest | core utilities, URL validation, redaction, schema generation, verification rules, dedup, NIM client parsing/retry, queue, adapters (with recorded fixtures), report export |
| Python API | pytest + httpx/FastAPI TestClient | every endpoint, error envelopes, auth on engine token, SSE events |
| Python integration | pytest | Python ↔ Rust engine over real HTTP; LangGraph graph runs with stub NIM; checkpoint/resume |
| Rust unit | `cargo test` | trait, error mapping, DOM/AX extraction helpers, URL validation, event serialization |
| Rust quality | `cargo fmt --check`, `cargo clippy -- -D warnings`, `cargo check` | formatting/lints |
| Rust browser integration | `cargo test -- --ignored` / dedicated tests | real Chromium CDP: launch, navigate, DOM, AX, screenshot, click/type/scroll; Obscura evaluation runs |
| Frontend component/UI | Vitest + Testing Library | pages, controls, states, error displays (no fake data) |
| Frontend E2E | Playwright | real flows against running backend + engine: create task, observe progress, approve, export |
| System | scripts + pytest + Playwright | full stack: task creation → real browser research → evidence → report → export; cancellation; restart/resume |
| Security | pytest + manual | prompt-injection fixtures, secret redaction, SSRF/URL policy, approval enforcement, log inspection |
| Performance | scripts | task throughput, memory, screenshot/DOM extraction size bounds |

## 3. Phase-wise testing

| Phase | Tests required before gate |
|---|---|
| 0 | Document review only; environment probe results recorded. No code tests. |
| 1 | `pytest` health/config/logging tests pass; `GET /api/health` real report; Rust `cargo check/test/fmt/clippy` pass on skeleton; frontend builds, unit test + initial UI renders; engine ↔ Python health handshake works. |
| 2 | Rust unit + browser integration tests against real Chrome/Edge: navigation, DOM, accessibility, screenshot (non-empty PNG), errors on bad URL; Obscura evaluation results table (pass/fail/blocked). Python engine client contract tests. |
| 3 | Task API tests; NIM client tests with local stub (success, 429, 500, timeout, malformed JSON, incomplete args); live NIM call if key provided (else BLOCKED); LangGraph plan run; checkpoint/resume test. |
| 4 | Real Chromium click/type/scroll/wait/form/pagination tests on local fixture site; navigation failure handling; execution events emitted in order; cancellation mid-action. |
| 5 | Adapter unit tests with saved real responses; live adapter checks (GitHub public API; YouTube/Reddit/X where accessible → otherwise documented unavailable); normalized result schema validation. |
| 6 | Dynamic schema generation tests; evidence association tests; verification state machine tests (each state reachable and correct); duplicate/contradiction/freshness tests; report generation tests. |
| 7 | Voice unit tests; STT evaluation for English/Telugu/Tenglish with real audio clips; VAD tests; PTT + streaming integration; TTS synthesis outputs; interruption/cancel; licence notes. |
| 8 | Desktop automation tests with approval enforcement (rejected → no action); Excel/CSV/JSON/document export correctness tests (open exported files and verify content). |
| 9 | Full functional, integration, security, recovery (restart/resume, engine crash), performance, voice, real-website and human-intervention (local challenge page) tests. |
| 10 | Clean-environment install verification, packaged run, demo scenarios executed, docs accuracy check, release checklist. |

## 4. Independent review checklist (per phase)

Reviewer looks for and records: incorrect assumptions; missing scope items; broken integrations;
placeholder/TODO/stub code presented as real; hardcoded fake data; unhandled exceptions; security
issues (secrets, injection, unsafe URLs, approval bypass); poor error handling; performance
problems; nonfunctional UI controls; incorrect verification logic; missing tests. Findings are
fixed (Step 6) and affected tests rerun before the gate decision.

## 5. Evidence standard for gate decisions

A phase is `PASS` only if:
- Acceptance criteria in `docs/PHASE_PLAN.md` are each marked met with evidence (test name/log).
- Commands were actually executed and their real results recorded in the phase report.
- Independent review findings are resolved or explicitly recorded as known limitations.
- `DEVELOPMENT_STATUS.md` is updated.

`PASS WITH KNOWN LIMITATIONS` requires each limitation to be listed and non-blocking for the next
phase. `FAIL` blocks the next phase; the phase rolls to the next day.

Each phase report ends with a `BLOCKED / NOT TESTED` table listing anything not executed and why.

## 6. Controlled fixtures

- `backend/tests/fixtures/sites/`: static HTML pages served on 127.0.0.1 (products, companies,
  paginated list, form, login-free workflow, and a *malicious prompt-injection* page).
- `backend/tests/fixtures/nim_stub.py`: local HTTP server emulating NIM responses/failures for
  deterministic tests. Clearly test-only.
- Recorded real API responses stored under `backend/tests/fixtures/recorded/` for adapter tests.
- Audio clips for voice tests (short English/Telugu/Tenglish phrases) created/collected in Phase 7.

## 7. Phase 3 test notes (implemented)
- LLM tests use `tests/fakes.py::NimStub` via `httpx.MockTransport` (per-purpose scripted
  responses/failures); timeout is additionally tested against a real local slow HTTP server.
- Graph tests use `FakeBrowser` with a real `AsyncSqliteSaver`; integration tests use the real
  Rust engine + real headless Chrome + local fixture HTTP server with the stub NIM.
- Live NIM test (`tests/test_live_nim.py`, marker `live`) is skipped with an explicit `BLOCKED:
  NVIDIA_API_KEY not configured` message when no key is present.
- API tests cover idempotency, SSE replay pagination (>500 events), live stream, pause/resume,
  cancel, retry, approvals, concurrency limit and restart recovery.

## 8. Phase 4 test notes (implemented)
- `backend/tests/test_browser_interaction.py` (44 tests): real FastAPI app + SQLite migrations +
  `FakeBrowser` covering action schemas (all 9 actions + 19 invalid payloads), policy/risk
  classification (incl. Enter/Space without selector, target-risk assessment for opaque
  selectors, allow-lists, `allowed_hosts` pre-navigation and post-redirect), challenge detection,
  live view/screenshot, low-risk execution, masking + SQLite request scrubbing, approval flow
  (rejection never executes, context binding fails closed, pending approval blocks navigation),
  challenge pause/visible/recheck/pinning/unavailable, challenge re-check after page/session
  expiry (`409 page_expired`/`session_expired`), cancellation mid-action, active-worker
  rejection, navigation failures, read-only session asset blocking/reconfiguration, Rust extract
  endpoint (success/validation/engine invalid selector → `422 invalid_selector`/expired
  page/session), and recovery from evicted page/session (including `new_page` session expiry).
- `backend/tests/test_interaction_integration.py` (3 tests): real `meridian-engine.exe` + real
  Chromium + local fixture HTTP site — click/type/scroll/wait_for/select/press_key/fill_form/
  missing element/paginate/approved submit_form/rejected click/dead-URL recovery/cancel;
  fixture CAPTCHA pause → visible headful browser → re-check → resume → cancel; cancel mid-action
  on real `wait_for`. Skips honestly if engine/Chromium unavailable (none skipped in Phase 4).
- `backend/tests/test_engine_integration.py` (6 tests, real engine + Chromium): session
  lifecycle, stealth UA compatibility, graceful supervisor shutdown, Obscura unsupported,
  lean Rust extraction (Markdown/structured metadata, selector scoping, truncation, missing
  selector 400/404 bounds, DOM truncation reported), read-only asset blocking (PNG not requested
  while HTML/CSS/JS still load and apply), and bounded lifecycle limits (3rd session evicts LRU,
  3rd page evicts least-recently-active page, idle page/session reaped, `/v1/health` limits).
- Rust unit tests (43 cargo tests total: 27 `meridian-browser` + 16 `meridian-engine`):
  8 extractor tests (Markdown/structured output, entities/attributes, truncation, skipped
  elements/images, dangerous-link rejection + Markdown escaping, raw-text trailing slash + inline
  spacing, raw title + table cells + malformed title, unterminated entities), 1 LRU page-victim
  selection test, engine limits parsing/clamping, extract-404, extract/dom selector validation
  before engine access, and reaper tests proving visible and busy sessions are spared.
- Frontend: 6 files / 26 tests (vitest + jsdom) covering App shell/routes, New Task create +
  approvals + lifecycle + stale-response guard, Live Browser screenshot/actions/challenges/policy
  denial/stale-response guard, Task History lifecycle/errors; plus `tsc --noEmit` + Vite build.
- Full gate `scripts/test_all.ps1` → 7/7 PASS (Rust fmt/clippy/test/build, pytest, vitest,
  frontend build), exit 0. Live NIM remains skipped honestly (`BLOCKED: NVIDIA_API_KEY not
  configured`); real third-party CAPTCHA pages NOT TESTED (local fixture only).
- Independent reviewer subagent findings (1 High, 3 Medium, 3 Low) all fixed and covered by new
  tests before commit; a second independent review of the low-RAM additions (6 Medium, 8 Low)
  was completed before the follow-up commit and all findings were fixed and covered by tests.

## 9. Phase 5 test notes (implemented)
- `backend/tests/test_research_adapters.py`: shared normalized model fields/hashing/display
  status, registry routing (GitHub/YouTube/Reddit/X/general fallback + custom adapters + describe
  metadata), GitHub repo/README/search success, token header only when configured + no secret
  leakage, missing README ok, rate limit/401/403/404/410/429/451 → Source Unavailable, 5xx →
  failed, unsupported search type rejected without network; YouTube oEmbed + rendered watch page,
  let video ID shapes, oEmbed 404/empty page/challenge/no-browser honesty; Reddit post + comments
  (deleted filtered), subreddit hot + search, 403/429/404/HTML login wall → Source Unavailable,
  5xx → failed, descriptive UA + `Accept: application/json`; X no-token/non-post no-network Source
  Unavailable, X API v2 success + metrics/title/canonical + secret not leaked, API 401/403/404/429
  → Source Unavailable; general web browser path bounds content, challenge/policy-block → Source
  Unavailable, navigation failure → failed, missing browser honest.
- `backend/tests/test_research_workflow.py`: stub NIM + fake browser + `httpx.MockTransport` for
  source APIs; graph runs all four platform sources + general browser path, verifies shared
  result fields/evidence, persisted visited-page metadata, events (`research.result`,
  `source.unavailable`, `page.fetched`/`page.failed`), report summary/source lines, extraction
  only receives loaded sources, all-unavailable fails honestly at `observation` without
  fabricating a report, Reddit blocked does not abort general source, settings research metadata
  has no secrets.
- `backend/tests/test_research_integration.py`: real engine + real Chromium against local
  fixture server; JavaScript-assembled sentence proves rendered DOM evidence is extracted and
  verified; fixture challenge page is reported `source_unavailable` (detected, not bypassed) and
  UI/API pages/events/report reflect it. Skips honestly if engine/Chromium unavailable.
- `backend/tests/test_live_research.py` (marker `live`, opt-in `MERIDIAN_RUN_LIVE_RESEARCH=1`,
  default skipped with BLOCKED reason): real GitHub repo/search success, Reddit 403 Source
  Unavailable, X without token Source Unavailable, general/YouTube browser-dependent honesty, and
  real-Chromium `example.com` general web success. Recorded outcomes in `docs/PHASE_5_REPORT.md`.
- `backend/tests/test_engine_integration.py`: split low-RAM lifecycle assertions into
  deterministic LRU eviction test (long TTLs) and idle reaper test (short TTLs) so Chromium
  session launch timing cannot race reaping assertions.
- Full gate `scripts/test_all.ps1` → 7/7 PASS (Rust fmt/clippy/test/build, pytest, vitest,
  frontend build), exit 0. Exact pytest counts recorded in `docs/PHASE_5_REPORT.md`; live NIM
  remains skipped honestly (`BLOCKED: NVIDIA_API_KEY not configured`).

## 10. Phase 6 test notes (implemented)

- `backend/tests/test_verification_engine.py` (17 tests, no network/LLM): dynamic schema
  materialisation (Pydantic model extra-forbid + JSON Schema required/additionalProperties,
  round-trip payload, invalid persisted schema → None), exact six state/label constants,
  verified requires all deterministic checks and exposes value/source URL/quote/retrieved_at/
  method/confidence/uncertainty/checks, LLM assertion with confidence 1.0 on a fabricated quote
  → Unverified, verified quote without value→evidence association → Unverified, stale retrieval
  and low confidence → Partially Verified, missing required field → missing_fields + Partially
  Verified record, cross-source conflict (42 vs 99) → Conflicting Evidence on all claims/records,
  cross-source corroboration counted by distinct sources, duplicate detection counts unique
  claims only, short/non-verbatim/unknown-field/bad URL/bad date/bad URL-value/unfetched-page
  → Unverified with failed check, URL policy blocks private hosts unless fixture override,
  unavailable/blocked/failed pages → Source Unavailable (synthetic claim+record when unclaimed),
  schema validation/LLM/schema-missing failures → Extraction Failed never Verified.
- `backend/tests/test_extraction_verification.py` (6 workflow/API tests, stub NIM + fake
  browser): custom LLM-generated book schema (string/number/boolean/url/date/list_string)
  drives extraction, schema call precedes extraction, extracted records validate and all six
  claims verify (6 verified), result/evidence APIs expose full provenance and no API key,
  cross-source price conflict fails task without promoting conflicting findings, schema
  generation failure and schema validation failure report Extraction Failed honestly with
  events, unavailable source tracked in claims/records/evidence/results, 404s for missing task.
- `backend/tests/test_prompts_and_schemas.py`: schema prompt builder, untrusted-envelope
  containment, TaskSchemaOut/ExtractionOut validation rules (duplicates, reserved names, field
  limits, extra forbid, confidence bounds).
- Existing workflow/API/research suites updated for the schema + records extraction shape
  (`test_graph_workflow.py`, `test_tasks_api.py`, `test_tasks_integration.py`,
  `test_research_workflow.py`, `test_research_integration.py`); fixture task schema is generated
  via the stub `schema` purpose (no hardcoded production schema).
- Frontend: `ResultsPage.test.tsx` (selected task, dynamic schema columns/values/statuses,
  summary badges, JSON Schema toggle, report + Markdown download, schema-failed empty state,
  backend error) and `EvidencePage.test.tsx` (claim provenance fields, checks, status+search
  filters, sources/unavailable/visited pages, conflicts/duplicates, refresh, error), plus
  updated App shell navigation test.
- Full gate `scripts/test_all.ps1` → 7/7 PASS (Rust fmt/clippy/test/build, pytest, vitest,
  frontend build), exit 0. Exact pytest/vitest counts recorded in `docs/PHASE_6_REPORT.md`;
  live NIM remains skipped honestly (`BLOCKED: NVIDIA_API_KEY not configured`).

## 11. Phase 7 test notes (implemented)

- `backend/tests/test_voice_text.py` (15 collected cases): input style/script detection,
  transcript normalization, `segment_for_tts` (pure EN/TE, mixed-script Tenglish, romanised
  lexicon, punctuation/numbers), `assess_transcript` unclear cases + clear EN/TE/Tenglish,
  PCM/WAV/resample helpers.
- `backend/tests/test_voice_vad.py` (14): deterministic `VadSegmenter` state machine with
  `FakeVadEngine` (preroll padding, arbitrary chunk boundaries, short-speech discard, forced
  max-utterance end, hysteresis, config from settings), real Silero VAD ONNX probability on
  silence (skips only if `silero-vad` not installed), TinyASR JSON-lines stream parsing/word join,
  TinyASR command construction + unsupported language, faster-whisper/Moonshine availability
  guards, `SttRouter` primary/fallback/attempts/errors, typed `VoiceError`.
- `backend/tests/test_voice_tts.py` (13): EN->Moonshine TTS / TE->Piper routing, Tenglish
  language-aware segmentation + silence join, fallback on unavailable/failed primary, input
  validation, resampling, empty provider audio skipped, local vs remote processing disclosure,
  unavailable providers/disabled voice status, missing-model availability, routes without
  providers, WAV round-trip, async Moonshine TTS cancellation terminates/reaps a real
  subprocess, failure message does not leak CLI stderr.
- `backend/tests/test_voice_commands.py` (5): parser variants + wake phrase + EN/Telugu verbs,
  create task/help/validation, task lifecycle/select/context/error parity with the typed API,
  approval flow through the shared approval service (rejection never acts), explicit-id/selected-
  context requirement (no global auto-selection), nonexistent `task_id` rejected on start, stale
  context cleared after deletion.
- `backend/tests/test_voice_ws.py` (12): status + synthesize REST, disabled voice blocks REST/WS,
  default status does not load models, config defaults, WS origin checks + protocol validation,
  PTT unclear speech never changes task state, mute/stop/cancel/interrupt epoch staleness, live
  streaming partial segmentation + stop, speak errors/interrupt, single in-flight speak bound +
  interrupt cancellation with no stale audio, VAD fallback + remote disclosure + max utterance
  length, no raw-audio files written (filesystem snapshot).
- `backend/tests/test_voice_eval_script.py` (6): eval normalization preserves Telugu combining
  marks, WER/CER scoring, latency stats/percentile, cache fingerprints include model config,
  content-hash model fingerprint changes with file bytes, path sanitizer, cache round-trip.
- `frontend/src/pages/VoicePage.test.tsx` (11) + `frontend/src/voice/audio.test.ts` (6):
  real status/providers/licences/local + remote disclosure, disabled backend, PTT audio streaming
  + partial/final transcripts + commands, live mode + language choice + stop,
  mute/stop/cancel/interrupt messages, unclear speech safety, REST TTS + in-memory play/stop,
  interrupt aborting in-flight synthesis via AbortSignal with no stale playback, mic permission
  error, server/TTS error display; PCM16 base64 round-trip, 48k/8k resampling, worklet capture
  cleanup, missing mic API error, playback stop. `App.test.tsx` updated for the real Voice page.
  Frontend total: 10 files / 51 tests (17 voice tests).
- `scripts/voice_eval.py` (real run, `docs/VOICE_EVALUATION.md` + `docs/voice_eval_results.json`):
  30 FLEURS EN + 30 FLEURS TE human utterances (CC-BY-4.0, pinned revision) + 30 SYNTHETIC
  Piper-rendered Tenglish utterances (explicitly labelled, not human speech); TinyASR EN/TE,
  faster-whisper EN/TE/Tenglish, Moonshine EN (TE/Tenglish and TinyASR Tenglish probed as
  unsupported and rejected); corpus/mean WER + CER, mean/median/p95/min/max latency, RTF,
  per-utterance references/hypotheses, warm-up excluded; TTS providers (Moonshine TTS, Piper en,
  Piper te) and production `TtsService` routes en/te/tenglish with latency, RTF, non-silence and
  segmentation; licence register; NOT TESTED list (whisper.cpp, AI4Bharat IndicF5, real human
  Tenglish corpus, physical microphone, larger Whisper models). Resumable cache keyed by model
  fingerprint; `scripts/voice_setup.ps1` reproduces environment/models/data.
- Real evaluation findings: TinyASR Telugu WER 18.57% / CER 4.72%, English WER 12.88% (latency
  ~10.9 s EN / ~17.3 s TE per utterance due to per-call CLI startup); faster-whisper base English
  WER 10.20% / 2.5 s, Tenglish (synthetic) WER 40.69%, but **Telugu fails badly** (WER 108.96%,
  mixed-script gibberish, up to 76 s decode stalls) - documented as a measured warning; Moonshine
  EN WER 25.75% / 1.25 s (fastest) and rejects Telugu/Tenglish. TTS all non-silent (warm-up
  excluded; fresh TTS cache with content-hash model fingerprints): Moonshine TTS 2,158 ms (RTF
  0.611), Piper en 108 ms, Piper te 94 ms; production routes en 2,134 ms, te 96 ms, segmented
  Tenglish 2,413 ms.
- Full gate `scripts/test_all.ps1` -> 7/7 PASS (Rust fmt/clippy/test/build, pytest,
  vitest, frontend build), exit 0; pytest 310 passed / 3 skipped (pre-existing live NIM + live
  research BLOCKED opt-ins), focused voice suite 65 passed, cargo 43 passed, vitest 51 passed.

## 12. Phase 8 test notes (implemented)
- **Focused backend suites:** `backend/tests/test_exports_api.py` (formats/validation; parametrized
  xlsx/csv/json/docx roundtrip: reopen xlsx with openpyxl, csv with csv.reader, json with json,
  docx with python-docx; secrets absent from raw downloads AND decompressed xlsx/docx XML;
  formula injection neutralized in xlsx text cells and CSV cells/headers; unique headers;
  audit log without secrets; path traversal/invalid path/missing file; empty-result task; delete
  removes file/row then 404; task deletion removes generated export files), `test_desktop_api.py`
  (deterministic fake provider: capabilities/technology evaluation, disabled/unavailable 503,
  window list/inspect no values, dry-run masking/no persistence/no execution, strict schema
  validation, request persists pending 202 and masks text, reject scrubs DB and never executes,
  approve executes once with exact stored bindings and scrubs DB, invoke/focus/close, unsupported
  action rejected without row, execution failure mapping/scrub, unexpected error generic 500,
  startup recovery fails `executing` and legacy `approved` rows scrubbing text while leaving
  pending, idempotent mask count + literal `***` counted once, audit actions and separation
  from browser/task approvals),
  `test_desktop_windows_integration.py` (real Windows + real pywinauto UIA + native Win32
  fixture: live capabilities/probe, window list, inspect Edit/Button/password with supports flags
  and no values, dry-run masking, approve set_text writes real text, approve invoke writes
  fixture JSON `{"clicks":1,"text":"meridian-real-desktop"}`, target-control-renamed approval
  fails closed 409 `target_changed` and executes nothing, renamed-window approval fails
  closed 409 `window_changed` and executes nothing, pending action after close fails closed 409
  and scrubs text, approved close_window closes fixture; audit details contain no typed text;
  skipped on non-Windows or unavailable UIA).
- **Frontend tests:** `DesktopPage.test.tsx` (capabilities/tech eval/unavailable state, inspect
  window + password flag + target select, dry-run preview/button gating, request 202 -> approve/
  reject/decision reason, masked typed-text count only in history, changed-window 409 failure
  refresh, stale dry-run busy-state recovery, duplicate-control effective-selector index, Edit
  target default `set_text`), `ResultsPage.test.tsx` (export create/list/download href/delete + error state),
  `App.test.tsx` (10 sections including Desktop Automation, footer Phase 8, real page not
  placeholder).
- **Real desktop probe/manual evidence:** Windows 10.0.26300 interactive desktop; pywinauto UIA
  probe ~33 ms, 7 windows; native fixture Inspect 9 elements, Button invoke + Edit set_text
  verified by fixture JSON. Real-provider integration test executed and passed on this host.
- **Honest NOT TESTED:** third-party custom-drawn apps (UIA exposes few controls), real
  credential-entry/blocked-workflow scenarios (no such automation exists), multi-process
  concurrent approval race (single-use conditional UPDATE covered by DB semantics/tests in-process
  only; no multi-process race harness), non-Windows providers (adapter reports unavailable),
  PDF export (not implemented; `.docx` is readable document format).

## 13. Phase 9 test notes (implemented)
- **Real-stack E2E:** `test_e2e_playwright.py` — real uvicorn serving built `frontend/dist`, real
  app/engine/Chromium, local fixture, NIM stub; create task → approval → approve → completed
  events → Results/Evidence → xlsx export download/validate/delete → second task reject/cancel
  (fixture GET count proves rejection never fetched) → nav smoke; no `pageerror`; browser closed
  on setup failure. Skips honestly without built frontend/engine/Playwright/Chromium.
- **Recovery:** `test_recovery_integration.py` — real engine process force-kill mid-task →
  engine health unavailable, task `failed` with engine-unavailable error (not stub gate timeout)
  and `task.failed` payload, no fabricated result, backend responsive + new task; graceful app
  lifespan restart (not OS-level kill) while extraction in flight → new app on same data dir
  sees `paused` (`interrupted_by_shutdown`/`interrupted_by_restart`) → resume completes with
  verified evidence and fixture fetched once.
- **Security:** `test_security_integration.py` — real-browser prompt-injection fixture
  (escaped `</untrusted_content>` breakout contained, fabricated claim `unverified` only under
  Unverified section, verified report clean); secret absent from NIM stub prompt messages (only
  expected Bearer header), captured redacted logs, task/events/results/evidence and all four
  export formats incl. decompressed xlsx/docx XML; JSON export excludes injected claim/
  instructions; security headers/CORS and traversal checks (404 or exact SPA shell, no README/
  `.env.example` markers).
- **Secret scan:** `test_secret_scan.py` — repo clean (empty and real env-secret scans); planted
  nvapi/private-key/GitHub/GitLab/Google/npm/env-value shapes detected; fixture key shape and
  env templates allowed; temporary git repo proves untracked planted secret detection, CLI exit
  1, tracked `.env` flagged, `.env.example` allowed. CLI clean: 217 files, 0 findings.
- **Performance:** `scripts/performance_check.py` — all six explicit smoke bounds pass; health
  cold 240.05 ms then p50 3.67 / p95 4.28 ms; small warm-up 992.99 ms + runs [720.18, 700.52,
  810.13] median 720.18 ms; 300 KB page 792.68 ms with `source_text_length=8000` (limit),
  prompt 8,525 chars, evidence present, tail sentinel absent; live navigate 436.38 ms, PNG
  1440×900 13,424 bytes; RSS +664.4 MB.
- **Voice:** `test_voice_stt_runtime.py` (fake-model unit tests for `auto` CUDA failure → cached
  CPU int8 retry and explicit `cuda` honest failure); real smoke on cached FLEURS EN + local
  models exercised the real CUDA→CPU fallback (`fallback_used=false`, 6,417 ms cold / 1,588 ms
  warm) and Moonshine TTS EN (84,000 PCM bytes, 5,516 ms).
- **Engine pooling:** `test_engine_process.py` adds per-`(loop,timeout)` client cache,
  within-loop pool reuse, and concurrent-request survival when another request times out.
- **Real-website / challenge:** opt-in live research 2 passed (GitHub ok; Reddit 403/X no-token/
  YouTube/general no-browser honest Source Unavailable); challenge integration 4 passed (local
  challenge fixture manual intervention/recheck/resume, no solving/bypass).
- **Gate / audits:** full gate 8/8 PASS exit 0 (Rust 44, vitest 60/11 files, build 33 modules,
  secret scan clean, pytest 347 passed / 3 skipped); npm 0 vulnerabilities; pip-audit only
  `orjson 3.13.0` advisories (no fix); OSV.dev Rust 124 crates 0 findings.
- **Honest NOT TESTED / BLOCKED:** live NIM BLOCKED (no `NVIDIA_API_KEY`); real third-party
  CAPTCHA/Cloudflare pages; X live API; Reddit success path from this network; live YouTube
  watch-page/general-web rendering in opt-in smoke; physical microphone/audio; real human
  Tenglish speech; whisper.cpp/AI4Bharat IndicF5/larger Whisper models; real CUDA GPU success
  pass; OS-level backend process kill/restart; `cargo audit` CLI.
