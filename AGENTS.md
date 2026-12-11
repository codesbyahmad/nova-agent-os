# CLAUDE.md — Repository Guide for AI Coding Agents

This file gives AI coding agents (Claude, Cursor, etc.) the full context needed to work safely in this repository. Keep it in sync with the code.

## Project: N.O.V.A. Agent OS

A local-first, Windows-based personal assistant ("Agent OS"). It has:

- A **Neural Hub** (FastAPI + uvicorn) that decodes spoken Urdu/English audio via Google Gemini and exposes REST + WebSocket APIs.
- A transparent **Windows HUD** (PyQt6) — a 270×270 robot window that peeks toward the nearest screen edge after ~5 s idle and restores on hover/interaction.
- **Mobile spokes**: an Android floating overlay (`spoke_mobile/android/`) and an iOS setup guide (`spoke_mobile/ios_shortcut_guide.md`).
- A **watchdog** (`startup_watchdog.py`) that starts the Hub and HUD hidden at login.
- Episodic memory (ChromaDB), adaptive learning (vocabulary corrections / feedback scoring), tasks & sentinel alerts with P1_CRITICAL / P2_ACTION / P3_ARCHIVE prioritization, approval-gated actions, and UOL SLATE deadline import (ICS + notes).

## Tech stack

- Python 3.11 (venv: `C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe`)
- FastAPI, uvicorn, pydantic, python-multipart, websockets
- `google-genai` — the default model is **`gemini-3.5-flash-lite`** (set via `GEMINI_MODEL` or the built-in default in `hub/core/brain.py`)
- chromadb (episodic memory persistence)
- PyQt6 (Windows HUD), icalendar (SLATE ICS import)
- pytest / FastAPI `TestClient` for tests (run with `hub\venv\Scripts\python.exe -m pytest`)

## Repository layout

```text
C:\Users\Dell\nova_agent_os\
  CLAUDE.md / AGENTS.md   — this guide (mirrors)
  startup_watchdog.py       — watchdog: starts Hub (hidden uvicorn) and HUD (pythonw)
  README.md
  hub/
    main.py                 — FastAPI app + all API routes + WebSocket /ws/audio
    requirements.txt
    render.yaml
    .env                    — GEMINI_API_KEY, GEMINI_MODEL, HUB_HOST/HUB_PORT, CHROMA_DIR, NOVA_ACCESS_TOKEN
    core/
      brain.py              — Gemini inference (default model: gemini-3.5-flash-lite), audio container sniffing
      orchestrator.py       — audio pipeline (context → infer → redact → store episode → respond)
      memory.py             — ChromaDB episodic store
      learning.py           — AdaptiveLearner (corrections, feedback scoring, prompt context)
      compliance.py         — PII redaction / credential stripping / purge helper
      slate_sync.py        — SlateStore (ICS import, notes, deadline listing)
    nova_memory_db/         — ChromaDB persistence (gitignored)
    runtime/                — hub PID lock (gitignored)
    nova_tasks.json         — persisted tasks (gitignored)
    nova_alerts.json        — persisted sentinel alerts (gitignored)
    nova_actions.json       — persisted actions, keyed by action_id (gitignored)
    nova_learning.json      — persisted learning state (gitignored)
    nova_slate.json         — persisted SLATE deadlines/notes (gitignored)
  spoke_windows/
    nova_hud.py             — PyQt6 HUD (270×270 robot); must not import any Gemini/AI SDK
    requirements.txt
  spoke_mobile/
    android/                — NovaOverlayService.kt, layout XML
    ios_shortcut_guide.md
  tests/                   — pytest suite (test_hub_core.py etc.)
  runtime/                 — PID lock files (gitignored)
  logs/                    — rotating logs from watchdog + child processes (gitignored)
```

## Persisted JSON state (important)

Persisted JSON state lives under `hub/`:

- `hub/nova_tasks.json` (tasks)
- `hub/nova_alerts.json` (sentinel alerts)
- `hub/nova_actions.json` (actions, keyed by `action_id`)
- `hub/nova_learning.json` (corrections/feedback/alert priority/style)
- `hub/nova_slate.json` (SLATE deadlines/notes)

All of these are **wiped by `POST /api/compliance/purge`** (which also purges ChromaDB episodic memory via the memory store and deletes the JSON files listed above). Tests must use isolated temporary state paths (monkeypatch the module-level path constants or set `NOVA_LEARNING_FILE` / `NOVA_SLATE_FILE` / `CHROMA_DIR`) so live user data is never touched.

## Logging / watchdog behavior

`startup_watchdog.py` starts the Hub and HUD as hidden background processes and routes their stdout/stderr to rotating log files under `logs/`:

- `logs/hub.log`
- `logs/hud.log`
- `logs/startup-watchdog.log`

The watchdog log rotation keeps files under 2 MB with 5 backups (see `rotate_crash_log` / `configure_logging`). These logs are excluded by `.gitignore`, so logon or silent runtime faults remain diagnosable locally.

## Constraints (do not violate)

- The HUD window must stay exactly **270x270** (window and robot dimensions baked into `nova_hud.py`).
- `spoke_windows/nova_hud.py` must remain **free of any Gemini/AI SDK imports** (no `google.genai`, no genai imports). The Hub (`hub/main.py`, `hub/core/brain.py`) owns all Gemini usage.
- The default model is **`gemini-3.5-flash-lite`** (see `hub/core/brain.py`). Do not change the default model value.
- Do not commit secrets: `.env`, `venv/`, `logs/`, `runtime/`, `nova_memory_db/`, or the persisted JSON state files are all gitignored.
- Windows-only code uses `msvcrt` for PID locks (see `acquire_hub_instance_lock`, `acquire_exclusive_lock`). Keep that pattern.

## Running things

- Start Hub (from `hub/`): `& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -u -m uvicorn main:app --host 127.0.0.1 --port 8000`
- Health check: `http://127.0.0.1:8000/health`
- Start HUD: `Start-Process pythonw.exe -ArgumentList '-u', 'C:\Users\Dell\nova_agent_os\spoke_windows\nova_hud.py'`
- Run tests: `C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -m pytest` (from repo root).

## API highlights

- `GET /health` → `{"status": "online", ...}`
- `POST /api/decode` (multipart audio; `platform`, `response_format` json/text/sse) and `GET/POST /ws/audio` (WebSocket PCM streaming; control messages `{"action": "start"|"stop", ...}`)
- `GET /api/memory/search?q=...`, `POST /api/learn/correction`, `POST /api/learn/feedback`
- `GET/POST /api/tasks`, `POST /api/sentinel/ingest`
- `POST /api/slate/import-ics`, `POST /api/slate/ingest-notes`, `GET /api/slate/deadlines`
- `POST /api/copilot/assist`
- `POST /api/actions/approve`, `POST /api/actions/reject`, `GET /api/actions`
- `POST /api/compliance/purge`

All mutating/purging endpoints accept an optional `NOVA_ACCESS_TOKEN` Bearer header when `NOVA_ACCESS_TOKEN` is set.

## Code conventions

- Python 3.11+ syntax (e.g., `X | None`).
- Async FastAPI endpoints use `async def` and `await` on `asyncio.to_thread(...)`-wrapped sync helpers.
- All API payloads pass through `strip_sensitive_fields` / `redact_sensitive_info` before persisting or returning.
- High-impact actions require explicit approval through `/api/actions/approve` or `/api/actions/reject`.
- State writes use atomic replace (`tmp` file + `replace`).
