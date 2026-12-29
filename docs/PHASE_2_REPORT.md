# Phase 2 Completion Report — Rust Browser Engine

Date: 2026-12-29 · Gate decision: **PASS** (Obscura evaluation documented as BLOCKED / typed `Unsupported`; Chromium is the supported engine)

## 1. Phase name and objective
**Phase 2 — Rust Browser Engine.** Implement the `BrowserEngine` abstraction with a real Chromium (Chrome/Edge via CDP) implementation, engine HTTP + SSE API for sessions/pages/navigation/DOM/accessibility/screenshots/state, Python engine client coverage, URL policy, Stealth flag plumbing, Obscura evaluation and real-browser reliability tests.

## 2. Features implemented
- **`meridian-browser` crate**
  - `BrowserEngine` async trait with typed errors (`InvalidConfiguration`, `InvalidUrl`, `Unsupported`, `Navigation`, `Timeout`, `Browser`).
  - `ChromiumCdpEngine`: locates installed Chrome/Edge/Chromium (`MERIDIAN_CHROMIUM_PATH`, `CHROME_PATH`, standard paths on Windows/macOS/Linux); launches `--headless=new` with a throw-away temp profile, `--remote-debugging-port=0`, no console window, `kill_on_drop`; reads `DevToolsActivePort`; connects via own async CDP WebSocket client (`cdp.rs`: id-matched requests, event broadcast, timeouts, pending-call cleanup on close); per-page CDP sessions (`Target.createTarget`/`attachToTarget` flatten); fixed 1440×900 viewport (`Emulation.setDeviceMetricsOverride`); navigate + wait for `dom_content_loaded` / `load` / `network_idle` (bounded); evaluate JS (`returnByValue`, `awaitPromise`, exception surfacing); rendered DOM HTML with optional CSS selector and character-bounded truncation; Chromium accessibility tree (`Accessibility.getFullAXTree`, non-ignored nodes with role/name); PNG screenshot (base64 → bytes); page info; close page; full cleanup (targets, CDP, browser process, temp profile directory).
  - **Stealth Compatibility Mode** (default OFF, logged per session): only sets a regular desktop User-Agent (via `Emulation.setUserAgentOverride`) so the `HeadlessChrome` token does not break site compatibility. It does **not** hide `navigator.webdriver` or spoof fingerprints, and is never used to bypass CAPTCHA, bot detection, rate limits or access controls (integration test asserts `navigator.webdriver === true` in stealth mode).
  - **URL policy** (`url_policy.rs`): http/https only; rejects credentials in URL; blocks loopback/private/link-local/unspecified/multicast/literal IPs and hostnames resolving to them by default; blocks cloud metadata (`169.254.169.254`, `metadata.google.internal`, `*.internal`) even when private hosts are allow-listed; length cap; DNS resolution check for hostnames.
  - `ObscuraEngine`: typed `Unsupported` with reason (see §10).
- **`meridian-engine` crate**
  - Existing `GET /v1/health` now reports capabilities, installed browser probe, Obscura config state, open session count.
  - `POST /v1/shutdown` (authenticated) → graceful shutdown: ends SSE streams, closes every browser session, exits.
  - Sessions: `POST /v1/sessions` (engine/headless/stealth; unknown fields rejected), `GET /v1/sessions`, `GET /v1/sessions/{id}`, `DELETE /v1/sessions/{id}`.
  - Pages: `POST /v1/sessions/{id}/pages` (optional initial URL + wait_until), `GET`/`DELETE /v1/sessions/{id}/pages/{page_id}`.
  - Actions: `POST .../pages/{page_id}/navigate`, `.../evaluate`, `.../dom` (`selector?`, `max_chars?`), `.../accessibility`, `.../screenshot`.
  - SSE: `GET /v1/sessions/{id}/events` emitting `session.created`, `page.opened`, `page.closed`, `navigation.completed`, `navigation.failed`, `evaluation.completed`, `evaluation.failed`, `screenshot.captured`, `session.closed`; stream ends when the session closes.
  - JSON error envelope for every failure (`invalid_request`, `invalid_configuration`, `invalid_url`, `unsupported`, `session_not_found`, `page_not_found`, `element_not_found`, `navigation_failed`, `timeout`, `browser_error`).
- **Python**
  - `EngineClient`: `shutdown`, `create_session`, `list_sessions`, `get_session`, `close_session`, `new_page`, `get_page`, `close_page`, `navigate`, `evaluate`, `dom`, `accessibility`, `screenshot`, `screenshot_png`, `stream_events` (SSE parser); error mapping to `EngineHTTPError`/`EngineUnavailable`.
  - `EngineSupervisor`: passes `MERIDIAN_ENGINE_ALLOW_PRIVATE_HOSTS` only when `ENGINE_ALLOW_PRIVATE_HOSTS=true` (test fixtures); graceful stop via `/v1/shutdown` first, then terminate/kill fallback; drains engine output before cancelling the log pump; health includes engine capabilities.
  - Config: `engine_allow_private_hosts: bool = False`.

## 3. Files created or modified
| Area | Files |
|---|---|
| meridian-browser | `src/lib.rs` (exports, `InvalidUrl`), `src/engine.rs` (new), `src/cdp.rs` (new), `src/chromium.rs` (new), `src/url_policy.rs` (new), `src/obscura.rs` (new), `Cargo.toml` |
| meridian-engine | `src/lib.rs` (sessions/pages/SSE/shutdown), `src/main.rs` (private-host policy, graceful shutdown), `Cargo.toml` (base64, meridian-browser, futures-util, tokio-stream, tokio-tungstenite), workspace `Cargo.toml` (`rust-version = 1.85`) |
| Backend | `meridian/engine_client/client.py`, `meridian/engine_client/process.py`, `meridian/core/config.py`, `pyproject.toml` (integration marker), `tests/test_engine_integration.py` (new) |
| Docs | `docs/PHASE_2_REPORT.md`, `docs/PHASE_PLAN.md`, `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`, `ARCHITECTURE.md`, `.env.example`, `README.md` |

## 4. Architecture changes
- Browser control lives entirely in Rust behind the `BrowserEngine` trait; Python talks HTTP/JSON + SSE only (no CDP knowledge in Python).
- `allow_private_hosts` is an engine-process policy set only via environment by the supervisor (never a per-request parameter), so callers cannot opt out of the SSRF policy.
- Engine shutdown is graceful: the supervisor posts `/v1/shutdown`; the engine closes sessions/browsers before exiting (verified by test).
- CDP client is custom (tokio-tungstenite + oneshot request map) instead of `chromiumoxide`, keeping the dependency tree small and compiling with the GNU toolchain.
- Rust MSRV raised to 1.85 (uses `Ipv6Addr::is_unique_local`).

## 5. Commands executed
| Command | Result |
|---|---|
| `cargo add ...` deps for both crates | ok (tokio-tungstenite 0.29, futures-util, base64, url, async-trait, tokio-stream) |
| `cargo fmt --all` / `cargo clippy --all-targets -- -D warnings` | clean after fixes |
| `cargo test` (workspace) | 28 passed (meridian-browser 16, meridian-engine 12) |
| `cargo build` | `engine/target/debug/meridian-engine.exe` built |
| `python -m pytest tests/test_engine_integration.py -q -rs` | 4 passed with real Chrome 159, 0 skipped |
| `python -m pytest -q` (backend) | 39 passed |

## 6. Tests performed
- **Rust unit tests (28):** previous 10 + URL policy (public https accepted; file/javascript/data/chrome/ftp blocked; credentials blocked; private/loopback IPs blocked by default; private allowed in fixture mode while metadata stays blocked; empty/invalid), CDP/engine helpers (`unique_id`, `WaitUntil` serde, desktop UA builder, DevToolsActivePort parsing), Obscura `Unsupported`, engine HTTP: health capabilities/browser probe, token required on all session/page/SSE/shutdown routes, unknown session → 404 on get/delete/events/navigate, create-session validation (unknown engine → 400 invalid_configuration, unknown field → 400 invalid_request), Obscura → 501 unsupported, shutdown flips the watch signal only with token.
- **Integration tests (4, real engine process + real headless Chrome + local fixture HTTP server):**
  1. Lifecycle: health capabilities/browser probe → create session (chromium, version reported, real browser path) → list/get → new page (about:blank) → navigate (title/url/elapsed) → evaluate (string, object by value, title) → script exception surfaced as `browser_error` → blocked URLs (`file:`, `javascript:`, `data:`, metadata, credentials) → page unchanged → DOM full document, selector-scoped `h1`, truncation to 20 chars, missing selector 404 `element_not_found`, `max_chars=0` 400 → accessibility tree contains `RootWebArea` "Meridian Fixture" and `heading` "Hello Fixture" → screenshot valid PNG, saved to disk, IHDR 1440×900 → second page with initial URL → close page → 404 `page_not_found` → SSE receives `navigation.completed` with title "Second Page" → close session `{closed: true}` → SSE stream ends → 404 `session_not_found`, list empty, `sessions_open == 0`.
  2. Stealth Compatibility Mode: real UA without `Headless`, contains `Chrome/`, differs from plain session UA; `navigator.webdriver` is still `true`.
  3. Graceful shutdown: supervisor stop closes a live browser session before the engine exits (engine log "browser session closed on shutdown"), no process left.
  4. Obscura session creation → 501 `unsupported` with honest message.
- **Post-run checks:** no `meridian-profile-*` temp directories left; no `meridian-engine` process left; only the user's normal Chrome processes remain.

## 7. Test results
- Rust: `cargo fmt --check` PASS, `cargo clippy -D warnings` PASS, `cargo test` **27 passed** (0 failed).
- Python: **39 passed** (35 unit + 4 real-browser integration), 0 skipped, 0 failed.
- Integration timing: full lifecycle test drives real Chrome launch/navigation/evaluate/DOM/accessibility/screenshot/SSE/close.

## 8. Bugs discovered
1. `tracing` was an unused dependency in `meridian-browser` (clippy warning).
2. Clippy `type_complexity` on the CDP pending-call map.
3. Clippy `incompatible_msrv`: `Ipv6Addr::is_unique_local`/`is_unicast_link_local` require Rust 1.84 (MSRV was 1.80).
4. Screenshot size was 1422×804 instead of 1440×900: `--window-size` includes browser frame in headless mode.
5. Graceful-shutdown race: a spawned task drained and closed sessions while `main` could exit immediately after the HTTP server stopped, killing the close mid-flight; and double `shutdown_all` could skip session cleanup.
6. Supervisor cancelled its output pump before draining final engine log lines.
7. Supervisor used `TerminateProcess` on Windows, which would orphan child Chrome processes of open sessions.

## 9. Bugs fixed
1–2. Removed unused dep; introduced `PendingMap` type alias.
3. Workspace `rust-version` raised to 1.85.
4. Added explicit `Emulation.setDeviceMetricsOverride` (1440×900) per page; screenshot IHDR asserted in integration test.
5–6. Shutdown task now only emits `session.closed` to end SSE streams; `shutdown_all` runs exactly once after the HTTP server returns; supervisor drains output for up to 1 s before cancelling.
7. Supervisor calls authenticated `POST /v1/shutdown` and waits for clean process exit (fallback terminate/kill only if that fails); regression test added.

## 10. Known limitations / Obscura evaluation
| Obscura check | Result |
|---|---|
| Binary installed on this machine | **BLOCKED** — not installed; no package in winget; no verified release/protocol documented during this phase |
| Launch / version | **NOT TESTED** (blocked by above) |
| Navigate / DOM / AX / screenshot / click | **NOT TESTED** (blocked by above) |
| Adapter status | `ObscuraEngine` returns typed `EngineError::Unsupported` (HTTP 501 `unsupported`) with an honest message; `POST /v1/sessions {engine:"obscura"}` verified by integration test; Chromium remains the supported engine |
- No `wait_for_selector`/click/type/scroll primitives yet (Phase 4); navigation waiting uses readyState polling + resource-count quiet period for `network_idle` (approximation, not CDP network idle).
- Stealth mode is compatibility-only (UA override); it does not attempt to defeat any protection.
- Browser launch on Windows uses the GNU-built engine; a fresh Chrome launch takes roughly 0.5–1.5 s.

## 11. Security review findings
- Token auth verified on every new route by tests (sessions, pages, events, shutdown); constant-time comparison preserved.
- SSRF policy enforced engine-side before every navigation; unknown JSON fields rejected; private-host bypass is process-level env only and metadata addresses stay blocked even then.
- Each session uses an isolated temporary profile, deleted on close; no access to the user's real Chrome profile.
- Error messages contain no tokens or secrets; engine logs do not log page content or scripts.
- Local test fixture server exists only inside tests on 127.0.0.1 with a random port.

## 12. Screenshots or logs
- Real screenshot captured during integration test, inspected by PNG signature and IHDR: 1440×900, > 1 KB, saved to the pytest temp dir (not committed).
- Engine logs show `browser session created ... engine=chromium headless=true stealth_compatibility_mode=false`, `navigation completed`, `shutdown requested via /v1/shutdown`, `browser session closed on shutdown`, `meridian-engine stopped`.

## 13. Acceptance criteria checklist (`docs/PHASE_PLAN.md`)
- [x] `BrowserEngine` trait with typed errors (plus URL policy, DOM, accessibility, screenshot, SSE)
- [x] `ChromiumCdpEngine`: launch (Chrome/Edge, isolated temp profile, loopback debugging port), navigate, wait_for_navigation, DOM inspection, accessibility inspection, screenshot (valid PNG), page state, close
- [x] Engine HTTP API + SSE events for sessions/navigate/dom/accessibility/screenshot/state (documented in report §2)
- [x] Python `engine_client` covers endpoints with timeout/error mapping and tests
- [x] Obscura evaluated: **BLOCKED** (not installed) — typed `Unsupported`, Chromium fallback documented (no false pass claimed)
- [x] Stealth flag plumbed (default OFF), logged per session, compatibility-only, never bypasses protections
- [x] URL policy enforced (http/https only; file/javascript/data/credentials/private/loopback/metadata blocked; test allow-list via env only)
- [x] Browser reliability tests pass against real Chromium on local fixture pages; screenshot saved and inspected
- [x] Independent review done; findings fixed; report + status updated

## 14. Final decision
**PASS** — with Obscura evaluation explicitly **BLOCKED / NOT TESTED** (typed `Unsupported`, no false claims). Phase 2 complete.

## 15. Exact next phase and prerequisites
**Next:** Phase 3 — Python Intelligence Layer (planned 2026-12-31).
**Prerequisites:** Phase 2 engine + client (done); `NVIDIA_API_KEY` still missing → live NIM call will be reported **BLOCKED**; all other Phase 3 tests use a local stub transport.
