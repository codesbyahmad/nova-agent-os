"""DeepSeek provider using an OpenAI-compatible Chat Completions endpoint.

Works with:
  * DeepSeek's public API (``https://api.deepseek.com/v1``)
  * A local OpenCode / OpenCode-Zen compatible proxy
    (e.g. ``http://127.0.0.1:4096/v1`` or ``https://opencode.ai/zen/v1``)

Environment variables
---------------------
``DEEPSEEK_API_KEY``   Bearer token. Optional for localhost proxies.
``DEEPSEEK_BASE_URL``  Base URL of the OpenAI-compatible endpoint
                       (falls back to ``OPENCODE_BASE_URL``, then DeepSeek cloud).
``DEEPSEEK_MODEL``     Default model id (default: ``deepseek-v4.1-flash-free``,
                       the DeepSeek V4.1 Flash 1214 model exposed through OpenCode).
``DEEPSEEK_TIMEOUT``   Request timeout in seconds (default 60).
``DEEPSEEK_SUPPORTS_VISION``  ``1`` to send images as OpenAI ``image_url`` parts.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any, AsyncIterator, Optional, Type
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from .base import (
    ModelProvider,
    ProviderCapabilityError,
    ProviderResponseError,
    ProviderUnavailableError,
    json_schema_instruction,
)


DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-v4.1-flash-free"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _is_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in _LOCAL_HOSTS


class DeepSeekProvider(ModelProvider):
    """OpenAI-compatible ``/chat/completions`` client (text + optional JSON/vision)."""

    name = "deepseek"
    supports_audio = False
    supports_tts = False
    supports_live = False
    supports_native_json_schema = False

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        supports_vision: Optional[bool] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.api_key = (
            api_key
            if api_key is not None
            else os.environ.get("DEEPSEEK_API_KEY", "").strip()
        )
        raw_base = (
            base_url
            if base_url is not None
            else (
                os.environ.get("DEEPSEEK_BASE_URL")
                or os.environ.get("OPENCODE_BASE_URL")
                or ""
            ).strip()
        )
        raw_base = raw_base.strip().rstrip("/")
        if raw_base.endswith("/chat/completions"):
            self.endpoint = raw_base
            self.base_url = raw_base[: -len("/chat/completions")]
        else:
            self.base_url = raw_base or DEFAULT_DEEPSEEK_BASE_URL
            self.endpoint = f"{self.base_url}/chat/completions"

        resolved_model = (
            model
            if model is not None
            else (os.environ.get("DEEPSEEK_MODEL") or DEFAULT_DEEPSEEK_MODEL)
        ).strip()
        resolved_timeout = timeout
        if resolved_timeout is None:
            try:
                resolved_timeout = float(os.environ.get("DEEPSEEK_TIMEOUT", "60"))
            except ValueError:
                resolved_timeout = 60.0

        super().__init__(resolved_model or DEFAULT_DEEPSEEK_MODEL, timeout=resolved_timeout)
        self.supports_vision = (
            bool(supports_vision)
            if supports_vision is not None
            else _env_flag("DEEPSEEK_SUPPORTS_VISION", False)
        )
        self._transport = transport

    # -- configuration --------------------------------------------------------

    def is_configured(self) -> bool:
        # A local OpenCode proxy often needs no API key; remote endpoints do.
        return bool(self.api_key) or _is_local_url(self.base_url)

    def _headers(self) -> dict[str, str]:
        token = self.api_key or "opencode-local"
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }

    def _build_messages(
        self,
        *,
        system: str,
        prompt: str,
        response_schema: Optional[Type[BaseModel]],
        image: Optional[tuple[bytes, str]],
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})

        text = prompt
        if response_schema is not None:
            text = f"{prompt}{json_schema_instruction(response_schema)}"

        if image is not None:
            if not self.supports_vision:
                raise ProviderCapabilityError(
                    "DeepSeek provider is not configured for vision (set DEEPSEEK_SUPPORTS_VISION=1)"
                )
            raw, mime = image
            data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            content: Any = [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]
            messages.append({"role": "user", "content": content})
        else:
            messages.append({"role": "user", "content": text})
        return messages

    def _payload(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float,
        stream: bool,
        json_mode: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model or self.default_model,
            "messages": messages,
            "temperature": temperature,
            "stream": stream,
        }
        if json_mode:
            # DeepSeek's JSON mode requires the word "json" somewhere in the prompt
            # (the schema instruction injected by _build_messages guarantees it).
            payload["response_format"] = {"type": "json_object"}
        return payload

    @staticmethod
    def _extract_message_text(data: Any) -> str:
        try:
            choices = data["choices"]
            message = choices[0]["message"]
            content = message.get("content")
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderResponseError("DeepSeek response missing choices[0].message.content") from exc
        if isinstance(content, list):
            # Some OpenAI-compatible gateways return content parts.
            parts = [p.get("text", "") for p in content if isinstance(p, dict)]
            content = "".join(parts)
        if not isinstance(content, str) or not content.strip():
            raise ProviderResponseError("DeepSeek returned an empty completion")
        return content

    # -- generation -----------------------------------------------------------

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
        if not self.is_configured():
            raise ProviderUnavailableError(
                "DeepSeek provider is not configured (set DEEPSEEK_API_KEY or DEEPSEEK_BASE_URL)"
            )
        if audio is not None:
            raise ProviderCapabilityError("DeepSeek provider does not support raw audio input")

        messages = self._build_messages(
            system=system, prompt=prompt, response_schema=response_schema, image=image
        )
        payload = self._payload(
            model=model,
            messages=messages,
            temperature=temperature,
            stream=False,
            json_mode=response_schema is not None,
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                response = await client.post(self.endpoint, headers=self._headers(), json=payload)
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
            raise ProviderUnavailableError(f"DeepSeek endpoint unreachable: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(f"DeepSeek request failed: {exc}") from exc

        if response.status_code >= 400:
            # Never echo response bodies that might contain upstream details/keys.
            raise ProviderResponseError(f"DeepSeek returned HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderResponseError("DeepSeek returned non-JSON response") from exc
        return self._extract_message_text(data)

    async def stream(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        temperature: float = 0.3,
        audio: Optional[tuple[bytes, str]] = None,
    ) -> AsyncIterator[str]:
        if not self.is_configured():
            raise ProviderUnavailableError(
                "DeepSeek provider is not configured (set DEEPSEEK_API_KEY or DEEPSEEK_BASE_URL)"
            )
        if audio is not None:
            raise ProviderCapabilityError("DeepSeek provider does not support streaming audio input")
        messages = self._build_messages(system=system, prompt=prompt, response_schema=None, image=None)
        payload = self._payload(
            model=model,
            messages=messages,
            temperature=temperature,
            stream=True,
            json_mode=False,
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                async with client.stream("POST", self.endpoint, headers=self._headers(), json=payload) as response:
                    if response.status_code >= 400:
                        raise ProviderResponseError(f"DeepSeek returned HTTP {response.status_code}")
                    content_type = response.headers.get("content-type", "")
                    if "application/json" in content_type and "event-stream" not in content_type:
                        # Proxy ignored stream=true and returned a single JSON body.
                        data = json.loads(await response.aread())
                        yield self._extract_message_text(data)
                        return
                    async for line in response.aiter_lines():
                        line = (line or "").strip()
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("data:"):
                            data_str = line[5:].strip()
                        elif line.startswith("{"):
                            data_str = line
                        else:
                            continue
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except ValueError:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        text = delta.get("content")
                        if text:
                            yield text
        except ProviderResponseError:
            raise
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
            raise ProviderUnavailableError(f"DeepSeek endpoint unreachable: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(f"DeepSeek stream failed: {exc}") from exc
