"""N.O.V.A. core package — lazy re-exports (PEP 562).

Submodules are imported on first attribute access so lightweight imports such as
``core.command_executor`` / ``core.policy`` (used by the PyQt HUD and the
Windows spoke) never pull in ``core.brain`` or the Gemini SDK.  Existing
``from core import X`` imports keep working unchanged.
"""

from importlib import import_module

_EXPORTS: dict[str, tuple[str, str]] = {
    # brain.py
    "AVAILABLE_MODELS": (".brain", "AVAILABLE_MODELS"),
    "AVAILABLE_VOICES": (".brain", "AVAILABLE_VOICES"),
    "ActionItem": (".brain", "ActionItem"),
    "ExtractedEntity": (".brain", "ExtractedEntity"),
    "SpeakerProfile": (".brain", "SpeakerProfile"),
    "NeuralAudioBrain": (".brain", "NeuralAudioBrain"),
    "NeuralDecodeSchema": (".brain", "NeuralDecodeSchema"),
    "VisionDecodeSchema": (".brain", "VisionDecodeSchema"),
    # memory / missions / orchestrator / spokes
    "EpisodicMemoryStore": (".memory", "EpisodicMemoryStore"),
    "MissionQueueStore": (".missions", "MissionQueueStore"),
    "NovaOrchestrator": (".orchestrator", "NovaOrchestrator"),
    "TelemetryResponse": (".orchestrator", "TelemetryResponse"),
    "VisionTelemetryResponse": (".orchestrator", "VisionTelemetryResponse"),
    "SpokeMeshManager": (".spokes", "SpokeMeshManager"),
    "SystemTelemetryMonitor": (".spokes", "SystemTelemetryMonitor"),
    # policy.py
    "ALLOWED_DEVICE_COMMANDS": (".policy", "ALLOWED_DEVICE_COMMANDS"),
    "ALLOWED_MODEL_IDS": (".policy", "ALLOWED_MODEL_IDS"),
    "DEFAULT_MODEL": (".policy", "DEFAULT_MODEL"),
    "HIGH_IMPACT_COMMANDS": (".policy", "HIGH_IMPACT_COMMANDS"),
    "MODEL_TIERS": (".policy", "MODEL_TIERS"),
    "CommandPolicyDecision": (".policy", "CommandPolicyDecision"),
    "evaluate_device_command": (".policy", "evaluate_device_command"),
    "get_model_tier": (".policy", "get_model_tier"),
    "get_policy_status": (".policy", "get_policy_status"),
    "is_auth_enabled": (".policy", "is_auth_enabled"),
    "require_rest_token": (".policy", "require_rest_token"),
    "resolve_model": (".policy", "resolve_model"),
    "sanitize_roman_urdu": (".policy", "sanitize_roman_urdu"),
    "sanitize_roman_urdu_list": (".policy", "sanitize_roman_urdu_list"),
    "validate_roman_urdu": (".policy", "validate_roman_urdu"),
    "verify_access_token": (".policy", "verify_access_token"),
    "verify_ws_token": (".policy", "verify_ws_token"),
    # providers
    "ProviderRouter": (".providers.router", "ProviderRouter"),
    "ModelProvider": (".providers.base", "ModelProvider"),
    "ModelRoute": (".providers.base", "ModelRoute"),
    # command execution choke point
    "execute_device_command": (".command_executor", "execute_device_command"),
    "CommandExecutionResult": (".command_executor", "CommandExecutionResult"),
}


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = target
    module = import_module(module_name, __name__)
    value = getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


__all__ = sorted(_EXPORTS)
