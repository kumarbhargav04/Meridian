# Phase 8 Report - Desktop Automation & Exports

## 1. Phase name and objective

**Phase 8 - Desktop Automation & Exports.** Add Python-coordinated desktop automation that is
separate from browser automation: evaluate Windows UI Automation, `pywinauto` and other
suitable technologies; make inspection and dry-run the first-class path; require an explicit
human approval gate before any action executes; audit-log desktop activity; generate Excel
(`.xlsx`), CSV, JSON exports and readable documents verified by reopening the files; keep
cookies/tokens/secrets out of exports with tests proving it; and expose working UI export
controls and desktop-action approval UI. Every visible control must be wired to real backend
behaviour and nothing may be simulated or fabricated.

## 2. Features implemented

### 2.1 Backend desktop automation (`backend/meridian/desktop/`)

- **Technology evaluation and live capabilities (`provider.py`):** Windows UI Automation is the
  chosen OS accessibility API, with `pywinauto` 0.6.9 (`uia` backend) as the primary adapter
  (live probe: availability, usable flag, package versions, probe latency, window count).
  `uiautomation` 2.0.29 is evaluated as an alternative (not adopted). `pyautogui` coordinate
  input/screenshots, AutoHotkey and AutoIt are recorded as rejected (coordinate/keyboard-hook/
  screen-capture surface); WinAppDriver is recorded as not adopted. Unavailability (non-Windows,
  missing package, no interactive desktop) is reported honestly as `available=false`/`usable=false`
  with limitations documented in the capabilities payload and UI.
- **Read-only inspection:** `GET /api/desktop/windows` lists real top-level windows;
  `GET /api/desktop/windows/{handle}` returns a bounded UIA control tree (depth 6,
  `DESKTOP_MAX_ELEMENTS=250`) with control type, name, automation id, class, enabled/visible,
  rect, `is_password` flag and supported patterns (Invoke, Value/Text). Control values are
  never returned. Tree discovery never exposes text values or clipboard data.
- **Dry-run first:** `POST /api/desktop/dry-run` validates the strict request schema, resolves
  the window binding and target fingerprint through the provider, returns predicted effect,
  risk level, safety reason, checks list, masked text (`***`, `text_chars` only) and never
  persists or executes anything.
- **Explicit approval gate:** `POST /api/desktop/actions` persists a `pending_approval` row in
  the separate `desktop_actions` table and returns 202. There is no direct execute endpoint.
  `POST /api/desktop/actions/{id}/decision` approves or rejects with an optional reason.
  Approval is a single conditional SQL UPDATE (`pending_approval -> executing`) so concurrent
  or duplicate decisions are single-use across processes; rejection moves to `rejected` and
  scrubs typed text immediately, never executing.
- **Fail-closed execution:** the provider re-verifies the approved window binding (handle,
  process id, class name, title, control type) and target fingerprint (path, control type,
  name, automation id, class name, is_password) at execution time. A renamed, closed or changed
  window / target fails with `window_changed` or `target_changed` (HTTP 409) and nothing is
  executed. Only semantic UIA actions are allowed: `focus_window`, `invoke` (Invoke pattern),
  `set_text` (Edit Value/Text pattern, password fields flagged), `close_window`. No coordinate
  clicking, keyboard hooks, screen capture or credential-entry workflow exists.
- **Typed-text handling:** raw typed text is stored only while an action is
  `pending_approval`/`executing` (required to execute after approval); API views mask it as
  `***` and expose only `text_chars` (masking is idempotent, preserving the original count).
  Text is scrubbed from SQLite as soon as the action settles (completed/failed/rejected or
  recovered).
- **Crash recovery and audit:** startup recovery fails actions left in `executing` or legacy
  `approved` state (`interrupted_by_restart`), scrubs typed text and never auto-executes.
  Audit actions: `desktop.window.inspect`, `desktop.action.dry_run`, `desktop.action.request`,
  `desktop.action.decision`, `desktop.action.executed`, `desktop.action.recover`; audit details
  exclude typed text and control values.
- **Separation from browser/tasks:** own module, own table (migration
  `0005_phase8_desktop_exports.py`), own routes (`/api/desktop/*`) and own UI page; desktop
  actions are not reachable from the LLM/task workflow and never reuse browser/task approval
  rows.

### 2.2 Backend exports (`backend/meridian/reports/`)

- **Whitelisted, redacted dataset:** exports are built only from whitelisted task result fields
  (task metadata, schema, records, claims, sources, report and visited pages); task config,
  cookies, headers, API keys and environment values are never included. The whole dataset is
  passed through the existing recursive `redact_mapping` before serialization.
- **Four real formats:** `xlsx` (Summary, Records, Claims, Sources, Report sheets via openpyxl),
  `csv` (one row per record, UTF-8 BOM, unique headers), `json` (full redacted structured
  dataset) and readable `docx` (report Markdown converted to headings/lists, metadata,
  verification summary, records/claims/sources tables via python-docx). The readable document
  format decision is resolved to `.docx` (client-side `.md` download remains; PDF not
  implemented).
- **Injection/file safety:** xlsx formula-like strings are forced to string cell type
  `data_type="s"`; CSV cells and headers beginning with formula characters are neutralized with
  a leading apostrophe; duplicate/fixed-column header collisions are disambiguated; XML-illegal
  characters are stripped. Exports are stored under `EXPORT_DIR` (default `<data_dir>/exports`,
  normally `data/exports`) with server-generated basenames and written atomically (temp file +
  `os.replace`).
- **Path safety and lifecycle:** download/delete validate the stored filename as a strict
  basename and resolved parent under the export root (path traversal rejected). Endpoints are
  synchronous `def` handlers resolved in FastAPI's threadpool:
  `GET /api/export-formats`, `POST/GET /api/tasks/{task_id}/exports`,
  `GET /api/exports/{export_id}/download`, `DELETE /api/exports/{export_id}`. Delete unlinks the
  file before removing the DB row and reports failure honestly; deleting a task removes its
  generated export files before the DB cascade. `export.create` and `export.delete` are
  audit-logged.

### 2.3 Frontend

- **Desktop Automation page (`frontend/src/pages/DesktopPage.tsx`):** capabilities, live
  technology evaluation and limitations, window list, control tree inspection with password
  flags, target selection (computes the duplicate-control match index rather than hardcoding
  `0`), dry-run preview with fresh-preview requirement, request-approval workflow, pending
  action cards with optional reason and Approve/Reject controls, masked typed-text count only,
  stale dry-run response guard, honest disabled/unavailable states. Wired as the 10th nav
  section with its own icon; footer shows `Phase 8 · Desktop & Exports`.
- **Results page export controls (`frontend/src/pages/ResultsPage.tsx`):** server-side format
  selector (xlsx/csv/json/docx), generate export, export list with real size, download link and
  delete; per-task stale-response guards when switching tasks; honest error/notice messages and
  null-safe byte formatting.

## 3. Files created or modified

**Backend - created**
- `backend/meridian/desktop/__init__.py`
- `backend/meridian/desktop/errors.py`
- `backend/meridian/desktop/schemas.py`
- `backend/meridian/desktop/provider.py`
- `backend/meridian/desktop/repository.py`
- `backend/meridian/desktop/service.py`
- `backend/meridian/reports/__init__.py`
- `backend/meridian/reports/errors.py`
- `backend/meridian/reports/builders.py`
- `backend/meridian/reports/service.py`
- `backend/meridian/api/routes_desktop.py`
- `backend/meridian/api/routes_exports.py`
- `backend/migrations/versions/0005_phase8_desktop_exports.py`
- `backend/tests/test_desktop_api.py`
- `backend/tests/test_desktop_windows_integration.py`
- `backend/tests/test_exports_api.py`

**Backend - modified**
- `backend/meridian/core/config.py` (`DESKTOP_ENABLED`, `DESKTOP_MAX_WINDOWS`,
  `DESKTOP_MAX_ELEMENTS`, `EXPORT_DIR`, `resolved_export_dir`)
- `backend/meridian/db/models.py` (`Export`, `DesktopActionRecord`)
- `backend/meridian/main.py` (router registration, lifespan startup recovery, test hooks)
- `backend/meridian/tasks/runner.py` (export file cleanup on task deletion)
- `backend/pyproject.toml` (`openpyxl>=3.1`, `python-docx>=1.1`,
  `pywinauto>=0.6.9; sys_platform == 'win32'`)

**Frontend - created**
- `frontend/src/pages/DesktopPage.tsx`
- `frontend/src/pages/DesktopPage.test.tsx`

**Frontend - modified**
- `frontend/src/api/client.ts`, `frontend/src/App.tsx`, `frontend/src/App.test.tsx`,
  `frontend/src/components/Icons.tsx`, `frontend/src/pages/ResultsPage.tsx`,
  `frontend/src/pages/ResultsPage.test.tsx`, `frontend/src/styles/app.css`,
  `frontend/src/test/fixtures.ts`

**Docs/config - modified**
- `docs/PHASE_8_REPORT.md` (new), `docs/PHASE_PLAN.md`, `README.md`, `.env.example`,
  `.hermes/{ARCHITECTURE,SECURITY,TEST_PLAN,DEVELOPMENT_STATUS,CHANGELOG,Handoff}.md`

## 4. Architecture changes

- New `meridian.desktop` package decoupled from the browser engine and workflow graph: a
  provider abstraction (`DesktopProvider` protocol) with `PywinautoUiaProvider` as the real
  Windows implementation and a deterministic fake provider used by tests; a repository layer
  owning the separate `desktop_actions` table, masking/scrubbing and recovery; and a service
  layer owning inspection, dry-run, request/decision and audit.
- New `meridian.reports` package: pure dataset builders (json/csv/xlsx/docx) separated from
  `ExportService` (dataset collection, redaction, storage, download/delete, audit) and thin
  API routes.
- New tables: `exports` (metadata + bare filename in the export directory) and `desktop_actions`
  (request/preview/binding JSON, status lifecycle, decision fields, result/error). Migration
  `0005_phase8_desktop_exports.py` revises `0004_phase5`.
- Approval semantics for desktop actions are independent of browser/task `Approval` rows and
  are enforced at the database level with a conditional state transition; startup recovery
  handles both `executing` and legacy `approved` rows.
- Frontend gains a dedicated Desktop Automation section and export controls inside the existing
  Results page; no existing page behaviour was removed.

## 5. Commands executed

```powershell
# Python dependencies (installed into the active Python 3.11 environment)
python -m pip install openpyxl python-docx pywinauto uiautomation

# Focused backend tests (from backend/)
python -m pytest tests/test_exports_api.py tests/test_desktop_api.py tests/test_desktop_windows_integration.py -q

# Frontend tests and build (via cmd from frontend/)
cmd /c "npm test -- --reporter=dot"
cmd /c "npm run build"

# Full gate (from repo root)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_all.ps1
```

## 6. Tests performed

**Focused Phase 8 backend suite - 23 passed:**
- `test_exports_api.py`: format listing/validation; parametrized roundtrip for all four formats
  reopening xlsx with openpyxl, csv with `csv.reader`, json with `json.loads` and docx with
  python-docx; secrets absent from raw downloads and from decompressed xlsx/docx XML; formula
  injection neutralized in xlsx cells and CSV cells/headers; duplicate/fixed header collisions
  disambiguated (`status (2)`); empty-result task; path traversal / invalid filename / missing
  file; delete removes file and row then 404; task deletion removes generated export files;
  audit log entries contain no secrets.
- `test_desktop_api.py` (fake provider): capabilities and technology evaluation; literal `***`
  masking counted once; honest
  disabled (`503 desktop_disabled`) and unavailable states; window list and inspection without
  control values; dry-run masking, no persistence and no execution; strict schema validation
  (`extra="forbid"`, invalid action/selector/text); request persisted `pending_approval` 202
  with API-masked text and idempotent `text_chars`; reject scrubs DB and never executes; approve
  executes once with exact stored bindings and scrubs DB; invoke/focus/close; unsupported action
  rejected without row; execution failure mapping and scrub; startup recovery fails `executing`
  and legacy `approved` rows scrubbing text while leaving pending rows untouched; audit actions
  exclude typed text; separation from browser/task approvals.
- `test_desktop_windows_integration.py` (real Windows + real pywinauto UIA + native Win32
  fixture): live capabilities/probe, window list, inspect Edit/Button/password controls with
  supports flags and no values, dry-run masking, approved `set_text` writes real text, approved
  `invoke` writes fixture JSON `{"clicks": 1, "text": "meridian-real-desktop"}`, target button
  renamed after request fails closed 409 `target_changed` and executes nothing, renamed-window
  approval fails closed 409 `window_changed` and executes nothing, pending action after window
  close fails closed 409 and scrubs text, approved `close_window` closes the fixture, audit
  details contain no typed text. Skipped on non-Windows or unavailable UIA.

**Backend full suite:** 333 passed, 3 skipped (final gate log in §12). Skips are the unchanged
explicit live opt-ins: `test_live_nim.py` (`BLOCKED: NVIDIA_API_KEY not configured`) and
`test_live_research.py` (2, `BLOCKED: set MERIDIAN_RUN_LIVE_RESEARCH=1 ...`). Real-Chromium
engine/research integration tests passed.

**Frontend - 11 files / 60 tests passed** (vitest):
- `DesktopPage.test.tsx`: capabilities/technology evaluation and unavailable state; inspect
  window + password flag + target selection with duplicate-match index; dry-run preview and
  request-button gating; request 202 then approve/reject with reason; masked typed-text count
  only in history; changed-window 409 failure refresh; stale dry-run busy-state recovery (input
  change during in-flight dry-run clears busy without applying stale preview); duplicate-control
  selector index computed from the effective (trimmed/omitted-empty) selector; Edit target
  defaults to `set_text`.
- `ResultsPage.test.tsx`: export create/list/download href/delete, error state, stale-task
  guard and null-size display.
- `App.test.tsx`: 10 sections including Desktop Automation, Phase 8 footer, real page not a
  placeholder.

**Full gate `scripts/test_all.ps1` -> 7/7 PASS, exit code 0:**
Rust `cargo fmt --check` PASS, `cargo clippy` PASS, `cargo test` PASS (27 + 16 = 43 tests),
`cargo build (engine binary)` PASS, `Python: pytest` PASS, `Frontend: vitest` PASS,
`Frontend: typecheck + production build` PASS.

**Real desktop probe:** Windows `10.0.26300` interactive desktop; pywinauto UIA probe ~33 ms,
7 top-level windows; native Win32 fixture exposes STATIC label, EDIT id 101, password EDIT id
104 (`CurrentIsPassword`) and BUTTON id 102 ("Run Fixture"); inspect/dry-run/approved set_text
+ invoke + close verified end-to-end by the fixture JSON result.

## 7. Test results

- Full gate: **7/7 PASS**, exit code 0.
- Backend: **333 passed, 3 skipped** (same pre-existing live NIM/live research BLOCKED opt-ins);
  **23 passed** in the focused Phase 8 suite including the real Windows UIA integration test.
- Rust: 43 tests passed (unchanged), fmt/clippy clean.
- Frontend: **11 files / 60 tests passed**, typecheck + production build PASS (33 modules).
- Real Windows desktop UIA integration passed on this host; live NIM remains BLOCKED (no
  `NVIDIA_API_KEY`).

## 8. Bugs discovered

- xlsx/docx builders initially looked up `dataset.get("results")` while the export service passes
  the records under `records`; fixed to use the same dataset shape for service and direct
  builder calls.
- `_is_password` originally read `CurrentIsPassword` through the wrong path and reported
  password Edits as non-password; fixed to read `wrapper.element_info.element.CurrentIsPassword`
  and fail closed for labelling if reading fails.
- Independent review found that approval originally committed `approved` in one transaction and
  marked `executing` in a second, so a crash between them left raw typed text on an approved row
  that recovery never handled (Blocking).
- Independent review found CSV headers were not formula-sanitized, masking was not idempotent
  (recomputed `text_chars` from `***`), duplicate/fixed header collisions could overwrite values,
  exports could keep orphan files after task deletion, the UI hardcoded target index `0`, and
  export routes ran blocking file work in async handlers (Should-fix).
- Frontend could apply a stale dry-run response after the target/action changed, could attach a
  previous task's export list after switching tasks, and rendered `null B` for unknown size
  (Nits).

## 9. Bugs fixed

All bugs above fixed and re-tested:
- Approval and execution now share one conditional DB UPDATE `pending_approval -> executing`
  (rowcount checked, single-use); `mark_desktop_executing` removed; startup recovery fails both
  `executing` and legacy `approved` rows and scrubs typed text; regression tests cover legacy
  `approved` recovery and idempotent masking.
- CSV headers sanitized with the same formula-neutralizing helper as cells; unique header
  generation for CSV/XLSX/DOCX; decompressed xlsx/docx XML scanned for secret values in tests;
  export endpoints converted to synchronous `def`; delete removes the file first and reports
  unlink failure; task deletion cleans up generated export files.
- Provider fingerprints include `is_password`, window binding compares `control_type`, missing
  window during execution maps to `window_changed` 409, `_is_password` fails closed; real
  integration tests cover a renamed window and a closed window with plain-text scrub assertions.
- Frontend computes duplicate-control match index from the inspected element list, guards stale
  dry-run responses, guards stale task export lists and handles `null` sizes.
- Follow-up re-review found two regressions in the new UI fixes: input changes during an in-flight
  dry-run left `dryBusy` stuck (wedged page), and duplicate-control index counting used raw fields
  rather than the effective trimmed/omitted selector (could bind a different control); both fixed
  with regression tests, plus Edit target default `set_text`, literal `"***"` masking fix, TS
  `size_bytes` null type, and a real-provider target-rename fail-closed test.
- After fixes the focused Phase 8 suite (23 passed), frontend suite (60 passed) and full gate
  were re-run successfully.

## 10. Known limitations

- Real desktop provider is Windows-only; non-Windows or unavailable UI Automation environments
  report honest `available=false`/`usable=false` in capabilities/UI (tests use a deterministic
  fake provider; the real provider integration test skips when UIA is unavailable).
- UIA exposes only accessible controls; custom-drawn apps may show sparse or empty trees.
- The real-provider integration test requires an interactive Windows desktop.
- No coordinate clicking, keyboard hooks, screen capture or credential-entry workflow exists by
  design; only the four semantic actions are supported.
- Desktop actions are explicit manual/API workflows and are not reachable from the LLM/task
  pipeline.
- Typed text is kept raw in SQLite only while an action is pending/executing (required for
  post-approval execution) and is scrubbed immediately on settlement/recovery; API views and
  audit details always mask it.
- Multi-process concurrent-decision safety relies on the conditional DB UPDATE; there is no
  separate multi-process race harness.
- Readable export format is `.docx`; PDF is not implemented. `reportlab` is installed in the
  environment but unused.
- Third-party/custom-drawn apps, live credential-entry scenarios and non-Windows providers are
  NOT TESTED. Live NIM remains BLOCKED without `NVIDIA_API_KEY`.
- `.hermes/Prompt.md` is truncated at line 932 mid §6, so any requirements after that point are
  unknown.

## 11. Security review findings

**Independent reviewer subagent (read-only): verdict changes requested - 1 Blocking,
8 Should-fix, 9 Nits.** Findings and resolutions:

| Severity | Finding | Resolution |
|---|---|---|
| Blocking | Approved-but-unexecuted rows retained raw typed text and were not recovered on crash (`approved` state outside recovery, split transaction) | Conditional single UPDATE `pending_approval -> executing`; removed second transition; recovery covers `executing` + `approved` and scrubs text; tests added |
| Should-fix | CSV header row not formula-sanitized | Headers passed through `_csv_safe` |
| Should-fix | `mask_desktop_request` not idempotent after scrub (`text_chars` becomes 3) | Preserve original `text_chars` when already `***`; test added |
| Should-fix | Approval not atomic across processes (read-then-write) | Conditional `UPDATE ... WHERE status='pending_approval'` with rowcount check |
| Should-fix | Fail-closed on changed window/target not tested at real-provider level; fingerprint/binding gaps | Added `is_password` to fingerprint, `control_type` to window binding, missing window -> `window_changed` 409; renamed/closed window real integration tests |
| Should-fix | Secret-redaction tests did not inspect compressed xlsx/docx contents | Tests unzip archives and scan decompressed XML for every secret value |
| Should-fix | Deleting a task orphaned export files; delete reported success on unlink failure | `cleanup_task_export_files` before task delete; delete unlinks file first and raises on failure; tests added |
| Should-fix | UI "Select target" hardcoded index `0` for duplicate controls | Computes match index across inspected elements |
| Should-fix | Export routes declared `async def` but performed blocking file/build work | Converted to sync `def` (FastAPI threadpool) |
| Nits | Stale dry-run response race, stale export list across task switch, `formatBytes(null)`, comment/config wording, duplicate header columns, `_export_dir` error mapping, `_is_password` fail-open, unused formats endpoint, window double enumeration | Fixed the actionable items (guards, null handling, unique headers, error mapping, fail-closed, comments/docs); remaining API surface documented |

Follow-up re-review confirmed all original findings resolved and found 2 remaining UI Should-fix
regressions (dry-run busy-state wedge and duplicate-selector index semantics) plus a missing report
(added) and minor nits; all Should-fix items were fixed with tests and re-verified with the full
gate (§12). Accepted residual nits: best-effort export file cleanup logs failures while still
allowing task deletion to proceed; export creation failures are not separately audited.

## 12. Screenshots or logs

Final full gate log (`%LOCALAPPDATA%\Temp\opencode\phase8-gate3.log`) summary:

```text
Rust: cargo fmt --check                    PASS
Rust: cargo clippy                         PASS
Rust: cargo test                           PASS
Rust: cargo build (engine binary)          PASS
Python: pytest                             PASS
Frontend: vitest                           PASS
Frontend: typecheck + production build     PASS
```

Exact counts: Rust `27 + 16 = 43 passed`; Python `333 passed, 3 skipped` (skips:
`test_live_nim.py` BLOCKED no `NVIDIA_API_KEY`; `test_live_research.py` 2 BLOCKED opt-in live
smoke); Frontend `Test Files 11 passed (11), Tests 60 passed (60)`, `tsc --noEmit && vite build`
succeeded (33 modules).

Focused Phase 8 suite: `23 passed` (`test_exports_api.py`, `test_desktop_api.py`,
`test_desktop_windows_integration.py` including the real Win32 fixture). Focused frontend:
`11 files / 60 passed`.

## 13. Acceptance criteria checklist (`docs/PHASE_PLAN.md`)

- [x] Desktop automation module (Windows UI Automation / pywinauto evaluation) with
  inspection/dry-run, explicit approval gate, audit logging, separate from browser.
- [x] Excel (.xlsx), CSV, JSON exports and readable document generation; verified by reopening
  files and checking content.
- [x] No cookies/tokens/secrets in exports; tests prove it.
- [x] UI export controls work; approval UI for desktop actions works.
- [x] Independent review done; report + status updated.

## 14. Final decision

**PASS.** Independent reviewer subagent completed with changes requested (1 Blocking,
8 Should-fix, 9 Nits); all Blocking and Should-fix findings were fixed with regression tests,
then a follow-up re-review found 2 remaining UI Should-fix regressions which were also fixed and
re-verified (§11). All Phase 8 acceptance criteria are met with executed evidence; focused
Phase 8 backend 23 passed (including real Windows UIA integration), frontend 60 passed and the
final full gate 7/7 PASS (exit 0). Live NVIDIA NIM remains honestly BLOCKED without
`NVIDIA_API_KEY`.

## 15. Exact next phase and prerequisites

**Phase 9 - End-to-End Testing & Hardening.** Prerequisites: Phase 8 committed and pushed on
`main`; existing task API, browser engine, approvals, research, verification, voice and Phase 8
desktop/export modules unchanged and available; test environments (real Chromium, local
fixtures, Windows desktop) available. Phase 9 covers functional, integration, security and
recovery testing (including restart/resume and engine crash), performance, voice, real-website/
human-intervention local challenge tests, prompt-injection fixtures, secret scanning,
dependency audit, defect fixes, retest, independent review and report/status updates.
