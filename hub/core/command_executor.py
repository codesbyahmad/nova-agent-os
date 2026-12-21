"""Single choke point for ALL N.O.V.A. device / OS command execution.

Every execution path (Hub mesh dispatch, REST dispatch endpoint, Windows spoke,
PyQt HUD local buttons) must go through :func:`execute_device_command`.

Enforced invariants
-------------------
1. The command must be a string matching ``^[a-z][a-z0-9_]{0,31}$`` after
   lower-casing/trimming (no shell metacharacters, spaces, paths or newlines).
2. The command must be in ``policy.ALLOWED_DEVICE_COMMANDS``.
3. High-impact / destructive commands (``policy.HIGH_IMPACT_COMMANDS``) are
   HELD unless the caller passes the literal boolean ``confirmed=True``.
4. ``args`` must be a small flat mapping of scalar values (no nested payloads,
   no control characters).
5. Execution only reaches a fixed, code-defined backend handler per command;
   there is no ``eval``/``exec``/``subprocess(shell=True)`` anywhere.

This module intentionally imports only stdlib + ``core.policy`` so the PyQt HUD
and the standalone Windows spoke can use it without loading any AI SDK.
"""

from __future__ import annotations

import math
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from .policy import (
    ALLOWED_DEVICE_COMMANDS,
    HIGH_IMPACT_COMMANDS,
    evaluate_device_command,
)


_COMMAND_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_ARG_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

MAX_COMMAND_LENGTH = 32
MAX_ARG_COUNT = 8
MAX_ARG_STR_LEN = 128

# Destructive / disruptive commands that always require explicit confirmation.
DESTRUCTIVE_COMMANDS: frozenset[str] = HIGH_IMPACT_COMMANDS


class CommandBackend(Protocol):
    """OS-specific executor for already-policy-approved commands."""

    def execute(self, command: str, args: dict[str, Any]) -> str: ...


class NullBackend:
    """Safe no-op backend used on non-Windows hosts and in tests."""

    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []

    def execute(self, command: str, args: dict[str, Any]) -> str:
        self.executed.append((command, dict(args)))
        return f"Simulated '{command}' (no OS backend on this host)"


class WindowsCommandBackend:
    """Native Win32 hardware control using fixed virtual-key codes only."""

    VK_VOLUME_MUTE = 0xAD
    VK_VOLUME_DOWN = 0xAE
    VK_VOLUME_UP = 0xAF
    VK_MEDIA_PLAY_PAUSE = 0xB3
    VK_LWIN = 0x5B
    VK_D = 0x44
    KEYEVENTF_KEYUP = 0x0002

    @staticmethod
    def _tap_vk(vk_code: int, repeat: int = 1) -> None:
        import ctypes

        user32 = ctypes.windll.user32
        for _ in range(repeat):
            user32.keybd_event(vk_code, 0, 0, 0)
            user32.keybd_event(vk_code, 0, WindowsCommandBackend.KEYEVENTF_KEYUP, 0)

    def execute(self, command: str, args: dict[str, Any]) -> str:
        del args
        if sys.platform != "win32":
            return f"Ignored '{command}' (non-Windows host)"

        import ctypes

        if command == "volume_up":
            self._tap_vk(self.VK_VOLUME_UP, repeat=4)
            return "System volume increased (+8%)"
        if command == "volume_down":
            self._tap_vk(self.VK_VOLUME_DOWN, repeat=4)
            return "System volume decreased (-8%)"
        if command == "mute":
            self._tap_vk(self.VK_VOLUME_MUTE, repeat=1)
            return "System audio mute toggled"
        if command == "play_pause":
            self._tap_vk(self.VK_MEDIA_PLAY_PAUSE, repeat=1)
            return "Media play/pause toggled"
        if command == "go_home":
            user32 = ctypes.windll.user32
            user32.keybd_event(self.VK_LWIN, 0, 0, 0)
            user32.keybd_event(self.VK_D, 0, 0, 0)
            user32.keybd_event(self.VK_D, 0, self.KEYEVENTF_KEYUP, 0)
            user32.keybd_event(self.VK_LWIN, 0, self.KEYEVENTF_KEYUP, 0)
            return "Minimized to Windows Desktop (Win+D)"
        if command == "lock_screen":
            ctypes.windll.user32.LockWorkStation()
            return "Workstation locked"
        if command == "flash_alert":
            print("\a[ALERT] VISUAL / AUDIO ALERT TRIGGERED BY HUB!")
            return "Visual/bell alert triggered"
        if command == "open_settings":
            # Fixed URI only — never built from user input.
            os.startfile("ms-settings:")  # type: ignore[attr-defined]
            return "Windows Settings opened"
        if command == "take_note":
            return "Note acknowledgement recorded (no shell execution)"
        return f"Command acknowledged: {command}"


def default_backend() -> CommandBackend:
    if sys.platform == "win32":
        return WindowsCommandBackend()
    return NullBackend()


def validate_command_args(args: Any) -> dict[str, Any]:
    """Validate and return a sanitized flat args mapping (raises ValueError)."""
    if args is None:
        return {}
    if not isinstance(args, dict):
        raise ValueError("args must be a JSON object")
    if len(args) > MAX_ARG_COUNT:
        raise ValueError(f"too many args (max {MAX_ARG_COUNT})")
    clean: dict[str, Any] = {}
    for key, value in args.items():
        if not isinstance(key, str) or not _ARG_KEY_RE.match(key):
            raise ValueError(f"invalid arg key {key!r}")
        if value is None or isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, int):
            clean[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"arg '{key}' must be finite")
            clean[key] = value
        elif isinstance(value, str):
            if len(value) > MAX_ARG_STR_LEN:
                raise ValueError(f"arg '{key}' too long (max {MAX_ARG_STR_LEN})")
            if _CONTROL_CHARS_RE.search(value):
                raise ValueError(f"arg '{key}' contains control characters")
            clean[key] = value
        else:
            raise ValueError(f"arg '{key}' has unsupported type {type(value).__name__}")
    return clean


@dataclass(frozen=True)
class CommandExecutionResult:
    command: str
    allowed: bool
    requires_confirmation: bool
    approved: bool
    executed: bool
    reason: str
    detail: str
    args: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "allowed": self.allowed,
            "requires_confirmation": self.requires_confirmation,
            "approved": self.approved,
            "executed": self.executed,
            "reason": self.reason,
            "detail": self.detail,
            "args": dict(self.args),
        }


def execute_device_command(
    command: Any,
    *,
    confirmed: bool = False,
    args: Optional[dict[str, Any]] = None,
    backend: Optional[CommandBackend] = None,
) -> CommandExecutionResult:
    """THE single execution choke point for device/OS commands.

    Only the literal boolean ``confirmed=True`` unlocks high-impact commands.
    """
    if not isinstance(command, str):
        return CommandExecutionResult(
            command=str(command)[:40],
            allowed=False,
            requires_confirmation=False,
            approved=False,
            executed=False,
            reason="invalid_command_type",
            detail="Command must be a string",
        )

    raw = command.strip()
    normalized = raw.lower()
    if not raw or len(raw) > MAX_COMMAND_LENGTH or not _COMMAND_RE.match(normalized):
        return CommandExecutionResult(
            command=raw[:40],
            allowed=False,
            requires_confirmation=False,
            approved=False,
            executed=False,
            reason="invalid_command_format",
            detail="Blocked malformed command",
        )

    confirmed_flag = confirmed is True
    decision = evaluate_device_command(normalized, confirmed=confirmed_flag)

    if not decision.allowed:
        return CommandExecutionResult(
            command=normalized,
            allowed=False,
            requires_confirmation=False,
            approved=False,
            executed=False,
            reason="command_not_allowlisted",
            detail=f"Blocked non-allowlisted command '{normalized}'",
        )

    if decision.command == "none":
        return CommandExecutionResult(
            command="none",
            allowed=True,
            requires_confirmation=False,
            approved=False,
            executed=False,
            reason="noop",
            detail="No-op",
        )

    if decision.requires_confirmation and not decision.approved:
        return CommandExecutionResult(
            command=normalized,
            allowed=True,
            requires_confirmation=True,
            approved=False,
            executed=False,
            reason="confirmation_required",
            detail=f"Held high-impact command '{normalized}' (requires explicit confirmation)",
        )

    try:
        clean_args = validate_command_args(args)
    except ValueError as exc:
        return CommandExecutionResult(
            command=normalized,
            allowed=True,
            requires_confirmation=decision.requires_confirmation,
            approved=False,
            executed=False,
            reason="invalid_args",
            detail=f"Blocked invalid command args: {exc}",
        )

    active_backend = backend if backend is not None else default_backend()
    try:
        detail = active_backend.execute(normalized, clean_args)
    except Exception as exc:  # never let a backend exception bypass reporting
        return CommandExecutionResult(
            command=normalized,
            allowed=True,
            requires_confirmation=decision.requires_confirmation,
            approved=True,
            executed=False,
            reason="backend_error",
            detail=f"Command backend failed: {type(exc).__name__}",
            args=clean_args,
        )

    return CommandExecutionResult(
        command=normalized,
        allowed=True,
        requires_confirmation=decision.requires_confirmation,
        approved=True,
        executed=True,
        reason="approved",
        detail=detail,
        args=clean_args,
    )


__all__ = [
    "ALLOWED_DEVICE_COMMANDS",
    "DESTRUCTIVE_COMMANDS",
    "HIGH_IMPACT_COMMANDS",
    "CommandBackend",
    "CommandExecutionResult",
    "NullBackend",
    "WindowsCommandBackend",
    "default_backend",
    "execute_device_command",
    "validate_command_args",
]
