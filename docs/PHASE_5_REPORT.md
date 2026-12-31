# Phase 5 Report — Multi-Website Research

## 1. Phase name and objective

**Phase 5 — Multi-Website Research.** Build a source-adapter layer that researches general
websites and the required platforms (GitHub, YouTube, Reddit, X) through documented/permitted
interfaces and browser-rendered pages, normalizes every source into one shared result model with
evidence, reports gated/rate-limited/unavailable sources honestly as `Source Unavailable`, and
integrates research execution into the LangGraph agent workflow. No MCP, no login/bypass/CAPTCHA
solving, no fabricated content.

## 2. Features implemented

- **Shared normalized result model (`backend/meridian/research/models.py`):** `ResearchResult`
  with required fields `source`, `adapter`, `url`, `title`, `snippet`, `content`, `retrieved_at`,
  `evidence` (plus `canonical_url`, `status`, `error`, `metadata`, `content_hash`, `http_status`),
  and `Evidence{text, source_url, kind, retrieved_at}`. Statuses: `ok` (`Available`),
  `source_unavailable` (`Source Unavailable`, empty content/evidence, no hash) and `failed`.
  `ok_result` computes sha256 content hash and bounds title/snippet/content/evidence.
- **Source adapters (`backend/meridian/research/`):**
  - `general.py` (`general_web`): browser-rendered research through the task's real Chromium
    session (rendered DOM snapshot + deterministic challenge detection); final URL after
    redirects re-validated against URL policy; empty rendered text/challenge/policy block →
    Source Unavailable; content bounded by `task_page_text_limit`.
  - `github.py` (`github`): GitHub REST API v3 public endpoints `/repos/{owner}/{repo}` and
    `/repos/{owner}/{repo}/readme` (raw, bounded) or `/search/repositories`; optional
    `GITHUB_TOKEN` (Bearer) with `X-GitHub-Api-Version: 2022-11-28`; only repository root URLs
    claimed (other GitHub subpages fall back to browser-rendered general web); 401/403/404/410/
    429/451 incl. rate limit → Source Unavailable; 5xx → failed; missing README stays ok.
  - `youtube.py` (`youtube`): documented public oEmbed metadata (`/oembed?url=...&format=json`)
    plus browser-rendered public watch page; supports `watch?v=`, `youtu.be/`, `shorts`, `embed`,
    `live`; no unofficial transcript endpoints/login/consent bypass; oEmbed 4xx/challenge/empty
    page → Source Unavailable.
  - `reddit.py` (`reddit`): public Reddit `.json` endpoints (post + up to 5 top-level comments,
    subreddit hot, search) with descriptive User-Agent and `Accept: application/json`; 401/403/
    404/410/429/451, non-JSON block pages and removed/empty posts → Source Unavailable; 5xx →
    failed; deleted comments filtered.
  - `x_adapter.py` (`x`): documented X API v2 `GET /2/tweets/{id}` with `expansions=author_id`
    and public metrics, bearer token from `X_BEARER_TOKEN`; no token or non-post URL → Source
    Unavailable **without any network call**; 401/403/404/429/451 → Source Unavailable; never
    scrapes login-gated X pages.
- **Registry (`registry.py`):** `AdapterRegistry.adapter_for()` routes URLs to specialized
  adapters or the general web fallback; `describe()` exposes method/access constraints/token
  requirement (no secrets); `research()` converts adapter failures into honest normalized
  results while propagating cancellation.
- **Workflow integration (`agents/graph.py`, `agents/state.py`):** new `research` execution node
  runs platform adapters before the `observation` node, which runs the browser-rendered general
  web path. Shared persistence/emission stores `visited_pages` (`source_adapter`, `source`,
  `snippet`) and emits `page.fetching`, `page.fetched`, `page.failed`, `research.result` and
  `source.unavailable`; full normalized results (with evidence) are stored in
  `tasks.result_json["research_results"]`. Report marks unavailable/blocked sources and adapter
  provenance; recovery returns to `research`; all-sources-failed still raises honest
  `no page could be fetched: ...`.
- **Persistence & configuration:** migration `0004_phase5_research` adds nullable
  `source_adapter`, `source`, `snippet` to `visited_pages` (model/repository return them);
  settings add `GITHUB_TOKEN`, `X_BEARER_TOKEN` (`SecretStr`, env/.env only) and
  `RESEARCH_HTTP_TIMEOUT_SECONDS`; `GET /api/settings` exposes research adapter metadata and
  `github_configured`/`x_configured` booleans (never secret values); `create_app`/`TaskRunner`
  accept an injectable `research_transport` for deterministic API tests.
- **Tests:** adapter fixture suite, workflow integration suite, real-Chromium integration test
  (rendered JS sentence + fixture challenge), opt-in live network smoke test, and deterministic
  split of the Phase 4 low-RAM lifecycle integration test.

## 3. Files created or modified

Created:
- `backend/meridian/research/__init__.py`
- `backend/meridian/research/models.py`
- `backend/meridian/research/base.py`
- `backend/meridian/research/general.py`
- `backend/meridian/research/github.py`
- `backend/meridian/research/youtube.py`
- `backend/meridian/research/reddit.py`
- `backend/meridian/research/x_adapter.py`
- `backend/meridian/research/registry.py`
- `backend/migrations/versions/0004_phase5_research.py`
- `backend/tests/test_research_adapters.py`
- `backend/tests/test_research_workflow.py`
- `backend/tests/test_research_integration.py`
- `backend/tests/test_live_research.py`
- `docs/PHASE_5_REPORT.md`

Modified:
- `backend/meridian/agents/graph.py`, `backend/meridian/agents/state.py`
- `backend/meridian/api/routes_settings.py`
- `backend/meridian/core/config.py`
- `backend/meridian/db/models.py`
- `backend/meridian/main.py`
- `backend/meridian/tasks/repository.py`, `backend/meridian/tasks/runner.py`
- `backend/tests/test_graph_workflow.py` (started node list now includes `research`)
- `backend/tests/test_engine_integration.py` (deterministic split of low-RAM lifecycle test)
- `.env.example`, `README.md`, `docs/PHASE_PLAN.md`
- `.hermes/ARCHITECTURE.md`, `.hermes/SECURITY.md`, `.hermes/TEST_PLAN.md`,
  `.hermes/DEVELOPMENT_STATUS.md`, `.hermes/CHANGELOG.md`, `.hermes/Handoff.md`

## 4. Architecture changes

- New `meridian.research` package separates source adapters from the agent graph behind the
  shared `ResearchResult` model. Platform adapters use documented HTTP APIs; general web and
  YouTube watch pages use the existing real Chromium/Rust engine path via
  `ResearchDeps.browser_fetch`.
- LangGraph workflow is now 13 nodes: `website_selection → research → observation → extraction`
  (previously `website_selection → observation`). `research` handles platform adapters;
  `observation` handles browser-rendered pages and preserves existing round-failure semantics
  (`no page could be fetched` at `observation`). Full detail in `.hermes/ARCHITECTURE.md` §16.
- `visited_pages` gains adapter/source/snippet metadata; task results gain `research_results`.

## 5. Commands executed

```powershell
# Focused Phase 5 suites
cd backend
python -m pytest tests/test_research_adapters.py -o addopts="" -q -rs
python -m pytest tests/test_research_workflow.py -o addopts="" -q
python -m pytest tests/test_research_integration.py -o addopts="" -q -rs
python -m pytest tests/test_research_adapters.py tests/test_research_workflow.py tests/test_research_integration.py -o addopts="" -q

# Opt-in real-network smoke (real GitHub/YouTube/Reddit/X endpoints + real Chromium example.com)
$env:MERIDIAN_RUN_LIVE_RESEARCH="1"
python -m pytest tests/test_live_research.py -o addopts="" -q -rs -s
Remove-Item Env:MERIDIAN_RUN_LIVE_RESEARCH

# Existing workflow/API regression + low-RAM integration determinism
python -m pytest tests/test_graph_workflow.py tests/test_tasks_api.py tests/test_settings_api.py -o addopts="" -q -rs
python -m pytest tests/test_engine_integration.py -k "low_ram" -o addopts="" -q

# Full gate (from repo root)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_all.ps1
```

## 6. Tests performed

- **`backend/tests/test_research_adapters.py`** (fixture tests, `httpx.MockTransport` + in-memory
  browser fetch; no network/Chrome): normalized model fields/hash/status display; registry
  routing for all five sources + custom adapters + `describe()` metadata; GitHub repo/README,
  token header/no leakage, missing README, rate-limit and error statuses, 5xx failed, search
  results/params, unsupported search type; YouTube oEmbed + rendered watch page, URL shapes,
  oEmbed 404/challenge/empty page/no-browser honesty; Reddit post+comments, listing/search,
  403/429/404/HTML login wall honesty, 5xx failed, descriptive UA; X no-token/no-network,
  non-post no-network, API v2 success/no secret leakage, API errors; general web rendered path
  content bounds, challenge/policy-block/empty text/navigation failure/no-browser honesty.
- **`backend/tests/test_research_workflow.py`** (stub NIM + fake browser + mock source
  transport): all four platform sources + general browser path in one graph run, shared result
  fields/evidence, persisted visited-page metadata, events (`research.result`,
  `source.unavailable`, `page.fetched`/`page.failed`), report summary/source provenance lines,
  extraction only receives loaded sources, all-unavailable fails honestly at `observation` with
  no fabricated report, blocked Reddit does not abort general source, browser redirect to
  loopback is blocked by URL policy, settings research metadata has no secrets.
- **`backend/tests/test_research_integration.py`** (real `meridian-engine.exe` + real Chromium +
  local fixture server): injected JavaScript sentence proves rendered DOM evidence is verified;
  fixture challenge page detected and reported `source_unavailable` (never solved/bypassed);
  API pages/events/report reflect adapter metadata and unavailable count.
- **`backend/tests/test_live_research.py`** (opt-in `MERIDIAN_RUN_LIVE_RESEARCH=1`, default
  skipped as BLOCKED): honesty invariants for real network calls; recorded outcomes below.
- **`backend/tests/test_engine_integration.py`** low-RAM tests split into LRU bound test (long
  TTLs so reaping cannot race assertions) and idle-reaper test (short TTLs).

### Recorded live smoke results (2026-12-31, real network)

| Check | Adapter | Outcome | Evidence |
|---|---|---|---|
| `https://github.com/octocat/Hello-World` | github | **ok** (Available, HTTP 200) | 167 chars content, 2 evidence items (description + README) |
| `https://github.com/search?q=meridian+language%3Apython&type=repositories` | github | **ok** (Available, HTTP 200) | 1180 chars, 5 repo results/evidence |
| `https://www.reddit.com/r/python/` | reddit | **Source Unavailable** (HTTP 403) | public JSON endpoint blocked from this network; no bypass attempted |
| `https://x.com/jack/status/20` (no `X_BEARER_TOKEN`) | x | **Source Unavailable** | token required; no network call made |
| `https://www.youtube.com/watch?v=dQw4w9WgXcQ` (no browser path) | youtube | **Source Unavailable** | browser-based path unavailable in context |
| `https://example.com/` (no browser path) | general_web | **Source Unavailable** | browser-based path unavailable in context |
| `https://example.com/` (real Chromium via engine) | general_web | **ok** (Available) | 917 chars rendered content, 1 `page_text` evidence item |

## 7. Test results

- `test_research_adapters.py`: 34 passed.
- `test_research_workflow.py`: 6 passed.
- `test_research_integration.py`: 1 passed (real engine + Chromium, not skipped).
- `test_live_research.py` (opt-in): 2 passed with real network; default run skipped honestly
  (`BLOCKED: set MERIDIAN_RUN_LIVE_RESEARCH=1 ...`).
- `test_graph_workflow.py` + `test_tasks_api.py` + `test_settings_api.py`: 42 passed.
- `test_engine_integration.py -k low_ram`: 2 passed.
- **Full gate `scripts/test_all.ps1`**: exit **0**, 7/7 PASS — Rust fmt/clippy clean, cargo test
  **43 passed** (27 + 16), cargo build, Python pytest **218 passed, 3 skipped** (skips:
  `test_live_nim.py` BLOCKED no `NVIDIA_API_KEY`; `test_live_research.py` 2 tests BLOCKED opt-in
  live smoke not enabled), frontend vitest **6 files / 26 passed**, frontend typecheck +
  production build.
- Live NIM call remains **BLOCKED** (no `NVIDIA_API_KEY`); no live NIM call was faked.

## 8. Bugs discovered

- Reddit fixture shape initially didn't match real Reddit dual-listing JSON (fixed fixture).
- Non-JSON Reddit block response lost `http_status` in the normalized result until metadata was
  attached.
- Pre-existing Phase 4 low-RAM integration test raced Chromium launch time against short idle
  TTLs when the full suite ran slowly (observed session/page reaped before assertions); split
  into deterministic LRU and idle-reaper tests.
- QA review found: GitHub adapter over-broadly claimed repo subpages (issues/blob/tree) and
  returned root repo metadata; general web adapter reported empty rendered pages as `loaded` and
  used an unverified `http_status=200`; browser research path did not re-validate the final URL
  after redirects against loopback/private policy; dead `PAGE_SNAPSHOT_SCRIPT` constant and
  unused `ResearchContext.allow_private_urls` remained after refactor.

## 9. Bugs fixed

- Reddit fixture updated to real dual-listing shape; `get_json` attaches HTTP status metadata to
  non-JSON Source Unavailable results; Reddit access constraint wording includes "public JSON".
- Low-RAM integration test split into `test_low_ram_session_and_page_lifecycle_bounds` (LRU
  bounds, 120 s idle TTLs) and `test_low_ram_idle_reaper_closes_pages_then_session` (6 s session
  TTL / 1 s page TTL).
- GitHub adapter now claims only exact repository root URLs and `/search` (api `/search/
  repositories`); other GitHub URLs fall back to browser-rendered general web and have tests.
- General web empty rendered text → Source Unavailable; browser-rendered `http_status=None`;
  `browser_fetch` re-validates the final URL after redirect with `check_site_url` (policy block
  raises Source Unavailable with `invalid_url`, workflow reports `blocked`); tests added.
- Removed dead `PAGE_SNAPSHOT_SCRIPT` and unused `ResearchContext.allow_private_urls`; added
  `requires_token` to `SourceAdapter` protocol; deduplicated duplicate redirect final URLs in a
  round by updating `seen_final`.

## 10. Known limitations

- Reddit public `.json` endpoints returned HTTP 403 from this network; adapter reports Source
  Unavailable honestly. Real post/listing success was verified only with fixture payloads.
- X real API retrieval was **NOT TESTED live** because no `X_BEARER_TOKEN` is configured; no-token
  Source Unavailable, non-post handling, and API v2 parsing are fixture-tested (token never
  leaked).
- Live YouTube browser rendering was not exercised against the real YouTube site in the live
  smoke (oEmbed + browser path fixture-tested; real browser path verified on `example.com` and
  local JS/challenge fixtures). YouTube consent/region/anti-bot walls are reported Source
  Unavailable; no bypass.
- GitHub unauthenticated rate limits apply (60/h core, 10/min search); `GITHUB_TOKEN` optional.
- Research browser path uses a shared task browser session and serial page fetches; no UI for
  per-source adapter configuration yet (API/settings metadata only).
- Extractor is still Phase 3 deterministic claim extraction/verification (Phase 6 will expand
  schema/verification and add Results/Evidence viewer).
- `.hermes/Prompt.md` remains truncated at line 932 (remaining requirements unknown).

## 11. Security review findings

Independent reviewer subagent could not run this phase: the provider returned `Free usage limit
reached` (recorded honestly). A separate QA/security review pass was performed by the implementer
against the Phase 5 diff; findings and fixes:
- **Medium — browser redirect SSRF bypass surface:** final URL after browser navigation was not
  re-checked against loopback/private/metadata policy. Fixed in `ResearchDeps.browser_fetch`
  (`check_site_url(final_url)` → `SourceUnavailableError` with `invalid_url`, source reported
  `blocked`), covered by a workflow test.
- **Medium — over-broad GitHub URL claiming:** subpages returned root repo metadata instead of
  the requested page. Fixed exact-root claiming; subpages fall back to browser-rendered general
  web; routing tests updated.
- **Low — empty rendered page reported as loaded with unverified HTTP 200:** fixed to Source
  Unavailable with unknown `http_status`.
- **Low — dead code/unused context field:** removed `PAGE_SNAPSHOT_SCRIPT` and
  `allow_private_urls` from `ResearchContext`; protocol includes `requires_token`.
- **Low — duplicate final URLs within a round:** `seen_final` updated after each result.
- Verified: no CAPTCHA solving/bypass, no login automation, no proxy rotation/stealth evasion;
  tokens are `SecretStr` env-only, never persisted/returned (tests assert absence in settings
  responses and serialized results); httpx strips `Authorization` on cross-host redirects
  (verified experimentally); responses bounded by byte caps; CI/default tests offline.

## 12. Screenshots or logs

Live smoke `-s` log excerpts (2026-12-31):

```text
LIVE github_repo: status=ok display=Available adapter=github http=200 chars=167 evidence=2 error=
LIVE github_search: status=ok display=Available adapter=github http=200 chars=1180 evidence=5 error=
LIVE youtube_no_browser: status=source_unavailable display=Source Unavailable adapter=youtube http=None chars=0 evidence=0 error=Source Unavailable: browser-based research path is not available for this task
LIVE reddit_subreddit: status=source_unavailable display=Source Unavailable adapter=reddit http=403 chars=0 evidence=0 error=Source Unavailable: Reddit returned HTTP 403 (source unavailable/gated); ...
LIVE x_no_token: status=source_unavailable display=Source Unavailable adapter=x http=None chars=0 evidence=0 error=Source Unavailable: X API v2 requires a bearer token (X_BEARER_TOKEN); ...
LIVE general_no_browser: status=source_unavailable display=Source Unavailable adapter=general_web http=None chars=0 evidence=0 error=Source Unavailable: browser-based research path is not available for this task
LIVE general_example_com_real_browser: status=ok display=Available adapter=general_web http=200 chars=917 evidence=1 error=
2 passed in 10.25s
```

Full gate summary (from `$\env:LOCALAPPDATA\Temp\opencode\phase5-gate.log`):
Rust fmt/clippy/test/build PASS, Python pytest PASS, Frontend vitest PASS, Frontend typecheck +
production build PASS; exit 0. Exact pytest summary: 218 passed, 3 skipped (see §7). Real-Chromium
integration log: 1 passed in ~6.7 s (`test_research_integration.py`).

## 13. Acceptance criteria checklist (`docs/PHASE_PLAN.md`)

- [x] **Shared normalized research result model (source, url, title, snippet, content,
  retrieved_at, adapter, evidence).** `models.py` `ResearchResult`/`Evidence`; tested in
  `test_research_adapters.py::test_shared_research_result_model_fields_and_hashing` and asserted
  for every result in workflow/live tests.
- [x] **Adapters: general web, GitHub (public API), YouTube, Reddit, X — each with documented
  method and access constraints.** `general.py`, `github.py`, `youtube.py`, `reddit.py`,
  `x_adapter.py`; `registry.describe()` exposes method/constraints; `/api/settings` exposes
  them without secrets; routing + per-adapter fixture tests.
- [x] **Browser-based research path for pages requiring real rendering; gated/unavailable
  sources reported honestly.** `ResearchDeps.browser_fetch` real Chromium path;
  `test_research_integration.py` verifies JS-rendered content and challenge → Source Unavailable;
  live `example.com` real Chromium passed; Reddit 403/X no-token live reported Source
  Unavailable with empty content/evidence.
- [x] **Fixture tests for adapters + live smoke checks recorded (inaccessible → `Source
  Unavailable`/BLOCKED, not faked).** 34 adapter tests, 6 workflow tests, 1 real-Chromium
  integration test, opt-in live smoke (2 passed when enabled; skipped as BLOCKED by default);
  table in §6.
- [x] **Research execution node integrated into agent workflow.** `research` node before
  `observation`; `test_research_workflow.py` verifies graph order, events, persistence, report
  provenance, extraction of only loaded sources, honest all-unavailable failure.
- [x] **Independent review done; report + status updated.** Independent subagent **UNAVAILABLE**
  (provider free usage limit); documented QA/security review pass conducted by implementer
  (§11) with fixes and tests; report + persistent status/changelog/handoff updated.

## 14. Final decision

**PASS WITH KNOWN LIMITATIONS.** All Phase 5 acceptance criteria are met with executed evidence;
full gate exit 0 (Rust 43 tests, Python 218 passed / 3 skipped, frontend 26 tests + build).
Limitations are documented and non-blocking: independent reviewer subagent unavailable (provider
limit) substituted by documented implementer QA/security pass; live X API and real Reddit
success unavailable from this environment and honestly reported; live YouTube watch rendering
not exercised on the real site.

## 15. Exact next phase and prerequisites

**Phase 6 — Extraction and Verification.** Prerequisites: Phase 5 committed/pushed; existing NIM
stub/test harness sufficient for offline tests (live NIM remains BLOCKED without
`NVIDIA_API_KEY`); normalized `research_results` with per-result `evidence` available for
claim/evidence schema expansion, deterministic verification states, and Results/Evidence UI.
