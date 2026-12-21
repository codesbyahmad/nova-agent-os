"""Provider abstraction layer for N.O.V.A. Agent OS.

Modules:
  * ``base``             — ``ModelProvider`` interface, ``ModelRoute``, errors, helpers.
  * ``deepseek_provider``— OpenAI-compatible DeepSeek / OpenCode client.
  * ``gemini_provider``  — google-genai wrapper (audio, vision, TTS, live).
  * ``router``           — tier routing, env config, fallback chain.

Import order note: ``gemini_provider`` (and therefore ``google.genai``) is only
imported lazily by ``ProviderRouter.from_env()`` so importing this package or
``core.policy`` never pulls the Gemini SDK into HUD / spoke processes.
"""

from .base import (
    ModelProvider,
    ModelRoute,
    ProviderCapabilityError,
    ProviderError,
    ProviderResponseError,
    ProviderUnavailableError,
    json_schema_instruction,
    strip_json_fences,
)
from .router import (
    DEEPSEEK_DEFAULT_MODEL,
    GEMINI_DEFAULT_MODEL,
    GEMINI_TIER_MODELS,
    PROVIDER_NAMES,
    TIER_NAMES,
    ProviderRouter,
    deepseek_env_configured,
    deepseek_is_active,
    deepseek_tier_models,
    gemini_env_configured,
    gemini_tier_models,
    preferred_provider_name,
)

__all__ = [
    "ModelProvider",
    "ModelRoute",
    "ProviderCapabilityError",
    "ProviderError",
    "ProviderResponseError",
    "ProviderUnavailableError",
    "json_schema_instruction",
    "strip_json_fences",
    "ProviderRouter",
    "TIER_NAMES",
    "PROVIDER_NAMES",
    "GEMINI_DEFAULT_MODEL",
    "GEMINI_TIER_MODELS",
    "DEEPSEEK_DEFAULT_MODEL",
    "deepseek_env_configured",
    "deepseek_is_active",
    "deepseek_tier_models",
    "gemini_env_configured",
    "gemini_tier_models",
    "preferred_provider_name",
]
