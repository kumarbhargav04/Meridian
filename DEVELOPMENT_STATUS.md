# Meridian — Development Status

Last updated: 2026-12-29 (Phase 2 completed)

## Current phase
- **Phase 3 — Python Intelligence Layer** → not started (next up). Last gate: Phase 2 **PASS**
  (Obscura evaluation **BLOCKED** / typed `Unsupported`; Chromium is the supported engine).

## Phase log
| Phase | Gate | Date | Report | Notes |
|---|---|---|---|---|
| 0 — Requirements & Architecture | PASS | 2026-12-28 | `docs/PHASE_0_REPORT.md` | Docs only |
| 1 — Application Foundation | PASS | 2026-12-29 | `docs/PHASE_1_REPORT.md` | Rust GNU toolchain + WinLibs; 35 pytest, 10 cargo, 11 vitest |
| 2 — Rust Browser Engine | PASS | 2026-12-29 | `docs/PHASE_2_REPORT.md` | Real Chrome 159 via CDP; 39 pytest (4 real-browser integration), 28 cargo; Obscura BLOCKED |
| 3 — Python Intelligence Layer | pending | — | — | Needs `NVIDIA_API_KEY` for live NIM test (else BLOCKED) |
| 4 — Browser Interaction | pending | — | — | |
| 5 — Multi-Website Research | pending | — | — | |
| 6 — Extraction & Verification | pending | — | — | |
| 7 — Voice | pending | — | — | |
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
- D8: Stealth Compatibility Mode OFF by default, persisted + audit-logged; in Phase 2 it only
  sets a regular desktop UA (never hides `navigator.webdriver`, never bypasses protections).
- D9: Rust toolchain `stable-x86_64-pc-windows-gnu` 1.101.0 + WinLibs MinGW-w64 16.2.0 (no MSVC
  Build Tools installed); workspace MSRV 1.85.
- D10: Private/loopback navigation blocked by default; test fixtures opt in via process env
  `ENGINE_ALLOW_PRIVATE_HOSTS=true` (cloud metadata always blocked).
- D11: Graceful engine shutdown via `POST /v1/shutdown` so browser sessions close before exit.

## Test results
| Phase | Python (pytest) | Rust (cargo test) | Frontend (vitest) | Other | Result |
|---|---|---|---|---|---|
| 0 | n/a | n/a | n/a | env probes | PASS |
| 1 | 35 passed | 10 passed | 11 passed | `test_all.ps1` 7/7 | PASS |
| 2 | 39 passed (4 real Chrome) | 28 passed | 11 passed (unchanged) | fmt + clippy clean | PASS |

## Environment
- Python 3.11.9 (system), Node 26.13.0 / npm 11.20.0 (`cmd /c npm`), Git 2.56.0.
- Rustup 1.29.4 · `stable-x86_64-pc-windows-gnu` 1.101.0 · WinLibs MinGW-w64 16.2.0.
- Chrome 159.0.8154.113 (used for integration tests), Edge 159.0.4402.78. Obscura not installed.
- Git repo on `main`; repo-local identity `Meridian Developer <dev@meridian.local>`.

## Blockers / open items
- **OBSCURA (Phase 2):** not installed / adapter not implemented → typed `Unsupported`. Documented.
- **OPEN (input):** `.hermes/Prompt.md` truncated at line 932 (mid §6 "- DOC") — remaining
  requirements unknown.
- **OPEN (Phase 3):** `NVIDIA_API_KEY` not set → live NIM call will be **BLOCKED**; client/graph
  tested against a local stub transport.
