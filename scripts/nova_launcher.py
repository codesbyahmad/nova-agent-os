#!/usr/bin/env python3
"""Single reliable launcher for N.O.V.A. Agent OS v5.0 (Hub + HUD + optional browser).

Design goals
------------
* Starts the Neural Hub on ``127.0.0.1:8000`` (or ``--port`` / ``HUB_PORT``),
  polls ``/health`` until the Hub is actually serving, then starts the PyQt6
  Windows HUD with matching ``NOVA_HUB_WS`` / ``NOVA_HUB_HTTP`` endpoints.
* Uses the NEW repository's venv when present, then the legacy interpreter
  path only as an installed-dependencies fallback, never the legacy repo files.
  All runtime files (logs, locks, PIDs, screenshots) live under THIS repo.
* Detects stale lock/PID files safely (never removes a lock held by a live
  process) and refuses to fight a foreign process squatting on the Hub port.
* Browser launches only when explicitly requested (``--browser`` or
  ``NOVA_OPEN_BROWSER=1``).
* ``watch`` mode is the detached supervisor used by ``startup_watchdog.py``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import logging.handlers
import msvcrt
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = ROOT / "hub"
HUD_SCRIPT = ROOT / "spoke_windows" / "nova_hud.py"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
LEGACY_PYTHON = Path.home() / "nova_agent_os" / "hub" / "venv" / "Scripts" / "python.exe"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)

_LOG_MAX_BYTES = 2 * 1024 * 1024


def runtime_dir() -> Path:
    path = Path(os.environ.get("NOVA_RUNTIME_DIR") or (ROOT / "runtime"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_dir() -> Path:
    path = Path(os.environ.get("NOVA_LOG_DIR") or (ROOT / "logs"))
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# Environment + interpreter resolution
# ---------------------------------------------------------------------------
def read_env_file(path: Path) -> dict[str, str]:
    """Minimal .env parser (no external dependency; ignores missing files)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def merged_env(extra_file: Optional[Path] = None) -> dict[str, str]:
    """hub/.env defaults + real process environment (process env wins)."""
    merged = read_env_file(ROOT / "hub" / ".env")
    if extra_file is not None:
        merged.update(read_env_file(extra_file))
    merged.update(os.environ)
    return merged


def resolve_python(windowless: bool = False) -> Path:
    """Pick the best interpreter for NEW repo scripts.

    Order: ``NOVA_PYTHON`` -> NEW ``hub/venv`` -> NEW ``venv`` -> legacy venv
    interpreter -> current interpreter.  Only the interpreter binary is borrowed
    from the legacy environment; its repository files are never touched.
    """
    candidates: list[Path] = []
    explicit = os.environ.get("NOVA_PYTHONW" if windowless else "NOVA_PYTHON", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    if os.name == "nt":
        candidates.append(ROOT / "hub" / "venv" / "Scripts" / ("pythonw.exe" if windowless else "python.exe"))
        candidates.append(ROOT / "venv" / "Scripts" / ("pythonw.exe" if windowless else "python.exe"))
        legacy = Path(os.environ.get("NOVA_LEGACY_PYTHON") or LEGACY_PYTHON)
        if windowless:
            legacy = legacy.with_name("pythonw.exe")
        candidates.append(legacy)
    else:
        candidates.append(ROOT / "hub" / "venv" / "bin" / "python")
        candidates.append(ROOT / "venv" / "bin" / "python")
    candidates.append(Path(sys.executable))
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return Path(sys.executable)


def configure_defaults(host: str, port: int, env: dict[str, str], *, explicit_port: bool = False) -> dict[str, str]:
    """Create the child-process environment with consistent Hub/HUD endpoints."""
    child = dict(env)
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    child["HUB_HOST"] = host
    child["HUB_PORT"] = str(port)
    child["NOVA_HUB_HTTP"] = f"http://{probe_host}:{port}"
    child["NOVA_HUB_WS"] = f"ws://{probe_host}:{port}/ws/audio?platform=windows"
    child["PYTHONUNBUFFERED"] = "1"
    child.setdefault("PYTHONIOENCODING", "utf-8")
    child.setdefault("NO_PROXY", "127.0.0.1,localhost")
    child.setdefault("no_proxy", "127.0.0.1,localhost")
    child.setdefault("NOVA_RUNTIME_DIR", str(runtime_dir()))
    return child


# ---------------------------------------------------------------------------
# Locks / PIDs / logs
# ---------------------------------------------------------------------------
def _lock_file_paths() -> list[Path]:
    rdir = runtime_dir()
    return [rdir / "hub.lock", rdir / "hud.lock", rdir / "watchdog.lock"]


def _lock_is_held(path: Path) -> bool:
    if not path.exists():
        return False
    handle = None
    try:
        handle = path.open("r+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        with contextlib.suppress(OSError):
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return False
    except OSError:
        return False
    finally:
        if handle is not None:
            with contextlib.suppress(OSError):
                handle.close()


def cleanup_stale_locks() -> list[str]:
    """Remove lock files that are not currently held by a live process."""
    removed: list[str] = []
    for lock_path in _lock_file_paths():
        if not lock_path.exists():
            continue
        if _lock_is_held(lock_path):
            continue
        try:
            lock_path.unlink()
            removed.append(lock_path.name)
        except OSError:
            pass
    return removed


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def pid_alive(pid: Any) -> bool:
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_int)
            if not handle:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(handle)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid_int, 0)
        return True
    except OSError:
        return False


def terminate_pid(pid: Any, timeout: float = 6.0) -> bool:
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0 or pid_int == os.getpid() or not pid_alive(pid_int):
        return False
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid_int), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=10,
                check=False,
            )
        else:
            os.kill(pid_int, signal.SIGTERM)
    except Exception:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid_int):
            return True
        time.sleep(0.15)
    return not pid_alive(pid_int)


def rotate_log(log_path: Path, max_bytes: int = _LOG_MAX_BYTES, backups: int = 3) -> None:
    if not log_path.exists():
        return
    try:
        if log_path.stat().st_size < max_bytes:
            return
        for index in range(backups, 0, -1):
            src = log_path.with_name(log_path.name + f".{index}")
            dst = log_path.with_name(log_path.name + f".{index + 1}")
            if src.exists():
                if dst.exists():
                    dst.unlink()
                src.replace(dst)
        first = log_path.with_name(log_path.name + ".1")
        if first.exists():
            first.unlink()
        log_path.replace(first)
    except OSError:
        pass


def _tail(path: Path, lines: int = 14) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Network probes
# ---------------------------------------------------------------------------
def probe_host_for(host: str) -> str:
    return "127.0.0.1" if host in ("0.0.0.0", "::", "", "localhost") else host


def port_in_use(host: str, port: int, timeout: float = 0.45) -> bool:
    try:
        with socket.create_connection((probe_host_for(host), int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def probe_health(host: str, port: int, timeout: float = 1.5) -> Optional[dict[str, Any]]:
    url = f"http://{probe_host_for(host)}:{int(port)}/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            if response.status != 200:
                return None
            data = json.loads(response.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def _looks_like_nova_health(health: Optional[dict[str, Any]]) -> bool:
    return bool(
        health
        and str(health.get("status", "")).lower() == "online"
        and "N.O.V.A." in str(health.get("system", ""))
    )


def _same_instance_root(health: dict[str, Any]) -> bool:
    root = health.get("instance_root")
    if not root:
        return False
    try:
        return Path(str(root)).resolve() == ROOT.resolve()
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Process management
# ---------------------------------------------------------------------------
def _pid_file(name: str) -> Path:
    return runtime_dir() / f"{name}.pid"


def read_pid_file(name: str) -> Optional[dict[str, Any]]:
    return _read_json(_pid_file(name))


def _clear_pid_file(name: str) -> None:
    with contextlib.suppress(OSError):
        _pid_file(name).unlink()


def _spawn(command: list[str], cwd: Path, env: dict[str, str], log_path: Path, *, foreground: bool = False) -> subprocess.Popen:
    if foreground:
        return subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
        )
    logs = log_dir()
    logs.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    rotate_log(log_path)
    handle = log_path.open("ab", buffering=0)
    try:
        return subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            close_fds=True,
            creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
        )
    finally:
        handle.close()


def start_hub(host: str, port: int, env: dict[str, str], *, foreground: bool = False) -> subprocess.Popen:
    python = resolve_python()
    command = [
        str(python),
        "-u",
        "-m",
        "uvicorn",
        "main:app",
        "--host",
        host,
        "--port",
        str(port),
    ]
    log_path = log_dir() / "hub.log"
    return _spawn(command, HUB_DIR, env, log_path, foreground=foreground)


def wait_for_health(
    host: str,
    port: int,
    *,
    timeout: float = 35.0,
    process: Optional[subprocess.Popen] = None,
    poll: float = 0.3,
) -> Optional[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            return None
        health = probe_health(host, port, timeout=1.2)
        if _looks_like_nova_health(health):
            return health
        time.sleep(poll)
    return None


def start_hud(env: dict[str, str], hub_host: str, hub_port: int) -> subprocess.Popen:
    python = resolve_python()
    log_path = log_dir() / "hud.log"
    hud_env = dict(env)
    hud_env["NOVA_HUB_HTTP"] = f"http://{probe_host_for(hub_host)}:{hub_port}"
    hud_env["NOVA_HUB_WS"] = f"ws://{probe_host_for(hub_host)}:{hub_port}/ws/audio?platform=windows"
    command = [str(python), "-u", str(HUD_SCRIPT)]
    return _spawn(command, ROOT, hud_env, log_path)


def wait_for_hud_registration(
    host: str,
    port: int,
    hud_pid: int,
    *,
    timeout: float = 12.0,
    poll: float = 0.35,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(hud_pid):
            return False
        health = probe_health(host, port, timeout=1.0)
        if health and int(health.get("connected_spokes") or 0) >= 1:
            return True
        time.sleep(poll)
    return False


def _open_browser(hub_host: str, hub_port: int, token: str) -> None:
    url = f"http://{probe_host_for(hub_host)}:{hub_port}/"
    # Hash fragment avoids putting the secret in server logs; app.js consumes it.
    if token:
        url += f"#token={urllib.parse.quote(token, safe='')}"
    with contextlib.suppress(Exception):
        webbrowser.open(url, new=2)


def resolve_host_port(args: argparse.Namespace, env: dict[str, str]) -> tuple[str, int, bool]:
    host = (getattr(args, "host", None) or env.get("HUB_HOST") or DEFAULT_HOST).strip() or DEFAULT_HOST
    explicit_port = getattr(args, "port", None) is not None
    if explicit_port:
        port = int(args.port)
    else:
        raw_port = (env.get("HUB_PORT") or str(DEFAULT_PORT)).strip()
        try:
            port = int(raw_port)
        except ValueError:
            port = DEFAULT_PORT
    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid HUB_PORT: {port}")
    return host, port, explicit_port


def _print_status(host: str, port: int, health: Optional[dict[str, Any]], hud_info: Optional[dict[str, Any]] = None, hud_registered: Optional[bool] = None) -> None:
    url = f"http://{probe_host_for(host)}:{port}"
    if _looks_like_nova_health(health):
        print(
            f"NOVA Hub: ONLINE {url} (pid {health.get('pid', '?')}, model {health.get('model', '?')})"
        )
    else:
        print(f"NOVA Hub: OFFLINE {url}")
    if hud_info is not None:
        pid = hud_info.get("pid")
        if pid_alive(pid):
            suffix = ""
            if hud_registered is not None:
                suffix = " (registered)" if hud_registered else " (connecting)"
            print(f"NOVA HUD: RUNNING pid {pid}{suffix}")
        else:
            print("NOVA HUD: NOT RUNNING")
    elif health and _looks_like_nova_health(health):
        hud_info = read_pid_file("hud")
        if hud_info and pid_alive(hud_info.get("pid")):
            print(f"NOVA HUD: RUNNING pid {hud_info.get('pid')}")
        else:
            print("NOVA HUD: NOT RUNNING")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def cmd_start(args: argparse.Namespace) -> int:
    env = merged_env()
    host, port, explicit_port = resolve_host_port(args, env)
    token = (env.get("NOVA_ACCESS_TOKEN") or "").strip()
    env = configure_defaults(host, port, env, explicit_port=explicit_port)

    removed_locks = cleanup_stale_locks()
    if getattr(args, "verbose", False) and removed_locks:
        print("Removed stale locks: " + ", ".join(removed_locks))

    hub_process: Optional[subprocess.Popen] = None
    reused = False
    health: Optional[dict[str, Any]] = None

    if port_in_use(host, port):
        health = probe_health(host, port)
        if _looks_like_nova_health(health):
            if not _same_instance_root(health):
                other_root = health.get("instance_root", "unknown repository")
                print(
                    f"ERROR: Port {port} is already serving a N.O.V.A. Hub from {other_root}.\n"
                    f"       Stop that process or start this repository with --port {port + 1}.",
                    file=sys.stderr,
                )
                return 2
            reused = True
            print(f"NOVA Hub already running on {probe_host_for(host)}:{port} (pid {health.get('pid', '?')}); reusing.")
        else:
            print(
                f"ERROR: Port {port} is already in use by another service ({probe_host_for(host)}).\n"
                f"       Free the port or start with --port <other> (for example --port {port + 1}).",
                file=sys.stderr,
            )
            return 2
    else:
        try:
            hub_process = start_hub(host, port, env, foreground=bool(getattr(args, "foreground", False)))
        except Exception as exc:
            print(f"ERROR: Failed to start Neural Hub: {exc}", file=sys.stderr)
            return 1
        _atomic_write_json(
            _pid_file("hub"),
            {
                "pid": hub_process.pid,
                "host": host,
                "port": port,
                "python": str(resolve_python()),
                "started_at": int(time.time()),
            },
        )
        timeout = float(getattr(args, "timeout", None) or 35.0)
        health = wait_for_health(host, port, timeout=timeout, process=hub_process)
        if health is None:
            print(f"ERROR: Neural Hub did not become healthy on {probe_host_for(host)}:{port} within {timeout:.0f}s.", file=sys.stderr)
            tail = _tail(log_dir() / "hub.log")
            if tail:
                print("---- logs/hub.log (tail) ----", file=sys.stderr)
                print(tail, file=sys.stderr)
            if hub_process.poll() is None:
                terminate_pid(hub_process.pid)
            _clear_pid_file("hub")
            return 1

    hud_info: Optional[dict[str, Any]] = None
    hud_registered: Optional[bool] = None
    start_hud_enabled = not getattr(args, "no_hud", False)
    if start_hud_enabled:
        existing_hud = read_pid_file("hud")
        if existing_hud and pid_alive(existing_hud.get("pid")):
            hud_info = existing_hud
            hud_registered = True
        else:
            cleanup_stale_locks()
            try:
                hud_process = start_hud(env, host, port)
            except Exception as exc:
                print(f"ERROR: Failed to start N.O.V.A. HUD: {exc}", file=sys.stderr)
                return 1
            hud_info = {
                "pid": hud_process.pid,
                "hub_http": f"http://{probe_host_for(host)}:{port}",
                "started_at": int(time.time()),
            }
            _atomic_write_json(_pid_file("hud"), hud_info)
            hud_registered = wait_for_hud_registration(
                host,
                port,
                hud_process.pid,
                timeout=float(getattr(args, "hud_timeout", None) or 14.0),
            )
            if hud_process.poll() is not None:
                print("ERROR: N.O.V.A. HUD exited immediately.", file=sys.stderr)
                tail = _tail(log_dir() / "hud.log")
                if tail:
                    print("---- logs/hud.log (tail) ----", file=sys.stderr)
                    print(tail, file=sys.stderr)
                _clear_pid_file("hud")
                return 1

    _print_status(host, port, health, hud_info, hud_registered)

    force_browser = bool(getattr(args, "browser", False))
    if getattr(args, "no_browser", False):
        force_browser = False
    elif not force_browser:
        force_browser = str(env.get("NOVA_OPEN_BROWSER", "")).strip().lower() in {"1", "true", "yes", "on"}
    if force_browser:
        _open_browser(host, port, token)
        print(f"Command Deck: {probe_host_for(host)}:{port} (browser requested)")

    if getattr(args, "foreground", False) and hub_process is not None:
        try:
            return hub_process.wait()
        except KeyboardInterrupt:
            terminate_pid(hub_process.pid)
            return 0
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    del args
    stopped: list[str] = []
    # HUD first, then Hub.
    hud_info = read_pid_file("hud")
    if hud_info and pid_alive(hud_info.get("pid")):
        if terminate_pid(hud_info.get("pid")):
            stopped.append(f"hud:{hud_info.get('pid')}")
    _clear_pid_file("hud")

    hub_info = read_pid_file("hub")
    hub_pid = hub_info.get("pid") if hub_info else None
    if not (hub_pid and pid_alive(hub_pid)):
        health = probe_health(DEFAULT_HOST, int(os.environ.get("HUB_PORT", DEFAULT_PORT) or DEFAULT_PORT), timeout=1.0)
        if _looks_like_nova_health(health) and _same_instance_root(health):
            hub_pid = health.get("pid")
    if hub_pid and pid_alive(hub_pid):
        if terminate_pid(hub_pid):
            stopped.append(f"hub:{hub_pid}")
    _clear_pid_file("hub")

    # Give Windows a moment to release inherited lock handles, then clean stale.
    time.sleep(0.25)
    removed = cleanup_stale_locks()
    if stopped:
        print("Stopped: " + ", ".join(stopped))
    else:
        print("N.O.V.A.: nothing was running.")
    if removed:
        print("Cleaned stale locks: " + ", ".join(removed))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    env = merged_env()
    host, port, _ = resolve_host_port(args, env)
    health = probe_health(host, port)
    hud_info = read_pid_file("hud")
    hud_registered = None
    if hud_info and pid_alive(hud_info.get("pid")):
        hud_registered = bool(health and int(health.get("connected_spokes") or 0) >= 1)
    _print_status(host, port, health, hud_info, hud_registered)
    if health and _looks_like_nova_health(health):
        print(
            "Health: "
            + json.dumps(
                {
                    "model": health.get("model"),
                    "auth_enabled": (health.get("policy") or {}).get("auth_enabled"),
                    "connected_spokes": health.get("connected_spokes"),
                    "pid": health.get("pid"),
                }
            )
        )
        return 0
    return 1


def cmd_restart(args: argparse.Namespace) -> int:
    cmd_stop(args)
    return cmd_start(args)


def _rotating_logger() -> logging.Logger:
    logger = logging.getLogger("nova-watchdog")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.handlers.RotatingFileHandler(
            log_dir() / "startup-watchdog.log",
            maxBytes=_LOG_MAX_BYTES,
            backupCount=5,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return logger


def _acquire_watchdog_lock() -> Optional[Any]:
    handle = (runtime_dir() / "watchdog.lock").open("a+", encoding="utf-8")
    try:
        handle.seek(0)
        handle.write(" " * 32)
        handle.flush()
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


def cmd_watch(args: argparse.Namespace) -> int:
    """Supervisor loop: keep Hub healthy, then keep HUD alive (rotating logs)."""
    logger = _rotating_logger()
    lock = _acquire_watchdog_lock()
    if lock is None:
        logger.warning("Another N.O.V.A. watchdog is already running")
        return 0

    env = merged_env()
    host, port, _ = resolve_host_port(args, env)
    env = configure_defaults(host, port, env)
    logger.info("Watchdog starting (host=%s port=%s root=%s)", host, port, ROOT)

    hub_proc: Optional[subprocess.Popen] = None
    hud_proc: Optional[subprocess.Popen] = None
    hub_backoff = 2.0
    hud_backoff = 3.0
    last_hub_state = ""
    last_hud_state = ""

    try:
        while True:
            health = probe_health(host, port, timeout=1.0)
            hub_ok = _looks_like_nova_health(health) and _same_instance_root(health)
            if not hub_ok:
                if port_in_use(host, port):
                    if last_hub_state != "foreign":
                        logger.warning("Port %s:%s is occupied by a foreign service; not starting Hub", host, port)
                        last_hub_state = "foreign"
                    time.sleep(2.0)
                    continue
                if hub_proc is None or hub_proc.poll() is not None:
                    cleanup_stale_locks()
                    try:
                        hub_proc = start_hub(host, port, env)
                        _atomic_write_json(
                            _pid_file("hub"),
                            {"pid": hub_proc.pid, "host": host, "port": port, "started_at": int(time.time())},
                        )
                        logger.info("Started Hub pid=%s", hub_proc.pid)
                        hub_backoff = 2.0
                    except Exception:
                        logger.exception("Failed to start Neural Hub")
                        time.sleep(hub_backoff)
                        hub_backoff = min(hub_backoff * 2, 60.0)
                        continue
                health = wait_for_health(host, port, timeout=20.0, process=hub_proc)
                if health is None:
                    logger.warning("Hub health check timed out; retrying in %.0fs", hub_backoff)
                    if hub_proc is not None and hub_proc.poll() is not None:
                        _clear_pid_file("hub")
                        hub_proc = None
                    time.sleep(hub_backoff)
                    hub_backoff = min(hub_backoff * 2, 60.0)
                    continue
                logger.info("Hub healthy pid=%s", health.get("pid"))
                last_hub_state = ""

            if last_hub_state != "online":
                logger.info("Hub online on %s:%s", probe_host_for(host), port)
                last_hub_state = "online"

            hud_info = read_pid_file("hud")
            hud_alive = bool(hud_info and pid_alive(hud_info.get("pid")))
            if hud_proc is not None and hud_proc.poll() is not None:
                hud_alive = False
            if not hud_alive:
                if not (hud_info and pid_alive(hud_info.get("pid"))):
                    cleanup_stale_locks()
                try:
                    hud_proc = start_hud(env, host, port)
                    _atomic_write_json(
                        _pid_file("hud"),
                        {
                            "pid": hud_proc.pid,
                            "hub_http": f"http://{probe_host_for(host)}:{port}",
                            "started_at": int(time.time()),
                        },
                    )
                    logger.info("Started HUD pid=%s", hud_proc.pid)
                    hud_backoff = 3.0
                except Exception:
                    logger.exception("Failed to start HUD")
                    time.sleep(hud_backoff)
                    hud_backoff = min(hud_backoff * 2, 60.0)
                    continue
            if last_hud_state != "running":
                logger.info("HUD running pid=%s", hud_info.get("pid") if hud_info and hud_alive else (hud_proc.pid if hud_proc else "?"))
                last_hud_state = "running"
            # If the HUD exits unexpectedly, reset state so it is restarted.
            if hud_proc is not None and hud_proc.poll() is not None:
                logger.warning("HUD exited with code %s; will restart", hud_proc.returncode)
                last_hud_state = ""
                _clear_pid_file("hud")
                time.sleep(hud_backoff)
                continue
            time.sleep(1.5)
    except KeyboardInterrupt:
        logger.info("Watchdog interrupted; shutting down managed processes")
        for proc in (hud_proc, hub_proc):
            if proc is not None and proc.poll() is None:
                terminate_pid(proc.pid)
        return 0
    finally:
        with contextlib.suppress(Exception):
            lock.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="N.O.V.A. Agent OS launcher (Hub + HUD)")
    parser.add_argument("command", nargs="?", default="start", choices=["start", "stop", "status", "restart", "watch"])
    parser.add_argument("--port", type=int, default=None, help="Hub port (default: HUB_PORT or 8000)")
    parser.add_argument("--host", default=None, help="Hub bind address (default: HUB_HOST or 127.0.0.1)")
    parser.add_argument("--no-hud", action="store_true", help="Start Hub only (skip PyQt6 HUD)")
    parser.add_argument("--browser", action="store_true", help="Open Command Deck in default browser")
    parser.add_argument("--no-browser", action="store_true", help="Never open a browser (overrides env)")
    parser.add_argument("--foreground", action="store_true", help="Keep Hub attached to this console")
    parser.add_argument("--timeout", type=float, default=35.0, help="Hub health wait timeout in seconds")
    parser.add_argument("--hud-timeout", type=float, default=14.0, help="HUD registration wait timeout in seconds")
    parser.add_argument("--verbose", action="store_true", help="Print extra launcher diagnostics")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "start": cmd_start,
        "stop": cmd_stop,
        "status": cmd_status,
        "restart": cmd_restart,
        "watch": cmd_watch,
    }
    return int(dispatch[args.command](args))


if __name__ == "__main__":
    raise SystemExit(main())
