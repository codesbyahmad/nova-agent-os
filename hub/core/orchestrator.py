import time
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field
from .brain import NeuralAudioBrain
from .memory import EpisodicMemoryStore
from .compliance import redact_sensitive_info
from .learning import AdaptiveLearner


class TelemetryResponse(BaseModel):
    episode_id: str
    roman_urdu_transcript: str
    aasan_khulasa: list[str]
    formatted_display: str
    robot_state: Literal["happy", "alert", "neutral"]
    spoke_command: Literal["none", "volume_up", "volume_down", "go_home"]
    latency_ms: int
    memory_hits: int
    recalled_context: list[dict[str, Any]] = Field(default_factory=list)


class NovaOrchestrator:
    def __init__(
        self,
        brain: NeuralAudioBrain,
        memory: EpisodicMemoryStore,
        learner: AdaptiveLearner | None = None,
    ):
        self.brain = brain
        self.memory = memory
        self.learner = learner

    async def execute_audio_pipeline(
        self,
        audio_bytes: bytes,
        mime_type: Optional[str] = None,
        platform: str = "windows",
        sample_rate: int = 16000,
        channels: int = 1,
    ) -> TelemetryResponse:
        t0 = time.perf_counter()
        if not isinstance(audio_bytes, (bytes, bytearray)) or not bytes(audio_bytes):
            raise ValueError("Audio payload is empty")

        recent_logs = await self.memory.recent(limit=2)
        prior_context = "\n".join(item["content"] for item in recent_logs) if recent_logs else ""

        learning_context = await self.learner.prompt_context() if self.learner is not None else ""
        combined_context = "\n".join(part for part in (prior_context, learning_context) if part)
        decoded = await self.brain.infer_audio(
            audio_bytes=audio_bytes,
            mime_type=mime_type,
            memory_context=combined_context,
            sample_rate=sample_rate,
            channels=channels,
        )

        safe_transcript = redact_sensitive_info(decoded.roman_urdu_transcript)
        safe_bullets = [redact_sensitive_info(bullet) for bullet in decoded.aasan_khulasa]
        related_memories = await self.memory.search(safe_transcript, limit=2)
        ep_id = await self.memory.save_episode(
            transcript=safe_transcript,
            bullets=safe_bullets,
            platform=platform,
        )

        bullets_md = "\n".join(f"• {b}" for b in safe_bullets)
        formatted = f"ROMAN URDU TRANSCRIPT\n{safe_transcript}\n\nAASAN KHULASA\n{bullets_md}"
        if related_memories:
            top_mem = related_memories[0]["metadata"].get("summary", "")
            if top_mem:
                formatted += f"\n\nLINKED MEMORY\n↳ {top_mem}"

        latency = int((time.perf_counter() - t0) * 1000)

        return TelemetryResponse(
            episode_id=ep_id,
            roman_urdu_transcript=decoded.roman_urdu_transcript,
            aasan_khulasa=decoded.aasan_khulasa,
            formatted_display=formatted,
            robot_state=decoded.emotion_state,
            spoke_command=decoded.device_command,
            latency_ms=latency,
            memory_hits=len(related_memories),
            recalled_context=related_memories,
        )