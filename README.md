# N.O.V.A. Agent OS

N.O.V.A. Agent OS is a local-first Windows personal assistant with a neural Hub, a transparent 270×270 robot HUD, mobile spokes, episodic memory, learning corrections, tasks, approval-gated actions, and UOL SLATE deadline support.

## Features

- Neural Roman Urdu transcription and summaries
- Privacy-safe episodic memory
- Personal vocabulary corrections and feedback scoring
- Tasks, sentinel alerts, and P1/P2/P3 prioritization
- Engineering, code, and study assistance
- Human approval for high-impact actions
- Windows 11 holographic HUD
- Android overlay spoke and iOS Shortcut guide
- Watchdog-managed Hub and HUD startup

## Repository Layout

```text
CLAUDE.md / AGENTS.md   — repository guide for AI coding agents
startup_watchdog.py       — watchdog: starts Hub (hidden uvicorn) and HUD (pythonw)
README.md
tests/                    — pytest suite (test_hub_core.py etc.)
hub/
  core/
    brain.py              — Gemini inference (default model: gemini-3.5-flash-lite)
    orchestrator.py       — audio pipeline
    memory.py             — ChromaDB episodic store
    learning.py           — adaptive learning (corrections/feedback)
    compliance.py         — PII redaction / credential stripping
    slate_sync.py         — SLATE deadlines/notes (ICS import)
  main.py                 — FastAPI app + all API routes + WebSocket /ws/audio
  requirements.txt
  render.yaml
  .env                    — GEMINI_API_KEY, GEMINI_MODEL, HUB_HOST/HUB_PORT, CHROMA_DIR, NOVA_ACCESS_TOKEN
spoke_windows/
  nova_hud.py             — PyQt6 HUD (270x270 robot); no Gemini/AI SDK imports
  requirements.txt
spoke_mobile/
  android/
  ios_shortcut_guide.md
runtime/                  — PID lock files (gitignored)
logs/                     — rotating logs from watchdog + child processes (gitignored)
```

## Local Requirements

- Windows 10 or 11
- Python 3.11
- A Google Gemini API key
- Optional: `NOVA_ACCESS_TOKEN` for protected API routes

The workspace-standardized environment is:

```text
C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe
```

## Hub Setup

Create `hub/.env`:

```env
GEMINI_API_KEY=your_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
NOVA_ACCESS_TOKEN=
HUB_HOST=127.0.0.1
HUB_PORT=8000
CHROMA_DIR=./nova_memory_db
```

Start the Hub:

```powershell
Set-Location C:\Users\Dell\nova_agent_os\hub
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -u -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Health check:

```text
http://127.0.0.1:8000/health
```

## Windows HUD

Start the HUD without a console window:

```powershell
Start-Process `
  -FilePath C:\Users\Dell\nova_agent_os\hub\venv\Scripts\pythonw.exe `
  -ArgumentList '-u','C:\Users\Dell\nova_agent_os\spoke_windows\nova_hud.py'
```

The robot window remains `270×270`. It peeks toward the nearest screen edge after approximately five seconds of idle time and restores on hover or interaction.

Permanent startup is managed by `startup_watchdog.py`, registered through the current user's Windows Run registry entry.

## Reliability and Security

- The watchdog and Hub/HUD use local PID locks to prevent duplicate long-running processes.
- Child process output is captured under `logs/` with rotating 2 MB log files.
- The watchdog uses exponential restart backoff to avoid rapid crash loops.
- Set `NOVA_ENABLE_GLOBAL_HOTKEY=1` to opt in to the `Ctrl+Alt+N` global hotkey (registered with Win32 `RegisterHotKey` and unregistered via `UnregisterHotKey` during clean HUD shutdown). It is disabled by default for hosted/remote Windows sessions. Hotkey-style commands (VOL+, VOL-, HOME) are also exposed through the in-window orbital buttons, and `go_home` uses the Win+D hotkey via pyautogui.
- Set `NOVA_ACCESS_TOKEN` to require Bearer authentication on protected and mutating API routes.
- SLATE imports preserve ISO or floating-time timestamp semantics and include `last_synced_at` freshness metadata.

## Privacy and Approval

N.O.V.A. redacts:

- OTPs
- Password and bearer credentials
- Card numbers
- CNIC-like identifiers
- Sensitive credential payload fields

High-impact actions require explicit approval through:

- `POST /api/actions/approve`
- `POST /api/actions/reject`

Stored memory, tasks, alerts, actions, learning data, and SLATE data can be removed through:

- `POST /api/compliance/purge`

## Main API Routes

```text
GET  /health
POST /api/decode
GET  /api/memory/search
POST /api/compliance/purge
POST /api/learn/correction
POST /api/learn/feedback
GET  /api/tasks
POST /api/tasks
POST /api/sentinel/ingest
POST /api/slate/import-ics
POST /api/slate/ingest-notes
GET  /api/slate/deadlines
POST /api/copilot/assist
POST /api/actions/approve
POST /api/actions/reject
```

## Render Deployment

`hub/render.yaml` starts the Hub with:

```text
uvicorn main:app --host 0.0.0.0 --port $PORT
```

Configure `GEMINI_API_KEY`, `GEMINI_MODEL`, and optionally `NOVA_ACCESS_TOKEN` in the Render dashboard. Do not upload `.env` or credentials to Git.

## GitHub

Repository:

```text
https://github.com/codesbyahmad/nova-agent-os
```
