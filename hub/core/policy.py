"""
N.O.V.A. Agent OS v5.0 — Policy Guardrails Module
Provides:
  1. Optional NOVA_ACCESS_TOKEN verification for REST & WebSocket routes (constant-time).
  2. Explicit device_command allowlist with high-impact confirmation gating.
  3. Latency/cost-tier model routing & validation (delegated to core.providers.router;
     DeepSeek is the default when configured, Gemini otherwise).
  4. Roman Urdu Latin-script validator & sanitizer (strips Arabic/Urdu & Devanagari).

NOTE: This module must stay free of heavy/AI SDK imports because the HUD and
Windows spoke import ``core.command_executor`` -> ``core.policy``.
"""

import hmac
import os
import re
from dataclasses import dataclass
from typing import Any, Optional

from .providers.router import (
    DEEPSEEK_DEFAULT_MODEL,
    GEMINI_DEFAULT_MODEL,
    GEMINI_TIER_MODELS,
    TIER_NAMES,
    ProviderRouter,
    deepseek_env_configured,
    deepseek_tier_models,
    gemini_tier_models,
    preferred_provider_name,
)


# ─── Model Latency / Cost Tiers ───────────────────────────────────────────────

# Built-in Gemini fallback default (kept stable for backward compatibility).
DEFAULT_MODEL = GEMINI_DEFAULT_MODEL

# Static Gemini tier table (kept for backward compatibility). Use resolve_model()
# / get_tier_routes() for the live provider-aware mapping.
MODEL_TIERS: dict[str, str] = dict(GEMINI_TIER_MODELS)

MODEL_TO_TIER: dict[str, str] = {model_id: tier for tier, model_id in MODEL_TIERS.items()}
ALLOWED_MODEL_IDS: frozenset[str] = frozenset(MODEL_TIERS.values())


def _routing_router() -> ProviderRouter:
    """Env-only router used for model/tier resolution without building SDK clients."""
    return ProviderRouter({}, preferred_provider=preferred_provider_name())


def allowed_model_ids() -> set[str]:
    return _routing_router().allowed_model_ids()


def get_tier_routes() -> dict[str, dict[str, str]]:
    """Mapping of tier -> {provider: model} for currently selectable providers."""
    deepseek_ok = deepseek_env_configured()
    gemini_models = gemini_tier_models()
    deepseek_models = deepseek_tier_models()
    routes: dict[str, dict[str, str]] = {}
    for tier in TIER_NAMES:
        routes[tier] = {"gemini": gemini_models[tier]}
        if deepseek_ok:
            routes[tier]["deepseek"] = deepseek_models[tier]
    return routes


def resolve_model(
    requested: Optional[str] = None,
    tier: Optional[str] = None,
    default_model: Optional[str] = None,
) -> str:
    """Resolves a model ID or tier alias ('fast', 'balanced', 'tactical', 'max').

    Tier aliases resolve against the default provider (DeepSeek when configured,
    Gemini otherwise). Explicit provider models remain selectable when configured.
    """
    return _routing_router().resolve_model(
        requested=requested, tier=tier, default_model=default_model
    )


def get_model_tier(model_id: str) -> str:
    return _routing_router().get_model_tier(model_id)


# ─── Access Token Verification (REST & WebSocket) ─────────────────────────────

def _expected_token(override: Optional[str] = None) -> str:
    if override is not None:
        return override.strip()
    return os.environ.get("NOVA_ACCESS_TOKEN", "").strip()


def is_auth_enabled(expected_token: Optional[str] = None) -> bool:
    return bool(_expected_token(expected_token))


def extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        return ""
    raw = authorization.strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return raw


def verify_access_token(
    authorization: Optional[str] = None,
    query_token: Optional[str] = None,
    expected_token: Optional[str] = None,
) -> bool:
    """Constant-time token check. Returns True automatically when NOVA_ACCESS_TOKEN is unset."""
    expected = _expected_token(expected_token)
    if not expected:
        return True
    provided = extract_bearer_token(authorization) or (query_token or "").strip()
    if not provided:
        return False
    return hmac.compare_digest(provided, expected)


def require_rest_token(
    authorization: Optional[str] = None,
    query_token: Optional[str] = None,
    expected_token: Optional[str] = None,
) -> None:
    if not verify_access_token(authorization=authorization, query_token=query_token, expected_token=expected_token):
        # Imported lazily so non-FastAPI processes (HUD/spoke) can import policy.
        from fastapi import HTTPException

        raise HTTPException(status_code=401, detail="Unauthorized Spoke")


def verify_ws_token(
    query_token: Optional[str] = None,
    authorization: Optional[str] = None,
    expected_token: Optional[str] = None,
) -> bool:
    return verify_access_token(authorization=authorization, query_token=query_token, expected_token=expected_token)


# ─── Device Command Allowlist & High-Impact Confirmation ──────────────────────

ALLOWED_DEVICE_COMMANDS: frozenset[str] = frozenset(
    {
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
    }
)

HIGH_IMPACT_COMMANDS: frozenset[str] = frozenset(
    {
        "lock_screen",
        "go_home",
        "flash_alert",
    }
)


@dataclass(frozen=True)
class CommandPolicyDecision:
    command: str
    allowed: bool
    requires_confirmation: bool
    approved: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "allowed": self.allowed,
            "requires_confirmation": self.requires_confirmation,
            "approved": self.approved,
            "reason": self.reason,
        }


def evaluate_device_command(command: Optional[str], confirmed: bool = False) -> CommandPolicyDecision:
    cmd = (command or "none").strip().lower()
    if cmd not in ALLOWED_DEVICE_COMMANDS:
        return CommandPolicyDecision(
            command=cmd,
            allowed=False,
            requires_confirmation=False,
            approved=False,
            reason="command_not_allowlisted",
        )
    if cmd == "none":
        return CommandPolicyDecision(
            command="none",
            allowed=True,
            requires_confirmation=False,
            approved=False,
            reason="noop",
        )
    is_high_impact = cmd in HIGH_IMPACT_COMMANDS
    if is_high_impact and not confirmed:
        return CommandPolicyDecision(
            command=cmd,
            allowed=True,
            requires_confirmation=True,
            approved=False,
            reason="confirmation_required",
        )
    return CommandPolicyDecision(
        command=cmd,
        allowed=True,
        requires_confirmation=is_high_impact,
        approved=True,
        reason="approved",
    )


# ─── Roman Urdu Latin-Script Validator & Sanitizer ────────────────────────────

_ARABIC_URDU_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F\uA8E0-\uA8FF]")
_DISALLOWED_SCRIPT_RE = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF\u0900-\u097F\uA8E0-\uA8FF]+"
)
_MULTISPACE_RE = re.compile(r"[ \t]{2,}")


def validate_roman_urdu(text: str) -> dict[str, Any]:
    raw = text or ""
    arabic_hits = _ARABIC_URDU_RE.findall(raw)
    devanagari_hits = _DEVANAGARI_RE.findall(raw)
    total = len(arabic_hits) + len(devanagari_hits)
    return {
        "valid": total == 0,
        "has_arabic_urdu": bool(arabic_hits),
        "has_devanagari": bool(devanagari_hits),
        "disallowed_count": total,
    }


def sanitize_roman_urdu(text: str) -> tuple[str, bool]:
    """Strips Arabic/Urdu and Devanagari script characters, preserving Latin script and punctuation."""
    raw = text or ""
    cleaned, count = _DISALLOWED_SCRIPT_RE.subn(" ", raw)
    if count == 0:
        return raw, False
    cleaned = _MULTISPACE_RE.sub(" ", cleaned).strip()
    return cleaned, True


def sanitize_roman_urdu_list(items: list[str]) -> tuple[list[str], bool]:
    modified = False
    out: list[str] = []
    for item in items or []:
        cleaned, changed = sanitize_roman_urdu(item)
        if changed:
            modified = True
        if cleaned:
            out.append(cleaned)
    return out, modified


# ─── Policy Status Summary (Safe for /health & /api/policy/status) ────────────

def get_policy_status(active_model: Optional[str] = None) -> dict[str, Any]:
    router = _routing_router()
    resolved_model = router.resolve_model(default_model=active_model)
    route = router.route_for_model(resolved_model)
    return {
        "auth_enabled": is_auth_enabled(),
        "active_model": resolved_model,
        "active_tier": router.get_model_tier(resolved_model),
        "active_provider": route.provider if route else router.default_provider_name(),
        "default_provider": router.default_provider_name(),
        "preferred_provider": router.preferred_provider,
        "deepseek_default": router.preferred_provider != "gemini" and deepseek_env_configured(),
        "default_model": DEFAULT_MODEL,
        "default_deepseek_model": DEEPSEEK_DEFAULT_MODEL,
        "model_tiers": dict(MODEL_TIERS),
        "tier_routes": get_tier_routes(),
        "allowed_models": sorted(router.allowed_model_ids()),
        "allowed_commands": sorted(ALLOWED_DEVICE_COMMANDS),
        "high_impact_commands": sorted(HIGH_IMPACT_COMMANDS),
        "latin_script_enforcement": "strict_roman_urdu",
    }
