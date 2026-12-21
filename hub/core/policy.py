"""
N.O.V.A. Agent OS v5.0 — Policy Guardrails Module
Provides:
  1. Optional NOVA_ACCESS_TOKEN verification for REST & WebSocket routes (constant-time).
  2. Explicit device_command allowlist with high-impact confirmation gating.
  3. Latency/cost-tier Gemini model routing & validation.
  4. Roman Urdu Latin-script validator & sanitizer (strips Arabic/Urdu & Devanagari).
"""

import hmac
import os
import re
from dataclasses import dataclass
from typing import Any, Optional

from fastapi import HTTPException


# ─── Model Latency / Cost Tiers ───────────────────────────────────────────────

DEFAULT_MODEL = "gemini-3.5-flash-lite"

MODEL_TIERS: dict[str, str] = {
    "fast": "gemini-3.5-flash-lite",
    "balanced": "gemini-4-hydrogen",
    "tactical": "gemini-4-neon",
    "max": "gemini-4-carbon",
}

MODEL_TO_TIER: dict[str, str] = {model_id: tier for tier, model_id in MODEL_TIERS.items()}
ALLOWED_MODEL_IDS: frozenset[str] = frozenset(MODEL_TIERS.values())


def resolve_model(
    requested: Optional[str] = None,
    tier: Optional[str] = None,
    default_model: Optional[str] = None,
) -> str:
    """Resolves a model ID or tier alias ('fast', 'balanced', 'tactical', 'max') against the allowlist."""
    candidate = (requested or "").strip()
    if not candidate and tier:
        tier_key = tier.strip().lower()
        if tier_key not in MODEL_TIERS:
            raise ValueError(f"Unknown model tier '{tier}'. Allowed tiers: {sorted(MODEL_TIERS.keys())}")
        candidate = MODEL_TIERS[tier_key]

    if candidate:
        lower_cand = candidate.lower()
        if lower_cand in MODEL_TIERS:
            return MODEL_TIERS[lower_cand]
        if candidate in ALLOWED_MODEL_IDS:
            return candidate
        raise ValueError(f"Unsupported or disallowed model '{candidate}'. Allowed: {sorted(ALLOWED_MODEL_IDS)}")

    fallback = (default_model or os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)).strip() or DEFAULT_MODEL
    if fallback not in ALLOWED_MODEL_IDS:
        return DEFAULT_MODEL
    return fallback


def get_model_tier(model_id: str) -> str:
    return MODEL_TO_TIER.get(model_id, "custom")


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
    resolved_model = resolve_model(default_model=active_model)
    return {
        "auth_enabled": is_auth_enabled(),
        "active_model": resolved_model,
        "active_tier": get_model_tier(resolved_model),
        "default_model": DEFAULT_MODEL,
        "model_tiers": dict(MODEL_TIERS),
        "allowed_commands": sorted(ALLOWED_DEVICE_COMMANDS),
        "high_impact_commands": sorted(HIGH_IMPACT_COMMANDS),
        "latin_script_enforcement": "strict_roman_urdu",
    }
