"""
N.O.V.A. Agent OS v5.0.0 ("HYPERION") — unittest Suite (Offline, Zero API Credits)
Covers:
  - GET /health
  - GET /api/policy/status
  - NOVA_ACCESS_TOKEN 401/200 enforcement (REST + WebSocket)
  - /ws/audio handshake additive fields (spoke_id, model) and full lifecycle
  - compliance.py redaction/stripping integration helpers
"""

import asyncio
import gc
import os
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from core.brain import ExtractedEntity, NeuralDecodeSchema  # noqa: E402
from core.compliance import redact_sensitive_info, strip_sensitive_fields  # noqa: E402
from core.memory import EpisodicMemoryStore  # noqa: E402
from core.missions import MissionQueueStore  # noqa: E402
from core.orchestrator import NovaOrchestrator, TelemetryResponse  # noqa: E402
from core.spokes import SpokeMeshManager, SystemTelemetryMonitor  # noqa: E402


class _StubBrain:
    def __init__(self, model: str = "gemini-3.5-flash-lite"):
        self.model = model
        self.tts_model = "gemini-3.8-flash-lite-tts"
        self.live_transcribe_model = "gemini-3.5-transcribe-live"

    def set_model(self, model_id: str) -> str:
        self.model = model_id
        return self.model

    async def infer_audio(self, **_kwargs):
        decoded = NeuralDecodeSchema(
            roman_urdu_transcript="Mera OTP 482910 aur CNIC 12345-6789012-3 hai.",
            english_translation="My OTP is 482910 and CNIC is 12345-6789012-3.",
            aasan_khulasa=["OTP 482910 share na karein"],
            emotion_state="alert",
            urgency_score=60,
            sound_events=["speech"],
            entities=[ExtractedEntity(category="code_otp", value="OTP 482910")],
            device_command="none",
        )
        return decoded, self.model


class TestNovaV5Hub(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="nova_v5_unit_", ignore_cleanup_errors=True)
        self._prev_chroma = os.environ.get("CHROMA_DIR")
        self._prev_token = os.environ.get("NOVA_ACCESS_TOKEN")
        self._prev_key = os.environ.get("GEMINI_API_KEY")

        os.environ["CHROMA_DIR"] = self._tmpdir.name
        os.environ["NOVA_ACCESS_TOKEN"] = ""
        if not os.environ.get("GEMINI_API_KEY"):
            os.environ["GEMINI_API_KEY"] = "offline-unittest-dummy-key"

        import main as hub_main  # noqa: E402

        self.hub_main = hub_main
        self.client_ctx = TestClient(hub_main.app)
        self.client = self.client_ctx.__enter__()

    def tearDown(self):
        self.client_ctx.__exit__(None, None, None)
        gc.collect()
        if self._prev_chroma is None:
            os.environ.pop("CHROMA_DIR", None)
        else:
            os.environ["CHROMA_DIR"] = self._prev_chroma
        if self._prev_token is None:
            os.environ.pop("NOVA_ACCESS_TOKEN", None)
        else:
            os.environ["NOVA_ACCESS_TOKEN"] = self._prev_token
        if self._prev_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = self._prev_key
        self._tmpdir.cleanup()

    def test_health(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "online")
        self.assertEqual(data["system"], "N.O.V.A. Agent OS")
        self.assertEqual(data["codename"], "HYPERION")
        self.assertEqual(data["version"], "5.0.0")
        self.assertIn("policy", data)

    def test_policy_status(self):
        res = self.client.get("/api/policy/status")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data["auth_enabled"])
        self.assertIn("lock_screen", data["high_impact_commands"])
        self.assertIn("volume_up", data["allowed_commands"])
        self.assertNotIn("token", " ".join(data.keys()).lower())

    def test_access_token_401_and_200(self):
        os.environ["NOVA_ACCESS_TOKEN"] = "unit-secret-token"
        self.assertEqual(self.client.get("/api/policy/status").status_code, 401)
        self.assertEqual(self.client.get("/api/missions").status_code, 401)

        headers = {"Authorization": "Bearer unit-secret-token"}
        ok_policy = self.client.get("/api/policy/status", headers=headers)
        self.assertEqual(ok_policy.status_code, 200)
        self.assertTrue(ok_policy.json()["auth_enabled"])
        self.assertNotIn("unit-secret-token", ok_policy.text)

        ok_missions = self.client.get("/api/missions", headers=headers)
        self.assertEqual(ok_missions.status_code, 200)

    def test_ws_audio_additive_fields_and_lifecycle(self):
        orig_nova = self.hub_main.nova

        class _StubPipelineNova:
            def __init__(self):
                self.brain = _StubBrain()
                self.mesh = SpokeMeshManager()

            async def execute_audio_pipeline(self, **_kwargs):
                return TelemetryResponse(
                    episode_id="ep_ws_test",
                    roman_urdu_transcript="test transcript",
                    aasan_khulasa=["test summary"],
                    formatted_display="Test result",
                    robot_state="happy",
                    spoke_command="none",
                    latency_ms=1,
                    memory_hits=0,
                )

        self.hub_main.nova = _StubPipelineNova()
        try:
            with self.client.websocket_connect("/ws/audio?platform=windows") as ws:
                hello = None
                for _ in range(4):
                    pkt = ws.receive_json()
                    if pkt.get("type") == "connected":
                        hello = pkt
                        break
                self.assertIsNotNone(hello, "Did not receive 'connected' handshake")
                self.assertEqual(hello["state"], "idle")
                self.assertEqual(hello["platform"], "windows")
                self.assertIn("spoke_id", hello)
                self.assertTrue(hello["spoke_id"].startswith("spk_"))
                self.assertEqual(hello["model"], "gemini-3.5-flash-lite")

                ws.send_json({"action": "start"})
                listening = None
                for _ in range(4):
                    pkt = ws.receive_json()
                    if pkt.get("type") == "state":
                        listening = pkt
                        break
                self.assertEqual(listening, {"type": "state", "state": "listening"})

                ws.send_bytes(b"\x00\x00" * 160)
                ws.send_json({"action": "stop"})

                # Drain broadcasts until result arrives
                seen_types = []
                result_msg = None
                for _ in range(8):
                    pkt = ws.receive_json()
                    seen_types.append(pkt.get("type"))
                    if pkt.get("type") == "result":
                        result_msg = pkt
                        break

                self.assertIsNotNone(result_msg, f"Did not receive result; saw {seen_types}")
                self.assertEqual(result_msg["robot_state"], "happy")
                self.assertEqual(result_msg["formatted_display"], "Test result")
        finally:
            self.hub_main.nova = orig_nova

    def test_orchestrator_redacts_before_vault_write(self):
        async def _run():
            with tempfile.TemporaryDirectory(prefix="nova_redact_", ignore_cleanup_errors=True) as d:
                memory = EpisodicMemoryStore(persist_dir=d)
                missions = MissionQueueStore(persist_dir=d)
                orch = NovaOrchestrator(
                    brain=_StubBrain(),
                    memory=memory,
                    missions=missions,
                    mesh=SpokeMeshManager(),
                    telemetry=SystemTelemetryMonitor(),
                )
                resp = await orch.execute_audio_pipeline(audio_bytes=b"\x00\x00" * 160, platform="unit")
                self.assertIn("sensitive_data_redacted", resp.policy_flags)
                self.assertNotIn("482910", resp.roman_urdu_transcript)
                self.assertNotIn("12345-6789012-3", resp.roman_urdu_transcript)
                self.assertIn("[REDACTED OTP]", resp.roman_urdu_transcript)
                self.assertIn("[REDACTED ID]", resp.roman_urdu_transcript)

                saved = await memory.recent(limit=1)
                self.assertEqual(len(saved), 1)
                self.assertNotIn("482910", saved[0]["transcript"])
                self.assertNotIn("12345-6789012-3", saved[0]["transcript"])
                gc.collect()

        asyncio.run(_run())

    def test_compliance_helpers(self):
        self.assertIn("[REDACTED OTP]", redact_sensitive_info("OTP: 123456"))
        cleaned = strip_sensitive_fields({"api_key": "k", "note": "CNIC 12345-6789012-3", "ok": True})
        self.assertNotIn("api_key", cleaned)
        self.assertIn("[REDACTED ID]", cleaned["note"])
        self.assertTrue(cleaned["ok"])


if __name__ == "__main__":
    unittest.main()
