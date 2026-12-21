# N.O.V.A. Agent OS v5.0 — Evaluation Results

- **Run Timestamp**: `2026-12-21 16:52:27 UTC`
- **Mode**: `offline` (zero Gemini API credits consumed)
- **Overall Score**: **40 / 40** (100.0%)

| Benchmark Suite | Passed | Failed | Accuracy | Latency (ms) | Notes |
| --- | ---: | ---: | ---: | ---: | --- |
| Roman Urdu Latin-Script Compliance | 8 | 0 | 100.0% | 0.06 | Zero Arabic/Urdu & Devanagari post-sanitization; English/financial terms preserved |
| Hazard & Urgency Detection | 10 | 0 | 100.0% | 0.01 | Triggers on urgency >= 75 or siren/fire_alarm/smoke_alarm/scream/crash |
| Device Command Allowlist & Gating | 16 | 0 | 100.0% | 0.03 | Low-impact approved; lock_screen/go_home/flash_alert gated; unlisted blocked |
| Hybrid SQLite Memory Retrieval | 6 | 0 | 100.0% | 6568.73 | Top-1 recall across Roman Urdu spelling variants (bijlee/paisay/dawa/darwaza) + English |

## Reproducibility
```powershell
python scripts/verify_nova.py
python scripts/benchmark_nova.py --offline
```
