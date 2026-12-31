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
