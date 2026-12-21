# N.O.V.A. Agent OS v5.0 — HYPERION

**Neural Omni-Sensory Virtual Architecture** — a local-first, sci-fi grade multimodal accessibility Agent OS engineered for hearing-impaired users and bilingual Roman Urdu (Latin script) / English workflows.

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the Control Plane vs Runtime Plane design.

## Key Capabilities (v5.0 HYPERION)

1. **Sci-Fi Aerospace Holodeck Command Deck (`http://127.0.0.1:8000`)**
   - **60fps 3D-Projected Quantum Neural Core** with real-time 64-band circular WebAudio FFT spectrum and state-reactive plasma physics (`IDLE`, `LISTENING`, `THINKING`, `HAPPY`, `CALM`, `ALERT`, `URGENT`).
   - **Live Bilingual Roman Urdu Teleprompter**: Strict Latin-script Roman Urdu transcript + English mirror + **Aasan Khulasa** action bullets + speaker tone/pace/intent + extracted entities + calibrated **Urgency Index (0–100)**.
   - **Environmental Acoustic Hazard Radar & Visual Strobe**: Detects non-speech cues (`siren`, `fire_alarm`, `smoke_alarm`, `doorbell`, `knocking`, `scream`, `crash`, `crying`) and triggers a full-screen crimson accessibility strobe on urgent alerts (`urgency >= 75`).
   - **Hands-Free Auto-VAD Sentry**: Automatically captures and decodes speech on silence — plus push-to-talk (`Space`) and drag-and-drop audio decoding (`.ogg`, `.m4a`, `.wav`, `.mp3`, `.webm`).

2. **Pluggable Model Providers — DeepSeek + Gemini (`hub/core/providers/`)**
   - `ModelProvider` interface with `GeminiProvider` (`google-genai`: audio, vision, TTS, live) and `DeepSeekProvider` (OpenAI-compatible `httpx` client for DeepSeek cloud or a local OpenCode proxy; chat + optional vision).
   - `ProviderRouter` maps latency/cost tiers `fast` / `balanced` / `tactical` / `max` to `(provider, model)` and falls back to the next configured capable provider on failure.
   - `NOVA_MODEL_PROVIDER=auto` (default): **DeepSeek becomes the default text provider when configured** (`DEEPSEEK_API_KEY`, or a localhost `DEEPSEEK_BASE_URL` / `OPENCODE_BASE_URL`); otherwise Gemini stays the default with `gemini-3.5-flash-lite`.
   - Modality routing: audio decode, vision, TTS and live transcription require Gemini capabilities; chat prefers DeepSeek when active. `hub/core/brain.py` contains no direct `google-genai` import.

3. **Security & Policy Guardrails (`hub/core/policy.py`, `hub/core/command_executor.py`)**
   - Optional `NOVA_ACCESS_TOKEN` enforced on **every** `/api/*` route and WebSocket handshake (constant-time check; `GET /health` and `/` stay public).
   - Localhost-only CORS by default (`NOVA_CORS_ORIGINS` for explicit extras), strict upload size / content-type limits, regex-validated IDs/platforms, Pydantic request schemas and WebSocket frame validation.
   - **Single OS command choke point** (`execute_device_command`): regex + allowlist (`none`, `volume_up`, `volume_down`, `mute`, `go_home`, `flash_alert`, `open_settings`, `lock_screen`, `take_note`, `play_pause`), flat scalar args validation, and literal boolean confirmation for high-impact commands (`lock_screen`, `go_home`, `flash_alert`). There is no shell execution.
   - Held high-impact commands are never exposed as executable `spoke_command`; the Hub surfaces them via `pending_command` + `command_confirmation_request`.
   - Automatic Latin-script sanitizer stripping stray Arabic/Urdu or Devanagari characters, plus PII/credential redaction before persistence.

4. **Two-Way Expressive Voice Synthesis (Gemini 3.8 TTS)**
   - Tap AI-generated Roman Urdu quick-reply chips or type custom text to speak aloud via `gemini-3.8-flash-lite-tts` (`Kore`, `Puck`, `Fenrir`, `Aoede`, `Charon`, `Zephyr`) with instant browser WebSpeech fallback.

5. **Optical Vision Cortex & Hybrid Neural Memory Constellation**
   - Live camera targeting HUD with scanning laser reticle, 8s Auto-Sentry, image upload, OCR extraction, and visual hazard alerts.
   - Crash-proof SQLite Hybrid Vector Vault (`nova_neural_vault.db`) with offline word+trigram cosine search, interactive force-directed Constellation Graph, pinning, and JSON export (`chromadb` optional mirror).

6. **Transparent PyQt6 Windows HUD (`spoke_windows/nova_hud.py`)**
   - Frameless, always-on-top, translucent dark-glass overlay (384×344) docked to the bottom-right of `QScreen.availableGeometry()` (multi-monitor + native HiDPI aware), with `WA_TranslucentBackground` + `WA_NoSystemBackground` and no white flash.
   - Procedural orb with distinct idle / listening / thinking / speaking / error / hub-offline states; one `QGridLayout` holds all ten focusable controls (`SYS`, `SCAN`, `MIC`, `TASKS`, `VOL+`, `VOL-`, `PURGE`, `HOME`, `PATROL`, `CORRECT`) with icons, tooltips and hover/pressed/focus styling. Rounded-region mask keeps corners click-through.
   - Non-blocking background WebSocket link with exponential reconnect backoff and silent offline/auth toasts; drag to move, snap-to-edge + persisted position (`runtime/hud_position.json`), idle peek/patrol and hidden-window animation pause.
   - High-impact approvals (`HOME`/`PURGE` and Hub `command_confirmation_request`) use a dark approval card with Approve/Deny, countdown auto-deny and cancel; `CORRECT` uses an inline dark correction form. All OS execution goes through `core/command_executor.py`; **no Gemini/AI SDK imports**.

7. **Authenticated Command Deck Browser UI (`hub/static/`)**
   - Token plumbing for `NOVA_ACCESS_TOKEN`: `#token=...` / `?token=...` links (stripped from the URL after storing in `localStorage`), an AUTH token modal, `Authorization: Bearer` on every API call, `?token=` on telemetry WebSockets, 401 prompt, and authenticated blob export.
   - Provider/model indicator (DEEPSEEK / GEMINI) with dynamic model catalog, session controls, plus an **ADAPT** view for adaptive-learning corrections/feedback, provider routing visibility, vault summary and two-step privacy purge.

8. **Native Windows Tactical Spoke (`spokes/windows_spoke.py`)**
   - Exponential WebSocket reconnect backoff, policy confirmation awareness (`confirmed` flag from the Hub), native Win32 hardware control via the shared command executor, and automatic clipboard copy.

---

## Quick Start

### 1. Configure Environment
Copy `.env.example` to `hub/.env` and set `GEMINI_API_KEY` (required for audio/vision/TTS/live). Optionally configure DeepSeek (see below) and set `NOVA_ACCESS_TOKEN` to require authentication on REST & WebSockets.

### 2. Single-Command Launch (Hub + HUD, optional browser)
Double-click `start_nova.bat` (or `start_nova_all.bat` to also open the Command Deck in the default browser), or run:
```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\nova_launcher.py start
# Other lifecycle commands:
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\nova_launcher.py status
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\nova_launcher.py stop
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\nova_launcher.py restart --browser
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\nova_launcher.py watch      # foreground supervisor (used by startup_watchdog.py)
```
- `start` resolves the interpreter (`NOVA_PYTHON` → `hub/venv` → `venv` → `sys.executable`), reads `hub/.env`, cleans stale unlocked locks, detects whether port `8000` already hosts this N.O.V.A. Hub or a foreign service (exits clearly instead of killing it), starts the Hub hidden, waits for `/health`, then starts the HUD with matching `NOVA_HUB_WS` / `NOVA_HUB_HTTP`. Optional flags: `--port 8050`, `--host 127.0.0.1`, `--no-hud`, `--browser` / `--no-browser` (browser only opens when requested or `NOVA_OPEN_BROWSER=1`), `--foreground`, `--timeout`, `--verbose`.
- Logs go to `logs/hub.log`, `logs/hud.log`; PID/lock/state files live in `runtime/`.
- Open **http://127.0.0.1:8000** (if port `8000` is already in use, launch with `--port 8050` and open **http://127.0.0.1:8050**). The default bind is `127.0.0.1`; set `HUB_HOST=0.0.0.0` only on trusted LANs.
- Manual Hub start (same port contract):
```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os\hub
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -u -m uvicorn main:app --host 127.0.0.1 --port 8000
```

### 3. Use DeepSeek (default text provider) via OpenCode or DeepSeek Cloud
Set any of the following in `hub/.env`:

```dotenv
# Option A — local OpenCode / OpenAI-compatible proxy (no API key needed for localhost)
DEEPSEEK_BASE_URL=http://127.0.0.1:4096/v1
DEEPSEEK_MODEL=deepseek-v4.1-flash-free

# Option B — DeepSeek cloud
DEEPSEEK_API_KEY=your_deepseek_key
# DEEPSEEK_BASE_URL=https://api.deepseek.com/v1   # default when unset

NOVA_MODEL_PROVIDER=auto          # auto | deepseek | gemini
# DEEPSEEK_MODEL_FAST=...         # optional per-tier overrides
# DEEPSEEK_MODEL_BALANCED=...
# DEEPSEEK_MODEL_TACTICAL=...
# DEEPSEEK_MODEL_MAX=...
# DEEPSEEK_SUPPORTS_VISION=0      # set 1 if your endpoint accepts image_url parts
```

- With `NOVA_MODEL_PROVIDER=auto` (or `deepseek`), chat requests route to DeepSeek and fall back to Gemini if DeepSeek errors. Audio/vision/TTS/live requests still use Gemini (DeepSeek raises a capability error and the router falls back).
- With `NOVA_MODEL_PROVIDER=gemini`, Gemini remains the default even when DeepSeek is configured.
- `GET /health` and `GET /api/policy/status` report `active_provider`, `default_provider`, `tier_routes`, `allowed_models` and `provider_status`.

### 4. HUD Lifecycle, Positioning & Recovery
```powershell
# Started automatically by scripts/nova_launcher.py start; to run standalone:
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe spoke_windows\nova_hud.py
# Or hidden without a console:
Start-Process pythonw.exe -ArgumentList '-u', 'C:\Users\Dell\Documents\nova_agent_os\nova_agent_os\spoke_windows\nova_hud.py'
```
- HUD environment overrides: `NOVA_HUB_WS` (default `ws://127.0.0.1:8000/ws/audio?platform=windows`), `NOVA_HUB_HTTP` (derived from WS URL), `NOVA_ACCESS_TOKEN` (auto-loaded from `hub/.env`), `NOVA_ENABLE_GLOBAL_HOTKEY=1` (opt-in `Ctrl+Alt+N`), `NOVA_HUD_AUTOCONNECT=0` (headless tests), `NOVA_HUD_RESTORE_POSITION=0` / `NOVA_HUD_SAVE_POSITION=0`, `NOVA_RUNTIME_DIR` (state dir override).
- The HUD starts cleanly even when the Hub is down: it shows a quiet offline orb/status, reconnects in a background thread with exponential backoff, and switches to ONLINE when the Hub appears. Drag the panel/orb to move, release to snap to the nearest screen edge and persist to `runtime/hud_position.json`; it returns to the bottom-right on a disconnected monitor or geometry/DPI change.
- `startup_watchdog.py` delegates to `scripts/nova_launcher.py watch` and keeps the Hub + HUD supervised hidden at logon with rotating logs under `logs/`.

### 5. Optional: Connect the Native Windows OS Spoke
```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os
python spokes/windows_spoke.py --hub ws://127.0.0.1:8000/ws/audio
# If using port 8050 fallback:
python spokes/windows_spoke.py --hub ws://127.0.0.1:8050/ws/audio
# If NOVA_ACCESS_TOKEN is set (also read from the environment automatically):
python spokes/windows_spoke.py --hub ws://127.0.0.1:8000/ws/audio --token YOUR_TOKEN
# High-impact commands are executed only when the Hub confirms them; add
# --block-high-impact to refuse them locally as well.
```

### 6. Authentication (`NOVA_ACCESS_TOKEN`)
When `NOVA_ACCESS_TOKEN` is non-empty, every `/api/*` request requires `Authorization: Bearer <token>` or `?token=<token>`, and every WebSocket (`/ws/audio`, `/ws/telemetry`, `/ws/live`) requires `?token=<token>` (or an `Authorization` header). The HUD and Windows spoke read the token from `hub/.env`/environment.

The browser Command Deck handles the token natively:
- Launcher `--browser` opens `http://127.0.0.1:8000/#token=<token>`; the deck stores it in `localStorage` (`nova_access_token`) and immediately strips it from the address bar/history. `?token=<token>` is also accepted.
- Every fetch uses the `Authorization: Bearer` header; telemetry WebSocket URLs append `?token=`; vault export downloads via authenticated blob fetch; a 401/1008 close opens the AUTH modal.
- Click **AUTH / TOKEN SET / AUTH REQ** in the top bar to update or clear the stored token. The token is never rendered into logs or DOM text.

### 7. Next.js Command Deck (`web/`) — Optional
An AgentWatch-grade Next.js (App Router, TypeScript, Tailwind CSS v4) Command Deck is available alongside the built-in FastAPI UI (`hub/static/`). It keeps `/api/decode`, `/ws/audio`, and `/ws/telemetry` backward-compatible and does not affect existing launchers.

```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os\web
npm install
npm run dev      # http://localhost:3000
# Production check:
npm run lint
npm run build
```

- **Hub Connection & Fallback**: Defaults to `http://127.0.0.1:8000` with automatic fallback probing to `http://127.0.0.1:8050`. Override with `NEXT_PUBLIC_HUB_URL` (e.g. `http://127.0.0.1:8050`) if needed.
- **Auth**: Optional `NOVA_ACCESS_TOKEN` is supported via the top-bar **AUTH** modal, `Authorization: Bearer` headers, `?token=` on WebSockets, and `#token=...` / `?token=...` URL stripping.
- **Accessibility & UX**: Deep-space obsidian glassmorphism (`#02060f`), `tabular-nums` telemetry, collapsible left rail (`Acoustic`, `Vision`, `Memory`, `Agent`, `Mesh`, `Adapt`), slide-over **Tactical Missions** drawer, Roman Urdu (Latin script only) + English + **Aasan Khulasa**, `Aa+` caption scaling, one-tap TTS / WebSpeech fallback, and full-screen crimson hazard strobe (`urgency >= 75`).

---

## Tests & Offline Verification (Zero API Credits)

```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe -m pytest -q
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\verify_nova.py
& C:\Users\Dell\nova_agent_os\hub\venv\Scripts\python.exe scripts\benchmark_nova.py --offline
```

- The pytest suite is fully offline (mocks/fake transports only, isolated temp state via `tests/conftest.py`): security/auth/validation (`test_security.py`), provider routing & fallback (`test_providers.py`), orchestrator pipelines (`test_orchestrator.py`), memory vault + ChromaDB mock/fallback & missions (`test_memory.py`), adaptive learning (`test_learning.py`), HUD headless geometry/policy (`test_hud.py`), and v5 API contracts (`test_nova_v5.py`). Pre-v5 tests under `tests/legacy/` target removed endpoints and are excluded via `pytest.ini` / `tests/conftest.py`.
- HUD tests run with `QT_QPA_PLATFORM=offscreen` and `NOVA_HUD_AUTOCONNECT=0`.
- `scripts/verify_nova.py` is provider-aware and prints `ALL_OFFLINE_CHECKS_PASSED`; benchmark output is saved to `docs/evaluation_results.md`.

> **Repository Note**: `.gitignore` excludes `hub/.env`, `nova_neural_vault.db`, `nova_memory_db/`, `__pycache__/`, `venv/`, `runtime/`, `logs/`, and the persisted JSON state files. Never commit real keys or tokens.
