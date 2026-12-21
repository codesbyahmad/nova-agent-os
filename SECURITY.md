# Security Policy — N.O.V.A. Agent OS v5.0 ("HYPERION")

## Secret Management
- Store `GEMINI_API_KEY` and `NOVA_ACCESS_TOKEN` exclusively in `hub/.env` (excluded from version control via `.gitignore`).
- Never log, print, or return raw token values from `/health`, `/api/policy/status`, or telemetry streams.

## Authentication Guardrails
- Setting `NOVA_ACCESS_TOKEN` in `hub/.env` enables constant-time (`hmac.compare_digest`) token verification across all protected REST endpoints (`Authorization: Bearer <token>`) and WebSocket channels (`/ws/audio`, `/ws/telemetry`, `/ws/live` via `?token=...` or `Authorization` header).
- Local development leaves `NOVA_ACCESS_TOKEN` empty by default; always set a strong random secret before exposing the hub on a LAN or public deployment (e.g., Render).

## High-Impact OS Command Gating
- All OS spoke commands are validated against an explicit allowlist in `hub/core/policy.py`.
- High-impact actions (`lock_screen`, `go_home`, `flash_alert`) require explicit operator confirmation (`confirmed: true`) before dispatch and are never silently auto-executed from voice decodes.
- Unlisted commands are rejected with HTTP `400` on the hub and blocked defensively in `spokes/windows_spoke.py`.

## Reporting a Vulnerability
If you discover a security issue in N.O.V.A. Agent OS, do not disclose credentials or exploit payloads publicly. Rotate exposed API keys immediately and report the reproduction steps directly to the repository maintainer.
