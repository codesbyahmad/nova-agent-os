"""N.O.V.A. Agent OS v5.0 watchdog entry point.

Delegates to ``scripts/nova_launcher.py watch`` so the one canonical launcher
owns interpreter resolution, stale-lock cleanup, health-gated startup and
rotating logs (``logs/startup-watchdog.log``, ``logs/hub.log``, ``logs/hud.log``).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
_SCRIPTS = ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import nova_launcher  # noqa: E402


# Backwards-compatible helpers (some external scripts/tests may import these).
PYTHON = nova_launcher.resolve_python()
PYTHONW = nova_launcher.resolve_python(windowless=True)
HUD = nova_launcher.HUD_SCRIPT
LOG_DIR = nova_launcher.log_dir()
LOCK_DIR = nova_launcher.runtime_dir()

rotate_crash_log = nova_launcher.rotate_log


def acquire_exclusive_lock(name: str):
    path = LOCK_DIR / f"{name}.lock"
    handle = path.open("a+", encoding="utf-8")
    try:
        handle.seek(0)
        handle.write(" " * 32)
        handle.flush()
        handle.seek(0)
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        handle.seek(0)
        handle.truncate()
        handle.write(str(nova_launcher.os.getpid()))
        handle.flush()
        return handle
    except OSError:
        handle.close()
        return None


def start_hidden(command: list[str], log_name: str):
    return nova_launcher._spawn(
        command,
        nova_launcher.HUB_DIR if "uvicorn" in command else ROOT,
        dict(nova_launcher.os.environ),
        nova_launcher.log_dir() / log_name,
    )


def main() -> int:
    return nova_launcher.main(["watch"])


if __name__ == "__main__":
    raise SystemExit(main())
