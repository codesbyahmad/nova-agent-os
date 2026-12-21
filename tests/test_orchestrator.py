"""Offline tests for the N.O.V.A. v5 orchestrator pipelines (audio, vision, chat, TTS)."""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from core.brain import (  # noqa: E402
    ActionItem,
    ExtractedEntity,
    NeuralDecodeSchema,
    VisionDecodeSchema,
)
from core.learning import AdaptiveLearner  # noqa: E402
from core.memory import EpisodicMemoryStore  # noqa: E402
from core.missions import MissionQueueStore  # noqa: E402
from core.orchestrator import NovaOrchestrator  # noqa: E402
from core.spokes import SpokeMeshManager, SystemTelemetryMonitor  # noqa: E402


class _RecordingWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)


class _StubBrain:
    def __init__(self):
        self.model = "gemini-3.5-flash-lite"
        self.tts_model = "gemini-3.8-flash-lite-tts"
        self.live_transcribe_model = "gemini-3.5-transcribe-live"
        self.audio_payload: NeuralDecodeSchema | None = None
        self.vision_payload: VisionDecodeSchema | None = None
        self.chat_tokens: list[str] = ["Nova ", "reply"]
        self.tts_result: tuple[bytes, str, str] = (b"RIFFaudio", "audio/wav", "tts-model")
        self.calls: list[dict[str, Any]] = []
        self.audio_error: Exception | None = None

    async def infer_audio(self, **kwargs):
        self.calls.append({"op": "infer_audio", **kwargs})
        if self.audio_error is not None:
            raise self.audio_error
        payload = self.audio_payload or NeuralDecodeSchema(
            roman_urdu_transcript="Hello duniya", aasan_khulasa=["Greeting"]
        )
        return payload, kwargs.get("model_override") or self.model

    async def infer_vision(self, **kwargs):
        self.calls.append({"op": "infer_vision", **kwargs})
        payload = self.vision_payload or VisionDecodeSchema(
            roman_urdu_summary="Screen theek hai", aasan_khulasa=["OK"]
        )
        return payload, kwargs.get("model_override") or self.model

    async def stream_agent_chat(self, **kwargs):
        self.calls.append({"op": "stream_agent_chat", **kwargs})
        for token in self.chat_tokens:
            yield token

    async def synthesize_speech(self, **kwargs):
        self.calls.append({"op": "synthesize_speech", **kwargs})
        return self.tts_result


def _build(tmp_path, brain=None, learner=None, spoke_capabilities=None):
    vault = str(tmp_path / "vault")
    memory = EpisodicMemoryStore(persist_dir=vault)
    missions = MissionQueueStore(persist_dir=vault)
    mesh = SpokeMeshManager()
    telemetry = SystemTelemetryMonitor()
    orch = NovaOrchestrator(
        brain=brain or _StubBrain(),
        memory=memory,
        missions=missions,
        mesh=mesh,
        telemetry=telemetry,
        learner=learner,
    )
    return orch, memory, missions, mesh, telemetry


async def _register_spoke(mesh: SpokeMeshManager, capabilities=None):
    ws = _RecordingWebSocket()
    spoke = await mesh.register(
        websocket=ws,
        platform="windows",
        name="Unit Spoke",
        role="audio-spoke",
        capabilities=capabilities if capabilities is not None else ["os-commands", "audio"],
    )
    ws.sent.clear()
    return spoke, ws


def _run_audio(orch, **kwargs):
    return asyncio.run(
        orch.execute_audio_pipeline(audio_bytes=b"\x00\x00" * 160, platform="unit", **kwargs)
    )


def test_audio_pipeline_enrichment_redaction_missions_and_dispatch(tmp_path):
    brain = _StubBrain()
    brain.audio_payload = NeuralDecodeSchema(
        roman_urdu_transcript="Mera OTP 123456 hai اور meeting kal hai.",
        english_translation="My OTP 123456 and meeting is tomorrow.",
        aasan_khulasa=["OTP 123456 share na karein", "Meeting kal hai"],
        emotion_state="urgent",
        urgency_score=80,
        sound_events=["speech", "siren"],
        entities=[ExtractedEntity(category="code_otp", value="OTP 123456")],
        action_items=[
            ActionItem(
                title="Call Ali about CNIC 12345-6789012-3",
                priority="high",
                due_hint="aaj shaam",
            ),
            ActionItem(title="Prepare meeting notes", priority="medium"),
        ],
        suggested_replies=["Theek hai, main dekh lunga"],
        device_command="volume_up",
    )
    orch, memory, missions, mesh, telemetry = _build(tmp_path, brain=brain)

    async def _run():
        spoke, ws = await _register_spoke(mesh)
        # Seed a prior memory so the brain receives memory context.
        await memory.save_episode(
            transcript="Prior meeting at 5 baje",
            bullets=["Prior meeting"],
            platform="unit",
        )
        response = await orch.execute_audio_pipeline(
            audio_bytes=b"\x00\x00" * 160, platform="unit"
        )
        return spoke, ws, response

    spoke, ws, response = asyncio.run(_run())

    # Sanitization + redaction
    assert "non_latin_script_stripped" in response.policy_flags
    assert "sensitive_data_redacted" in response.policy_flags
    assert "اور" not in response.roman_urdu_transcript
    assert "123456" not in response.roman_urdu_transcript
    assert "[REDACTED OTP]" in response.roman_urdu_transcript
    assert "123456" not in response.english_translation
    assert "123456" not in response.formatted_display

    # Device command was allowlisted + low impact => dispatched.
    assert response.spoke_command == "volume_up"
    assert response.pending_command == "none"
    assert response.command_confirmation_required is False
    assert response.robot_state == "urgent"
    assert response.model_used == "gemini-3.5-flash-lite"

    # Missions auto-created, redacted, linked to the episode.
    assert len(response.created_missions) == 2
    active = asyncio.run(missions.list_missions(status="active"))
    titles = [m["title"] for m in active]
    assert any("Call Ali" in t for t in titles)
    assert all("12345-6789012-3" not in t for t in titles)
    assert all(m["source_episode_id"] == response.episode_id for m in active)

    # Vault persisted redacted content only.
    saved = next(
        item
        for item in asyncio.run(memory.recent(limit=10))
        if item["id"] == response.episode_id
    )
    assert saved["id"] == response.episode_id
    assert "123456" not in saved["transcript"]
    assert saved["device_command"] == "volume_up"
    assert saved["model_used"] == "gemini-3.5-flash-lite"
    assert "123456" not in str(saved["entities"])

    # Memory context from the seeded episode reached the brain.
    call = brain.calls[-1]
    assert call["op"] == "infer_audio"
    assert "Prior meeting at 5 baje" in call["memory_context"]
    assert call["audio_bytes"] == b"\x00\x00" * 160

    # Mesh events: broadcast (redacted), spoke_command, hazard alert.
    types = [m.get("type") for m in ws.sent]
    assert "decode_broadcast" in types
    assert "spoke_command" in types
    assert "hazard_alert" in types
    broadcast = next(m for m in ws.sent if m.get("type") == "decode_broadcast")
    assert "123456" not in str(broadcast)
    cmd_packet = next(m for m in ws.sent if m.get("type") == "spoke_command")
    assert cmd_packet["command"] == "volume_up"
    assert cmd_packet["confirmed"] is False
    assert cmd_packet["args"] == {"source_episode": response.episode_id}
    hazard = next(m for m in ws.sent if m.get("type") == "hazard_alert")
    assert hazard["urgency_score"] == 80
    assert "siren" in hazard["hazards"]

    # Telemetry
    assert telemetry.total_decodes == 1
    assert telemetry.total_hazards == 1
    assert telemetry.last_urgency == 80


def test_audio_pipeline_handles_provider_error(tmp_path):
    brain = _StubBrain()
    brain.audio_error = RuntimeError("provider offline")
    orch, memory, _, _, telemetry = _build(tmp_path, brain=brain)

    try:
        _run_audio(orch)
    except RuntimeError as exc:
        assert "provider offline" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("provider error should propagate to the caller")

    assert asyncio.run(memory.recent(limit=5)) == []
    assert telemetry.total_decodes == 0


def test_audio_pipeline_empty_transcript_is_not_persisted(tmp_path):
    brain = _StubBrain()
    brain.audio_payload = NeuralDecodeSchema(
        roman_urdu_transcript="", aasan_khulasa=[], device_command="none"
    )
    orch, memory, missions, _, _ = _build(tmp_path, brain=brain)
    response = _run_audio(orch)
    assert response.episode_id == ""
    assert asyncio.run(memory.recent(limit=5)) == []
    assert asyncio.run(missions.list_missions(status="all")) == []


def test_audio_pipeline_model_override_is_validated_and_forwarded(tmp_path):
    brain = _StubBrain()
    orch, _, _, _, _ = _build(tmp_path, brain=brain)

    ok = _run_audio(orch, model_override="gemini-4-neon")
    assert ok.model_used == "gemini-4-neon"
    assert brain.calls[-1]["model_override"] == "gemini-4-neon"

    try:
        _run_audio(orch, model_override="gpt-4o")
    except ValueError as exc:
        assert "Unsupported or disallowed model" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("invalid model override must raise ValueError")


def test_vision_pipeline_redacts_persists_and_alerts(tmp_path):
    brain = _StubBrain()
    brain.vision_payload = VisionDecodeSchema(
        roman_urdu_summary="Screen par error aur CNIC 12345-6789012-3 nazar aa raha hai.",
        english_summary="Error dialog with CNIC 12345-6789012-3",
        extracted_text="ERROR 500\nCNIC: 12345-6789012-3\nOTP: 654321",
        aasan_khulasa=["Error dialog visible"],
        detected_objects=["error_dialog", "text_field"],
        hazards=["error"],
        emotion_state="alert",
        urgency_score=82,
        action_items=[ActionItem(title="Screenshot share karein", priority="high")],
        suggested_replies=["Main screenshot bhejta hoon"],
    )
    orch, memory, missions, mesh, telemetry = _build(tmp_path, brain=brain)

    async def _run():
        spoke, ws = await _register_spoke(mesh)
        result = await orch.execute_vision_pipeline(
            image_bytes=b"\x89PNG\r\n\x1a\nfake",
            mime_type="image/png",
            prompt_hint="scan",
            platform="windows-hud",
        )
        return ws, result

    ws, result = asyncio.run(_run())
    assert result.roman_urdu_summary.startswith("Screen par error")
    assert "12345-6789012-3" not in result.roman_urdu_summary
    assert "654321" not in result.extracted_text
    assert "[REDACTED OTP]" in result.extracted_text
    assert "[REDACTED ID]" in result.extracted_text
    assert "sensitive_data_redacted" in result.policy_flags
    assert len(result.created_missions) == 1
    assert result.model_used == "gemini-3.5-flash-lite"
    assert telemetry.total_vision_scans == 1
    assert telemetry.total_hazards == 1

    saved = next(
        item
        for item in asyncio.run(memory.recent(limit=10))
        if item["id"] == result.episode_id
    )
    assert saved["source_type"] == "vision"
    assert "12345-6789012-3" not in saved["transcript"]
    assert "654321" not in str(saved["entities"])
    assert len(asyncio.run(missions.list_missions(status="active"))) == 1

    types = [m.get("type") for m in ws.sent]
    assert "vision_broadcast" in types
    assert "hazard_alert" in types
    assert "12345-6789012-3" not in str(ws.sent)

    call = brain.calls[-1]
    assert call["op"] == "infer_vision"
    assert call["image_bytes"] == b"\x89PNG\r\n\x1a\nfake"
    assert call["prompt_hint"] == "scan"


def test_chat_pipeline_streams_context_and_persists_redacted_episode(tmp_path):
    brain = _StubBrain()
    brain.chat_tokens = ["Aap ka ", "OTP 999888 ", "safe hai"]
    learner = AdaptiveLearner()
    asyncio.run(learner.correction(wrong="novaa", correct="N.O.V.A."))
    orch, memory, missions, _, _ = _build(tmp_path, brain=brain, learner=learner)

    async def _run():
        await memory.save_episode(
            transcript="Kal bank jana hai", bullets=["Bank visit"], platform="unit"
        )
        await missions.add_mission(title="Bank visit", priority="high", due_hint="kal")
        events = [
            ev
            async for ev in orch.stream_chat_pipeline(
                message="Mera OTP 999888 hai, kya karna hai?",
                history=[{"role": "user", "text": "Salam"}, {"role": "assistant", "text": "Walaikum"}],
            )
        ]
        return events

    events = asyncio.run(_run())
    assert events[0]["type"] == "meta"
    assert events[0]["active_missions"] == 1
    chunks = [e["text"] for e in events if e["type"] == "chunk"]
    assert chunks == brain.chat_tokens
    assert events[-1]["type"] == "done"
    assert "latency_ms" in events[-1]

    call = brain.calls[-1]
    assert call["op"] == "stream_agent_chat"
    assert "Kal bank jana hai" in call["memory_context"]
    assert "Personal vocabulary corrections" in call["memory_context"]
    assert "novaa -> N.O.V.A." in call["memory_context"]
    assert "Bank visit" in call["missions_context"]
    assert call["history"] == [
        {"role": "user", "text": "Salam"},
        {"role": "assistant", "text": "Walaikum"},
    ]

    saved = next(
        item
        for item in asyncio.run(memory.recent(limit=10))
        if item["source_type"] == "chat"
    )
    assert saved["source_type"] == "chat"
    assert "999888" not in saved["transcript"]
    assert "[REDACTED OTP]" in saved["transcript"]
    assert "Aap ka" in saved["transcript"] and "safe hai" in saved["transcript"]

    # Model override validation also applies to the chat pipeline.
    async def _bad_override():
        return [ev async for ev in orch.stream_chat_pipeline(message="hi", model_override="gpt-4o")]

    try:
        asyncio.run(_bad_override())
    except ValueError as exc:
        assert "Unsupported or disallowed model" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("invalid chat model override must raise ValueError")


def test_tts_pipeline_returns_audio_and_records_telemetry(tmp_path):
    brain = _StubBrain()
    orch, _, _, _, telemetry = _build(tmp_path, brain=brain)
    audio, mime, model_used, latency_ms = asyncio.run(
        orch.execute_tts_pipeline(text="Salam", voice="Kore", style="warm")
    )
    assert audio == b"RIFFaudio"
    assert mime == "audio/wav"
    assert model_used == "tts-model"
    assert latency_ms >= 0
    assert telemetry.total_tts_calls == 1
    call = brain.calls[-1]
    assert call == {
        "op": "synthesize_speech",
        "text": "Salam",
        "voice": "Kore",
        "style": "warm",
    }
