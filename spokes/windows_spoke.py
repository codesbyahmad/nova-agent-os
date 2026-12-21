"""
N.O.V.A. Agent OS v5.0 — Windows Tactical Spoke Client
Connects to the N.O.V.A. Hyperion Hub over WebSocket with automatic exponential
reconnect backoff, streams live microphone audio, and executes policy-allowlisted
Windows OS device commands with confirmation awareness for high-impact actions.
"""

import argparse
import asyncio
import contextlib
import ctypes
import json
import os
import subprocess
import sys
from typing import Optional

import websockets

try:
    import sounddevice as sd
except Exception:
    sd = None


# Win32 Virtual Key codes for native hardware control
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_PLAY_PAUSE = 0xB3
VK_LWIN = 0x5B
VK_D = 0x44
KEYEVENTF_KEYUP = 0x0002

ALLOWED_COMMANDS = frozenset(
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
HIGH_IMPACT_COMMANDS = frozenset({"lock_screen", "go_home", "flash_alert"})


def _tap_vk(vk_code: int, repeat: int = 1) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    for _ in range(repeat):
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)


def execute_windows_command(command: str, *, confirmed: bool = False) -> str:
    cmd = (command or "none").strip().lower()
    if cmd not in ALLOWED_COMMANDS:
        return f"Blocked non-allowlisted command '{cmd}'"
    if cmd == "none":
        return "No-op"
    if cmd in HIGH_IMPACT_COMMANDS and not confirmed:
        return f"Held high-impact command '{cmd}' (requires explicit confirmation)"

    if sys.platform != "win32":
        return f"Ignored '{cmd}' (non-Windows host)"

    if cmd == "volume_up":
        _tap_vk(VK_VOLUME_UP, repeat=4)
        return "System volume increased (+8%)"
    if cmd == "volume_down":
        _tap_vk(VK_VOLUME_DOWN, repeat=4)
        return "System volume decreased (-8%)"
    if cmd == "mute":
        _tap_vk(VK_VOLUME_MUTE, repeat=1)
        return "System audio mute toggled"
    if cmd == "play_pause":
        _tap_vk(VK_MEDIA_PLAY_PAUSE, repeat=1)
        return "Media play/pause toggled"
    if cmd == "go_home":
        user32 = ctypes.windll.user32
        user32.keybd_event(VK_LWIN, 0, 0, 0)
        user32.keybd_event(VK_D, 0, 0, 0)
        user32.keybd_event(VK_D, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, 0)
        return "Minimized to Windows Desktop (Win+D)"
    if cmd == "lock_screen":
        ctypes.windll.user32.LockWorkStation()
        return "Workstation locked"
    if cmd == "flash_alert":
        print("\a[ALERT] VISUAL / AUDIO ALERT TRIGGERED BY HUB!")
        return "Visual/bell alert triggered"
    return f"Command acknowledged: {cmd}"


def copy_to_clipboard(text: str) -> None:
    if sys.platform != "win32" or not text:
        return
    try:
        subprocess.run(["clip"], input=text.encode("utf-16le"), check=False)
    except Exception:
        pass


async def _run_session(url: str, name: str, enable_mic: bool, auto_confirm_hub: bool) -> None:
    async with websockets.connect(url, max_size=20 * 1024 * 1024, ping_interval=20, ping_timeout=20) as ws:
        hello = json.loads(await ws.recv())
        print(f"[ONLINE] Spoke ID: {hello.get('spoke_id')} | Active Model: {hello.get('model')}")
        print("[READY] Listening for policy-approved OS commands. Press ENTER to toggle mic capture (Ctrl+C to exit).\n")

        async def receiver():
            async for raw in ws:
                msg = json.loads(raw)
                mtype = msg.get("type")
                if mtype == "spoke_command":
                    cmd = msg.get("command", "none")
                    # Commands arriving via spoke_command have already cleared Hub policy gating.
                    outcome = execute_windows_command(cmd, confirmed=auto_confirm_hub)
                    print(f"[OS EXEC] {cmd.upper()} -> {outcome}")
                elif mtype == "command_confirmation_request":
                    cmd = msg.get("command", "unknown")
                    print(f"[POLICY HOLD] High-impact command '{cmd.upper()}' requires operator confirmation in HUD.")
                elif mtype == "hazard_alert":
                    print(f"\n[!!! HAZARD ALERT URGENCY {msg.get('urgency_score')}/100 !!!] {msg.get('summary')}\n")
                elif mtype == "result":
                    transcript = msg.get("roman_urdu_transcript", "")
                    copy_to_clipboard(transcript)
                    print("\n================ N.O.V.A. DECODE ================")
                    print(f"ROMAN URDU : {transcript}")
                    if msg.get("english_translation"):
                        print(f"ENGLISH    : {msg.get('english_translation')}")
                    print(f"URGENCY    : {msg.get('urgency_score', 0)}/100 | LATENCY: {msg.get('latency_ms')}ms")
                    for b in msg.get("aasan_khulasa", []):
                        print(f"  - {b}")
                    if msg.get("command_confirmation_required"):
                        print(f"[POLICY HOLD] Gated command '{msg.get('spoke_command')}' awaits HUD confirmation.")
                    print("=================================================\n")
                elif mtype == "error":
                    print(f"[HUB ERROR] {msg.get('detail')}")

        async def mic_controller():
            if not enable_mic or sd is None:
                if enable_mic and sd is None:
                    print("[INFO] 'sounddevice' not installed; running in OS command-receiver mode.")
                while True:
                    await asyncio.sleep(30)
                    await ws.send(json.dumps({"action": "ping"}))

            loop = asyncio.get_running_loop()
            while True:
                await loop.run_in_executor(None, input, "[MIC STANDBY] Press ENTER to start speaking...")
                await ws.send(json.dumps({"action": "start", "sample_rate": 16000, "channels": 1, "mime_type": "audio/pcm"}))
                frames: list[bytes] = []

                def callback(indata, frame_count, time_info, status):
                    frames.append(bytes(indata))

                with sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", callback=callback):
                    await loop.run_in_executor(None, input, "[RECORDING] Press ENTER to stop & decode...")

                for chunk in frames:
                    await ws.send(chunk)
                await ws.send(json.dumps({"action": "stop"}))

        recv_task = asyncio.create_task(receiver())
        mic_task = asyncio.create_task(mic_controller())
        done, pending = await asyncio.wait({recv_task, mic_task}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for task in done:
            exc = task.exception()
            if exc is not None:
                raise exc


async def run_spoke(
    hub_url: str,
    name: str,
    token: Optional[str],
    enable_mic: bool,
    auto_confirm_hub: bool = True,
    max_backoff_sec: float = 30.0,
) -> None:
    sep = "&" if "?" in hub_url else "?"
    url = f"{hub_url}{sep}platform=windows&name={name}"
    if token:
        url += f"&token={token}"

    backoff = 1.5
    attempt = 0
    while True:
        attempt += 1
        print(f"[N.O.V.A. SPOKE] Connecting to {hub_url} as '{name}' (attempt {attempt})...")
        try:
            await _run_session(url, name, enable_mic=enable_mic, auto_confirm_hub=auto_confirm_hub)
            backoff = 1.5
            print("[N.O.V.A. SPOKE] Connection closed by hub; reconnecting...")
        except websockets.InvalidStatus as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (401, 403):
                print(f"[AUTH ERROR] Hub rejected spoke token (HTTP {status}). Stopping.")
                return
            print(f"[DISCONNECTED] Hub handshake failed ({exc}). Retrying in {backoff:.1f}s...")
        except Exception as exc:
            print(f"[DISCONNECTED] {exc}. Retrying in {backoff:.1f}s...")

        await asyncio.sleep(backoff)
        backoff = min(max_backoff_sec, backoff * 2.0)


def main():
    parser = argparse.ArgumentParser(description="N.O.V.A. Agent OS v5.0 Windows Tactical Spoke")
    parser.add_argument("--hub", default="ws://127.0.0.1:8000/ws/audio", help="Hub WebSocket URL")
    parser.add_argument("--name", default="WINDOWS-TACTICAL-SPOKE", help="Spoke display name")
    parser.add_argument("--token", default=os.environ.get("NOVA_ACCESS_TOKEN", ""), help="Optional shared secret")
    parser.add_argument("--no-mic", action="store_true", help="Run as OS command receiver only")
    parser.add_argument(
        "--block-high-impact",
        action="store_true",
        help="Refuse executing high-impact OS commands locally even when hub-confirmed",
    )
    args = parser.parse_args()

    try:
        asyncio.run(
            run_spoke(
                args.hub,
                args.name,
                args.token or None,
                enable_mic=not args.no_mic,
                auto_confirm_hub=not args.block_high_impact,
            )
        )
    except KeyboardInterrupt:
        print("\n[OFFLINE] Windows Tactical Spoke disconnected.")


if __name__ == "__main__":
    main()
