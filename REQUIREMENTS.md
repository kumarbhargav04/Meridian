# Meridian — Requirements

Version: 0.1 (Phase 0) · Date: 2026-12-28

Sources: `.hermes/Prompt.md` §1–§17 and the "Final Additional Development Requirements" §1–§6.
**Note:** the prompt file is truncated at line 932 inside §6 ("- DOC"). Requirement FR-FILE-05
is therefore marked *open*. Missing text will be incorporated when supplied.

## 1. Product understanding

Meridian lets a user type (or speak) a request such as *"Find five affordable laptops under
₹60,000 and compare their specifications"* or *"Research five companies and extract their
services, locations and official websites"*. Meridian then:

1. Understands request intent and required output.
2. Plans the task and selects websites/research methods.
3. Drives a real browser (Rust engine) and inspects page content.
4. Extracts task-specific structured data with source evidence.
5. Verifies, compares, deduplicates and validates results.
6. Handles failures, CAPTCHAs and unavailable sources honestly.
7. Requests human approval before any consequential action.
8. Produces a report and export (Excel/CSV/JSON/Document).
9. Persists task history, execution events and audit records.

Supported research sources: general websites, YouTube, GitHub, Reddit, X. Desktop automation is an
optional, separately-approved module. Voice input supports English, Telugu and Tenglish in
Push-to-Talk and Live Streaming modes.

## 2. Functional requirements

### 2.1 Task intake & lifecycle
| ID | Requirement |
|---|---|
| FR-TASK-01 | User can create a task from a natural-language prompt; task is persisted with status. |
| FR-TASK-02 | Supported lifecycle: created → planning → running → waiting_approval / paused → completed / failed / cancelled. |
| FR-TASK-03 | User can start, pause, resume, cancel, retry and delete a task; every control maps to a real backend operation. |
| FR-TASK-04 | Duplicate submissions of the same task within a configurable window are rejected (idempotency key). |
| FR-TASK-05 | Eligible interrupted tasks can be resumed after application restart from the last checkpoint. |
| FR-TASK-06 | Task queue with configurable concurrency limit; completed work and evidence survive pause/cancel. |
| FR-TASK-07 | Task history lists past tasks with outcome, duration and export links. |

### 2.2 Agent workflow (LangGraph)
| ID | Requirement |
|---|---|
| FR-AGENT-01 | Stateful LangGraph workflow covering: input, intent, planning, risk/permission assessment, website selection, research execution, observation, action decision, browser action, extraction, evidence verification, result validation, error recovery, human approval, report generation, completion. |
| FR-AGENT-02 | Agent state records: request, completed steps, pending steps, visited pages, collected info, failed sources, items needing verification, human-intervention flag. |
| FR-AGENT-03 | Bounded execution: max steps, max retries per step, per-action and per-task timeouts, explicit failure states. No uncontrolled loops. |
| FR-AGENT-04 | Checkpoints persisted so tasks can resume. |
| FR-AGENT-05 | LLM is used only where language/reasoning is needed; deterministic logic is pure Python. |

### 2.3 Browser engine (Rust)
| ID | Requirement |
|---|---|
| FR-BR-01 | `BrowserEngine` abstraction independent of implementation; Python never couples to one engine. |
| FR-BR-02 | Chromium CDP engine is the primary reliable implementation (Chrome/Edge installed). |
| FR-BR-03 | Obscura evaluated against the same compatibility test suite; used only for capabilities that pass. |
| FR-BR-04 | Operations: launch, open_url, wait_for_navigation, inspect_dom, inspect_accessibility, capture_screenshot, click, type, scroll, wait_for_element, extract, get_page_state, save_session, pause_for_human, resume, pagination, navigation events. |
| FR-BR-05 | Optional Stealth Compatibility Mode toggle (default OFF), logged per session; never bypasses Cloudflare/CAPTCHA/bot detection/rate limits. |
| FR-BR-06 | CAPTCHA/human-verification handling: checkpoint → pause → notify → visible browser for manual completion → re-check → resume or mark source unavailable. |
| FR-BR-07 | Browser profiles: temporary, persistent, isolated per task, user-selected; clean session or authorised existing session. Secure cookie/session storage, expiry and cleanup. |
| FR-BR-08 | URL validation, safe permissions, navigation error reporting, restart/recovery. |

### 2.4 Multi-website research
| ID | Requirement |
|---|---|
| FR-RES-01 | Source adapters for general web, GitHub, YouTube, Reddit, X using documented APIs / permitted public interfaces / browser research. |
| FR-RES-02 | Shared normalized result format across all adapters with evidence fields. |
| FR-RES-03 | Adapter reports unavailable/gated sources honestly; no bypassing access restrictions. |
| FR-RES-04 | No unrelated Chinese-platform integrations. Agent Reach is reference only, not a dependency. |
| FR-RES-05 | File processing (PDF, DOC… **open, prompt truncated**) and download management. |

### 2.5 Extraction & verification
| ID | Requirement |
|---|---|
| FR-EXT-01 | Extraction schema is generated per task (LLM) — never hardcoded per task. |
| FR-EXT-02 | Every important claim stores: value, source URL, supporting text/evidence, retrieval timestamp, extraction method, verification status, confidence/uncertainty. |
| FR-EXT-03 | Verification engine performs: URL validation, evidence–claim association, duplicate detection, cross-source comparison, contradiction detection, missing-field detection, date/freshness checks, schema validation, source availability tracking, extraction quality checks. |
| FR-EXT-04 | Verification states: Verified, Partially Verified, Conflicting Evidence, Unverified, Source Unavailable, Extraction Failed. Verified only when required evidence checks pass — never because the LLM generated it. |
| FR-EXT-05 | Results UI shows supporting source + evidence for every important claim. |

### 2.6 Voice
| ID | Requirement |
|---|---|
| FR-VOICE-01 | Input styles: English, Telugu, Tenglish; modes: Push-to-Talk and Live Streaming. |
| FR-VOICE-02 | STT: evaluate Moonshine (English streaming), faster-whisper (Telugu/Tenglish fallback), whisper.cpp optional, Silero VAD. |
| FR-VOICE-03 | TTS: evaluate Moonshine TTS (English), Piper Telugu candidates, IndicF5 optional benchmark; Tenglish uses language-aware segmentation. |
| FR-VOICE-04 | Live transcript, listening status, interruption, mute/stop/cancel, safe handling of unclear speech, task state preserved. |
| FR-VOICE-05 | Raw audio not stored by default; disclose remote audio processing; voice commands use same permissions/approvals as typed commands. |
| FR-VOICE-06 | Model licences checked before distribution. |

### 2.7 Desktop automation & exports
| ID | Requirement |
|---|---|
| FR-DESK-01 | Separate Python desktop module (evaluate Windows UI Automation / pywinauto). |
| FR-DESK-02 | No consequential desktop action without explicit user approval. |
| FR-EXP-01 | Export results to Excel, CSV, JSON and a readable document; never include cookies/tokens/passwords. |

### 2.8 Observability & UI
| ID | Requirement |
|---|---|
| FR-UI-01 | Sections: Dashboard, New Task, Live Browser, Research Results, Evidence Viewer, Task History, Voice Assistant, Settings, System Health. |
| FR-UI-02 | Live views show real state: task status, phase, visited URLs, navigation events, agent decisions, tool calls/outcomes, extraction/verification progress, errors/recovery, duration, human-intervention prompts. |
| FR-UI-03 | Real-time updates via WebSocket or SSE. |
| FR-UI-04 | Every button works; no fake stats, fake previews, fabricated logs or simulated progress. |
| FR-UI-05 | Approve/reject consequential actions from the UI. |
| FR-UI-06 | Settings: Browser Settings (incl. Stealth Compatibility Mode), AI settings (no secrets in frontend), profile selection. |
| FR-UI-07 | System Health shows real health of Python, Rust, browser, DB and configured AI services. |

### 2.9 Explicit non-goals
- MCP clients, servers, protocols or dependencies.
- Google Login, email OTP.
- CAPTCHA solving, access-control bypass, bot-detection evasion, proxy rotation to evade restrictions, challenge-token extraction.
- Unrelated Chinese platform integrations.

## 3. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-01 Reliability | Honest failure reporting; no fabricated results, statuses or model responses. Bounded retries/timeouts. Checkpoint/resume. |
| NFR-02 Security | Secrets only from environment/.env (never returned by API or logged). Redaction in logs. Input/URL validation. CSP. Audit log. Local services bind to 127.0.0.1. |
| NFR-03 Prompt-injection safety | Web content is untrusted data, never instructions. LLM tool calls validated against an allow-list + argument schema before execution. Retrieved content can never trigger sensitive actions. |
| NFR-04 AI reliability | Timeouts, retries with backoff for transient errors (429/5xx/network), malformed-JSON repair, Pydantic validation. Fallback only if explicitly configured; otherwise honest error + preserved state. |
| NFR-05 Maintainability | Understandable code, typed models (Pydantic/serde), modular boundaries, documented decisions. |
| NFR-06 Performance | UI updates streamed; screenshot/DOM extraction bounded in size; configurable concurrency; no pathological polling. |
| NFR-07 Testability | Automated pytest, cargo test/clippy/fmt, frontend tests + E2E; fixtures and controlled local test websites for repeatable browser tests. |
| NFR-08 Privacy | Raw audio not stored by default; profiles/cookies never exposed; temp profiles cleaned up. |
| NFR-09 Portability | Windows 11 primary; architecture keeps PostgreSQL and Linux deployment viable later. |
| NFR-10 Observability | Structured logs (JSON) with task_id and correlation_id; real health endpoint per service. |

## 4. Open questions / items needing user input

1. **Prompt truncation:** `.hermes/Prompt.md` ends at line 932 mid-bullet ("- DOC"). Please supply the remaining text (rest of §6 and any later sections).
2. **NVIDIA API key:** required for Phase 3 live LLM tests. Until provided, LLM integration is tested with a local stub server and reported as `BLOCKED` for live calls.
3. **Model choice:** default `nvidia/nemotron-3.5-lightning-30b-a3b` (fast, 1M ctx, structured output + function calling) with `nvidia/nemotron-3-nano-30b-a3b` as alternate — confirm or override in Phase 3.
4. **Phase-per-day pace:** Phases 2 (browser engine), 3 (agent) and 7 (voice) are heavy; if a day's gate fails, the phase rolls to the next day rather than being marked PASS.
