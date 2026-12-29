# Meridian

**Agentic Automation, MCP & Enterprise AI Systems** — final-year engineering project.

Meridian is an intelligent browser research and automation platform. It accepts natural-language
instructions, plans the task, drives a real browser, gathers information from multiple sources,
extracts structured data, attaches verifiable evidence to every important claim, and produces
useful reports.

> **Scope note:** despite the academic title, MCP is explicitly **out of scope** (per the project
> requirements). Meridian uses direct Python–Rust HTTP communication, internal tool interfaces and
> modular APIs only.

## Core principle

Every important result has traceable evidence. Every important action has a verifiable execution
status. Nothing is fabricated: no simulated browser activity, no fake statistics, no invented
citations, no unverified "verified" badges.

## Quick start (Phase 1)

Prerequisites installed on this machine: Python 3.11 with backend deps, Rust
(`stable-x86_64-pc-windows-gnu` 1.101) + WinLibs MinGW-w64 (`dlltool`/`gcc`/`ld`), Node 26 + npm.

```powershell
# 1. Build the Rust engine (creates engine/target/debug/meridian-engine.exe)
.\scripts\build_engine.ps1

# 2. Start the backend on http://127.0.0.1:8000 (auto-starts the engine, runs DB migrations,
#    and serves the built frontend from frontend/dist when present)
.\scripts\run_backend.ps1

# 3. (development UI with hot reload) start Vite on http://127.0.0.1:5173
.\scripts\run_frontend.ps1

# Run every automated check (Rust fmt/clippy/test/build, pytest, frontend tests + build)
.\scripts\test_all.ps1
```

Then open <http://127.0.0.1:8000/> (or <http://127.0.0.1:5173/> in dev mode) — the **System
Health** page shows live status of the Python backend, SQLite database, Rust engine and NVIDIA NIM
configuration. Copy `.env.example` to `.env` to configure values (never commit `.env`).

> Note: new shells opened after the toolchain install pick up `cargo` and MinGW automatically via
> the user PATH; `scripts\env.ps1` also locates them if a shell was opened earlier.

## Repository layout

```
Meridian/
├── .hermes/Prompt.md        # Master development prompt (source of truth)
├── backend/                 # Python 3.11 intelligence & orchestration layer (FastAPI)
├── engine/                  # Rust browser & research engine (Cargo workspace)
├── frontend/                # Desktop-first web UI (React + TypeScript + Vite)
├── docs/                    # Phase reports and supporting documents
├── scripts/                 # Dev/run/test helper scripts
├── data/                    # Runtime data (git-ignored): SQLite DB, screenshots, profiles
├── .env.example             # Environment template (no secrets)
├── REQUIREMENTS.md
├── ARCHITECTURE.md
├── TEST_PLAN.md
├── SECURITY.md
├── DEVELOPMENT_STATUS.md
└── CHANGELOG.md
```

`backend/`, `engine/`, `frontend/` and `scripts/` were created in Phase 1 (see
`DEVELOPMENT_STATUS.md`); `data/` is created at runtime and is git-ignored.

## Development method

Development follows the phase-gated cycle defined in `.hermes/Prompt.md` §13:

`PLAN → IMPLEMENT → RUN → TEST → INDEPENDENT REVIEW → FIX → VERIFY → DOCUMENT → GATE DECISION`

One phase per working day. A phase is only marked `PASS` when its acceptance criteria (listed in
`docs/PHASE_PLAN.md`) are evidenced by real test output. A phase is never started before the
previous phase's gate decision is recorded.

## Documentation index

| Document | Purpose |
|---|---|
| `REQUIREMENTS.md` | Functional & non-functional requirements, scope and non-goals |
| `ARCHITECTURE.md` | System architecture, Python–Rust protocol, feasibility, AI/voice plans, DB design |
| `TEST_PLAN.md` | Automated & manual testing and independent verification strategy |
| `SECURITY.md` | Threat model, safety rules, secrets handling, prompt-injection protection |
| `docs/PHASE_PLAN.md` | Phase schedule (one phase per day) and acceptance criteria per phase |
| `DEVELOPMENT_STATUS.md` | Live status: current/completed/pending phases, bugs, blockers, next actions |
| `docs/PHASE_0_REPORT.md` | Phase 0 completion report (gate decision) |
| `CHANGELOG.md` | Chronological log of changes per phase |

## Environment (inspected 2026-12-28, updated 2026-12-29)

| Component | Status |
|---|---|
| OS | Windows 11 Home Single Language 10.0.26300 (64-bit) |
| CPU / RAM / Disk | Intel i7-13620H (10C/16T) · 15.7 GB · ~133 GB free |
| GPU | NVIDIA GeForce RTX 4060 Laptop + Intel UHD |
| Python | 3.11.9 · pip 24.0 · FastAPI 0.165.1, Pydantic 2.14.4, SQLAlchemy 2.0.58, Alembic 1.20.1, LangGraph 1.2.25, pytest 9.2.0, httpx 0.28.1 preinstalled |
| Rust | `rustup` 1.29.4 · **`stable-x86_64-pc-windows-gnu`** 1.101.0 (default; MSVC Build Tools absent) · WinLibs MinGW-w64 16.2.0 (`dlltool`, `gcc`, `ld`) |
| Node.js | v26.13.0 · npm 11.20.0 (run npm via `cmd /c npm`; React 19.3, Vite 8.4, TypeScript 7.1, Vitest 5.1) |
| Browsers | Chrome 159.0.8154.113 · Edge 159.0.4402.78 (CDP fallback available) · Obscura not installed |
| Git | 2.56.0 · repo initialized (`main` branch) · repo-local identity `Meridian Developer <dev@meridian.local>` |
| NVIDIA NIM | Endpoint reachable; **no `NVIDIA_API_KEY` configured** → live LLM calls BLOCKED until key is supplied |
| Network | pypi.org, crates.io, integrate.api.nvidia.com, npm registry, GitHub releases all reachable |
