import base64
import io
import json
import os
import re
import wave
from typing import Any, AsyncGenerator, Literal, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field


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


def _strip_json_fences(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_interaction_text(interaction: Any) -> str:
    text = getattr(interaction, "output_text", None)
    if text:
        return text
    outputs = getattr(interaction, "outputs", None) or []
    parts: list[str] = []
    for item in outputs:
        t = getattr(item, "text", None)
        if t:
            parts.append(t)
    if parts:
        return "\n".join(parts)
    steps = getattr(interaction, "steps", None) or []
    for step in steps:
        if getattr(step, "type", "") == "model_output":
            for c in getattr(step, "content", None) or []:
                t = getattr(c, "text", None)
                if t:
                    parts.append(t)
    return "\n".join(parts)


def _extract_interaction_audio(interaction: Any) -> tuple[bytes, str]:
    out_audio = getattr(interaction, "output_audio", None)
    if out_audio and getattr(out_audio, "data", None):
        raw = out_audio.data
        data = base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)
        mime = getattr(out_audio, "mime_type", None) or "audio/wav"
        return data, mime

    steps = getattr(interaction, "steps", None) or []
    for step in steps:
        if getattr(step, "type", "") == "model_output":
            for c in getattr(step, "content", None) or []:
                if getattr(c, "type", "") == "audio" and getattr(c, "data", None):
                    raw = c.data
                    data = base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)
                    mime = getattr(c, "mime_type", None) or "audio/wav"
                    return data, mime

    outputs = getattr(interaction, "outputs", None) or []
    for item in outputs:
        if getattr(item, "type", "") == "audio" and getattr(item, "data", None):
            raw = item.data
            data = base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)
            mime = getattr(item, "mime_type", None) or "audio/wav"
            return data, mime

    raise RuntimeError("No audio payload returned by TTS model")


class NeuralAudioBrain:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        key = api_key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise ValueError("GEMINI_API_KEY is missing in hub/.env")
        self.api_key = key
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        self.tts_model = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
        self.live_transcribe_model = os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.5-transcribe-live")

        self.client = genai.Client(api_key=key)
        self.beta_client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})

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

    def set_model(self, model_id: str) -> str:
        valid_ids = {m["id"] for m in AVAILABLE_MODELS}
        if model_id not in valid_ids:
            raise ValueError(f"Unsupported model '{model_id}'. Allowed: {sorted(valid_ids)}")
        self.model = model_id
        return self.model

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

        # Primary: modern Interactions API; graceful fallback to generate_content for SDK compatibility
        b64_audio = base64.b64encode(payload).decode("ascii")
        schema_json = NeuralDecodeSchema.model_json_schema()

        try:
            interaction = await self.client.aio.interactions.create(
                model=active_model,
                system_instruction=self.system_prompt,
                input=[
                    {"type": "audio", "data": b64_audio, "mime_type": resolved_mime},
                    {"type": "text", "text": prompt},
                ],
                generation_config={"temperature": 0.1},
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema_json,
                },
            )
            raw_json = _strip_json_fences(_extract_interaction_text(interaction))
            return NeuralDecodeSchema.model_validate_json(raw_json), active_model
        except Exception:
            audio_part = types.Part.from_bytes(data=payload, mime_type=resolved_mime)
            response = await self.client.aio.models.generate_content(
                model=active_model,
                contents=[audio_part, prompt],
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=NeuralDecodeSchema,
                ),
            )
            if response.parsed is not None:
                return response.parsed, active_model
            return NeuralDecodeSchema.model_validate_json(_strip_json_fences(response.text)), active_model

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

        b64_img = base64.b64encode(image_bytes).decode("ascii")
        schema_json = VisionDecodeSchema.model_json_schema()

        try:
            interaction = await self.client.aio.interactions.create(
                model=active_model,
                system_instruction=self.vision_system_prompt,
                input=[
                    {"type": "image", "data": b64_img, "mime_type": resolved_mime},
                    {"type": "text", "text": prompt},
                ],
                generation_config={"temperature": 0.15},
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema_json,
                },
            )
            raw_json = _strip_json_fences(_extract_interaction_text(interaction))
            return VisionDecodeSchema.model_validate_json(raw_json), active_model
        except Exception:
            img_part = types.Part.from_bytes(data=image_bytes, mime_type=resolved_mime)
            response = await self.client.aio.models.generate_content(
                model=active_model,
                contents=[img_part, prompt],
                config=types.GenerateContentConfig(
                    system_instruction=self.vision_system_prompt,
                    temperature=0.15,
                    response_mime_type="application/json",
                    response_schema=VisionDecodeSchema,
                ),
            )
            if response.parsed is not None:
                return response.parsed, active_model
            return VisionDecodeSchema.model_validate_json(_strip_json_fences(response.text)), active_model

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
        audio_part = types.Part.from_bytes(data=payload, mime_type=resolved_mime)

        stream = await self.client.aio.models.generate_content_stream(
            model=active_model,
            contents=[audio_part, "Transcribe in Roman Urdu (Latin script only) with crisp bullet summary."],
            config=types.GenerateContentConfig(
                system_instruction=self.system_prompt,
                temperature=0.1,
            ),
        )
        async for chunk in stream:
            if chunk.text:
                yield chunk.text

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

        try:
            stream = await self.client.aio.interactions.create(
                model=active_model,
                system_instruction=self.chat_system_prompt,
                input=full_prompt,
                generation_config={"temperature": 0.35},
                stream=True,
            )
            yielded = False
            async for event in stream:
                if getattr(event, "event_type", "") == "step.delta":
                    delta = getattr(event, "delta", None)
                    if delta and getattr(delta, "type", "") == "text" and getattr(delta, "text", None):
                        yielded = True
                        yield delta.text
            if yielded:
                return
        except Exception:
            pass

        stream = await self.client.aio.models.generate_content_stream(
            model=active_model,
            contents=full_prompt,
            config=types.GenerateContentConfig(
                system_instruction=self.chat_system_prompt,
                temperature=0.35,
            ),
        )
        async for chunk in stream:
            if chunk.text:
                yield chunk.text

    async def synthesize_speech(
        self,
        text: str,
        voice: str = "Kore",
        style: str = "clear, natural, and warm",
    ) -> tuple[bytes, str, str]:
        """Generates expressive speech via Gemini 3.8 TTS (v1beta Interactions API)."""
        clean_text = text.strip()
        if not clean_text:
            raise ValueError("Cannot synthesize empty text")

        tts_models_to_try = [self.tts_model, "gemini-3.8-flash-tts"]
        last_err: Optional[Exception] = None

        for tts_model in dict.fromkeys(tts_models_to_try):
            try:
                interaction = await self.beta_client.aio.interactions.create(
                    model=tts_model,
                    input=[
                        {
                            "type": "user_input",
                            "content": [
                                {
                                    "type": "text",
                                    "text": clean_text,
                                    "annotations": [
                                        {
                                            "type": "speech_metadata",
                                            "style": style,
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                    response_format={"type": "audio"},
                    generation_config={
                        "speech_config": [{"voice": voice}],
                    },
                )
                audio_bytes, mime = _extract_interaction_audio(interaction)
                return audio_bytes, mime, tts_model
            except Exception as exc:
                last_err = exc
                continue

        raise RuntimeError(f"Gemini TTS synthesis failed: {last_err}")
