"""Offline tests for the provider abstraction, DeepSeek client, router and fallback."""

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional, Type

import httpx
import pytest
from pydantic import BaseModel

from core.brain import NeuralAudioBrain, NeuralDecodeSchema, VisionDecodeSchema, encapsulate_audio
from core.policy import (
    DEFAULT_MODEL,
    MODEL_TIERS,
    get_model_tier,
    get_policy_status,
    resolve_model,
)
from core.providers.base import (
    ModelProvider,
    ModelRoute,
    ProviderCapabilityError,
    ProviderError,
    ProviderResponseError,
    ProviderUnavailableError,
    json_schema_instruction,
    strip_json_fences,
)
from core.providers.deepseek_provider import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    DeepSeekProvider,
)
from core.providers.router import (
    DEEPSEEK_DEFAULT_MODEL,
    GEMINI_DEFAULT_MODEL,
    GEMINI_TIER_MODELS,
    TIER_NAMES,
    ProviderRouter,
    deepseek_env_configured,
    deepseek_is_active,
    deepseek_tier_models,
    gemini_tier_models,
    preferred_provider_name,
)


class _SampleSchema(BaseModel):
    ok: bool
    note: str = ""


class FakeProvider(ModelProvider):
    """Deterministic in-memory provider used to exercise routing and fallback."""

    def __init__(
        self,
        name: str,
        default_model: str,
        *,
        configured: bool = True,
        audio: bool = False,
        vision: bool = False,
        tts: bool = False,
        live: bool = False,
        generate_result: Any = "fake-ok",
        generate_error: Optional[Exception] = None,
        stream_chunks: tuple[str, ...] = ("chunk",),
        stream_error: Optional[Exception] = None,
        fail_after_yield: bool = False,
        tts_result: Optional[tuple[bytes, str, str]] = (b"RIFFfake", "audio/wav", "fake-tts"),
    ):
        super().__init__(default_model)
        self.name = name
        self.live_model = "gemini-3.5-transcribe-live"
        self._configured = configured
        self.supports_audio = audio
        self.supports_vision = vision
        self.supports_tts = tts
        self.supports_live = live
        self.generate_result = generate_result
        self.generate_error = generate_error
        self.stream_chunks = list(stream_chunks)
        self.stream_error = stream_error
        self.fail_after_yield = fail_after_yield
        self.tts_result = tts_result
        self.calls: list[dict[str, Any]] = []

    def is_configured(self) -> bool:
        return self._configured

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
        self.calls.append(
            {
                "op": "generate",
                "model": model,
                "system": system,
                "prompt": prompt,
                "schema": response_schema,
                "audio": audio,
                "image": image,
            }
        )
        if self.generate_error is not None:
            raise self.generate_error
        if callable(self.generate_result):
            return self.generate_result(
                model=model,
                system=system,
                prompt=prompt,
                response_schema=response_schema,
                audio=audio,
                image=image,
            )
        return self.generate_result

    async def stream(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        temperature: float = 0.3,
        audio: Optional[tuple[bytes, str]] = None,
    ) -> AsyncIterator[str]:
        self.calls.append({"op": "stream", "model": model, "system": system, "prompt": prompt, "audio": audio})
        if self.stream_error is not None and not self.fail_after_yield:
            raise self.stream_error
        for chunk in self.stream_chunks:
            yield chunk
        if self.stream_error is not None and self.fail_after_yield:
            raise self.stream_error

    async def synthesize_speech(
        self,
        *,
        text: str,
        voice: str = "Kore",
        style: str = "clear, natural, and warm",
        model: Optional[str] = None,
    ) -> tuple[bytes, str, str]:
        self.calls.append({"op": "tts", "text": text, "voice": voice, "style": style})
        if self.tts_result is None:
            raise ProviderCapabilityError("no tts")
        return self.tts_result

    @asynccontextmanager
    async def live_session(self, *, model: Optional[str] = None):
        self.calls.append({"op": "live", "model": model})
        yield {"model": model or self.default_model}


def _collect(agen) -> list[str]:
    async def _run():
        return [item async for item in agen]

    return asyncio.run(_run())


def _router_with_fakes(**overrides):
    deepseek = FakeProvider("deepseek", DEEPSEEK_DEFAULT_MODEL, **overrides.get("deepseek", {}))
    gemini = FakeProvider(
        "gemini",
        GEMINI_DEFAULT_MODEL,
        audio=True,
        vision=True,
        tts=True,
        live=True,
        **overrides.get("gemini", {}),
    )
    router = ProviderRouter({"deepseek": deepseek, "gemini": gemini}, preferred_provider="auto")
    return router, deepseek, gemini


# ─── DeepSeek provider (OpenAI-compatible client) ─────────────────────────────


def test_deepseek_defaults_and_env_configuration(monkeypatch):
    provider = DeepSeekProvider()
    assert provider.default_model == DEFAULT_DEEPSEEK_MODEL == "deepseek-v4.1-flash-free"
    assert provider.base_url == DEFAULT_DEEPSEEK_BASE_URL
    assert provider.endpoint == "https://api.deepseek.com/v1/chat/completions"
    assert provider.is_configured() is False  # no key + remote endpoint

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:4096/v1/")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-custom")
    monkeypatch.setenv("DEEPSEEK_TIMEOUT", "12.5")
    env_provider = DeepSeekProvider()
    assert env_provider.api_key == "sk-test"
    assert env_provider.endpoint == "http://127.0.0.1:4096/v1/chat/completions"
    assert env_provider.default_model == "deepseek-custom"
    assert env_provider.timeout == 12.5
    assert env_provider.is_configured() is True

    # Localhost OpenCode proxy works without an API key.
    local = DeepSeekProvider(api_key="", base_url="http://localhost:4096/v1")
    assert local.is_configured() is True
    remote_no_key = DeepSeekProvider(api_key="", base_url="https://api.deepseek.com/v1")
    assert remote_no_key.is_configured() is False

    # OPENCODE_BASE_URL alias and full endpoint URL normalization.
    monkeypatch.delenv("DEEPSEEK_BASE_URL")
    monkeypatch.setenv("OPENCODE_BASE_URL", "http://127.0.0.1:4096/v1")
    alias_provider = DeepSeekProvider()
    assert alias_provider.base_url == "http://127.0.0.1:4096/v1"
    full = DeepSeekProvider(
        api_key="k", base_url="https://proxy.example/v1/chat/completions"
    )
    assert full.base_url == "https://proxy.example/v1"
    assert full.endpoint == "https://proxy.example/v1/chat/completions"


def test_deepseek_generate_against_mock_transport():
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"ok": true, "note": "hi"}'}}]},
        )

    provider = DeepSeekProvider(
        api_key="sk-secret",
        base_url="https://api.deepseek.com/v1",
        model=DEEPSEEK_DEFAULT_MODEL,
        transport=httpx.MockTransport(handler),
    )
    text = asyncio.run(
        provider.generate(
            model=DEEPSEEK_DEFAULT_MODEL,
            system="You are N.O.V.A.",
            prompt="Return status",
            temperature=0.2,
            response_schema=_SampleSchema,
        )
    )
    assert text == '{"ok": true, "note": "hi"}'
    assert captured["url"] == "https://api.deepseek.com/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-secret"
    payload = captured["payload"]
    assert payload["model"] == DEEPSEEK_DEFAULT_MODEL
    assert payload["stream"] is False
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["messages"][0] == {"role": "system", "content": "You are N.O.V.A."}
    user_msg = payload["messages"][1]["content"]
    assert "Return status" in user_msg and "json" in user_msg.lower()
    # The schema instruction is injected into the user prompt for JSON mode.
    assert json_schema_instruction(_SampleSchema) in user_msg
    assert "_SampleSchema" in user_msg

    # Plain-text calls must NOT request JSON mode or inject schema instructions.
    plain_captured: dict[str, Any] = {}

    def plain_handler(request: httpx.Request) -> httpx.Response:
        plain_captured["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "plain answer"}}]})

    plain_provider = DeepSeekProvider(
        api_key="sk-secret",
        base_url="https://api.deepseek.com/v1",
        transport=httpx.MockTransport(plain_handler),
    )
    assert (
        asyncio.run(plain_provider.generate(model=plain_provider.default_model, system="s", prompt="hi"))
        == "plain answer"
    )
    plain_payload = plain_captured["payload"]
    assert "response_format" not in plain_payload
    assert plain_payload["messages"][-1] == {"role": "user", "content": "hi"}


def test_deepseek_generate_errors_are_sanitized():
    def handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "internal key sk-leak"})

    provider = DeepSeekProvider(
        api_key="sk-secret",
        base_url="https://api.deepseek.com/v1",
        transport=httpx.MockTransport(handler_500),
    )
    with pytest.raises(ProviderResponseError) as excinfo:
        asyncio.run(provider.generate(model=provider.default_model, system="s", prompt="p"))
    assert "500" in str(excinfo.value)
    assert "sk-leak" not in str(excinfo.value)

    def handler_bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json", headers={"content-type": "text/plain"})

    bad = DeepSeekProvider(
        api_key="k", base_url="https://api.deepseek.com/v1", transport=httpx.MockTransport(handler_bad_json)
    )
    with pytest.raises(ProviderResponseError):
        asyncio.run(bad.generate(model=bad.default_model, system="s", prompt="p"))

    def handler_empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})

    empty = DeepSeekProvider(
        api_key="k", base_url="https://api.deepseek.com/v1", transport=httpx.MockTransport(handler_empty)
    )
    with pytest.raises(ProviderResponseError):
        asyncio.run(empty.generate(model=empty.default_model, system="s", prompt="p"))

    def handler_connect_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    offline = DeepSeekProvider(
        api_key="k", base_url="https://api.deepseek.com/v1", transport=httpx.MockTransport(handler_connect_error)
    )
    with pytest.raises(ProviderUnavailableError):
        asyncio.run(offline.generate(model=offline.default_model, system="s", prompt="p"))


def test_deepseek_unconfigured_and_capabilities():
    unconfigured = DeepSeekProvider(api_key="", base_url="https://api.deepseek.com/v1")
    with pytest.raises(ProviderUnavailableError):
        asyncio.run(unconfigured.generate(model=DEEPSEEK_DEFAULT_MODEL, system="s", prompt="p"))
    with pytest.raises(ProviderUnavailableError):
        _collect(unconfigured.stream(model=DEEPSEEK_DEFAULT_MODEL, system="s", prompt="p"))

    provider = DeepSeekProvider(api_key="k", base_url="https://api.deepseek.com/v1")
    assert provider.supports_audio is False
    assert provider.capabilities() == {"chat": True, "audio": False, "vision": False, "tts": False, "live": False}
    with pytest.raises(ProviderCapabilityError):
        asyncio.run(
            provider.generate(
                model=provider.default_model,
                system="s",
                prompt="p",
                audio=(b"pcm", "audio/wav"),
            )
        )
    with pytest.raises(ProviderCapabilityError):
        _collect(provider.stream(model=provider.default_model, system="s", prompt="p", audio=(b"pcm", "audio/wav")))
    with pytest.raises(ProviderCapabilityError):
        asyncio.run(
            provider.generate(
                model=provider.default_model,
                system="s",
                prompt="p",
                image=(b"\x89PNG\r\n\x1a\n", "image/png"),
            )
        )


def test_deepseek_stream_sse_and_json_fallback():
    sse_body = (
        'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
        ": keepalive comment\n\n"
        'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
        "data: [DONE]\n\n"
    )

    def handler_sse(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["stream"] is True
        return httpx.Response(
            200,
            content=sse_body.encode("utf-8"),
            headers={"content-type": "text/event-stream"},
        )

    provider = DeepSeekProvider(
        api_key="k", base_url="https://api.deepseek.com/v1", transport=httpx.MockTransport(handler_sse)
    )
    chunks = _collect(provider.stream(model=provider.default_model, system="s", prompt="p"))
    assert chunks == ["Hel", "lo"]

    def handler_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "single body"}}]},
            headers={"content-type": "application/json"},
        )

    json_provider = DeepSeekProvider(
        api_key="k", base_url="https://api.deepseek.com/v1", transport=httpx.MockTransport(handler_json)
    )
    assert _collect(json_provider.stream(model=json_provider.default_model, system="s", prompt="p")) == [
        "single body"
    ]

    def handler_stream_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, content=b"down")

    err_provider = DeepSeekProvider(
        api_key="k", base_url="https://api.deepseek.com/v1", transport=httpx.MockTransport(handler_stream_error)
    )
    with pytest.raises(ProviderResponseError):
        _collect(err_provider.stream(model=err_provider.default_model, system="s", prompt="p"))


def test_deepseek_vision_opt_in(monkeypatch):
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "seen"}}]})

    monkeypatch.setenv("DEEPSEEK_SUPPORTS_VISION", "1")
    provider = DeepSeekProvider(
        api_key="k", base_url="https://api.deepseek.com/v1", transport=httpx.MockTransport(handler)
    )
    assert provider.supports_vision is True
    text = asyncio.run(
        provider.generate(
            model=provider.default_model,
            system="vision",
            prompt="describe",
            image=(b"\x89PNG\r\n\x1a\nfake", "image/png"),
        )
    )
    assert text == "seen"
    content = captured["payload"]["messages"][-1]["content"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "describe"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_base_helpers():
    assert strip_json_fences('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert strip_json_fences('  {"a": 1}  ') == '{"a": 1}'
    assert strip_json_fences("```\nplain\n```") == "plain"
    route = ModelRoute(provider="deepseek", model="m", tier="fast")
    assert route.to_dict() == {"provider": "deepseek", "model": "m", "tier": "fast"}


# ─── Router / tier configuration ──────────────────────────────────────────────


def test_router_gemini_only_env(monkeypatch):
    monkeypatch.setenv("NOVA_MODEL_PROVIDER", "auto")
    assert preferred_provider_name() == "auto"
    assert deepseek_env_configured() is False
    assert deepseek_is_active() is False

    router = ProviderRouter.from_env()
    assert router.default_provider_name() == "gemini"
    assert router.default_model() == GEMINI_DEFAULT_MODEL == DEFAULT_MODEL == "gemini-3.5-flash-lite"
    assert router.route_for_tier("fast") == ModelRoute("gemini", "gemini-3.5-flash-lite", "fast")
    assert router.route_for_tier("balanced").model == "gemini-4-hydrogen"
    assert router.route_for_tier("tactical").model == "gemini-4-neon"
    assert router.route_for_tier("max").model == "gemini-4-carbon"
    assert router.allowed_model_ids() == set(GEMINI_TIER_MODELS.values())
    assert "deepseek-v4.1-flash-free" not in router.allowed_model_ids()

    assert resolve_model() == DEFAULT_MODEL
    assert resolve_model(tier="balanced") == "gemini-4-hydrogen"
    assert resolve_model(requested="max") == "gemini-4-carbon"
    assert resolve_model(requested="gemini:gemini-4-neon") == "gemini-4-neon"
    assert get_model_tier("gemini-4-carbon") == "max"

    for legacy in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-pro", "gpt-4o"):
        with pytest.raises(ValueError):
            resolve_model(requested=legacy)
    with pytest.raises(ValueError):
        resolve_model(requested="deepseek-v4.1-flash-free")
    with pytest.raises(ValueError):
        resolve_model(requested="deepseek:deepseek-v4.1-flash-free")
    with pytest.raises(ValueError):
        resolve_model(tier="unknown-tier")
    with pytest.raises(ValueError):
        router.route_for_tier("fast", provider="bogus")


def test_router_deepseek_default_when_configured(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPSEEK_MODEL", DEEPSEEK_DEFAULT_MODEL)
    assert deepseek_env_configured() is True
    assert deepseek_is_active() is True
    assert deepseek_tier_models() == {tier: DEEPSEEK_DEFAULT_MODEL for tier in TIER_NAMES}
    assert gemini_tier_models()["fast"] == "gemini-3.5-flash-lite"

    router = ProviderRouter.from_env()
    assert router.default_provider_name() == "deepseek"
    assert router.default_model() == "deepseek-v4.1-flash-free"
    for tier in TIER_NAMES:
        assert router.route_for_tier(tier) == ModelRoute("deepseek", "deepseek-v4.1-flash-free", tier)
    assert "deepseek-v4.1-flash-free" in router.allowed_model_ids()
    assert "gemini-4-carbon" in router.allowed_model_ids()

    assert resolve_model() == "deepseek-v4.1-flash-free"
    assert resolve_model(tier="max") == "deepseek-v4.1-flash-free"
    assert resolve_model(requested="deepseek:deepseek-v4.1-flash-free") == "deepseek-v4.1-flash-free"
    assert resolve_model(requested="gemini-4-neon") == "gemini-4-neon"
    assert get_model_tier("deepseek-v4.1-flash-free") == "fast"
    with pytest.raises(ValueError):
        resolve_model(requested="deepseek:not-a-real-model")

    status = get_policy_status()
    assert status["deepseek_default"] is True
    assert status["default_provider"] == "deepseek"
    assert status["active_model"] == "deepseek-v4.1-flash-free"
    assert status["active_provider"] == "deepseek"
    assert status["tier_routes"]["fast"]["deepseek"] == "deepseek-v4.1-flash-free"
    assert status["default_model"] == "gemini-3.5-flash-lite"  # legacy constant untouched

    # Explicit per-tier DeepSeek model overrides.
    monkeypatch.setenv("DEEPSEEK_MODEL_BALANCED", "deepseek-balanced")
    monkeypatch.setenv("DEEPSEEK_MODEL_TACTICAL", "deepseek-tactical")
    monkeypatch.setenv("DEEPSEEK_MODEL_MAX", "deepseek-max")
    tiers = deepseek_tier_models()
    assert tiers["balanced"] == "deepseek-balanced"
    assert tiers["tactical"] == "deepseek-tactical"
    assert tiers["max"] == "deepseek-max"
    assert resolve_model(tier="balanced") == "deepseek-balanced"
    assert resolve_model(requested="deepseek:deepseek-balanced") == "deepseek-balanced"
    assert get_model_tier("deepseek-tactical") == "tactical"

    # Explicit provider preference overrides auto-detection.
    monkeypatch.setenv("NOVA_MODEL_PROVIDER", "gemini")
    assert preferred_provider_name() == "gemini"
    assert deepseek_is_active() is False
    gemini_router = ProviderRouter.from_env()
    assert gemini_router.default_provider_name() == "gemini"
    assert gemini_router.default_model() == "gemini-3.5-flash-lite"
    assert get_policy_status()["deepseek_default"] is False

    # Forcing deepseek without configuration falls back to Gemini gracefully.
    monkeypatch.setenv("NOVA_MODEL_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    assert preferred_provider_name() == "deepseek"
    fallback_router = ProviderRouter.from_env()
    assert fallback_router.default_provider_name() == "gemini"
    assert fallback_router.default_model() == "gemini-3.5-flash-lite"


def test_router_local_opencode_proxy_counts_as_configured(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:4096/v1")
    assert deepseek_env_configured() is True
    assert deepseek_is_active() is True
    router = ProviderRouter.from_env()
    assert router.default_provider_name() == "deepseek"
    provider = router.providers["deepseek"]
    assert provider.is_configured() is True

    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://remote.example/v1")
    assert deepseek_env_configured() is False
    assert deepseek_is_active() is False
    assert ProviderRouter.from_env().default_provider_name() == "gemini"


# ─── Router execution & fallback ──────────────────────────────────────────────


def test_router_generate_prefers_deepseek_and_returns_model():
    router, deepseek, gemini = _router_with_fakes(deepseek={"generate_result": "ds-answer"})
    text, model = asyncio.run(router.generate(system="s", prompt="p"))
    assert text == "ds-answer"
    assert model == DEEPSEEK_DEFAULT_MODEL
    assert [c["op"] for c in deepseek.calls] == ["generate"]
    assert gemini.calls == []


def test_router_generate_falls_back_to_gemini_on_failure():
    router, deepseek, gemini = _router_with_fakes(
        deepseek={"generate_error": ProviderUnavailableError("deepseek down")},
        gemini={"generate_result": "gemini-answer"},
    )
    text, model = asyncio.run(router.generate(system="s", prompt="p", response_schema=_SampleSchema))
    assert text == "gemini-answer"
    assert model == GEMINI_DEFAULT_MODEL
    assert [c["op"] for c in deepseek.calls] == ["generate"]
    assert [c["op"] for c in gemini.calls] == ["generate"]
    assert gemini.calls[0]["schema"] is _SampleSchema


def test_router_generate_all_providers_fail_raises():
    router, deepseek, gemini = _router_with_fakes(
        deepseek={"generate_error": ProviderUnavailableError("ds down")},
        gemini={"generate_error": ProviderResponseError("gm bad")},
    )
    with pytest.raises(ProviderUnavailableError) as excinfo:
        asyncio.run(router.generate(system="s", prompt="p"))
    message = str(excinfo.value)
    assert "deepseek" in message and "gemini" in message

    router2, _, _ = _router_with_fakes(deepseek={"generate_result": "   "})
    # Empty response from DeepSeek triggers fallback to Gemini default "fake-ok".
    text, model = asyncio.run(router2.generate(system="s", prompt="p"))
    assert text == "fake-ok" and model == GEMINI_DEFAULT_MODEL


def test_router_capability_routing_skips_incapable_provider():
    router, deepseek, gemini = _router_with_fakes(
        deepseek={"generate_result": "should-not-be-used"},
        gemini={"generate_result": "audio-ok"},
    )
    text, model = asyncio.run(
        router.generate(system="s", prompt="p", audio=(b"\x00\x00", "audio/wav"), capability="audio")
    )
    assert text == "audio-ok"
    assert model == GEMINI_DEFAULT_MODEL
    assert deepseek.calls == []
    assert gemini.calls[0]["audio"] == (b"\x00\x00", "audio/wav")

    # Vision is also skipped by default DeepSeek.
    _, model = asyncio.run(
        router.generate(system="s", prompt="p", image=(b"\x89PNG\r\n\x1a\n", "image/png"))
    )
    assert model == GEMINI_DEFAULT_MODEL
    assert deepseek.calls == []

    audio_bytes, mime, tts_model = asyncio.run(router.synthesize_speech(text="hello", voice="Kore"))
    assert audio_bytes == b"RIFFfake" and mime == "audio/wav" and tts_model == "fake-tts"
    assert [c["op"] for c in gemini.calls][-1] == "tts"
    assert deepseek.calls == []


def test_router_capability_and_configuration_errors():
    deepseek = FakeProvider("deepseek", DEEPSEEK_DEFAULT_MODEL, configured=True)
    gemini_off = FakeProvider("gemini", GEMINI_DEFAULT_MODEL, configured=False, audio=True, tts=True)
    router = ProviderRouter({"deepseek": deepseek, "gemini": gemini_off})

    with pytest.raises(ProviderCapabilityError) as excinfo:
        asyncio.run(router.generate(system="s", prompt="p", audio=(b"x", "audio/wav"), capability="audio"))
    assert "audio" in str(excinfo.value)
    with pytest.raises(ProviderCapabilityError):
        asyncio.run(router.synthesize_speech(text="hi"))
    with pytest.raises(ProviderCapabilityError):
        asyncio.run(router.generate(system="s", prompt="p", audio=(b"x", "audio/wav"), model_override="gemini-3.5-flash-lite"))

    none_router = ProviderRouter(
        {
            "deepseek": FakeProvider("deepseek", DEEPSEEK_DEFAULT_MODEL, configured=False),
            "gemini": FakeProvider("gemini", GEMINI_DEFAULT_MODEL, configured=False),
        }
    )
    assert none_router.default_provider_name() is None
    assert none_router.default_model() == GEMINI_DEFAULT_MODEL
    with pytest.raises(ProviderUnavailableError):
        asyncio.run(none_router.generate(system="s", prompt="p"))
    with pytest.raises(ProviderUnavailableError):
        _collect(none_router.stream(system="s", prompt="p"))

    with pytest.raises(ValueError):
        asyncio.run(router.generate(system="s", prompt="p", model_override="unknown-model"))
    with pytest.raises(ValueError):
        router.candidates(capability="bogus")


def test_router_stream_prefers_deepseek_and_falls_back():
    router, deepseek, gemini = _router_with_fakes(deepseek={"stream_chunks": ("Hel", "lo")})
    assert _collect(router.stream(system="s", prompt="p")) == ["Hel", "lo"]
    assert [c["op"] for c in deepseek.calls] == ["stream"]
    assert gemini.calls == []

    router2, deepseek2, gemini2 = _router_with_fakes(
        deepseek={"stream_error": ProviderUnavailableError("stream down")},
        gemini={"stream_chunks": ("fall", "back")},
    )
    assert _collect(router2.stream(system="s", prompt="p")) == ["fall", "back"]
    assert [c["op"] for c in deepseek2.calls] == ["stream"]
    assert [c["op"] for c in gemini2.calls] == ["stream"]

    # Once chunks were yielded, a mid-stream failure must surface (no duplicate text).
    router3, _, gemini3 = _router_with_fakes(
        deepseek={
            "stream_chunks": ("partial",),
            "stream_error": ProviderUnavailableError("dropped"),
            "fail_after_yield": True,
        },
        gemini={"stream_chunks": ("should-not-run",)},
    )
    with pytest.raises(ProviderUnavailableError):
        _collect(router3.stream(system="s", prompt="p"))
    assert gemini3.calls == []

    # Streaming audio capability routes only to capable providers.
    router4, deepseek4, gemini4 = _router_with_fakes(gemini={"stream_chunks": ("audio-stream",)})
    chunks = _collect(
        router4.stream(system="s", prompt="p", capability="audio", audio=(b"pcm", "audio/wav"))
    )
    assert chunks == ["audio-stream"]
    assert deepseek4.calls == []
    assert gemini4.calls[0]["audio"] == (b"pcm", "audio/wav")


def test_router_explicit_model_override_routes_to_named_provider():
    router, deepseek, gemini = _router_with_fakes(gemini={"generate_result": "gemini-explicit"})
    text, model = asyncio.run(
        router.generate(system="s", prompt="p", model_override="gemini:gemini-4-neon")
    )
    assert text == "gemini-explicit"
    assert model == "gemini-4-neon"
    assert deepseek.calls == []
    assert gemini.calls[0]["model"] == "gemini-4-neon"

    # A DeepSeek override still falls back to Gemini for audio.
    text2, model2 = asyncio.run(
        router.generate(
            system="s",
            prompt="p",
            model_override=DEEPSEEK_DEFAULT_MODEL,
            audio=(b"pcm", "audio/wav"),
            capability="audio",
        )
    )
    assert text2 == "gemini-explicit"
    assert model2 == GEMINI_DEFAULT_MODEL


def test_router_live_session_and_status():
    router, deepseek, gemini = _router_with_fakes()

    async def _use_live():
        async with router.live_session() as session:
            return session

    session = asyncio.run(_use_live())
    assert session["model"] == gemini.live_model == "gemini-3.5-transcribe-live"
    assert [c["op"] for c in gemini.calls] == ["live"]
    assert deepseek.calls == []

    status = router.status()
    assert status["preferred_provider"] == "auto"
    assert status["default_provider"] == "deepseek"
    assert status["default_model"] == DEEPSEEK_DEFAULT_MODEL
    assert status["active_provider"] == "deepseek"
    assert status["providers"]["deepseek"]["configured"] is True
    assert status["providers"]["gemini"]["capabilities"]["tts"] is True
    assert status["tiers"]["fast"]["deepseek"]["model"] == DEEPSEEK_DEFAULT_MODEL
    assert status["tiers"]["fast"]["gemini"]["model"] == GEMINI_DEFAULT_MODEL
    assert DEEPSEEK_DEFAULT_MODEL in status["allowed_models"]


def test_router_deepseek_http_client_with_fallback_to_gemini():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, content=b"unavailable")

    deepseek = DeepSeekProvider(
        api_key="sk-test",
        base_url="https://api.deepseek.com/v1",
        transport=httpx.MockTransport(handler),
    )
    gemini = FakeProvider("gemini", GEMINI_DEFAULT_MODEL, audio=True, generate_result="gemini-fallback")
    router = ProviderRouter({"deepseek": deepseek, "gemini": gemini}, preferred_provider="auto")
    text, model = asyncio.run(router.generate(system="s", prompt="p"))
    assert text == "gemini-fallback"
    assert model == GEMINI_DEFAULT_MODEL


# ─── NeuralAudioBrain facade (provider-agnostic) ──────────────────────────────


def test_brain_uses_providers_without_genai_import():
    source = open("hub/core/brain.py", encoding="utf-8").read()
    assert "google.genai" not in source
    assert "from google" not in source
    assert "import genai" not in source


def test_brain_audio_falls_back_to_gemini_and_parses_schema():
    decoded_payload = NeuralDecodeSchema(
        roman_urdu_transcript="Aaj shaam 6 baje meeting hai.",
        english_translation="There is a meeting at 6 PM today.",
        aasan_khulasa=["Meeting 6 baje hai"],
        emotion_state="neutral",
        urgency_score=30,
        sound_events=["speech"],
        device_command="none",
    ).model_dump_json()

    router, deepseek, gemini = _router_with_fakes(gemini={"generate_result": decoded_payload})
    brain = NeuralAudioBrain(router=router)
    assert brain.model == DEEPSEEK_DEFAULT_MODEL
    assert brain.active_provider == "deepseek"
    assert brain.available_models()[0]["provider"] == "deepseek"
    assert any(m["provider"] == "gemini" for m in brain.available_models())

    decoded, model_used = asyncio.run(
        brain.infer_audio(audio_bytes=b"\x00\x00" * 320, mime_type="audio/pcm", memory_context="ctx")
    )
    assert decoded.roman_urdu_transcript.startswith("Aaj shaam")
    assert model_used == GEMINI_DEFAULT_MODEL
    assert deepseek.calls == []
    call = gemini.calls[0]
    assert call["schema"] is NeuralDecodeSchema
    audio_payload, mime = call["audio"]
    assert mime == "audio/wav"
    assert audio_payload[:4] == b"RIFF"
    assert "Episodic Memory Context" in call["prompt"]


def test_brain_vision_and_tts_and_live_route_to_capable_provider():
    vision_payload = VisionDecodeSchema(
        roman_urdu_summary="Screen par error message hai.",
        english_summary="There is an error message on screen.",
        extracted_text="ERROR 500",
        aasan_khulasa=["Error message visible"],
        detected_objects=["error_dialog"],
        hazards=["error"],
        urgency_score=55,
    ).model_dump_json()
    router, deepseek, gemini = _router_with_fakes(gemini={"generate_result": vision_payload})
    brain = NeuralAudioBrain(router=router)

    decoded, model_used = asyncio.run(
        brain.infer_vision(image_bytes=b"\x89PNG\r\n\x1a\nfake", mime_type="image/png", prompt_hint="scan")
    )
    assert decoded.extracted_text == "ERROR 500"
    assert model_used == GEMINI_DEFAULT_MODEL
    assert gemini.calls[0]["image"] == (b"\x89PNG\r\n\x1a\nfake", "image/png")
    assert deepseek.calls == []

    audio_bytes, mime, tts_model = asyncio.run(brain.synthesize_speech(text="Salam", voice="Kore"))
    assert audio_bytes == b"RIFFfake" and mime == "audio/wav" and tts_model == "fake-tts"

    async def _live():
        async with brain.live_session() as session:
            return session

    session = asyncio.run(_live())
    assert session["model"] == "gemini-3.5-transcribe-live"
    assert deepseek.calls == []


def test_brain_chat_stream_prefers_deepseek_with_gemini_fallback():
    router, deepseek, gemini = _router_with_fakes(deepseek={"stream_chunks": ("Nova ", "here")})
    brain = NeuralAudioBrain(router=router)

    async def _collect_chat():
        return [
            token
            async for token in brain.stream_agent_chat(
                message="status?",
                memory_context="mem",
                missions_context="missions",
                history=[{"role": "user", "text": "hi"}],
            )
        ]

    assert asyncio.run(_collect_chat()) == ["Nova ", "here"]
    assert deepseek.calls[0]["op"] == "stream"
    assert "RECALLED EPISODIC MEMORIES" in deepseek.calls[0]["prompt"]
    assert "ACTIVE MISSIONS" in deepseek.calls[0]["prompt"]
    assert "USER COMMAND / QUERY" in deepseek.calls[0]["prompt"]
    assert gemini.calls == []

    router2, _, gemini2 = _router_with_fakes(
        deepseek={"stream_error": ProviderUnavailableError("deepseek down")},
        gemini={"stream_chunks": ("fallback",)},
    )
    brain2 = NeuralAudioBrain(router=router2)

    async def _collect_chat2():
        return [token async for token in brain2.stream_agent_chat(message="hello")]

    assert asyncio.run(_collect_chat2()) == ["fallback"]
    assert gemini2.calls[0]["op"] == "stream"


def test_brain_stream_plain_decode_passes_audio_to_capable_stream():
    router, deepseek, gemini = _router_with_fakes(gemini={"stream_chunks": ("line1", "line2")})
    brain = NeuralAudioBrain(router=router)

    async def _collect_plain():
        return [chunk async for chunk in brain.stream_plain_decode(b"\x00\x00" * 160)]

    assert asyncio.run(_collect_plain()) == ["line1", "line2"]
    assert deepseek.calls == []
    assert gemini.calls[0]["op"] == "stream"
    assert gemini.calls[0]["audio"][1] == "audio/wav"


def test_brain_set_model_validation_and_provider_status():
    router, _, _ = _router_with_fakes()
    brain = NeuralAudioBrain(router=router)
    assert brain.set_model("gemini-4-neon") == "gemini-4-neon"
    assert brain.model == "gemini-4-neon"
    assert brain.active_provider == "gemini"
    assert brain.set_model("deepseek-v4.1-flash-free") == "deepseek-v4.1-flash-free"
    with pytest.raises(ValueError):
        brain.set_model("gpt-4o")
    status = brain.provider_status()
    assert status["active_model"] == "deepseek-v4.1-flash-free"
    assert status["active_provider"] == "deepseek"
    asyncio.run(brain.aclose())


def test_encapsulate_audio_detects_containers():
    wav, mime = encapsulate_audio(b"RIFF\x00\x00\x00\x00WAVEfmt ", mime_type=None)
    assert wav.startswith(b"RIFF") and mime == "audio/wav"
    mp3, mime2 = encapsulate_audio(b"ID3\x04\x00\x00\x00\x00\x00\x00\x00\x00", mime_type=None)
    assert mime2 == "audio/mpeg" and mp3.startswith(b"ID3")
    ogg, mime_ogg = encapsulate_audio(b"OggS" + b"\x00" * 20, mime_type=None)
    assert mime_ogg == "audio/ogg" and ogg.startswith(b"OggS")
    raw, mime3 = encapsulate_audio(b"\x00\x00" * 100, mime_type="audio/pcm", sample_rate=16000)
    assert mime3 == "audio/wav" and raw[:4] == b"RIFF"
