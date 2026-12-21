# N.O.V.A. Agent OS v5.0 — HYPERION

**Neural Omni-Sensory Virtual Architecture** — a realistic, sci-fi grade multimodal accessibility Agent OS engineered for hearing-impaired users and bilingual Roman Urdu (Latin script) / English workflows.

## Key Capabilities (v5.0 HYPERION)

1. **Sci-Fi Aerospace Holodeck Command Deck (`http://127.0.0.1:8000`)**
   - **60fps 3D-Projected Quantum Neural Core** with real-time 64-band circular WebAudio FFT spectrum and state-reactive plasma physics (`IDLE`, `LISTENING`, `THINKING`, `HAPPY`, `CALM`, `ALERT`, `URGENT`).
   - **Live Bilingual Roman Urdu Teleprompter**: Strict Latin-script Roman Urdu transcript + English mirror + **Aasan Khulasa** action bullets + speaker tone/pace/intent + extracted entities + calibrated **Urgency Index (0–100)**.
   - **Environmental Acoustic Hazard Radar & Visual Strobe**: Detects non-speech cues (`siren`, `fire_alarm`, `smoke_alarm`, `doorbell`, `knocking`, `scream`, `crash`, `crying`) and triggers a full-screen crimson accessibility strobe on urgent alerts (`urgency >= 75`).
   - **Hands-Free Auto-VAD Sentry**: Automatically captures and decodes speech on silence — plus push-to-talk (`Space`) and drag-and-drop audio decoding (`.ogg`, `.m4a`, `.wav`, `.mp3`, `.webm`).

2. **Policy Guardrails & Model Tier Routing (`hub/core/policy.py`)**
   - Optional `NOVA_ACCESS_TOKEN` constant-time Bearer / WebSocket token verification (`GET /api/policy/status` exposes status without leaking secrets).
   - Explicit `device_command` allowlist with operator confirmation gating for high-impact actions (`lock_screen`, `go_home`, `flash_alert`) in both HUD and Windows spoke.
   - Latency/cost-tier routing: `fast` (`gemini-3.5-flash-lite`, default), `balanced` (`gemini-4-hydrogen`), `tactical` (`gemini-4-neon`), `max` (`gemini-4-carbon`).
   - Automatic Latin-script sanitizer stripping stray Arabic/Urdu or Devanagari characters.

3. **Two-Way Expressive Voice Synthesis (Gemini 3.8 TTS)**
   - Tap AI-generated Roman Urdu quick-reply chips or type custom text to speak aloud via `gemini-3.8-flash-lite-tts` (`Kore`, `Puck`, `Fenrir`, `Aoede`, `Charon`, `Zephyr`) with instant browser WebSpeech fallback.

4. **Optical Vision Cortex & Hybrid Neural Memory Constellation**
   - Live camera targeting HUD with scanning laser reticle, 8s Auto-Sentry, image upload, OCR extraction, and visual hazard alerts.
   - Crash-proof SQLite Hybrid Vector Vault (`nova_neural_vault.db`) with offline word+trigram cosine search, interactive force-directed Constellation Graph, pinning, and JSON export (`chromadb` optional).

5. **Native Windows Tactical Spoke (`spokes/windows_spoke.py`)**
   - Exponential WebSocket reconnect backoff, policy confirmation awareness for high-impact commands, native Win32 hardware control (`volume_up`, `volume_down`, `mute`, `play_pause`, `go_home`, `lock_screen`, `flash_alert`), and automatic clipboard copy.

---

## Quick Start

### 1. Configure Environment
Copy `.env.example` to `hub/.env` and set `GEMINI_API_KEY` (plus optional `NOVA_ACCESS_TOKEN` to require Bearer/query authentication on REST & WebSockets).

### 2. Launch N.O.V.A. Hyperion Hub + Command Deck
Double-click `start_nova.bat`, or run in PowerShell:
```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os\hub
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```
Open **http://127.0.0.1:8000** (if port `8000` is already in use, launch with `--port 8050` and open **http://127.0.0.1:8050**).

### 3. Optional: Connect the Native Windows OS Spoke
```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os
python spokes/windows_spoke.py --hub ws://127.0.0.1:8000/ws/audio
# If using port 8050 fallback:
python spokes/windows_spoke.py --hub ws://127.0.0.1:8050/ws/audio
# If NOVA_ACCESS_TOKEN is set:
python spokes/windows_spoke.py --hub ws://127.0.0.1:8000/ws/audio --token YOUR_TOKEN
```

---

## Offline Verification & Benchmarks (Zero API Credits)

```powershell
cd C:\Users\Dell\Documents\nova_agent_os\nova_agent_os
python scripts/verify_nova.py
python scripts/benchmark_nova.py --offline
```
Benchmark output is saved to `docs/evaluation_results.md`.

> **Repository Note**: Git is not yet initialized in this directory. Once you run `git init`, `.gitignore` automatically excludes `hub/.env`, `nova_neural_vault.db`, `nova_memory_db/`, `__pycache__/`, `hub/venv/`, and `*.log`.
