# HandOff

Notes, observations, and changes per session (formatted like `CHANGELOG.md`). Dates are UTC+5:30 local session dates.

## Commit Convention
- **Format:** `Area: verb + what` (under 50 characters)
- **Areas:** `Docs`, `Chore`, `Config`, `Deploy`, `Security`, `UI`, `Fix`, `Feat`
- **Examples:**
  - `Config: ignore local .hermes files`
  - `Docs: add hand off notes`
  - `Fix: handle empty model list`
  - `Feat: add task pause endpoint`

## [2027-01-02] - Phase 9 complete: End-to-End Testing & Hardening
### Added / Changed
- Real-stack tests: `test_e2e_playwright.py` (real uvicorn serving built SPA + real Rust engine +
  real Chromium + local fixture + NIM stub; full UI create/approve/complete/Results/Evidence/
  xlsx export download-validate-delete/second-task reject/nav smoke; browser cleanup on setup
  failure; fixture request count proves rejection never fetched), `test_recovery_integration.py`
  (real engine process force-kill mid-task → failed with engine-unavailable error, no fabricated
  result, backend up/new task; graceful app lifespan restart while extraction in flight → new
  app sees `paused`, resume completes with verified evidence and one page fetch),
  `test_security_integration.py` (real-browser prompt-injection fixture containment; secret
  absent from outbound NIM prompt messages, captured redacted logs, task/events/results/evidence
  and json/xlsx/csv/docx exports incl. decompressed XML; headers/CORS/traversal), plus
  `test_secret_scan.py` and `test_voice_stt_runtime.py`.
- `scripts/secret_scan.py` scans tracked + untracked non-ignored files, env templates allowed,
  exit 1 on findings; `scripts/performance_check.py` separates health cold call and task warm-up,
  has explicit `PERF_BOUNDS` (fail exit 1), measures 300 KB page text/prompt bounds, live browser
  navigate/screenshot, RSS. `scripts/test_all.ps1` runs frontend build before pytest and adds
  secret scan (8 steps). Dev extras add `playwright>=1.50`, `psutil>=5.9`.
- Fixes: Rust `probe_browser()` cached via `OnceLock` (health no longer spawns Chrome `--version`;
  env overrides first-call only, session launch resolves live); pooled `httpx.AsyncClient` per
  event loop in `EngineClient` + `EngineSupervisor` per-`(loop,timeout)` cache/close, with
  per-request `httpx.HTTPError` **not** closing the shared pool (concurrent-request regression
  test); faster-whisper `auto` transcribe-time CUDA→CPU `int8` cached fallback (one retry;
  explicit `cuda` fails honestly).
- Independent reviewer: 1 Blocking + 6 Should-fix + 4 Nits — all fixed with tests (pool teardown,
  untracked-file secret scan, secret leak assertions, honest lifespan restart naming, crash
  failure cause, browser cleanup/request assertion, perf warm-up/bounds, nits).
- Docs: `docs/PHASE_9_REPORT.md`, Phase 9 checkboxes in `docs/PHASE_PLAN.md`, `README.md`,
  `.hermes/{ARCHITECTURE,SECURITY,TEST_PLAN,DEVELOPMENT_STATUS,CHANGELOG,Handoff}.md`.
  `.env.example` unchanged (no new env vars).
### Verified
- Full gate `scripts/test_all.ps1`: 8/8 PASS exit 0 (Rust fmt/clippy/test 44/build, vitest 60
  (11 files), frontend build 33 modules, secret scan clean 217 listed files, pytest 347 passed /
  3 skipped). Focused Phase 9 suite 18 passed; voice suite 68; challenge integration 4; opt-in
  live research 2 passed (GitHub ok, Reddit 403/X no-token honest Source Unavailable).
- Performance probe exit 0 all bounds pass: health cold 240.05 ms then p50 3.67 / p95 4.28 ms;
  small task warm-up 992.99 ms, runs [720.18, 700.52, 810.13] median 720.18 ms; large 300 KB
  page 792.68 ms (`source_text_length=8000`, prompt 8,525 chars, tail sentinel absent); live
  navigate 436.38 ms, PNG 1440×900 13,424 bytes; RSS +664.4 MB.
- Voice real smoke (cached FLEURS EN + local models): faster_whisper EN 6,417 ms cold incl.
  CUDA→CPU fallback / 1,588 ms warm, `fallback_used=false`, confidence 0.844/0.916; Moonshine TTS
  EN 16 kHz 84,000 PCM bytes latency 5,516 ms.
- Dependency audits: npm 0 vulnerabilities; pip-audit only `orjson 3.13.0` (4 unique advisories,
  no fix, transitive via langgraph-sdk/langsmith); Rust OSV.dev 124 crates 0 findings (`cargo
  audit` CLI not installed).
- Honest limits: live NIM BLOCKED (no `NVIDIA_API_KEY`); real third-party CAPTCHA/Cloudflare,
  X live API, Reddit success, live YouTube/general-web rendering, physical mic/audio, real human
  Tenglish, whisper.cpp/IndicF5/larger Whisper, real CUDA GPU success pass, OS-level backend
  kill/restart NOT TESTED.

## [2027-01-02] - Voice STT benchmarks and TinyASR CLI probe
### Added / Changed
- Fixed stale post-`e3b7dd1` voice tests: `voice_fakes.run_ptt_transcript` default provider and
  English route assertions in `test_voice_commands.py`, `test_voice_tts.py`, `test_voice_ws.py`
  now expect `faster_whisper -> tinyasr`; `scripts/voice_eval.py` fingerprint now includes
  `voice_whisper_beam_size` and `voice_whisper_cpu_threads`, records decode/offline settings,
  renders an explicit before/after section + warnings, and documents the TinyASR CLI limitation.
- `docs/VOICE_EVALUATION.md` / `docs/voice_eval_results.json` regenerated by
  `python scripts/voice_eval.py --fresh --skip-tts` with `VOICE_TINYASR_OFFLINE=true`
  (90 real/synthetic utterances; TTS results reused from the Phase 7 evaluation).
### Measured (Phase 7 baseline at `bfea5c7` -> this run; fresh full STT eval)
- faster-whisper `en`: WER 10.20% -> 10.87%, CER 5.95% -> 6.44%, mean 2,537 -> 688 ms,
  median 2,432 -> 689 ms, P95 4,018 -> 734 ms, mean RTF 0.2954 -> 0.0809.
- faster-whisper `tenglish` (synthetic): WER 40.69% -> 110.34%, CER 35.43% -> 69.55%,
  mean 8,990 -> 694 ms, median 2,331 -> 648 ms, P95 55,628 -> 1,295 ms, RTF 2.6673 -> 0.2254.
  **Regression flag:** 2/30 synthetic Tenglish utterances produced degenerate repetition loops
  (per-utterance WER 4.83 and 18.5) under greedy `beam_size=1` / `temperature=0.0` /
  `without_timestamps=True`; the speedup is real but not free. Ablation on Tenglish showed
  `beam_size=1` + default temperature fallback + no timestamps gives WER 48.28% / CER 38.51%
  at mean 1,862 ms (P95 6,295 ms), `beam_size=5` + temp 0 + no timestamps gives WER 50.34% /
  CER 41.82% at mean 731 ms (P95 805 ms), and baseline `beam_size=5` + default temperature +
  timestamps gives WER 48.28% / CER 40.4% at mean 1,938 ms. Production decode settings were
  not changed in this benchmark commit; re-tune before trusting greedy temp-0 for Tenglish.
- faster-whisper `te`: WER 108.96% -> 156.38%, CER 104.74% -> 116.36%, mean 29,243 -> 979 ms
  (still unreliable for Telugu).
- CPU threads paired fresh comparison (0 vs 8): accuracy identical; mean latency en
  752 -> 573 ms, te 1,063 -> 855 ms, tenglish 733 -> 569 ms; median/P95/RTF improved ~20-30%.
- TinyASR with `VOICE_TINYASR_OFFLINE=true` (code unchanged): `en` WER 12.88% -> 12.88%,
  CER 6.08% -> 6.08%, mean 10,863 -> 5,161 ms, median 9,768 -> 4,892 ms, P95 15,229 -> 7,457 ms,
  RTF 1.1742 -> 0.5515; `te` WER 18.57% -> 18.74%, CER 4.72% -> 5.02%, mean 17,266 -> 14,230 ms,
  median 16,104 -> 13,522 ms, P95 27,468 -> 21,649 ms, RTF 1.3578 -> 1.1341. Latency movement is
  run-to-run/environment variation (CLI code and `offline` cache path unchanged; EN transcripts
  identical). Moonshine `en` WER 25.75% unchanged, mean 1,254 -> 456 ms.
### TinyASR CLI probe and decision
- Probed `tinyasr stream --model ta-te-kn-ml --language te --offline --vad <silero_vad.onnx.gz>`
  with two Telugu FLEURS utterances through one open stdin. Result: `commit` **does** occur on
  trailing silence WITHOUT EOF (utterance 1 11.02 s + 1.5 s silence -> 21-word commit at
  +13.00 s; `open`/`tail` reset to `[]`); utterance 2 (26.00 s) committed only its own text
  (no text bleed observed) in 3 commits (12 + 26 + 6 words) and then reset `open`/`tail`.
  Extra 2 s silence produced 0 events; stdin EOF produced 0 events and exit 0.
- Still **did not** implement a warm persistent provider: the CLI has no reset/utterance-end
  protocol (one native stream/process keeps internal state; word timestamps stay cumulative,
  utterance 2 started at ~12.96 s), one utterance can emit multiple commits, the empty-partial
  / quiet period is undocumented, and `finish()` only runs at EOF with a hard 5-minute audio cap.
  A warm provider would have to guess completion and could merge/truncate text; kept the safe
  per-call subprocess. Exact limitation documented in `docs/VOICE_EVALUATION.md` §5.
### Verified
- Full gate `scripts/test_all.ps1`: 7/7 PASS, exit 0 (Rust fmt/clippy/test/build, Python pytest,
  frontend vitest 60/60, typecheck + production build). Voice-focused tests 50 passed;
  `test_voice_eval_script.py` 6 passed after fingerprint test update.
- Honest limitations: Tenglish synthetic corpus (not human speech); TinyASR `te` transcript
  variance; live NIM still BLOCKED (no `NVIDIA_API_KEY`).

## [2027-01-02] - Phase 8 complete: Desktop Automation & Exports
### Added / Changed
- New `backend/meridian/desktop/` package (`errors`, `schemas`, `provider`, `repository`,
  `service`) + `api/routes_desktop.py`: separate Windows UI Automation (pywinauto `uia`) desktop
  automation kept apart from browser actions/tasks (`desktop_actions` table via migration
  `0005_phase8_desktop_exports.py`); read-only window/control inspection (no control values),
  dry-run previews, strict schemas for `focus_window`/`invoke`/`set_text`/`close_window`,
  persisted `pending_approval` gate with conditional single-use approve/reject, binding +
  fingerprint re-verification at execution (fail closed `window_changed`/`target_changed`),
  typed-text masking (`***` + preserved `text_chars`) and DB scrubbing on settlement/recovery,
  startup recovery for `executing`/`approved`, audit actions, limits/config
  (`DESKTOP_ENABLED`, `DESKTOP_MAX_WINDOWS`, `DESKTOP_MAX_ELEMENTS`). Technology evaluation in
  capabilities/UI: UIA + pywinauto selected; uiautomation evaluated; pyautogui/AutoHotkey/AutoIt
  rejected; WinAppDriver not adopted.
- New `backend/meridian/reports/` package (`errors`, `builders`, `service`) +
  `api/routes_exports.py`: real xlsx/csv/json/docx exports from whitelisted task-result fields +
  pages passed through `redact_mapping`; formula safety, unique headers, XML safety, atomic
  server-named files under `EXPORT_DIR` (default `data/exports`), traversal-safe download/delete,
  sync threadpool routes, file-first delete, task-delete file cleanup, audit logs. Readable
  document format decision resolved to `.docx` via python-docx.
- Frontend: `DesktopPage.tsx` (+ test) with capabilities/technology evaluation, window list and
  control tree inspection, target selection with duplicate-match index, dry-run preview, request
  + approve/reject UI, masked text count, stale-response guards, honest unavailable states;
  `ResultsPage.tsx` server-side export create/list/download/delete controls with per-task stale
  guards; Desktop nav/icon/footer Phase 8; CSS; App test 10 sections.
- Tests: `test_exports_api.py` (reopen all 4 formats, decompressed XML secret scans, formula
  safety, task-delete cleanup, audit/traversal/empty task), `test_desktop_api.py` (fake
  provider), real `test_desktop_windows_integration.py` (native Win32 fixture inspect/set_text/
  invoke/close + renamed/closed fail-closed; passed on this Windows desktop).
- Independent reviewer: 1 Blocking (approved-row raw text/recovery gap) + 8 Should-fix + 9 Nits
  — all fixed and re-verified; follow-up re-review found 2 UI Should-fix regressions (dry-run
  busy wedge, effective-selector duplicate index) which were fixed with tests (conditional approval UPDATE, recovery `executing`/`approved`,
  CSV header sanitization, unique headers, decompressed secret tests, idempotent mask count,
  file-first delete + task cleanup, threadpool export routes, duplicate target index, stale UI
  guards, null size display, fingerprint `is_password`/window `control_type`, fail-closed
  missing-window 409, `_is_password` fail-closed, docs/config updates).
- Docs: `docs/PHASE_8_REPORT.md`, `docs/PHASE_PLAN.md` Phase 8 checked, `README.md`,
  `.env.example` (`DESKTOP_*`, `EXPORT_DIR`), `.hermes/{ARCHITECTURE,SECURITY,TEST_PLAN,
  DEVELOPMENT_STATUS,CHANGELOG,Handoff}.md`.
### Verified
- Focused backend Phase 8 tests 23 passed (incl. real Windows UIA integration); full gate 7/7
  PASS exit 0: pytest 333 passed / 3 skipped (same pre-existing live NIM + live research skips),
  Rust 43 passed, vitest 60 passed (11 files) + typecheck/build (33 modules).
- Real desktop probe: Windows 10.0.26300, pywinauto UIA available, native fixture inspect/dry-run/
  approve set_text+invoke/close verified; renamed/closed windows failed closed 409 and scrubbed.
- Honest NOT TESTED: custom-drawn apps with sparse UIA trees, multi-process approval race
  harness, non-Windows providers, PDF export (not implemented). Live NIM still BLOCKED.

## [2027-01-02] - Set faster-whisper primary for English STT
### Changed
- Swapped English STT default route from `tinyasr → faster_whisper` to `faster_whisper → tinyasr` (`config.py`, `.env.example`, `backend/tests/test_voice_ws.py`) based on `docs/VOICE_EVALUATION.md` (`faster-whisper base` 10.20% WER / 2.5s vs TinyASR 12.88% WER / 10.9s).
- Kept **Telugu** on `tinyasr → faster_whisper` (`TinyASR` 18.57% WER / 4.72% CER) and **Tenglish** on `faster_whisper`.
- Applied `faster-whisper` CPU latency optimizations in `backend/meridian/voice/stt.py` (`beam_size=1` via `VOICE_WHISPER_BEAM_SIZE`, `temperature=0.0`, `without_timestamps=True`, configurable `VOICE_WHISPER_CPU_THREADS`).
- Added auto CUDA/CPU switching for `faster-whisper` (`VOICE_WHISPER_DEVICE=auto`, `VOICE_WHISPER_COMPUTE_TYPE=auto`): detects CUDA via `ctranslate2.get_cuda_device_count()` / `torch.cuda.is_available()`, selects `cuda/float16` or `cpu/int8`, and falls back to `cpu/int8` automatically if CUDA initialization fails in `auto` mode.
- Did **not** convert `TinyAsrProvider` to a persistent warm daemon yet because `tinyasr` is not installed on this machine to verify multi-utterance flushing without EOF (documented as next optimization once tested with the live CLI).


## [2027-01-02] - Phase 7 complete: Voice
### Added / Changed
- New `backend/meridian/voice/` package (`text`, `audio`, `vad`, `stt`, `tts`, `service`,
  `commands`, `session`, `schemas`) and `api/routes_voice.py`: Silero VAD segmenter, Telegram
  TinyASR (EN/TE primary), faster-whisper (Tenglish/fallback), Moonshine EN-only STT,
  Moonshine TTS English + Piper en/te with Tenglish language-aware segmentation, WS session
  (PTT + live), deterministic voice commands through the same `TaskRunner`/approvals, no raw
  audio storage, remote processing disclosure, `VOICE_*` settings + extras.
- Frontend Voice Assistant page + `src/voice/audio.ts` + `/voice-worklet.js` with real
  status/providers/licences, AudioWorklet capture/fallback, in-memory playback, listening
  status/live transcript/timeline, interrupt/cancel aborting in-flight synthesis.
- Evaluation: `scripts/voice_setup.ps1` (pinned downloads), `scripts/voice_eval.py`
  (resumable fingerprinted cache, path sanitisation, `--fresh`/`--skip-stt`/`--skip-tts`),
  `docs/VOICE_EVALUATION.md` + `docs/voice_eval_results.json` - 30 FLEURS EN + 30 FLEURS TE
  human utterances + 30 SYNTHETIC Piper-rendered Tenglish clearly labelled; unsupported
  languages probed and documented; licence register + NOT TESTED list.
- Independent reviewer subagent completed: **changes requested** (1 Blocking docs/report
  accuracy/counts, 3 Should-fix, 4 Nits). All resolved before commit: accurate command-intent
  docs; explicit-id/selected-context requirement (no sole-task/pending-approval auto-select),
  starting `task_id` validation and stale-context reconciliation; cancellable async Moonshine
  TTS subprocess (terminate/kill/reap) + single in-flight `speak` per session + real subprocess
  cancellation test; frontend `AbortSignal` + generation-token guard against stale REST TTS
  playback; generic client errors with CLI/provider stderr server-logged only; graceful
  Stop vs discard Cancel vs abort Interrupt semantics documented/aligned; legacy eval-cache
  migration removed and local model content-hash fingerprints; `--skip-stt`/`--skip-tts` log
  call fixed; final report/docs/status/checkboxes updated.
### Verification
- Full gate `scripts/test_all.ps1` -> exit 0, 7/7 PASS: Rust fmt/clippy clean + cargo test
  **43 passed** + build; pytest **310 passed, 3 skipped** (live NIM BLOCKED; opt-in live
  research BLOCKED x2); vitest **10 files / 51 passed** (17 voice tests); frontend typecheck +
  production build.
- Focused voice suite: **65 passed** (`test_voice_text` 15, `test_voice_vad` 14 incl. real
  Silero VAD, `test_voice_tts` 13 incl. real subprocess cancel, `test_voice_commands` 5,
  `test_voice_ws` 12, `test_voice_eval_script` 6).
- Real evaluation (90 utterances): TinyASR EN WER 12.88% / TE 18.57% (mean 10.9 s / 17.3 s,
  per-call CLI startup); faster-whisper base EN 10.20% / TE **108.96%** (mixed-script
  gibberish, long stalls - documented warning) / Tenglish (synthetic) 40.69%; Moonshine EN
  25.75% (fastest 1.25 s), TE/Tenglish `unsupported_language`. TTS fresh warm metrics:
  Moonshine 2,158 ms (RTF 0.611), Piper en 108 ms, Piper te 94 ms; routes en 2,134 ms, te
  96 ms, Tenglish segmented 2,413 ms; all non-silent.
- Docs: `docs/PHASE_7_REPORT.md`, `docs/VOICE_EVALUATION.md`, `docs/voice_eval_results.json`,
  `docs/PHASE_PLAN.md` Phase 7 checkboxes; `README.md`, `.env.example`,
  `.hermes/ARCHITECTURE.md` §18, `SECURITY.md` §9, `TEST_PLAN.md` §11,
  `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`.

### Integration
- Rebased Phase 7 onto co-dev `origin/main` commits `5a64b39` (`Feat: add NIM decision
  endpoint & audit fixes`) and `0b3031c` (`Config: add NIM fallback models`); resolved
  `.env.example` and `Handoff.md` conflicts preserving both sides. Fixed the upstream
  `test_research_adapters.py` Reddit URL expectation to match the hardened adapter
  (`/r/Python/comments/abc123.json` without slug); full gate re-run after rebase 7/7 PASS.

### Blocked / not tested
- No physical microphone/audio device: browser capture/playback and WS session verified with
  mocked WebSocket/AudioContext + deterministic PCM; real mic/Chromium audio NOT TESTED.
- Tenglish evaluation set is synthetic Piper TTS audio (not human speech); no real Tenglish
  corpus bundled.
- Moonshine Voice has no Telugu support in this evaluation (`unsupported_language` after real
  probes); faster-whisper `base` Telugu unusable (WER 108.96%); larger Whisper models not
  benchmarked (small probe stalled on Telugu >9 min and was not adopted).
- Optional whisper.cpp and AI4Bharat IndicF5 NOT TESTED; subjective MOS not measured.
- In-process faster-whisper/Moonshine STT and Piper synthesis cannot be interrupted mid-call
  (cancellation discards result after worker returns; TinyASR/Moonshine TTS subprocesses are
  killed/reaped). TinyASR CLI per-call startup makes EN/TE latency ~11-17 s mean.
- Live NVIDIA NIM still BLOCKED (no `NVIDIA_API_KEY`); `.hermes/Prompt.md` still truncated at
  line 932.

### Next
- Phase 8 - Desktop Automation & Exports.

## [2027-01-01] — Live NVIDIA NIM benchmark & default model update
### Results (safe 20 RPM / `min_interval=3.0s`, 33 models available, 10 general LLMs tested)
- **`nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`**: `OK`, **1551 ms**, valid JSON, 99 tokens (fastest)
- **`nvidia/nemotron-3-ultra-550b-a55b`**: `OK`, **1640 ms**, valid JSON, 106 tokens (flagship — **selected as default**)
- **`z-ai/glm-5.3-flash`**: `OK`, **1716 ms**, valid JSON, 110 tokens (cross-family fallback)
- `nvidia/nemotron-3.5-super-vl-120b-a12b`: `OK`, 1657 ms, invalid/empty JSON content
- `nvidia/nemotron-3.5-lightning-30b-a3b` (previous default): `OK`, 2744 ms, invalid/empty JSON content
- `qwen/qwen4-35b-a3b`, `google/gemma-3-12b-it`: `HTTP 404`
- `nvidia/nemotron-3.5-bolt-e4b`, `minimaxai/minimax-m3.1-flash`, `moonshotai/kimi-k3.1-pro`: `TIMEOUT` (>30 s)
- **`nvidia/nemotron-3.5-decision-8b`** @ `POST /v1/systemone`: `HTTP 200`, **579 ms**, structured decision JSON (**selected as `NVIDIA_DECISION_MODEL`**)
- **`perplexity-ai/pplx-decider-v1.3`** @ `POST /v1/decisions`: `TIMEOUT` (>30 s)
### Changed
- Added `NVIDIA_DECISION_MODEL=nvidia/nemotron-3.5-decision-8b` and `NVIDIA_DECISION_ENDPOINT=/systemone` (`config.py`, `.env.example`, `/api/settings`).
- Added `NimClient.decide(task_id, purpose, state, questions)` in `backend/meridian/ai/nim_client.py` targeting the dedicated non-chat endpoint with shared rate limiting, retry/backoff, and metadata logging (never sent to `/v1/chat/completions`).
- Updated default `NVIDIA_MODEL` from `nvidia/nemotron-3.5-lightning-30b-a3b` to `nvidia/nemotron-3-ultra-550b-a55b` in `backend/meridian/core/config.py`, `.env.example`, and test assertions (`test_health.py`, `test_nim_client.py`, `test_settings_api.py`, `test_tasks_api.py`, `frontend/src/test/fixtures.ts`).
- Kept `NVIDIA_MODEL_FALLBACKS` empty by default (explicit-only fallback policy) and documented `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning,z-ai/glm-5.3-flash` as the recommended fallbacks in `.env.example`.

## [2027-01-01] — Pre-Phase 7 hardening: Settings UI, verification fixes & Phase 5 audit
### Added / Changed
- **Verification engine (`backend/meridian/verification/engine.py`):**
  - Improved `normalize_entity()` to collapse punctuation separators (`-`, `_`, `/`, `.`, `,`, `:`, `;`, brackets, `&`) and strip common trailing corporate suffixes (`inc`, `ltd`, `llc`, `corp`, `co`, `pvt`, `plc`, etc.) when a base name remains; grouped cross-source conflict checks by normalized entity key while keeping the display label.
  - Enforced `validate_public_url()` on `url`-typed extracted values when `allow_private_urls` is `False` (syntax-only in fixture mode).
- **Verification & adapter settings API + UI:**
  - `backend/meridian/api/routes_settings.py`: added `GET /api/settings` `verification` block (`max_age_days`, `min_confidence`), `PATCH /api/settings/verification` (DB-persisted + audit-logged as `settings.verification.update`), and `effective_verification_settings()` helper.
  - `backend/meridian/agents/graph.py`: wired `effective_verification_settings()` into the `verification` node so UI-saved thresholds apply at runtime.
  - `frontend/src/api/client.ts`, `frontend/src/test/fixtures.ts`, `frontend/src/pages/SettingsPage.tsx`: added editable **Verification Thresholds** card and read-only **Research Adapters** status card (no secrets).
- **Independent Phase 5 security audit fixes (0 Blocking, 6 Should-fix — all fixed):**
  - `backend/meridian/research/base.py`: added `_validate_redirect_hop` `httpx` response event hook (SSRF protection on 3xx redirects), added `redact()` inside `safe_error_text()` / `http_error()` / `get_json()`, and shared `map_browser_error()`.
  - `backend/meridian/core/redaction.py`: added raw GitHub token patterns (`gh[pousr]_`, `github_pat_`).
  - `backend/meridian/research/reddit.py`: enforced `http`/`https` scheme in `supports()`, and built `_post()` URL strictly from `quote(sub)` + `quote(post_id)` (prevents path traversal).
  - `backend/meridian/research/youtube.py` & `general.py`: shared `map_browser_error()` so engine `invalid_url`/`challenge` errors map consistently to `SourceUnavailableError`.
  - `backend/meridian/research/github.py` & `x_adapter.py`: enforced `http`/`https` scheme in `supports()`; rejected `.`/`..` in GitHub `owner`/`repo`.
  - `backend/meridian/research/registry.py`: fixed empty adapter list (`adapters is not None`) and guarded malformed URLs shorter than 8 chars before constructing `ResearchResult`.
### Verification
- `python -m py_compile` passed (`PY_COMPILE_OK`) on all 11 modified Python files.
- **Not run on this machine (environment missing deps):** `pytest` (not installed in global Python 3.13) and `vitest`/`vite build` (`frontend/node_modules` not installed). Live NVIDIA NIM benchmark awaiting user's `NVIDIA_API_KEY`.

## [2027-01-01] — Phase 6 complete: Extraction and Verification
### Added / Changed
- New `backend/meridian/extraction/`: `TaskSchemaOut`/`FieldSpec` validation (1–12 snake_case
  fields, strict types, reserved metadata + Pydantic-reserved names rejected), dynamic Pydantic
  record model + JSON Schema, extraction prompt/output models and `build_records_and_claims`
  with full claim provenance; missing required fields keep present values for missing-field
  checks.
- New `backend/meridian/verification/engine.py`: deterministic `verify_extraction()` (no LLM)
  covering URL policy, availability, schema membership, verbatim quote containment (12–2000
  normalised chars), value quality (calendar-valid ISO dates), freshness (future timestamps
  rejected), downgrade-only confidence, duplicates, cross-source corroboration/conflicts, missing
  fields, extraction quality, with exact six states and labels; LLM assertion/confidence never
  yields Verified.
- Graph: schema generation once per task (`purpose="schema"`, untrusted envelope), per-page
  extraction validated against generated schema, honest `schema.failed`/`extraction.failed`
  events, verification node, report from verified/attributed data only; `output_schema_json`
  persisted and reset on retry; unique verified counts consistent.
- APIs `GET /api/tasks/{id}/results` + `/evidence`; config `VERIFICATION_MAX_AGE_DAYS=30`,
  `VERIFICATION_MIN_CONFIDENCE=0.5`.
- Frontend Results + Evidence Viewer pages, shared `VerificationBits`, App routing, tests and
  fixtures; all visible controls work.
- Independent reviewer subagent completed: 0 Blocking, 6 Should-fix, 5 Nits. All Should-fix
  implemented with tests; nits (unique verified counts, future timestamps, calendar dates,
  report/result consistency) handled; remaining note documented (url-typed extracted values
  validated for syntax, not public-host policy, since they are data).
### Verification
- Full gate `scripts/test_all.ps1` → exit 0, 7/7 PASS: Rust fmt/clippy clean + cargo test
  **43 passed** + build; pytest **245 passed, 3 skipped** (live NIM BLOCKED; opt-in live research
  BLOCKED ×2); vitest **8 files / 34 passed**; frontend typecheck + production build.
- Focused Phase 6 tests: `test_verification_engine.py` 19 passed, `test_extraction_verification.py`
  6 passed, prompts/schemas 17 passed; full gate re-run after review fixes passed (exact counts in `docs/PHASE_6_REPORT.md`).
- Docs: `docs/PHASE_6_REPORT.md`, `docs/PHASE_PLAN.md`, `README.md`, `.env.example`,
  `.hermes/ARCHITECTURE.md` §17, `SECURITY.md`, `TEST_PLAN.md` §10, `DEVELOPMENT_STATUS.md`,
  `CHANGELOG.md`.

## [2026-12-31] — Phase 5 complete: Multi-Website Research
### Added / Changed
- New `backend/meridian/research/` package: normalized `ResearchResult`/`Evidence` model, bounded
  HTTP helpers/client (configurable timeout, UA), adapters for general web (browser-rendered real
  Chromium with final-URL policy re-check, challenge/empty → Source Unavailable), GitHub (public
  REST `/repos` + raw README + `/search/repositories`, exact root URLs only, optional
  `GITHUB_TOKEN`), YouTube (public oEmbed + rendered watch page, no unofficial transcript
  scraping), Reddit (public `.json` post/listing/search, descriptive UA, 403/429/non-JSON → Source
  Unavailable), X (documented API v2 `GET /2/tweets/{id}`, optional `X_BEARER_TOKEN`, no-token and
  non-post → Source Unavailable with zero network calls), and registry routing/describe/honest
  error conversion.
- Workflow: new `research` node before `observation` (13 nodes); shared result persistence emits
  `page.fetching`/`page.fetched`/`page.failed`/`research.result`/`source.unavailable`; visited
  pages gain `source_adapter`/`source`/`snippet`; full normalized results + evidence stored in
  `tasks.result_json["research_results"]`; report lists adapter provenance and unavailable/blocked
  counts; all-failed still fails honestly at `observation`; recovery returns to `research`.
- Migration `0004_phase5_research`; `GITHUB_TOKEN`, `X_BEARER_TOKEN` (SecretStr), and
  `RESEARCH_HTTP_TIMEOUT_SECONDS` settings; `/api/settings` research adapter metadata (booleans
  only, no secrets); injectable `research_transport` for deterministic API tests.
- Tests: `test_research_adapters.py` (34), `test_research_workflow.py` (6),
  `test_research_integration.py` (real engine + Chromium: JS-rendered evidence verified, fixture
  challenge → Source Unavailable), opt-in `test_live_research.py`; split Phase 4 low-RAM lifecycle
  integration test into deterministic LRU + idle-reaper tests. Updated `test_graph_workflow.py`
  expected node order.
- Docs: `docs/PHASE_5_REPORT.md`; `docs/PHASE_PLAN.md` Phase 5 checkboxes; `README.md`;
  `.env.example`; `.hermes/ARCHITECTURE.md` §16, `SECURITY.md`, `TEST_PLAN.md` §9,
  `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`.

### Verification
- Full gate `scripts/test_all.ps1` → exit 0, 7/7 PASS: Rust fmt/clippy clean + cargo test
  **43 passed** (27 + 16) + build; pytest **218 passed, 3 skipped** (live NIM BLOCKED; opt-in live
  research skipped ×2); vitest **6 files / 26 passed**; frontend typecheck + production build.
- Focused research suites: 41 passed (34 adapter + 6 workflow + 1 real-Chromium integration).
- Opt-in live smoke (`MERIDIAN_RUN_LIVE_RESEARCH=1`): 2 passed — GitHub repo/search ok (HTTP 200,
  evidence), Reddit `.json` HTTP 403 → Source Unavailable, X no-token → Source Unavailable,
  general web real Chromium `example.com` ok (917 chars).
- QA/security review pass by implementer (independent subagent UNAVAILABLE due to provider free
  usage limit): 2 Medium + 3 Low findings fixed and re-tested (redirect final-URL policy block,
  GitHub subpage routing fallback, empty general page honesty/http_status, dead code, duplicate
  final URL dedupe).

### Blocked / not tested
- Independent reviewer subagent **UNAVAILABLE** (provider `Free usage limit reached`).
- Live NVIDIA NIM still **BLOCKED** (no `NVIDIA_API_KEY`).
- Live Reddit success **BLOCKED** from this network (HTTP 403); X live API **NOT TESTED** (no
  `X_BEARER_TOKEN`); real YouTube watch-page rendering **NOT TESTED** live (fixtures + real
  Chromium paths tested); `.hermes/Prompt.md` still truncated at line 932.

### Next
- Phase 6 — Extraction and Verification.

## [2026-12-30] — Phase 4 complete: Browser Interaction + low-RAM browser optimizations
### Added / Changed
- Rust engine actions (`BrowserAction` 9 variants, validation, CDP/JS helpers, typed errors,
  `POST /v1/sessions/{id}/pages/{page_id}/actions`, `"actions"` capability, events); selector-less
  pagination restricted to `rel=next`.
- Low-RAM browser optimizations (design ideas from MIT-licensed `context-dot-dev/blood-browser`;
  Chromium CDP remains the runtime): dependency-free Rust HTML→Markdown/structured extractor
  (`extract.rs`, engine extract route, capability `"extract"`, Python service/API route
  `POST /api/tasks/{id}/browser/extract`, DOM-truncation propagation, safe link scheme allow-list
  + Markdown escaping, raw title/table-cell handling); optional non-essential asset blocking in
  read-only mode (`block_non_essential_assets`/`NavigateRequest.read_only`, images/fonts/media
  URL patterns only, documented pattern limitations); bounded session/page lifecycle
  (`EngineLimits` 4/4/900 s/300 s/30 s, env overrides, serialized creation, pre-launch LRU
  session eviction, LRU page eviction after create, idle reaper sparing visible/busy sessions,
  backend one-shot recovery incl. `new_page` session expiry and challenge re-check expiry).
- Python `actions/` schema + policy gate (strict Pydantic, allow-lists, `allowed_hosts`, risk
  classes, read-only DOM target inspection with fail-closed escalation); `browser/challenge.py`
  detection only; `browser/interaction.py` task-scoped headless/headful sessions, approvals
  bound to action/session/page/URL, challenge pinning/recheck/unavailable, live view, cancel
  cleanup; migration `0003_phase4_interaction`; `routes_browser.py`; runner integration.
- Frontend New Task, Live Browser, Task History pages backed by real API; typed client; shared
  task selection; stale-response guards; TaskPicker disabled while busy.
- `docs/PHASE_4_REPORT.md`, `docs/PHASE_PLAN.md` Phase 4 checkboxes, `README.md`; `.hermes/`
  `ARCHITECTURE.md` §14–§15, `SECURITY.md`, `TEST_PLAN.md` §8, `DEVELOPMENT_STATUS.md`,
  `CHANGELOG.md`.

### Verification
- Full gate `scripts/test_all.ps1` → exit 0, 7/7 PASS: Rust fmt/clippy/test (43: 27 + 16)/build,
  pytest **176 passed, 1 skipped** (`test_live_nim.py`: BLOCKED, no `NVIDIA_API_KEY`),
  vitest **6 files, 26 passed**, frontend build.
- Real engine + real Chromium integration tests passed (3 interaction tests + 6 engine
  integration tests incl. extraction, read-only asset blocking, lifecycle bounds).
- Independent reviewer subagents: Phase 4 implementation review (1 High, 3 Medium, 3 Low — all
  fixed and re-verified) and low-RAM additions review (6 Medium, 8 Low — all fixed and
  re-verified before commit; summarised in `docs/PHASE_4_REPORT.md` §8/§9/§11).

### Blocked / not tested
- Live NVIDIA NIM still **BLOCKED** (no `NVIDIA_API_KEY`); real third-party CAPTCHA/Cloudflare
  pages **NOT TESTED** (local fixture only; no solving/bypass code); `.hermes/Prompt.md` still
  truncated at line 932.

### Next
- Phase 5 — Multi-Website Research.

## [2026-12-30] — Blueprint v4.0 review, `blood-browser` & `TinyASR` research, co-dev `.hermes` tracking
### Changed
- Removed `.hermes/*` and `!.hermes/README.md` from `.gitignore` temporarily so collaborators can access and update `.hermes/` directly during co-development (plan: re-add to `.gitignore` before final presentation).
- Updated `docs/PHASE_PLAN.md`:
  - **Phase 4:** added low-RAM browser optimization goal inspired by MIT-licensed `context-dot-dev/blood-browser` (lean HTML-to-Markdown extraction, optional asset blocking in read-only mode, bounded session/page cleanup — keeping Chromium CDP as the primary runtime).
  - **Phase 7:** set **Telegram TinyASR** (`dkaraush/tinyasr` + `TelegramMessenger/TinyASR`) as the primary English/Telugu STT candidate to benchmark alongside Moonshine Voice and `faster-whisper` (Tenglish/code-switching fallback) on the 90-utterance EN/TE/Tenglish test set.
### Decisions & Research Notes
- **Main document:** MERIDIAN Complete Project Architecture & Development Blueprint **v4.0** (30 Dec 2026). Project continues from existing Phases 0–3 (do not restart); **Phase 4** is next. MCP remains explicitly excluded.
- **`context-dot-dev/blood-browser`:** MIT-licensed ~26 MB headless browser in Blood language. Good design ideas for low-RAM extraction/Markdown conversion, but **not suitable as a Chromium replacement on Windows 11** (`serve --cdp`/worker pools require WSL/Docker, pre-alpha unaudited TLS, slower JS interpreter, no visible window for CAPTCHA/human handoff).
- **Telegram `TinyASR`:** Apache 2.0, Rust + C API, quantized INT4 Zipformer/Zapformer (~30–38 MB/language pack), 75 languages, bundled Silero VAD + dual-pass streaming (`partial`/`commit`/end-of-turn JSON events). Strong reported FLEURS WER (~7.7–9% EN, ~21.2% TE). Caveat: single language per session (`tinylid` handles detection beforehand), so intra-sentence **Tenglish** code-switching still needs real benchmarking against `faster-whisper`.

## [2026-12-30] — NVIDIA NIM rate limiter & model benchmark script
### Added
- `backend/meridian/ai/rate_limiter.py`: async sliding-window `AsyncRateLimiter` (default **30 RPM** to stay below the 32–40 RPM free-tier limit; `0` disables).
- `scripts/benchmark_nim_models.py`: safe, rate-limit-respecting benchmark script (`--list`, `--models`, `--min-interval` default `2.5s` = 24 RPM) to discover live models and measure latency + strict JSON compliance without logging the API key.
- `backend/tests/test_rate_limiter.py`: deterministic unit tests for `AsyncRateLimiter` and `NimClient` integration.
### Changed
- `backend/meridian/core/config.py`: added `nvidia_requests_per_minute: int = Field(default=30, ge=0, le=600)`.
- `backend/meridian/ai/nim_client.py`: wired `AsyncRateLimiter` into `NimClient.complete()` so every HTTP attempt (including retries and JSON repair calls) acquires a slot first.
- `.env.example`: documented `NVIDIA_REQUESTS_PER_MINUTE=30`.
### Observations / Blocked
- Live NVIDIA model latency test is **BLOCKED**: no `.env` file and `NVIDIA_API_KEY` is not set in this environment.
- `pytest` is not installed in the active Python 3.13 environment on this machine; all modified/added Python files passed `python -m py_compile`.
- `NVIDIA_MODEL` remains at its existing default until live benchmarking with your API key picks the fastest, most reliable general-purpose LLM.

## [2026-12-30] — Repository setup & `.hermes` gitignore configuration
### Changed
- Added `.hermes/*` with exception `!.hermes/README.md` to `.gitignore`.
- Untracked `.hermes/Prompt.md` from git index (`git rm --cached`) while keeping the local copy on disk.
- Moved `ARCHITECTURE.md`, `CHANGELOG.md`, `DEVELOPMENT_STATUS.md`, `REQUIREMENTS.md`, `SECURITY.md`, and `TEST_PLAN.md` from repo root into `.hermes/` and untracked them from git (`git rm --cached`), keeping only `README.md` (plus `.gitignore` and `.env.example`) at the repo root.
- Rewrote `README.md` cleanly in UTF-8 (removed 12 stray null bytes that caused git to treat it as binary), updated it to reflect Phase 3 architecture, quick start, tests, layout, `docs/` links, and the commit convention.
### Added
- Created `.hermes/Hand off.md` to log ongoing observations and changes.
- Recorded the commit message convention (`Area: verb + what`, under 50 chars).
### Observations
- `.hermes/Prompt.md` was already tracked in git, so adding `.hermes/*` to `.gitignore` alone would not have ignored future changes to it without untracking it from the index.
- `.hermes/` does not currently contain a `README.md`; the `!.hermes/README.md` rule is in place so it will be tracked once added.
- Several existing docs (`ARCHITECTURE.md`, `CHANGELOG.md`, `DEVELOPMENT_STATUS.md`, `REQUIREMENTS.md`, `README.md`, `docs/PHASE_0_REPORT.md`, `docs/PHASE_1_REPORT.md`) still reference `.hermes/Prompt.md`.
- `.hermes/Hand off.md` is currently ignored by `.gitignore` because only `README.md` is excepted. Update `.gitignore` with `!.hermes/Hand off.md` if it should be shared in git.
