# Meridian — Development Status

Last updated: 2027-01-02 (Phase 7 completed)

## Current phase
- **Phase 8 — Desktop Automation & Exports** next. Last gate: Phase 7 **PASS** (independent
  reviewer subagent verdict changes requested: 1 Blocking + 3 Should-fix + 4 Nits — all fixed
  with tests; real local voice stack: Telegram TinyASR EN/TE primary, faster-whisper
  Tenglish/fallback, Moonshine EN-only STT, Moonshine/Piper TTS + Tenglish segmentation, Silero
  VAD, PTT + live WebSocket sessions, Voice UI, real 90-utterance evaluation; full gate exit 0:
  pytest 310 passed / 3 skipped, Rust 43 passed, vitest 51 passed (10 files) + build; live
  NVIDIA NIM **BLOCKED** — no `NVIDIA_API_KEY`).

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
| 8 — Desktop Automation & Exports | pending | — | — | |
| 9 — End-to-End Testing & Hardening | pending | — | — | |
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
- **NEXT:** Phase 8 — Desktop Automation & Exports (Windows UI Automation/pywinauto evaluation,
  inspection/dry-run, explicit approval gate, audit logging, separate from browser; Excel
  `.xlsx`, CSV, JSON exports and readable document generation verified by reopening files; no
  cookies/tokens/secrets in exports; UI export controls + approval UI).
