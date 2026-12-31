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
