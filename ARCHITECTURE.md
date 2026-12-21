# N.O.V.A. Agent OS v5.0 — Architecture

This document describes how N.O.V.A. separates **decisions** (Control Plane) from
**actions** (Runtime Plane). The split is enforced in code, not just by convention:
the HUD and OS spokes never import an AI SDK, and every OS command passes through a
single policy-gated choke point.

## 1. Component topology

```text
                      ┌─────────────────────────────────────────────┐
                      │  scripts/nova_launcher.py (canonical)       │
                      │  startup_watchdog.py → launcher watch       │
                      │  msvcrt lock: runtime/watchdog.lock         │
                      │  logs: logs/{hub,hud,startup-watchdog}.log  │
                      └───────────────┬─────────────────────────────┘
                                      │ spawns (waits for /health)
              ┌───────────────────────┴───────────────────────┐
              ▼                                               ▼
┌──────────────────────────────┐              ┌──────────────────────────────┐
│  HUB  hub/main.py            │              │  HUD  spoke_windows/         │
│  FastAPI + uvicorn           │◀── WS/REST ──│  nova_hud.py (PyQt6)         │
│  Control Plane + Orchestrator│              │  Runtime client, no AI SDK   │
│  msvcrt lock: runtime/hub.lock│             │  msvcrt lock: runtime/hud.lock│
└───────┬──────────────┬───────┘              └──────────────────────────────┘
        │              │
        │              │ WS /ws/audio
        │              ▼
        │   ┌──────────────────────────┐      ┌──────────────────────────┐
        │   │ spokes/windows_spoke.py  │      │ Browser Command Deck     │
        │   │ Win32 OS spoke (no SDK)  │      │ hub/static/*             │
        │   └──────────────────────────┘      └──────────────────────────┘
        │
        ▼
┌───────────────────────────────────────────────────────────────────────────┐
│ External model providers (only the Hub talks to them)                     │
│   GeminiProvider (google-genai): audio, vision, TTS, live                 │
│   DeepSeekProvider (httpx): OpenAI-compatible chat, optional vision       │
└───────────────────────────────────────────────────────────────────────────┘
```

## 2. Control Plane

The Control Plane decides **whether**, **with what**, and **under which limits**
an operation may run. It owns configuration, identity, policy, model routing,
persistent state and compliance.

| Concern | Module | Key behaviour |
| --- | --- | --- |
| HTTP boundary | `hub/main.py` (`enforce_access_token`, `CORSMiddleware`) | Every `/api` and `/api/*` request is token-checked before routing; `/health` and `/` stay public. CORS allows only `localhost` / `127.0.0.1` / `[::1]` plus `NOVA_CORS_ORIGINS`. |
| Input validation | `hub/main.py` (`_validate_id`, `_validate_platform`, `_resolve_requested_model`, upload checks, Pydantic schemas) | Regex IDs/platforms, content-type allowlists, byte limits (`NOVA_MAX_AUDIO_BYTES`, `NOVA_MAX_IMAGE_BYTES`, `NOVA_MAX_WS_AUDIO_BYTES`), strict booleans for `confirmed`/`confirm`, bounded strings/lists, allowlisted voices/models. |
| Policy | `hub/core/policy.py` | Constant-time token verification (`NOVA_ACCESS_TOKEN`), device-command allowlist + high-impact set, `evaluate_device_command`, Roman Urdu Latin-script validator/sanitizer, provider-aware `resolve_model` / `get_policy_status`. |
| Model routing | `hub/core/providers/router.py` | `ProviderRouter` selects `(provider, model)` per tier and capability, enforces the model allowlist, and builds fallback chains. Imports provider SDKs lazily. |
| Command gate | `hub/core/command_executor.py` | `execute_device_command()` is the single execution choke point: command regex, allowlist, literal-bool confirmation, flat scalar args, fixed backend handler per command. |
| Compliance | `hub/core/compliance.py` | OTP/card/CNIC/bearer/password redaction, sensitive-field stripping, legacy JSON purge. |
| State | `hub/core/memory.py`, `missions.py`, `learning.py`, `slate_sync.py` | SQLite vault + optional ChromaDB mirror, mission queue, learning JSON, SLATE JSON. Writes are atomic (`tmp` + `replace`) where applicable. |
| Observability | `hub/main.py` (`/health`, `/api/policy/status`, `/api/telemetry`) | Exposes active provider/model, tier routes, allowed models, auth status (never the token), telemetry counters. |

The Control Plane is also the only place that reads provider credentials and the
only place that can construct SDK clients (`ProviderRouter.from_env()`).

## 3. Runtime Plane

The Runtime Plane **does the work**: moves audio/image bytes, calls model
providers, streams tokens, renders the HUD, and executes already-approved OS
commands.

| Runtime component | Module | Role |
| --- | --- | --- |
| Orchestrator | `hub/core/orchestrator.py` | Audio, vision, chat-stream and TTS pipelines. Order: context → provider call → Latin-script sanitize → redact → persist → missions → policy decision → broadcast/dispatch. Never exposes a held or disallowed command as `spoke_command`. |
| Brain facade | `hub/core/brain.py` | Pydantic schemas, prompts, `NeuralAudioBrain`. Talks only to `ModelProvider` via the router; contains no `google-genai` import. |
| Providers | `hub/core/providers/gemini_provider.py`, `deepseek_provider.py` | `GeminiProvider` (audio/vision/TTS/live/chat) and `DeepSeekProvider` (OpenAI-compatible `/chat/completions` over `httpx`, SSE streaming with JSON fallback, optional vision). |
| WebSocket channels | `hub/main.py` | `/ws/audio` (PCM capture + control frames + decode), `/ws/telemetry` (mesh/event broadcast), `/ws/live` (live transcription via `brain.live_session`). |
| Spoke mesh | `hub/core/spokes.py` | Spoke registry, event broadcast, `dispatch_command()` — re-validates allowlist/confirmation/args and only targets spokes advertising `os-commands`. |
| HUD | `spoke_windows/nova_hud.py` | 384×344 translucent PyQt6 overlay; one `QGridLayout` with 10 focusable buttons; procedural multi-state orb; background reconnect thread with backoff; dark approval card (countdown/cancel) for high-impact AND privacy purge; inline correction form; edge snap + persisted `runtime/hud_position.json`; local execution via `execute_device_command`; token on REST/WS; no AI SDK import. |
| Windows spoke | `spokes/windows_spoke.py` | Connects to `/ws/audio`, streams mic PCM, executes `spoke_command` packets through `core.command_executor` only when policy + Hub confirmation agree. |
| Mobile spokes | `spoke_mobile/android/`, `spoke_mobile/ios_shortcut_guide.md` | Thin clients speaking the same Hub protocol. |
| Browser Command Deck | `hub/static/{index.html,app.js,styles.css,core_canvas.js}` | Token plumbing (`#token`/`?token` → `localStorage` → Bearer + WS `?token=` + AUTH modal + 401 prompt + blob export), provider/model badge + routing view, adaptive learning & feedback, two-step privacy purge, responsive no-page-scroll layout. |
| Launcher / supervisor | `scripts/nova_launcher.py` (`start/stop/status/restart/watch`), `startup_watchdog.py` | Resolves interpreter, reads `hub/.env`, cleans stale locks, detects foreign Hub port clash, starts Hub hidden + waits `/health`, starts HUD with matching `NOVA_HUB_WS`/`NOVA_HUB_HTTP`, optional `--browser`, rotates logs, holds `runtime/*.lock` via `msvcrt`. |

## 4. Key data flows

### 4.1 Audio decode (`POST /api/decode`, `POST /ws/audio` stop)

```text
client audio
  → auth middleware / WS token check
  → size + content-type + platform + model validation
  → NovaOrchestrator.execute_audio_pipeline
      → EpisodicMemoryStore.recent (context)
      → NeuralAudioBrain.infer_audio → ProviderRouter.generate(capability="audio")
          → GeminiProvider (audio-capable; DeepSeek skipped)
          → on ProviderError: next configured capable provider
      → sanitize Roman Urdu → redact PII → evaluate_device_command
      → save redacted episode + auto-create missions
      → mesh.broadcast decode_broadcast / hazard_alert
      → if approved: mesh.dispatch_command → spoke_command packet
        if high-impact & unconfirmed: pending_command + command_confirmation_request
  → TelemetryResponse
```

### 4.2 Chat streaming (`POST /api/agent/chat`)

```text
message + history + model?
  → schema + model allowlist validation
  → stream_chat_pipeline
      → memory.recent + missions + AdaptiveLearner.prompt_context
      → brain.stream_agent_chat → ProviderRouter.stream(capability="chat")
          → DeepSeek when active; Gemini fallback if the first chunk fails
      → SSE chunks → done
  → redacted chat episode persisted
```

### 4.3 Command execution (single choke point)

```text
model device_command / REST /api/spokes/dispatch / HUD button / spoke packet
  → evaluate_device_command(command, confirmed)
      not allowlisted → blocked
      "none"          → noop
      high-impact & not literally confirmed → held (confirmation required)
  → validate_command_args(args) (flat scalars only)
  → execute_device_command
      → CommandBackend.execute (WindowsCommandBackend fixed VK codes | NullBackend)
  → result: executed / approved / requires_confirmation / reason / detail
```

`SpokeMeshManager.dispatch_command` and the spokes re-evaluate the same policy,
so a compromised or buggy caller cannot bypass the allowlist or smuggle
confirmation through `args` or a non-boolean value.

### 4.4 Provider routing & fallback

```text
NOVA_MODEL_PROVIDER = auto | deepseek | gemini
auto: DeepSeek default if DEEPSEEK_API_KEY set or localhost DEEPSEEK_BASE_URL /
      OPENCODE_BASE_URL; otherwise Gemini (default model gemini-3.5-flash-lite)
tiers: fast / balanced / tactical / max
  Gemini:   gemini-3.5-flash-lite / gemini-4-hydrogen / gemini-4-neon / gemini-4-carbon
  DeepSeek: DEEPSEEK_MODEL (deepseek-v4.1-flash-free) or DEEPSEEK_MODEL_<TIER>
capabilities: chat (both), audio/tts/live (Gemini), vision (Gemini; DeepSeek only
              when DEEPSEEK_SUPPORTS_VISION=1)
chain: desired provider → other configured capable providers
```

## 5. Trust boundaries and invariants

1. **Auth gate first**: the `/api/*` middleware runs before routing; unknown `/api/*`
   paths return 401 without a token and 404 with one. WebSockets close with code
   `1008` on missing/wrong token.
2. **No shell**: device commands are fixed identifiers mapped to code-defined
   handlers; there is no `subprocess(shell=True)`, `eval`, or user-supplied path.
3. **Literal confirmation**: only `confirmed is True` / JSON `true` unlocks
   high-impact commands; `"true"`, `1`, or values inside `args` are rejected.
4. **Held ≠ executable**: `spoke_command` is only ever an approved command; held
   commands travel as `pending_command` + `command_confirmation_request`.
5. **Client isolation**: `spoke_windows/nova_hud.py`, `spokes/windows_spoke.py`,
   `hub/core/command_executor.py` and `hub/core/policy.py` import no AI SDK
   (`google.genai` is lazily imported only inside `ProviderRouter.from_env`).
6. **Redaction before persistence**: PII/credentials are redacted before episodes,
   missions, broadcasts or logs store them.
7. **Secrets stay out of repo**: `hub/.env`, vaults, locks, logs and persisted JSON
   state are gitignored; policy status never echoes the token or API keys.
8. **Local-first binding**: default `HUB_HOST=127.0.0.1`; CORS is localhost-only by
   default.

## 6. State and persistence

| Path | Owner | Contents | Gitignored |
| --- | --- | --- | --- |
| `hub/nova_memory_db/nova_neural_vault.db` | `memory.py`, `missions.py` | SQLite tables `episodes`, `missions` (also honours `CHROMA_DIR`) | yes |
| ChromaDB collection `nova_episodic_logs` | `memory.py` (optional) | Mirror of episode documents; failures fall back to SQLite-only | yes (`CHROMA_DIR`) |
| `hub/nova_learning.json` | `learning.py` | Corrections, feedback counters, alert priority, style (override: `NOVA_LEARNING_FILE`) | yes |
| `hub/nova_slate.json` | `slate_sync.py` | SLATE deadlines/notes (override: `NOVA_SLATE_FILE`) | yes |
| `hub/nova_tasks.json`, `nova_alerts.json`, `nova_actions.json` | legacy v3 files | Deleted by `POST /api/compliance/purge` | yes |
| `runtime/*.lock` | launcher, watchdog, Hub, HUD | Windows `msvcrt` PID locks (`watchdog.lock`, `hub.lock`, `hud.lock`) | yes |
| `runtime/hud_position.json` | HUD | Last snapped overlay position (atomic write; ignored offscreen/tests) | yes |
| `runtime/verification/` | operator/agent | Live verification screenshots & state snaps | yes |
| `logs/*.log` | watchdog | Rotating stdout/stderr (2 MB × 5 backups) | yes |
| `hub/.env` | operator | Secrets and provider config (template: `.env.example`) | yes |

`POST /api/compliance/purge` requires `{"confirm": true}` and wipes episodes,
missions, learning state and legacy JSON files, then broadcasts `vault_purged`.

## 7. Extension guide

- **Add a provider**: subclass `ModelProvider` in `hub/core/providers/`, declare
  `name`, capability flags and `default_model`, implement `is_configured`,
  `generate`, `stream`, optional `synthesize_speech` / `live_session` / `aclose`;
  register it in `ProviderRouter.from_env()` and `PROVIDER_NAMES`; add env helpers
  and offline tests in `tests/test_providers.py`.
- **Add a device command**: add the identifier to `ALLOWED_DEVICE_COMMANDS`
  (and `HIGH_IMPACT_COMMANDS` if destructive), implement its handler in
  `WindowsCommandBackend`, mirror it in `TelemetryResponse.spoke_command` /
  HUD/spoke if user-facing, and cover allowlist + confirmation in
  `tests/test_security.py`.
- **Add an API route**: put it under `/api/*` so the auth middleware covers it,
  validate inputs with Pydantic or the existing validators, redact outputs, and
  add it to `API_CALLS` in `tests/test_security.py` so auth coverage stays complete.
