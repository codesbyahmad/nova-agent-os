"""N.O.V.A. Neural Audio Brain — provider-agnostic inference facade.

This module defines the shared Pydantic decode/vision schemas and the system
prompts, and delegates every model call to :class:`ProviderRouter`.
It intentionally does NOT import ``google-genai`` (or any vendor SDK): the only
SDK-specific code lives in ``core/providers/gemini_provider.py`` and
``core/providers/deepseek_provider.py``.
"""

import io
import os
import wave
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Literal, Optional

from pydantic import BaseModel, Field

from .providers import (
    DEEPSEEK_DEFAULT_MODEL,
    GEMINI_DEFAULT_MODEL,
    ProviderResponseError,
    ProviderRouter,
    ProviderUnavailableError,
    deepseek_is_active,
    deepseek_tier_models,
    strip_json_fences,
)


AVAILABLE_MODELS = [
    {
        "id": "gemini-3.5-flash-lite",
        "label": "FLASH-LITE 3.5",
        "tier": "ULTRA-FAST",
        "description": "Sub-second low-latency acoustic & live captioning engine.",
    },
    {
        "id": "gemini-4-hydrogen",
        "label": "GEMINI 4 HYDROGEN",
        "tier": "BALANCED NEURAL",
        "description": "Fast, balanced Gemini 4 multimodal reasoning & vision cortex.",
    },
    {
        "id": "gemini-4-neon",
        "label": "GEMINI 4 NEON",
        "tier": "FRONTIER TACTICAL",
        "description": "Frontier-level intelligence for deep context & complex commands.",
    },
    {
        "id": "gemini-4-carbon",
        "label": "GEMINI 4 CARBON",
        "tier": "MAXIMUM REASONING",
        "description": "Deepest frontier reasoning for complex multi-step agent tasks.",
    },
]

AVAILABLE_VOICES = [
    {"id": "Kore", "label": "KORE", "tone": "Clear & Warm"},
    {"id": "Puck", "label": "PUCK", "tone": "Expressive & Crisp"},
    {"id": "Fenrir", "label": "FENRIR", "tone": "Deep & Tactical"},
    {"id": "Aoede", "label": "AOEDE", "tone": "Calm & Melodic"},
    {"id": "Charon", "label": "CHARON", "tone": "Authoritative"},
    {"id": "Zephyr", "label": "ZEPHYR", "tone": "Light & Natural"},
]

ALLOWED_VOICE_IDS: frozenset[str] = frozenset(v["id"] for v in AVAILABLE_VOICES)


def deepseek_model_catalog(force: bool = False) -> list[dict[str, str]]:
    """Model catalog entries for DeepSeek models exposed via the active router env."""
    if not force and not deepseek_is_active():
        return []
    tiers = deepseek_tier_models()
    tier_labels = {
        "fast": "ULTRA-FAST // DEEPSEEK",
        "balanced": "BALANCED // DEEPSEEK",
        "tactical": "TACTICAL // DEEPSEEK",
        "max": "MAX REASONING // DEEPSEEK",
    }
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for tier in ("fast", "balanced", "tactical", "max"):
        model_id = tiers[tier]
        if model_id in seen:
            continue
        seen.add(model_id)
        entries.append(
            {
                "id": model_id,
                "label": model_id.upper(),
                "tier": tier_labels[tier],
                "description": "DeepSeek Flash 1214 model via OpenCode / OpenAI-compatible endpoint.",
                "provider": "deepseek",
            }
        )
    return entries


class ExtractedEntity(BaseModel):
    category: Literal["amount", "deadline", "person", "location", "code_otp", "contact", "app_service", "other"] = Field(
        default="other",
        description="Entity type detected in the speech.",
    )
    value: str = Field(description="Exact extracted value (e.g., 'Rs. 5,000', '5:00 PM', 'Ali', 'OTP 4921').")


class ActionItem(BaseModel):
    title: str = Field(description="Crisp actionable task in Roman Urdu / English.")
    priority: Literal["low", "medium", "high", "critical"] = Field(default="medium")
    due_hint: str = Field(default="", description="Optional deadline or timing cue (e.g. 'aaj shaam 6 baje', 'immediately').")


class SpeakerProfile(BaseModel):
    tone: str = Field(default="neutral", description="Detected vocal tone (e.g., 'friendly', 'urgent', 'stressed', 'formal', 'excited').")
    pace: Literal["slow", "normal", "fast"] = Field(default="normal")
    intent: Literal["conversation", "command", "notification", "emergency", "financial", "media"] = Field(default="conversation")


class NeuralDecodeSchema(BaseModel):
    roman_urdu_transcript: str = Field(
        description="Word-for-word transcription in clean Roman Urdu (Latin alphabet ONLY). Preserve English technical, financial, and everyday terms naturally."
    )
    english_translation: str = Field(
        default="",
        description="Concise natural English translation of the spoken audio.",
    )
    aasan_khulasa: list[str] = Field(
        default_factory=list,
        description="3 to 4 crisp bullet points in Roman Urdu highlighting key actions, amounts, deadlines, or decisions.",
    )
    emotion_state: Literal["happy", "alert", "neutral", "urgent", "calm", "excited"] = Field(
        default="happy",
        description="Use 'urgent' for emergencies/alarms/critical deadlines, 'alert' for warnings/errors/problems, 'excited' for high positive energy, 'calm' for relaxed speech, otherwise 'happy' or 'neutral'.",
    )
    urgency_score: int = Field(
        default=20,
        ge=0,
        le=100,
        description="Urgency index from 0 (casual) to 100 (immediate safety/financial emergency, alarm, or siren).",
    )
    sound_events: list[str] = Field(
        default_factory=lambda: ["speech"],
        description="Non-speech & acoustic cues detected (e.g., 'speech', 'doorbell', 'siren', 'alarm', 'knocking', 'laughter', 'applause', 'crying', 'traffic', 'notification_chime', 'background_music').",
    )
    speaker_profile: SpeakerProfile = Field(default_factory=SpeakerProfile)
    entities: list[ExtractedEntity] = Field(
        default_factory=list,
        description="Key structured entities mentioned: amounts, deadlines, names, OTPs, locations, phone numbers.",
    )
    action_items: list[ActionItem] = Field(
        default_factory=list,
        description="Concrete follow-up tasks or reminders implied by the message (0 to 3 items).",
    )
    suggested_replies: list[str] = Field(
        default_factory=list,
        description="3 short, natural Roman Urdu replies the hearing-impaired user can tap to speak back aloud.",
    )
    device_command: Literal[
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
    ] = Field(
        default="none",
        description="Emit an OS command ONLY if the speaker is directly commanding N.O.V.A. (e.g., 'volume barha do', 'awaaz kam karo', 'mute kar do', 'home screen pe jao', 'screen lock karo', 'note save karo'). Otherwise 'none'.",
    )
    confidence: float = Field(
        default=0.92,
        ge=0.0,
        le=1.0,
        description="Acoustic intelligibility and decode confidence from 0.0 to 1.0.",
    )


class VisionDecodeSchema(BaseModel):
    roman_urdu_summary: str = Field(
        description="Clear, practical scene or document explanation in Roman Urdu (Latin alphabet ONLY)."
    )
    english_summary: str = Field(
        default="",
        description="Concise English description of the visual scene or document.",
    )
    extracted_text: str = Field(
        default="",
        description="Any visible text, signs, labels, amounts, or messages read via OCR (empty if none).",
    )
    aasan_khulasa: list[str] = Field(
        default_factory=list,
        description="2 to 4 crisp bullet points in Roman Urdu summarizing what matters most in the image.",
    )
    detected_objects: list[str] = Field(
        default_factory=list,
        description="Key objects, people, signs, or UI elements identified.",
    )
    hazards: list[str] = Field(
        default_factory=list,
        description="Any visual warnings, hazards, caution signs, errors, or urgent indicators detected.",
    )
    emotion_state: Literal["happy", "alert", "neutral", "urgent", "calm", "excited"] = Field(default="neutral")
    urgency_score: int = Field(default=15, ge=0, le=100)
    action_items: list[ActionItem] = Field(default_factory=list)
    suggested_replies: list[str] = Field(
        default_factory=list,
        description="2 to 3 helpful Roman Urdu phrases the user might want to say or respond with based on this visual.",
    )


def encapsulate_audio(
    raw_bytes: bytes,
    mime_type: Optional[str] = None,
    sample_rate: int = 16000,
    channels: int = 1,
) -> tuple[bytes, str]:
    """Detects audio container headers or wraps raw 16-bit PCM frames into an in-memory WAV."""
    if len(raw_bytes) >= 12:
        if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
            return raw_bytes, "audio/wav"
        if raw_bytes[4:8] == b"ftyp":
            return raw_bytes, "audio/mp4"
        if raw_bytes[:4] == b"OggS":
            return raw_bytes, "audio/ogg"
        if raw_bytes[:3] == b"ID3" or raw_bytes[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
            return raw_bytes, "audio/mpeg"
        if raw_bytes[:4] == b"\x1a\x45\xdf\xa3":
            return raw_bytes, "audio/webm"
        if raw_bytes[:4] == b"fLaC":
            return raw_bytes, "audio/flac"

    if mime_type and mime_type != "audio/pcm":
        clean_mime = mime_type.split(";")[0].strip().lower()
        return raw_bytes, clean_mime

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(raw_bytes)
    return buf.getvalue(), "audio/wav"


def detect_image_mime(raw_bytes: bytes, mime_type: Optional[str] = None) -> str:
    if len(raw_bytes) >= 8:
        if raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if raw_bytes[:2] == b"\xff\xd8":
            return "image/jpeg"
        if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
            return "image/webp"
        if raw_bytes[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif"
    if mime_type:
        return mime_type.split(";")[0].strip().lower()
    return "image/jpeg"


# Backward-compatible alias (previously a private helper in this module).
_strip_json_fences = strip_json_fences


class NeuralAudioBrain:
    """Facade over the configured provider router (DeepSeek preferred when configured)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        router: Optional[ProviderRouter] = None,
        tts_model: Optional[str] = None,
        live_model: Optional[str] = None,
    ):
        self.router = router or ProviderRouter.from_env()

        # Backward compatibility: legacy callers pass GEMINI API key explicitly.
        if api_key is not None:
            gemini = self.router.providers.get("gemini")
            if gemini is not None and hasattr(gemini, "api_key"):
                gemini.api_key = api_key
                gemini._client = None
                gemini._beta_client = None

        gemini_provider = self.router.providers.get("gemini")
        self.tts_model = (
            tts_model
            or getattr(gemini_provider, "tts_model", None)
            or os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
        )
        self.live_transcribe_model = (
            live_model
            or getattr(gemini_provider, "live_model", None)
            or os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.5-transcribe-live")
        )
        self.model = model or self.router.default_model()

        self.system_prompt = (
            "You are N.O.V.A. (Neural Omni-Sensory Virtual Architecture) v5.0, an ultra-responsive sci-fi accessibility Agent OS "
            "engineered for a user with hearing impairment. "
            "Decode spoken Urdu, Punjabi-accented Urdu, and English-mixed speech into accurate, natural Roman Urdu "
            "(Latin script ONLY — NEVER output Devanagari/Hindi or Urdu Arabic script). "
            "Keep English technical, banking, app, and daily words intact as spoken. "
            "Also detect environmental & non-speech sounds (sirens, alarms, doorbells, knocking, laughter, crying, traffic, chimes), "
            "calibrate urgency (0-100), extract structured entities & concrete action items, provide 3 crisp Roman Urdu quick-reply options "
            "so the user can reply immediately, and emit direct OS device commands ONLY when the speaker directly commands N.O.V.A."
        )

        self.vision_system_prompt = (
            "You are N.O.V.A. Optical Vision Cortex, an accessibility visual intelligence module. "
            "Analyze the image or live camera frame for a hearing-impaired user. "
            "Write summaries and bullets in clean Roman Urdu (Latin alphabet ONLY — never Urdu Arabic or Devanagari script), "
            "preserve English labels/numbers/brand names intact, perform accurate OCR on visible text, flag visual hazards or warnings, "
            "and offer helpful quick-reply phrases if the user is interacting with someone or reading a notification/document."
        )

        self.chat_system_prompt = (
            "You are N.O.V.A. v5.0, a sleek, calm, hyper-capable sci-fi personal Agent OS. "
            "Communicate clearly in natural Roman Urdu blended smoothly with English technical terms (Latin script ONLY — never Arabic/Urdu or Devanagari script), "
            "unless the user explicitly asks for pure English. "
            "Be concise, grounded in the provided episodic memory and active missions, and proactively suggest concrete next actions."
        )

    # -- configuration / introspection ---------------------------------------

    @property
    def active_provider(self) -> Optional[str]:
        route = self.router.route_for_model(self.model)
        return route.provider if route is not None else self.router.default_provider_name()

    def available_models(self) -> list[dict[str, str]]:
        """Model catalog for the UI: DeepSeek first when it is the active default."""
        deepseek_entries = deepseek_model_catalog(
            force=(self.router.default_provider_name() == "deepseek")
        )
        gemini_entries = [dict(entry, provider="gemini") for entry in AVAILABLE_MODELS]
        return deepseek_entries + gemini_entries if deepseek_entries else gemini_entries

    def provider_status(self) -> dict[str, Any]:
        return self.router.status(active_model=self.model)

    def set_model(self, model_id: str) -> str:
        resolved = self.router.resolve_model(requested=model_id, default_model=self.model)
        self.model = resolved
        return self.model

    async def aclose(self) -> None:
        await self.router.aclose()

    # -- inference ------------------------------------------------------------

    async def infer_audio(
        self,
        audio_bytes: bytes,
        mime_type: Optional[str] = None,
        memory_context: str = "",
        sample_rate: int = 16000,
        channels: int = 1,
        model_override: Optional[str] = None,
    ) -> tuple[NeuralDecodeSchema, str]:
        payload, resolved_mime = encapsulate_audio(audio_bytes, mime_type, sample_rate, channels)
        active_model = model_override or self.model

        prompt = (
            "Decode this audio stream completely into Roman Urdu (Latin script only), English translation, "
            "Aasan Khulasa bullets, environmental sound events, urgency score, entities, action items, "
            "3 natural Roman Urdu quick-replies, speaker profile, and device command."
        )
        if memory_context:
            prompt += f"\n\nEpisodic Memory Context (use only to clarify ongoing references):\n{memory_context}"

        raw_text, model_used = await self.router.generate(
            system=self.system_prompt,
            prompt=prompt,
            temperature=0.1,
            response_schema=NeuralDecodeSchema,
            audio=(payload, resolved_mime),
            model_override=active_model,
            capability="audio",
        )
        try:
            decoded = NeuralDecodeSchema.model_validate_json(strip_json_fences(raw_text))
        except Exception as exc:
            raise ProviderResponseError(f"Invalid audio decode payload from {model_used}: {exc}") from exc
        return decoded, model_used

    async def infer_vision(
        self,
        image_bytes: bytes,
        mime_type: Optional[str] = None,
        prompt_hint: str = "",
        memory_context: str = "",
        model_override: Optional[str] = None,
    ) -> tuple[VisionDecodeSchema, str]:
        resolved_mime = detect_image_mime(image_bytes, mime_type)
        active_model = model_override or self.model
        prompt = (
            prompt_hint.strip()
            or "Scan this visual frame. Explain what is happening in Roman Urdu, read any visible text, detect hazards, and list key points."
        )
        if memory_context:
            prompt += f"\n\nRecent Episodic Context:\n{memory_context}"

        raw_text, model_used = await self.router.generate(
            system=self.vision_system_prompt,
            prompt=prompt,
            temperature=0.15,
            response_schema=VisionDecodeSchema,
            image=(image_bytes, resolved_mime),
            model_override=active_model,
            capability="vision",
        )
        try:
            decoded = VisionDecodeSchema.model_validate_json(strip_json_fences(raw_text))
        except Exception as exc:
            raise ProviderResponseError(f"Invalid vision payload from {model_used}: {exc}") from exc
        return decoded, model_used

    async def stream_plain_decode(
        self,
        audio_bytes: bytes,
        mime_type: Optional[str] = None,
        sample_rate: int = 16000,
        channels: int = 1,
        model_override: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        payload, resolved_mime = encapsulate_audio(audio_bytes, mime_type, sample_rate, channels)
        active_model = model_override or self.model
        async for chunk in self.router.stream(
            system=self.system_prompt,
            prompt="Transcribe in Roman Urdu (Latin script only) with crisp bullet summary.",
            temperature=0.1,
            model_override=active_model,
            capability="audio",
            audio=(payload, resolved_mime),
        ):
            yield chunk

    async def stream_agent_chat(
        self,
        message: str,
        memory_context: str = "",
        missions_context: str = "",
        history: Optional[list[dict[str, str]]] = None,
        model_override: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        active_model = model_override or self.model
        context_blocks: list[str] = []
        if memory_context:
            context_blocks.append(f"[RECALLED EPISODIC MEMORIES]\n{memory_context}")
        if missions_context:
            context_blocks.append(f"[ACTIVE MISSIONS]\n{missions_context}")
        if history:
            recent_turns = "\n".join(
                f"{turn.get('role', 'user').upper()}: {turn.get('text', '')}" for turn in history[-6:]
            )
            context_blocks.append(f"[RECENT CONVERSATION]\n{recent_turns}")

        full_prompt = "\n\n".join(context_blocks + [f"USER COMMAND / QUERY:\n{message}"])

        async for token in self.router.stream(
            system=self.chat_system_prompt,
            prompt=full_prompt,
            temperature=0.35,
            model_override=active_model,
            capability="chat",
        ):
            yield token

    async def synthesize_speech(
        self,
        text: str,
        voice: str = "Kore",
        style: str = "clear, natural, and warm",
    ) -> tuple[bytes, str, str]:
        """Generates expressive speech via the configured TTS-capable provider (Gemini)."""
        return await self.router.synthesize_speech(text=text, voice=voice, style=style)

    @asynccontextmanager
    async def live_session(self, model: Optional[str] = None):
        """Opens a live transcription session on the configured live-capable provider."""
        async with self.router.live_session(model=model) as session:
            yield session


__all__ = [
    "AVAILABLE_MODELS",
    "AVAILABLE_VOICES",
    "ALLOWED_VOICE_IDS",
    "ActionItem",
    "ExtractedEntity",
    "NeuralAudioBrain",
    "NeuralDecodeSchema",
    "ProviderResponseError",
    "ProviderUnavailableError",
    "SpeakerProfile",
    "VisionDecodeSchema",
    "DEEPSEEK_DEFAULT_MODEL",
    "GEMINI_DEFAULT_MODEL",
    "deepseek_model_catalog",
    "detect_image_mime",
    "encapsulate_audio",
]
