# Phase 6 Report — Extraction and Verification

## 1. Phase name and objective

**Phase 6 — Extraction and Verification.** Replace the fixed claim extractor with an
LLM-generated task-specific extraction schema (Pydantic + JSON Schema, never hardcoded per task),
extract structured records and claims with complete provenance (value, source URL, supporting
evidence text, retrieved_at, extraction method, verification status, confidence/uncertainty),
and verify every claim with a deterministic evidence engine producing exactly six states:
**Verified, Partially Verified, Conflicting Evidence, Unverified, Source Unavailable, Extraction
Failed**. Verification must be based on evidence checks against fetched page text, never on LLM
assertion or confidence. Deliver real Results and Evidence Viewer UI pages, report generation from
verified/attributed data only, unit tests for every state (including that LLM assertion alone can
never yield Verified), independent review, and updated documentation.

## 2. Features implemented

- **LLM-generated task-specific schema (`backend/meridian/extraction/`):**
  - New NIM purpose `"schema"` (system prompt marked as schema generation node) takes the user
    prompt, refined question and key questions inside one `<untrusted_content>` envelope and
    returns `TaskSchemaOut`: `name`, `description`, `identifier_field`, and 1–12 unique
    snake_case `fields` (`name`, `description`, `type`, `required`). Allowed types: `string`,
    `url`, `date`, `number`, `integer`, `boolean`, `list_string`; reserved field names
    (`id`, `source_url`, `quote`, etc.) rejected; field/identifier consistency validated.
  - `extraction/schema.py` materialises the generated schema into a dynamic Pydantic record
    model (`extra="forbid"`, strict types, optional fields nullable) and a persistable payload
    with `task_schema`, `json_schema`, `generator="llm"`, `generated_at`.
  - Schema is generated once per task, persisted in `tasks.output_schema_json` (task API,
    state, result, `/results`), and included in the extraction prompt. No per-task schema is
    hardcoded in production code.
  - Schema generation failure is honest: `schema.failed` event, `Extraction Failed`
    placeholder claims/records per loaded page, task fails with no verified findings (no crash,
    no fabricated output).
- **Structured extraction pipeline:**
  - Extraction prompt now requires `{"records":[{"values": {field: value}, "evidence":
    [{"field", "quote", "confidence"}]}]}` validated against the generated schema JSON.
  - `ExtractionOut` / `ExtractedRecord` / `ExtractedEvidence` strict models (extra forbid,
    confidence 0–1); each record's `values` validated against the dynamic Pydantic model.
  - `build_records_and_claims` normalises each record (id, entity from identifier field,
    source URL pinned to the fetched page, source title/adapter, retrieved_at) and emits claims
    carrying `field`, `value`, `entity`, `claim`, `quote`/`evidence_text`, `source_url`,
    `retrieved_at`, `method`/`extraction_method`, `confidence`, `uncertainty`, plus
    `value_without_evidence` claims for values missing evidence and `missing_field_check`
    entries. Invalid records/LLM failures create honest `Extraction Failed` placeholders and
    emit `extraction.failed` (never silently dropped, never Verified).
- **Deterministic verification engine (`backend/meridian/verification/`):**
  - Pure `verify_extraction()` over claims, records, generated schema, visited pages, clock and
    thresholds (`VERIFICATION_MAX_AGE_DAYS`, `VERIFICATION_MIN_CONFIDENCE`, fixture URL policy
    override).
  - Checks: **URL validation** (valid http/https and public-host policy), **source availability
    tracking** (fetched loaded page with readable text; failed/blocked/source_unavailable pages
    tracked and reported), **evidence-to-claim association** (field present in latter schema,
    quote present and meaningful 12–2000 normalised chars, value/quote association), **verbatim
    quote containment** in fetched page text (normalised whitespace/case), **value quality**
    (URL/date/number/boolean/list type checks), **freshness** (retrieved_at within max age),
    **confidence threshold** (downgrade-only), **duplicate detection** (source+entity+field+
    value+quote signature; duplicates flagged, unique counts), **cross-source comparison**
    (corroboration by distinct sources; contradictory normalised values for same entity+field
    → all involved claims `Conflicting Evidence` with `conflicts_with` and `conflicts` entry),
    **schema validation**, **missing-field detection** (synthetic Unverified missing-field
    claims + record `missing_fields`), and **extraction quality** (normalised non-empty values,
    quote bounds, alphanumeric content).
  - Exact statuses and labels: `verified` → **Verified**, `partially_verified` → **Partially
    Verified**, `conflicting_evidence` → **Conflicting Evidence**, `unverified` → **Unverified**,
    `source_unavailable` → **Source Unavailable**, `extraction_failed` → **Extraction Failed**.
    `Verified` requires all required deterministic checks; stale retrieval or low confidence
    downgrades to `Partially Verified`; failed evidence/short/non-verbatim quote/invalid URL/
    unfetched page/unknown field/bad value → `Unverified`; unavailable/blocked page →
    `Source Unavailable` (synthetic claim+record added for unclaimed unavailable pages);
    schema/validation/LLM failure → `Extraction Failed`. LLM confidence 1.0 on a fabricated
    quote remains `Unverified`.
  - Record aggregation yields record `status`/`display_status`/`reason`/`field_statuses`/
    `field_claims`/`missing_fields`; verification summary counts claims/records per state,
    duplicates, conflicts, unavailable sources, extraction failures.
- **Workflow integration (`agents/graph.py`, `agents/state.py`):**
  - New schema generation step in extraction node (emits `schema.generated`/`schema.failed`),
    per-page extraction against the dynamic schema, validation and claim construction, events
    `extraction.failed` and `claims.extracted`.
  - Verification node delegates to `verify_extraction`, stores enriched `verifications`,
    `result_records`, `verification_summary`, `unavailable_sources`, `duplicates`, `conflicts`,
    emits `claims.verified` with all state counts.
  - Report node produces markdown from verified, attributed findings only (value, source URL,
    retrieved_at, confidence/uncertainty, method) plus schema name, verification-state summary,
    optional verified-records table, separate unverified-claims section (excluded from
    findings), source provenance/retrieved_at, unavailable sources, duplicates/conflicts,
    limitations (including "the LLM is never the basis for verification"). Result JSON stores
    schema, records, summary, unavailable sources, duplicates, conflicts, enriched claims,
    sources with retrieved_at.
  - Retry (`reset_task_for_retry`) clears `output_schema_json` so the schema is regenerated;
    state extended with `output_schema`, `records`, `result_records`, `verification_summary`,
    `unavailable_sources`, `duplicates`, `conflicts`.
- **Results + Evidence APIs (`api/routes_tasks.py`):**
  - `GET /api/tasks/{task_id}/results`: task_id, status, question, generated_at, schema,
    records, verification_summary, report_markdown, verified_count, unverified_count, error;
    safe empty defaults for unrun tasks; 404 `task_not_found` for unknown tasks.
  - `GET /api/tasks/{task_id}/evidence`: claims, records, sources, pages,
    unavailable_sources, duplicates, conflicts, research_results, verification_summary,
    report_markdown; 404 `task_not_found`.
- **Frontend Results + Evidence Viewer (`frontend/`):**
  - `ResultsPage`: task picker (shared selected-task state), refresh, status pill, task summary
    (question/generated/ID/error, verified/unverified counts, all six state badges, record
    counts, duplicates/conflicts/unavailable/extraction-failure counts), task-specific schema
    card with field table and working JSON Schema toggle, dynamic-column extracted records
    table (schema fields drive columns, per-field verification pills, missing fields, source
    link, retrieved_at), report markdown viewer with working Markdown download, navigation to
    Evidence Viewer. Honest empty states when schema generation failed or no records/report.
  - `EvidencePage`: task picker, refresh, verification overview counts, status filter + free-text
    search over claims, claim cards with extracted value/entity/record, status badge, claim
    text, quote block, source URL link, source title/adapter, retrieved time, extraction and
    verification method, model confidence (labelled "not proof") + uncertainty, corroboration,
    duplicate/conflicts markers, reason, expandable deterministic check table; conflicts table,
    duplicates table, sources table with availability status/error, unavailable/blocked sources
    table, visited pages table; honest empty states and errors.
  - `VerificationBits` shared labels/tone/value formatting; App routes wired to real pages;
    sidebar footer updated to Phase 6.
- **Config & docs:** `VERIFICATION_MAX_AGE_DAYS=30` (1–3650),
  `VERIFICATION_MIN_CONFIDENCE=0.5` (0–1), documented in `.env.example`/README.

## 3. Files created or modified

Created:
- `backend/meridian/extraction/__init__.py`
- `backend/meridian/extraction/models.py`
- `backend/meridian/extraction/schema.py`
- `backend/meridian/extraction/pipeline.py`
- `backend/meridian/extraction/text.py`
- `backend/meridian/verification/__init__.py`
- `backend/meridian/verification/engine.py`
- `backend/tests/test_verification_engine.py`
- `backend/tests/test_extraction_verification.py`
- `frontend/src/components/VerificationBits.tsx`
- `frontend/src/pages/ResultsPage.tsx`
- `frontend/src/pages/ResultsPage.test.tsx`
- `frontend/src/pages/EvidencePage.tsx`
- `frontend/src/pages/EvidencePage.test.tsx`
- `docs/PHASE_6_REPORT.md`

Modified:
- `backend/meridian/agents/graph.py`, `backend/meridian/agents/state.py`
- `backend/meridian/ai/prompts.py`, `backend/meridian/ai/schemas.py`
- `backend/meridian/api/routes_tasks.py`
- `backend/meridian/core/config.py`, `backend/meridian/tasks/repository.py`
- `backend/tests/fakes.py`, `test_prompts_and_schemas.py`, `test_graph_workflow.py`,
  `test_tasks_api.py`, `test_tasks_integration.py`, `test_research_workflow.py`,
  `test_research_integration.py`
- `frontend/src/App.tsx`, `frontend/src/App.test.tsx`, `frontend/src/api/client.ts`,
  `frontend/src/styles/app.css`, `frontend/src/test/fixtures.ts`
- `.env.example`, `README.md`, `docs/PHASE_PLAN.md`
- `.hermes/ARCHITECTURE.md`, `.hermes/SECURITY.md`, `.hermes/TEST_PLAN.md`,
  `.hermes/DEVELOPMENT_STATUS.md`, `.hermes/CHANGELOG.md`, `.hermes/Handoff.md`

## 4. Architecture changes

- New `meridian.extraction` package separates schema validation/materialisation from prompts and
  the graph; new `meridian.verification` package holds a pure, deterministic verification engine
  with no LLM or network access.
- Extraction becomes two NIM calls on first run: `schema` (task-specific schema generation) then
  `extract` (per loaded page, prompt includes schema JSON). Both prompts keep static system
  instructions and wrap untrusted fetched content/schema data in a single `<untrusted_content>`
  envelope; the schema LLM call uses purpose `schema` and is recorded in `llm_calls` metadata.
- Verification is decoupled from generation: claims carry all provenance, and
  `verify_extraction()` computes checks from fetched page text and schema; graph verification
  node and report node only consume its output. LLM confidence is metadata and a downgrade-only
  check.
- Task results gain `schema`, `records`, `verification_summary`, `unavailable_sources`,
  `duplicates`, `conflicts`; APIs `/results` and `/evidence` expose structured data for the two
  new frontend pages. `tasks.output_schema_json` persists the generated schema (cleared on
  retry). Detail in `.hermes/ARCHITECTURE.md` §17.

## 5. Commands executed

```powershell
# Focused Phase 6 backend tests
cd backend
python -m pytest -o addopts="" -q tests/test_verification_engine.py --no-header
python -m pytest -o addopts="" -q tests/test_extraction_verification.py --no-header
python -m pytest -o addopts="" -q tests/test_prompts_and_schemas.py tests/test_graph_workflow.py --no-header
python -m pytest -o addopts="" -q tests/test_tasks_api.py --no-header
python -m pytest -o addopts="" -q tests/test_research_workflow.py tests/test_tasks_integration.py tests/test_research_integration.py --no-header
python -m pytest -o addopts="" -q tests/test_verification_engine.py tests/test_extraction_verification.py tests/test_prompts_and_schemas.py tests/test_graph_workflow.py tests/test_tasks_api.py tests/test_research_workflow.py tests/test_tasks_integration.py --no-header

# Full backend suite
python -m pytest -o addopts="" -q -rs

# Frontend
cd ..\frontend
cmd /c "npm test -- --run"
cmd /c "npm run build"

# Full gate (from repo root)
cd ..
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_all.ps1 *> "$env:LOCALAPPDATA\Temp\opencode\phase6-gate.log"
```

## 6. Tests performed

- **`backend/tests/test_verification_engine.py`** (19 tests, no network/LLM):
  - dynamic schema materialisation: generated Pydantic model validates typed values, rejects
    extra fields (`additionalProperties: false`), wrong types and bool-as-integer; JSON Schema
    required fields; payload round-trip; corrupt persisted schema returns `None`.
  - exact six status constants and labels.
  - verified path: all deterministic checks pass and every evidence metadata field present
    (value, source URL, quote/evidence_text, retrieved_at, extraction method, verification
    method, confidence, uncertainty, status); five verified field claims.
  - LLM assertion/confidence alone never Verified: confidence 1.0 with fabricated quote →
    Unverified; verified quote without value evidence association → Unverified with record
    Partially Verified.
  - Partially Verified: stale retrieval (> max age) freshness check fails; future retrieval
    timestamp fails freshness (with small clock-skew allowance); low confidence downgrade-only
    (high-confidence sibling field still Verified).
  - missing required field in extraction output retains present fields → `missing_fields`,
    record Partially Verified, missing field Unverified with `missing_field_check` method;
    wrong-typed record value → Extraction Failed placeholder.
  - cross-source conflict (42 vs 99) → `Conflicting Evidence` on all involved claims/records,
    conflict entry `kind="cross_source"`, `source_count=2`, `detail`; same-source disagreement
    (42 vs 43 from one page) → `kind="same_source"`, `source_count=1`, reason states same source
    (never "sources disagree"); cross-source corroboration counts distinct sources.
  - duplicate detection marks duplicate/duplicate_of and verified count counts unique claims;
    duplicate payload includes `id`, `claim_id`, `entity`, `field`, `source_url`,
    `duplicate_of`; summary unique verified matches `verified_count`.
  - Unverified reasons: non-verbatim quote, too-short quote, field not in schema, invalid URL
    value, invalid date value (shape and calendar-invalid `2024-99-99`), unfetched page (URL
    valid but source not fetched).
  - URL policy: loopback source URL rejected unless fixture override enabled; invalid URL
    rejected; synthetic unavailable-source claims validate their URL uniformly.
  - Source Unavailable: claim pinned to unavailable page; synthetic claim+record for unclaimed
    unavailable/blocked pages; parametrized unavailable/blocked/failed statuses.
  - Extraction Failed: dynamic schema validation failure, LLM failure placeholder, missing
    schema (`schema=None`) — all never Verified.
- **`backend/tests/test_extraction_verification.py`** (6 tests, stub NIM + fake browser):
  custom LLM-generated book schema (string/number/boolean/url/date/list_string) drives
  extraction; purpose sequence `intent, plan, risk, sites, schema, extract`; schema prompt
  marker and schema JSON in extraction prompt inside untrusted envelope; result contract
  (schema generator llm, JSON Schema properties, typed records, field statuses, summary,
  report schema/verified records/source); `/results` and `/evidence` payloads incl. provenance
  and no API key leakage; cross-source price conflict (10 vs 12) fails task with all price
  claims Conflicting Evidence, conflict entry, no promotion into verified findings; schema
  generation failure and schema validation failure → Extraction Failed with events; unavailable
  source tracked in claims/records/evidence/results; 404s for unknown task on both endpoints.
- **`backend/tests/test_prompts_and_schemas.py`** (17 tests): schema/extraction prompts static
  system + untrusted envelope, TaskSchemaOut/ExtractionOut validation rules (duplicate/reserved
  field names, Pydantic-reserved names such as `model_config`/`model_dump`/`schema`/`json`/
  `dict` rejected, field count limits, identifier requirement, extra forbid, confidence bounds).
- **Updated existing suites:** `test_graph_workflow.py` (20), `test_tasks_api.py` (18),
  `test_tasks_integration.py` (2), `test_research_workflow.py` (6),
  `test_research_integration.py` (real engine + Chromium) updated for generated schema and
  records extraction shape; `fakes.py` NimStub supports `schema` purpose with default
  `fixture_finding` schema.
- **Frontend:** `ResultsPage.test.tsx` (4 tests: dynamic schema columns/values/statuses,
  summary badges, JSON Schema toggle, report download, refresh, navigation, schema-failure
  empty state, backend error); `EvidencePage.test.tsx` (3 tests: provenance/quote/source
  link/retrieved/method/confidence/uncertainty/checks, status + search filtering, sources and
  unavailable/visited pages, refresh, navigation, conflicts + duplicates, backend error);
  `App.test.tsx` updated for real Results/Evidence routes and Voice placeholder.

## 7. Test results

- `test_verification_engine.py`: 19 passed.
- `test_extraction_verification.py`: 6 passed.
- Focused Phase 6 engine/schema suites (verification engine, extraction verification,
  prompts/schemas): 42 passed; focused Phase 6 + updated suites before the 2 review-added
  verification tests: 86 passed; full suite after review fixes: 245 passed.
- **Full gate `scripts/test_all.ps1`**: exit **0**, 7/7 PASS — Rust fmt/clippy clean, cargo test
  **43 passed**, cargo build, Python pytest **245 passed, 3 skipped** (skips: `test_live_nim.py`
  BLOCKED no `NVIDIA_API_KEY`; `test_live_research.py` 2 tests BLOCKED opt-in live research not
  enabled), frontend vitest **8 files / 34 passed**, frontend typecheck + production build.
- Existing real-Chromium integration tests (`test_research_integration.py`,
  `test_engine_integration.py`, interaction tests) passed in the full suite.
- Live NIM calls remain **BLOCKED** (no `NVIDIA_API_KEY`); no live NIM call was faked.

## 8. Bugs discovered

- Engine `verify_extraction(None schema)` originally assumed the schema always existed, which
  would crash on schema-generation failure; fixed to handle missing schema as `Extraction Failed`
  across claims, records and value-quality checks.
- `number` schema type accepted `StrictFloat | StrictInt`; ordering adjusted so integer values
  validate consistently as numbers alongside floats.
- Graph emitted `extraction.failed` only for malformed LLM output, not for per-record dynamic
  schema validation failures or schema-generation failures; added honest per-record and
  schema-failure `extraction.failed` events.
- Independent review found 6 Should-fix issues (see §11): Pydantic-reserved schema field names
  could crash extraction, same-source disagreement was labelled cross-source conflict,
  duplicate/conflict payload keys mismatched the UI contract, missing required fields discarded
  the whole record, EvidencePage crashed on pre-Phase-6 claims, synthetic unavailable claim
  hardcoded `url_valid: True`; plus nits (unique verified count inconsistency, future timestamps
  passing freshness, shape-only date validation).

## 9. Bugs fixed

- `verify_extraction` tolerates `schema=None` (all claims/records `Extraction Failed`, no
  crash, no Verified); test covers schema-missing path.
- `schema.py` number type accepts strict int or float in a deterministic order; tests prove
  typed validation rejects string/bool.
- Graph now emits `extraction.failed` for schema validation failures and schema-generation
  failures, matching result placeholders; tests assert events.
- Review fixes:
  - `PYDANTIC_RESERVED_NAMES` + `model_*` prefix rejected by `_check_name` (applies to fields and
    identifier field), so generated schemas are always materialisable as a Pydantic model.
  - `record_model_for(..., relaxed_required=True)` + `build_records_and_claims` keep present
    values when required fields are missing, enabling workflow missing-field detection; wrong
    types/extra keys still produce honest `Extraction Failed`.
  - `verify_extraction` conflict entries now carry `detail`, `kind` (`cross_source`/`same_source`)
    and `source_count`; reasons distinguish same-source contradictions from cross-source
    disagreement; duplicates include `id`/`entity`; synthetic unavailable claims run URL
    validation; future retrieval timestamps fail freshness (>5 min skew rejected); ISO dates
    calendar-validated via `datetime.strptime`.
  - Summary/report/results count unique (non-duplicate) verified claims consistently; report
    verified list excludes duplicates.
  - `EvidencePage` guards `conflicts_with`/`corroboration_count`/`confidence` for legacy claims;
    frontend build + tests re-run.

## 10. Known limitations

- Live NVIDIA NIM calls remain **BLOCKED** without `NVIDIA_API_KEY`; schema generation and
  extraction were verified with the local deterministic NIM stub transport, not a live model.
  Real-model schema quality/variability is therefore **NOT TESTED live**.
- Real-model behavior for unusual schemas/records depends on the prompt contract; dynamic model
  validation and honest Extraction Failed paths are tested, but no live NIM output was observed.
- Verification evidence check relies on normalised verbatim quote containment in fetched page
  text with a 12-character minimum; paraphrased evidence is Unverified by design (strict
  evidence-first policy). Freshness checks use page retrieval timestamps; conflicting-value
  comparison uses normalised string/JSON values and distinct source URLs.
- Cross-source conflict detection groups by identifier entity + field; records with different
  identifier formatting that normalise differently may not be grouped (normalisation covers
  case/whitespace).
- Only claims from loaded fetched pages enter the verified report; pages with blocked/unavailable
  status remain Source Unavailable and are not bypassed.
- `VERIFICATION_MAX_AGE_DAYS`/`VERIFICATION_MIN_CONFIDENCE` configurable via env only; no UI
  control yet.
- `.hermes/Prompt.md` remains truncated at line 932 (remaining requirements unknown).
- Prior known platform limitations remain: Reddit public JSON HTTP 403 from this network; X
  live API needs `X_BEARER_TOKEN`; real YouTube watch-page rendering not exercised live; real
  third-party CAPTCHA pages NOT TESTED (local fixture only; no solving/bypass code).

## 11. Security review findings

**Independent reviewer subagent (completed):** 0 Blocking, 6 Should-fix, 5 Nits.
- All 6 Should-fix findings were fixed and covered by tests:
  1. Pydantic-reserved schema field names rejected at validation time.
  2. Same-source disagreement no longer labelled cross-source; conflicts expose `kind` and
     `source_count`.
  3. Duplicate/conflict API payload aligned with UI (`id`/`entity`, `detail`) and tested with
     real engine output.
  4. Missing required fields retain present fields and reach missing-field verification in the
     workflow (unit test through pipeline + engine).
  5. EvidencePage guards legacy persisted claims.
  6. Synthetic unavailable claim URL validated with the same policy as other claims.
- Nits addressed: unique-claim verified counts consistent across summary/report/results;
  future timestamps fail freshness; ISO dates calendar-validated. Remaining documented note:
  extracted `url`-typed values are validated for syntax (data values), not public-host policy.
- Reviewer confirmed: backend tests pass, all six states exercised, deterministic checks prevent
  LLM confidence/assertions from yielding Verified, no CAPTCHA-bypass paths, no secret exposure.

Implementer QA/security self-review:
- Verified deterministic verification cannot be satisfied by LLM assertion/confidence:
  confidence ≥1 with fabricated quote test → Unverified; verified requires URL policy,
  fetched loaded page, schema field, meaningful verbatim quote, value quality, freshness and
  confidence checks. (No finding.)
- Verified prompt-injection containment: schema and extraction prompts keep static system
  messages and single `<untrusted_content>` envelope for user prompt/fetched text/schema; tests
  assert containment. (No finding.)
- Verified secrets: `/results` and `/evidence` responses contain no API key; tests assert
  `TEST_API_KEY` absence in serialized payloads. (No finding.)
- Verified no bypass logic introduced: unavailable/blocked pages are reported `Source
  Unavailable`, never retried with circumvention; URL policy applies to claim source URLs.
  (No finding.)
- Fixed during implementation: missing-schema crash, `extraction.failed` event gaps,
  number-type validation ordering, frontend test timing/download robustness. Details in §8–§9.

## 12. Screenshots or logs

Full gate log (`%LOCALAPPDATA%\Temp\opencode\phase6-gate.log`) summary:

```text
Rust: cargo fmt --check                    PASS
Rust: cargo clippy                         PASS
Rust: cargo test                           PASS
Rust: cargo build (engine binary)          PASS
Python: pytest                             PASS
Frontend: vitest                           PASS
Frontend: typecheck + production build     PASS
```

Exact pytest tail: `245 passed, 3 skipped` (skips: `test_live_nim.py` BLOCKED no
`NVIDIA_API_KEY`; `test_live_research.py` 2 BLOCKED opt-in live smoke). Vitest: `Test Files 8
passed (8), Tests 34 passed (34)`. Frontend build: `tsc --noEmit && vite build` succeeded
(31 modules, `dist/assets/index-Bv1XZjB6.js`). Screenshot capture: not performed; UI behavior is
verified through component tests with real API-shaped fixture data and the production
typecheck/build (no fake controls; all visible controls exercised by tests).

## 13. Acceptance criteria checklist (`docs/PHASE_PLAN.md`)

- [x] **LLM-generated task-specific extraction schema (Pydantic/JSON Schema) — no hardcoded
  per-task schema.** Implemented via dedicated `schema` NIM purpose + `TaskSchemaOut`,
  materialised with dynamic Pydantic model/JSON Schema (`extraction/schema.py`); workflow test
  uses a custom generated book schema and asserts schema call/prompt, dynamic field validation,
  and persisted schema; no production per-task schema hardcoded.
- [x] **Claim/evidence extraction with all required fields (value, source URL, evidence text,
  retrieved_at, method, status, confidence).** Claims built by `pipeline.py` and enriched by
  `verify_extraction`; tests assert each field on verified and non-verified claims; Evidence
  Viewer UI renders them.
- [x] **Verification engine: URL validation, evidence association, dedup, cross-source compare,
  contradiction detection, missing fields, freshness, schema validation, availability tracking,
  quality checks; states exactly as specified.** Implemented in `verification/engine.py`; unit
  tests cover each check and every exact status/label; workflow + API tests cover conflicts,
  unavailable sources, schema failures, custom schema validation.
- [x] **Unit tests prove each verification state and that LLM assertion alone never yields
  Verified.** `test_verification_engine.py` cases cover Verified, Partially Verified,
  Conflicting Evidence, Unverified, Source Unavailable, Extraction Failed; dedicated
  high-confidence fabricated-quote and no-evidence-association tests prove LLM assertion alone
  never yields Verified.
- [x] **Results + Evidence Viewer UI pages with real data.** `ResultsPage` and `EvidencePage`
  wired into App and backed by `/api/tasks/{id}/results` and `/evidence`; vitest tests cover
  real data rendering, filters, toggles, errors, empty states, navigation; all visible buttons
  work.
- [x] **Report generation using only verified/attributed data.** Report node renders verified
  findings/records with source attribution and separates/excludes unverified claims; tests
  assert fabricated/unverified/conflicting claims are not promoted and report includes schema,
  verification states, sources and unavailable counts.
- [x] **Independent review done; report + status updated.** Independent reviewer subagent
  completed with 0 Blocking, 6 Should-fix, 5 Nits; all Should-fix findings fixed with tests and
  nits addressed/documented (§11); report/status/docs updated.

## 14. Final decision

**PASS.** Independent review completed (0 Blocking, 6 Should-fix — all fixed with tests, 5 nits
addressed/documented). All Phase 6 acceptance criteria met with executed evidence; final full gate
re-run after review fixes: exit 0 (see §12 for exact counts; Rust 43 tests, Python 245 passed /
3 skipped, frontend 34 tests + typecheck/build). Known limitations are documented and non-blocking: live NIM remains
BLOCKED without `NVIDIA_API_KEY` (stub-tested); prior platform/network limitations unchanged.

## 15. Exact next phase and prerequisites

**Phase 7 — Voice.** Prerequisites: Phase 6 committed/pushed; existing task API/approval system
and event stream unchanged for voice command routing; local STT/TTS candidate evaluation
(TinyASR primary EN/TE candidate, Moonshine/faster-whisper comparison, TTS English/Telugu +
Tenglish segmentation), WebSocket push-to-talk/live-streaming sessions, real audio tests
(90-utterance EN/TE/Tenglish set), no raw audio stored by default. Live NIM remains BLOCKED
without `NVIDIA_API_KEY`; `.hermes/Prompt.md` remains truncated at line 932.
