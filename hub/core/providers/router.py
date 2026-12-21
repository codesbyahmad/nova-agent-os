"""Provider registry + tier router for N.O.V.A. Agent OS.

Maps the four latency/cost tiers (``fast`` / ``balanced`` / ``tactical`` / ``max``)
to concrete ``(provider, model)`` routes and executes model calls with a
graceful fallback chain.

Selection rules
---------------
* ``NOVA_MODEL_PROVIDER`` = ``auto`` (default) | ``deepseek`` | ``gemini``.
* In ``auto`` mode DeepSeek becomes the default provider whenever it is
  configured (``DEEPSEEK_API_KEY`` set, or ``DEEPSEEK_BASE_URL`` /
  ``OPENCODE_BASE_URL`` pointing at a localhost OpenCode proxy).
* Otherwise Gemini (``GEMINI_API_KEY``) is the default, preserving the
  historical ``gemini-3.5-flash-lite`` default model.
* Each modality (chat / audio / vision / tts / live) only considers providers
  that declare that capability. If the preferred provider fails, the next
  configured capable provider is tried before surfacing an error.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional, Type
from urllib.parse import urlparse

from pydantic import BaseModel

from .base import (
    ModelProvider,
    ModelRoute,
    ProviderCapabilityError,
    ProviderError,
    ProviderResponseError,
    ProviderUnavailableError,
)


TIER_NAMES: tuple[str, ...] = ("fast", "balanced", "tactical", "max")
PROVIDER_NAMES: tuple[str, ...] = ("gemini", "deepseek")

GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"
GEMINI_TIER_MODELS: dict[str, str] = {
    "fast": GEMINI_DEFAULT_MODEL,
    "balanced": "gemini-4-hydrogen",
    "tactical": "gemini-4-neon",
    "max": "gemini-4-carbon",
}

DEEPSEEK_DEFAULT_MODEL = "deepseek-v4.1-flash-free"
DEEPSEEK_BASE_URL_DEFAULT = "https://api.deepseek.com/v1"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}

_CAPABILITY_ATTR = {
    "chat": None,
    "audio": "supports_audio",
    "vision": "supports_vision",
    "tts": "supports_tts",
    "live": "supports_live",
}


# ─── Environment-driven tier tables ───────────────────────────────────────────


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def preferred_provider_name() -> str:
    raw = (os.environ.get("NOVA_MODEL_PROVIDER") or "auto").strip().lower()
    return raw if raw in {"auto", "deepseek", "gemini"} else "auto"


def _deepseek_base_url_from_env() -> str:
    return (os.environ.get("DEEPSEEK_BASE_URL") or os.environ.get("OPENCODE_BASE_URL") or "").strip()


def _is_local_url(url: str) -> bool:
    try:
        return (urlparse(url).hostname or "").lower() in _LOCAL_HOSTS
    except Exception:
        return False


def deepseek_env_configured() -> bool:
    """True when env vars are sufficient for DeepSeekProvider to be considered usable."""
    if os.environ.get("DEEPSEEK_API_KEY", "").strip():
        return True
    base = _deepseek_base_url_from_env()
    return bool(base) and _is_local_url(base)


def gemini_env_configured() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())


def gemini_tier_models() -> dict[str, str]:
    """Gemini tier table. ``fast`` honours GEMINI_MODEL when it is a known model."""
    tiers = dict(GEMINI_TIER_MODELS)
    env_model = (os.environ.get("GEMINI_MODEL") or "").strip()
    if env_model in GEMINI_TIER_MODELS.values():
        tiers["fast"] = env_model
    return tiers


def deepseek_tier_models() -> dict[str, str]:
    """DeepSeek tier table. Every tier defaults to DEEPSEEK_MODEL (Flash 1214)."""
    base_model = (os.environ.get("DEEPSEEK_MODEL") or DEEPSEEK_DEFAULT_MODEL).strip() or DEEPSEEK_DEFAULT_MODEL
    tiers: dict[str, str] = {}
    for tier in TIER_NAMES:
        override = (os.environ.get(f"DEEPSEEK_MODEL_{tier.upper()}") or "").strip()
        tiers[tier] = override or base_model
    return tiers


def deepseek_is_active() -> bool:
    """Whether DeepSeek should be preferred as the default provider right now."""
    return preferred_provider_name() != "gemini" and deepseek_env_configured()


def provider_tier_models(provider_name: str) -> dict[str, str]:
    if provider_name == "gemini":
        return gemini_tier_models()
    if provider_name == "deepseek":
        return deepseek_tier_models()
    raise ValueError(f"Unknown provider '{provider_name}'")


# ─── Router ───────────────────────────────────────────────────────────────────


class ProviderRouter:
    """Holds configured providers and routes tier/model requests with fallback."""

    def __init__(
        self,
        providers: dict[str, ModelProvider],
        *,
        preferred_provider: str = "auto",
    ):
        self.providers: dict[str, ModelProvider] = dict(providers)
        pref = (preferred_provider or "auto").strip().lower()
        self.preferred_provider = pref if pref in {"auto", "deepseek", "gemini"} else "auto"

    # -- construction ---------------------------------------------------------

    @classmethod
    def from_env(
        cls,
        *,
        providers: Optional[dict[str, ModelProvider]] = None,
        preferred_provider: Optional[str] = None,
    ) -> "ProviderRouter":
        # Lazy imports keep ``import core.policy`` / ``core.command_executor``
        # free of google-genai so the HUD and Windows spoke stay SDK-free.
        if providers is None:
            from .deepseek_provider import DeepSeekProvider
            from .gemini_provider import GeminiProvider

            gemini = GeminiProvider()
            deepseek = DeepSeekProvider()
            providers = {gemini.name: gemini, deepseek.name: deepseek}
        pref = preferred_provider if preferred_provider is not None else preferred_provider_name()
        return cls(providers, preferred_provider=pref)

    # -- configuration helpers ------------------------------------------------

    @staticmethod
    def _is_configured(provider: ModelProvider) -> bool:
        try:
            return bool(provider.is_configured())
        except Exception:
            return False

    def _preference_order(self) -> list[str]:
        if self.preferred_provider == "gemini":
            return ["gemini", "deepseek"]
        if self.preferred_provider == "deepseek":
            return ["deepseek", "gemini"]
        # auto: DeepSeek first so it becomes the default when configured.
        return ["deepseek", "gemini"]

    def active_provider_names(self) -> list[str]:
        """Configured providers in preference order.

        Works both for fully built routers and for env-only resolution routers
        (``providers={}``) used by policy helpers without constructing SDK clients.
        """
        result: list[str] = []
        for name in self._preference_order():
            if name in self.providers:
                if self._is_configured(self.providers[name]):
                    result.append(name)
            elif name == "deepseek" and deepseek_env_configured():
                result.append(name)
            elif name == "gemini" and gemini_env_configured():
                result.append(name)
        return result

    def default_provider_name(self) -> Optional[str]:
        active = self.active_provider_names()
        return active[0] if active else None

    def _deepseek_selectable(self) -> bool:
        provider = self.providers.get("deepseek")
        if provider is not None and self._is_configured(provider):
            return True
        return deepseek_env_configured()

    def allowed_model_ids(self) -> set[str]:
        allowed = set(gemini_tier_models().values()) | {GEMINI_DEFAULT_MODEL}
        if self._deepseek_selectable():
            allowed |= set(deepseek_tier_models().values()) | {DEEPSEEK_DEFAULT_MODEL}
        return allowed

    def default_model(self) -> str:
        default_provider = self.default_provider_name()
        if default_provider is None:
            return GEMINI_DEFAULT_MODEL
        return self.route_for_tier("fast", provider=default_provider).model

    # -- route resolution -----------------------------------------------------

    def route_for_tier(self, tier: Optional[str] = None, *, provider: Optional[str] = None) -> ModelRoute:
        tier_key = (tier or "fast").strip().lower()
        if tier_key not in TIER_NAMES:
            raise ValueError(f"Unknown model tier '{tier}'. Allowed tiers: {sorted(TIER_NAMES)}")
        provider_name = (provider or self.default_provider_name() or "gemini").strip().lower()
        if provider_name not in PROVIDER_NAMES:
            raise ValueError(f"Unknown provider '{provider_name}'. Allowed providers: {sorted(PROVIDER_NAMES)}")
        tiers = provider_tier_models(provider_name)
        return ModelRoute(provider=provider_name, model=tiers[tier_key], tier=tier_key)

    def route_for_model(self, model_id: Optional[str]) -> Optional[ModelRoute]:
        candidate = (model_id or "").strip()
        if not candidate:
            return None
        lower = candidate.lower()

        # Tier alias ("fast" / "balanced" / "tactical" / "max").
        if lower in TIER_NAMES:
            return self.route_for_tier(lower)

        # Explicit "provider:model" syntax (restricted to known models so the
        # allowlist cannot be bypassed with arbitrary model strings).
        for sep in (":", "/"):
            if sep in candidate:
                prefix, rest = candidate.split(sep, 1)
                prefix_l = prefix.strip().lower()
                rest = rest.strip()
                if prefix_l in PROVIDER_NAMES and rest:
                    if prefix_l == "deepseek" and not self._deepseek_selectable():
                        return None
                    known = set(provider_tier_models(prefix_l).values())
                    provider = self.providers.get(prefix_l)
                    if provider is not None:
                        known.add(provider.default_model)
                    if prefix_l == "gemini":
                        known.add(GEMINI_DEFAULT_MODEL)
                    if rest not in known:
                        return None
                    tier = self._tier_for_model(prefix_l, rest)
                    return ModelRoute(provider=prefix_l, model=rest, tier=tier)

        # Known Gemini model id.
        for tier, model in gemini_tier_models().items():
            if candidate == model:
                return ModelRoute("gemini", candidate, tier)

        # Known DeepSeek model id (only when DeepSeek is configured).
        if self._deepseek_selectable():
            for tier, model in deepseek_tier_models().items():
                if candidate == model:
                    return ModelRoute("deepseek", candidate, tier)
            provider = self.providers.get("deepseek")
            if provider is not None and candidate == provider.default_model:
                return ModelRoute("deepseek", candidate, "custom")
        return None

    @staticmethod
    def _tier_for_model(provider_name: str, model_id: str) -> str:
        for tier, model in provider_tier_models(provider_name).items():
            if model_id == model:
                return tier
        return "custom"

    def resolve_model(
        self,
        requested: Optional[str] = None,
        tier: Optional[str] = None,
        default_model: Optional[str] = None,
    ) -> str:
        candidate = (requested or "").strip()
        if not candidate and tier:
            return self.route_for_tier(tier).model
        if candidate:
            route = self.route_for_model(candidate)
            if route is not None:
                return route.model
            raise ValueError(
                f"Unsupported or disallowed model '{candidate}'. Allowed: {sorted(self.allowed_model_ids())}"
            )
        fallback = (default_model or "").strip()
        if fallback:
            route = self.route_for_model(fallback)
            if route is not None:
                return route.model
        return self.route_for_tier("fast").model

    def get_model_tier(self, model_id: str) -> str:
        candidate = (model_id or "").strip()
        for tier, model in gemini_tier_models().items():
            if candidate == model:
                return tier
        if self._deepseek_selectable():
            for tier, model in deepseek_tier_models().items():
                if candidate == model:
                    return tier
        return "custom"

    # -- candidate chain ------------------------------------------------------

    def _model_for_provider(self, provider_name: str) -> str:
        provider = self.providers.get(provider_name)
        try:
            return self.route_for_tier("fast", provider=provider_name).model
        except Exception:
            return provider.default_model if provider is not None else ""

    def candidates(
        self,
        *,
        model_override: Optional[str] = None,
        capability: str = "chat",
    ) -> list[tuple[ModelProvider, str]]:
        """Ordered ``(provider, model)`` list to try for the requested modality."""
        if capability not in _CAPABILITY_ATTR:
            raise ValueError(f"Unknown capability '{capability}'")

        desired: Optional[ModelRoute] = None
        if model_override:
            desired = self.route_for_model(model_override)
            if desired is None:
                raise ValueError(f"Unsupported model '{model_override}'")
        else:
            default_provider = self.default_provider_name()
            if default_provider is not None:
                desired = self.route_for_tier("fast", provider=default_provider)

        ordered_names: list[str] = []
        if desired is not None and desired.provider in self.providers:
            ordered_names.append(desired.provider)
        for name in self.active_provider_names():
            if name not in ordered_names:
                ordered_names.append(name)
        # If no provider is configured yet still allow the desired provider to be
        # tried when a custom provider dict was injected (is_configured False => skip).
        attr = _CAPABILITY_ATTR[capability]
        chain: list[tuple[ModelProvider, str]] = []
        seen: set[str] = set()
        for name in ordered_names:
            if name in seen:
                continue
            seen.add(name)
            provider = self.providers.get(name)
            if provider is None or not self._is_configured(provider):
                continue
            if attr is not None and not bool(getattr(provider, attr, False)):
                continue
            if desired is not None and name == desired.provider:
                model = desired.model
            else:
                model = self._model_for_provider(name)
            chain.append((provider, model))
        return chain

    def _no_provider_error(self, capability: str, model_override: Optional[str]) -> ProviderError:
        configured = self.active_provider_names()
        if not configured:
            return ProviderUnavailableError(
                "No model provider is configured. Set GEMINI_API_KEY and/or "
                "DEEPSEEK_API_KEY (or DEEPSEEK_BASE_URL for a local OpenCode proxy)."
            )
        capable = [
            name
            for name in configured
            if _CAPABILITY_ATTR[capability] is None
            or bool(getattr(self.providers[name], _CAPABILITY_ATTR[capability], False))
        ]
        if not capable:
            return ProviderCapabilityError(
                f"No configured provider supports '{capability}' "
                f"(configured: {', '.join(configured)}; requested model: {model_override or self.default_model()})"
            )
        return ProviderUnavailableError(f"No provider available for '{capability}'")

    # -- execution with fallback ----------------------------------------------

    async def generate(
        self,
        *,
        system: str,
        prompt: str,
        temperature: float = 0.3,
        response_schema: Optional[Type[BaseModel]] = None,
        audio: Optional[tuple[bytes, str]] = None,
        image: Optional[tuple[bytes, str]] = None,
        model_override: Optional[str] = None,
        capability: Optional[str] = None,
    ) -> tuple[str, str]:
        """Generate text via the best capable provider. Returns ``(text, model_used)``."""
        cap = capability or ("audio" if audio is not None else "vision" if image is not None else "chat")
        chain = self.candidates(model_override=model_override, capability=cap)
        if not chain:
            raise self._no_provider_error(cap, model_override)

        errors: list[str] = []
        for provider, model in chain:
            try:
                text = await provider.generate(
                    model=model,
                    system=system,
                    prompt=prompt,
                    temperature=temperature,
                    response_schema=response_schema,
                    audio=audio,
                    image=image,
                )
                if text is None or not str(text).strip():
                    raise ProviderResponseError("provider returned an empty response")
                return str(text), model
            except ProviderError as exc:
                errors.append(f"{provider.name}/{model}: {exc}")
            except Exception as exc:  # defensive: never let one backend crash the hub
                errors.append(f"{provider.name}/{model}: {type(exc).__name__}: {exc}")
        raise ProviderUnavailableError(f"All providers failed for '{cap}': " + " | ".join(errors))

    async def stream(
        self,
        *,
        system: str,
        prompt: str,
        temperature: float = 0.3,
        model_override: Optional[str] = None,
        capability: str = "chat",
        audio: Optional[tuple[bytes, str]] = None,
    ) -> AsyncIterator[str]:
        """Stream text deltas, falling back to the next provider if the first fails early."""
        chain = self.candidates(model_override=model_override, capability=capability)
        if not chain:
            raise self._no_provider_error(capability, model_override)

        errors: list[str] = []
        for provider, model in chain:
            yielded = False
            try:
                async for chunk in provider.stream(
                    model=model, system=system, prompt=prompt, temperature=temperature, audio=audio
                ):
                    if chunk:
                        yielded = True
                        yield chunk
                if yielded:
                    return
                errors.append(f"{provider.name}/{model}: empty stream")
            except ProviderError as exc:
                if yielded:
                    raise
                errors.append(f"{provider.name}/{model}: {exc}")
            except Exception as exc:
                if yielded:
                    raise
                errors.append(f"{provider.name}/{model}: {type(exc).__name__}: {exc}")
        raise ProviderUnavailableError(f"All providers failed to stream '{capability}': " + " | ".join(errors))

    async def synthesize_speech(
        self,
        *,
        text: str,
        voice: str = "Kore",
        style: str = "clear, natural, and warm",
    ) -> tuple[bytes, str, str]:
        chain = self.candidates(capability="tts")
        if not chain:
            raise self._no_provider_error("tts", None)
        errors: list[str] = []
        for provider, _model in chain:
            try:
                return await provider.synthesize_speech(text=text, voice=voice, style=style)
            except ProviderError as exc:
                errors.append(f"{provider.name}: {exc}")
            except Exception as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
        raise ProviderUnavailableError("All TTS providers failed: " + " | ".join(errors))

    @asynccontextmanager
    async def live_session(self, *, model: Optional[str] = None):
        chain = self.candidates(model_override=model, capability="live")
        if not chain:
            raise self._no_provider_error("live", model)
        provider, route_model = chain[0]
        # Prefer the provider's dedicated live model (e.g. Gemini's
        # transcription model) unless the caller explicitly overrides it.
        resolved_model = model or getattr(provider, "live_model", None) or route_model
        async with provider.live_session(model=resolved_model) as session:
            yield session

    async def aclose(self) -> None:
        for provider in self.providers.values():
            try:
                await provider.aclose()
            except Exception:
                pass

    # -- introspection --------------------------------------------------------

    def status(self, *, active_model: Optional[str] = None) -> dict[str, Any]:
        active = active_model or self.default_model()
        route = self.route_for_model(active)
        return {
            "preferred_provider": self.preferred_provider,
            "default_provider": self.default_provider_name(),
            "default_model": self.default_model(),
            "active_model": active,
            "active_provider": route.provider if route else None,
            "active_tier": self.get_model_tier(active),
            "providers": {name: provider.describe() for name, provider in self.providers.items()},
            "tiers": {
                tier: {
                    name: {
                        "provider": name,
                        "model": provider_tier_models(name)[tier],
                        "configured": self._is_configured(self.providers[name])
                        if name in self.providers
                        else False,
                    }
                    for name in PROVIDER_NAMES
                    if name in self.providers
                }
                for tier in TIER_NAMES
            },
            "allowed_models": sorted(self.allowed_model_ids()),
        }
