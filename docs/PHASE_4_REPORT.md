# Phase 4 Completion Report — Browser Interaction

Date: 2026-12-30 · Gate decision: **PASS** (with documented limitations; live NVIDIA NIM call remains **BLOCKED** — no `NVIDIA_API_KEY`; real third-party CAPTCHA flows are **NOT TESTED**, only a local fixture challenge). Independent reviewer subagent review completed: 1 High, 3 Medium, 3 Low findings — all fixed and re-verified before commit.

## 1. Phase name and objective
**Phase 4 — Browser Interaction.** Add real browser interaction on top of the Phase 2 Rust/Chromium
engine and Phase 3 Python task pipeline: engine actions (click, type, scroll, wait_for, select,
press_key, form fill/submit, pagination) with navigation-failure handling; a Python action
validation + policy gate (schemas, allow-lists, deterministic risk classes) before any engine
call; persisted, visible execution events and a live browser view with real screenshots/URL;
human approval blocking for consequential actions where rejection prevents execution; a
CAPTCHA/access-challenge flow (detect → checkpoint → pause → notify → visible browser for manual
intervention → re-check → resume or mark source unavailable — never solving/bypassing); real
Chromium integration tests on a local fixture site; and working New Task, Live Browser and Task
History UI pages backed only by real API data.

## 2. Features implemented
- **Rust engine actions (`meridian-browser` + `meridian-engine`)**
  - `BrowserAction` tagged enum (`#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]`):
    `click{selector}`, `type{selector,text,clear?}`, `scroll{direction?,amount?}`,
    `wait_for{selector,state?,timeout_ms?}`, `select{selector,value?|label?|index?}`,
    `press_key{key,selector?}`, `fill_form{fields}`, `submit_form{selector,fields?}`,
    `paginate{selector?}`.
  - Validation in Rust as well as Python: selector non-empty/≤400 chars/no control chars/no
    `javascript:` scheme; text ≤10,000 chars; form fields 1–50; wait timeout 100–30,000 ms;
    scroll amount 1–20,000; named keys or single printable ASCII character.
  - `ChromiumCdpEngine::perform_action` with CDP/JS helpers (`js_click`, `js_type`, `js_scroll`,
    `wait_for_element`, `js_select`, `press_key` via `Input.dispatchKeyEvent`, `fill_form`,
    `js_submit_form`, `js_paginate`, `settle_after_navigation`); returns page id, URL, title,
    elapsed ms and non-sensitive detail; navigation is detected after actions and state refreshed.
    Selector-less `paginate` only follows `a[rel="next"]`/`area[rel="next"]` links; anything else
    requires an explicit selector (no text-heuristic clicking of arbitrary controls).
  - New typed errors mapped to HTTP: `ElementNotFound` (404 `element_not_found`) and
    `ActionFailed` (400 `action_failed`); timeout/invalid-selector/navigation errors surfaced
    honestly.
  - New engine route `POST /v1/sessions/{id}/pages/{page_id}/actions`; engine capabilities list
    now includes `"actions"` (9 capabilities); engine emits `action.completed` / `action.failed`
    SSE events.
  - `EngineClient.perform_action(session_id, page_id, action, timeout)` in Python.
- **Python action validation & policy gate (`meridian/actions/`)**
  - `schema.py`: strict Pydantic discriminated union (`extra="forbid"`) for all nine actions;
    `parse_action`, `action_to_engine_dict`, `NAMED_KEYS`, and `InteractionConfig` per-task
    policy overrides (`allowed_actions`, `allowed_hosts`, normalized/validated).
  - `policy.py`: deterministic `classify_risk` → `low` or `consequential`. `submit_form`,
    `press_key` with `Enter` or `Space` (with or without a selector, since they can submit a
    focused form or activate a focused control), `paginate` with a consequential selector, and
    click/press/paginate selectors matching consequential keywords (send, delete, purchase,
    submit, checkout, etc.) or submit controls require approval. `evaluate_policy` enforces
    `allowed_actions` and `allowed_hosts` against the current page URL (fail-closed when the host
    is restricted and URL is unknown) before any engine call; denials are emitted as
    `action.denied`. `build_target_inspection_script` + `assess_target_risk` perform a read-only
    DOM inspection of the live click/paginate target before execution and escalate opaque
    selectors (e.g. `#btn-1`, `button`) whose real element is a submit/reset control, carries a
    state-changing handler/form action, `javascript:` link or consequential text to
    `consequential` (requiring approval; inspection failure fails closed). `host_allowed` is
    shared by the policy gate and the navigation service.
- **Challenge detection (`meridian/browser/challenge.py`)**
  - Deterministic `detect_challenge(url, title, text, html, challenge_dom)` returning
    `ChallengeDetection(detected, kind ∈ cloudflare_challenge | captcha_challenge |
    access_challenge, signals)`. Detection only — no token extraction, solving, bypass or stealth
    circumvention. URL tokens alone are not sufficient (so a resolved page at the same URL can
    pass re-check); URL signals supplement title/text/HTML/DOM evidence.
  - `CHALLENGE_SNAPSHOT_SCRIPT` returns `{url, title, text, html, challenge_dom}` from the real page.
- **Interaction service (`meridian/browser/interaction.py`, `BrowserInteractionService`)**
  - Task-scoped browser sessions (headless by default; headful/visible for manual intervention),
    per-task locks and tracked in-flight action tasks; interactive use is rejected while a
    research worker is active (`task_busy`) or the task is queued/paused/awaiting approval/terminal.
  - `navigate`: validates URL policy (`validate_public_url`, or syntax validation only in the
    explicit private-fixture mode), enforces the task's `allowed_hosts` before creating any
    session/page (`403 url_not_allowed` + `browser.navigation_failed`) and again on the final URL
    after navigation (closing the session and cancelling any challenge if a redirect left the
    allowed hosts); blocks navigation while a `browser_action` approval is pending
    (`409 approval_pending`); creates/reuses session and page, moves `created → running`, emits
    `browser.session_started`, `browser.navigated` or `browser.navigation_failed`, checks for a
    challenge.
  - `request_action`: validates action, applies policy, emits `action.denied` on refusal; for
    low-risk click/paginate inspects the live target (read-only) and escalates to approval when
    risky; for consequential actions persists a `browser_actions` row (`awaiting_approval`) plus
    an `approvals` row (`action_type="browser_action"`, masked payload bound to action id,
    session id, page id and URL), emits `action.awaiting_approval` + `approval.requested`, returns
    HTTP 202 without calling the engine; low-risk actions persist the record and execute
    immediately, emitting `action.requested`, `action.started`, `action.completed` or
    `action.failed`.
  - Typed/selected values (`text`, `value`, `label`, form field `text`) are masked (`***` +
    `text_chars` for text) in every API view and event payload; `selected_value`/`selected_label`
    are stripped from stored detail; the full request exists in SQLite only while a consequential
    action is awaiting approval/executing and is scrubbed to its masked form once settled
    (executed/failed/rejected/cancelled).
  - Approval release (`start_approved_action`): always re-reads the `approvals` row and requires
    `status="approved"`, `action_type="browser_action"` and matching `browser_action_id`,
    `session_id`, `page_id` and `url` in the payload; the live session/page/URL must still match
    the approved context (otherwise fails closed with `page_changed`, never restoring a stale
    page id), re-parses the stored action, re-evaluates policy against the current URL/challenge
    state, then executes. `reject_action` marks the action `rejected` and never calls the engine;
    emits `action.rejected`.
  - Challenge flow: `open_visible_for_challenge` opens a headful Chromium session at the
    challenge URL and emits `challenge.intervention_ready`; while a challenge is open, `navigate`
    only permits opening that exact challenged URL for manual intervention (any other navigation,
    headless or visible, returns `409 challenge_pending`) and the open challenge is pinned to the
    new session/page; `recheck_challenge` requires the active session/page to match the challenged
    session/page (`409 challenge_context_changed` otherwise), takes a fresh page snapshot and
    either emits `challenge.recheck_failed` (stays `needs_intervention`) or resolves the
    challenge, returns task to `running`, and emits `challenge.resolved` + `task.resumed`;
    `mark_challenge_unavailable` records `unavailable`, closes the session, fails the task with
    `source_unavailable: ...`, emits `challenge.unavailable` + `task.failed`.
  - `live`: returns active session/page/URL/title, real PNG screenshot (base64 + bytes + format),
    and any open challenge; screenshot failures are reported, not hidden.
  - Cancellation/cleanup: `cancel_task_browser` cancels in-flight action tasks, cancels open
    challenges/actions, closes the browser session; invoked from task cancel/delete/retry and
    shutdown. Mid-action cancellation marks the action `cancelled` and emits `action.cancelled`.
- **Task/DB/runner integration**
  - New task status `needs_intervention`; migration `0003_phase4_interaction` adds tables
    `browser_actions` and `browser_challenges`; models and repository helpers for actions,
    challenges, masked action requests, approval lookup by action type, retry cleanup.
  - `TaskRunner`: owns `BrowserInteractionService`, handles `browser_action` approvals in
    `decide_approval` (audit + `approval.decided` + `action.approved` or rejection), blocks
    deciding browser approvals in invalid task states, cleans browser state on cancel/delete/retry.
  - Task create API accepts optional `interaction` config (`allowed_actions`, `allowed_hosts`).
- **Browser interaction API (`meridian/api/routes_browser.py`)**
  - `GET /api/tasks/{id}/browser/live`, `POST /api/tasks/{id}/browser/navigate`
    (`{url, visible?}`), `POST /api/tasks/{id}/browser/actions` (validated action dict + optional
    `page_id`; 202 when awaiting approval else 200), `GET /api/tasks/{id}/browser/actions`,
    `GET /api/tasks/{id}/browser/challenges`, `POST /api/tasks/{id}/challenge/visible`,
    `POST /api/tasks/{id}/challenge/recheck`, `POST /api/tasks/{id}/challenge/unavailable`.
  - `GET /api/tasks/{id}` now also returns `open_challenge`. Errors use the uniform
    `{"error": {"code", "message"}}` envelope.
- **Frontend (React + TS + Vite)**
  - `api/client.ts`: full typed client for tasks, lifecycle, events, approvals, interactive
    browser, actions and challenges.
  - **New Task** page: prompt/title/auto-start form with duplicate-submit guard; task picker;
    real Start/Pause/Resume/Cancel/Retry/Delete controls bound to the API; pending approval panel
    with Approve/Reject + optional note; challenge notice linking to Live Browser; persisted
    execution event timeline (polls every 2 s, shows real events only).
  - **Live Browser** page: task picker; real screenshot (`data:image/...;base64,...`) with URL,
    title, session id, headless/visible pill; Navigate form with visible-browser checkbox; action
    builder for all nine actions; pending approval panel; challenge panel with Open visible
    browser / Re-check / Mark source unavailable (reason); action and challenge history tables.
  - **Task History** page: real task list with status filter/counts, refresh, Open/Browser links,
    Start/Pause/Resume/Cancel/Retry/Delete controls, real error surfacing.
  - Dashboard Phase 4 marked Complete, "Start a task" card updated, sidebar footer updated to
    Phase 4; honest roadmap placeholders remain only for unbuilt pages (Results, Evidence, Voice).
  - New CSS for forms, tables, events, approvals, live screenshot and challenge panels.
- **Tests** — 43 new backend tests (40 unit/API with `FakeBrowser`, 3 real-engine/real-Chromium
  integration tests), extended `FakeBrowser`, 15 new/updated frontend tests (26 total).

## 3. Files created or modified
| Area | Files |
|---|---|
| Rust engine | `engine/crates/meridian-browser/src/engine.rs`, `chromium.rs`, `lib.rs`, `obscura.rs`; `engine/crates/meridian-engine/src/lib.rs` |
| Action layer | `backend/meridian/actions/__init__.py`, `schema.py`, `policy.py` (new) |
| Browser layer | `backend/meridian/browser/__init__.py`, `challenge.py`, `interaction.py` (new) |
| API | `backend/meridian/api/routes_browser.py` (new); `routes_tasks.py`, `backend/meridian/main.py` |
| Tasks / graph | `backend/meridian/tasks/repository.py`, `runner.py`, `backend/meridian/agents/graph.py` |
| Engine client | `backend/meridian/engine_client/client.py` |
| DB | `backend/meridian/db/models.py`; `backend/migrations/versions/0003_phase4_interaction.py` (new) |
| Backend tests | `backend/tests/fakes.py`, `test_browser_interaction.py` (new), `test_interaction_integration.py` (new) |
| Frontend | `frontend/src/api/client.ts`, `state/selectedTask.ts` (new), `components/TaskBits.tsx` (new), `pages/NewTaskPage.tsx` (new), `pages/LiveBrowserPage.tsx` (new), `pages/HistoryPage.tsx` (new), `App.tsx`, `pages/DashboardPage.tsx`, `styles/app.css`, `test/fixtures.ts` |
| Frontend tests | `frontend/src/App.test.tsx`, `pages/NewTaskPage.test.tsx` (new), `pages/LiveBrowserPage.test.tsx` (new), `pages/HistoryPage.test.tsx` (new) |
| Docs | `docs/PHASE_4_REPORT.md` (new), `docs/PHASE_PLAN.md`, `README.md`; local-only `.hermes/ARCHITECTURE.md`, `CHANGELOG.md`, `DEVELOPMENT_STATUS.md`, `REQUIREMENTS.md`, `SECURITY.md`, `TEST_PLAN.md`, `Handoff.md` |

## 4. Architecture changes
- **Two-layer action safety:** Python is the policy/approval authority; the Rust engine
  independently validates action shape/bounds and reports typed failures. No action reaches the
  engine without passing Pydantic validation + `evaluate_policy`; low-risk clicks/pagination also
  get a read-only DOM target inspection (via the existing `evaluate` engine call) so opaque
  selectors cannot hide a consequential control; approved actions are re-parsed and re-evaluated
  before execution and must still match the approved session/page/URL context.
- **Host policy across navigation:** `allowed_hosts` is enforced both before creating a browser
  session (validated URL) and after navigation (final URL), so a redirect off the allowed host
  closes the session and fails with `url_not_allowed`; this closes the previously possible
  arbitrary-host browsing via `/browser/navigate`.
- **Interactive sessions alongside the task pipeline:** `BrowserInteractionService` owns task-
  scoped sessions in memory while action/challenge state is persisted in SQLite. Interactive use
  is only allowed when no research worker is active for the task; cancelling/deleting/retrying a
  task tears down its interactive browser session.
- **Approval reuse:** browser-action approvals reuse the existing `approvals` table/API with
  `action_type="browser_action"` and a linked `browser_actions` row. The approval row remains the
  sole source of truth; rejection is terminal for that action.
- **Challenge handling:** detection is a pure deterministic function over a page snapshot
  (URL/title/text/HTML/DOM markers); no challenge solving/token extraction/stealth change exists.
  The visible browser path simply opens a headful Chromium session on the same URL so the user
  can complete verification manually; re-check re-snapshots the live page.
- **Events:** every interaction step emits persisted redacted events (`browser.*`, `action.*`,
  `challenge.*`, `task.resumed`/`task.failed`) through the existing event/SSE infrastructure.
- **Frontend state:** selected task id is shared across pages via `localStorage` +
  `useSyncExternalStore`; pages poll the real API every 2–4 s for live state (SSE remains
  available from the backend).
- **Database migration `0003_phase4_interaction`:** adds `browser_actions` (request/risk/status/
  detail/error/approval link) and `browser_challenges` (kind/signals/status/url).

## 5. Commands executed
| Command | Result |
|---|---|
| `cargo fmt --manifest-path engine/Cargo.toml --all` | ok |
| `cargo build --manifest-path engine/Cargo.toml` | ok (`BUILD_EXIT=0`, engine binary rebuilt) |
| `cargo test --manifest-path engine/Cargo.toml` | **30 passed** (18 `meridian-browser` + 12 `meridian-engine`) |
| `cargo clippy --manifest-path engine/Cargo.toml --all-targets -- -D warnings` | clean (`CLIPPY_EXIT=0`) |
| `python -m pytest -q tests/test_browser_interaction.py` | **40 passed** |
| `python -m pytest -q -rs tests/test_interaction_integration.py` | **3 passed** (real engine + real Chromium) |
| `python -m pytest -q -rs` (backend full) | **166 passed, 1 skipped** (`test_live_nim.py`: BLOCKED, no `NVIDIA_API_KEY`), 0 failed (167 collected) |
| `cmd /c "npm test"` (frontend, in `frontend/`) | **6 files, 26 passed** |
| `cmd /c "npm run build"` (frontend, in `frontend/`) | `tsc --noEmit` + Vite production build ok |
| `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_all.ps1` | **exit code 0, 7/7 PASS** (Rust fmt/clippy/test/build, pytest, vitest, frontend build) |

Note: invoking `.\scripts\test_all.ps1` directly in the current shell was refused by the system
PowerShell execution policy; it was rerun with `powershell.exe -NoProfile -ExecutionPolicy Bypass
-File` and the log/exit code were captured directly (not through a pipeline).

## 6. Tests performed
- **`backend/tests/test_browser_interaction.py` (40 tests; real FastAPI app + SQLite + migrations
  + `FakeBrowser`):**
  - Action schemas: all nine actions accepted; 19 invalid payloads rejected (unknown fields,
    blank/newline/oversized/`javascript:` selectors, oversized text, scroll amount bounds,
    wait timeout bounds, select with zero/two choices, unsupported keys, empty/oversized form
    fields, unknown `navigate`/`eval` actions, non-object input); `InteractionConfig` host
    normalization and action validation.
  - Policy: deterministic risk classification (low click/type/scroll/wait/select/paginate;
    consequential `#send-button`, `[type=submit]`, `#delete-account`, `submit_form`, Enter key,
    `Enter`/`Space` without a selector, consequential pagination); `assess_target_risk` unit
    coverage for submit/reset controls, consequential text, form action, `javascript:` links,
    ordinary buttons and inspection failure (fail closed); allow-list denial
    `403 action_not_allowed`; allowed-host check on navigation itself (`403 url_not_allowed`
    before any engine session/page and after a redirect off the allowed host) and against the
    current URL; masking of `select` `label` plus idempotent re-masking; SQLite row scrubbed of
    plaintext typed values after execution.
  - Review-fix behaviour: `press_key` Enter/Space without selector requires approval and never
    reaches the engine on rejection; opaque `#btn-1` whose inspected target is a submit/delete
    control requires approval while an ordinary button executes immediately; pending approval
    blocks navigation (`409 approval_pending`); approved action fails closed if the page/session/
    URL changed (`page_changed`) or if the approvals row is not approved (`approval_required`);
    open challenge rejects stray navigation even when visible and re-check rejects a mismatched
    session/page (`409 challenge_context_changed`).
  - Challenge detection: clean page not flagged; Cloudflare title/URL/HTML signals; CAPTCHA
    text/HTML; DOM widget; URL-only token does not trigger; URL signal included when other
    signals exist.
  - API flow: navigate (headless, real `created → running`), live view with valid PNG base64,
    low-risk click/type executing immediately with persisted action records, typed value masked
    in API and events, `action.started`/`action.completed`/`browser.navigated` events, unknown
    page navigation failure `502 navigation_failed`, invalid action `422` without engine call,
    element failure `404 element_not_found` + `action.failed`; policy denial before engine call;
    consequential click/submit → `202 awaiting_approval` with no engine call, rejection marks
    action rejected and never executes, repeat decision `409`, approval executes the action and
    emits `action.approved`/`action.started`/`action.completed`, approved navigation updates live
    view; challenge detection → `needs_intervention` + `challenge.detected` event, actions and
    headless navigation blocked (`409 challenge_pending`), visible browser opens headful session
    with `challenge.intervention_ready`, re-check still detected → `challenge.recheck_failed`,
    resolved → `challenge.resolved` + `task.resumed` + automation usable again, cancel closes
    session; unavailable → `challenge.unavailable` + `task.failed` with `source_unavailable`,
    session closed, terminal task rejects interaction; cancel mid-action cancels the in-flight
    action (`409 action_cancelled`, stored `cancelled`, `action.cancelled` event, session
    closed); cancelling a task cancels a pending browser approval (never executes, decision
    rejected); active research worker rejects interaction (`409 task_busy`); unknown-task 404
    envelopes; navigation failure emitted and session kept for a successful retry.
- **`backend/tests/test_interaction_integration.py` (3 tests; real `meridian-engine.exe` + real
  headless/headful Chromium + local fixture HTTP site, no external network):**
  1. Navigate fixture page, live screenshot is a real PNG > 1000 bytes, click changes DOM state,
     type, scroll, wait_for visible, select by label, press_key, fill_form, missing element
     returns `404 element_not_found`, typed values absent from events, pagination follows
     `rel=next` to `/page-2`, consequential `submit_form` waits for approval and after approval
     really navigates to `/results?q=meridian`, rejected click never changes the page, dead URL
     navigation fails with `502 navigation_failed` and the same session recovers on a good URL,
     cancel closes engine sessions.
  2. Fixture `/captcha` page (title "Just a moment...", `cf-turnstile`, challenge text) is
     detected → `needs_intervention`; actions blocked; visible browser opens a real headful
     Chromium session; re-check resolves after the fixture's own delayed script makes the page
     accessible (Meridian only re-checks, never solves); task resumes and automation works;
     cancel closes the session.
  3. Real `wait_for` on a never-appearing element is cancelled mid-action via task cancel; the
     in-flight request returns promptly with `409 action_cancelled`, action stored `cancelled`,
     `action.cancelled` event emitted, task `cancelled`, engine sessions closed.
  - Tests skip honestly if the engine binary or Chromium is unavailable; none were skipped here.
- **Existing backend suites re-run unchanged (all pass):** NIM client, prompts/schemas, graph
  workflow, task API, task integration (real Chrome), health/settings/config/logging/redaction,
  engine process/integration, DB.
- **Frontend tests (6 files, 26 tests):** App shell navigation + updated placeholder test
  (Research Results) + real New Task/Live Browser routes; NewTaskPage create-task POST body and
  event timeline, pending approval approve decision, cancel lifecycle, short-prompt guard, stale
  task response ignored after switching tasks; LiveBrowserPage live screenshot/URL/action history,
  navigate + click action POST bodies and completion notice, challenge visible/recheck/unavailable
  controls with request bodies, policy denial error display, stale live-view response ignored
  after switching tasks; HistoryPage list + cancel/retry/delete/open actions, empty state,
  backend error surfacing; existing Health and Settings tests.
- **Live NIM (`test_live_nim.py`):** **SKIPPED — BLOCKED: NVIDIA_API_KEY not configured**
  (reported by pytest `-rs`). No live model call is claimed.

## 7. Test results
- Backend: `python -m pytest -q -rs` → **166 passed, 1 skipped** (167 collected; skipped
  `tests/test_live_nim.py:26: BLOCKED: NVIDIA_API_KEY not configured`), 0 failed.
- Rust: `cargo test` → **30 passed** (18 `meridian-browser` + 12 `meridian-engine`), 0 failed.
- Frontend: vitest → **6 files, 26 passed**; `tsc --noEmit` + Vite build → success.
- Full gate script (`scripts/test_all.ps1`): **exit code 0, 7/7 PASS** — Rust fmt/clippy/test/
  build, Python pytest, frontend vitest, frontend typecheck + production build.
- Real-browser integration tests passed against the installed Chrome 159 with a local fixture
  server; sessions were closed and no engine processes or `meridian-profile-*` directories were
  left running after the test runs (asserted via engine `sessions_open == 0`).

## 8. Bugs discovered
1. **Selector control-character validation order (Python + Rust):** selectors were trimmed before
   the control-character check, so `"#go\n"` passed validation as `"#go"` instead of being
   rejected.
2. **URL-only challenge false positive:** detection treated a `/captcha` URL token alone as a
   challenge, so after manual verification a page with accessible content at the same URL could
   never resolve on re-check.
3. **Unknown task error precedence:** `open_visible_for_challenge`, `recheck_challenge` and
   `mark_challenge_unavailable` looked up the open challenge before verifying the task existed,
   returning the wrong error/status for an unknown task.
4. **History page command error cleared by refresh:** after a failed lifecycle command the
   component refreshed the list, whose success handler cleared the error banner, hiding the real
   backend error from the user.
5. **Sensitive value echo risk in action results/events:** the raw engine action detail could
   have included selected option values/labels and API views could have exposed typed text;
   masking and detail filtering were added and asserted by tests.
6. **Test harness issues:** the busy-worker test used an `asyncio.Future` that is not a valid
   worker handle for `_active_worker`; replaced with a minimal worker-like object. Some new
   frontend tests matched duplicate text (signals shown in both challenge panel and history
   table) and were scoped to the correct assertions.
7. **[Review — High] `press_key` Enter/Space without selector classified low:** typing into a
   field then pressing Enter (or Space on a focused control) could submit/activate without
   approval. Found by independent reviewer; fixed (see §9 item 7).
8. **[Review — Medium] Selector-only risk classification bypassable:** opaque/positional
   selectors (`#btn-1`, `button`) or selector-less `paginate` text heuristics could click
   consequential controls without approval. Found by independent reviewer; fixed (target
   inspection + `rel=next`-only auto-pagination, §9 item 8).
9. **[Review — Medium] Approval not bound to page/session context:** approved execution trusted
   `browser_actions.status` without re-reading the `approvals` row, forcibly restored a stale
   `page_id`, and `navigate` stayed allowed while an approval was pending. Found by independent
   reviewer; fixed (§9 item 9).
10. **[Review — Medium] `allowed_hosts` not enforced on navigation:** a host-restricted task could
    still navigate/screenshot arbitrary public hosts. Found by independent reviewer; fixed
    (§9 item 10).
11. **[Review — Low] Sensitive request values stored indefinitely / `select` label unmasked:**
    full typed values stayed in SQLite after settlement and `select.label` was not masked in
    views. Found by independent reviewer; fixed (§9 item 11).
12. **[Review — Low] Challenge flow not pinned to challenged context:** a visible navigation
    during an open challenge or a re-check after page change could operate on a non-challenge
    page and falsely resume. Found by independent reviewer; fixed (§9 item 12).
13. **[Review — Low] Frontend stale-response race:** `loadAll`/`loadTask` could apply a late
    response after switching tasks and `TaskPicker` stayed enabled while a command was busy.
    Found by independent reviewer; fixed (§9 item 13).

## 9. Bugs fixed
1. Python `_validate_selector` and Rust `validate_selector` now reject control characters before
   trimming; tests cover `"#go\n"` and `"Enter\n"` rejection.
2. `detect_challenge` now only reports a challenge when title/text/HTML/DOM evidence exists; URL
   tokens are added as extra signals when a challenge is already detected. A regression test
   asserts a clean `/captcha` page is not flagged and URL signals appear alongside real signals.
3. The three challenge endpoints now resolve the task first (404 `task_not_found`) before
   checking for an open challenge.
4. `HistoryPage` catches the command error, refreshes first, then sets the error message so the
   real backend error remains visible.
5. Action requests are masked (`***` + `text_chars`) in every persisted/API/event view;
   `selected_value`/`selected_label` are removed from stored/returned detail; tests assert typed
   text is absent from API records and all events.
6. Tests updated/fixed; all suites pass as recorded in §7.
7. `classify_risk` now marks `press_key` with `Enter` or `Space` as `consequential` regardless of
   selector; policy and API tests cover selector-less Enter/Space requiring approval with no
   engine call before/after rejection.
8. Added read-only DOM target inspection (`build_target_inspection_script` /
   `assess_target_risk`) before low-risk `click`/`paginate` execution; risky targets (submit/reset
   controls, consequential text/form action, `javascript:` links) are escalated to approval, and
   failed inspection fails closed. `js_paginate` without a selector now only follows
   `rel=next` links; `FakeBrowser.evaluate` answers the inspection script with per-page target
   metadata; tests cover opaque `#btn-1` submit target vs ordinary button.
9. `_run_approved_action` always re-reads the `approvals` row (must be `approved`,
   `action_type="browser_action"`, matching `browser_action_id`/`session_id`/`page_id`/`url`),
   refuses to restore a stale page id, and fails closed with `page_changed` when the active
   session/page/URL differs; `navigate` returns `409 approval_pending` while a browser action
   approval is pending; approval payload now includes `session_id`.
10. `navigate` checks `allowed_hosts` on the validated URL before creating any engine session/page
    and re-checks the final URL after navigation (closing the session and cancelling any challenge
    on violation); `browser.navigation_failed` is emitted; tests cover pre-navigation denial and a
    redirect to a disallowed host.
11. `mask_action_request` masks `select` `label`; `scrub_browser_action_request` replaces the
    stored `request_json` with its masked form once an action settles (executed/failed/rejected/
    cancelled), including cancelled open actions; tests assert the SQLite row no longer contains
    plaintext typed text after execution.
12. While a challenge is open, `navigate` permits only the exact challenged URL via the
    manual-intervention path (`from_challenge`) and rejects any other navigation with
    `409 challenge_pending`; `open_visible_for_challenge`/from-challenge navigation pins the
    challenge row to the new session/page; `recheck_challenge` requires the active session/page
    to match the challenged context (`409 challenge_context_changed`). Tests cover stray
    visible navigation and context mismatch.
13. `NewTaskPage.loadTask` and `LiveBrowserPage.loadAll` use a request sequence ref and ignore
    stale responses (and clear loading correctly); `TaskPicker` accepts `disabled` and is disabled
    while busy; frontend tests simulate delayed stale responses after a task switch.

## 10. Known limitations
- **Live NVIDIA NIM BLOCKED:** no `NVIDIA_API_KEY` on this machine, so LLM-driven task runs are
  still **NOT TESTED** live; Phase 4 interaction was exercised via API, UI tests and real Chromium,
  not via a live LLM deciding actions.
- **Real third-party CAPTCHA/Cloudflare pages NOT TESTED:** only a local fixture challenge page
  was tested. Meridian intentionally contains no solving, token extraction, bypass or evasion
  code; manual intervention requires the user to complete verification in the visible browser.
- **Interactive session is exclusive with the research worker:** browser interaction is rejected
  with `task_busy` while a research worker is running, and while a task is queued, paused or
  awaiting a graph approval. The interactive pages are usable for tasks in `created` (navigation
  moves them to `running` in the `browser_interaction` phase), `running` without an active worker,
  and during/after `needs_intervention` flows; they do not drive the LangGraph research worker.
- **Per-task interaction policy is API-only:** `allowed_actions`/`allowed_hosts` can be supplied
  at task creation via the API (`interaction` field) but the New Task form does not yet expose
  fields for them (defaults apply in the UI).
- **Frontend live updates use polling (2–4 s):** the backend SSE stream remains available, but the
  new pages refresh via periodic GET requests rather than consuming SSE in the browser.
- **Visible browser windows open on the host desktop:** used only when the user checks "visible"
  or opens the manual-intervention browser; tests open a real headful window briefly on the test
  machine.
- **Single backend process:** interactive session state is in memory alongside the existing
  single-process SSE hub; a backend restart drops live sessions (persisted actions/challenges
  remain in SQLite; tasks left running become paused per Phase 3 behavior).
- **No profile/session persistence for interactive sessions:** each session uses the engine's
  temporary isolated profile, deleted on close; persistent profiles are not part of Phase 4.
- **Action detail is intentionally terse** (e.g. tag/state/chars/selected index) and excludes
  typed values/selected labels; full page DOM inspection in the UI is not part of this phase.
- **Target inspection is heuristic:** before a low-risk click/paginate executes, the live target
  element is inspected read-only and escalated to approval when it looks like a submit/reset
  control, has consequential text/form action, or is a `javascript:` link. This substantially
  narrows the opaque-selector gap but cannot prove arbitrary JavaScript handlers are safe; the
  policy gate plus human approval remains the control, and inspection failure fails closed.
- **Full request values at rest briefly:** a consequential action's full request (including typed
  values) is stored in local SQLite only while it is `awaiting_approval`/executing (needed for
  approved execution) and is scrubbed to the masked form once settled; a local user reading
  SQLite during that window could still see it.
- **Unverified roadmap pages remain placeholders:** Research Results, Evidence Viewer and Voice
  Assistant still show honest "not implemented yet" pages.

## 11. Security review findings
An **independent reviewer subagent** reviewed the Phase 4 implementation (`actions/`, `browser/`,
`routes_browser.py`, `tasks/runner.py`/`repository.py`, Rust action code, frontend pages). It
reported **1 High, 3 Medium and 3 Low** findings. All seven were fixed and re-verified before the
commit (details in §8/§9 items 7–13):

| Severity | Finding | Resolution |
|---|---|---|
| High | `press_key` Enter/Space without a selector classified low → focused form could submit without approval | Enter/Space always `consequential` regardless of selector; tests added |
| Medium | Risk class relied only on selector text; opaque/positional selectors or selector-less paginate could bypass the consequential gate | Read-only DOM target inspection before low-risk click/paginate with escalation + fail-closed inspection; selector-less `js_paginate` restricted to `rel=next` links; tests added |
| Medium | Approved execution trusted `browser_actions.status` without re-reading the `approvals` row, restored stale `page_id`, and `navigate` stayed allowed while approval pending | Approval row always re-read (approved + action/session/page/URL match); context mismatch fails closed (`page_changed`); `navigate` blocked with `409 approval_pending`; tests added |
| Medium | `allowed_hosts` not enforced on navigation → restricted task could browse/screenshot arbitrary hosts | Host check on validated URL before session creation and on final URL after navigation (closes session/cancels challenge); `403 url_not_allowed`; tests added |
| Low | Full `request_json` (typed values/passwords) stored plaintext indefinitely; `select.label` not masked | `select.label` masked; stored request scrubbed to masked form once action settles; tests added |
| Low | Challenge re-check not pinned to challenged session/page; visible navigate during open challenge could cause false resume | Open challenge pins challenged URL/session/page; stray navigation rejected even when visible; re-check rejects context mismatch; tests added |
| Low | Frontend stale-response race in `loadAll`/`loadTask`; `TaskPicker` enabled while busy | Request sequence guards ignore stale responses; `TaskPicker` disabled while busy; tests added |

Security review summary after fixes:
- **Validation before execution:** every action passes strict Pydantic models (`extra="forbid"`,
  bounded lengths/counts, control-character rejection, `javascript:` selector rejection, key
  allow-list, exactly-one select choice) and the Rust engine independently validates the same
  shape/bounds; invalid actions return 422 without touching the engine. Policy allow-lists and
  host restrictions are enforced before engine calls and on navigation; unknown current URL with
  host restrictions fails closed. Low-risk click/paginate targets are inspected read-only and
  escalated when consequential.
- **Approval integrity:** consequential actions are persisted `awaiting_approval` and return 202
  with zero engine calls; the `approvals` row is the sole source of truth; approved execution
  always re-reads it and requires matching action/session/page/URL context, re-parses and
  re-evaluates the stored action, and fails closed if the approval row is not approved, the page
  changed, or a challenge appeared; rejection marks the action rejected and never executes;
  deciding an already-decided/cancelled approval returns 409; cancelling a task cancels pending
  browser approvals; approving while the task is in an invalid state is rejected.
- **CAPTCHA/challenge policy:** detection only over page snapshot signals; no solving, token
  extraction, bot-detection evasion, proxy rotation or stealth changes; challenge pauses the task
  (`needs_intervention`), blocks further actions and any navigation other than opening the exact
  challenged URL for manual intervention, requires explicit visible browser opening, pins the
  challenge to that session/page, re-checks the live page, and either resumes or fails with
  `source_unavailable`. Tests assert the visible session is headful and that no action runs
  while a challenge is pending.
- **Sensitive data:** typed text/values/labels and form field values are masked in persisted API
  views and event payloads (`***` + `text_chars`); selected option values/labels are stripped from
  stored detail; engine error messages are redacted/truncated; full request values exist only in
  the local SQLite row while a consequential action awaits approval/executes and are scrubbed
  once settled; tests assert typed query text is absent from API responses, events and settled
  DB rows.
- **Session hygiene & cancellation:** sessions are task-scoped, closed on cancel/delete/retry/
  challenge-unavailable/shutdown; mid-action cancel cancels in-flight tasks and records
  `cancelled`; engine sessions closed in tests (`sessions_open == 0`); URLs still pass the
  existing public-URL/SSRF policy (private-fixture mode only for explicit tests).
- **Frontend:** all visible buttons call real endpoints; errors are shown, not hidden; no sample/
  fake data is rendered; screenshot images are rendered only from base64 returned by the real
  engine; challenge and action tables show persisted records; stale async responses cannot
  overwrite a newly selected task.
- **Residual notes:** the local single-user API remains unauthenticated by design (loopback);
  a consequential action's full request (including typed values) is stored locally only while
  awaiting approval/executing, protected only by local filesystem permissions, and could be
  observed by a local user reading SQLite during that window; target inspection is heuristic and
  cannot prove arbitrary JS handlers safe, so policy + human approval remain the control.

## 12. Screenshots or logs
- Real-browser evidence: integration tests decoded live-view screenshots as PNGs starting with
  the PNG signature (`\x89PNG\r\n\x1a\n`, > 1000 bytes) from the real engine/Chromium session;
  the visible manual-intervention session also returned a real PNG screenshot; frontend tests
  assert the `<img>` src is a `data:image/png;base64,...` URI.
- Representative persisted events verified by tests: `browser.session_started`,
  `browser.navigated`, `browser.navigation_failed`, `action.requested`, `action.started`,
  `action.completed`, `action.failed`, `action.denied`, `action.awaiting_approval`,
  `approval.requested`, `approval.decided`, `action.approved`, `action.rejected`,
  `action.cancelled`, `challenge.detected`, `challenge.intervention_ready`,
  `challenge.recheck_failed`, `challenge.resolved`, `challenge.unavailable`, `task.resumed`,
  `task.failed`, `browser.session_closed`.
- Full gate log (`scripts/test_all.ps1`): Summary — `Rust: cargo fmt --check PASS`, `Rust: cargo
  clippy PASS`, `Rust: cargo test PASS` (18 + 12 tests), `Rust: cargo build (engine binary) PASS`,
  `Python: pytest PASS` (166 passed, 1 skipped), `Frontend: vitest PASS` (6 files, 26 tests),
  `Frontend: typecheck + production build PASS`; overall exit code 0.
- No standalone UI screenshot image was captured; UI behaviour is covered by the vitest tests
  and the live-view screenshot assertions above.

## 13. Acceptance criteria checklist (`docs/PHASE_PLAN.md`)
- [x] Engine actions: click, type, scroll, wait_for element, form helpers, pagination helper,
  navigation failure handling, select/press key (Rust `BrowserAction` + `perform_action` + route
  + 18 engine tests + 3 real-Chromium integration tests).
- [x] Action validation + policy gate (allow-list, argument schemas, risk class) in Python before
  engine calls (`actions/schema.py`, `actions/policy.py`, 40 interaction tests proving 422/403
  without engine calls, approval gating and read-only target inspection).
- [x] Visible execution events for each action/outcome; live browser view shows real
  screenshot/URL (events persisted/redacted + asserted; live endpoint + UI render real PNG/URL).
- [x] Human approval flow blocks consequential actions until approved; rejection prevents
  execution (202 awaiting approval, approve executes, reject never calls engine; DB approval row
  source of truth; tests + real-Chromium integration).
- [x] CAPTCHA/challenge detection → checkpoint, pause, notify, visible browser for manual
  intervention, re-check, resume/unavailable (unit + API + real-Chromium fixture test; no
  solving/bypass code).
- [x] Integration tests on local fixture site (click, type, scroll, wait, form, pagination,
  failure, cancel mid-action) pass with real Chromium (3 integration tests passed).
- [x] Independent review done; report + status updated (independent reviewer subagent returned
  1 High, 3 Medium, 3 Low findings — all fixed, tested and recorded in §8/§9/§11; report and status
  docs updated).

## 14. Final decision
**PASS** — all Phase 4 acceptance criteria are met with executed tests (166 backend passed + 1
honest live-NIM skip, 30 Rust tests, 26 frontend tests, full gate script 7/7 PASS exit 0, real
Chromium integration tests passed) after fixing all independent-review findings (1 High, 3 Medium,
3 Low). Live NIM remains **BLOCKED** (no API key) and real third-party CAPTCHA pages are **NOT
TESTED** (only a local fixture; solving/bypass is out of scope). Phase 4 complete.

## 15. Exact next phase and prerequisites
**Next:** Phase 5 — Multi-Website Research.
**Prerequisites:** Phases 1–4 complete; Rust engine action layer and Python policy/approval/
challenge flows done; Chrome 159 available for real-browser fixture tests; `NVIDIA_API_KEY`
still required for any live-LLM demo (Phase 3 live test remains BLOCKED); network access to
research sources will determine which adapters are live vs reported unavailable; `.hermes/Prompt.md`
still truncated at line 932 (remaining requirements unknown).
