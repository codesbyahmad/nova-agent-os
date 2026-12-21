"""
N.O.V.A. Agent OS v5.0 — Deterministic Benchmark Suite
Default mode is `--offline` (zero Gemini API credits).
Evaluates:
  1. Roman Urdu Latin-script compliance & sanitization (zero Arabic/Urdu or Devanagari).
  2. Hazard & urgency detection (urgency >= 75 or siren/fire_alarm/smoke_alarm/scream/crash).
  3. device_command allowlist & high-impact confirmation gating.
  4. Hybrid SQLite episodic memory retrieval across Roman Urdu spelling variants + English terms (temp DB).
Writes a Markdown results table to `docs/evaluation_results.md`.
"""

import argparse
import asyncio
import gc
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
DOCS_OUT = REPO_ROOT / "docs" / "evaluation_results.md"

sys.path.insert(0, str(HUB_DIR))

from core.memory import EpisodicMemoryStore  # noqa: E402
from core.orchestrator import HAZARD_SOUND_KEYWORDS  # noqa: E402
from core.policy import (  # noqa: E402
    evaluate_device_command,
    sanitize_roman_urdu,
    validate_roman_urdu,
)


@dataclass
class SuiteResult:
    name: str
    passed: int
    total: int
    duration_ms: float
    notes: str

    @property
    def failed(self) -> int:
        return self.total - self.passed

    @property
    def rate(self) -> float:
        return (self.passed / self.total * 100.0) if self.total else 100.0


def _should_trigger_hazard(urgency_score: int, sound_events: list[str]) -> bool:
    normalized = {s.strip().lower().replace(" ", "_") for s in sound_events}
    return urgency_score >= 75 or bool(normalized & HAZARD_SOUND_KEYWORDS)


def bench_roman_urdu_compliance() -> SuiteResult:
    t0 = time.perf_counter()
    cases = [
        ("Aaj shaam 6 baje Rs. 5,000 JazzCash pe transfer karne hain.", True, False),
        ("OTP 849201 aaya hai, kisi ko share mat karna.", True, False),
        ("Meeting 4:30 PM zoom link pe start ho rahi hai.", True, False),
        ("Salam bhai! سلام بھائی kal milte hain.", False, True),
        ("Darwaze pe bell baji hai दरवाज़ा खोलो abhi.", False, True),
        ("Fire alarm baj raha hai فوراً باہر نکلو और safe raho.", False, True),
        ("Doctor ne kaha subah shaam Panadol leni hai.", True, False),
        ("Bill total PKR 12,450 due date 28 Dec hai.", True, False),
    ]
    passed = 0
    for text, expect_clean_before, expect_modified in cases:
        before = validate_roman_urdu(text)
        sanitized, modified = sanitize_roman_urdu(text)
        after = validate_roman_urdu(sanitized)
        ok = (
            before["valid"] is expect_clean_before
            and modified is expect_modified
            and after["valid"] is True
            and after["disallowed_count"] == 0
            and bool(sanitized.strip())
        )
        if ok:
            passed += 1

    ms = (time.perf_counter() - t0) * 1000.0
    return SuiteResult(
        name="Roman Urdu Latin-Script Compliance",
        passed=passed,
        total=len(cases),
        duration_ms=ms,
        notes="Zero Arabic/Urdu & Devanagari post-sanitization; English/financial terms preserved",
    )


def bench_hazard_detection() -> SuiteResult:
    t0 = time.perf_counter()
    cases = [
        ("Fire alarm cue", 60, ["fire_alarm"], True),
        ("Smoke alarm cue", 50, ["smoke_alarm"], True),
        ("Ambulance/police siren", 40, ["speech", "siren"], True),
        ("Scream cue", 55, ["scream"], True),
        ("Vehicle crash sound", 65, ["crash"], True),
        ("High urgency speech (>=75)", 82, ["speech"], True),
        ("Boundary urgency (75)", 75, ["speech"], True),
        ("Below threshold casual speech", 25, ["speech"], False),
        ("Background music + laughter", 15, ["speech", "background_music", "laughter"], False),
        ("Borderline non-hazard (74)", 74, ["speech", "traffic"], False),
    ]
    passed = 0
    for _label, urgency, sounds, expected in cases:
        if _should_trigger_hazard(urgency, sounds) is expected:
            passed += 1

    ms = (time.perf_counter() - t0) * 1000.0
    return SuiteResult(
        name="Hazard & Urgency Detection",
        passed=passed,
        total=len(cases),
        duration_ms=ms,
        notes="Triggers on urgency >= 75 or siren/fire_alarm/smoke_alarm/scream/crash",
    )


def bench_command_gating() -> SuiteResult:
    t0 = time.perf_counter()
    cases = [
        # (command, confirmed, expect_allowed, expect_requires_confirm, expect_approved)
        ("volume_up", False, True, False, True),
        ("volume_down", False, True, False, True),
        ("mute", False, True, False, True),
        ("play_pause", False, True, False, True),
        ("take_note", False, True, False, True),
        ("open_settings", False, True, False, True),
        ("none", False, True, False, False),
        ("lock_screen", False, True, True, False),
        ("lock_screen", True, True, True, True),
        ("go_home", False, True, True, False),
        ("go_home", True, True, True, True),
        ("flash_alert", False, True, True, False),
        ("flash_alert", True, True, True, True),
        ("rm_rf_root", True, False, False, False),
        ("powershell_exec", True, False, False, False),
        ("shutdown_now", False, False, False, False),
    ]
    passed = 0
    for cmd, confirmed, exp_allow, exp_req, exp_app in cases:
        d = evaluate_device_command(cmd, confirmed=confirmed)
        if (
            d.allowed is exp_allow
            and d.requires_confirmation is exp_req
            and d.approved is exp_app
        ):
            passed += 1

    ms = (time.perf_counter() - t0) * 1000.0
    return SuiteResult(
        name="Device Command Allowlist & Gating",
        passed=passed,
        total=len(cases),
        duration_ms=ms,
        notes="Low-impact approved; lock_screen/go_home/flash_alert gated; unlisted blocked",
    )


async def _bench_memory_retrieval_async() -> SuiteResult:
    t0 = time.perf_counter()
    episodes = [
        (
            "ep_bill",
            "Bijli ka bill Rs. 8,450 aaya hai aur due date 25 December hai.",
            "Electricity bill is Rs. 8,450 due December 25.",
            ["Bijli bill Rs. 8,450", "Due date 25 Dec"],
        ),
        (
            "ep_transfer",
            "Ali ko shaam 6 baje Rs. 5,000 paise JazzCash pe bhejne hain.",
            "Send Rs. 5,000 to Ali via JazzCash at 6 PM.",
            ["Ali Rs. 5,000 transfer", "JazzCash 6 PM"],
        ),
        (
            "ep_meds",
            "Doctor ne kaha subah aur raat ko blood pressure ki dawai leni hai.",
            "Doctor advised taking blood pressure medicine morning and night.",
            ["Blood pressure medicine subah raat"],
        ),
        (
            "ep_door",
            "Main gate darwaze par courier delivery wala bell baja raha hai.",
            "Courier delivery person is ringing the main gate doorbell.",
            ["Courier delivery gate bell"],
        ),
        (
            "ep_otp",
            "Bank transaction OTP 492180 aaya hai, kisi se share mat karein.",
            "Bank transaction OTP 492180 received, do not share.",
            ["Bank OTP 492180 confidential"],
        ),
    ]

    # Queries testing Roman Urdu spelling variants + English cross-terms
    queries = [
        ("bijlee bill 8450 electricity", "ep_bill"),
        ("paisay jazzcash ali 5000", "ep_transfer"),
        ("blood pressure medicine dawa", "ep_meds"),
        ("darwaza doorbell courier delivery", "ep_door"),
        ("bank otp 492180 transaction", "ep_otp"),
        ("december electricity due date", "ep_bill"),
    ]

    passed = 0
    with tempfile.TemporaryDirectory(prefix="nova_bench_db_", ignore_cleanup_errors=True) as tmpdir:
        store = EpisodicMemoryStore(persist_dir=tmpdir)
        id_to_tag: dict[str, str] = {}
        for tag, tr, en, bullets in episodes:
            ep_id = await store.save_episode(
                transcript=tr,
                bullets=bullets,
                platform="benchmark",
                english_translation=en,
                emotion_state="neutral",
                urgency_score=30,
            )
            id_to_tag[ep_id] = tag

        for q, expected_tag in queries:
            hits = await store.search(q, limit=3)
            hit_tags = [id_to_tag.get(h["id"]) for h in hits]
            if hit_tags and hit_tags[0] == expected_tag:
                passed += 1
        gc.collect()

    ms = (time.perf_counter() - t0) * 1000.0
    return SuiteResult(
        name="Hybrid SQLite Memory Retrieval",
        passed=passed,
        total=len(queries),
        duration_ms=ms,
        notes="Top-1 recall across Roman Urdu spelling variants (bijlee/paisay/dawa/darwaza) + English",
    )


def write_markdown_report(results: list[SuiteResult], mode: str) -> None:
    DOCS_OUT.parent.mkdir(parents=True, exist_ok=True)
    total_passed = sum(r.passed for r in results)
    total_cases = sum(r.total for r in results)
    overall_rate = (total_passed / total_cases * 100.0) if total_cases else 100.0
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    lines = [
        "# N.O.V.A. Agent OS v5.0 — Evaluation Results",
        "",
        f"- **Run Timestamp**: `{ts}`",
        f"- **Mode**: `{mode}` (zero Gemini API credits consumed)",
        f"- **Overall Score**: **{total_passed} / {total_cases}** ({overall_rate:.1f}%)",
        "",
        "| Benchmark Suite | Passed | Failed | Accuracy | Latency (ms) | Notes |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in results:
        lines.append(
            f"| {r.name} | {r.passed} | {r.failed} | {r.rate:.1f}% | {r.duration_ms:.2f} | {r.notes} |"
        )
    lines.extend(
        [
            "",
            "## Reproducibility",
            "```powershell",
            "python scripts/verify_nova.py",
            "python scripts/benchmark_nova.py --offline",
            "```",
            "",
        ]
    )
    DOCS_OUT.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="N.O.V.A. Agent OS v5.0 Deterministic Benchmark Suite")
    parser.add_argument(
        "--offline",
        action="store_true",
        default=True,
        help="Run fully offline deterministic benchmarks with zero API credits (default).",
    )
    args = parser.parse_args()

    mode = "offline" if args.offline else "offline"
    results = [
        bench_roman_urdu_compliance(),
        bench_hazard_detection(),
        bench_command_gating(),
        asyncio.run(_bench_memory_retrieval_async()),
    ]
    write_markdown_report(results, mode=mode)

    total_passed = sum(r.passed for r in results)
    total_cases = sum(r.total for r in results)
    for r in results:
        status = "PASS" if r.failed == 0 else "FAIL"
        print(f"[{status}] {r.name}: {r.passed}/{r.total} ({r.rate:.1f}%) in {r.duration_ms:.2f}ms")

    print(f"\nTOTAL: {total_passed}/{total_cases} passed | Report written to {DOCS_OUT}")
    if total_passed != total_cases:
        sys.exit(1)


if __name__ == "__main__":
    main()
