import re
from typing import Any
from pathlib import Path


SENSITIVE_FIELD_NAMES = {
    "password", "passwd", "secret", "cookie", "session_token",
    "sessiontoken", "access_token", "refresh_token", "api_key",
    "auth_token", "cnic",
}


OTP_PATTERN = re.compile(r"(?i)\b(?:otp|password|pin)\s*[:=]?\s*\d{4,8}\b")
CARD_PATTERN = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
CNIC_PATTERN = re.compile(r"\b\d{5}-\d{7}-\d\b")
BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]+=*")
PASSWORD_PATTERN = re.compile(r"(?i)\b(?:password|passwd|secret)\s*[:=]\s*\S+")


def redact_sensitive_info(text: str) -> str:
    if not isinstance(text, str):
        return ""
    redacted = OTP_PATTERN.sub("[REDACTED OTP]", text)
    redacted = BEARER_PATTERN.sub("Bearer [REDACTED]", redacted)
    redacted = PASSWORD_PATTERN.sub("[REDACTED CREDENTIAL]", redacted)
    # CNIC must run before CARD: a CNIC (5+7+1 digits) also matches the
    # generic card-number pattern, so apply the more specific rule first.
    redacted = CNIC_PATTERN.sub("[REDACTED ID]", redacted)
    redacted = CARD_PATTERN.sub("[REDACTED CARD]", redacted)
    return redacted


def strip_sensitive_fields(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).strip().lower()
            if normalized in SENSITIVE_FIELD_NAMES or normalized.endswith("_token"):
                continue
            cleaned[str(key)] = strip_sensitive_fields(item)
        return cleaned
    if isinstance(value, list):
        return [strip_sensitive_fields(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_info(value)
    return value


def strip_credentials_from_payload(payload: Any) -> Any:
    """Return a credential-free copy of an API payload."""
    return strip_sensitive_fields(payload)


def purge_persisted_data() -> None:
    hub_dir = Path(__file__).resolve().parent.parent
    names = (
        "nova_tasks.json",
        "nova_alerts.json",
        "nova_actions.json",
        "nova_learning.json",
        "nova_slate.json",
    )
    for name in names:
        path = hub_dir / name
        if path.exists():
            path.unlink()
