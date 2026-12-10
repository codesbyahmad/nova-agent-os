import io
import os
import wave
from typing import AsyncGenerator, Literal, Optional
from pydantic import BaseModel, Field
from google import genai
from google.genai import types


class NeuralDecodeSchema(BaseModel):
    roman_urdu_transcript: str = Field(
        description="Word-for-word transcription in clean Roman Urdu (Latin alphabet ONLY). Preserve English technical, financial, and everyday terms naturally."
    )
    aasan_khulasa: list[str] = Field(
        description="3 to 4 crisp bullet points in Roman Urdu highlighting key actions, amounts, deadlines, or decisions."
    )
    emotion_state: Literal["happy", "alert", "neutral"] = Field(
        default="happy",
        description="Use 'alert' if the message warns of an error, urgency, deadline, or problem; otherwise 'happy'.",
    )
    device_command: Literal["none", "volume_up", "volume_down", "go_home"] = Field(
        default="none",
        description="Emit an OS command ONLY if the speaker is directly commanding their own assistant (e.g., 'volume barha do', 'awaaz kam karo', 'home screen pe jao'). Otherwise 'none'.",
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

    if mime_type and mime_type != "audio/pcm":
        return raw_bytes, mime_type

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(raw_bytes)
    return buf.getvalue(), "audio/wav"


class NeuralAudioBrain:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        key = api_key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise ValueError("GEMINI_API_KEY is missing in hub/.env")
        configured_model = os.environ.get("GEMINI_MODEL", "").strip()
        self.model = (model or configured_model or "gemini-3.5-flash-lite").strip()
        self.client = genai.Client(api_key=key)

        self.system_prompt = (
            "You are N.O.V.A., the central neural processing unit of an accessibility Agent OS built for a user with hearing impairment. "
            "Decode spoken Urdu, Punjabi-accented Urdu, and English-mixed speech into accurate, natural Roman Urdu (Latin script ONLY—never output Devanagari/Hindi or Urdu Arabic script). "
            "Keep English technical, banking, app, and daily words intact as spoken. "
            "Detect direct user device commands ('volume_up', 'volume_down', 'go_home') vs incoming messages/media ('none')."
        )

    async def infer_audio(
        self,
        audio_bytes: bytes,
        mime_type: Optional[str] = None,
        memory_context: str = "",
        sample_rate: int = 16000,
        channels: int = 1,
    ) -> NeuralDecodeSchema:
        payload, resolved_mime = encapsulate_audio(audio_bytes, mime_type, sample_rate, channels)
        audio_part = types.Part.from_bytes(data=payload, mime_type=resolved_mime)

        prompt = "Decode this audio into Roman Urdu and extract action bullets."
        if memory_context:
            prompt += f"\n\nEpisodic Memory Context (use only to clarify ongoing references):\n{memory_context}"

        try:
            response = await self.client.aio.models.generate_content(
                model=self.model,
                contents=[audio_part, prompt],
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=NeuralDecodeSchema,
                ),
            )
        except Exception as exc:
            raise RuntimeError("Neural inference service failed") from exc

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, NeuralDecodeSchema):
            return parsed
        response_text = getattr(response, "text", None)
        if not isinstance(response_text, str) or not response_text.strip():
            raise RuntimeError("Neural inference returned no data")
        try:
            return NeuralDecodeSchema.model_validate_json(response_text)
        except Exception as exc:
            raise RuntimeError("Neural inference returned invalid data") from exc

    async def stream_plain_decode(
        self,
        audio_bytes: bytes,
        mime_type: Optional[str] = None,
        sample_rate: int = 16000,
        channels: int = 1,
    ) -> AsyncGenerator[str, None]:
        payload, resolved_mime = encapsulate_audio(audio_bytes, mime_type, sample_rate, channels)
        audio_part = types.Part.from_bytes(data=payload, mime_type=resolved_mime)

        stream = await self.client.aio.models.generate_content_stream(
            model=self.model,
            contents=[audio_part, "Transcribe in Roman Urdu (Latin script only) with bullet summary."],
            config=types.GenerateContentConfig(
                system_instruction=self.system_prompt,
                temperature=0.1,
            ),
        )
        async for chunk in stream:
            if chunk.text:
                yield chunk.text

    async def assist_text(self, instruction: str, context: str = "") -> str:
        prompt = instruction
        if context:
            prompt += f"\n\nRecalled personal context:\n{context}"
        response = await self.client.aio.models.generate_content(
            model=self.model,
            contents=[prompt],
            config=types.GenerateContentConfig(
                system_instruction=(
                    "You are N.O.V.A. engineering, study, and UOL SLATE copilot. "
                    "Give concise, practical, privacy-safe help. Never request or repeat credentials."
                ),
                temperature=0.2,
            ),
        )
        text = getattr(response, "text", None)
        if isinstance(text, str) and text.strip():
            return text
        return ""