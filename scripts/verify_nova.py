"""
N.O.V.A. Agent OS v5.0 — Offline Verification Suite (Zero API Credits)
Tests:
  1. Policy guardrails (token auth, command allowlist + confirmation, tier routing, Latin-script validator/sanitizer).
  2. Pydantic schemas (NeuralDecodeSchema & VisionDecodeSchema).
  3. Isolated SQLite EpisodicMemoryStore & MissionQueueStore CRUD (temp dir only).
  4. FastAPI TestClient on /health, /api/policy/status, /api/missions, and /api/spokes/dispatch (temp DB, no API calls).
  5. Integrity check ensuring existing production vault episodes are untouched.
"""

import asyncio
import gc
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
PROD_VAULT_DB = HUB_DIR / "nova_memory_db" / "nova_neural_vault.db"
EXPECTED_VAULT_EPISODES = {
    "nova_1797111532_b217d2",
    "nova_1797112084_7a9d4c",
    "nova_1797112115_29bbd4",
}

sys.path.insert(0, str(HUB_DIR))

from core.brain import NeuralDecodeSchema, VisionDecodeSchema  # noqa: E402
from core.memory import EpisodicMemoryStore  # noqa: E402
from core.missions import MissionQueueStore  # noqa: E402
from core.policy import (  # noqa: E402
    DEFAULT_MODEL,
    HIGH_IMPACT_COMMANDS,
    evaluate_device_command,
    get_model_tier,
    get_policy_status,
    require_rest_token,
    resolve_model,
    sanitize_roman_urdu,
    sanitize_roman_urdu_list,
    validate_roman_urdu,
    verify_access_token,
    verify_ws_token,
)
from core.providers.router import (  # noqa: E402
    DEEPSEEK_DEFAULT_MODEL,
    ProviderRouter,
    deepseek_env_configured,
    preferred_provider_name,
)


def test_policy_guardrails() -> None:
    # 1. Token auth (disabled when expected is empty; enforced when set)
    assert verify_access_token(authorization=None, query_token=None, expected_token="") is True
    assert verify_access_token(authorization="Bearer secret-123", expected_token="secret-123") is True
    assert verify_access_token(query_token="secret-123", expected_token="secret-123") is True
    assert verify_access_token(authorization="Bearer wrong", expected_token="secret-123") is False
    assert verify_ws_token(query_token="secret-123", expected_token="secret-123") is True
    assert verify_ws_token(query_token="nope", expected_token="secret-123") is False

    try:
        require_rest_token(authorization="Bearer wrong", expected_token="secret-123")
        raise AssertionError("Expected HTTPException(401) for invalid token")
    except HTTPException as exc:
        assert exc.status_code == 401

    # 2. Device command allowlist + high-impact confirmation
    low = evaluate_device_command("volume_up", confirmed=False)
    assert low.allowed and low.approved and not low.requires_confirmation

    noop = evaluate_device_command("none", confirmed=False)
    assert noop.allowed and not noop.approved and noop.reason == "noop"

    for hi_cmd in HIGH_IMPACT_COMMANDS:
        pending = evaluate_device_command(hi_cmd, confirmed=False)
        assert pending.allowed and pending.requires_confirmation and not pending.approved
        assert pending.reason == "confirmation_required"
        ok = evaluate_device_command(hi_cmd, confirmed=True)
        assert ok.allowed and ok.requires_confirmation and ok.approved

    blocked = evaluate_device_command("format_disk", confirmed=True)
    assert not blocked.allowed and not blocked.approved and blocked.reason == "command_not_allowlisted"

    # 3. Latency / cost-tier routing (provider-aware: DeepSeek default when configured)
    router = ProviderRouter({}, preferred_provider=preferred_provider_name())
    assert get_model_tier("gemini-4-hydrogen") == "balanced"
    if router.default_provider_name() == "deepseek":
        assert deepseek_env_configured()
        assert resolve_model() == router.route_for_tier("fast", provider="deepseek").model
        assert resolve_model(tier="fast") == router.route_for_tier("fast", provider="deepseek").model
        assert resolve_model(requested="balanced") == router.route_for_tier("balanced", provider="deepseek").model
        assert get_model_tier(resolve_model()) in {"fast", "balanced", "tactical", "max"}
        # Explicit Gemini models remain selectable even when DeepSeek is the default.
        assert resolve_model(requested="gemini-4-hydrogen") == "gemini-4-hydrogen"
        assert resolve_model(requested="gemini-3.5-flash-lite") == "gemini-3.5-flash-lite"
    else:
        assert resolve_model() == DEFAULT_MODEL
        assert resolve_model(tier="fast") == "gemini-3.5-flash-lite"
        assert resolve_model(tier="balanced") == "gemini-4-hydrogen"
        assert resolve_model(tier="tactical") == "gemini-4-neon"
        assert resolve_model(tier="max") == "gemini-4-carbon"
        assert resolve_model(requested="balanced") == "gemini-4-hydrogen"

    for legacy in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-pro"):
        try:
            resolve_model(requested=legacy)
            raise AssertionError(f"Legacy model {legacy} should have been rejected")
        except ValueError:
            pass

    # 4. Roman Urdu Latin-script validator & sanitizer
    clean = "Aaj shaam 6 baje Rs. 5,000 transfer karne hain."
    val_clean = validate_roman_urdu(clean)
    assert val_clean["valid"] is True and val_clean["disallowed_count"] == 0
    san_clean, mod_clean = sanitize_roman_urdu(clean)
    assert san_clean == clean and mod_clean is False

    mixed_urdu = "Meeting 5 baje hai سلام دوست"
    val_urdu = validate_roman_urdu(mixed_urdu)
    assert val_urdu["valid"] is False and val_urdu["has_arabic_urdu"] is True
    san_urdu, mod_urdu = sanitize_roman_urdu(mixed_urdu)
    assert mod_urdu is True and validate_roman_urdu(san_urdu)["valid"] is True
    assert "Meeting 5 baje hai" in san_urdu

    mixed_hindi = "OTP 4921 aaya है अभी"
    val_hindi = validate_roman_urdu(mixed_hindi)
    assert val_hindi["valid"] is False and val_hindi["has_devanagari"] is True
    san_list, list_mod = sanitize_roman_urdu_list([mixed_hindi, clean])
    assert list_mod is True and len(san_list) == 2
    assert all(validate_roman_urdu(item)["valid"] for item in san_list)

    # Policy summary must never expose raw token
    status = get_policy_status("gemini-4-hydrogen")
    assert status["active_tier"] == "balanced"
    assert "token" not in " ".join(status.keys()).lower()
    print("[PASS] policy.py guardrails (auth, allowlist, tier routing, Roman Urdu validator)")


def test_schemas() -> None:
    audio = NeuralDecodeSchema(
        roman_urdu_transcript="Darwaze par bell baj rahi hai, jaldi check karo.",
        english_translation="The doorbell is ringing, check quickly.",
        aasan_khulasa=["Darwaze ki bell baji hai", "Fauran check karein"],
        emotion_state="alert",
        urgency_score=78,
        sound_events=["speech", "doorbell"],
        device_command="flash_alert",
        suggested_replies=["Main aa raha hoon.", "Ek minute ruk jayein."],
    )
    assert audio.urgency_score == 78
    assert audio.device_command == "flash_alert"

    vision = VisionDecodeSchema(
        roman_urdu_summary="Bijli ka bill Rs. 8,450 hai aur due date 25 Dec hai.",
        english_summary="Electricity bill is Rs. 8,450 due Dec 25.",
        extracted_text="TOTAL: PKR 8,450 | DUE: 25-12-2026",
        aasan_khulasa=["Total Rs. 8,450", "Due date 25 Dec"],
        detected_objects=["utility_bill"],
        hazards=[],
        urgency_score=55,
    )
    assert "8,450" in vision.extracted_text

    # Invalid bounds & unknown command must fail validation
    try:
        NeuralDecodeSchema(roman_urdu_transcript="test", urgency_score=150)
        raise AssertionError("Expected ValidationError for urgency_score > 100")
    except ValidationError:
        pass

    try:
        NeuralDecodeSchema(roman_urdu_transcript="test", device_command="shutdown_now")
        raise AssertionError("Expected ValidationError for unsupported device_command")
    except ValidationError:
        pass

    print("[PASS] NeuralDecodeSchema & VisionDecodeSchema validation")


async def _test_sqlite_stores_async() -> None:
    with tempfile.TemporaryDirectory(prefix="nova_verify_db_", ignore_cleanup_errors=True) as tmpdir:
        memory = EpisodicMemoryStore(persist_dir=tmpdir)
        missions = MissionQueueStore(persist_dir=tmpdir)

        ep1 = await memory.save_episode(
            transcript="Ali ko Rs. 5,000 shaam 6 baje bank transfer karne hain.",
            bullets=["Ali ko Rs. 5,000 bank transfer karein", "Deadline shaam 6 baje"],
            platform="test-suite",
            english_translation="Need to send Rs. 5,000 bank transfer to Ali at 6 PM.",
            emotion_state="alert",
            urgency_score=65,
            sound_events=["speech"],
            model_used="gemini-3.5-flash-lite",
            latency_ms=420,
        )
        ep2 = await memory.save_episode(
            transcript="Ali ko Rs. 5,000 bank transfer confirmation message aa gaya hai.",
            bullets=["Ali Rs. 5,000 bank transfer confirmation received"],
            platform="test-suite",
            emotion_state="happy",
            urgency_score=20,
        )
        assert ep1 and ep2

        matches = await memory.search("Ali bank 5000", limit=5)
        assert len(matches) >= 1

        pinned_state = await memory.toggle_pin(ep1)
        assert pinned_state is True
        recent_pinned = await memory.recent(limit=5, pinned_only=True)
        assert any(e["id"] == ep1 for e in recent_pinned)

        graph = await memory.build_constellation_graph(limit=10)
        assert len(graph["nodes"]) == 2
        assert len(graph["edges"]) >= 1

        stats = await memory.get_stats()
        assert stats["total_episodes"] == 2 and stats["pinned_episodes"] == 1

        assert await memory.delete_episode(ep2) is True

        # Mission CRUD
        m = await missions.add_mission(
            title="Ali ko Rs. 5,000 bhejne hain",
            priority="high",
            due_hint="6 PM",
            source_episode_id=ep1,
        )
        listed = await missions.list_missions(status="active")
        assert any(item["id"] == m["id"] for item in listed)

        updated = await missions.update_status(m["id"], "completed")
        assert updated is not None and updated["status"] == "completed"
        assert await missions.delete_mission(m["id"]) is True
        gc.collect()

    print("[PASS] SQLite EpisodicMemoryStore & MissionQueueStore CRUD (temp DB)")


def test_fastapi_endpoints() -> None:
    prev_chroma = os.environ.get("CHROMA_DIR")
    prev_token = os.environ.get("NOVA_ACCESS_TOKEN")
    prev_key = os.environ.get("GEMINI_API_KEY")

    with tempfile.TemporaryDirectory(prefix="nova_verify_api_", ignore_cleanup_errors=True) as tmpdir:
        try:
            os.environ["CHROMA_DIR"] = tmpdir
            os.environ["NOVA_ACCESS_TOKEN"] = ""
            if not os.environ.get("GEMINI_API_KEY"):
                os.environ["GEMINI_API_KEY"] = "offline-test-dummy-key"

            import main  # noqa: E402

            with TestClient(main.app) as client:
                # /health
                h_res = client.get("/health")
                assert h_res.status_code == 200
                h = h_res.json()
                assert h["status"] == "online" and h["version"] == "5.0.0"
                assert "policy" in h and h["policy"]["auth_enabled"] is False

                # /api/policy/status (auth off)
                p_res = client.get("/api/policy/status")
                assert p_res.status_code == 200
                p = p_res.json()
                assert p["auth_enabled"] is False
                assert "lock_screen" in p["high_impact_commands"]
                assert "volume_up" in p["allowed_commands"]

                # /api/policy/status (auth temporarily enabled)
                os.environ["NOVA_ACCESS_TOKEN"] = "verify-temp-secret"
                assert client.get("/api/policy/status").status_code == 401
                ok_auth = client.get("/api/policy/status", headers={"Authorization": "Bearer verify-temp-secret"})
                assert ok_auth.status_code == 200
                assert ok_auth.json()["auth_enabled"] is True
                assert "verify-temp-secret" not in ok_auth.text
                os.environ["NOVA_ACCESS_TOKEN"] = ""

                # /api/spokes/dispatch guardrails
                bad_cmd = client.post("/api/spokes/dispatch", json={"command": "delete_system32"})
                assert bad_cmd.status_code == 400

                hi_unconfirmed = client.post("/api/spokes/dispatch", json={"command": "lock_screen"})
                assert hi_unconfirmed.status_code == 200
                assert hi_unconfirmed.json()["status"] == "confirmation_required"
                assert hi_unconfirmed.json()["requires_confirmation"] is True

                hi_confirmed = client.post("/api/spokes/dispatch", json={"command": "lock_screen", "confirmed": True})
                assert hi_confirmed.status_code == 200
                assert hi_confirmed.json()["status"] == "dispatched"

                # /api/missions CRUD
                m_post = client.post(
                    "/api/missions",
                    json={"title": "Offline Verification Mission", "priority": "high", "due_hint": "today"},
                )
                assert m_post.status_code == 200
                m_id = m_post.json()["id"]

                m_get = client.get("/api/missions")
                assert m_get.status_code == 200
                assert any(x["id"] == m_id for x in m_get.json()["missions"])

                m_patch = client.patch(f"/api/missions/{m_id}", json={"status": "completed"})
                assert m_patch.status_code == 200 and m_patch.json()["status"] == "completed"

                m_del = client.delete(f"/api/missions/{m_id}")
                assert m_del.status_code == 200 and m_del.json()["deleted"] is True
            gc.collect()
        finally:
            if prev_chroma is None:
                os.environ.pop("CHROMA_DIR", None)
            else:
                os.environ["CHROMA_DIR"] = prev_chroma
            if prev_token is None:
                os.environ.pop("NOVA_ACCESS_TOKEN", None)
            else:
                os.environ["NOVA_ACCESS_TOKEN"] = prev_token
            if prev_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = prev_key

    print("[PASS] FastAPI TestClient (/health, /api/policy/status, /api/spokes/dispatch, /api/missions)")


def test_prod_vault_untouched() -> None:
    if not PROD_VAULT_DB.exists():
        print("[WARN] Production vault DB not found (skipped preservation check)")
        return
    conn = sqlite3.connect(str(PROD_VAULT_DB))
    try:
        rows = conn.execute("SELECT id FROM episodes").fetchall()
        ids = {r[0] for r in rows}
    finally:
        conn.close()
    missing = EXPECTED_VAULT_EPISODES - ids
    assert not missing, f"Production vault episodes missing: {missing}"
    print(f"[PASS] Production vault preserved ({len(ids)} episodes, all 3 baseline episodes intact)")


def main() -> None:
    test_policy_guardrails()
    test_schemas()
    asyncio.run(_test_sqlite_stores_async())
    test_fastapi_endpoints()
    test_prod_vault_untouched()
    print("\nALL_OFFLINE_CHECKS_PASSED")


if __name__ == "__main__":
    main()
