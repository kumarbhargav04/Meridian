# Phase 7 Report — Voice

## 1. Phase name and objective

**Phase 7 — Voice.** Add a real local voice assistant to Meridian: evaluate Telegram TinyASR
(`dkaraush/tinyasr` + `TelegramMessenger/TinyASR`, Apache-2.0 engine/models) as the primary
English/Telugu speech-to-text candidate against Moonshine Voice and faster-whisper (Tenglish
fallback) on a real 90-utterance EN/TE/Tenglish audio set; implement push-to-talk and
live-streaming sessions over WebSocket with live transcript and listening-status UI; use Silero
VAD; implement English (Moonshine TTS) and Telugu (Piper Telugu candidate) TTS with Tenglish
language-aware segmentation and recorded licence notes; support interruption, mute, stop and
cancel; handle unclear speech safely without changing task state; never store raw audio by
default; disclose any remote processing; and route voice commands through the same task API and
approval system as typed commands. Every visible control must be wired to real backend/engine
behaviour and nothing may be simulated or fabricated.

## 2. Features implemented

### 2.1 Backend voice package (`backend/meridian/voice/`)

- **Input style detection and language-aware segmentation (`text.py`):**
  - Telugu Unicode block detection, a romanised-Telugu lexicon (`TELUGU_ROMANIZED_WORDS`) and
    input-style detection returning `en`, `te` or `tenglish` for any text.
  - `segment_for_tts(text, style)` splits Tenglish into ordered `TextSegment(language, text)`
    parts: Telugu-script runs and romanised Telugu words go to `te`, English words/punctuation go
    to `en`; punctuation and numbers stay with the current segment; pure `en`/`te` return a
    single segment.
  - `normalize_transcript` (NFC whitespace collapse) and `assess_transcript(transcript, stt,
    language)` with safe `unclear` reasons: empty, too short (< 2 chars / single character),
    low provider confidence (`VOICE_MIN_CONFIDENCE`) or high provider no-speech probability.
    Unclear speech never reaches the command executor.
- **Silero VAD (`vad.py`):**
  - `SileroVad` wraps the MIT `silero-vad` ONNX model (16 kHz mono, 512-sample / 32 ms frames)
    and exposes `availability()` plus `probability(frame)`.
  - `VadSegmenter` is a deterministic frame state machine with hysteresis
    (`VOICE_VAD_THRESHOLD` / `VOICE_VAD_NEG_THRESHOLD`), pre-roll/speech padding
    (`VOICE_VAD_SPEECH_PAD_MS`), minimum speech (`VOICE_VAD_MIN_SPEECH_MS`), end-of-speech
    silence (`VOICE_VAD_MIN_SILENCE_MS`), maximum utterance length
    (`VOICE_MAX_UTTERANCE_SECONDS`) and short-speech discard. It tolerates arbitrary chunk
    boundaries. If Silero cannot be loaded, the session emits `vad.fallback` and processes audio
    without automatic segmentation (honest fallback, never pretends VAD is active).
- **STT providers and router (`stt.py`):**
  - `STTResult` carries text, language, provider, latency, confidence, no-speech probability and
    per-attempt trace; `STTError` carries a typed code/message and `VoiceError` derives from it.
  - `TinyAsrProvider` (Telegram TinyASR): invokes the separately installed `tinyasr` CLI
    (`tinyasr stream --model MODEL --language L [--vad PATH] [--offline]`) as a subprocess, pipes
    16 kHz mono signed PCM16 on stdin (no temporary audio files), parses JSON-line `commit`
    events and joins words with the reported `join` flags. Language packs are pinned:
    `en-es-it-pt` for `en`, `ta-te-kn-ml` for `te` (Telugu); other languages fail clearly as
    unsupported. Supports a local `--vad` path (`VOICE_TINYASR_VAD_PATH` or the model
    directory). Cancellation kills and reaps the subprocess; timeouts are typed; CLI stderr
    (which may contain local paths) is logged server-side only and clients get a generic error.
  - `FasterWhisperProvider`: local CTranslate2 model (`base`, CPU, `int8` defaults) with
    confidence derived from `exp(avg_logprob)` and no-speech probability; decodes `te` and
    `tenglish` with language `te`, `en` with `en`.
  - `MoonshineSttProvider`: local `moonshine-voice` English Tiny Streaming model. After testing
    (see `docs/VOICE_EVALUATION.md`) it is **English-only** and explicitly rejects `te` and
    `tenglish` with `unsupported_language` rather than assuming streaming/model coverage.
  - Cancellation: TinyASR runs as an asyncio subprocess (killed/reaped on cancel or timeout);
    faster-whisper and Moonshine run in worker threads via `asyncio.to_thread`, so cancelling
    the awaiting task discards the result immediately while native inference finishes in the
    worker thread (documented limitation, provider locks serialise calls).
  - `SttRouter`: ordered per-style routes from settings (`en`: `tinyasr` → `faster_whisper`;
    `te`: `tinyasr` → `faster_whisper`; `tenglish`: `faster_whisper`), honest `attempts` trace
    and `fallback_used` flag, never returns fabricated text on failure.
- **TTS providers and service (`tts.py`, `service.py`):**
  - `MoonshineTtsProvider`: English synthesis via the local `moonshine-voice` TTS CLI (voice /
    language configurable, ephemeral OS temp file deleted immediately, UTF-8 environment).
    WS/REST synthesis uses the cancellable async path (`asyncio.create_subprocess_exec`);
    the CLI process is terminated, killed if needed and reaped on timeout or cancellation.
    CLI stderr is logged server-side only; clients receive a generic typed error.
  - `PiperVoiceProvider`: ONNX voices through `piper-tts` — `en_US-amy-medium` and
    `te_IN-venkatesh-medium` — with lazy model load, WAV decoding and a synthesis lock; runs
    in a worker thread, so cancellation discards its result immediately (the native call
    itself finishes in the worker thread).
  - `TtsService`: route per language style (`en`: `moonshine_tts` → `piper_en`; `te`:
    `piper_te`; `tenglish`: `segment_for_tts` → per-segment provider attempt with fallback,
    resampled to 16 kHz, joined with 60 ms silence), rejects empty/oversized/unsupported input,
    returns provider, fallback flag, processing location, latency, duration and segment metadata;
    exposes both sync `synthesize()` and awaitable `synthesize_async()`.
  - `VoiceService`: builds providers/routes from settings; `status()` exposes enabled state,
    processing location (`local`/`remote`), remote-processing disclosure text, supported
    modes/languages, STT/TTS routes and per-provider availability/licence/location, VAD info and
    limits; `synthesize()` and `synthesize_async()`; alias `moonshine` → `moonshine_tts`.
- **Voice command parser and executor (`commands.py`):**
  - Deterministic parser for English and romanised Telugu commands with optional wake phrase
    ("hey meridian", "ok meridian", "meridian"). Supported intents: `create_task`
    (create/new/add task, research/look into/find out about/investigate, kotha task),
    `start_task`, `pause_task`, `resume_task`, `cancel_task`, `retry_task`, `approve`,
    `reject` (accept/deny, optional "because …" reason), `select_task`, `help` and `unknown`
    (`error_code="unrecognized_command"`). There are no delete/open-history/settings/health
    voice intents; unimplemented phrases are reported as unrecognized rather than guessed.
  - `VoiceCommandExecutor` reuses the **same** `TaskRunner` methods and approval service as
    typed commands; successful commands update session task context; errors return typed
    messages without mutating state. Mutations require an explicit task/approval id or a task
    selected in the session context — there is no global auto-selection of a sole task or
    pending approval. The starting `task_id` is validated on `session.start`, and a context
    deleted mid-session is cleared before the next command (or returns typed `task_not_found`).
- **WebSocket session (`session.py`):**
  - Protocol: `session.start {mode: "ptt"|"live", language, task_id?}` (validates `task_id`
    existence and returns `task_not_found` otherwise) → `session.ready` + `status idle`;
    `audio.start` → `status listening`; `audio.chunk` (base64 PCM16, optional `sample_rate`,
    max 64 KB/message) resampled to 16 kHz if needed; `audio.stop`; `mute`, `stop`, `cancel`,
    `interrupt`, `speak {text, language?}`, `session.end`.
  - Push-to-talk buffers audio between `audio.start` and `audio.stop` (or VAD end); live mode
    runs `VadSegmenter` and emits interim `transcript.partial` at `VOICE_INTERIM_INTERVAL_MS`
    plus final utterance processing. Maximum utterance length forced flush.
  - Control semantics: `stop` finishes listening gracefully and processes any buffered
    speech; `cancel` discards buffered speech and in-flight work without transcribing or
    changing state; `interrupt` cancels in-flight STT/TTS tasks and bumps the epoch. Epoch /
    generation tokens discard stale interim/final transcripts and TTS audio after
    `cancel`/`interrupt`/`session.start`.
  - Cancellation hardening: TinyASR STT and Moonshine TTS subprocesses are killed and reaped
    on timeout/cancellation; in-process faster-whisper/Moonshine STT and Piper synthesis run
    in worker threads and discard their result on cancellation after the native call returns
    (documented limitation). `speak` is bounded to a single in-flight synthesis per session;
    a newer `speak` cancels and reaps the previous one before starting.
  - Clear final transcripts run through `VoiceCommandExecutor`, are audited as
    `voice.command` (intent/ok/mode/language/session only — never transcript or audio) and
    produce `command.result`. Unclear speech (`assess_transcript`: empty/too short/low
    confidence/high no-speech) emits `transcript.final` (unclear) + `command.result`
    (intent `unclear`, ok=false) with no task/approval mutation. `speak` returns `tts.audio`
    (base64 PCM16 16 kHz, provider/location/segments) or `tts.error`.
  - Raw audio is held only in memory; no file/DB/audit write path exists.
- **API (`backend/meridian/api/routes_voice.py`):** `GET /api/voice/status`,
  `POST /api/voice/synthesize` (strict schema, length limit, disabled check, awaits
  `synthesize_async`) and `WS /api/voice/ws` with Origin allow-list (configured frontend
  origins or same host, rejecting foreign origins) and protocol validation; sessions close
  cleanly after `session.end`; `voice_enabled=false` rejects session start and synthesis
  honestly (503 / error). `main.py` creates `app.state.voice` in lifespan with injectable
  backend for tests.
- **Configuration (`core/config.py`, `pyproject.toml`, `.env.example`):** `VOICE_*` settings
  (routes per style, TinyASR bin/VAD/offline, whisper model/device/compute/cache, Moonshine
  arch, TTS routes/Piper paths/Moonshine voice, VAD thresholds, min confidence, max utterance,
  interim interval, model directory) plus optional `backend[voice]` extras.

### 2.2 Frontend voice assistant (`frontend/`)

- `src/voice/audio.ts`: `Pcm16StreamEncoder` (float → PCM16 base64 with streaming linear
  resampling to 16 kHz, phase preserved across chunks), `VoiceAudioCapture` (real
  `getUserMedia` + AudioWorklet `/voice-worklet.js`, ScriptProcessor fallback, clean stop of
  tracks/context/nodes), and `Pcm16Player` (Web Audio in-memory playback with stop/interrupt).
- `public/voice-worklet.js`: minimal AudioWorklet processor posting float frames.
- `src/pages/VoicePage.tsx`: fetches real `GET /api/voice/status`, shows processing location and
  a clear remote-processing banner if any route is remote, provider/route/licence tables,
  language (`en`/`te`/`tenglish`) and mode (`ptt`/`live`) controls, optional existing-task
  context picker, connect/disconnect, push-to-talk hold button (pointer + Space/Enter), live
  start/stop, mute, stop, cancel, interrupt, speak-text form via `POST /api/voice/synthesize`
  with in-memory playback, listening-status indicator, live transcript (partial/final/unclear),
  activity timeline for every protocol message, and honest warning/error surfaces. Every visible
  control is wired to a real endpoint/WebSocket message. Interrupt/cancel/disconnect abort
  in-flight synthesis via `AbortController` plus a generation token, so a late REST response
  can never start stale playback; UI text explains Stop (finish listening), Cancel (discard)
  and Interrupt (halt immediately).
- `src/api/client.ts`: voice status/synthesis/WS URL types + `getVoiceStatus`,
  `synthesizeSpeech(text, language, signal?)`, `voiceWebSocketUrl` (preserves `AbortError`);
  `vite.config.ts` `/api` proxy has `ws: true`; `App.tsx` routes the Voice page (placeholder
  removed) and footer shows Phase 7.

### 2.3 Voice evaluation tooling

- `scripts/voice_setup.ps1`: idempotent environment/model/data setup — `pip install -e
  .[voice]`, `uv tool install --python 3.12 tinyasr`, pinned TinyASR VAD/language-ID/EN/TE model
  files with SHA-256 verification and cache seeding, pinned Piper voices, faster-whisper base
  and Moonshine Tiny Streaming EN model cache preparation via real provider APIs, FLEURS
  `en_us`/`te_in` test TSV plus rows 0–29 audio download (pinned revision).
- `scripts/voice_eval.py`: resumable evaluation producing `docs/voice_eval_results.json` and
  `docs/VOICE_EVALUATION.md`: 30 real FLEURS EN + 30 real FLEURS TE utterances + 30 clearly
  labelled synthetic Piper-rendered Tenglish utterances; WER/CER (corpus + mean, Unicode/Telugu
  mark aware), latency mean/median/p95/min/max, RTF, per-utterance references/hypotheses;
  unsupported-language requests actually sent; TTS provider and production-route latency,
  RTF, non-silence and segmentation; full licence register and explicit NOT TESTED list.
  Cache keys include a model-configuration fingerprint (content SHA-256 for local model files;
  legacy un-fingerprinted entries are never migrated/reused), local home paths are sanitised to
  `~` in JSON outputs, and `--skip-stt`/`--skip-tts`/`--fresh` reuse/refresh correctly.

## 3. Files created or modified

**Backend — created**
- `backend/meridian/voice/__init__.py`
- `backend/meridian/voice/audio.py` (PCM16/WAV helpers, resampling, silence, base64, duration)
- `backend/meridian/voice/commands.py` (voice command parser + `VoiceCommandExecutor`)
- `backend/meridian/voice/schemas.py` (dataclasses, `VoiceError` hierarchy, provider descriptors)
- `backend/meridian/voice/service.py` (`VoiceService`, status/remote-processing disclosure, TTS)
- `backend/meridian/voice/session.py` (`VoiceSession` WebSocket state machine)
- `backend/meridian/voice/stt.py` (`TinyAsrProvider`, `FasterWhisperProvider`,
  `MoonshineSttProvider`, `SttRouter`, TinyASR stream parser/word joiner)
- `backend/meridian/voice/text.py` (script/style detection, TTS segmentation, unclear-speech
  assessment)
- `backend/meridian/voice/tts.py` (`MoonshineTtsProvider`, `PiperVoiceProvider`, `TtsService`)
- `backend/meridian/voice/vad.py` (`SileroVad`, `VadSegmenter`, `VadConfig`)
- `backend/meridian/api/routes_voice.py` (`/api/voice/status`, `/api/voice/synthesize`,
  `/api/voice/ws`)
- `backend/tests/voice_fakes.py`, `backend/tests/test_voice_text.py`,
  `backend/tests/test_voice_vad.py`, `backend/tests/test_voice_tts.py`,
  `backend/tests/test_voice_commands.py`, `backend/tests/test_voice_ws.py`,
  `backend/tests/test_voice_eval_script.py`

**Backend — modified**
- `backend/meridian/core/config.py` (Phase 7 `VOICE_*` settings + resolved model paths)
- `backend/meridian/main.py` (voice service lifespan/state, voice router registration,
  security headers for mic policy/CSP WS)
- `backend/pyproject.toml` (`[voice]` optional extras)

**Frontend — created**
- `frontend/src/pages/VoicePage.tsx`, `frontend/src/pages/VoicePage.test.tsx`
- `frontend/src/voice/audio.ts`, `frontend/src/voice/audio.test.ts`
- `frontend/public/voice-worklet.js`

**Frontend — modified**
- `frontend/src/api/client.ts` (voice types, status/synthesize/WS URL helpers)
- `frontend/src/App.tsx` (Voice page routing, removed placeholder, Phase 7 footer)
- `frontend/src/App.test.tsx`, `frontend/src/test/fixtures.ts` (`voiceStatus` fixture)
- `frontend/src/styles/app.css` (voice UI styles)
- `frontend/vite.config.ts` (`/api` proxy `ws: true`)

**Scripts, evaluation, docs**
- `scripts/voice_eval.py`, `scripts/voice_setup.ps1`
- `docs/VOICE_EVALUATION.md`, `docs/voice_eval_results.json`, `docs/PHASE_7_REPORT.md`
- `.env.example`, `README.md`, `docs/PHASE_PLAN.md`
- `.hermes/ARCHITECTURE.md` (§18), `.hermes/SECURITY.md` (§9, §11), `.hermes/TEST_PLAN.md`
  (§11), `.hermes/DEVELOPMENT_STATUS.md`, `.hermes/CHANGELOG.md`, `.hermes/Handoff.md`

## 4. Architecture changes

- New `meridian.voice` package (`text`, `audio`, `vad`, `stt`, `tts`, `service`, `commands`,
  `session`, `schemas`) decoupled from the workflow graph: voice sessions only reach task state
  through `VoiceCommandExecutor` → existing `TaskRunner`/approval service.
- New REST/WebSocket surface `api/routes_voice.py` (`/api/voice/status`, `/api/voice/synthesize`,
  `/api/voice/ws`); app lifespan creates `app.state.voice` (`VoiceService`) with optional
  injection for tests.
- Providers are local-by-default adapters (`TinyAsrProvider` CLI subprocess over stdin/stdout
  JSON lines; `FasterWhisperProvider` in-process CTranslate2; `MoonshineSttProvider` in-process
  streaming model; `MoonshineTtsProvider` CLI with ephemeral temp file; `PiperVoiceProvider`
  ONNX) behind ordered route lists in settings, each reporting availability, licence and
  processing location; any non-local provider flips the status/UI disclosure.
- Frontend adds a real browser audio pipeline (AudioWorklet capture, in-memory Web Audio
  playback) and a WebSocket-driven Voice Assistant page; Vite dev proxy upgraded to forward
  WebSocket upgrades.

## 5. Commands executed

```powershell
# Environment preparation / pinned model + evaluation data downloads
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\voice_setup.ps1   # steps re-run manually/incrementally during setup; see .hermes/Handoff.md

# Voice evaluation (90 utterances STT + TTS); logs redirected to temp files
$env:PYTHONIOENCODING = "utf-8"
python scripts\voice_eval.py --fresh           # full run (TinyASR, faster-whisper, Moonshine, TTS)
python scripts\voice_eval.py                   # re-render JSON/MD from fingerprinted cache (verified cache reuse)
Remove-Item data\voice-eval\cache\tts_cache.json
python scripts\voice_eval.py --skip-stt        # refresh TTS from fresh cache after content-hash fingerprints

# Focused voice tests
cd backend
python -m pytest tests\test_voice_text.py tests\test_voice_vad.py tests\test_voice_tts.py `
  tests\test_voice_commands.py tests\test_voice_ws.py tests\test_voice_eval_script.py -o addopts="" -q

# Full backend suite counts (includes real Chromium integration tests)
python -m pytest -o addopts="" -q -rs

# Frontend (via cmd from frontend/)
cmd /c "npm test -- --run"
cmd /c "npm run build"

# Full gate (from repo root)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\test_all.ps1
```

## 6. Tests performed

**Backend voice suite — 65 passed** (`test_voice_*`):
- `test_voice_text.py` (15 collected cases): script/style detection; transcript normalization;
  TTS segmentation for pure EN/TE, mixed-script Tenglish, romanised Tenglish lexicon,
  punctuation/numbers; unclear speech reasons and acceptance for clear EN/TE/Tenglish;
  PCM/WAV/resample round-trip.
- `test_voice_vad.py` (14): deterministic VAD state machine with fake engine — preroll/padding
  speech_end, arbitrary chunk boundaries, short-speech discard, max-utterance forced end,
  hysteresis with negative threshold, config from settings; **real Silero VAD**
  model on a silence frame returns a probability in [0,1] and availability; TinyASR stream parser
  and word join rules; TinyASR command building + unsupported language; faster-whisper/Moonshine
  availability guards; STT router primary/fallback/attempts; unavailable/unexpected error
  handling; `VoiceUnavailableError` typed as `VoiceError`.
- `test_voice_tts.py` (13): English routes to Moonshine TTS and Telugu to Piper; Tenglish
  language-aware segmentation joined with silence; fallback when primary unavailable/fails;
  empty/long/unsupported input rejected; resampling to 16 kHz; empty provider audio skipped;
  local status + remote-processing disclosure flip with fake remote provider; unavailable
  providers/disabled voice status; missing-model availability; routes without providers; WAV
  round-trip for Moonshine-style output; async Moonshine TTS cancellation terminates/reaps a
  real subprocess (survival marker absent); failure messages do not leak CLI stderr paths.
- `test_voice_commands.py` (5): parser variants (wake phrase/EN/Telugu/unknown); create task +
  help + validation; lifecycle/select/context/error parity with typed task API; approval
  enforcement (rejection never acts, approving through the same approvals service); mutations
  refuse global auto-selection (`task_id_required`/`approval_id_required`) with a sole task /
  pending approval present, reject nonexistent starting context (`task_not_found`) and clear a
  task context deleted mid-session.
- `test_voice_ws.py` (12): status + synthesize REST; disabled voice blocks REST and WS; default
  service status does not load models; config defaults; WS origin checks and protocol validation
  (foreign origin rejected); PTT unclear speech never changes task state; mute/stop/cancel/
  interrupt control handling with epoch staleness; live streaming partial segmentation + stop;
  speak errors/interrupt; single in-flight speak bound + interrupt cancelling in-flight
  synthesis (no stale `tts.audio`); VAD fallback, remote disclosure and max utterance length;
  session never writes raw audio files (filesystem snapshot before/after).
- `test_voice_eval_script.py` (6): Telugu combining marks preserved in WER/CER normalization,
  exact/mismatch/empty scoring, latency stats/percentile, cache fingerprint model sensitivity,
  content-hash model fingerprint changes with file bytes, path sanitizer scrubs home from
  nested structures, eval cache round-trip.

**Backend full suite:** 310 passed, 3 skipped (final gate log in §12). Skips are explicit and
unchanged: `test_live_nim.py` (`BLOCKED: NVIDIA_API_KEY not configured`) and
`test_live_research.py` (2, `BLOCKED: set MERIDIAN_RUN_LIVE_RESEARCH=1 ...`). Real-Chromium
engine/research integration tests passed.

**Frontend — 10 files / 51 tests passed** (vitest):
- `VoicePage.test.tsx` (11): real status/providers/licences/local disclosure; remote-processing
  disclosure; disabled backend blocks connect; connect + PTT audio streaming + partial/final
  transcripts + command result; live mode with language choice/interim transcripts/stop; mute,
  stop, cancel, interrupt sent over session; unclear speech shown safely without claiming task
  changes; REST TTS synthesis + in-memory play/stop; interrupt aborts in-flight synthesis via
  `AbortSignal` and late responses never play; microphone permission errors without sending
  `audio.start`; server/TTS errors shown honestly.
- `audio.test.ts` (6): float→PCM16 base64 round-trip; 48 kHz→16 kHz streaming resampler phase
  preservation; 8 kHz→16 kHz upsampling; AudioWorklet capture + full resource cleanup; clear
  error with no mic API; Web Audio play/stop.
- Updated `App.test.tsx` navigation for real Voice page; `tsc --noEmit` + Vite production build
  PASS (32 modules).

**Full gate `scripts/test_all.ps1` → 7/7 PASS, exit code 0:**
Rust `cargo fmt --check` PASS, `cargo clippy` PASS, `cargo test` PASS (27 + 16 = 43 tests),
`cargo build (engine binary)` PASS, `Python: pytest` PASS, `Frontend: vitest` PASS,
`Frontend: typecheck + production build` PASS.

**Voice evaluation (`scripts/voice_eval.py --fresh`, real local runs)** — full tables and
per-utterance references/hypotheses in `docs/VOICE_EVALUATION.md` /
`docs/voice_eval_results.json`. Dataset: 30 FLEURS `en_us` + 30 FLEURS `te_in` human utterances
(CC-BY-4.0, pinned revision) + 30 **synthetic** Piper-rendered Tenglish utterances (clearly
labelled; not human speech). STT results (corpus WER / CER, mean latency, mean RTF):

| Style | Engine | Model | WER | CER | Mean latency | P95 | Mean RTF | Status |
|---|---|---|---:|---:|---:|---:|---:|---|
| en | TinyASR | `en-es-it-pt` | 12.88% | 6.08% | 10,863 ms | 15,229 ms | 1.174 | ok (30/30) |
| en | faster-whisper | `base` | 10.20% | 5.95% | 2,537 ms | 4,018 ms | 0.295 | ok (30/30) |
| en | Moonshine Voice | `tiny-streaming-en` | 25.75% | 14.47% | 1,254 ms | 1,930 ms | 0.135 | ok (30/30) |
| te | TinyASR | `ta-te-kn-ml` | 18.57% | 4.72% | 17,266 ms | 27,468 ms | 1.358 | ok (30/30) |
| te | faster-whisper | `base` | 108.96% | 104.74% | 29,243 ms | 73,459 ms | 2.267 | ok but unreliable (gibberish/mixed-script) |
| te | Moonshine Voice | — | — | — | — | — | — | **unsupported** (`unsupported_language`, probed) |
| tenglish (synthetic) | TinyASR | — | — | — | — | — | — | **unsupported** (`unsupported_language`, probed) |
| tenglish (synthetic) | faster-whisper | `base` decoded as `te` | 40.69% | 35.43% | 8,990 ms | 55,628 ms | 2.667 | ok (30/30) |
| tenglish (synthetic) | Moonshine Voice | — | — | — | — | — | — | **unsupported** (`unsupported_language`, probed) |

TTS (3 real synthesis texts per language/provider, one warm-up call excluded per provider;
non-silent all; fresh TTS cache after content-hash model fingerprints):

| Route/provider | Status | Mean latency | P95 | Mean RTF | Providers used |
|---|---|---:|---:|---:|---|
| `moonshine_tts` (en) | ok 3/3 | 2,158 ms | 2,236 ms | 0.611 | `moonshine_tts` |
| `piper_en` (`en_US-amy-medium`) | ok 3/3 | 108 ms | 122 ms | 0.030 | `piper_en` |
| `piper_te` (`te_IN-venkatesh-medium`) | ok 3/3 | 94 ms | 104 ms | 0.031 | `piper_te` |
| `route_en` (`moonshine_tts → piper_en`) | ok 3/3 | 2,134 ms | 2,216 ms | 0.603 | `moonshine_tts` |
| `route_te` (`piper_te`) | ok 3/3 | 96 ms | 104 ms | 0.031 | `piper_te` |
| `route_tenglish` (segmented `en` + `te`) | ok 3/3 | 2,413 ms | 3,642 ms | 0.741 | `moonshine_tts` + `piper_te` |

**Interpretation:** TinyASR is the clear Telugu accuracy winner (18.57% WER, 4.72% CER) and
works on English (12.88% WER); its per-utterance CLI startup makes it slower than real time
(mean ~11 s EN / ~17 s TE). faster-whisper `base` is fastest/best English and produces
romanised code-mixed output on Tenglish (40.69% WER), but **fails badly on real Telugu**
(108.96% WER, mixed-script gibberish and long decode outliers up to 76 s) — it is not a reliable
Telugu accuracy fallback in this configuration and this is called out in the generated
`VOICE_EVALUATION.md` warning. Moonshine Voice is fastest on English (1.25 s, RTF 0.135) with
25.75% WER and explicitly rejects Telugu/Tenglish. TTS routes work end-to-end with non-silent
audio and no fallback used; with warmed providers Moonshine TTS takes ~2.2 s/request while Piper
is ~0.1 s locally, so Piper remains the English fallback when Moonshine TTS is unavailable.

## 7. Test results

- Full gate: **7/7 PASS**, exit code 0.
- Backend: **310 passed, 3 skipped** (3 skips are the pre-existing live NIM/live research
  BLOCKED opt-ins); **65 passed** in the focused voice suite including a real Silero VAD run
  and a real subprocess-cancellation test.
- Rust: 43 tests passed (unchanged), fmt/clippy clean.
- Frontend: **10 files / 51 tests passed** (17 new voice tests), typecheck + production build
  PASS.
- Voice evaluation: all three STT engines evaluated where supported; unsupported requests
  rejected safely (probed, not assumed); 90/90 utterances scored for the primary EN/TE/Tenglish
  engines; TTS providers and production routes produced non-silent audio for all samples.

## 8. Bugs discovered

- `scripts/voice_eval.py` initially wrapped the synchronous STT orchestration in
  `asyncio.run(evaluate_stt(...))` inside `evaluate_stt_engine` which itself called
  `asyncio.run(...)` per utterance — nested event loop crash on first real run. Fixed by making
  `evaluate_stt` synchronous and keeping per-call `asyncio.run` only around async providers.
- `--fresh` regenerated the 30 synthetic Tenglish WAVs unnecessarily (~2 min); it now reuses the
  synthetic audio cache and only invalidates STT/TTS result caches.
- `TinyAsrProvider` killed the CLI subprocess on timeout but not when the awaiting task was
  cancelled (interrupt/cancel path); fixed to kill/reap on `asyncio.CancelledError`.
- The eval cache key did not include the model configuration, so changing `VOICE_WHISPER_MODEL`
  or Moonshine arch could silently reuse stale transcripts; fixed with per-model fingerprints
  (content SHA-256 for local Piper model files) and by dropping legacy un-fingerprinted cache
  migration (covered by `test_voice_eval_script.py`).
- `--skip-stt`/`--skip-tts` crashed with `TypeError` because `log()` was called with two
  positional arguments; discovered during the final TTS cache refresh and fixed with f-strings.
- Co-dev integration: `origin/main` advanced with NIM decision-endpoint/fallback commits
  (`5a64b39`, `0b3031c`) while Phase 7 was in progress; rebased onto them, resolved `.env.example`
  and `Handoff.md` conflicts preserving both sides, and updated one upstream test expectation
  (hardened Reddit JSON URL now uses `/r/{sub}/comments/{id}.json` without the slug) that had
  not been run by the upstream author; full gate re-run 7/7 PASS.
- Review findings (§11): global auto-selection of a sole task/pending approval and stale task
  context; non-cancellable/fire-and-forget synthesis and stale browser playback; CLI stderr
  paths leaked to clients; unvalidated `task_id` on `session.start`; inaccurate docs. All fixed
  with regression tests.
- Real benchmark finding: faster-whisper `base` produces mixed-script gibberish and long
  decode stalls on Telugu FLEURS audio (WER 108.96%). Recorded as a measured limitation/warning
  rather than hidden; production still routes Telugu primarily to TinyASR.
- TinyASR CLI `stream` requires an explicit local Silero VAD model on this machine (its default
  VAD download fails); `scripts/voice_setup.ps1` downloads the pinned VAD file and the provider
  passes `--vad` from the data model directory.

## 9. Bugs fixed

All bugs above fixed and re-tested. After the review fixes and the `--skip-stt` fix the TTS
evaluation was refreshed from a clean TTS cache (real Moonshine TTS/Piper runs; STT results
preserved), the full gate was re-run 7/7 PASS, and the focused backend/frontend voice suites
were re-run green. No open defects known.

## 10. Known limitations

- No physical microphone or audio output device is present on this machine; browser capture,
  playback and WebSocket interaction are verified with deterministic PCM and mocked
  `AudioContext`/WebSocket in tests, and real model providers are evaluated on real FLEURS
  audio and locally synthesized audio (see `docs/VOICE_EVALUATION.md`).
- **Tenglish evaluation set is synthetic** (Piper TTS loop with production segmentation), not
  real human code-mixed speech; no real Tenglish corpus is bundled. Its WER/CER only describes
  engine behaviour on synthetic code-mixed audio.
- **Moonshine Voice** is English-only in this implementation/evaluation; Telugu and Tenglish
  requests are rejected with `unsupported_language` after real probe tests. It is used
  offline (`transcribe_without_streaming`) for accuracy/latency; live streaming partials are
  not used for final transcripts.
- **TinyASR** is invoked through its PyPI CLI per utterance (`tinyasr stream`), so latency
  includes native process/model startup; first-class persistent streaming within one process is
  not implemented. TinyASR is not used for Tenglish (no measured support; faster-whisper is
  primary there).
- **Optional engines not evaluated:** `whisper.cpp` native alternative and AI4Bharat IndicF5
  Telugu TTS benchmark were not installed/run; recorded as NOT TESTED.
- TTS evaluation measures real latency/non-silence/routing/segmentation, not subjective MOS;
  Piper is fast locally (~0.1 s warm) while Moonshine TTS is ~2.2 s warm on this CPU.
- Voice command vocabulary is deterministic (fixed English/romanised Telugu intents + wake
  phrase), not an open-ended LLM planner. Unknown phrases return `intent="unknown"` /
  `unrecognized_command`; unclear speech comes only from the empty/too-short/low-confidence/
  high-no-speech transcript assessment. Neither mutates task state. Delete/open/results/
  settings/health voice intents are not implemented.
- Cancellation: TinyASR STT and Moonshine TTS subprocesses are killed/reaped on timeout or
  cancel; in-process faster-whisper/Moonshine STT and Piper synthesis run in worker threads, so
  cancellation discards the result immediately but the native inference finishes in the worker
  thread. Piper is lock-serialised; WS `speak` is bounded to one in-flight synthesis per session.
- Remote processing disclosure exists and is tested with a fake remote provider, but all
  configured providers are local today; no remote voice provider is enabled.
- Live NVIDIA NIM (`NVIDIA_API_KEY`) and live research platforms remain BLOCKED from earlier
  phases (see `.hermes/DEVELOPMENT_STATUS.md`); `.hermes/Prompt.md` is still truncated at line
  932.

## 11. Security review findings

**Independent reviewer subagent (completed, read-only): verdict changes requested — 1
Blocking, 3 Should-fix, 4 Nits.** Findings and resolutions:

- **Blocking #1 — docs/report inaccurate/incomplete:** `commands.py` docs claimed unimplemented
  delete/open/settings/health/status intents and that unknown input returns `unclear`;
  `PHASE_PLAN` checkboxes and persistent status/changelog/handoff were not yet updated; counts
  were stale and report sections 11–15 were placeholders. **Resolved:** command intents and
  limitations corrected in this report and `.hermes/ARCHITECTURE.md`; parser now documented as
  `create/start/pause/resume/cancel/retry/select/approve/reject/help` with `unknown` for
  unrecognized phrases and `unclear` only from transcript assessment; counts updated everywhere
  to 65 backend voice tests (310 pytest full), 17 frontend voice tests (51 total, 10 files),
  Rust 43; `docs/PHASE_PLAN.md`, `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`, `Handoff.md` updated;
  report sections completed; TTS evaluation refreshed and numbers synced to
  `docs/voice_eval_results.json` / `VOICE_EVALUATION.md`.
- **Should-fix #2 — global auto-selection/stale context (`commands.py`):** bare
  `approve`/`reject` auto-selected a sole pending approval across all tasks and bare lifecycle
  commands auto-selected a sole task; a 200-task scan could hide other approvals; stale
  `task_id` was accepted without existence check. **Resolved:** mutations now require an
  explicit task/approval id or a selected session task (`task_id_required` /
  `approval_id_required`); no global auto-selection or task listing scan; starting `task_id`
  is validated (`task_not_found` on `session.start`); a context deleted mid-session is cleared
  and explicit-id lookup returns typed errors. Tests added in `test_voice_commands.py`.
- **Should-fix #3 — cancellation/interrupt/end did not stop in-flight TTS/STT; unbounded
  `speak` tasks:** the WS path used `asyncio.to_thread(service.synthesize)` and Moonshine TTS
  used blocking `subprocess.run` with no reap on cancel; `_handle_speak` spawned unlimited
  tasks. **Resolved:** `MoonshineTtsProvider.synthesize_async` uses
  `asyncio.create_subprocess_exec` and terminates/kills/reaps the CLI on timeout and
  cancellation; `TtsService`/`VoiceService` expose `synthesize_async`; WS `speak` is bounded to
  one in-flight request per session (newer `speak` cancels and reaps the previous one);
  REST synthesis also awaits the async path. In-process faster-whisper/Moonshine STT and
  Piper synthesis are documented as non-interruptible native calls whose results are discarded
  on cancellation. Regression tests: WS gated async synthesis cancellation/no stale `tts.audio`
  and real Moonshine CLI subprocess cancel/reap survival-marker test.
- **Should-fix #4 — frontend played stale REST synthesis after interrupt/disconnect:**
  `VoicePage.tsx` only stopped the current player. **Resolved:** `synthesizeSpeech` accepts an
  `AbortSignal` (preserving `AbortError` in the API client) and `VoicePage` combines it with a
  generation token; interrupt/cancel/disconnect/unmount abort pending synthesis and late
  responses never start playback. Test added in `VoicePage.test.tsx`.
- **Nit #5 — arbitrary/stale `task_id` in session:** fixed by validation on start and context
  reconciliation; tested.
- **Nit #6 — CLI/provider stderr tail exposed to clients:** TinyASR/faster-whisper/Moonshine/
  Piper/Moonshine TTS failures now log details server-side and return generic typed messages;
  test asserts CLI stderr paths are not in client errors.
- **Nit #7 — Stop semantics wording:** behavior kept graceful (Stop finishes listening and
  processes buffered speech; Cancel discards; Interrupt aborts in-flight work/playback),
  docstring/UI/report wording aligned and explained to the user.
- **Nit #8 — eval cache migration and weak TTS fingerprint:** legacy un-fingerprinted cache
  entries are no longer migrated (treated as cache miss); Piper fingerprints use content
  SHA-256; `--skip-stt`/`--skip-tts` log call (`TypeError`) found during the refresh was fixed;
  TTS evaluation was refreshed from a clean TTS cache. Tests added in
  `test_voice_eval_script.py`.

**Verified clean by the reviewer:** WS Origin rejection, validation, PTT/live state machine,
VAD fallback, max utterance, unclear guard and epoch suppression; no raw-audio persistence;
Moonshine TTS temp-dir cleanup; audit content (no transcript/audio); TinyASR kill/reap path; STT
router honest failures; voice commands through shared `TaskRunner`/approvals; config defaults
vs `.env.example`; CSP/Permissions-Policy; frontend uses real data and controls; eval numbers
match JSON including synthetic caveat, faster-whisper Telugu warning, NOT TESTED list and setup
pins; data directory gitignored.

**Not verified by the reviewer / remaining test gaps:** full suites and gate, real evaluation
re-run, real microphone/Chromium audio capture, automated accessibility, and a real `.env` were
not exercised by the reviewer. Implementer re-ran the full gate 7/7 PASS after all fixes, the
final focused backend/frontend voice suites, and the refreshed real TTS evaluation; physical
microphone/Chromium audio remains NOT TESTED (no audio device) and is documented in §10.

Implementer security checks: raw audio/transcripts absent from logs and audit; local home paths
sanitised from committed evaluation JSON/Markdown; no global command auto-selection; generic
error surfaces; no new secrets (`NVIDIA_API_KEY` still BLOCKED); no CAPTCHA/stealth/login bypass
introduced.

## 12. Screenshots or logs

Final full gate log after rebase onto co-dev `origin/main` (`%LOCALAPPDATA%\Temp\opencode\phase7-gate-rebased2.log`) summary:

```text
Rust: cargo fmt --check                    PASS
Rust: cargo clippy                         PASS
Rust: cargo test                           PASS
Rust: cargo build (engine binary)          PASS
Python: pytest                             PASS
Frontend: vitest                           PASS
Frontend: typecheck + production build     PASS
```

Exact counts: Rust `27 + 16 = 43 passed`; Python `310 passed, 3 skipped` (skips:
`test_live_nim.py` BLOCKED no `NVIDIA_API_KEY`; `test_live_research.py` 2 BLOCKED opt-in live
smoke); Frontend `Test Files 10 passed (10), Tests 51 passed (51)`, `tsc --noEmit && vite build`
succeeded (32 modules, `dist/assets/index-sov1sxG5.js`, `dist/assets/index-DHuuQ9_z.css`).
Focused voice suite: `65 passed` (15 text + 14 VAD incl. real Silero + 13 TTS incl. real
subprocess cancellation + 5 commands + 12 WS + 6 eval script). Focused frontend voice tests:
`2 files / 17 passed` (`VoicePage.test.tsx` 11 + `audio.test.ts` 6).

Evaluation logs: initial `python scripts\voice_eval.py --fresh` completed 90/90 STT runs and
TTS provider/route runs; final `python scripts\voice_eval.py --skip-stt` refreshed TTS after
deleting `data/voice-eval/cache/tts_cache.json` and wrote
`2027-01-02T05:16:51+00:00` outputs with no local home paths (`sanitize_paths`). Screenshots:
not captured (headless; UI verified by component tests with real API-shaped data, typecheck and
production build; no fake controls).

## 13. Acceptance criteria checklist (`docs/PHASE_PLAN.md`)

- [x] **STT evaluation with Telegram TinyASR (`dkaraush/tinyasr` +
  `TelegramMessenger/TinyASR`, Apache 2.0, Rust + bundled Silero VAD) as primary English/Telugu
  candidate, benchmarked alongside Moonshine Voice and faster-whisper (Tenglish fallback), real
  audio tests (90-utterance EN/TE/Tenglish set), documented results (unsupported →
  documented).** Real local runs on 30 FLEURS EN + 30 FLEURS TE human utterances + 30 clearly
  labelled synthetic Piper Tenglish utterances produced `docs/VOICE_EVALUATION.md` and
  `docs/voice_eval_results.json`: TinyASR EN WER 12.88% / TE 18.57% (primary EN/TE),
  faster-whisper `base` EN 10.20% / Tenglish 40.69% and **TE 108.96%** (documented warning),
  Moonshine EN 25.75% fastest; TinyASR Tenglish and Moonshine TE/Tenglish probed and rejected
  `unsupported_language`. Licences, NOT TESTED list and synthetic-Tenglish caveat recorded.
- [x] **Push-to-talk and live-streaming sessions over WebSocket with live transcript and
  listening status UI.** Implemented `WS /api/voice/ws` + `VoiceSession` (PTT buffering,
  live VAD segmentation, interim `transcript.partial`, final processing, max utterance,
  mute/stop/cancel/interrupt/speak/session.end) and `VoicePage` live transcript/timeline/
  listening status; tested with mocked WebSocket/AudioContext and deterministic PCM.
- [x] **TTS: English (Moonshine TTS) and Telugu (Piper Telugu candidate) + Tenglish
  language-aware segmentation; licence notes recorded.** `MoonshineTtsProvider` en primary
  (Piper en fallback), `PiperVoiceProvider` `en_US-amy-medium` / `te_IN-venkatesh-medium`,
  `segment_for_tts` for Tenglish; all 3/3 non-silent with fresh warm latencies (Moonshine
  2,158 ms, Piper en 108 ms, Piper te 94 ms; routes 2,134 / 96 / 2,413 ms); §2.3/`VOICE_EVALUATION`
  licence register (GPL-3.0-or-later CLI/piper-tts, Apache/MIT models, CC-BY-4.0 Telugu voice
  and FLEURS, third-party Moonshine TTS assets) and NOT TESTED whisper.cpp/IndicF5.
- [x] **Interruption, mute, stop, cancel; unclear speech handled safely; no raw audio stored by
  default; remote processing disclosed if any.** Real control handling with epoch staleness,
  async cancellable Moonshine TTS/TinyASR, bounded single `speak`, frontend AbortSignal/token
  guard; unclear guard rejects without mutation; filesystem snapshot test proves no raw audio
  files; `/api/voice/status`, `session.ready` and UI banner disclose remote processing (fake
  remote provider test); `SECURITY.md` §9.
- [x] **Voice commands go through the same task API and approval system.** `VoiceCommandExecutor`
  uses the same `TaskRunner`/approval service; explicit-id/selected-context requirement avoids
  global auto-selection; audit `voice.command` records metadata only; tests cover lifecycle,
  validation, approval enforcement/rejection and command parity.
- [x] **Voice tests executed; report + status updated.** Focused voice suite 65 passed; frontend
  voice tests 17 passed (51 total); full gate 7/7 PASS; independent reviewer findings all
  resolved; report, `DEVELOPMENT_STATUS.md`, `CHANGELOG.md`, `Handoff.md`, `PHASE_PLAN.md`,
  `ARCHITECTURE.md`, `SECURITY.md`, `TEST_PLAN.md`, `README.md`, `.env.example` updated.

## 14. Final decision

**PASS.** Independent reviewer subagent completed with changes requested (1 Blocking, 3
Should-fix, 4 Nits); all findings were fixed with regression tests and re-verified (§11). All
Phase 7 acceptance criteria met with executed evidence; final full gate re-run after fixes:
exit 0, 7/7 PASS (§12: Rust 43 passed, Python 310 passed / 3 skipped, frontend 10 files / 51
tests passed + typecheck/build). Known limitations are documented and non-blocking: no physical
microphone/audio device (mocked browser audio/WS tests + deterministic PCM), synthetic Tenglish
evaluation set, faster-whisper `base` Telugu unreliable (108.96% WER warning; TinyASR remains
primary Telugu engine), Moonshine Voice English-only, optional whisper.cpp/AI4Bharat IndicF5
NOT TESTED, in-process STT/Piper native calls non-interruptible, live NIM BLOCKED without
`NVIDIA_API_KEY`, and `.hermes/Prompt.md` truncated at line 932.

## 15. Exact next phase and prerequisites

**Phase 8 — Desktop Automation & Exports.** Prerequisites: Phase 7 committed and pushed on
`main`; existing task API/approval system and browser engine unchanged; evaluate Windows UI
Automation/pywinauto, implement inspection/dry-run first with an explicit approval gate and
audit logging, kept separate from browser automation; implement Excel (`.xlsx`), CSV, JSON
exports and readable document generation verified by reopening files and checking content;
prove no cookies/tokens/secrets enter exports; wire UI export controls and desktop action
approval UI; follow the full phase cycle (tests, independent review, report, docs, gate). Live
NVIDIA NIM remains BLOCKED without `NVIDIA_API_KEY`; prior platform/network limitations and
`.hermes/Prompt.md` truncation at line 932 remain documented.
