"""Abstract model-provider interface for N.O.V.A. Agent OS.

Every model backend (Gemini, DeepSeek via OpenCode/OpenAI-compatible proxy,
future local runtimes) implements :class:`ModelProvider`.  The brain layer
talks ONLY to this interface so no vendor SDK leaks into business logic.

Capability flags let the router pick a capable provider per modality and
gracefully fall back when the preferred provider cannot handle a request
(for example DeepSeek chat completions cannot decode raw audio, so audio
requests fall back to Gemini when it is configured).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Optional, Type

from pydantic import BaseModel


# ─── Errors ───────────────────────────────────────────────────────────────────


class ProviderError(RuntimeError):
    """Base class for all provider failures (safe to catch for fallback)."""


class ProviderUnavailableError(ProviderError):
    """Provider is not configured, unreachable, or timed out."""


class ProviderCapabilityError(ProviderError):
    """Provider does not support the requested modality (audio/vision/tts/live)."""


class ProviderResponseError(ProviderError):
    """Provider responded with an HTTP error or an unusable payload."""


# ─── Routing value objects ────────────────────────────────────────────────────


@dataclass(frozen=True)
class ModelRoute:
    """A concrete (provider, model) pair, optionally tagged with a tier."""

    provider: str
    model: str
    tier: str = "custom"

    def to_dict(self) -> dict[str, str]:
        return {"provider": self.provider, "model": self.model, "tier": self.tier}


# ─── Shared text helpers ──────────────────────────────────────────────────────


_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def strip_json_fences(raw_text: str) -> str:
    """Remove markdown code fences that chat models sometimes wrap JSON in."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def json_schema_instruction(response_schema: Type[BaseModel]) -> str:
    """Prompt suffix used for providers without native structured-output support."""
    import json

    schema = response_schema.model_json_schema()
    return (
        "\n\nRespond with ONE valid JSON object only (no markdown fences, no commentary) "
        "that conforms to this JSON schema:\n" + json.dumps(schema, ensure_ascii=False)
    )


# ─── Provider interface ───────────────────────────────────────────────────────


class ModelProvider(ABC):
    """Common interface implemented by every model backend."""

    name: str = "base"
    supports_audio: bool = False
    supports_vision: bool = False
    supports_tts: bool = False
    supports_live: bool = False
    supports_native_json_schema: bool = False

    def __init__(self, default_model: str, *, timeout: float = 60.0):
        self.default_model = default_model
        self.timeout = float(timeout)

    # -- lifecycle / introspection -------------------------------------------

    @abstractmethod
    def is_configured(self) -> bool:
        """True when credentials/endpoint are present enough to attempt a call."""

    def capabilities(self) -> dict[str, bool]:
        return {
            "chat": True,
            "audio": bool(self.supports_audio),
            "vision": bool(self.supports_vision),
            "tts": bool(self.supports_tts),
            "live": bool(self.supports_live),
        }

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "configured": self.is_configured(),
            "default_model": self.default_model,
            "capabilities": self.capabilities(),
        }

    async def aclose(self) -> None:
        """Release network resources (optional)."""
        return None

    # -- core generation ------------------------------------------------------

    @abstractmethod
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
        """Return the raw text response (JSON string when ``response_schema`` is set)."""

    @abstractmethod
    def stream(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        temperature: float = 0.3,
        audio: Optional[tuple[bytes, str]] = None,
    ) -> AsyncIterator[str]:
        """Return an async iterator yielding text deltas (audio optional)."""

    # -- optional modalities --------------------------------------------------

    async def synthesize_speech(
        self,
        *,
        text: str,
        voice: str = "Kore",
        style: str = "clear, natural, and warm",
        model: Optional[str] = None,
    ) -> tuple[bytes, str, str]:
        """Return ``(audio_bytes, mime_type, model_used)`` or raise."""
        raise ProviderCapabilityError(f"Provider '{self.name}' does not support speech synthesis")

    @asynccontextmanager
    async def live_session(self, *, model: Optional[str] = None):
        """Yield a live-transcription session (see GeminiProvider for the shape)."""
        raise ProviderCapabilityError(f"Provider '{self.name}' does not support live transcription")
        yield  # pragma: no cover  (makes this an async generator for @asynccontextmanager)
