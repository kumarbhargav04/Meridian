# Meridian — Development Status

Last updated: 2026-12-29 (Phase 1 completed)

## Current phase
- **Phase 2 — Rust Browser Engine** → not started (next up, planned 2026-12-30). Phase 1 gate: **PASS**.

## Completed phases
| Phase | Gate | Date | Report |
|---|---|---|---|
| 0 — Requirements & Architecture | PASS | 2026-12-28 | `docs/PHASE_0_REPORT.md` |
| 1 — Application Foundation | PASS | 2026-12-29 | `docs/PHASE_1_REPORT.md` |

## Pending phases (one per day, see `docs/PHASE_PLAN.md`)
| Phase | Planned date | Prerequisites |
|---|---|---|
| 2 — Rust Browser Engine | 2026-12-30 | Phase 1 (done); Chrome/Edge ✔; Obscura evaluation may be slow/blocked |
| 3 — Python Intelligence Layer | 2026-12-31 | NVIDIA_API_KEY for live tests (else BLOCKED for live calls) |
| 4 — Browser Interaction | 2027-01-01 | Phase 2–3 |
| 5 — Multi-Website Research | 2027-01-02 | Phase 4 |
| 6 — Extraction & Verification | 2027-01-03 | Phase 3–5 |
| 7 — Voice | 2027-01-04 | Phase 3; audio model availability |
| 8 — Desktop Automation & Exports | 2027-01-05 | Phase 6 |
| 9 — End-to-End Testing & Hardening | 2027-01-06 | Phases 1–8 |
| 10 — Final Release | 2027-01-07 | Phase 9 PASS |

## Known bugs
- None open. (Phase 1: 8 issues found and fixed — see `docs/PHASE_1_REPORT.md` §8–§9; includes a
  logging redaction regression, the SPA fallback startup crash, and SPA traversal hardening.)

## Technical decisions (see `ARCHITECTURE.md` for detail)
- D1: Python 3.11 + FastAPI + LangGraph + SQLAlchemy 2.0 + Alembic + SQLite.
- D2: Rust Cargo workspace: `meridian-browser` (EngineKind/LaunchConfig/EngineError now; trait +
  ChromiumCdpEngine + ObscuraEngine in Phase 2) and `meridian-engine` (Axum service).
- D3: Python ↔ Rust over loopback HTTP/JSON `/v1` + SSE, per-launch `X-Meridian-Token` on every route.
- D4: Frontend React 19 + TS 7 + Vite 8, hash navigation, talks only to FastAPI; served from
  `frontend/dist` by FastAPI (dev: Vite proxy).
- D5: NVIDIA NIM OpenAI-compatible REST via httpx; primary `nvidia/nemotron-3.5-lightning-30b-a3b`;
  fallback only if explicitly configured.
- D6: Evidence-first verification; LLM never the basis for "Verified".
- D7: One phase per day with honest gates; FAIL rolls to next day.
- D8: Stealth Compatibility Mode OFF by default, persisted + audit-logged (engine consumption in Phase 2).
- D9 (new): Rust toolchain is `stable-x86_64-pc-windows-gnu` 1.101.0 + WinLibs MinGW-w64 16.2.0
  because MSVC Build Tools (`link.exe`) are not installed.

## Test results
| Phase | Python (pytest) | Rust (cargo test) | Frontend (vitest) | Other | Result |
|---|---|---|---|---|---|
| 0 | n/a | n/a | n/a | env probes | PASS (docs) |
| 1 | 35 passed | 10 passed; fmt/clippy clean | 11 passed; build OK | `test_all.ps1` 7/7 PASS; live probe OK | PASS |

## Environment (as installed)
- Python 3.11.9 (system, preinstalled deps), Node 26.13.0 / npm 11.20.0 (use `cmd /c npm`), Git 2.56.0.
- Rustup 1.29.4; toolchain `stable-x86_64-pc-windows-gnu` 1.101.0 (default).
- WinLibs MinGW-w64 16.2.0 (`BrechtSanders.WinLibs.POSIX.UCRT`) at
  `%LOCALAPPDATA%\Microsoft\WinGet\Packages\BrechtSanders.WinLibs.POSIX.UCRT_...\mingw64\bin`.
- Chrome 159.0.8154.113, Edge 159.0.4402.78. Obscura not installed.
- Git repo initialized on `main` with placeholder repo-local identity
  `Meridian Developer <dev@meridian.local>`.

## Blockers / open items
- **OPEN (input):** `.hermes/Prompt.md` truncated at line 932 (mid §6 "- DOC") — remaining
  requirements needed to finalize file handling and anything after.
- **OPEN (Phase 3):** `NVIDIA_API_KEY` not set → live NIM tests will be BLOCKED; client will be
  tested against a local stub until a key is provided.
- **NOTE (Phase 2):** Obscura is not installed; evaluation may require downloading a release or a
  long source build. Any failure/unavailability will be documented, not assumed.

## Next actions
1. Phase 2 (2026-12-30): implement `BrowserEngine` trait + `ChromiumCdpEngine` (chromiumoxide),
   engine session HTTP API + SSE events, Python `engine_client` session methods, Chromium
   integration tests on local fixture pages, Obscura evaluation, Stealth flag plumbed, URL policy.
2. Supply `NVIDIA_API_KEY` (and `.env` from `.env.example`) before Phase 3 live LLM tests.
3. Supply the remaining text of `.hermes/Prompt.md` if available.
