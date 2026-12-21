# Release Checklist — N.O.V.A. Agent OS v5.0.0 ("HYPERION")

## Verified Offline (Zero API Credits)
- **Syntax & Compilation**: `python -m py_compile` passes across `hub/main.py`, `hub/core/policy.py`, `hub/core/orchestrator.py`, `spokes/windows_spoke.py`, `scripts/verify_nova.py`, and `scripts/benchmark_nova.py`.
- **Policy Guardrails (`hub/core/policy.py`)**:
  - Optional constant-time `NOVA_ACCESS_TOKEN` Bearer/query authentication verified (`401` without token, `200` with token, raw secret never exposed).
  - Explicit `device_command` allowlist and high-impact confirmation gating (`lock_screen`, `go_home`, `flash_alert`) verified on `/api/spokes/dispatch` (`confirmation_required` when unconfirmed, `dispatched` when `confirmed: true`).
  - Legacy model rejection (`gemini-2.5-*`, `2.0-*`, `1.5-*`) and tier routing (`fast` → `gemini-3.5-flash-lite`, `balanced` → `gemini-4-hydrogen`, `tactical` → `gemini-4-neon`, `max` → `gemini-4-carbon`) verified.
  - Strict Roman Urdu Latin-script validator/sanitizer strips Arabic/Urdu and Devanagari script.
- **Deterministic Offline Benchmark (`scripts/benchmark_nova.py --offline`)**: **40/40 passed (100.0%)** — see `docs/evaluation_results.md`.
- **Local Route & Vault Smoke Check**:
  - `GET /health` → `200` (`HYPERION` `5.0.0`, `policy` summary present)
  - `GET /api/policy/status` → `200` (`tier=fast`, high-impact list exposed, secret redacted)
  - `GET /api/memory/recent` → `200` (**3 episodes**, baseline intact: `nova_1797111532_b217d2`, `nova_1797112084_7a9d4c`, `nova_1797112115_29bbd4`)
  - `GET /api/missions` → `200` (`0` active missions)
  - `POST /api/spokes/dispatch` (`lock_screen`, `flash_alert`) → `confirmation_required` unconfirmed, `dispatched` confirmed (0 spokes attached, no host side effects)
- **Port Note**: `127.0.0.1:8000` was occupied during local smoke verification; use `127.0.0.1:8050` as the fallback port when starting the Hub (`python -m uvicorn main:app --host 127.0.0.1 --port 8050`).

## Requires Live `GEMINI_API_KEY` Check
The following end-to-end multimodal paths are wired and schema-validated offline, and still require a live Gemini API key check against a running Hub before tagging a production release:
- **Audio Decode (`/api/decode` & `/ws/audio`)**: Live audio upload / 16kHz PCM streaming transcription into Roman Urdu + English + `aasan_khulasa` + acoustic hazard cues.
- **Optical Vision OCR (`/api/vision/analyze`)**: Live camera frame / image upload OCR, object detection, and visual hazard extraction.
- **Two-Way Voice Synthesis (`/api/tts/speak`)**: Live `gemini-3.8-flash-lite-tts` audio synthesis across preset voices (`Kore`, `Puck`, `Fenrir`, `Aoede`, `Charon`, `Zephyr`).
- **Live Streaming Transcription (`/ws/live`)**: Real-time `gemini-3.5-transcribe-live` WebSocket bridge (`interim` & `final` transcript events).

## Git & Secret Hygiene
- `.gitignore` excludes `hub/.env`, `.env`, `nova_neural_vault.db`, `nova_memory_db/`, `hub/nova_memory_db/`, `__pycache__/`, `hub/venv/`, and `*.log`.
- Do **not** commit or push secrets; set `NOVA_ACCESS_TOKEN` before exposing the Hub on a LAN or public host.
- No remote push or automated release creation has been executed.
