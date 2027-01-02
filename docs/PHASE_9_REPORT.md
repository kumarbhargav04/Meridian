# Phase 9 Report - End-to-End Testing & Hardening

## 1. Phase name and objective

**Phase 9 - End-to-End Testing & Hardening.** Execute and harden the complete Meridian stack:
functional UI E2E, integration, security/prompt-injection fixtures, recovery (engine crash and
graceful app lifespan restart/resume), performance, voice, real-website (honest availability) and
human-intervention local-challenge tests; scan the repository for secrets; audit dependencies;
fix every defect found and re-test; obtain an independent review; and record honest
PASS/BLOCKED/NOT TESTED evidence in this report and the persistent project documents.

## 2. Features implemented

### 2.1 Full-stack Playwright E2E (`backend/tests/test_e2e_playwright.py`)

- Starts a **real uvicorn HTTP server** serving the built `frontend/dist` SPA, with the real
  backend app (`create_app`), the **real Rust `meridian-engine.exe`** and **real headless
  Chromium**, driving a local fixture website; the NVIDIA NIM transport is the existing
  deterministic local `NimStub` (no network).
- Drives the visible UI controls end to end: Dashboard → create a task (`#task-prompt`,
  `#task-title`, `Create task`) that stops at the high-risk approval gate → approve the browser
  action (`Approve action`) → observe completed execution events → open Results and Evidence
  viewer → generate a real `.xlsx` export via `#export-format` / `Create export` → download it
  through the table `Download` link, validate the xlsx bytes/contents, and delete it via the
  `Delete` button → create a second task and reject its approval (`Reject action`) → verify no
  execution occurred (the fixture server recorded exactly one page GET, from the first task) →
  smoke every navigation section in `Primary navigation` with no uncaught JS `pageerror`s.
- Browser context/page/navigation failures close the launched browser in `_open_page` before
  re-raising, so no Chromium process leaks on setup errors.
- Skips honestly when the engine binary, built frontend, Playwright package or Chromium is
  unavailable.

### 2.2 Recovery integration (`backend/tests/test_recovery_integration.py`)

- **Engine crash mid-task:** launches the real engine and a task, kills the engine process
  (`taskkill /F /PID` on Windows / SIGKILL otherwise), then asserts backend health reports the
  engine `unavailable`, the task reaches `failed` with a `task.failed` event whose error and
  payload identify the unavailable engine (not the stub gate timeout), no fabricated result, one
  released `sites` call and no `extract` call, the backend stays responsive, and a subsequent
  task can still be created/processed.
- **Graceful app lifespan restart + checkpoint resume:** starts app instance #1 on a temporary
  data directory, lets a task reach the extraction node (blocked deterministically in the NIM
  stub), shuts app #1's lifespan/runner down while the node is in flight, then starts a
  **brand-new app instance** on the same data directory (which launches a new engine process).
  The new app recovers the task as `paused` with a `task.paused` event
  (`interrupted_by_shutdown`/`interrupted_by_restart`); resuming completes it with verified
  evidence, and the local fixture page was fetched only **once** (checkpoint resume did not
  re-navigate/re-fetch). This is an in-process lifespan restart, **not** an OS-level backend
  process kill (see §10). Skips honestly without engine/Chromium.

### 2.3 Security integration (`backend/tests/test_security_integration.py`)

- **Prompt-injection fixture in a real browser:** a local fixture page contains hostile
  instructions and an HTML-escaped closing-tag breakout attempt
  (`&lt;/untrusted_content&gt;`, injection instructions). The real engine/Chromium render it;
  the NIM stub deliberately returns a fabricated claim/quote suggested by the injection. The
  test asserts the page text stays inside the untrusted channel (escaped envelope, static
  system prompt), the fabricated quote is deterministically classified `unverified` and appears
  only under `## Unverified claims (not counted as findings)`, the verified report section is
  clean, the configured secret (`TEST_API_KEY`/`NVIDIA_API_KEY` value) is absent from outbound
  NIM prompt messages (`NimStub.calls`; it only appears in the expected `Authorization: Bearer`
  header), formatted/redacted application logs, task/events/results/evidence, and json/xlsx/csv/
  docx exports (including decompressed xlsx/docx archive XML), and the JSON export excludes the
  injected claim and instructions (source snippets may retain raw untrusted page text as
  provenance).
- **Headers/CORS/traversal:** checks baseline security headers and CORS behavior on the served
  SPA and API, plus path-traversal attempts (`..%2f`, `%2e%2e`, `.env.example`) that must return
  404 or the exact SPA shell (`<div id="root">`, no README/env markers).

### 2.4 Secret scanner (`scripts/secret_scan.py`, `backend/tests/test_secret_scan.py`)

- Scans files listed by `git ls-files --cached --others --exclude-standard -z` (tracked files
  plus new untracked non-ignored files, so work in progress is covered before commit; filesystem
  walk fallback when git is unavailable) for `nvapi-*` keys (test/example placeholders excluded),
  private-key headers, GitHub PATs (classic + fine-grained), GitLab PATs, Slack tokens, AWS
  access key IDs, Google API keys, npm tokens, and literal values of configured secret env vars
  (`NVIDIA_API_KEY`, `GITHUB_TOKEN`, `X_BEARER_TOKEN`); flags a `.env*` file (`/`-location
  tracked or untracked) while allowing templates (`.env.example`, `.env.template`, `.env.sample`,
  `.env.*.example`/`.template`/`.sample`). Patterns are assembled from pieces so the scanner never
  flags its own source. Exit code 0 clean / 1 findings.
- Current repository scan: **clean - 217 listed text files scanned, 0 findings**.
- Tests: repository is clean (explicit empty env-secret set and real env-secret scan); planted
  secret shapes and env values are detected; test fixture key shape and env templates are
  allowed; a temporary git repository proves untracked planted secrets are found, CLI exits 1 on
  findings, tracked `.env` is flagged, and `.env.example` is allowed.

### 2.5 Performance probe and hardening (`scripts/performance_check.py`)

- Real backend + real Rust engine + real Chromium against local fixtures and the NIM stub;
  measures `/api/health` latency (cold first call reported separately, then 40 sequential warm
  samples), one small research-task warm-up (reported separately) followed by three measured
  small-task runs, a 300 KB large-page task (bounded extracted text + bounded extraction prompt,
  tail sentinel absent), live browser navigation + state + screenshot (format/dimensions/bytes),
  and process-tree RSS via `psutil` before/after.
- Explicit generous regression-smoke bounds (`PERF_BOUNDS` in the script, echoed with pass/fail
  in the output JSON, failure exits 1): health p50 ≤ 50 ms, p95 ≤ 150 ms, small-task median
  ≤ 2000 ms, large-page task ≤ 4000 ms, live navigate ≤ 3000 ms, RSS delta ≤ 2500 MB, plus
  large-page text/prompt/screenshot content bounds.
- Defects found and fixed (see §8/§9):
  - Rust `probe_browser()` spawned Chrome `--version` on every `/v1/health`; now cached with
    `OnceLock` (`engine/crates/meridian-browser/src/chromium.rs`) plus unit test
    `probe_browser_result_is_cached_and_stable`; environment overrides are read on first call
    only (documented in the function comment; session launch still resolves live).
  - Backend `EngineClient._request` created/closed a fresh `httpx.AsyncClient` per call
    (~200 ms/call on Windows); now reuses a pooled client per event loop with `aclose()`, and
    `EngineSupervisor` caches clients per `(loop, timeout)` and closes them on start/shutdown
    (`backend/meridian/engine_client/client.py`, `process.py`); tests added in
    `test_engine_process.py`.
- Measured improvement (same host, after fixes in `perf_results.json`): health p50
  **655.4 ms → 3.67 ms**, p95 **961.41 ms → 4.28 ms** (cold first call 240.05 ms); small task
  median **2404.53 ms → 720.18 ms** (warm-up 992.99 ms; measured runs 720.18 / 700.52 /
  810.13 ms); large-page task **2504.32 ms → 792.68 ms**; live navigate
  **1709.83 ms → 436.38 ms**. Large-page assertions: `source_text_length=8000` =
  `TASK_PAGE_TEXT_LIMIT`, extraction prompt 8,525 chars, evidence included, tail sentinel absent.
  Live browser: PNG 1440×900, 13,424 bytes; live state 163.67 ms. RSS: baseline 142.4 MB →
  465.8 MB after small tasks → 806.8 MB after large task (+664.4 MB total for backend + engine +
  Chromium; browser process tree dominates). All `bounds` pass.

### 2.6 Voice smoke + runtime hardening

- Real local voice smoke against cached FLEURS English audio and cached local models (no
  network, no microphone): two FLEURS EN utterances transcribed by `faster_whisper` locally
  (first 6,417 ms including model load and CUDA→CPU fallback; second 1,588 ms; `fallback_used`
  false, provider `faster_whisper`, confidence 0.844 / 0.916); Moonshine TTS synthesized
  "Hello from Meridian voice smoke test." locally at 16 kHz (84,000 PCM bytes = 2,625 ms,
  latency 5,516 ms).
- Defect found: on this Windows host `ctranslate2.get_cuda_device_count()` reports a CUDA device
  while CUDA runtime libraries (`cublas64_12.dll`) are missing, so with `VOICE_WHISPER_DEVICE=auto`
  the model loaded but every inference failed (`faster_whisper_failed`) and quietly fell back to
  TinyASR. Fixed in `backend/meridian/voice/stt.py`: `_get_model`/`_transcribe_sync` share a
  `_build_model` helper; if `device=auto` and CUDA inference fails, it rebuilds and caches a CPU
  `int8` model and retries once under the provider lock; explicit `device=cuda` still reports
  the failure honestly (no silent downgrade). Tests in `backend/tests/test_voice_stt_runtime.py`
  (`test_auto_device_falls_back_to_cpu_when_cuda_inference_fails`,
  `test_explicit_cuda_device_failure_is_reported_not_silently_downgraded`). Those unit tests use
  deterministic fake models; the real CUDA-load/inference failure → CPU int8 retry path was
  exercised by the real smoke above. A working CUDA GPU success pass was **not tested** on this
  host (see §10).
- Evaluation note: `docs/VOICE_EVALUATION.md` (commit `9400324`) was generated on CPU `int8`
  before this transcribe-time fallback fix; its measured CPU numbers remain representative of
  the resolved CPU `int8` runtime, but its settings block records `device=auto` without resolved
  fields (see §10).

### 2.7 Gate script and dev dependencies

- `scripts/test_all.ps1` now runs: Rust fmt/clippy/test/build → frontend vitest → frontend
  typecheck + production build → `python scripts/secret_scan.py` → `python -m pytest`. The
  frontend build now runs **before** pytest so the Playwright E2E test finds `frontend/dist`
  in a clean environment, and the secret scan gates every full run.
- `backend/pyproject.toml` dev extras add `playwright>=1.50` (E2E; requires
  `python -m playwright install chromium`) and `psutil>=5.9` (`performance_check.py` RSS).

## 3. Files created or modified

**Created**
- `backend/tests/test_e2e_playwright.py`
- `backend/tests/test_recovery_integration.py`
- `backend/tests/test_security_integration.py`
- `backend/tests/test_secret_scan.py`
- `backend/tests/test_voice_stt_runtime.py`
- `scripts/secret_scan.py`
- `scripts/performance_check.py`
- `docs/PHASE_9_REPORT.md`

**Modified**
- `backend/meridian/engine_client/client.py` (pooled `httpx.AsyncClient` per event loop +
  `aclose()`)
- `backend/meridian/engine_client/process.py` (per-loop/timeout client cache, close on
  start/terminate)
- `backend/meridian/voice/stt.py` (faster-whisper `auto` CUDA→CPU fallback at transcribe time)
- `backend/tests/test_engine_process.py` (pooling/caching + concurrent-error regression tests)
- `engine/crates/meridian-browser/src/chromium.rs` (cached `probe_browser()` + test)
- `backend/pyproject.toml` (`playwright`, `psutil` dev extras)
- `scripts/test_all.ps1` (frontend build before pytest, secret scan step)
- `docs/PHASE_PLAN.md`, `README.md`,
  `.hermes/{DEVELOPMENT_STATUS,CHANGELOG,Handoff,ARCHITECTURE,SECURITY,TEST_PLAN}.md`
  (`.env.example` unchanged - Phase 9 adds no environment variables)

## 4. Architecture changes

- No new runtime product features or database migrations. Hardening changes:
  - Rust health probing caches the Chrome version probe process-wide (`OnceLock`), removing a
    subprocess spawn from every `/v1/health`.
  - Python `EngineClient` keeps a pooled `httpx.AsyncClient` per running event loop; the
    `EngineSupervisor` caches one client per `(event loop, default timeout)` and closes all
    clients before engine start and on shutdown/terminate, avoiding cross-loop reuse and
    connection leaks while preserving per-request timeout overrides.
  - `FasterWhisperProvider` gains a lazy per-call runtime fallback: `auto` device tries
    CUDA first and, if model loading or inference fails at runtime, rebuilds a cached CPU
    `int8` model and retries once under the existing lock; explicit `cuda` never downgrades.
- Test infrastructure: new real-stack E2E/recovery/security integration layers and reusable
  `scripts/secret_scan.py` + `scripts/performance_check.py`; `scripts/test_all.ps1` enforces the
  secret scan and builds the SPA before Python tests.

## 5. Commands executed

```powershell
# Full gate from repo root (Windows)
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_all.ps1

# Exact Python suite counts (from backend/, double -q suppressed by overriding addopts)
python -m pytest -o addopts="" -q -rs --tb=short

# Focused Phase 9 suites (from backend/)
python -m pytest -o addopts="" -q -rs tests/test_e2e_playwright.py tests/test_recovery_integration.py tests/test_security_integration.py tests/test_secret_scan.py
python -m pytest -o addopts="" -q tests/test_research_integration.py tests/test_interaction_integration.py
python -m pytest -o addopts="" -q tests/test_voice_commands.py tests/test_voice_text.py tests/test_voice_tts.py tests/test_voice_vad.py tests/test_voice_ws.py tests/test_voice_eval_script.py tests/test_voice_stt_runtime.py

# Opt-in live website smoke (real network; honest availability)
$env:MERIDIAN_RUN_LIVE_RESEARCH = "1"
python -m pytest -o addopts="" -q -rs -s tests/test_live_research.py

# Secret scan
python scripts/secret_scan.py

# Performance probe (real backend/engine/Chromium)
python scripts/performance_check.py --output "$env:LOCALAPPDATA\Temp\opencode\perf_results.json"

# Dependency audits
cmd /c "npm audit --json"                          # frontend/ -> 0 vulnerabilities
python -m pip_audit --no-deps -r meridian_reqs_base.txt
python -m pip_audit --no-deps -r meridian_reqs_basedev.txt
python -m pip_audit --no-deps -r meridian_reqs_all_notorch.txt
# Rust: cargo audit CLI not installed; OSV.dev querybatch against all 124 Cargo.lock crates

# Engine rebuild after Rust change
cargo build --manifest-path engine/Cargo.toml
```

## 6. Tests performed

**Full Python suite: 347 passed, 3 skipped** (`test_live_nim.py` BLOCKED no `NVIDIA_API_KEY`;
`test_live_research.py` 2 BLOCKED opt-in; 2 warnings: `audioop` deprecation and silero-vad
resource path deprecation). Phase 9 adds 10 test functions across five new files plus 3 engine
pooling/regression tests.

- **Full-stack Playwright E2E - 1 passed (~20 s):** real uvicorn + built SPA + real engine +
  real Chromium + local fixture + NIM stub; create/approve/complete/Results/Evidence/xlsx
  export download-validate-delete/second-task reject (fixture saw only the first task's page
  GET)/nav smoke; no page errors.
- **Recovery integration - 2 passed (~15 s):** real engine kill mid-task → honest `failed`
  task with engine-unavailable error/no fabricated result/backend still serving + new task
  works; graceful app lifespan restart while blocked in extraction → new app instance sees
  `paused` (`interrupted_by_shutdown`/`interrupted_by_restart`) → resume completes with verified
  evidence and the fixture page was fetched only once.
- **Security integration - 2 passed:** real-browser prompt-injection fixture contained
  (escaped `/untrusted_content` breakout, fabricated claim unverified, only in Unverified
  section, verified report clean, secret absent from outbound NIM prompt messages, captured
  redacted logs, task/events/results/evidence and json/xlsx/csv/docx exports including
  decompressed XML, JSON export excludes injected claim/instructions), plus security
  headers/CORS/traversal checks.
- **Secret scan - 3 passed + CLI clean:** 217 listed text files (tracked + untracked
  non-ignored) scanned, 0 findings; detects planted key/private-key/PAT/env-value shapes,
  untracked planted secrets and tracked `.env`, CLI exit code 1 on findings.
- **Voice runtime fallback - 2 passed:** auto CUDA inference failure → CPU int8 retry cached
  (one retry only), explicit CUDA failure surfaced honestly.
- **Engine pooling/regression - 3 new passed:** supervisor per-loop/timeout client cache,
  pooled client reuse within a loop, and per-request timeout/error does not close the shared
  pool while a concurrent request completes.
- **Focused Phase 9 suite (6 files incl. runtime/engine tests) - 18 passed (~33 s).**
- **Focused voice suite (7 files) - 68 passed (~20 s):** existing 66 voice tests + 2 new runtime
  tests; includes real Silero VAD and real Moonshine CLI cancellation.
- **Challenge / human-intervention integration - 4 passed (~24 s):**
  `test_research_integration.py::test_real_browser_renders_general_page_and_reports_challenge_source_unavailable`
  and `test_interaction_integration.py::test_real_browser_captcha_pauses_visible_intervention_recheck_and_resume`
  (local challenge fixture: visible manual intervention, re-check, resume; no CAPTCHA
  solving/bypass) plus real action/cancel tests.
- **Real voice smoke (cached FLEURS EN + local models):** STT faster_whisper EN on two FLEURS
  utterances (6,417 ms cold incl. fallback / 1,588 ms warm, local, no fallback), TTS Moonshine
  EN 16 kHz non-empty (84,000 PCM bytes / 2,625 ms, latency 5,516 ms).
- **Opt-in live network research (`MERIDIAN_RUN_LIVE_RESEARCH=1`) - 2 passed (~5 s):** GitHub
  repo HTTP 200 + readme/evidence; GitHub search HTTP 200 + 5 evidence items; YouTube
  no-browser `Source Unavailable`; Reddit public JSON HTTP 403 → `Source Unavailable` (no
  bypass); X no-token → `Source Unavailable` (requires `X_BEARER_TOKEN`, no scraping);
  general web no-browser → `Source Unavailable`. All outcomes honestly reported, nothing
  fabricated.
- **Performance probe passed all bounds** (real stack; see §2.5 for measured numbers).
- **Frontend - 11 files / 60 tests passed**, typecheck + production build (33 modules) passed;
  unchanged from Phase 8 but re-run in the full gate.
- **Rust - 44 passed** (28 `meridian-browser` including new cached-probe test + 16
  `meridian-engine`), `cargo fmt --check` + `cargo clippy -D warnings` clean.

## 7. Test results

- Full gate `scripts/test_all.ps1`: **8/8 PASS, exit code 0** - Rust fmt/clippy/test/build,
  Frontend vitest, Frontend typecheck+production build, Python secret scan, Python pytest.
- Python: **347 passed, 3 skipped**; focused Phase 9 suite 18 passed; challenge integration 4
  passed; focused voice suite 68 passed; live research opt-in 2 passed (real network, honest
  availability).
- Rust: **44 passed**, fmt/clippy clean.
- Frontend: **11 files / 60 tests passed**, build 33 modules.
- Secret scan: **clean** (217 listed files, 0 findings).
- Performance: all bounds passed; health p50 3.67 ms / p95 4.28 ms, small task median
  720.18 ms, large-page 792.68 ms with bounded text/prompt, live navigate 436.38 ms, PNG
  1440×900 valid; RSS +664.4 MB for full browser+engine task tree.
- Dependency audits: `npm audit` **0 vulnerabilities** (144 dependencies: 4 prod / 141 dev /
  optional/peer counted); `pip-audit` base/dev/voice-notorch closures each report only
  **orjson 3.13.0** (8 advisory rows = 4 unique IDs PYSEC-2026-4403/4404/4405/4406, no fix
  versions available; transitive via `langgraph-sdk`/`langsmith`, not imported directly by
  Meridian); Rust OSV.dev querybatch over **124 crates: 0 findings** (`cargo audit` CLI not
  installed).
- Live website results: GitHub ok (HTTP 200), Reddit public JSON HTTP 403 → Source
  Unavailable, X no-token Source Unavailable, YouTube/general-web no-browser Source
  Unavailable.
- **BLOCKED:** live NVIDIA NIM (`test_live_nim.py` skipped - no `NVIDIA_API_KEY`).
- **NOT TESTED:** real third-party CAPTCHA/Cloudflare pages (local fixture used; no solving/
  bypass code), X live API (no `X_BEARER_TOKEN`), Reddit success path from this network (403),
  YouTube watch-page rendering live, physical microphone/browser audio devices, real human
  Tenglish corpus, whisper.cpp / AI4Bharat IndicF5 / larger Whisper models, real CUDA GPU
  success pass for faster-whisper, `cargo audit` CLI.

## 8. Bugs discovered

- `/v1/health` spawned Chrome `--version` on every call (Rust `probe_browser()`), making health
  checks take hundreds of milliseconds.
- Backend `EngineClient._request` created and closed a new `httpx.AsyncClient` per engine call,
  adding ~200 ms per call on Windows and dominating task/health latency.
- faster-whisper with `device=auto` selected CUDA on a Windows host where
  `ctranslate2.get_cuda_device_count()` reports a device but CUDA runtime DLLs
  (`cublas64_12.dll`) are missing: the model loaded (or inference failed) and every English
  transcription failed with `faster_whisper_failed`, silently falling back to TinyASR. This was
  discovered during the Phase 9 real voice smoke.
- Independent Phase 9 review found 1 Blocking defect: the shared pooled `EngineClient` was
  closed (`aclose()`) on any single failed/timed-out request while the supervisor shares it
  across concurrent tasks, which would tear down another task's in-flight engine connection.
- Review also found gaps in test rigor (untracked-file secret scanning, secret-leak assertions
  for prompts/logs/non-JSON exports, honest naming of the restart test, crash failure-cause
  assertions, browser cleanup/request assertions, performance warm-up/bounds, edge-case nits)
  - all recorded and resolved in §11.

## 9. Bugs fixed

- **Rust health probe:** `probe_browser()` result cached process-wide via `OnceLock<Value>`;
  test `probe_browser_result_is_cached_and_stable` verifies repeated calls return the same
  cached payload. `cargo test` 44 passed; engine rebuilt.
- **Engine HTTP pooling:** `EngineClient` reuses one `httpx.AsyncClient` per event loop and
  exposes `aclose()`; `EngineSupervisor` caches clients per `(loop, default_timeout)` and
  closes them on `start()`/`_terminate()`. Per-request `httpx.HTTPError` (including timeouts)
  no longer calls `aclose()` on the shared pool; regression test
  `test_request_error_does_not_close_shared_pool_for_concurrent_requests` proves a concurrent
  request still completes on the same live pool after another request errors. Tests
  `test_supervisor_caches_pooled_clients_per_loop_and_timeout` and
  `test_engine_client_reuses_http_pool_within_a_loop` added. Health p50 dropped 655.4 ms →
  3.67 ms; small task median 2404.53 ms → 720.18 ms; live navigate 1709.83 ms → 436.38 ms.
- **faster-whisper auto runtime:** `_build_model` helper; transcribe-time CUDA failure with
  `device=auto` rebuilds and caches CPU `int8` and retries once; explicit `cuda` reports
  `stt_failed` honestly. Two regression tests added; real smoke now transcribes via
  `faster_whisper` with `fallback_used=false`.
- **Independent review findings:** see §11 for the complete finding/fix table.

## 10. Known limitations

- **BLOCKED:** live NVIDIA NIM evaluation remains BLOCKED (no `NVIDIA_API_KEY`); all task
  tests use the deterministic local NIM stub. `test_live_nim.py` is skipped honestly.
- **NOT TESTED:** real third-party CAPTCHA/Cloudflare pages (the local challenge fixture proves
  detection/pause/manual intervention/re-check/resume only; there is no solving, bypass or
  stealth-circumvention code); live X API (no `X_BEARER_TOKEN`); Reddit public JSON returns
  HTTP 403 from this network (reported `Source Unavailable`, no bypass); YouTube watch-page
  live rendering and live general-web browser research are not exercised by the opt-in live
  smoke in this environment (the no-browser path returns `Source Unavailable`; the real
  browser-rendered path is covered by local fixtures and real-Chromium integration tests);
  physical microphone/audio devices; real human Tenglish speech (synthetic Piper set only);
  whisper.cpp, AI4Bharat IndicF5 and larger Whisper models; `cargo audit` CLI (audited
  instead via OSV.dev querybatch).
- **Dependency advisory:** `orjson 3.13.0` (transitive via `langgraph-sdk`/`langsmith`) has 4
  unique advisories (8 pip-audit rows) with no fix version published. Meridian does not import
  `orjson` directly; no upstream fix is available yet, so it is documented rather than pinned
  around. Full voice closure including `torch` could not be audited by `pip-audit` because the
  resolver rejects the installed `torch` version metadata; the voice closure without `torch`
  (97 pins minus torch) reports the same orjson-only result. Dev environment `pytest` upgraded
  to 9.2.0 / `pytest-asyncio` 1.5.0 / pip 26.3.1 / setuptools 84.2.1 / filelock 4.7.0 (not repo
  changes) and the full suite passes.
- **Restart/resume test scope:** the crash test force-kills the real engine process; the
  restart/resume test performs a graceful in-process app lifespan restart (new app instance,
  new engine process, same data directory) rather than killing the backend OS process. An
  OS-level backend kill/restart is **not tested**.
- **Performance measurement:** single-host Windows measurements (16 logical CPUs) taken once
  with a debug engine build (`target/debug`) and local fixtures; the probe reports warm-up
  separately and enforces generous regression-smoke ceilings, not hardware-independent SLOs;
  numbers are indicative, not a benchmark across hardware. RSS includes Chromium's
  multi-process tree and does not return fully to baseline immediately after tasks (browser
  process teardown). Rust `probe_browser()` caches env-override resolution after first call by
  design (health probe); session launch still resolves the browser live.
- **Voice evaluation reconciliation:** `docs/VOICE_EVALUATION.md` / `voice_eval_results.json`
  were produced on CPU `int8` before the Phase 9 transcribe-time fallback and cast
  `device=auto` without recording resolved fields; CPU results stay representative but were
  not re-benchmarked in Phase 9 (expensive 90-utterance rerun). The measured faster-whisper
  Telugu warning (WER 156.38%) and Tenglish regression (110.34% WER) remain documented in that
  file and are unchanged by this hardening (TinyASR remains primary for Telugu).
- `.hermes/Prompt.md` is truncated at line 932 mid-§6 ("- DOC"), so any later requirements are
  unknown.

## 11. Security review findings

Independent read-only reviewer subagent review: **Changes requested — 1 Blocking, 6 Should-fix,
4 Nits**; all fixed and re-tested, followed by a read-only re-review.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Blocking | Shared pooled `EngineClient` called `aclose()` on any per-request `httpx.HTTPError` (incl. timeout) while the supervisor shares the client across concurrent tasks, tearing down other in-flight engine connections. | Removed `aclose()` from the per-request error path (`client.py`); httpx discards failed connections itself and next call gets a fresh socket. Added regression test `test_request_error_does_not_close_shared_pool_for_concurrent_requests` with two concurrent requests on a shared pool (one errors, the other completes). |
| 2 | Should-fix | Secret scan used `git ls-files` (tracked only), missing untracked new files; tests used `env_secrets={}` and did not cover CLI exit codes or tracked `.env` repos. | Switched to `git ls-files --cached --others --exclude-standard -z`; report key `listed_files`; templates allowlist (`.env.example`, `.env.template`, `.env.sample`, `.env.*.example`); tests cover untracked planted secret, CLI exit 1, tracked `.env`, env-secret repo scan. |
| 3 | Should-fix | Security test did not check outbound NIM prompt messages, captured logs, or non-JSON exports for the secret. | Extended `test_security_integration.py`: secret absent from `stub.calls` messages (present only in expected Bearer auth header), captured formatted/redacted application logs, and json/xlsx/csv/docx exports incl. decompressed archive XML. |
| 4 | Should-fix | Recovery test named "real process restart" only performs in-process `TestClient` lifespan restart. | Renamed to `test_lifespan_restart_leaves_task_paused_and_resume_completes_from_checkpoint`; docstring, comments and report §2.2/§10 state it is a graceful in-process lifespan restart, not an OS-level process kill. |
| 5 | Should-fix | Crash recovery test could false-pass on stub gate 504 timeout. | Test now asserts task error mentions engine unavailable/EngineUnavailable/ConnectError, excludes "gate timed out", checks `task.failed` payload error, one `sites` stub call and no `extract` call (blocked gate was released). |
| 6 | Should-fix | Playwright browser leak if `new_context`/`new_page`/`goto` raises; rejection test comment claimed no fetch without recording requests. | `_open_page` closes the browser on any setup/navigation failure; fixture server records GET paths; test asserts exactly one `/page-1` request across both tasks. |
| 7 | Should-fix | Perf probe docstring said "three runs after warm-up" but mixed cold run in stats; no latency/RSS pass-fail bounds. | Separate warm-up task (`warmup_ms`) then 3 measured runs; explicit `PERF_BOUNDS` + `bounds` pass/fail JSON, exit 1 on failure; docstring updated. |
| 8 | Nit | `probe_browser` `OnceLock` ignores env changes after first call; weak test. | Added cache/env-caveat doc comment; test asserts stable payload, boolean `found`, non-empty path when found / null when not, and version key. |
| 9 | Nit | Traversal assertion marker `"Meridian - "` was not a meaningful file marker. | Assert 404 or exact SPA shell (`<div id="root">` + `<title>Meridian</title>`) and absence of README/env markers for `..%2f`, `%2e%2e`, `.env.example`. |
| 10 | Nit | Scanner edge cases/tests; voice fallback tests use fake models only. | Added more patterns (GitLab/Google/npm), template edge cases, CLI/repo tests; voice test docstring notes fake models + real host fallback smoke, real GPU pass NOT TESTED. |

**Follow-up read-only re-review:** **Changes requested - no Blocking, 1 Should-fix
(documentation only), 4 Nits.** All code fixes were verified sound and complete. The
Should-fix (report/status/README/scanner wording stale or inaccurate) was resolved by updating
this report, `.hermes/*`, `README.md` and `scripts/secret_scan.py`; the 4 Nits were also
addressed: unused `monkeypatch` fixture parameter removed from `test_e2e_playwright.py`;
`test_secret_scan.py` now exercises the CLI as a real subprocess and drops the tautological
assertion; security log capture now attaches immediately after lifespan startup and before the
health check (Alembic migration config resets root handlers during lifespan, so task-phase logs
are covered; Alembic's own startup migration logs are not secret-bearing); the performance RSS
ceiling is documented as a generous single-run smoke bound, not a memory-leak test.
After these final edits the full gate was re-run (see §12).

## 12. Screenshots or logs

Final full gate log (`%LOCALAPPDATA%\Temp\opencode\phase9_gate5.log`) summary:

```text
Rust: cargo fmt --check                    PASS
Rust: cargo clippy                         PASS
Rust: cargo test                           PASS
Rust: cargo build (engine binary)          PASS
Frontend: vitest                           PASS
Frontend: typecheck + production build     PASS
Python: secret scan                        PASS
Python: pytest                             PASS
```

Exact counts: Rust `28 + 16 = 44 passed`; Python `347 passed, 3 skipped` (skips:
`test_live_nim.py` BLOCKED no `NVIDIA_API_KEY`; `test_live_research.py` 2 BLOCKED opt-in live
smoke); Frontend `Test Files 11 passed (11), Tests 60 passed (60)`, `tsc --noEmit && vite build`
succeeded (33 modules); secret scan `Secret scan clean: 217 listed text files scanned (217
listed entries), 0 findings.`

Focused Phase 9 suite (6 files): `18 passed` (`test_e2e_playwright.py`,
`test_recovery_integration.py`, `test_security_integration.py`, `test_secret_scan.py`,
`test_voice_stt_runtime.py`, `test_engine_process.py`).
Focused voice suite: `68 passed`. Challenge/action integration: `4 passed`. Live research
opt-in: `2 passed` (LIVE lines: github_repo ok http=200 evidence=2; github_search ok http=200
evidence=5; reddit_subreddit source_unavailable http=403; x_no_token source_unavailable;
youtube_no_browser/general_no_browser source_unavailable).

Performance results JSON (`%LOCALAPPDATA%\Temp\opencode\perf_results.json`):
`health_latency {cold_first_call_ms: 240.05, count: 40, mean_ms: 3.75, p50_ms: 3.67,
p95_ms: 4.28, max_ms: 4.97}`; `small_task_latency {warmup_ms: 992.99, runs_ms: [720.18, 700.52,
810.13], median_ms: 720.18}`; `large_page_task {latency_ms: 792.68, page_text_limit_setting:
8000, source_text_length: 8000, extract_prompt_chars: 8525, extract_prompt_contains_evidence:
true, extract_prompt_contains_tail_sentinel: false}`; `live_browser {format: png, decoded_bytes:
13424, width: 1440, height: 900, navigate_ms: 436.38, live_state_ms: 163.67}`; `rss_mb
{baseline: 142.4, after_small_tasks: 465.8, after_large_task: 806.8, delta_after_tasks: 664.4}`;
all six `bounds` entries `pass: true`.

Voice smoke JSON (`%LOCALAPPDATA%\Temp\opencode\voice_smoke_phase9.json`): two FLEURS EN
utterances transcribed locally by `faster_whisper` (6,417 ms cold / 1,588 ms warm; no
fallback); Moonshine TTS EN 16 kHz 84,000 PCM bytes latency 5,516 ms.

Cargo OSV audit: 124 crates scanned, 0 findings. npm audit: 0 vulnerabilities across 144
dependencies. pip-audit base/basedev/all_notorch: only `orjson 3.13.0` (PYSEC-2026-4403/4404/
4405/4406, no fix versions).

## 13. Acceptance criteria checklist (`docs/PHASE_PLAN.md`)

- [x] Functional, integration, security, recovery (restart/resume, engine crash), performance,
  voice, real-website and human-intervention (local challenge page) tests executed with
  recorded results.
- [x] Prompt-injection fixture tests pass; secret scan clean; dependency audit reviewed.
- [x] Defects found are fixed and retested.
- [x] Independent review done; report + status updated.

## 14. Final decision

**PASS.** All Phase 9 acceptance criteria are met: real-stack functional/integration/security/
recovery/performance/voice/real-website/human-intervention tests executed with recorded results;
prompt-injection fixture and secret-containment tests pass; secret scan clean (217 listed files,
0 findings); dependency audits reviewed with the single transitive `orjson 3.13.0` advisory (no
published fix) documented; every discovered defect and all independent-review findings fixed
and re-tested; independent review completed (initial 1 Blocking + 6 Should-fix + 4 Nits, all
fixed; follow-up no Blocking, documentation Should-fix + 4 Nits resolved); final full gate
**8/8 PASS, exit 0** (Python 347 passed / 3 skipped, Rust 44 passed, vitest 60 passed / 11
files, frontend build 33 modules, secret scan clean). Honest **BLOCKED** item: live NVIDIA NIM
(no `NVIDIA_API_KEY`); **NOT TESTED** items are recorded in §7/§10.

## 15. Exact next phase and prerequisites

**Phase 10 - Final Release.** Prerequisites: Phase 9 PASS; all Phase 9 checks committed/pushed
on `main`; full gate green. Phase 10 covers packaging and install/run instructions, environment
configuration guide (`.env.example`, prerequisites), user/architecture documentation, demo
scenarios, release checklist, clean-environment verification of documented steps, final report
and status consistency across all docs, then commit/push and clean-status verification.
