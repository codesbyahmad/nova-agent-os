# CLAUDE.md — Repository Guide for AI Coding Agents

This file gives AI coding agents (Claude, Cursor, etc.) the full context needed to work safely in this repository. Keep it in sync with the code (`AGENTS.md` and `CLAUDE.md` are mirrors — update both).

## Project: N.O.V.A. Agent OS v5.0 — HYPERION

A local-first, Windows-based personal assistant ("Agent OS"). It has:

- A **Neural Hub** (FastAPI + uvicorn, `hub/main.py`) exposing REST + WebSocket APIs. It owns all model-provider calls and exposes a browser **Command Deck** (`hub/static/`).
- A **Provider layer** (`hub/core/providers/`) — abstract `ModelProvider` with `GeminiProvider` (`google-genai`: audio, vision, TTS, live) and `DeepSeekProvider` (OpenAI-compatible `httpx`: chat, optional vision). `ProviderRouter` maps tiers `fast`/`balanced`/`tactical`/`max` to `(provider, model)` with capability filtering and graceful fallback. DeepSeek is the default text provider when configured; otherwise Gemini (default `gemini-3.5-flash-lite`).
- A **transparent Windows HUD** (PyQt6, `spoke_windows/nova_hud.py`) — a frameless, always-on-top, translucent dark-glass overlay (384×344) docked bottom-right of `QScreen.availableGeometry()`. Ten focusable controls in one `QGridLayout` (`SYS`, `SCAN`, `MIC`, `TASKS`, `VOL+`, `VOL-`, `PURGE`, `HOME`, `PATROL`, `CORRECT`), rounded-region mask for click-through corners, procedural multi-state orb, background WS reconnect with backoff, dark approval card with countdown, inline correction form, drag/snap/position persistence (`runtime/hud_position.json`), idle peek/patrol. Must not import any Gemini/AI SDK.
- A **Windows OS spoke** (`spokes/windows_spoke.py`) — WebSocket client with reconnect backoff, optional mic streaming, and policy-gated command execution.
- **Mobile spokes**: Android floating overlay (`spoke_mobile/android/`) and iOS setup guide (`spoke_mobile/ios_shortcut_guide.md`).
- A **single-command launcher** (`scripts/nova_launcher.py`, wrapped by `start_nova.bat`, `start_nova.ps1`, `start_nova_all.bat`) with `start|stop|status|restart|watch`, stale-lock cleanup, N.O.V.A.-aware port-clash detection, hidden Hub start + `/health` wait + HUD start, optional browser open (`--browser` / `NOVA_OPEN_BROWSER=1`). `startup_watchdog.py` delegates to `nova_launcher.py watch` while keeping compat helpers.
- **State**: episodic memory SQLite vault (`nova_neural_vault.db`, optional ChromaDB mirror), mission queue, adaptive learning (`nova_learning.json`), SLATE store (`slate_sync.py`), plus legacy JSON files removed by purge.
- **Security**: `NOVA_ACCESS_TOKEN` enforced on every `/api/*` route and WebSocket when set; localhost-only CORS; upload/schema validation; single OS-command choke point (`hub/core/command_executor.py`). Browser Command Deck supports `#token=`/`?token=` → `localStorage` → Bearer header + WS `?token=` + AUTH modal.

See `ARCHITECTURE.md` for the Control Plane vs Runtime Plane breakdown.

## Tech stack

- Python 3.11 (venv: `C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe`)
- FastAPI, uvicorn, pydantic v2, python-multipart, websockets, httpx
- `google-genai` (only inside `hub/core/providers/gemini_provider.py`, lazily imported) — Gemini default model is **`gemini-3.5-flash-lite`** (`GEMINI_MODEL` or `GEMINI_DEFAULT_MODEL` in `hub/core/providers/router.py`)
- DeepSeek via OpenAI-compatible `/chat/completions` over `httpx` — default model **`deepseek-v4.1-flash-free`** (`DEEPSEEK_MODEL`); env: `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL` / `OPENCODE_BASE_URL`, `DEEPSEEK_MODEL_{FAST,BALANCED,TACTICAL,MAX}`, `DEEPSEEK_TIMEOUT`, `DEEPSEEK_SUPPORTS_VISION`, `NOVA_MODEL_PROVIDER=auto|deepseek|gemini`
- chromadb (optional episodic mirror; SQLite hybrid vector search is the primary vault)
- PyQt6 + PyAudioWPatch + pycaw/comtypes/pyautogui (HUD / Windows spoke), icalendar (SLATE store)
- pytest + FastAPI `TestClient` (no `pytest-asyncio`; tests use `asyncio.run` and mocks only)

## Repository layout

```text
C:\Users\Dell\Documents\nova_agent_os\nova_agent_os\
  AGENTS.md / CLAUDE.md     — this guide (mirrors)
  README.md                 — user quick start, DeepSeek/OpenCode env, HUD launch
  ARCHITECTURE.md           — Control Plane vs Runtime Plane, data flows, invariants
  .env.example              — template for hub/.env (copy to hub/.env)
  startup_watchdog.py       — login supervisor: delegates to nova_launcher.py watch (compat helpers kept)
  start_nova.bat / .ps1     — wrappers for `nova_launcher.py start`
  start_nova_all.bat        — wrapper for `nova_launcher.py start --browser`
  pytest.ini                — testpaths = tests, excludes tests/legacy
  hub/
    main.py                 — FastAPI app, auth middleware, CORS, all REST routes + WS channels
    requirements.txt        — fastapi, uvicorn, pydantic, google-genai, httpx, chromadb, ...
    static/                 — Command Deck frontend (index.html, app.js, core_canvas.js, styles.css)
    core/
      __init__.py           — lazy re-exports (PEP 562) so importing core never pulls AI SDKs
      providers/
        base.py             — ModelProvider ABC, ModelRoute, provider errors, JSON helpers
        gemini_provider.py  — google-genai wrapper (audio, vision, TTS, live, chat)
        deepseek_provider.py— httpx OpenAI-compatible client (chat, SSE stream, optional vision)
        router.py           — ProviderRouter: env config, tier tables, capabilities, fallback
      brain.py              — provider-agnostic NeuralAudioBrain facade, Pydantic schemas, prompts, audio sniffing
      orchestrator.py       — audio/vision/chat/TTS pipelines, pending_command, learner context
      policy.py             — token verification, command allowlist/high-impact, Roman Urdu validation, model resolution facade
      command_executor.py   — single OS command choke point (allowlist + literal confirmation + args + Win32/Null backend)
      spokes.py             — SpokeMeshManager (policy-gated dispatch_command), SystemTelemetryMonitor
      memory.py             — EpisodicMemoryStore (SQLite hybrid vector vault + optional ChromaDB mirror, purge_all)
      missions.py           — MissionQueueStore (same SQLite DB, purge_all)
      learning.py           — LearningStore / AdaptiveLearner (NOVA_LEARNING_FILE)
      compliance.py         — PII/credential redaction, strip_sensitive_fields, purge_persisted_data
      slate_sync.py         — SlateStore (ICS import, notes, deadlines; NOVA_SLATE_FILE)
    nova_memory_db/         — default CHROMA_DIR (SQLite vault + optional Chroma, gitignored)
    nova_learning.json      — persisted learning state (gitignored)
    nova_slate.json         — persisted SLATE state (gitignored)
  spoke_windows/
    nova_hud.py             — PyQt6 HUD (384×344 translucent overlay); must NOT import any AI SDK
    requirements.txt
  spokes/
    windows_spoke.py        — Windows WS spoke; imports core.command_executor from ../hub; no AI SDK
  spoke_mobile/
    android/                — NovaOverlayService.kt, layout XML
    ios_shortcut_guide.md
  scripts/
    nova_launcher.py        — canonical lifecycle launcher (start/stop/status/restart/watch, locks, health probes, browser flag)
    verify_nova.py          — offline verification suite (prints ALL_OFFLINE_CHECKS_PASSED)
    benchmark_nova.py       — offline benchmark (writes docs/evaluation_results.md)
  tests/
    conftest.py             — path setup, excludes legacy/, autouse isolated_nova_env (temp dirs, dummy key, empty token, offscreen Qt)
    test_security.py        — auth matrix, WS auth, CORS, command choke point, mesh/orchestrator policy, validation, purge
    test_providers.py       — DeepSeek/Gemini providers, router tiers/fallback, brain facade
    test_orchestrator.py    — audio/vision/chat/TTS pipelines with stub brain
    test_memory.py          — SQLite vault, ChromaDB mock/fallback, MissionQueueStore
    test_learning.py        — LearningStore/AdaptiveLearner corrections, feedback, purge
    test_hud.py             — headless HUD geometry/mask/no-overlap/no-AI-SDK-import checks
    test_nova_v5.py         — v5 API contract tests
    legacy/                 — pre-v5 tests for removed endpoints (excluded from collection)
  runtime/                  — PID lock files, hud_position.json, verification artifacts (gitignored)
  logs/                     — rotating logs from launcher/watchdog + child processes (gitignored)
```

## Persisted state (important)

- `CHROMA_DIR/nova_neural_vault.db` (default `hub/nova_memory_db/`) holds SQLite tables `episodes` and `missions`; optional ChromaDB collection `nova_episodic_logs` mirrors episodes and failures are swallowed.
- `hub/nova_learning.json` (override `NOVA_LEARNING_FILE`) holds corrections, feedback, alert priority, style.
- `hub/nova_slate.json` (override `NOVA_SLATE_FILE`) holds SLATE deadlines/notes.
- Legacy JSON files under `hub/`: `nova_tasks.json`, `nova_alerts.json`, `nova_actions.json`, `nova_learning.json`, `nova_slate.json`.

`POST /api/compliance/purge` with `{"confirm": true}` wipes episodes (`memory.purge_all()`), missions (`missions.purge_all()`), learning state (`learner.purge()`) and deletes the legacy JSON files via `purge_persisted_data()`. Tests must use isolated temporary state paths (`tests/conftest.py` sets `CHROMA_DIR`, `NOVA_LEARNING_FILE`, empty `NOVA_ACCESS_TOKEN`, dummy Gemini key, empty DeepSeek/OpenCode envs) so live user data is never touched.

## Logging / launcher / watchdog behavior

`scripts/nova_launcher.py` is the canonical runtime entry point. `startup_watchdog.py` delegates to `nova_launcher.main(["watch"])` and keeps compatibility helpers (`resolve_python`, `rotate_log`, `acquire_exclusive_lock`, `start_hidden`). Hub and HUD run as hidden background processes with rotating logs under `logs/`:

- `logs/hub.log`
- `logs/hud.log`
- `logs/startup-watchdog.log`

Log rotation keeps files under 2 MB with 5 backups (`rotate_crash_log` / `configure_logging`). Logs are gitignored. PID locks live under `runtime/` (`watchdog.lock`, `hub.lock`, `hud.lock`) using `msvcrt.locking`; the launcher clears stale locks only when they are not held. Launcher reads `hub/.env` + process env, honors `NOVA_PYTHON`, `HUB_HOST`/`HUB_PORT` (or `--host`/`--port`), passes matching `NOVA_HUB_WS`/`NOVA_HUB_HTTP` to the HUD, and opens the browser only with `--browser` or `NOVA_OPEN_BROWSER=1` (URL includes `#token=` when auth is set). `/health` reports `service`, `pid`, `instance_root` and `connected_spokes` so the launcher can distinguish this repo's Hub from a foreign service on the same port.

## Constraints (do not violate)

- The HUD must stay a compact translucent overlay: `HUD_WIDTH = 384`, `HUD_HEIGHT = 344` (within the 320–420 px width target), `FramelessWindowHint | WindowStaysOnTopHint | Tool`, `WA_TranslucentBackground` before `show()`, never maximized/fullscreen, docked via `availableGeometry()`, all ten buttons in the `QGridLayout` with no overlaps, rounded-region mask for click-through corners.
- `spoke_windows/nova_hud.py`, `spokes/windows_spoke.py`, `hub/core/command_executor.py` and `hub/core/policy.py` must remain **free of any Gemini/AI SDK imports** (`google.genai` etc.). Only `hub/core/providers/gemini_provider.py` may import `google.genai`, and `ProviderRouter.from_env()` imports it lazily. `hub/core/brain.py` and `hub/main.py` must not import `google.genai` directly.
- Keep the Gemini default model **`gemini-3.5-flash-lite`** (`DEFAULT_MODEL` / `GEMINI_DEFAULT_MODEL`). Do not change it. DeepSeek default is `deepseek-v4.1-flash-free` and only becomes selectable/active when configured (`DEEPSEEK_API_KEY` or localhost `DEEPSEEK_BASE_URL`/`OPENCODE_BASE_URL`).
- All OS/device command execution must go through `core.command_executor.execute_device_command` (allowlist + literal boolean confirmation for high-impact commands + flat scalar args). Never add shell/`eval`/`subprocess(shell=True)`. High-impact commands must never be exposed as `spoke_command` before confirmation (use `pending_command` + `command_confirmation_request`).
- `NOVA_ACCESS_TOKEN` must gate every `/api/*` route (middleware in `hub/main.py`) and every WebSocket (`/ws/audio`, `/ws/telemetry`, `/ws/live`) when set. Only `/health` and `/` stay public.
- Do not commit secrets: `hub/.env`, `venv/`, `logs/`, `runtime/`, `nova_memory_db/`, `nova_neural_vault.db`, and persisted JSON state files are gitignored.
- Windows-only code uses `msvcrt` for PID locks (see `acquire_exclusive_lock`, `acquire_hud_instance_lock`). Keep that pattern.
- Keep changes consistent with surrounding code; do not rewrite unrelated files.

## Running things

- Start Hub (from `hub/`): `& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -u -m uvicorn main:app --host 127.0.0.1 --port 8000` (default `HUB_HOST=127.0.0.1`)
- Health check: `http://127.0.0.1:8000/health` (returns `provider_status`, `models`, `policy`)
- Start HUD: `& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -u spoke_windows\nova_hud.py` (or `Start-Process pythonw.exe -ArgumentList '-u', '<repo>\spoke_windows\nova_hud.py'`). Env overrides: `NOVA_HUB_WS`, `NOVA_HUB_HTTP`, `NOVA_ACCESS_TOKEN`, `NOVA_HUD_AUTOCONNECT=0`, `NOVA_ENABLE_GLOBAL_HOTKEY=1`.
- Start Windows spoke: `& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe spokes\windows_spoke.py --hub ws://127.0.0.1:8000/ws/audio` (add `--token` when auth is enabled; `--block-high-impact` to refuse high-impact locally; `--no-mic` for command-receiver only).
- Run tests (from repo root): `& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -m pytest -q`
- Offline verifier: `& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\verify_nova.py` → `ALL_OFFLINE_CHECKS_PASSED`

## API highlights

- `GET /health` (public) → status, active model, policy status, `provider_status`, `models`, `voices`
- `GET /api/policy/status` → auth status (never token), active provider/tier, `tier_routes`, `allowed_models`, command allowlist/high-impact
- `POST /api/config/model` → switch model (allowlisted/configured only)
- `POST /api/decode` (multipart audio; `platform`, `response_format=json|text|sse`, `model`) and WS `/ws/audio` (PCM streaming; control frames `{"action": "start"|"stop"|"ping", ...}`)
- `POST /api/vision/analyze` (multipart image), `POST /api/tts/speak` (`text`, `voice`, `style`), `POST /api/agent/chat` (`message`, `history`, `model`)
- Memory: `GET /api/memory/search?q=...`, `/api/memory/recent`, `/api/memory/stats`, `/api/memory/graph`, `/api/memory/export`, `POST /api/memory/{id}/pin`, `DELETE /api/memory/{id}`
- Missions: `GET/POST /api/missions`, `PATCH/DELETE /api/missions/{id}`
- Spokes: `GET /api/spokes`, `POST /api/spokes/dispatch` (`command`, `args`, `confirmed`, `target_spoke_id`), `GET /api/telemetry`
- Learning: `POST /api/learn/correction`, `POST /api/learn/feedback`, `GET /api/learn/snapshot`
- Compliance: `POST /api/compliance/purge` (requires literal `{"confirm": true}`)
- WebSockets: `/ws/audio`, `/ws/telemetry`, `/ws/live` (token via `?token=` or `Authorization` header; unauthorized closes with code `1008`)

When `NOVA_ACCESS_TOKEN` is non-empty, every `/api/*` request requires `Authorization: Bearer <token>` or `?token=<token>`. The browser Command Deck (`hub/static/app.js`) attaches the token automatically: `#token=...` / `?token=...` is stored in `localStorage` (`nova_access_token`) and stripped from the URL, every `apiFetch()` call adds `Authorization: Bearer`, telemetry WebSocket URLs use `?token=`, 401/1008 opens the AUTH modal, and vault export uses authenticated blob download. Top-bar AUTH button opens the token modal to update/clear it. Never log or render the token.

## Code conventions

- Python 3.11+ syntax (e.g., `X | None`).
- Async FastAPI endpoints use `async def` and `await` on `asyncio.to_thread(...)`-wrapped sync helpers.
- All API payloads pass through `strip_sensitive_fields` / `redact_sensitive_info` before persisting or returning.
- High-impact device commands require explicit literal confirmation; approval-gated actions never execute in the orchestrator without `cmd_decision.approved`.
- State writes use atomic replace (`tmp` file + `replace`).
- Provider code lives under `hub/core/providers/`; business logic talks to `ModelProvider` / `ProviderRouter` only. Add new providers with capability flags + offline mock-transport tests.
- Tests must be fully offline (mocks, fake transports, `NullBackend`, temp dirs) and must not touch live vaults, `hub/.env` secrets, or the network.
