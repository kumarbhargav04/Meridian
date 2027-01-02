# Meridian

An intelligent browser research and automation platform that accepts natural-language instructions, plans tasks, drives a real Chromium browser, extracts structured data, attaches verifiable evidence to important claims, and produces structured reports.

> **Scope note:** Meridian uses direct Python–Rust HTTP communication, internal tool interfaces, and modular APIs. MCP is explicitly **out of scope**.

## Core Principle

Every important result has traceable evidence. Every important action has a verifiable execution status. Nothing is fabricated: no simulated browser activity, no fake statistics, no invented citations, and no unverified badges.

## Architecture Overview

Meridian is organized as three services communicating over loopback HTTP/SSE:

- **Rust browser engine (`engine/`):** Cargo workspace (`meridian-browser`, `meridian-engine`) built on Axum and Chromium CDP. Exposes authenticated `/v1` APIs for session/page lifecycle, navigation, DOM & accessibility inspection, evaluation, screenshots, browser actions, lean HTML→Markdown/structured extraction, SSE events, and graceful shutdown. Enforces URL/SSRF policies, runs with regular desktop user-agent compatibility, and includes low-RAM optimizations (optional read-only blocking of non-essential image/font/media assets and bounded session/page lifecycle limits with idle cleanup).
- **Python intelligence layer (`backend/`):** FastAPI + SQLAlchemy + Alembic + LangGraph orchestration service. Manages task lifecycle (`create`, `start`, `pause`, `resume`, `cancel`, `retry`, `delete`), SQLite checkpointing, approval gates via `interrupt()`, SSE event replay, structured JSON logging with secret redaction, and an NVIDIA NIM client with retry/backoff and schema validation. Phase 4 adds strict action validation, deterministic policy/risk gating, human approval for consequential browser actions, CAPTCHA/access-challenge detection with a manual visible-browser intervention flow (never solving or bypassing), read-only navigation/extraction endpoints, and recovery when bounded engine cleanup expires a page or session. Phase 5 adds multi-website research source adapters (general browser-rendered web, GitHub public REST API, YouTube oEmbed + rendered watch page, Reddit public JSON, X API v2) behind a shared normalized result model, with explicit `Source Unavailable` reporting for gated/rate-limited sources and no bypass attempts. Phase 6 adds LLM-generated task-specific extraction schemas (validated with dynamic Pydantic models + JSON Schema), claim/evidence extraction with full provenance, and a deterministic verification engine producing exactly six states (`Verified`, `Partially Verified`, `Conflicting Evidence`, `Unverified`, `Source Unavailable`, `Extraction Failed`) with results and evidence APIs. Phase 7 adds the voice assistant: English/Telugu/Tenglish speech-to-text routing (Telegram TinyASR primary for EN/TE, faster-whisper fallback and Tenglish primary, Moonshine Voice EN streaming candidate), Silero VAD, push-to-talk and live-streaming WebSocket sessions with live transcripts, mute/stop/cancel/interrupt controls, local English/Telugu/Tenglish TTS (Moonshine TTS English + Piper voices with language-aware segmentation), local-only default with remote-processing disclosure, and voice commands that reuse the same task API and approval system as typed commands. Phase 8 adds separate Windows desktop automation (UI Automation via pywinauto evaluation, read-only inspection/dry-run, explicit approval gate, typed-text masking/scrubbing, changed-window fail-closed checks, audit logging and startup recovery) and persisted task result exports (`.xlsx`, `.csv`, `.json`, readable `.docx`) with redaction, formula-injection protection, path-traversal checks and reopen-verified tests.
- **Frontend (`frontend/`):** React 19 + TypeScript + Vite web application with live System Health status, Settings, New Task lifecycle/approval/event views, a Live Browser page with real screenshots/URL/navigation/actions/challenge controls, Task History, Research Results + Evidence Viewer pages backed by real persisted task data, a Voice Assistant page with real browser microphone capture/playback, live transcript, listening status, mode/language controls and interruption controls, a Desktop Automation page with capability/technology display, live window/control inspection, dry-run preview and desktop-action approval controls, and export controls (create/download/delete) on the Results page. Served either by Vite in development or from `frontend/dist` by the FastAPI backend.

## Prerequisites

- **Python** 3.11+ (`backend/pyproject.toml`)
- **Rust** 1.85+ (`engine/Cargo.toml`)
- **Node.js** and **npm** (`frontend/package.json`)
- **Chromium-based browser** (Chrome or Edge) for real-browser automation and integration tests
- **NVIDIA NIM API key** (optional for tests/local startup; required for live LLM calls)

## Configuration

Copy `.env.example` to `.env` and fill in values as needed. Never commit `.env`.

Key settings:
- **App / Server:** `APP_ENV`, `LOG_LEVEL`, `BACKEND_HOST`, `BACKEND_PORT`, `FRONTEND_ORIGINS`
- **Storage:** `DATABASE_URL` (defaults to `data/meridian.db`)
- **Rust engine:** `ENGINE_HOST`, `ENGINE_PORT`, `ENGINE_AUTOSTART`, `ENGINE_START_TIMEOUT_SECONDS`, `ENGINE_BIN`, `ENGINE_ALLOW_PRIVATE_HOSTS`, and bounded lifecycle overrides `MERIDIAN_ENGINE_MAX_SESSIONS`, `MERIDIAN_ENGINE_MAX_PAGES_PER_SESSION`, `MERIDIAN_ENGINE_SESSION_IDLE_TTL_SECONDS`, `MERIDIAN_ENGINE_PAGE_IDLE_TTL_SECONDS`, `MERIDIAN_ENGINE_REAP_INTERVAL_SECONDS`
- **NVIDIA NIM:** `NVIDIA_API_KEY`, `NVIDIA_BASE_URL`, `NVIDIA_MODEL`, `NVIDIA_MODEL_FALLBACKS`, `NVIDIA_TIMEOUT_SECONDS`, `NVIDIA_MAX_ATTEMPTS`, `NVIDIA_BACKOFF_BASE_SECONDS`
- **Multi-website research (Phase 5):** `GITHUB_TOKEN`, `X_BEARER_TOKEN` (optional; documented platform APIs; without them adapters use public limits or report `Source Unavailable`), `RESEARCH_HTTP_TIMEOUT_SECONDS`
- **Extraction & verification (Phase 6):** `VERIFICATION_MAX_AGE_DAYS` (freshness threshold for retrieved evidence), `VERIFICATION_MIN_CONFIDENCE` (minimum model confidence for `Verified`; low confidence only downgrades)
- **Voice assistant (Phase 7):** `VOICE_ENABLED`, `VOICE_STT_*` (ordered provider routes per language style), `VOICE_TINYASR_*`, `VOICE_WHISPER_*`, `VOICE_MOONSHINE_MODEL_ARCH`, `VOICE_TTS_*`, `VOICE_PIPER_*`, `VOICE_MOONSHINE_TTS_*`, `VOICE_VAD_*`, `VOICE_MIN_CONFIDENCE`, `VOICE_MAX_UTTERANCE_SECONDS`, `VOICE_INTERIM_INTERVAL_MS` (see `.env.example`)
- **Desktop automation & exports (Phase 8):** `DESKTOP_ENABLED`, `DESKTOP_MAX_WINDOWS`, `DESKTOP_MAX_ELEMENTS`, `EXPORT_DIR` (defaults to `data/exports`); Windows desktop automation also requires `pywinauto` (installed by `backend/pyproject.toml` on Windows)
- **Task orchestration:** `TASK_MAX_CONCURRENT`, `TASK_MAX_SITES`, `TASK_MAX_RECOVERY_ATTEMPTS`, `TASK_PAGE_TEXT_LIMIT`, `TASK_NODE_TIMEOUT_SECONDS`

## Quick Start (Windows / PowerShell)

```powershell
# 1. Build the Rust browser engine (engine/target/debug/meridian-engine.exe)
.\scripts\build_engine.ps1

# 2. Start the backend on http://127.0.0.1:8000
#    Auto-starts the engine, runs Alembic migrations, and serves frontend/dist if built
.\scripts\run_backend.ps1

# 3. Start the frontend dev server with hot reload on http://127.0.0.1:5173
.\scripts\run_frontend.ps1
```

Open `http://127.0.0.1:8000/` (or `http://127.0.0.1:5173/` in dev mode) to view live System Health across the Python backend, SQLite database, Rust engine, and NVIDIA NIM configuration.

## Running Checks & Tests

Run the full automated verification suite (Rust `fmt`, `clippy`, `test`, `build`; frontend `vitest`, typecheck, and production build; Python secret scan; Python `pytest`):

```powershell
.\scripts\test_all.ps1
```

The Phase 9 full-stack Playwright E2E test needs the dev extras and a Chromium browser for
Playwright (the frontend must be built first; `test_all.ps1` builds it before pytest):

```powershell
python -m pip install -e "backend[dev]"
python -m playwright install chromium
python scripts\secret_scan.py          # repo secret scan incl. untracked (also in test_all.ps1)
python scripts\performance_check.py    # real backend/engine/Chromium performance + RSS probe
```

Opt-in real-network research smoke (honest availability per platform; skipped by default):

```powershell
$env:MERIDIAN_RUN_LIVE_RESEARCH = "1"
cd backend; python -m pytest -o addopts="" -q -rs -s tests/test_live_research.py
```

Optional voice models/evaluation data are prepared separately (written to gitignored `data/`):

```powershell
# Install backend[voice] extras, TinyASR CLI + pinned model files, Piper voices, model caches,
# and FLEURS evaluation audio, then run the 90-utterance STT/TTS evaluation.
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\voice_setup.ps1
python scripts\voice_eval.py --fresh
```

See [docs/VOICE_EVALUATION.md](docs/VOICE_EVALUATION.md) for measured WER/CER/latency results, licence notes and limitations. The default test gate uses deterministic provider fakes and does not require model downloads or network access.

Pytest markers configured in `backend/pyproject.toml`:
- `integration`: launches the real Rust engine and Chromium browser (skipped if unavailable)
- `live`: calls the real NVIDIA NIM API (requires `NVIDIA_API_KEY`; skipped otherwise) and opt-in real-network research smoke checks (`MERIDIAN_RUN_LIVE_RESEARCH=1`; skipped otherwise)

## Repository Layout

```text
Meridian/
├── backend/       # Python FastAPI + LangGraph + SQLAlchemy/Alembic service
├── engine/        # Rust Cargo workspace (meridian-browser, meridian-engine)
├── frontend/      # React + TypeScript + Vite web UI
├── docs/          # Phase plan and phase completion reports
├── scripts/       # PowerShell build, run, and test helpers
├── .env.example   # Environment variable template (no secrets)
├── .gitignore     # Git ignore rules
└── README.md
```

Runtime files (SQLite database, checkpoints, screenshots, browser profiles) are written to `data/`, which is git-ignored.

## Documentation

| Document | Description |
| --- | --- |
| [docs/PHASE_PLAN.md](docs/PHASE_PLAN.md) | Phase schedule and acceptance criteria |
| [docs/PHASE_0_REPORT.md](docs/PHASE_0_REPORT.md) | Phase 0: Discovery & planning |
| [docs/PHASE_1_REPORT.md](docs/PHASE_1_REPORT.md) | Phase 1: Application foundation |
| [docs/PHASE_2_REPORT.md](docs/PHASE_2_REPORT.md) | Phase 2: Rust browser engine (Chromium CDP) |
| [docs/PHASE_3_REPORT.md](docs/PHASE_3_REPORT.md) | Phase 3: Python intelligence layer (NIM + LangGraph) |
| [docs/PHASE_4_REPORT.md](docs/PHASE_4_REPORT.md) | Phase 4: Browser interaction (actions, policy, approvals, live view, low-RAM optimizations) |
| [docs/PHASE_5_REPORT.md](docs/PHASE_5_REPORT.md) | Phase 5: Multi-website research (source adapters, shared result model, honest availability) |
| [docs/PHASE_6_REPORT.md](docs/PHASE_6_REPORT.md) | Phase 6: Extraction and verification (dynamic schemas, deterministic evidence engine, Results + Evidence Viewer UI) |
| [docs/PHASE_7_REPORT.md](docs/PHASE_7_REPORT.md) | Phase 7: Voice (TinyASR/faster-whisper/Moonshine STT, Silero VAD, Moonshine/Piper TTS, WebSocket sessions, voice commands) |
| [docs/VOICE_EVALUATION.md](docs/VOICE_EVALUATION.md) | Phase 7 voice evaluation results (90-utterance EN/TE/Tenglish + TTS, licences, limitations) |
| [docs/PHASE_8_REPORT.md](docs/PHASE_8_REPORT.md) | Phase 8: Desktop automation (Windows UI Automation, approval gate) and exports (xlsx/csv/json/docx) |
| [docs/PHASE_9_REPORT.md](docs/PHASE_9_REPORT.md) | Phase 9: End-to-end testing & hardening (Playwright UI E2E, recovery, security, secret scan, performance, voice runtime, dependency audit) |

## Commit Convention

Use the following format for commit messages (under 50 characters):

```text
Area: verb + what
```

Allowed areas: `Docs`, `Chore`, `Config`, `Deploy`, `Security`, `UI`, `Fix`, `Feat`

Examples:
- `Docs: rewrite README for current architecture`
- `Config: ignore local .hermes files`
- `Fix: handle empty model list`
- `Feat: add task pause endpoint`
