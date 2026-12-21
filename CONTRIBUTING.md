# Contributing to N.O.V.A. Agent OS v5.0 ("HYPERION")

## Development Environment
- **OS**: Windows 10/11 (Python `3.11.9`). Run commands directly with `python` (do not rely on `hub\venv\Scripts\python.exe`).
- **SDK**: `google-genai >= 2.21.0` (`from google import genai`). Never introduce deprecated `google-generativeai` or legacy `gemini-2.5-*` / `2.0-*` / `1.5-*` models.
- **Memory Engine**: Keep `nova_neural_vault.db` (SQLite hybrid vector store) as primary so `chromadb`/`opentelemetry` mismatches never break startup.

## Language & Accessibility Contract
- User-facing Roman Urdu fields (`roman_urdu_transcript`, `roman_urdu_summary`, `aasan_khulasa`, `suggested_replies`) must use **Latin script only** (zero Urdu Arabic or Devanagari characters), paired with natural English translation.
- Preserve backward compatibility on `/api/decode` and `/ws/audio` for external spokes.

## Verification Checklist Before Submitting Changes
Run all offline checks (zero API credits, temp DB only — never mutates `hub/nova_memory_db/nova_neural_vault.db`):

```powershell
python -m py_compile hub/main.py hub/core/policy.py hub/core/orchestrator.py spokes/windows_spoke.py scripts/verify_nova.py scripts/benchmark_nova.py
python scripts/verify_nova.py
python scripts/benchmark_nova.py --offline
```
