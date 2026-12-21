"""Gemini provider wrapping the existing google-genai SDK logic.

This is the ONLY module in the codebase that imports ``google.genai``.
It supports audio decoding, vision, JSON-schema structured output, TTS and
the v1beta Live transcription bridge.
"""

from __future__ import annotations

import base64
import json
import os
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional, Type

from google import genai
from google.genai import types
from pydantic import BaseModel

from .base import (
    ModelProvider,
    ProviderCapabilityError,
    ProviderResponseError,
    ProviderUnavailableError,
)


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

    raise ProviderResponseError("No audio payload returned by TTS model")


class _GeminiLiveSession:
    """Thin adapter over a Gemini Live session so callers stay SDK-agnostic."""

    def __init__(self, model: str, session: Any):
        self.model = model
        self._session = session

    async def send_audio(self, data: bytes) -> None:
        await self._session.send_realtime_input(
            audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000")
        )

    async def end_turn(self) -> None:
        await self._session.send_realtime_input(audio_stream_end=True)

    async def events(self) -> AsyncIterator[dict[str, str]]:
        while True:
            async for response in self._session.receive():
                sc = getattr(response, "server_content", None)
                if not sc:
                    continue
                interim = getattr(sc, "interim_input_transcription", None)
                if interim and getattr(interim, "text", None):
                    yield {"type": "interim", "text": interim.text}
                final_t = getattr(sc, "input_transcription", None)
                if final_t and getattr(final_t, "text", None):
                    yield {"type": "final", "text": final_t.text}
                if getattr(sc, "model_turn", None):
                    for part in sc.model_turn.parts:
                        if getattr(part, "text", None):
                            yield {"type": "model_text", "text": part.text}


class GeminiProvider(ModelProvider):
    """Google Gemini backend (audio, vision, structured JSON, TTS, live)."""

    name = "gemini"
    supports_audio = True
    supports_tts = True
    supports_live = True
    supports_native_json_schema = True

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        tts_model: Optional[str] = None,
        live_model: Optional[str] = None,
        timeout: float = 60.0,
    ):
        self.api_key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
        resolved_model = model or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        super().__init__(resolved_model, timeout=timeout)
        self.tts_model = tts_model or os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
        self.live_model = live_model or os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.5-transcribe-live")
        self._client: Any = None
        self._beta_client: Any = None

    # -- configuration / clients ---------------------------------------------

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def describe(self) -> dict[str, Any]:
        info = super().describe()
        info.update({"tts_model": self.tts_model, "live_model": self.live_model})
        return info

    def _ensure_configured(self) -> None:
        if not self.api_key:
            raise ProviderUnavailableError("GEMINI_API_KEY is not configured")

    @property
    def client(self) -> Any:
        self._ensure_configured()
        if self._client is None:
            self._client = genai.Client(api_key=self.api_key)
        return self._client

    @property
    def beta_client(self) -> Any:
        self._ensure_configured()
        if self._beta_client is None:
            self._beta_client = genai.Client(api_key=self.api_key, http_options={"api_version": "v1beta"})
        return self._beta_client

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def _parsed_to_text(parsed: Any) -> Optional[str]:
        if parsed is None:
            return None
        if hasattr(parsed, "model_dump_json"):
            return parsed.model_dump_json()
        return json.dumps(parsed, ensure_ascii=False)

    async def _generate_with_interactions(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        temperature: float,
        response_schema: Optional[Type[BaseModel]],
        audio: Optional[tuple[bytes, str]],
        image: Optional[tuple[bytes, str]],
    ) -> str:
        inputs: list[dict[str, Any]] = []
        if audio is not None:
            raw, mime = audio
            inputs.append(
                {"type": "audio", "data": base64.b64encode(raw).decode("ascii"), "mime_type": mime}
            )
        if image is not None:
            raw, mime = image
            inputs.append(
                {"type": "image", "data": base64.b64encode(raw).decode("ascii"), "mime_type": mime}
            )
        inputs.append({"type": "text", "text": prompt})

        kwargs: dict[str, Any] = {
            "model": model,
            "system_instruction": system,
            "input": inputs,
            "generation_config": {"temperature": temperature},
        }
        if response_schema is not None:
            kwargs["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": response_schema.model_json_schema(),
            }
        interaction = await self.client.aio.interactions.create(**kwargs)
        text = _extract_interaction_text(interaction)
        if not text:
            raise ProviderResponseError("Gemini Interactions API returned empty text")
        return text

    async def _generate_with_models(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        temperature: float,
        response_schema: Optional[Type[BaseModel]],
        audio: Optional[tuple[bytes, str]],
        image: Optional[tuple[bytes, str]],
    ) -> str:
        contents: list[Any] = []
        if audio is not None:
            raw, mime = audio
            contents.append(types.Part.from_bytes(data=raw, mime_type=mime))
        if image is not None:
            raw, mime = image
            contents.append(types.Part.from_bytes(data=raw, mime_type=mime))
        contents.append(prompt)

        config_kwargs: dict[str, Any] = {
            "system_instruction": system,
            "temperature": temperature,
        }
        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = response_schema
        response = await self.client.aio.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )
        parsed_text = self._parsed_to_text(getattr(response, "parsed", None))
        if parsed_text is not None:
            return parsed_text
        text = getattr(response, "text", None)
        if not text:
            raise ProviderResponseError("Gemini generate_content returned empty text")
        return text

    # -- ModelProvider: generate ----------------------------------------------

    async def generate(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        temperature: float = 0.3,
        response_schema: Optional[Type[BaseModel]] = None,
        audio: Optional[tuple[bytes, str]] = None,
        image: Optional[tuple[bytes, str]] = None,
    ) -> str:
        self._ensure_configured()
        active_model = model or self.default_model

        # Text-only, unstructured: go straight to the stable models API.
        if audio is None and image is None and response_schema is None:
            return await self._generate_with_models(
                model=active_model,
                system=system,
                prompt=prompt,
                temperature=temperature,
                response_schema=None,
                audio=None,
                image=None,
            )

        # Multimodal / structured: prefer the Interactions API, fall back to models API.
        try:
            return await self._generate_with_interactions(
                model=active_model,
                system=system,
                prompt=prompt,
                temperature=temperature,
                response_schema=response_schema,
                audio=audio,
                image=image,
            )
        except ProviderUnavailableError:
            raise
        except Exception:
            return await self._generate_with_models(
                model=active_model,
                system=system,
                prompt=prompt,
                temperature=temperature,
                response_schema=response_schema,
                audio=audio,
                image=image,
            )

    # -- ModelProvider: stream ------------------------------------------------

    async def stream(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        temperature: float = 0.3,
        audio: Optional[tuple[bytes, str]] = None,
    ) -> AsyncIterator[str]:
        self._ensure_configured()
        active_model = model or self.default_model

        # Audio streaming: the Interactions stream endpoint does not accept raw
        # audio parts reliably, so go straight to generate_content_stream.
        if audio is not None:
            raw, mime = audio
            stream = await self.client.aio.models.generate_content_stream(
                model=active_model,
                contents=[types.Part.from_bytes(data=raw, mime_type=mime), prompt],
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    temperature=temperature,
                ),
            )
            async for chunk in stream:
                text = getattr(chunk, "text", None)
                if text:
                    yield text
            return

        # Primary: Interactions streaming API; fallback: generate_content_stream.
        yielded = False
        try:
            stream = await self.client.aio.interactions.create(
                model=active_model,
                system_instruction=system,
                input=prompt,
                generation_config={"temperature": temperature},
                stream=True,
            )
            async for event in stream:
                if getattr(event, "event_type", "") == "step.delta":
                    delta = getattr(event, "delta", None)
                    if delta and getattr(delta, "type", "") == "text" and getattr(delta, "text", None):
                        yielded = True
                        yield delta.text
            if yielded:
                return
        except ProviderUnavailableError:
            raise
        except Exception:
            if yielded:
                return

        stream = await self.client.aio.models.generate_content_stream(
            model=active_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system,
                temperature=temperature,
            ),
        )
        async for chunk in stream:
            text = getattr(chunk, "text", None)
            if text:
                yield text

    # -- ModelProvider: TTS ---------------------------------------------------

    async def synthesize_speech(
        self,
        *,
        text: str,
        voice: str = "Kore",
        style: str = "clear, natural, and warm",
        model: Optional[str] = None,
    ) -> tuple[bytes, str, str]:
        self._ensure_configured()
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("Cannot synthesize empty text")

        tts_models_to_try = [model or self.tts_model, self.tts_model, "gemini-3.8-flash-tts"]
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
                    generation_config={"speech_config": [{"voice": voice}]},
                )
                audio_bytes, mime = _extract_interaction_audio(interaction)
                return audio_bytes, mime, tts_model
            except ProviderResponseError as exc:
                last_err = exc
                continue
            except Exception as exc:
                last_err = exc
                continue
        raise ProviderResponseError(f"Gemini TTS synthesis failed: {last_err}")

    # -- ModelProvider: live transcription ------------------------------------

    @asynccontextmanager
    async def live_session(self, *, model: Optional[str] = None):
        self._ensure_configured()
        live_model = model or self.live_model
        config = types.LiveConnectConfig(
            response_modalities=["TEXT"],
            input_audio_transcription=types.AudioTranscriptionConfig(),
        )
        async with self.beta_client.aio.live.connect(model=live_model, config=config) as session:
            yield _GeminiLiveSession(live_model, session)
