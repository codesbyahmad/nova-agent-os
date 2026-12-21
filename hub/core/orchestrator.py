import time
from typing import Any, AsyncGenerator, Literal, Optional

from pydantic import BaseModel, Field

from .brain import (
    ActionItem,
    ExtractedEntity,
    NeuralAudioBrain,
    SpeakerProfile,
)
from .compliance import redact_sensitive_info, strip_sensitive_fields
from .learning import AdaptiveLearner
from .memory import EpisodicMemoryStore
from .missions import MissionQueueStore
from .policy import (
    evaluate_device_command,
    resolve_model,
    sanitize_roman_urdu,
    sanitize_roman_urdu_list,
)
from .spokes import SpokeMeshManager, SystemTelemetryMonitor


class TelemetryResponse(BaseModel):
    # v3.0 backward-compatible fields
    episode_id: str
    roman_urdu_transcript: str
    aasan_khulasa: list[str]
    formatted_display: str
    robot_state: Literal["happy", "alert", "neutral", "urgent", "calm", "excited"]
    spoke_command: Literal[
        "none",
        "volume_up",
        "volume_down",
        "mute",
        "go_home",
        "flash_alert",
        "open_settings",
        "lock_screen",
        "take_note",
        "play_pause",
    ]
    latency_ms: int
    memory_hits: int
    recalled_context: list[dict[str, Any]] = Field(default_factory=list)

    # v5.0 Sci-Fi Hyperion Realistic Extensions
    english_translation: str = ""
    urgency_score: int = 20
    sound_events: list[str] = Field(default_factory=lambda: ["speech"])
    speaker_profile: SpeakerProfile = Field(default_factory=SpeakerProfile)
    entities: list[ExtractedEntity] = Field(default_factory=list)
    action_items: list[ActionItem] = Field(default_factory=list)
    suggested_replies: list[str] = Field(default_factory=list)
    confidence: float = 0.92
    model_used: str = ""
    timestamp: int = Field(default_factory=lambda: int(time.time()))
    created_missions: list[dict[str, Any]] = Field(default_factory=list)
    policy_flags: list[str] = Field(default_factory=list)
    command_confirmation_required: bool = False
    pending_command: str = "none"


class VisionTelemetryResponse(BaseModel):
    episode_id: str
    roman_urdu_summary: str
    english_summary: str = ""
    extracted_text: str = ""
    aasan_khulasa: list[str] = Field(default_factory=list)
    detected_objects: list[str] = Field(default_factory=list)
    hazards: list[str] = Field(default_factory=list)
    robot_state: Literal["happy", "alert", "neutral", "urgent", "calm", "excited"] = "neutral"
    urgency_score: int = 15
    action_items: list[ActionItem] = Field(default_factory=list)
    suggested_replies: list[str] = Field(default_factory=list)
    latency_ms: int
    model_used: str = ""
    timestamp: int = Field(default_factory=lambda: int(time.time()))
    created_missions: list[dict[str, Any]] = Field(default_factory=list)
    policy_flags: list[str] = Field(default_factory=list)


HAZARD_SOUND_KEYWORDS = {"siren", "alarm", "fire_alarm", "smoke_alarm", "scream", "crash", "glass_breaking", "doorbell", "knocking", "crying"}


class NovaOrchestrator:
    def __init__(
        self,
        brain: NeuralAudioBrain,
        memory: EpisodicMemoryStore,
        missions: Optional[MissionQueueStore] = None,
        mesh: Optional[SpokeMeshManager] = None,
        telemetry: Optional[SystemTelemetryMonitor] = None,
        learner: Optional[AdaptiveLearner] = None,
    ):
        self.brain = brain
        self.memory = memory
        self.missions = missions or MissionQueueStore()
        self.mesh = mesh or SpokeMeshManager()
        self.telemetry = telemetry or SystemTelemetryMonitor()
        self.learner = learner

    async def execute_audio_pipeline(
        self,
        audio_bytes: bytes,
        mime_type: Optional[str] = None,
        platform: str = "windows",
        sample_rate: int = 16000,
        channels: int = 1,
        model_override: Optional[str] = None,
    ) -> TelemetryResponse:
        t0 = time.perf_counter()

        recent_logs = await self.memory.recent(limit=3)
        prior_context = "\n".join(item["content"] for item in recent_logs) if recent_logs else ""

        resolved_override = (
            resolve_model(requested=model_override, default_model=self.brain.model)
            if model_override
            else None
        )

        decoded, model_used = await self.brain.infer_audio(
            audio_bytes=audio_bytes,
            mime_type=mime_type,
            memory_context=prior_context,
            sample_rate=sample_rate,
            channels=channels,
            model_override=resolved_override,
        )

        policy_flags: list[str] = []
        clean_transcript, tr_modified = sanitize_roman_urdu(decoded.roman_urdu_transcript)
        clean_khulasa, kh_modified = sanitize_roman_urdu_list(decoded.aasan_khulasa)
        clean_replies, rep_modified = sanitize_roman_urdu_list(decoded.suggested_replies)
        if tr_modified or kh_modified or rep_modified:
            policy_flags.append("non_latin_script_stripped")

        redacted_transcript = redact_sensitive_info(clean_transcript)
        redacted_english = redact_sensitive_info(decoded.english_translation)
        redacted_khulasa = [redact_sensitive_info(b) for b in clean_khulasa]
        redacted_replies = [redact_sensitive_info(r) for r in clean_replies]
        if (
            redacted_transcript != clean_transcript
            or redacted_english != decoded.english_translation
            or redacted_khulasa != clean_khulasa
            or redacted_replies != clean_replies
        ):
            policy_flags.append("sensitive_data_redacted")
        clean_transcript = redacted_transcript
        clean_khulasa = redacted_khulasa
        clean_replies = redacted_replies

        cmd_decision = evaluate_device_command(decoded.device_command, confirmed=False)
        # SECURITY: only fully-approved commands are exposed as `spoke_command`.
        # A held high-impact command (e.g. go_home/lock_screen/flash_alert) must
        # NEVER be sent back to a spoke/HUD as executable before confirmation;
        # it is surfaced via `pending_command` + command_confirmation_request.
        effective_command = cmd_decision.command if cmd_decision.approved else "none"
        pending_command = "none"
        if not cmd_decision.allowed:
            policy_flags.append("disallowed_command_blocked")
        elif cmd_decision.requires_confirmation and not cmd_decision.approved:
            policy_flags.append("command_confirmation_required")
            pending_command = cmd_decision.command

        related_memories = await self.memory.search(clean_transcript, limit=3)
        latency = int((time.perf_counter() - t0) * 1000)

        entities_dicts = strip_sensitive_fields([e.model_dump() for e in decoded.entities])
        ep_id = await self.memory.save_episode(
            transcript=clean_transcript,
            bullets=clean_khulasa,
            platform=platform,
            english_translation=redacted_english,
            emotion_state=decoded.emotion_state,
            urgency_score=decoded.urgency_score,
            sound_events=decoded.sound_events,
            entities=entities_dicts,
            device_command=effective_command,
            model_used=model_used,
            latency_ms=latency,
            source_type="audio",
        )

        created_missions: list[dict[str, Any]] = []
        for item in decoded.action_items[:3]:
            if item.title.strip():
                mission = await self.missions.add_mission(
                    title=redact_sensitive_info(item.title),
                    priority=item.priority,
                    due_hint=redact_sensitive_info(item.due_hint),
                    source_episode_id=ep_id,
                )
                created_missions.append(mission)

        bullets_md = "\n".join(f"• {b}" for b in clean_khulasa)
        formatted = f"ROMAN URDU TRANSCRIPT\n{clean_transcript}\n\nAASAN KHULASA\n{bullets_md}"
        if redacted_english:
            formatted += f"\n\nENGLISH TRANSLATION\n{redacted_english}"
        if related_memories:
            top_mem = related_memories[0]["metadata"].get("summary", "")
            if top_mem:
                formatted += f"\n\nLINKED MEMORY\n↳ {top_mem}"

        self.telemetry.record_decode(
            latency_ms=latency,
            urgency_score=decoded.urgency_score,
            state=decoded.emotion_state,
            kind="audio",
        )

        response = TelemetryResponse(
            episode_id=ep_id,
            roman_urdu_transcript=clean_transcript,
            aasan_khulasa=clean_khulasa,
            formatted_display=formatted,
            robot_state=decoded.emotion_state,
            spoke_command=effective_command,
            latency_ms=latency,
            memory_hits=len(related_memories),
            recalled_context=related_memories,
            english_translation=redacted_english,
            urgency_score=decoded.urgency_score,
            sound_events=decoded.sound_events,
            speaker_profile=decoded.speaker_profile,
            entities=decoded.entities,
            action_items=decoded.action_items,
            suggested_replies=clean_replies,
            confidence=decoded.confidence,
            model_used=model_used,
            created_missions=created_missions,
            policy_flags=policy_flags,
            command_confirmation_required=cmd_decision.requires_confirmation and not cmd_decision.approved,
            pending_command=pending_command,
        )

        # Broadcast redacted telemetry event across all HUD dashboards & spokes
        await self.mesh.broadcast({"type": "decode_broadcast", "payload": strip_sensitive_fields(response.model_dump())})

        # Policy-gated OS command dispatch (only low-impact, already-approved
        # commands reach here; the mesh re-validates the allowlist itself).
        if cmd_decision.approved:
            await self.mesh.dispatch_command(cmd_decision.command, args={"source_episode": ep_id})
        elif cmd_decision.requires_confirmation and not cmd_decision.approved:
            await self.mesh.broadcast(
                {
                    "type": "command_confirmation_request",
                    "command": cmd_decision.command,
                    "episode_id": ep_id,
                    "reason": cmd_decision.reason,
                }
            )

        # Trigger haptic/visual hazard strobe across spokes on high urgency or acoustic hazard
        detected_hazards = [s for s in decoded.sound_events if s.lower().replace(" ", "_") in HAZARD_SOUND_KEYWORDS]
        if decoded.urgency_score >= 75 or detected_hazards:
            await self.mesh.broadcast(
                {
                    "type": "hazard_alert",
                    "urgency_score": decoded.urgency_score,
                    "hazards": detected_hazards or [decoded.emotion_state],
                    "summary": clean_transcript[:160],
                    "episode_id": ep_id,
                }
            )

        return response

    async def execute_vision_pipeline(
        self,
        image_bytes: bytes,
        mime_type: Optional[str] = None,
        prompt_hint: str = "",
        platform: str = "web-hud",
        model_override: Optional[str] = None,
    ) -> VisionTelemetryResponse:
        t0 = time.perf_counter()
        recent_logs = await self.memory.recent(limit=2)
        prior_context = "\n".join(item["content"] for item in recent_logs) if recent_logs else ""

        resolved_override = (
            resolve_model(requested=model_override, default_model=self.brain.model)
            if model_override
            else None
        )

        decoded, model_used = await self.brain.infer_vision(
            image_bytes=image_bytes,
            mime_type=mime_type,
            prompt_hint=prompt_hint,
            memory_context=prior_context,
            model_override=resolved_override,
        )
        latency = int((time.perf_counter() - t0) * 1000)

        policy_flags: list[str] = []
        clean_summary, sum_modified = sanitize_roman_urdu(decoded.roman_urdu_summary)
        clean_khulasa, kh_modified = sanitize_roman_urdu_list(decoded.aasan_khulasa)
        clean_replies, rep_modified = sanitize_roman_urdu_list(decoded.suggested_replies)
        if sum_modified or kh_modified or rep_modified:
            policy_flags.append("non_latin_script_stripped")

        redacted_summary = redact_sensitive_info(clean_summary)
        redacted_eng_summary = redact_sensitive_info(decoded.english_summary)
        redacted_ocr = redact_sensitive_info(decoded.extracted_text)
        redacted_khulasa = [redact_sensitive_info(b) for b in clean_khulasa]
        redacted_replies = [redact_sensitive_info(r) for r in clean_replies]
        if (
            redacted_summary != clean_summary
            or redacted_eng_summary != decoded.english_summary
            or redacted_ocr != decoded.extracted_text
            or redacted_khulasa != clean_khulasa
            or redacted_replies != clean_replies
        ):
            policy_flags.append("sensitive_data_redacted")
        clean_summary = redacted_summary
        clean_khulasa = redacted_khulasa
        clean_replies = redacted_replies

        ep_id = await self.memory.save_episode(
            transcript=clean_summary,
            bullets=clean_khulasa,
            platform=platform,
            english_translation=redacted_eng_summary,
            emotion_state=decoded.emotion_state,
            urgency_score=decoded.urgency_score,
            sound_events=decoded.hazards,
            entities=strip_sensitive_fields([{"category": "other", "value": obj} for obj in decoded.detected_objects[:6]]),
            device_command="none",
            model_used=model_used,
            latency_ms=latency,
            source_type="vision",
        )

        created_missions: list[dict[str, Any]] = []
        for item in decoded.action_items[:3]:
            if item.title.strip():
                mission = await self.missions.add_mission(
                    title=redact_sensitive_info(item.title),
                    priority=item.priority,
                    due_hint=redact_sensitive_info(item.due_hint),
                    source_episode_id=ep_id,
                )
                created_missions.append(mission)

        self.telemetry.record_decode(
            latency_ms=latency,
            urgency_score=decoded.urgency_score,
            state=decoded.emotion_state,
            kind="vision",
        )

        result = VisionTelemetryResponse(
            episode_id=ep_id,
            roman_urdu_summary=clean_summary,
            english_summary=redacted_eng_summary,
            extracted_text=redacted_ocr,
            aasan_khulasa=clean_khulasa,
            detected_objects=decoded.detected_objects,
            hazards=decoded.hazards,
            robot_state=decoded.emotion_state,
            urgency_score=decoded.urgency_score,
            action_items=decoded.action_items,
            suggested_replies=clean_replies,
            latency_ms=latency,
            model_used=model_used,
            created_missions=created_missions,
            policy_flags=policy_flags,
        )

        await self.mesh.broadcast({"type": "vision_broadcast", "payload": strip_sensitive_fields(result.model_dump())})
        if decoded.urgency_score >= 75 or decoded.hazards:
            await self.mesh.broadcast(
                {
                    "type": "hazard_alert",
                    "urgency_score": decoded.urgency_score,
                    "hazards": decoded.hazards or ["visual_alert"],
                    "summary": clean_summary[:160],
                    "episode_id": ep_id,
                }
            )
        return result

    async def stream_chat_pipeline(
        self,
        message: str,
        history: Optional[list[dict[str, str]]] = None,
        model_override: Optional[str] = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        t0 = time.perf_counter()
        recalled = await self.memory.search(message, limit=4)
        recent = await self.memory.recent(limit=3)
        seen = set()
        merged_mem = []
        for item in recalled + recent:
            if item["id"] not in seen:
                seen.add(item["id"])
                merged_mem.append(item)
        mem_ctx = "\n".join(f"- [{m['metadata']['platform']}] {m['transcript']} (Summary: {m['summary']})" for m in merged_mem[:5])
        if self.learner is not None:
            learner_ctx = await self.learner.prompt_context()
            if learner_ctx:
                mem_ctx = (mem_ctx + "\n\n" + learner_ctx).strip()

        active_missions = await self.missions.list_missions(status="active", limit=6)
        missions_ctx = "\n".join(f"- ({m['priority'].upper()}) {m['title']} {m['due_hint']}" for m in active_missions)

        yield {"type": "meta", "recalled_count": len(recalled), "active_missions": len(active_missions)}

        resolved_override = (
            resolve_model(requested=model_override, default_model=self.brain.model)
            if model_override
            else None
        )

        full_reply: list[str] = []
        async for token in self.brain.stream_agent_chat(
            message=message,
            memory_context=mem_ctx,
            missions_context=missions_ctx,
            history=history,
            model_override=resolved_override,
        ):
            full_reply.append(token)
            yield {"type": "chunk", "text": token}

        latency = int((time.perf_counter() - t0) * 1000)
        reply_text = "".join(full_reply).strip()
        if reply_text:
            safe_message = redact_sensitive_info(message)
            safe_reply = redact_sensitive_info(reply_text)
            await self.memory.save_episode(
                transcript=f"User: {safe_message} | N.O.V.A.: {safe_reply[:280]}",
                bullets=[safe_reply[:180]],
                platform="agent-terminal",
                emotion_state="neutral",
                urgency_score=10,
                model_used=model_override or self.brain.model,
                latency_ms=latency,
                source_type="chat",
            )
        yield {"type": "done", "latency_ms": latency}

    async def execute_tts_pipeline(
        self,
        text: str,
        voice: str = "Kore",
        style: str = "clear, natural, and warm",
    ) -> tuple[bytes, str, str, int]:
        t0 = time.perf_counter()
        audio_bytes, mime, model_used = await self.brain.synthesize_speech(text=text, voice=voice, style=style)
        latency = int((time.perf_counter() - t0) * 1000)
        self.telemetry.record_decode(latency_ms=latency, urgency_score=0, state="happy", kind="tts")
        return audio_bytes, mime, model_used, latency
