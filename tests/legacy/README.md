# Legacy Tests (Pre-Merge `origin/main` / v3)

`test_hub_core_v3.py` is preserved here for historical reference from the pre-merge `origin/main` branch.

It targets legacy JSON-backed endpoints and stubs that were superseded by the **N.O.V.A. Agent OS v5.0.0 ("HYPERION")** SQLite + Spoke Mesh architecture (such as `/api/tasks`, `/api/sentinel/ingest`, `/api/actions/approve`, `/api/slate/*`, `/api/learn/*`, `/api/compliance/purge`, `/api/copilot/assist`, and `NovaOrchestrator(..., learner=None)`).

For active v5.0.0 verification, use:
```powershell
python -m unittest discover -s tests -p "test_nova_v5.py"
python scripts/verify_nova.py
python scripts/benchmark_nova.py --offline
```
