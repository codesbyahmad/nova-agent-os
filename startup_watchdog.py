import subprocess
import time
import os
import logging
import logging.handlers
import msvcrt
from typing import IO
from pathlib import Path


ROOT = Path(__file__).resolve().parent
HUB_DIR = ROOT / "hub"
PYTHON = HUB_DIR / "venv" / "Scripts" / "python.exe"
PYTHONW = HUB_DIR / "venv" / "Scripts" / "pythonw.exe"
HUD = ROOT / "spoke_windows" / "nova_hud.py"
LOG_DIR = ROOT / "logs"
LOCK_DIR = ROOT / "runtime"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOCK_DIR.mkdir(parents=True, exist_ok=True)


def configure_logging() -> logging.Logger:
    logger = logging.getLogger("nova-watchdog")
    logger.setLevel(logging.INFO)
    handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "startup-watchdog.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


logger = configure_logging()
watchdog_lock: IO[str] | None = None


def rotate_crash_log(log_path: Path) -> None:
    if not log_path.exists():
        return
    try:
        if log_path.stat().st_size < 2 * 1024 * 1024:
            return
        for index in range(4, 0, -1):
            source = log_path.with_suffix(log_path.suffix + f".{index}")
            target = log_path.with_suffix(log_path.suffix + f".{index + 1}")
            if source.exists():
                if target.exists():
                    target.unlink()
                source.replace(target)
        backup = log_path.with_suffix(log_path.suffix + ".1")
        if backup.exists():
            backup.unlink()
        log_path.replace(backup)
    except OSError:
        logger.exception("Could not rotate service log")


def acquire_exclusive_lock(name: str) -> IO[str] | None:
    handle = (LOCK_DIR / f"{name}.lock").open("a+", encoding="utf-8")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        return handle
    except OSError:
        handle.close()
        return None


def start_hidden(command: list[str], log_name: str) -> subprocess.Popen:
    log_path = LOG_DIR / log_name
    rotate_crash_log(log_path)
    log_handle = log_path.open("ab", buffering=0)
    process = subprocess.Popen(
        command,
        cwd=str(HUB_DIR if command[0] == str(PYTHON) else ROOT),
        stdin=subprocess.DEVNULL,
        stdout=log_handle,
        stderr=log_handle,
        close_fds=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    log_handle.close()
    return process


def main() -> None:
    global watchdog_lock
    watchdog_lock = acquire_exclusive_lock("watchdog")
    if watchdog_lock is None:
        logger.warning("Another N.O.V.A. watchdog is already running")
        return

    hub_process: subprocess.Popen | None = None
    hud_process: subprocess.Popen | None = None
    hub_backoff = 5.0
    hud_backoff = 10.0

    while True:
        if hub_process is None or hub_process.poll() is not None:
            try:
                hub_process = start_hidden([
                    str(PYTHON),
                    "-u",
                    "-m",
                    "uvicorn",
                    "main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8000",
                ], "hub.log")
                hub_backoff = 5.0
            except Exception:
                logger.exception("Failed to start Neural Hub")
                time.sleep(hub_backoff)
                hub_backoff = min(hub_backoff * 2, 60.0)

        time.sleep(hub_backoff)

        if hud_process is None or hud_process.poll() is not None:
            try:
                hud_process = start_hidden([
                    str(PYTHONW),
                    "-u",
                    str(HUD),
                ], "hud.log")
                hud_backoff = 10.0
            except Exception:
                logger.exception("Failed to start Windows HUD")
                time.sleep(hud_backoff)
                hud_backoff = min(hud_backoff * 2, 60.0)

        time.sleep(hud_backoff)


if __name__ == "__main__":
    main()
