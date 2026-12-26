"""N.O.V.A. Agent OS v5.0 — Hyperion HUD (PyQt6 thin spoke).

Overlay design rules
--------------------
* Frameless, always-on-top, tool window with a truly transparent background
  (``WA_TranslucentBackground`` + ``WA_NoSystemBackground`` set before the first
  ``show()``). The window is NEVER maximized/fullscreen and paints NO full-window
  dark card or opaque white canvas: only the floating futuristic robot companion,
  its cyan capsule buttons, and compact status/toast pills render over the desktop.
* Docked to the bottom-right corner of the primary screen's
  ``availableGeometry()`` on first run, or restored to the last dragged position
  (``runtime/hud_position.json``), clamped to available geometry across
  monitors. Dragging snaps to the nearest screen edge and persists safely
  (atomic replace).
* Native Qt HiDPI scaling is left enabled; screen geometry/DPI changes re-apply
  the rounded click-through mask and keep the panel on-screen.
* All ten controls are arranged in the restored futuristic robot-companion
  capsule layout:
    - Left column: SYS, MIC, VOL+, VOL-, HOME
    - Center: Animated white/silver robot companion (helmet, visor, glowing
      cyan eyes, antenna ear pods, tapered torso, chest link LED, waving
      floating paddles, rotating dashed telemetry ring & audio spectrum arc)
    - Right column: SCAN, TASKS, PURGE, CORRECT
    - Bottom center: PATROL
  Every button is positioned by Qt layouts (never hard-coded coordinates) so
  they cannot overlap each other or the robot, and are keyboard-focusable.
* The Hub link runs on a dedicated background thread with exponential reconnect
  backoff; the GUI thread never blocks on socket I/O, so the HUD stays alive and
  shows a quiet offline/auth state when the Hub is not yet running.
* Animations slow down when idle and stop while hidden; the orb has distinct
  visual states for idle / listening / thinking / speaking / error /
  hub-offline.
* High-impact approvals (go_home, lock_screen, flash_alert, privacy purge) use
  a custom dark approval card with Approve / Deny, countdown auto-deny and
  cancel; corrections use an inline dark form instead of native dialogs.

Hard constraints (see AGENTS.md):
* This file must stay free of any Gemini / AI SDK import. OS command execution
  goes through ``hub/core/command_executor.py`` (allowlist + confirmation).
* Window size stays compact (within the 320-420 px width target).
"""

from __future__ import annotations

import array
import ctypes
import json
import math
import msvcrt
import os
import random
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Optional

from dotenv import load_dotenv
from websockets.sync.client import connect as ws_connect

from PyQt6.QtCore import (
    QBuffer,
    QIODevice,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QRegion,
)
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

# Optional audio capture backend — the HUD still starts without it.
try:
    import pyaudiowpatch as pyaudio  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    pyaudio = None

_REPO_ROOT = Path(__file__).resolve().parent.parent
_HUB_DIR = _REPO_ROOT / "hub"

# Load Hub configuration (token, host/port) without importing any AI SDK.
# .env values never override variables already set by the launcher/shell.
load_dotenv(dotenv_path=_HUB_DIR / ".env")
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost")

# Centralized command choke point (stdlib + core.policy only; no AI SDKs).
if str(_HUB_DIR) not in sys.path:
    sys.path.insert(0, str(_HUB_DIR))
from core.command_executor import execute_device_command  # noqa: E402

HUB_WS_URL = os.environ.get("NOVA_HUB_WS", "ws://127.0.0.1:8000/ws/audio?platform=windows")

# Compact panel geometry (compact desktop companion matching original ~270px ratio).
HUD_WIDTH = 280
HUD_HEIGHT = 240
ORB_WIDTH = 124
ORB_HEIGHT = 148
ORB_REF_WIDTH = 176.0
ORB_REF_HEIGHT = 214.0
PANEL_RADIUS = 14
CARD_WIDTH = 420
CARD_HEIGHT = 280
DOCK_MARGIN = 16
PEEK_IDLE_SECONDS = 8.0
PEEK_VISIBLE_WIDTH = 106  # Keeps tilted 135-deg head AND chest green power LED well inside screen
PEEK_INCLINE_DEG = 40.0  # -40 deg tilt on right edge = 135-deg incline leaning toward user
CHEST_LED_HIT_RADIUS = 22.0  # Comfortable chest shield hit radius around the green Neural Link LED
TAP_SLOP_PX = 10  # Ignore tiny trackpad jitter when tapping the green chest light
IDLE_DIM_OPACITY = 1.0  # Robot stays crisp 1.00 opacity; buttons/icons hide instead
IDLE_HIDE_OPACITY = 1.0
SLEEP_DEBOUNCE_SECONDS = 0.20  # Short hysteresis so hide/peek triggers promptly without bounce
APPROVAL_TIMEOUT_SECONDS = 30.0

# Global hotkey (opt-in via NOVA_ENABLE_GLOBAL_HOTKEY=1)
WM_HOTKEY = 0x0312
HOTKEY_ID = 0xA100
MOD_ALT = 0x0002
MOD_CONTROL = 0x0004
VK_N = 0x4E
WH_GETMESSAGE = 13

# Strong references to installed HOOKPROC callbacks (prevents GC from
# collecting a live Win32 hook callback while the hook is installed).
_HOTKEY_HOOK_CALLBACKS: set = set()

hud_lock_handle = None


# ---------------------------------------------------------------------------
# Single-instance lock / runtime helpers
# ---------------------------------------------------------------------------
def runtime_dir() -> Path:
    path = Path(os.environ.get("NOVA_RUNTIME_DIR") or (_REPO_ROOT / "runtime"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def acquire_hud_instance_lock() -> bool:
    """Acquire the per-user HUD PID byte lock, replacing stale lock contents."""
    global hud_lock_handle
    lock_path = runtime_dir() / "hud.lock"
    handle = None
    try:
        handle = lock_path.open("a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b" ")
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode("ascii"))
        handle.flush()
        hud_lock_handle = handle
        return True
    except OSError:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        hud_lock_handle = None
        return False


def release_hud_instance_lock() -> None:
    global hud_lock_handle
    if hud_lock_handle is None:
        return
    try:
        hud_lock_handle.seek(0)
        msvcrt.locking(hud_lock_handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    try:
        hud_lock_handle.close()
    except OSError:
        pass
    hud_lock_handle = None


def _rounded_region(width: int, height: int, radius: int = PANEL_RADIUS, inset: int = 1) -> QRegion:
    """Rounded window mask: transparent corner pixels are click-through."""
    path = QPainterPath()
    w = max(1, width - 2 * inset)
    h = max(1, height - 2 * inset)
    path.addRoundedRect(QRectF(inset, inset, w, h), radius, radius)
    return QRegion(path.toFillPolygon().toPolygon())


def _hub_http_base() -> str:
    explicit = os.environ.get("NOVA_HUB_HTTP", "").strip()
    if explicit:
        return explicit.rstrip("/")
    ws_url = os.environ.get("NOVA_HUB_WS", HUB_WS_URL)
    if ws_url.startswith("wss://"):
        base = "https://" + ws_url[len("wss://"):]
    elif ws_url.startswith("ws://"):
        base = "http://" + ws_url[len("ws://"):]
    else:
        base = "http://127.0.0.1:8000"
    return base.split("/", 3)[0] + "//" + base.split("/", 3)[2]


# ---------------------------------------------------------------------------
# Local OS Hardware & Window Actions (thin wrappers over the choke point)
# ---------------------------------------------------------------------------
def run_spoke_action(cmd: str, confirmed: bool = False) -> str:
    """Execute a local HUD action through the centralized command executor."""
    result = execute_device_command(cmd, confirmed=confirmed is True)
    return result.detail


# ---------------------------------------------------------------------------
# Bidirectional WebSocket Link to N.O.V.A. Neural Hub (background thread)
# ---------------------------------------------------------------------------
class HubLinkThread(QObject):
    """Reconnecting WebSocket client that never blocks the Qt GUI thread.

    Connects, receives and reconnects on a dedicated daemon thread with
    exponential backoff. Qt signals are emitted from the worker and delivered
    to GUI receivers through queued connections automatically.
    """

    link_status = pyqtSignal(bool, str)
    state_update = pyqtSignal(str)
    telemetry_ready = pyqtSignal(dict)
    command_trigger = pyqtSignal(str, bool)
    confirmation_request = pyqtSignal(str)
    fault_alert = pyqtSignal(str)

    def __init__(self, url: str):
        super().__init__()
        token = os.environ.get("NOVA_ACCESS_TOKEN", "").strip()
        if token and "token=" not in url:
            encoded = urllib.parse.quote(token, safe="")
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}token={encoded}"
        self.url = url
        self._alive = True
        self._connected = False
        self._tx_queue: Queue = Queue(maxsize=256)
        self._dropped_pcm_frames = 0
        self._ws = None
        self._thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        self._connect_backoff = 0.6
        self._max_backoff = 6.0
        self._last_ping = 0.0

    @property
    def connected(self) -> bool:
        return self._connected

    def _enqueue_tx(self, item, *, priority: bool = False) -> None:
        try:
            self._tx_queue.put_nowait(item)
            return
        except Full:
            pass
        # Drop oldest queued frame to bound memory & preserve low-latency audio/control sync.
        try:
            evicted = self._tx_queue.get_nowait()
            if isinstance(evicted, (bytes, bytearray)):
                self._dropped_pcm_frames += 1
        except Empty:
            pass
        try:
            self._tx_queue.put_nowait(item)
        except Full:
            if not priority:
                self._dropped_pcm_frames += 1

    def _flush_stale_pcm(self) -> None:
        kept = []
        while True:
            try:
                item = self._tx_queue.get_nowait()
            except Empty:
                break
            if isinstance(item, str):
                kept.append(item)
            elif isinstance(item, (bytes, bytearray)):
                self._dropped_pcm_frames += 1
        for item in kept[-16:]:
            self._enqueue_tx(item, priority=True)

    def send_control(self, obj: dict):
        if self._connected:
            self._enqueue_tx(json.dumps(obj), priority=True)

    def send_pcm(self, data: bytes):
        if self._connected and data:
            self._enqueue_tx(data, priority=False)

    def start(self):
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                self._alive = True
                return
            self._alive = True
            self._thread = threading.Thread(
                target=self._worker,
                name="nova-hud-hub-link",
                daemon=True,
            )
            self._thread.start()

    def shutdown(self):
        with self._state_lock:
            self._alive = False
        self._tx_queue.put(None)
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        self._ws = None
        self._connected = False
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._thread = None

    # -- background worker ---------------------------------------------------
    def _set_connected(self, value: bool) -> None:
        self._connected = value

    def _classify_error(self, exc: Exception) -> tuple[str, bool]:
        """Return (human label, auth_failed) for a connection exception."""
        text = str(exc)
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status is None:
            status = getattr(exc, "status_code", None)
        if status in (401, 403):
            return "AUTH REQUIRED", True
        if "401" in text or "403" in text or "Unauthorized" in text or "1008" in text:
            return "AUTH REQUIRED", True
        return "HUB OFFLINE — RETRYING", False

    def _drain_outgoing(self) -> None:
        while True:
            try:
                item = self._tx_queue.get_nowait()
            except Empty:
                return
            if item is None:
                continue
            try:
                self._ws.send(item)
            except Exception:
                # Re-queue nothing: the connection is about to be torn down.
                raise

    def _worker(self) -> None:
        backoff = self._connect_backoff
        while self._alive:
            ws = None
            try:
                ws = ws_connect(
                    self.url,
                    open_timeout=3,
                    close_timeout=1.5,
                    ping_interval=20,
                    ping_timeout=20,
                    proxy=None,
                    max_size=None,
                    legacy=True,
                )
                self._ws = ws
                self._set_connected(True)
                backoff = self._connect_backoff
                self._last_ping = time.monotonic()
                self._drain_outgoing()
                self.link_status.emit(True, "NEURAL LINK ONLINE")

                while self._alive:
                    try:
                        self._drain_outgoing()
                    except Exception:
                        break
                    now = time.monotonic()
                    if now - self._last_ping >= 15.0:
                        self._last_ping = now
                        try:
                            ws.send(json.dumps({"action": "ping", "ts": int(now)}))
                        except Exception:
                            break
                    try:
                        msg = ws.recv(timeout=0.05)
                    except TimeoutError:
                        continue
                    except Exception:
                        break
                    if isinstance(msg, str):
                        try:
                            data = json.loads(msg)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data, dict):
                            self._dispatch_message(data)
            except Exception as exc:
                label, auth_failed = self._classify_error(exc)
                if self._connected:
                    self.link_status.emit(False, "NEURAL LINK LOST")
                    self.state_update.emit("idle")
                elif auth_failed:
                    self.link_status.emit(False, label)
                else:
                    self.link_status.emit(False, label)
                    self.state_update.emit("idle")
                self._set_connected(False)
                self._flush_stale_pcm()
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
                self._ws = None
                if not self._alive:
                    break
                # Sleep in small jittered slices so shutdown() stays responsive.
                jittered = backoff * random.uniform(0.85, 1.15)
                deadline = time.monotonic() + jittered
                while self._alive and time.monotonic() < deadline:
                    time.sleep(0.1)
                backoff = min(backoff * 1.8, self._max_backoff)
            finally:
                if self._ws is ws:
                    self._ws = None
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
        self._set_connected(False)

    def _dispatch_message(self, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype in ("connected", "state"):
            self.state_update.emit(str(msg.get("state", "idle")))
        elif mtype == "result":
            self.telemetry_ready.emit(msg)
            cmd = msg.get("spoke_command", "none")
            if cmd and cmd != "none":
                self.command_trigger.emit(str(cmd), False)
        elif mtype == "spoke_command":
            cmd = str(msg.get("command", "none"))
            if cmd and cmd != "none":
                self.command_trigger.emit(cmd, msg.get("confirmed") is True)
        elif mtype == "command_confirmation_request":
            cmd = str(msg.get("command", "")).strip()
            if cmd:
                self.confirmation_request.emit(cmd)
        elif mtype == "error":
            self.fault_alert.emit(str(msg.get("detail", "Hub Fault")))
        elif mtype == "hazard_alert":
            hazards = ", ".join(str(h).upper() for h in (msg.get("hazards") or []))
            summary = str(msg.get("summary") or "Acoustic hazard detected")
            self.fault_alert.emit(f"HAZARD ALERT [{hazards}] {summary}")
        elif mtype == "pong":
            return


# ---------------------------------------------------------------------------
# Real-Time 16kHz Mono PCM Audio Streamer
# ---------------------------------------------------------------------------
class PcmAudioCapture:
    def __init__(self, link: HubLinkThread):
        self.link = link
        self.active = False
        self.audio_level = 0.0  # Normalized 0.0 -> 1.0 for holographic equalizer ring
        self._thread: Optional[threading.Thread] = None

    def start(self, loopback: bool = True) -> bool:
        if self.active:
            return False
        if not self.link.connected:
            return False
        if pyaudio is None:
            self.link.fault_alert.emit("Audio capture unavailable: pyaudiowpatch not installed")
            return False
        self.active = True
        self.audio_level = 0.0
        self.link.send_control(
            {"action": "start", "sample_rate": 16000, "channels": 1, "mime_type": "audio/pcm"}
        )
        self._thread = threading.Thread(target=self._stream_worker, args=(loopback,), daemon=True)
        self._thread.start()
        return True

    def stop(self):
        if not self.active and (self._thread is None or not self._thread.is_alive()):
            return
        was_active = self.active
        self.active = False
        self.audio_level = 0.0
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.2)
        self._thread = None
        if was_active:
            self.link.send_control({"action": "stop"})

    def _downsample_and_meter(self, raw: bytes, rate: int, channels: int) -> bytes:
        samples = array.array("h")
        samples.frombytes(raw)
        if channels > 1:
            samples = samples[::channels]
        step = max(1, round(rate / 16000))
        if step > 1:
            samples = samples[::step]
        if samples:
            peak = max(abs(s) for s in samples[::16]) / 32768.0
            self.audio_level = min(1.0, peak * 2.8)
        return samples.tobytes()

    def _stream_worker(self, loopback: bool):
        if pyaudio is None:
            self.active = False
            return
        p = None
        stream = None
        try:
            p = pyaudio.PyAudio()
            if loopback:
                wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                spk = p.get_device_info_by_index(int(wasapi["defaultOutputDevice"]))
                if not spk.get("isLoopbackDevice", False):
                    for dev in p.get_loopback_device_info_generator():
                        if str(spk["name"]) in str(dev["name"]):
                            spk = dev
                            break
                idx = int(spk["index"])
                ch = max(1, int(spk.get("maxInputChannels") or 2))
                rate = int(spk["defaultSampleRate"])
            else:
                mic = p.get_default_input_device_info()
                idx = int(mic["index"])
                ch = 1
                rate = int(mic["defaultSampleRate"])

            stream = p.open(
                format=pyaudio.paInt16,
                channels=ch,
                rate=rate,
                input=True,
                input_device_index=idx,
                frames_per_buffer=2048,
            )
            while self.active and self.link.connected:
                chunk = stream.read(2048, exception_on_overflow=False)
                pcm = self._downsample_and_meter(chunk, rate, ch)
                self.link.send_pcm(pcm)
        except Exception as exc:
            self.active = False
            self.link.fault_alert.emit(f"Audio Device Error: {exc}")
        finally:
            self.active = False
            self.audio_level = 0.0
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Holographic Telemetry & Approval Card (separate rounded popup)
# ---------------------------------------------------------------------------
_CARD_STYLE_BTN = (
    "QPushButton { background: #FFFFFF; color: #000000; "
    "border: 1px solid #FFFFFF; border-radius: 6px; padding: 6px 12px; "
    "font-family: Consolas; font-size: 11px; font-weight: bold; }"
    "QPushButton:hover { background: #E5E5E5; border-color: #E5E5E5; color: #000000; }"
    "QPushButton:pressed { background: #D4D4D8; color: #000000; }"
    "QPushButton:focus { border: 2px solid #A1A1AA; }"
    "QPushButton:disabled { background: #141414; color: #525252; border-color: #262626; }"
)
_CARD_STYLE_DENY = (
    "QPushButton { background: #0A0A0A; color: #FAFAFA; "
    "border: 1px solid #262626; border-radius: 6px; padding: 6px 12px; "
    "font-family: Consolas; font-size: 11px; font-weight: bold; }"
    "QPushButton:hover { background: rgba(239, 68, 68, 220); border-color: #EF4444; color: #FFFFFF; }"
    "QPushButton:pressed { background: #DC2626; color: #FFFFFF; }"
    "QPushButton:focus { border: 2px solid #FAFAFA; }"
    "QPushButton:disabled { background: #0A0A0A; color: #525252; border-color: #262626; }"
)


class HologramCard(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        # Must be set before show(): keeps the card corners transparent.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFixedSize(CARD_WIDTH, CARD_HEIGHT)
        self.setWindowTitle("N.O.V.A. Telemetry")

        self._drag_offset: Optional[QPoint] = None
        self._deadline = 0.0
        self._on_timeout = None
        self.current_command: Optional[str] = None
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(250)
        self._countdown_timer.timeout.connect(self._tick_countdown)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.header_lbl = QLabel("◈ N.O.V.A. TELEMETRY // READY")
        self.header_lbl.setStyleSheet(
            "color: #FAFAFA; font-family: Consolas; font-weight: bold; font-size: 13px; background: transparent;"
        )
        self.header_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.btn_copy = QPushButton("COPY")
        self.btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.btn_copy.setStyleSheet(
            "QPushButton { background: #FFFFFF; color: #000000; border: 1px solid #FFFFFF; "
            "border-radius: 5px; padding: 3px 9px; font-family: Consolas; font-weight: bold; font-size: 11px; }"
            "QPushButton:hover { background: #E5E5E5; color: #000000; }"
            "QPushButton:focus { border: 2px solid #A1A1AA; }"
        )
        self.btn_close = QPushButton("✕")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.btn_close.setStyleSheet(
            "QPushButton { background: #0A0A0A; color: #A1A1AA; border: 1px solid #262626; "
            "border-radius: 5px; padding: 3px 8px; font-weight: bold; font-size: 11px; }"
            "QPushButton:hover { background: #141414; color: #FAFAFA; border-color: #525252; }"
            "QPushButton:focus { border: 2px solid #FAFAFA; }"
        )
        self.btn_close.setToolTip("Close telemetry card")
        top.addWidget(self.header_lbl)
        top.addStretch()
        top.addWidget(self.btn_copy)
        top.addWidget(self.btn_close)
        layout.addLayout(top)

        self.action_row = QHBoxLayout()
        self.action_row.setSpacing(8)
        self.approve_btn = QPushButton("APPROVE")
        self.approve_btn.setStyleSheet(_CARD_STYLE_BTN)
        self.cancel_btn = QPushButton("DENY")
        self.cancel_btn.setStyleSheet(_CARD_STYLE_DENY)
        self.countdown_lbl = QLabel("")
        self.countdown_lbl.setStyleSheet(
            "color: #fbbf24; font-family: Consolas; font-size: 11px; font-weight: bold; background: transparent;"
        )
        for button in (self.approve_btn, self.cancel_btn):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.hide()
        self.approve_btn.setToolTip("Approve and execute this high-impact command")
        self.cancel_btn.setToolTip("Deny and cancel this command")
        self.countdown_lbl.hide()
        self.action_row.addWidget(self.approve_btn)
        self.action_row.addWidget(self.cancel_btn)
        self.action_row.addWidget(self.countdown_lbl)
        self.action_row.addStretch()
        layout.addLayout(self.action_row)

        self.display = QTextEdit()
        self.display.setReadOnly(True)
        self.display.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.display.setStyleSheet(
            "QTextEdit { background-color: #000000; color: #FAFAFA; "
            "border: 1px solid #262626; border-radius: 8px; "
            "padding: 10px; font-family: 'Segoe UI'; font-size: 14px; }"
        )
        layout.addWidget(self.display, 1)

        self.btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(self.display.toPlainText()))
        self.btn_close.clicked.connect(self.hide)
        self.setMask(_rounded_region(self.width(), self.height(), 14, 1))

    # -- painting -------------------------------------------------------------
    def paintEvent(self, event):
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        gradient = QLinearGradient(r.topLeft(), r.bottomRight())
        gradient.setColorAt(0.0, QColor(12, 12, 12, 248))
        gradient.setColorAt(0.55, QColor(8, 8, 8, 248))
        gradient.setColorAt(1.0, QColor(0, 0, 0, 248))
        p.setBrush(QBrush(gradient))
        p.setPen(QPen(QColor("#262626"), 1.5))
        p.drawRoundedRect(r, 14, 14)

        # Inner hairline + crisp monochrome corner brackets matching web .nova-panel.
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 24), 1.0))
        p.drawRoundedRect(r.adjusted(4, 4, -4, -4), 11, 11)
        p.setPen(QPen(QColor("#FAFAFA"), 2.0))
        bl = 16
        p.drawLine(int(r.left()), int(r.top() + bl), int(r.left()), int(r.top()))
        p.drawLine(int(r.left()), int(r.top()), int(r.left() + bl), int(r.top()))
        p.drawLine(int(r.right() - bl), int(r.bottom()), int(r.right()), int(r.bottom()))
        p.drawLine(int(r.right()), int(r.bottom() - bl), int(r.right()), int(r.bottom()))

    # -- countdown / busy state ----------------------------------------------
    def _stop_countdown(self) -> None:
        self._countdown_timer.stop()
        self._deadline = 0.0
        self._on_timeout = None
        self.countdown_lbl.hide()

    def _start_countdown(self, seconds: float, on_timeout) -> None:
        self._deadline = time.monotonic() + max(1.0, float(seconds))
        self._on_timeout = on_timeout
        self.countdown_lbl.setVisible(True)
        self._update_countdown_label()
        self._countdown_timer.start()

    def _update_countdown_label(self) -> None:
        remaining = max(0, int(math.ceil(self._deadline - time.monotonic())))
        self.countdown_lbl.setText(f"AUTO-DENY IN {remaining}s")

    def _tick_countdown(self) -> None:
        if self._deadline <= 0:
            self._countdown_timer.stop()
            return
        if time.monotonic() >= self._deadline:
            callback = self._on_timeout
            self._deadline = 0.0
            self._on_timeout = None
            self._countdown_timer.stop()
            self.countdown_lbl.hide()
            if callback is not None:
                callback()
            else:
                self.approve_btn.setEnabled(False)
                self.cancel_btn.setEnabled(False)
                self.header_lbl.setText("◈ CONFIRMATION TIMED OUT")
            return
        self._update_countdown_label()

    def set_busy(self, busy: bool) -> None:
        self.approve_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(not busy)
        if busy:
            self.approve_btn.setText("WORKING...")
            self._countdown_timer.stop()
        else:
            self.approve_btn.setText("APPROVE")
            if self.current_command is not None and self._deadline > time.monotonic():
                self._countdown_timer.start()

    # -- positioning / API ----------------------------------------------------
    def _position_near(self, anchor: QPoint) -> None:
        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        if screen is None:
            self.move(max(8, anchor.x() - self.width() - 12), max(8, anchor.y()))
            return
        geo = screen.availableGeometry()
        x = anchor.x() - self.width() - 12
        if x < geo.left() + 8:
            # No room to the left: place above the HUD, clamped to the screen.
            x = min(max(geo.left() + 8, anchor.x()), geo.right() - self.width() - 7)
            y = anchor.y() - self.height() - 12
            if y < geo.top() + 8:
                y = min(geo.bottom() - self.height() - 7, anchor.y() + HUD_HEIGHT + 12)
        else:
            y = anchor.y() + (HUD_HEIGHT - self.height()) // 2
        x = max(geo.left() + 8, min(x, geo.right() - self.width() - 7))
        y = max(geo.top() + 8, min(y, geo.bottom() - self.height() - 7))
        self.move(x, y)

    def present(self, content: str, anchor: QPoint, header: str):
        self._stop_countdown()
        self.header_lbl.setText(f"◈ {header}")
        self.display.setPlainText(content)
        self.current_command = None
        self.approve_btn.setEnabled(True)
        self.cancel_btn.setEnabled(True)
        self.approve_btn.setText("APPROVE")
        self.approve_btn.setVisible(False)
        self.cancel_btn.setVisible(False)
        self._position_near(anchor)
        self.show()
        self.raise_()
        self.update()

    def show_confirmation(
        self,
        content: str,
        command: str,
        anchor: QPoint,
        *,
        timeout_seconds: Optional[float] = None,
        on_timeout=None,
    ):
        self._stop_countdown()
        self.header_lbl.setText("◈ COMMAND CONFIRMATION")
        self.display.setPlainText(content)
        self.current_command = command
        self.approve_btn.setEnabled(True)
        self.cancel_btn.setEnabled(True)
        self.approve_btn.setText("APPROVE")
        self.approve_btn.setVisible(True)
        self.cancel_btn.setVisible(True)
        self._position_near(anchor)
        self.show()
        self.raise_()
        if timeout_seconds is not None:
            self._start_countdown(timeout_seconds, on_timeout)
        else:
            self._stop_countdown()
        self.update()

    # -- lightweight drag -----------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event):
        del event
        self._drag_offset = None

    def closeEvent(self, event):
        self._stop_countdown()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Inline Dark Correction Dialog (replaces native QInputDialog)
# ---------------------------------------------------------------------------
class CorrectionDialog(QWidget):
    submitted = pyqtSignal(str, str)
    cancelled = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFixedSize(380, 224)
        self.setWindowTitle("N.O.V.A. Correction")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(8)

        title = QLabel("◈ PERSONAL LEXICON // CORRECTION")
        title.setStyleSheet(
            "color: #FAFAFA; font-family: Consolas; font-weight: bold; font-size: 13px; background: transparent;"
        )
        root.addWidget(title)

        hint = QLabel("Teach N.O.V.A. the preferred spelling or name. Sent only to your local Hub.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #A1A1AA; font-family: 'Segoe UI'; font-size: 11px; background: transparent;")
        root.addWidget(hint)

        self.wrong_input = QLineEdit()
        self.wrong_input.setPlaceholderText("Heard / incorrect term")
        self.correct_input = QLineEdit()
        self.correct_input.setPlaceholderText("Preferred term")
        input_style = (
            "QLineEdit { background: #000000; color: #FAFAFA; "
            "border: 1px solid #262626; border-radius: 6px; "
            "padding: 7px 10px; font-family: 'Segoe UI'; font-size: 13px; }"
            "QLineEdit:focus { border: 2px solid #FFFFFF; }"
        )
        for field in (self.wrong_input, self.correct_input):
            field.setStyleSheet(input_style)
            field.setMaxLength(120)
            field.returnPressed.connect(self._submit)
            root.addWidget(field)

        self.error_lbl = QLabel("")
        self.error_lbl.setStyleSheet("color: #EF4444; font-family: Consolas; font-size: 11px; background: transparent;")
        self.error_lbl.hide()
        root.addWidget(self.error_lbl)

        row = QHBoxLayout()
        row.addStretch()
        self.cancel_btn = QPushButton("CANCEL")
        self.cancel_btn.setStyleSheet(_CARD_STYLE_DENY)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self._cancel)
        self.save_btn = QPushButton("SAVE CORRECTION")
        self.save_btn.setStyleSheet(_CARD_STYLE_BTN)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._submit)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.save_btn)
        root.addLayout(row)
        self.setMask(_rounded_region(self.width(), self.height(), 14, 1))

    def paintEvent(self, event):
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        gradient = QLinearGradient(r.topLeft(), r.bottomRight())
        gradient.setColorAt(0.0, QColor(12, 12, 12, 248))
        gradient.setColorAt(1.0, QColor(0, 0, 0, 248))
        p.setBrush(QBrush(gradient))
        p.setPen(QPen(QColor("#262626"), 1.5))
        p.drawRoundedRect(r, 14, 14)
        p.setPen(QPen(QColor("#FAFAFA"), 2.0))
        bl = 14
        p.drawLine(int(r.left()), int(r.top() + bl), int(r.left()), int(r.top()))
        p.drawLine(int(r.left()), int(r.top()), int(r.left() + bl), int(r.top()))
        p.drawLine(int(r.right() - bl), int(r.bottom()), int(r.right()), int(r.bottom()))
        p.drawLine(int(r.right()), int(r.bottom() - bl), int(r.right()), int(r.bottom()))

    def open_near(self, anchor: QPoint) -> None:
        self.error_lbl.hide()
        self.wrong_input.clear()
        self.correct_input.clear()
        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 12, min(anchor.x() - self.width() // 2, geo.right() - self.width() - 11))
            y = max(geo.top() + 12, min(anchor.y() - self.height() - 16, geo.bottom() - self.height() - 11))
            self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.wrong_input.setFocus()

    def _submit(self) -> None:
        wrong = self.wrong_input.text().strip()
        correct = self.correct_input.text().strip()
        if not wrong or not correct:
            self.error_lbl.setText("Both terms are required.")
            self.error_lbl.show()
            return
        self.hide()
        self.submitted.emit(wrong, correct)

    def _cancel(self) -> None:
        self.hide()
        self.cancelled.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            return
        super().keyPressEvent(event)


# ---------------------------------------------------------------------------
# Procedural Orb Canvas (transparent, non-interactive child)
# ---------------------------------------------------------------------------
_ORB_PALETTES: dict[str, tuple[QColor, QColor]] = {
    "idle": (QColor("#38bdf8"), QColor("#6366f1")),
    "listening": (QColor("#22d3ee"), QColor("#10e89b")),
    "thinking": (QColor("#a78bfa"), QColor("#6366f1")),
    "speaking": (QColor("#34d399"), QColor("#22d3ee")),
    "error": (QColor("#fb7185"), QColor("#f59e0b")),
    "offline": (QColor("#64748b"), QColor("#334155")),
    "happy": (QColor("#10e89b"), QColor("#22d3ee")),
    "calm": (QColor("#2dd4bf"), QColor("#38bdf8")),
}


class OrbCanvas(QWidget):
    """Animated futuristic robot companion with holographic telemetry ring.

    Restores the original white/silver helmet + dark curved visor + glowing
    eyes + tapered torso + chest LED + floating paddles + rotating telemetry
    ring and live audio spectrum arc, driven by real Hub connection & state.
    """

    def __init__(self, owner: "NovaOrbitalCompanion"):
        super().__init__(owner)
        self._owner = owner
        self.setFixedSize(ORB_WIDTH, ORB_HEIGHT)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)

    def _palette(self) -> tuple[QColor, QColor, str]:
        owner = self._owner
        if not owner.online:
            primary, secondary = _ORB_PALETTES["offline"]
            return primary, secondary, "offline"
        state = (owner.state or "idle").lower()
        if owner.capture is not None and getattr(owner.capture, "active", False) and state not in ("thinking",):
            state = "listening"
        if state in ("alert", "fault", "urgent"):
            state = "error"
        if state not in _ORB_PALETTES:
            state = "idle"
        primary, secondary = _ORB_PALETTES[state]
        return primary, secondary, state

    def paintEvent(self, event):
        del event
        owner = self._owner
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        primary, secondary, resolved_state = self._palette()
        bob = math.sin(owner.phase) * 4.5
        scale = min(self.width() / ORB_REF_WIDTH, self.height() / ORB_REF_HEIGHT)
        p.translate(self.width() / 2.0, self.height() / 2.0)
        p.scale(scale, scale)
        p.translate(-ORB_REF_WIDTH / 2.0, -ORB_REF_HEIGHT / 2.0)
        cx = ORB_REF_WIDTH / 2.0
        cy = 90.0 + bob
        tilt = float(getattr(owner, "peek_tilt", 0.0))
        peek_side = str(getattr(owner, "_peek_side", "right"))
        eye_gaze_x = (-5.5 if peek_side == "right" else 5.5) if abs(tilt) > 2.0 else 0.0
        if abs(tilt) > 0.25:
            # Lean from center-torso pivot with 0.84 scale so rotated antennas never clip OrbCanvas bounds
            p.translate(cx, cy + 16.0)
            p.rotate(tilt)
            p.scale(0.84, 0.84)
            p.translate(-cx, -(cy + 16.0))

        # 0. Soft radial cyan/state rim glow aura behind the robot
        aura = QRadialGradient(QPointF(cx, cy + 16), 86)
        aura.setColorAt(0.0, QColor(primary.red(), primary.green(), primary.blue(), 64))
        aura.setColorAt(0.55, QColor(secondary.red(), secondary.green(), secondary.blue(), 24))
        aura.setColorAt(1.0, QColor(primary.red(), primary.green(), primary.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(aura))
        p.drawEllipse(QRectF(cx - 86, cy - 70, 172, 172))

        # 1. Rotating Holographic Telemetry Ring + Live Audio Spectrum Arc
        ring_color = QColor("#22d3ee") if owner.online else QColor("#64748b")
        if resolved_state == "thinking":
            ring_color = QColor("#a855f7")
        elif resolved_state == "speaking":
            ring_color = QColor("#34d399")
        elif resolved_state == "error":
            ring_color = QColor("#f43f5e")
        elif resolved_state == "happy":
            ring_color = QColor("#10e89b")

        p.save()
        p.translate(cx, cy + 16)
        p.rotate(owner.ring_angle)
        pen_hud = QPen(
            QColor(ring_color.red(), ring_color.green(), ring_color.blue(), 125),
            1.5,
            Qt.PenStyle.DashLine,
        )
        p.setPen(pen_hud)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(-74, -74, 148, 148))

        # Counter-rotating inner precision arc
        p.rotate(-owner.ring_angle * 1.65)
        p.setPen(QPen(QColor(ring_color.red(), ring_color.green(), ring_color.blue(), 60), 1.0))
        p.drawArc(QRectF(-66, -66, 132, 132), 20 * 16, 110 * 16)
        p.drawArc(QRectF(-66, -66, 132, 132), 200 * 16, 110 * 16)

        # Live audio spectrum arc when capturing
        if owner.capture is not None and getattr(owner.capture, "active", False):
            amp = max(0.15, float(getattr(owner.capture, "audio_level", 0.0)))
            span_deg = int(60 + amp * 260)
            p.setPen(QPen(QColor("#22d3ee"), 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(-80, -80, 160, 160), 0, span_deg * 16)
        p.restore()

        # 2. Pre-rendered Robot Head (white/silver helmet + antennas + visor) & Body
        p.drawPixmap(int(cx - 70), int(cy - 82), owner.head_pm)
        body_y = cy + 48.0 - bob * 0.35
        p.drawPixmap(int(cx - 45), int(body_y - 8), owner.body_pm)

        # Antenna tip glow LEDs
        tip_glow = QColor(ring_color.red(), ring_color.green(), ring_color.blue(), 220 if owner.online else 120)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tip_glow)
        p.drawEllipse(QRectF(cx - 58, cy - 54, 8, 8))
        p.drawEllipse(QRectF(cx + 50, cy - 54, 8, 8))

        # Subtle glossy glass reflection highlight on the dark visor
        p.setBrush(QColor(255, 255, 255, 22))
        p.drawRoundedRect(QRectF(cx - 33, cy - 24, 66, 13), 6, 6)

        # Chest Neural Link Core LED with soft halo
        if owner.online:
            led_color = QColor("#22c55e")
        elif "AUTH" in owner._link_label.upper():
            led_color = QColor("#fb7185")
        else:
            led_color = QColor("#f59e0b")
        p.setBrush(QColor(led_color.red(), led_color.green(), led_color.blue(), 75))
        p.drawEllipse(QRectF(cx - 8, body_y + 14, 16, 16))
        p.setBrush(led_color)
        p.drawEllipse(QRectF(cx - 4, body_y + 18, 8, 8))

        # 3. Visor LED Eyes (breathing pulse + happy arc wink)
        pulse = (math.sin(owner.phase * 3.2) * 2.2) if resolved_state in ("listening", "thinking", "speaking") else (
            math.sin(owner.phase * 1.4) * 0.9
        )
        r = 11.5 + pulse
        # Eye glow halo
        p.setBrush(QColor(ring_color.red(), ring_color.green(), ring_color.blue(), 72))
        p.drawEllipse(QRectF(cx - 20 + eye_gaze_x - (r + 3.5), cy - 2 - (r + 3.5), (r + 3.5) * 2, (r + 3.5) * 2))
        p.setBrush(ring_color)
        p.drawEllipse(QRectF(cx - 20 + eye_gaze_x - r, cy - 2 - r, r * 2, r * 2))

        if resolved_state == "happy" or (
            resolved_state == "idle" and owner.online and math.sin(owner.phase * 0.5) > 0.88
        ):
            p.setPen(QPen(ring_color, 4.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(cx + 8 + eye_gaze_x, cy - 9, 24, 20), 20 * 16, 140 * 16)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ring_color.red(), ring_color.green(), ring_color.blue(), 72))
            p.drawEllipse(QRectF(cx + 20 + eye_gaze_x - (r + 3.5), cy - 2 - (r + 3.5), (r + 3.5) * 2, (r + 3.5) * 2))
            p.setBrush(ring_color)
            p.drawEllipse(QRectF(cx + 20 + eye_gaze_x - r, cy - 2 - r, r * 2, r * 2))

        # 4. Floating White/Silver Paddles (arms) gently waving
        wave = math.sin(owner.phase * 1.4) * 5.0
        pad_grad = QLinearGradient(-9, -22, 9, 22)
        pad_grad.setColorAt(0.0, QColor("#ffffff"))
        pad_grad.setColorAt(1.0, QColor("#cbd5e1"))
        p.setPen(QPen(QColor("#cbd5e1"), 1))
        p.setBrush(QBrush(pad_grad))

        p.save()
        p.translate(cx - 52, body_y + 10 + wave)
        p.rotate(-22)
        p.drawRoundedRect(QRectF(-9, -22, 18, 44), 9, 9)
        p.restore()

        p.save()
        p.translate(cx + 52, body_y + 10 - wave)
        p.rotate(22)
        p.drawRoundedRect(QRectF(-9, -22, 18, 44), 9, 9)
        p.restore()
        p.end()


def _make_button_icon(attr: str) -> QIcon:
    """Tiny crisp monochrome line icon per HUD control matching the Next.js Command Deck."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#FAFAFA"), 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if attr == "btn_sys":
        p.drawEllipse(QRectF(8, 8, 16, 16))
        p.drawEllipse(QRectF(12.5, 12.5, 7, 7))
    elif attr == "btn_scan":
        for x0, y0, dx, dy in ((7, 7, 7, 0), (7, 7, 0, 7), (25, 7, -7, 0), (25, 7, 0, 7),
                               (7, 25, 7, 0), (7, 25, 0, -7), (25, 25, -7, 0), (25, 25, 0, -7)):
            p.drawLine(x0, y0, x0 + dx, y0 + dy)
        p.drawLine(13, 16, 19, 16)
        p.drawLine(16, 13, 16, 19)
    elif attr == "btn_mic":
        p.drawRoundedRect(QRectF(12, 6, 8, 13), 4, 4)
        p.drawArc(QRectF(8, 11, 16, 15), 180 * 16, 180 * 16)
        p.drawLine(16, 26, 16, 21)
    elif attr == "btn_tasks":
        for y in (9, 16, 23):
            p.drawLine(7, y, 9, y)
            p.drawLine(13, y, 25, y)
    elif attr == "btn_vup":
        p.drawLine(16, 25, 16, 8)
        p.drawLine(10, 14, 16, 8)
        p.drawLine(22, 14, 16, 8)
    elif attr == "btn_vdn":
        p.drawLine(16, 7, 16, 24)
        p.drawLine(10, 18, 16, 24)
        p.drawLine(22, 18, 16, 24)
    elif attr == "btn_purge":
        p.drawLine(10, 10, 22, 22)
        p.drawLine(22, 10, 10, 22)
    elif attr == "btn_home":
        p.drawLine(6, 16, 16, 7)
        p.drawLine(16, 7, 26, 16)
        p.drawLine(9, 14, 9, 25)
        p.drawLine(23, 14, 23, 25)
        p.drawLine(9, 25, 23, 25)
    elif attr == "btn_patrol":
        p.drawEllipse(QRectF(7, 7, 18, 18))
        p.drawEllipse(QRectF(14, 14, 4, 4))
        p.drawLine(16, 7, 16, 3)
        p.drawLine(25, 16, 29, 16)
    elif attr == "btn_correct":
        p.drawLine(9, 23, 12, 15)
        p.drawLine(12, 15, 22, 6)
        p.drawLine(22, 6, 26, 10)
        p.drawLine(26, 10, 16, 19)
        p.drawLine(16, 19, 9, 23)
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------------------
# Procedural Sci-Fi Orbital Robot Companion — compact rounded dock panel
# ---------------------------------------------------------------------------
class NovaOrbitalCompanion(QWidget):
    card_update = pyqtSignal(str, str, str)  # kind ("present"|"confirmation"), header, content
    notice = pyqtSignal(str, str)  # toast message, kind

    def __init__(self):
        super().__init__()
        # Frameless translucent tool window; never maximized/fullscreen.
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        # Must be set BEFORE show(): makes the window backdrop transparent so
        # only our rounded panel painting is visible (no opaque white canvas).
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setWindowTitle("N.O.V.A. Agent OS")
        self.setFixedSize(HUD_WIDTH, HUD_HEIGHT)

        self.phase = 0.0
        self.ring_angle = 0.0
        self.state = "idle"
        self.online = False
        self.patrol_mode = False
        self.patrol_vx = -1.2
        self.patrol_vy = -0.6
        self.drag_offset: Optional[QPoint] = None
        self._press_pt = QPoint()
        self._press_local = QPointF()
        self._idle_started = time.monotonic()
        self._last_mouse_pos = QCursor.pos()
        self._last_tick = time.monotonic()
        self._peek_active = False
        self._sleeping = False
        self.peek_tilt = 0.0
        self._peek_side = "right"
        self._last_state_toggle = 0.0
        self._clamping_move = False
        self._window_screen_bound = False
        self._peek_base_position = QPoint()
        self._peek_target_position = QPoint()
        self._global_hotkey_id: Optional[int] = None
        self._hotkey_hook_installed = False
        self._hotkey_hook_cb = None
        self._pending_command: Optional[str] = None
        self._approval_context: Optional[str] = None
        self._link_label = "OFFLINE"
        self._was_online = False
        self._offline_toast_shown = False
        self._auth_toast_shown = False
        self._bound_screens: set[int] = set()
        self._clock_interval_ms = 40
        self.setWindowOpacity(1.0)

        self.card = HologramCard()
        self.correction_dialog = CorrectionDialog()
        self.card_update.connect(self._apply_card_update)
        self.notice.connect(self.show_toast)
        self.correction_dialog.submitted.connect(self._submit_correction)
        self.correction_dialog.cancelled.connect(lambda: self.show_toast("Correction cancelled", "info", 1600))

        self._build_layout()
        self._init_orbital_nodes()
        self._build_toast()

        # Original robot illustration (head + body pixmaps).
        self.head_pm = self._bake_head()
        self.body_pm = self._bake_body()

        self.link = HubLinkThread(HUB_WS_URL)
        self.capture = PcmAudioCapture(self.link)
        self.link.link_status.connect(self.on_link)
        self.link.state_update.connect(self.on_state)
        self.link.telemetry_ready.connect(self.on_telemetry)
        self.link.command_trigger.connect(self._on_hub_command)
        self.link.confirmation_request.connect(self.on_confirmation_request)
        self.link.fault_alert.connect(self.on_fault)

        # Restore last dragged desktop position, else dock bottom-right using
        # availableGeometry (taskbar-safe) on first launch.
        self._restore_or_dock()
        self._apply_mask()
        self._bind_screen_signals()
        self._log_geometry("init")

        if os.environ.get("NOVA_HUD_AUTOCONNECT", "1").strip() != "0":
            self.link.start()
        self._register_global_hotkey()

        self._double_click_drag = False
        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.setInterval(240)
        self._single_click_timer.timeout.connect(self._on_single_click)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self._tick)
        # Started in showEvent (animations stay paused while hidden/idle).

    # -- layout / painting ----------------------------------------------------

    def _build_layout(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(3)

        header = QHBoxLayout()
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(4)
        self.title_lbl = QLabel("◈ N.O.V.A. // v5")
        self.title_lbl.setFixedHeight(16)
        self.title_lbl.setStyleSheet(
            "color: #FAFAFA; font-family: Consolas; font-weight: bold; font-size: 9px; "
            "background: rgba(10, 10, 10, 238); border: 1px solid #262626; "
            "border-radius: 7px; padding: 0px 6px;"
        )
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.status_lbl = QLabel("● OFFLINE")
        self.status_lbl.setFixedHeight(16)
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status_lbl.setStyleSheet(
            "color: #A1A1AA; font-family: Consolas; font-weight: bold; font-size: 8.5px; "
            "background: rgba(10, 10, 10, 238); border: 1px solid #262626; "
            "border-radius: 7px; padding: 0px 6px;"
        )
        self.status_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        header.addWidget(self.title_lbl)
        header.addStretch()
        header.addWidget(self.status_lbl)
        root.addLayout(header)

        # Original robot-flanked layout:
        # Left column: SYS, MIC, VOL+, VOL-, HOME
        # Center: Animated futuristic robot companion
        # Right column: SCAN, TASKS, PURGE, CORRECT
        # Bottom center: PATROL
        bay = QHBoxLayout()
        bay.setContentsMargins(0, 0, 0, 0)
        bay.setSpacing(3)

        self.left_col = QVBoxLayout()
        self.left_col.setContentsMargins(0, 0, 0, 0)
        self.left_col.setSpacing(5)
        self.left_col.addStretch(1)

        self.right_col = QVBoxLayout()
        self.right_col.setContentsMargins(0, 0, 0, 0)
        self.right_col.setSpacing(7)
        self.right_col.addStretch(1)

        self.orb = OrbCanvas(self)

        bay.addLayout(self.left_col, 0)
        bay.addWidget(self.orb, 1, Qt.AlignmentFlag.AlignCenter)
        bay.addLayout(self.right_col, 0)
        root.addLayout(bay, 1)

        self.bottom_row = QHBoxLayout()
        self.bottom_row.setContentsMargins(0, 0, 0, 0)
        self.bottom_row.addStretch(1)
        self.bottom_row.addStretch(1)
        root.addLayout(self.bottom_row)

        self.footer_lbl = QLabel("STATE: idle // LINK: offline")
        self.footer_lbl.setFixedHeight(14)
        self.footer_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        self.footer_lbl.setStyleSheet(
            "color: #A1A1AA; font-family: Consolas; font-size: 8px; "
            "background: rgba(10, 10, 10, 232); border: 1px solid #262626; "
            "border-radius: 6px; padding: 0px 6px;"
        )
        self.footer_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        root.addWidget(self.footer_lbl, 0, Qt.AlignmentFlag.AlignHCenter)
        for lbl in (self.title_lbl, self.status_lbl, self.footer_lbl):
            sp = lbl.sizePolicy()
            sp.setRetainSizeWhenHidden(True)
            lbl.setSizePolicy(sp)

    def _build_toast(self) -> None:
        self.toast_lbl = QLabel("", self)
        self.toast_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.toast_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.toast_lbl.setWordWrap(False)
        self.toast_lbl.setStyleSheet(
            "QLabel { background: rgba(10, 10, 10, 245); color: #FAFAFA; "
            "border: 1px solid #525252; border-radius: 6px; padding: 1px 7px; "
            "font-family: Consolas; font-size: 8px; font-weight: bold; }"
        )
        self.toast_lbl.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)

    def _bake_head(self) -> QPixmap:
        pm = QPixmap(140, 145)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = 70.0, 82.0

        p.setPen(QPen(QColor("#cbd5e1"), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(int(cx - 46), int(cy - 10), int(cx - 54), int(cy - 50))
        p.drawLine(int(cx + 46), int(cy - 10), int(cx + 54), int(cy - 50))

        grad = QRadialGradient(cx - 16, cy - 26, 72)
        grad.setColorAt(0.0, QColor("#ffffff"))
        grad.setColorAt(0.75, QColor("#e2e8f0"))
        grad.setColorAt(1.0, QColor("#94a3b8"))
        p.setPen(QPen(QColor("#cbd5e1"), 1.5))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(QRectF(cx - 50, cy - 40, 100, 78), 36, 36)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#060b14"))
        p.drawRoundedRect(QRectF(cx - 40, cy - 28, 80, 54), 24, 24)
        p.end()
        return pm

    def _bake_body(self) -> QPixmap:
        pm = QPixmap(90, 70)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, by = 45.0, 8.0

        path = QPainterPath()
        path.moveTo(cx - 25, by)
        path.quadTo(cx - 30, by + 32, cx, by + 52)
        path.quadTo(cx + 30, by + 32, cx + 25, by)
        path.closeSubpath()

        grad = QLinearGradient(cx - 26, by, cx + 26, by + 52)
        grad.setColorAt(0.0, QColor("#ffffff"))
        grad.setColorAt(0.6, QColor("#e2e8f0"))
        grad.setColorAt(1.0, QColor("#94a3b8"))
        p.setPen(QPen(QColor("#cbd5e1"), 1))
        p.setBrush(QBrush(grad))
        p.drawPath(path)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#22d3ee"))
        p.drawEllipse(QRectF(cx - 17, by - 4, 34, 8))
        p.end()
        return pm

    def _init_orbital_nodes(self):
        # Monochrome AgentWatch Command Deck capsule button styling matching web/:
        # #0A0A0A fill, #262626 crisp border, #FAFAFA bold label; #141414+#FFFFFF on hover;
        # high-contrast #FFFFFF+#000000 when pressed.
        self._button_style = (
            "QPushButton { background-color: rgba(10, 10, 10, 242); color: #FAFAFA; "
            "border: 1.2px solid #262626; border-radius: 13px; font-family: Consolas; "
            "font-size: 8.5px; font-weight: bold; padding: 1px 3px; }"
            "QPushButton:hover { background-color: rgba(20, 20, 20, 248); border-color: #FFFFFF; color: #FFFFFF; }"
            "QPushButton:pressed { background-color: #FFFFFF; border-color: #FFFFFF; color: #000000; }"
            "QPushButton:focus { border: 1.8px solid #FFFFFF; background-color: rgba(20, 20, 20, 245); }"
            "QPushButton:disabled { color: #525252; border-color: #1A1A1A; background-color: rgba(10, 10, 10, 160); }"
        )
        tooltips = {
            "SYS": "Stream system audio (loopback) to the Neural Hub",
            "SCAN": "Capture the screen and run optical analysis",
            "MIC": "Stream live microphone audio to the Hub",
            "TASKS": "Show active missions from the local Hub",
            "VOL+": "Increase system volume (local command choke point)",
            "VOL-": "Decrease system volume (local command choke point)",
            "PURGE": "Privacy purge: wipe memories, missions and learning state",
            "HOME": "Go to desktop (high-impact: requires explicit approval)",
            "PATROL": "Toggle autonomous screen-edge patrol",
            "CORRECT": "Teach N.O.V.A. a preferred term or name",
        }
        self._button_specs = [
            ("SYS", "btn_sys", self._on_sys_clicked),
            ("MIC", "btn_mic", self._on_mic_clicked),
            ("VOL+", "btn_vup", lambda: self._run_local_action("volume_up")),
            ("VOL-", "btn_vdn", lambda: self._run_local_action("volume_down")),
            ("HOME", "btn_home", self._on_home_clicked),
            ("SCAN", "btn_scan", self.scan_screen),
            ("TASKS", "btn_tasks", self.show_tasks),
            ("PURGE", "btn_purge", self._on_purge_clicked),
            ("CORRECT", "btn_correct", self.correct_term),
            ("PATROL", "btn_patrol", self.toggle_patrol),
        ]
        left_keys = {"btn_sys", "btn_mic", "btn_vup", "btn_vdn", "btn_home"}
        right_keys = {"btn_scan", "btn_tasks", "btn_purge", "btn_correct"}

        for label, attr, handler in self._button_specs:
            btn = QPushButton(label, self)
            btn.setObjectName(attr)
            btn.setFixedHeight(26)
            sp = btn.sizePolicy()
            sp.setRetainSizeWhenHidden(True)
            btn.setSizePolicy(sp)
            btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(self._button_style)
            btn.setToolTip(tooltips[label])
            btn.setAccessibleName(f"N.O.V.A. {label}")
            btn.setIcon(_make_button_icon(attr))
            btn.setIconSize(QSize(9, 9))
            btn.clicked.connect(handler)
            setattr(self, attr, btn)
            if attr in left_keys:
                btn.setFixedWidth(58)
                self.left_col.addWidget(btn)
            elif attr in right_keys:
                btn.setFixedWidth(72)
                self.right_col.addWidget(btn)
            else:
                # Bottom center: PATROL
                btn.setFixedWidth(96)
                self.bottom_row.insertWidget(1, btn)

        self.left_col.addStretch(1)
        self.right_col.addStretch(1)

        self.card.approve_btn.clicked.connect(self.approve_pending_command)
        self.card.cancel_btn.clicked.connect(self.reject_pending_command)

    def _apply_mask(self):
        """Composite click-through mask covering only floating robot, buttons, and pills.

        On live non-offscreen Windows desktops (e.g. 250% DPI), layered
        WA_TranslucentBackground already handles per-pixel alpha transparency and
        click-through without GDI QRegion fractional-DPI border clipping.
        """
        disable_mask = os.environ.get("NOVA_HUD_DISABLE_MASK", "").strip() == "1"
        enable_live_mask = os.environ.get("NOVA_HUD_ENABLE_MASK", "").strip() == "1"
        if disable_mask or (not self._platform_is_offscreen() and not enable_live_mask):
            self.clearMask()
            return
        region = QRegion()
        if self.layout() is not None:
            self.layout().activate()

        # 1. Floating capsule buttons (rounded pill shapes, generously padded for HiDPI)
        for _, attr, _ in getattr(self, "_button_specs", []):
            btn = getattr(self, attr, None)
            if btn is not None and btn.isVisible():
                g = btn.geometry()
                if not g.isEmpty():
                    path = QPainterPath()
                    path.addRoundedRect(QRectF(g).adjusted(-2, -2, 2, 2), g.height() / 2.0 + 1.0, g.height() / 2.0 + 1.0)
                    region = region.united(QRegion(path.toFillPolygon().toPolygon()))

        # 2. Central robot companion + holographic ring aura (generous ellipse for HiDPI safety)
        orb = getattr(self, "orb", None)
        if orb is not None:
            og = orb.geometry()
            if not og.isEmpty():
                cx = og.left() + og.width() / 2.0
                cy = og.top() + og.height() * 0.50
                rx = og.width() * 0.54
                ry = og.height() * 0.51
                path = QPainterPath()
                path.addEllipse(QPointF(cx, cy), rx, ry)
                region = region.united(QRegion(path.toFillPolygon().toPolygon()))

        # 3. Compact header/footer/toast status pills
        for lbl_name, radius in (("title_lbl", 7), ("status_lbl", 7), ("footer_lbl", 6), ("toast_lbl", 6)):
            lbl = getattr(self, lbl_name, None)
            if lbl is not None and lbl.isVisible():
                if lbl_name == "footer_lbl" and getattr(self, "toast_lbl", None) is not None and self.toast_lbl.isVisible():
                    continue
                lg = lbl.geometry()
                if not lg.isEmpty():
                    path = QPainterPath()
                    path.addRoundedRect(QRectF(lg).adjusted(-2, -2, 2, 2), radius, radius)
                    region = region.united(QRegion(path.toFillPolygon().toPolygon()))

        if region.isEmpty():
            region = _rounded_region(self.width(), self.height(), PANEL_RADIUS, 1)
        self.setMask(region)

    def _set_controls_visible(self, visible: bool) -> None:
        """Show or hide ONLY the capsule buttons & header/footer chrome (robot stays visible)."""
        show = bool(visible)
        if hasattr(self, "orb"):
            self.orb.setVisible(True)
        for lbl_name in ("title_lbl", "status_lbl", "footer_lbl"):
            lbl = getattr(self, lbl_name, None)
            if lbl is not None:
                lbl.setVisible(show)
        for _, attr, _ in getattr(self, "_button_specs", []):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setVisible(show)
        self._apply_mask()

    def _edge_peek_enabled(self) -> bool:
        return os.environ.get("NOVA_HUD_EDGE_PEEK", "1").strip() != "0"

    def _idle_hide_enabled(self) -> bool:
        return os.environ.get("NOVA_HUD_IDLE_HIDE", "1").strip() != "0"

    def _robot_screen_rect(self):
        """Global screen rect of the OrbCanvas (used for hover-wake while buttons are hidden)."""
        orb = getattr(self, "orb", None)
        if orb is None or orb.geometry().isEmpty():
            return self.frameGeometry()
        top_left = self.mapToGlobal(orb.pos())
        return orb.rect().translated(top_left).adjusted(-6, -6, 6, 6)

    def _compute_edge_peek_target(self, geo, sway_px: int = 0) -> QPoint:
        """Tuck hidden wing + half torso off-edge so only the tilted peeking head/eyes poke out."""
        base = self._clamp_to_available_geometry(
            self._peek_base_position if not self._peek_base_position.isNull() else self.pos()
        )
        orb = getattr(self, "orb", None)
        orb_left = orb.x() if orb is not None and not orb.geometry().isEmpty() else (self.width() - ORB_WIDTH) // 2
        orb_w = orb.width() if orb is not None and not orb.geometry().isEmpty() else ORB_WIDTH
        orb_right = orb_left + orb_w
        visible_robot = min(orb_w, max(60, PEEK_VISIBLE_WIDTH))
        depth = max(0, min(10, abs(int(sway_px))))
        left_dist = abs(base.x() - geo.left())
        right_dist = abs((base.x() + self.width()) - (geo.right() + 1))
        if left_dist <= right_dist:
            self._peek_side = "left"
            target_x = geo.left() - (orb_right - visible_robot) - depth
        else:
            self._peek_side = "right"
            target_x = geo.right() + 1 - (orb_left + visible_robot) + depth
        target_y = max(geo.top(), min(base.y(), geo.bottom() - self.height() + 1))
        return QPoint(target_x, target_y)

    def _enter_sleep_mode(self) -> None:
        """Hide icons/buttons on idle and tilt robot into 135-deg edge hide-and-seek."""
        if self._sleeping:
            return
        if not self._edge_peek_enabled() and not self._idle_hide_enabled():
            return
        now = time.monotonic()
        if self._last_state_toggle and (now - self._last_state_toggle) < SLEEP_DEBOUNCE_SECONDS:
            return
        self._last_state_toggle = now
        screen = self._screen_for_window() or QApplication.primaryScreen()
        self._peek_base_position = self._clamp_to_available_geometry(self.pos(), screen)
        self._sleeping = True
        self._peek_active = self._edge_peek_enabled()
        if self._idle_hide_enabled():
            self._set_controls_visible(False)
        else:
            self._set_controls_visible(True)
        self.setWindowOpacity(1.0)
        if self._edge_peek_enabled() and screen is not None:
            self._peek_target_position = self._compute_edge_peek_target(screen.availableGeometry())
            self.peek_tilt = -PEEK_INCLINE_DEG if self._peek_side == "right" else PEEK_INCLINE_DEG
        else:
            self._peek_target_position = QPoint(self._peek_base_position)
            self.peek_tilt = 0.0
        _log_hud_debug(
            f"EDGE_PEEK_ENTER pid={os.getpid()} base=({self._peek_base_position.x()},{self._peek_base_position.y()}) "
            f"target=({self._peek_target_position.x()},{self._peek_target_position.y()}) "
            f"side={self._peek_side} tilt={self.peek_tilt:.1f} "
            f"edge_peek={self._edge_peek_enabled()} idle_hide={self._idle_hide_enabled()} "
            f"controls_hidden={self._idle_hide_enabled()} opacity={self.windowOpacity():.2f}"
        )
        self._sync_clock_state()
        self.orb.update()

    def _wake_controls(self) -> None:
        """Return upright from edge hide-and-seek to docked position and show all 10 capsule buttons."""
        changed = self._sleeping or self._peek_active
        now = time.monotonic()
        if changed and self._last_state_toggle and (now - self._last_state_toggle) < SLEEP_DEBOUNCE_SECONDS:
            return
        self._sleeping = False
        self._peek_active = False
        self.peek_tilt = 0.0
        self.setWindowOpacity(1.0)
        if changed:
            self._last_state_toggle = now
            self._set_controls_visible(True)
            if not self._peek_base_position.isNull():
                restored = self._clamp_to_available_geometry(self._peek_base_position)
                self._move_clamped(restored)
                self._peek_base_position = QPoint(restored)
                self._peek_target_position = QPoint(restored)
            _log_hud_debug(
                f"EDGE_PEEK_WAKE pid={os.getpid()} pos=({self.x()},{self.y()}) controls_hidden=False opacity={self.windowOpacity():.2f}"
            )
        self._idle_started = now
        self._last_mouse_pos = QCursor.pos()
        if changed:
            self._ensure_topmost()
            self._sync_clock_state()
            self.orb.update()

    def _ensure_topmost(self) -> None:
        """Keep Frameless + WindowStaysOnTopHint + Tool pinned across focus changes without stealing focus."""
        required = (
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        if (self.windowFlags() & required) != required:
            was_visible = self.isVisible()
            self.setWindowFlags(required)
            if was_visible:
                self.show()
        if not self._sleeping:
            self._ensure_on_screen()
        if self.isVisible():
            if sys.platform == "win32" and not self._platform_is_offscreen():
                try:
                    # HWND_TOPMOST=-1, SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE (0x0013)
                    ctypes.windll.user32.SetWindowPos(int(self.winId()), -1, 0, 0, 0, 0, 0x0013)
                except Exception:
                    self.raise_()
            else:
                self.raise_()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        _log_hud_debug(
            f"FOCUS_OUT pid={os.getpid()} visible={self.isVisible()} pos=({self.x()},{self.y()}) sleeping={self._sleeping}"
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._platform_is_offscreen() and self.isVisible() and self.drag_offset is None:
            self._ensure_on_screen()
        self._apply_mask()

    def moveEvent(self, event):
        super().moveEvent(event)
        if self._clamping_move or self._platform_is_offscreen() or not self.isVisible():
            return
        if self.drag_offset is not None or (self._sleeping and self._edge_peek_enabled()):
            return
        self._ensure_on_screen()

    # -- adaptive system light/dark theme helpers -----------------------------
    def _is_light_theme(self) -> bool:
        override = os.environ.get("NOVA_HUD_THEME", "auto").strip().lower()
        if override == "light":
            return True
        if override == "dark":
            return False
        app = QApplication.instance()
        if app is not None:
            try:
                hints = app.styleHints()
                scheme = hints.colorScheme() if hasattr(hints, "colorScheme") else None
                if scheme is not None and hasattr(Qt, "ColorScheme"):
                    if scheme == Qt.ColorScheme.Light:
                        return True
                    if scheme == Qt.ColorScheme.Dark:
                        return False
            except Exception:
                pass
        return False

    # -- status/toast helpers -------------------------------------------------
    def show_toast(self, msg: str, kind: str = "info", ms: int = 2800) -> None:
        text = str(msg or "").strip()
        if not text:
            return
        if self._is_light_theme():
            colors = {
                "warn": ("rgba(255, 251, 235, 248)", "#B45309", "#78350F"),
                "error": ("rgba(255, 241, 242, 248)", "#BE123C", "#881337"),
                "ok": ("rgba(240, 253, 244, 248)", "#15803D", "#14532D"),
                "info": ("rgba(248, 250, 252, 248)", "#475569", "#0F172A"),
            }
        else:
            colors = {
                "warn": ("rgba(10, 10, 10, 248)", "#A1A1AA", "#FAFAFA"),
                "error": ("rgba(16, 6, 8, 248)", "#EF4444", "#FCA5A5"),
                "ok": ("rgba(10, 10, 10, 248)", "#FFFFFF", "#FAFAFA"),
                "info": ("rgba(10, 10, 10, 248)", "#525252", "#FAFAFA"),
            }
        bg, border, fg = colors.get(kind, colors["info"])
        if len(text) > 62:
            text = text[:59].rstrip() + "..."
        self.toast_lbl.setStyleSheet(
            f"QLabel {{ background: {bg}; color: {fg}; border: 1px solid {border}; "
            "border-radius: 6px; padding: 1px 7px; font-family: Consolas; font-size: 8px; font-weight: bold; }"
        )
        self.toast_lbl.setText(text)
        self.toast_lbl.adjustSize()
        max_w = self.width() - 16
        if self.toast_lbl.width() > max_w:
            self.toast_lbl.setFixedWidth(max_w)
        x = max(8, (self.width() - self.toast_lbl.width()) // 2)
        y = max(6, self.height() - self.toast_lbl.height() - 4)
        self.toast_lbl.move(x, y)
        if hasattr(self, "footer_lbl"):
            self.footer_lbl.setStyleSheet(
                "color: transparent; font-family: Consolas; font-size: 8px; background: transparent; border: none;"
            )
        self.toast_lbl.show()
        self.toast_lbl.raise_()
        self._apply_mask()
        self._toast_timer.start(max(600, int(ms)))

    def _hide_toast(self) -> None:
        self.toast_lbl.hide()
        if hasattr(self, "footer_lbl"):
            if self._is_light_theme():
                self.footer_lbl.setStyleSheet(
                    "color: #334155; font-family: Consolas; font-size: 8px; "
                    "background: rgba(248, 250, 252, 240); border: 1px solid #CBD5E1; "
                    "border-radius: 6px; padding: 0px 6px;"
                )
            else:
                self.footer_lbl.setStyleSheet(
                    "color: #A1A1AA; font-family: Consolas; font-size: 8px; "
                    "background: rgba(10, 10, 10, 232); border: 1px solid #262626; "
                    "border-radius: 6px; padding: 0px 6px;"
                )
            self.footer_lbl.setVisible(not (self._sleeping and self._idle_hide_enabled()))
        self._apply_mask()

    def _set_status_badge(self, text: str, color: str) -> None:
        self.status_lbl.setText(text)
        if self._is_light_theme():
            fg = "#0F172A" if color in ("#FAFAFA", "#FFFFFF") else color
            border = "#94A3B8" if color in ("#FAFAFA", "#FFFFFF") else color
            bg = "rgba(248, 250, 252, 242)"
        else:
            fg = color
            border = "#525252" if color == "#FAFAFA" else color
            bg = "rgba(10, 10, 10, 238)"
        self.status_lbl.setStyleSheet(
            f"color: {fg}; font-family: Consolas; font-weight: bold; font-size: 8.5px; "
            f"background: {bg}; border: 1px solid {border}; "
            "border-radius: 7px; padding: 0px 6px;"
        )
        if self.isVisible():
            self._apply_mask()

    def _log_geometry(self, event_name: str) -> None:
        try:
            screen = self._screen_for_window() or QApplication.primaryScreen()
            avail = screen.availableGeometry() if screen is not None else None
            dpr = screen.devicePixelRatio() if screen is not None else 1.0
            mrect = self.mask().boundingRect()
            flags = int(self.windowFlags())
            mask_disabled = os.environ.get("NOVA_HUD_DISABLE_MASK", "").strip() == "1"
            _log_hud_debug(
                f"{event_name} pid={os.getpid()} visible={self.isVisible()} opacity={self.windowOpacity():.2f} "
                f"pos=({self.x()},{self.y()}) size=({self.width()}x{self.height()}) "
                f"avail={None if avail is None else (avail.x(), avail.y(), avail.width(), avail.height())} "
                f"dpr={dpr:.2f} flags=0x{flags:x} mask_disabled={mask_disabled} "
                f"mask_rect=({mrect.x()},{mrect.y()},{mrect.width()}x{mrect.height()})"
            )
        except Exception:
            pass

    # -- show/paint events ----------------------------------------------------
    def showEvent(self, event):
        super().showEvent(event)
        self._bind_window_screen_signal()
        self._ensure_on_screen()
        self._apply_mask()
        self._log_geometry("showEvent")
        self._last_tick = time.monotonic()
        self._sync_clock_state()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._log_geometry("hideEvent")
        self.clock.stop()

    def paintEvent(self, event):
        """Purely transparent backdrop — only robot, capsule buttons, and pills render."""
        del event
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.GlobalColor.transparent)
        p.end()

    # -- screen / multi-monitor / position persistence ------------------------
    def _platform_is_offscreen(self) -> bool:
        try:
            return QApplication.platformName().lower() == "offscreen"
        except Exception:
            return False

    def _position_file(self) -> Path:
        return runtime_dir() / "hud_position.json"

    def _reset_saved_position(self) -> None:
        try:
            self._position_file().unlink(missing_ok=True)
        except OSError:
            pass

    def _is_within_available_geometry(self, pos: QPoint, screen) -> bool:
        if screen is None:
            return False
        geo = screen.availableGeometry()
        return (
            pos.x() >= geo.left()
            and pos.y() >= geo.top()
            and pos.x() + self.width() <= geo.right() + 1
            and pos.y() + self.height() <= geo.bottom() + 1
        )

    def _restore_or_dock(self) -> None:
        restored = False
        if not self._platform_is_offscreen() and os.environ.get("NOVA_HUD_RESTORE_POSITION", "1").strip() != "0":
            restored = self._restore_saved_position()
        if not restored:
            self._dock_to_screen()
        self._ensure_on_screen()

    def _restore_saved_position(self) -> bool:
        try:
            data = json.loads(self._position_file().read_text(encoding="utf-8"))
            x, y = int(data["x"]), int(data["y"])
        except (OSError, ValueError, TypeError, KeyError):
            return False
        target = QPoint(x, y)
        screen = QApplication.screenAt(target + QPoint(self.width() // 2, self.height() // 2))
        if screen is None or not self._is_within_available_geometry(target, screen):
            # Saved on a disconnected monitor or out of bounds: reset saved file and dock.
            self._reset_saved_position()
            return False
        clamped = self._clamp_to_available_geometry(target, screen)
        self._move_clamped(clamped)
        self._peek_base_position = QPoint(clamped)
        self._peek_target_position = QPoint(clamped)
        return True

    def _move_clamped(self, pos: QPoint) -> None:
        self._clamping_move = True
        try:
            self.move(pos)
        finally:
            self._clamping_move = False

    def _ensure_on_screen(self, screen=None) -> None:
        screen = screen or self._screen_for_window() or QApplication.primaryScreen()
        if screen is None:
            return
        clamped = self._clamp_to_available_geometry(self.pos(), screen)
        if clamped != self.pos():
            self._move_clamped(clamped)
            self._peek_base_position = QPoint(clamped)
            self._peek_target_position = QPoint(clamped)

    def _save_position(self) -> None:
        if self._platform_is_offscreen() or os.environ.get("NOVA_HUD_SAVE_POSITION", "1").strip() == "0":
            return
        try:
            screen = self._screen_for_window()
            payload = {
                "x": int(self.x()),
                "y": int(self.y()),
                "screen": screen.name() if screen is not None else "",
                "updated_at": int(time.time()),
            }
            path = self._position_file()
            tmp = path.with_suffix(f".json.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass

    def _screen_for_window(self):
        center = self.frameGeometry().center()
        return QApplication.screenAt(center) or QApplication.primaryScreen()

    def _screen_for_point(self, point: QPoint):
        return QApplication.screenAt(point) or QApplication.primaryScreen()

    def _clamp_to_available_geometry(self, pos: QPoint, screen=None) -> QPoint:
        screen = screen or self._screen_for_point(pos + QPoint(self.width() // 2, self.height() // 2))
        if screen is None:
            return pos
        geo = screen.availableGeometry()
        x = max(geo.left(), min(pos.x(), geo.right() - self.width() + 1))
        y = max(geo.top(), min(pos.y(), geo.bottom() - self.height() + 1))
        return QPoint(x, y)

    def _dock_to_screen(self, screen=None) -> None:
        screen = screen or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = max(geo.left(), geo.right() - self.width() - DOCK_MARGIN + 1)
        y = max(geo.top(), geo.bottom() - self.height() - DOCK_MARGIN + 1)
        self._move_clamped(QPoint(x, y))
        self._peek_base_position = QPoint(x, y)
        self._peek_target_position = QPoint(x, y)

    def _snap_to_nearest_edge(self) -> None:
        screen = self._screen_for_window()
        if screen is None:
            return
        geo = screen.availableGeometry()
        pos = self._clamp_to_available_geometry(self.pos(), screen)
        left = abs(pos.x() - geo.left())
        right = abs(geo.right() - (pos.x() + self.width() - 1))
        top = abs(pos.y() - geo.top())
        bottom = abs(geo.bottom() - (pos.y() + self.height() - 1))
        nearest = min((left, "left"), (right, "right"), (top, "top"), (bottom, "bottom"))[1]
        x, y = pos.x(), pos.y()
        if nearest == "left":
            x = geo.left() + DOCK_MARGIN
        elif nearest == "right":
            x = geo.right() - self.width() - DOCK_MARGIN + 1
        elif nearest == "top":
            y = geo.top() + DOCK_MARGIN
        else:
            y = geo.bottom() - self.height() - DOCK_MARGIN + 1
        x = max(geo.left() + DOCK_MARGIN, min(x, geo.right() - self.width() - DOCK_MARGIN + 1))
        y = max(geo.top() + DOCK_MARGIN, min(y, geo.bottom() - self.height() - DOCK_MARGIN + 1))
        snapped = self._clamp_to_available_geometry(QPoint(x, y), screen)
        self._move_clamped(snapped)
        self._peek_base_position = QPoint(snapped)
        self._peek_target_position = QPoint(snapped)
        self._save_position()

    def _bind_window_screen_signal(self) -> None:
        if self._window_screen_bound:
            return
        handle = self.windowHandle()
        if handle is None:
            return
        try:
            handle.screenChanged.connect(self._on_screen_geometry_changed)
            self._window_screen_bound = True
        except Exception:
            pass

    def _bind_screen_signals(self) -> None:
        app = QApplication.instance()
        if app is None:
            return
        for screen in QApplication.screens():
            self._bind_single_screen(screen)
        try:
            app.screenAdded.connect(self._bind_single_screen)
            app.primaryScreenChanged.connect(self._on_primary_screen_changed)
        except Exception:
            pass

    def _bind_single_screen(self, screen) -> None:
        if screen is None:
            return
        key = id(screen)
        if key in self._bound_screens:
            return
        self._bound_screens.add(key)
        for signal_name in (
            "availableGeometryChanged",
            "geometryChanged",
            "logicalDotsPerInchChanged",
            "physicalDotsPerInchChanged",
        ):
            signal = getattr(screen, signal_name, None)
            if signal is not None:
                try:
                    signal.connect(self._on_screen_geometry_changed)
                except Exception:
                    pass

    def _on_primary_screen_changed(self, *args) -> None:
        del args
        self._on_screen_geometry_changed()

    def _on_screen_geometry_changed(self, *args) -> None:
        del args
        if not self.isVisible() or self._platform_is_offscreen():
            return
        screen = self._screen_for_window() or QApplication.primaryScreen()
        if self.drag_offset is None and not self.patrol_mode:
            self._ensure_on_screen(screen)
        self._apply_mask()
        self.update()


    # -- local actions (all routed through core.command_executor) -------------

    def _present_card(self, header: str, content: str) -> None:
        self.card_update.emit("present", header, content)

    def _run_local_action(self, cmd: str, confirmed: bool = False) -> str:
        self._restore_full_window()
        detail = run_spoke_action(cmd, confirmed=confirmed is True)
        self.footer_lbl.setText(f"STATE: {cmd} // {detail[:38]}")
        kind = "ok" if ("executed" in detail.lower() or "approved" in detail.lower()) else "warn"
        if "blocked" in detail.lower() or "held" in detail.lower():
            kind = "error"
        self.show_toast(detail, kind, 2600)
        QTimer.singleShot(3200, self._refresh_footer)
        return detail

    def _on_hub_command(self, cmd: str, confirmed: bool) -> None:
        self._restore_full_window()
        detail = run_spoke_action(cmd, confirmed=confirmed is True)
        self.footer_lbl.setText(f"STATE: {cmd} // {detail[:38]}")
        lowered = detail.lower()
        kind = "error" if ("blocked" in lowered or "held" in lowered) else "ok"
        self.show_toast(detail, kind, 2600)
        QTimer.singleShot(3200, self._refresh_footer)

    def _on_sys_clicked(self):
        self.toggle_capture(loopback=True)

    def _on_mic_clicked(self):
        self.toggle_capture(loopback=False)

    def _on_home_clicked(self):
        # High-impact command: explicit dark-card approval required in the HUD.
        self._restore_full_window()
        self._begin_confirmation(
            "go_home",
            "HIGH-IMPACT COMMAND // GO_HOME\n\n"
            "Minimize all windows and return to the desktop (Win+D)?\n"
            "This local OS action requires explicit approval and will auto-deny "
            f"after {int(APPROVAL_TIMEOUT_SECONDS)}s.",
            "local",
        )

    def toggle_patrol(self):
        self._restore_full_window()
        self.patrol_mode = not self.patrol_mode
        self.btn_patrol.setText("LOCK" if self.patrol_mode else "PATROL")
        if self.patrol_mode:
            self._peek_active = False
            self.setWindowOpacity(1.0)
            self.show_toast("AUTONOMOUS EDGE PATROL ACTIVE", "info", 1800)
        else:
            clamped = self._clamp_to_available_geometry(self.pos())
            self.move(clamped)
            self._peek_base_position = QPoint(clamped)
            self._peek_target_position = QPoint(clamped)
            self.show_toast("PATROL LOCKED", "info", 1400)
        self._refresh_footer()
        self._sync_clock_state()

    # -- hub communication ----------------------------------------------------
    def _hub_headers(self) -> dict:
        token = os.environ.get("NOVA_ACCESS_TOKEN", "").strip()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        return headers

    def _format_hub_error(self, exc: Exception) -> str:
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code in (401, 403):
                return "AUTH ERROR — check NOVA_ACCESS_TOKEN"
            detail = ""
            try:
                raw = exc.read().decode("utf-8", errors="replace")[:200]
                try:
                    parsed = json.loads(raw)
                    detail = str(parsed.get("detail", raw)) if isinstance(parsed, dict) else raw
                except ValueError:
                    detail = raw
            except Exception:
                detail = ""
            return f"Hub rejected request ({exc.code})" + (f": {detail}" if detail else "")
        if isinstance(exc, urllib.error.URLError) or isinstance(exc, TimeoutError):
            return "HUB OFFLINE — unable to reach Neural Hub"
        return str(exc) or type(exc).__name__

    def _hub_request(self, path: str, method: str = "GET", payload: Optional[dict] = None) -> dict:
        url = _hub_http_base() + path
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers=self._hub_headers(), method=method)
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def _hub_upload(
        self,
        path: str,
        *,
        fields: dict,
        file_bytes: bytes,
        filename: str,
        content_type: str,
    ) -> dict:
        boundary = "----NovaBoundary" + uuid.uuid4().hex
        body = bytearray()
        for key, value in fields.items():
            body.extend(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode(
                    "utf-8"
                )
            )
        body.extend(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        body.extend(file_bytes)
        body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        headers = self._hub_headers()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        request = urllib.request.Request(
            _hub_http_base() + path, data=bytes(body), headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))

    def _require_online(self, action_label: str) -> bool:
        if self.online:
            return True
        message = "HUB OFFLINE — reconnecting in background"
        if "AUTH" in self._link_label.upper():
            message = "AUTH REQUIRED — check NOVA_ACCESS_TOKEN"
        self.show_toast(message, "warn", 2800)
        self._present_card("LINK OFFLINE", f"Neural Hub offline.\n{action_label} is unavailable until the link reconnects.")
        return False

    # -- approval card flow ---------------------------------------------------
    def _apply_card_update(self, kind: str, header: str, content: str):
        if kind == "confirmation":
            self._begin_confirmation(header, content, "hub")
        else:
            # Never overwrite an approval card that is still awaiting a decision.
            if self._approval_context and self.card.current_command:
                self.show_toast(f"{header} ready", "info", 1800)
                return
            self.card.present(content, self.pos(), header)

    def _begin_confirmation(self, cmd: str, summary: str, context: str) -> None:
        self._restore_full_window()
        self._pending_command = cmd
        self._approval_context = context
        self.card.show_confirmation(
            summary,
            cmd,
            self.pos(),
            timeout_seconds=APPROVAL_TIMEOUT_SECONDS,
            on_timeout=self._on_approval_timeout,
        )

    def on_confirmation_request(self, cmd: str):
        cmd = (cmd or "").strip().lower()
        if not cmd:
            return
        self._restore_full_window()
        self._begin_confirmation(
            cmd,
            f"HIGH-IMPACT COMMAND // {cmd.upper()}\n\n"
            f"High-impact command '{cmd.upper()}' requires your explicit confirmation.\n"
            "Approve to dispatch it through the secure Hub command choke point, or Deny. "
            f"Auto-denies after {int(APPROVAL_TIMEOUT_SECONDS)}s.",
            "hub",
        )

    def approve_pending_command(self):
        cmd = self._pending_command or self.card.current_command
        context = self._approval_context or "hub"
        if not cmd:
            return
        self._pending_command = None
        self._approval_context = None

        if context == "local":
            self.card.set_busy(False)
            detail = run_spoke_action(cmd, confirmed=True)
            self.footer_lbl.setText(f"STATE: {cmd} // {detail[:38]}")
            kind = "error" if ("blocked" in detail.lower() or "held" in detail.lower()) else "ok"
            self.card.present(f"{cmd.upper()} approved.\n{detail}", self.pos(), "COMMAND APPROVED")
            self.show_toast(detail, kind, 2600)
            QTimer.singleShot(3200, self._refresh_footer)
            return

        if not self.online:
            self.card.set_busy(False)
            self.card.present(
                "Neural Hub is offline. Approval could not be delivered.", self.pos(), "APPROVAL FAILED"
            )
            self.show_toast("HUB OFFLINE — approval not sent", "warn", 2800)
            return

        self.card.set_busy(True)

        if context == "purge":
            def purge_worker():
                try:
                    result = self._hub_request("/api/compliance/purge", "POST", {"confirm": True})
                    content = (
                        "Memory vault purged.\n"
                        f"Episodes deleted: {result.get('episodes_deleted', 0)}\n"
                        f"Missions deleted: {result.get('missions_deleted', 0)}"
                    )
                    self.card_update.emit("present", "PRIVACY PURGE", content)
                    self.notice.emit("Vault purged", "ok")
                except Exception as exc:
                    detail = self._format_hub_error(exc)
                    self.card_update.emit("present", "PRIVACY PURGE", "Purge failed: " + detail)
                    self.notice.emit(detail, "error")

            threading.Thread(target=purge_worker, daemon=True).start()
            return

        def worker():
            try:
                result = self._hub_request(
                    "/api/spokes/dispatch", "POST", {"command": cmd, "confirmed": True}
                )
                if result.get("status") == "confirmation_required":
                    self.card_update.emit(
                        "present",
                        "APPROVAL FAILED",
                        f"{cmd.upper()} was not accepted; confirmation was not applied.",
                    )
                    return
                self.card_update.emit(
                    "present",
                    "COMMAND APPROVED",
                    f"{cmd.upper()} -> {result.get('status', 'dispatched')} "
                    f"(delivered: {result.get('count', 0)})",
                )
                self.notice.emit(f"{cmd.upper()} dispatched", "ok")
            except Exception as exc:
                detail = self._format_hub_error(exc)
                self.card_update.emit("present", "APPROVAL FAILED", detail)
                self.notice.emit(detail, "error")

        threading.Thread(target=worker, daemon=True).start()

    def reject_pending_command(self):
        self._pending_command = None
        self._approval_context = None
        self.card.set_busy(False)
        self.card.present("High-impact command denied.", self.pos(), "COMMAND CANCELLED")
        self.show_toast("Command denied", "warn", 1800)

    def _on_approval_timeout(self) -> None:
        self._pending_command = None
        self._approval_context = None
        self.card.set_busy(False)
        self.card.present("Approval timed out — high-impact command denied.", self.pos(), "CONFIRMATION TIMED OUT")
        self.show_toast("Approval timed out — denied", "warn", 2600)

    # -- HUD actions (v5 Hub API) ---------------------------------------------

    def scan_screen(self) -> None:
        self._restore_full_window()
        if not self._require_online("Screen scan"):
            return
        self._present_card("SCREEN SCAN", "Capturing screen for vision analysis...")

        # Qt screen capture must happen on the GUI thread before handing bytes
        # to the background upload worker.
        screen = QApplication.primaryScreen()
        try:
            pixmap = screen.grabWindow(0) if screen is not None else None
            if pixmap is None or pixmap.isNull():
                raise RuntimeError("Screen capture unavailable")
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if not pixmap.save(buffer, "PNG"):
                raise RuntimeError("Failed to encode screen capture")
            png_bytes = bytes(buffer.data())
            buffer.close()
        except Exception as exc:
            self._present_card("SCREEN SCAN", "Scan unavailable: " + str(exc))
            self.show_toast("Screen capture failed", "error", 2400)
            return

        def worker() -> None:
            try:
                result = self._hub_upload(
                    "/api/vision/analyze",
                    fields={
                        "prompt": "Analyze this Windows screen snapshot for visible errors, code issues, and the next practical action.",
                        "platform": "windows-hud",
                    },
                    file_bytes=png_bytes,
                    filename="screen.png",
                    content_type="image/png",
                )
                summary = result.get("roman_urdu_summary", "No analysis returned.")
                extracted = result.get("extracted_text", "")
                content = summary + (("\n\nOCR:\n" + extracted) if extracted else "")
                self.card_update.emit(
                    "present", "VISION SCAN // " + str(result.get("model_used", "")), content
                )
            except Exception as exc:
                detail = self._format_hub_error(exc)
                self.card_update.emit("present", "SCREEN SCAN", "Scan unavailable: " + detail)
                self.notice.emit(detail, "error")

        threading.Thread(target=worker, daemon=True).start()

    def show_tasks(self) -> None:
        self._restore_full_window()
        if not self._require_online("Mission list"):
            return

        def worker() -> None:
            try:
                data = self._hub_request("/api/missions?status=active")
                missions = data.get("missions", [])
                lines = ["ACTIVE MISSIONS"]
                if missions:
                    for mission in missions:
                        due = mission.get("due_hint", "")
                        suffix = f" ({due})" if due else ""
                        lines.append(
                            f"• [{str(mission.get('priority', 'medium')).upper()}] "
                            f"{mission.get('title', '')}{suffix}"
                        )
                else:
                    lines.append("• No active missions")
                self.card_update.emit("present", "TACTICAL MISSIONS", "\n".join(lines))
            except Exception as exc:
                detail = self._format_hub_error(exc)
                self.card_update.emit("present", "TACTICAL MISSIONS", "Tasks unavailable: " + detail)
                self.notice.emit(detail, "error")

        threading.Thread(target=worker, daemon=True).start()

    def _on_purge_clicked(self):
        self.purge_data()

    def purge_data(self) -> None:
        self._restore_full_window()
        if not self._require_online("Privacy purge"):
            return
        self._begin_confirmation(
            "privacy_purge",
            "HIGH-IMPACT COMMAND // PRIVACY PURGE\n\n"
            "Permanently delete ALL episodic memories, missions and learned corrections?\n"
            "This cannot be undone. Approve or Deny.",
            "purge",
        )

    def correct_term(self) -> None:
        self._restore_full_window()
        if not self._require_online("Personal lexicon correction"):
            return
        self.correction_dialog.open_near(self.pos())

    def _submit_correction(self, wrong: str, correct: str) -> None:
        if not self.online:
            self.show_toast("HUB OFFLINE — correction not sent", "warn", 2600)
            return

        def worker() -> None:
            try:
                self._hub_request(
                    "/api/learn/correction",
                    "POST",
                    {"wrong": wrong, "correct": correct},
                )
                self.card_update.emit(
                    "present",
                    "PERSONAL LEXICON",
                    f"Learned correction:\n{wrong} -> {correct}",
                )
                self.notice.emit("Correction learned", "ok")
            except Exception as exc:
                detail = self._format_hub_error(exc)
                self.card_update.emit("present", "PERSONAL LEXICON", "Correction failed: " + detail)
                self.notice.emit(detail, "error")

        threading.Thread(target=worker, daemon=True).start()

    # -- audio capture toggles ------------------------------------------------
    def _set_capture_buttons(self, loopback: Optional[bool] = None) -> None:
        if loopback is None:
            self.btn_sys.setText("SYS")
            self.btn_mic.setText("MIC")
        else:
            self.btn_sys.setText("STOP" if loopback else "SYS")
            self.btn_mic.setText("STOP" if not loopback else "MIC")

    def toggle_capture(self, loopback: bool):
        self._restore_full_window()
        if not self.capture.active:
            if not self.online:
                self.show_toast("HUB OFFLINE — cannot stream audio", "warn", 2600)
                self._present_card(
                    "LINK OFFLINE",
                    f"Neural Hub offline.\nReconnecting to {HUB_WS_URL}...",
                )
                return
            if self.capture.start(loopback=loopback):
                self._set_capture_buttons(loopback)
                src = "SYSTEM AUDIO" if loopback else "LIVE MICROPHONE"
                self._present_card(
                    f"ACTIVE CAPTURE // {src}",
                    f"Streaming 16kHz PCM from {src}...\nPress STOP to decode.",
                )
                self.on_state("listening")
                self._sync_clock_state()
            return

        self.capture.stop()
        self._set_capture_buttons(None)
        self._present_card("NEURAL PROCESSING", "Neural Hub decoding Roman Urdu...")
        self.on_state("thinking")
        self._sync_clock_state()

    # -- hub signal handlers ---------------------------------------------------
    def on_link(self, ok: bool, label: str):
        self.online = bool(ok)
        self._link_label = str(label or "")
        if ok:
            self._set_status_badge("● ONLINE", "#FAFAFA")
            if not self._was_online:
                self.show_toast("NEURAL LINK ONLINE", "ok", 1800)
            self._was_online = True
            self._offline_toast_shown = False
            self._auth_toast_shown = False
        else:
            upper = self._link_label.upper()
            if "AUTH" in upper:
                self._set_status_badge("● AUTH ERROR", "#EF4444")
                if not self._auth_toast_shown:
                    self._auth_toast_shown = True
                    self.show_toast("AUTH REQUIRED — check NOVA_ACCESS_TOKEN", "error", 4200)
            else:
                self._set_status_badge("● OFFLINE", "#A1A1AA")
                if not self._offline_toast_shown:
                    self._offline_toast_shown = True
                    self.show_toast("HUB OFFLINE — reconnecting in background", "warn", 2600)
            if self._was_online or self.capture.active:
                self._was_online = False
            if self.capture.active:
                self.capture.stop()
            self._set_capture_buttons(None)
        self.setToolTip(f"N.O.V.A. OS — {label} ({_hub_http_base()})")
        self._refresh_footer()
        self._sync_clock_state()
        self.orb.update()

    def _refresh_footer(self):
        if self.online:
            link = "online"
        elif "AUTH" in self._link_label.upper():
            link = "auth required"
        else:
            link = "offline"
        self.footer_lbl.setText(f"STATE: {self.state} // LINK: {link}")

    def on_state(self, new_state: str):
        state = str(new_state or "idle").strip().lower() or "idle"
        self.state = state
        self._refresh_footer()
        if new_state != "idle":
            self._restore_full_window()
        if state in ("happy", "alert", "excited"):
            QTimer.singleShot(4500, self._reset_idle_state)
        self._sync_clock_state()
        self.orb.update()

    def _reset_idle_state(self):
        if self.state in ("happy", "alert", "excited"):
            self.state = "idle"
            self._refresh_footer()
            self._sync_clock_state()
            self.orb.update()

    def on_telemetry(self, data: dict):
        if not isinstance(data, dict):
            return
        ms = data.get("latency_ms", 0)
        hits = data.get("memory_hits", 0)
        cmd = data.get("spoke_command", "none")
        self.on_state(data.get("robot_state", "happy"))
        pending = str(data.get("pending_command", "") or "").strip().lower()
        if data.get("command_confirmation_required") and pending and pending != "none":
            # Never hide an approval card that is already awaiting the operator.
            if self.card.current_command != pending or self._approval_context != "hub":
                self.on_confirmation_request(pending)
            return
        hdr = f"DECODED // {ms}ms // MEM:{hits}"
        if cmd and cmd != "none":
            hdr += f" // EXEC:{str(cmd).upper()}"
        self._present_card(hdr, str(data.get("formatted_display", "")))

    def on_fault(self, err: str):
        message = str(err or "Unknown fault")
        self.state = "alert"
        self._restore_full_window()
        self._set_capture_buttons(None)
        self._refresh_footer()
        self._present_card("SYSTEM FAULT", message)
        self.show_toast(message, "error", 3000)
        self._sync_clock_state()
        self.orb.update()

    # -- global hotkey (opt-in) ------------------------------------------------
    def _register_global_hotkey(self):
        # Opt-in global hotkey (Ctrl+Alt+N) via NOVA_ENABLE_GLOBAL_HOTKEY=1.
        if os.environ.get("NOVA_ENABLE_GLOBAL_HOTKEY", "").strip() != "1":
            return
        if sys.platform != "win32":
            return
        try:
            user32 = ctypes.windll.user32
            if not user32.RegisterHotKey(int(self.winId()), HOTKEY_ID, MOD_ALT | MOD_CONTROL, VK_N):
                return
            self._global_hotkey_id = HOTKEY_ID
            self._install_hotkey_hook()
        except Exception:
            self._global_hotkey_id = None
            return

    def _install_hotkey_hook(self):
        from ctypes import CFUNCTYPE, c_int, c_uint, c_long

        HookProcType = CFUNCTYPE(c_int, c_int, c_uint, c_long)

        def hook(nCode, wParam, lParam):
            if wParam == WM_HOTKEY:
                # Ctrl+Alt+N pressed: restore the full window.
                QTimer.singleShot(0, self._restore_full_window)
            return 0

        hook_cb = HookProcType(hook)
        if not ctypes.windll.user32.SetWindowsHookExW(int(self.winId()), hook_cb, WH_GETMESSAGE, 0):
            return
        self._hotkey_hook_installed = True
        self._hotkey_hook_cb = hook_cb
        _HOTKEY_HOOK_CALLBACKS.add(hook_cb)

    def _unregister_global_hotkey(self):
        if self._global_hotkey_id is not None and sys.platform == "win32":
            try:
                ctypes.windll.user32.UnregisterHotKey(int(self.winId()), self._global_hotkey_id)
            except Exception:
                pass
            self._global_hotkey_id = None
        if self._hotkey_hook_installed and sys.platform == "win32":
            try:
                ctypes.windll.user32.UnhookWindowsHookEx(self._hotkey_hook_cb)
            except Exception:
                pass
            self._hotkey_hook_installed = False
            if self._hotkey_hook_cb is not None:
                _HOTKEY_HOOK_CALLBACKS.discard(self._hotkey_hook_cb)
                self._hotkey_hook_cb = None

    # -- screen-edge peek / sleep-wake ----------------------------------------
    def _restore_full_window(self) -> None:
        self._wake_controls()
        if not self._platform_is_offscreen() and self.isVisible():
            self._ensure_on_screen()

    def enterEvent(self, event):
        del event
        # Hover never opens hidden buttons while idle; only keeps open buttons alive if already awake.
        if not self._sleeping:
            self._idle_started = time.monotonic()

    def leaveEvent(self, event):
        del event
        if not self.capture.active and self.state == "idle":
            self._idle_started = time.monotonic()

    # -- animation / timers ----------------------------------------------------
    def _sync_clock_state(self) -> None:
        if not hasattr(self, "clock"):
            return
        if not self.isVisible():
            # Hidden windows stop animating entirely.
            self.clock.stop()
            return
        peek_moving = (
            self._peek_active
            and self._edge_peek_enabled()
            and not self._peek_target_position.isNull()
            and self.pos() != self._peek_target_position
        )
        busy = (
            self.state != "idle"
            or self.capture.active
            or self.patrol_mode
            or self.drag_offset is not None
            or peek_moving
        )
        if busy:
            interval = 16
        elif self._sleeping:
            interval = 120
        elif not self.online:
            interval = 85
        else:
            interval = 50
        self._clock_interval_ms = interval
        if not self.clock.isActive():
            self.clock.start(interval)
        elif self.clock.interval() != interval:
            self.clock.setInterval(interval)

    def _tick(self):
        now = time.monotonic()
        dt = max(0.001, min(0.12, now - self._last_tick))
        self._last_tick = now
        state = self.state if self.online else "offline"
        speed_map = {
            "idle": 1.8,
            "listening": 3.2,
            "thinking": 4.4,
            "speaking": 3.6,
            "happy": 2.8,
            "calm": 2.0,
            "alert": 4.2,
            "error": 4.2,
            "offline": 0.9,
        }
        self.phase += dt * speed_map.get(state, 2.0)
        ring_speed = {
            "idle": 26.0,
            "listening": 74.0,
            "thinking": 165.0,
            "speaking": 110.0,
            "happy": 55.0,
            "calm": 30.0,
            "alert": 140.0,
            "error": 140.0,
            "offline": 7.0,
        }.get(state, 26.0)
        self.ring_angle = (self.ring_angle + dt * ring_speed) % 360.0

        current_mouse = QCursor.pos()
        hovering_open_ui = (not self._sleeping) and self.frameGeometry().contains(current_mouse)
        if current_mouse != self._last_mouse_pos:
            self._last_mouse_pos = current_mouse
            if hovering_open_ui:
                self._idle_started = now

        active_conditions = (
            self.state != "idle"
            or self.patrol_mode
            or self.capture.active
            or self.drag_offset is not None
            or self.card.isVisible()
            or self.correction_dialog.isVisible()
            or hovering_open_ui
        )
        if active_conditions:
            if self._sleeping or self._peek_active:
                self._wake_controls()
        elif not self.toast_lbl.isVisible() and now - self._idle_started >= PEEK_IDLE_SECONDS:
            if not self._sleeping:
                self._enter_sleep_mode()

        # Steady 135-deg inclined edge hide-and-seek (no back-and-forth sway)
        if self._sleeping and self._edge_peek_enabled() and self.drag_offset is None:
            screen = self._screen_for_window() or QApplication.primaryScreen()
            if screen is not None:
                target = self._compute_edge_peek_target(screen.availableGeometry(), sway_px=0)
                self.peek_tilt = -PEEK_INCLINE_DEG if self._peek_side == "right" else PEEK_INCLINE_DEG
                self._peek_target_position = target
                step = max(1, int(round(360 * dt)))
                dx = target.x() - self.x()
                dy = target.y() - self.y()
                nx = target.x() if abs(dx) <= step else self.x() + (step if dx > 0 else -step)
                ny = target.y() if abs(dy) <= step else self.y() + (step if dy > 0 else -step)
                if nx != self.x() or ny != self.y():
                    self._move_clamped(QPoint(nx, ny))
                elif self._clock_interval_ms != 120:
                    self._sync_clock_state()

        # Autonomous screen-border patrol physics when enabled
        if self.patrol_mode and self.drag_offset is None:
            screen = self._screen_for_window() or QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                step = dt * 60.0
                nx = self.x() + int(round(self.patrol_vx * step))
                ny = self.y() + int(round(self.patrol_vy * step))
                if nx <= geo.left() + 10 or nx >= geo.right() - self.width() - 10:
                    self.patrol_vx *= -1
                    nx = max(geo.left() + 10, min(nx, geo.right() - self.width() - 10))
                if ny <= geo.top() + 10 or ny >= geo.bottom() - self.height() - 10:
                    self.patrol_vy *= -1
                    ny = max(geo.top() + 10, min(ny, geo.bottom() - self.height() - 10))
                self.move(nx, ny)

        self.orb.update()

    # -- mouse drag / chest green LED click-to-open -------------------------
    def _chest_led_center_in_hud(self) -> QPointF:
        """Compute current center of the chest Neural Link LED in HUD widget coordinates."""
        bob = math.sin(self.phase) * 4.5
        cx = ORB_REF_WIDTH / 2.0
        cy = 90.0 + bob
        body_y = cy + 48.0 - bob * 0.35
        px, py = cx, body_y + 22.0
        tilt = float(getattr(self, "peek_tilt", 0.0))
        if abs(tilt) > 0.25:
            piv_x, piv_y = cx, cy + 16.0
            dx, dy = px - piv_x, py - piv_y
            rad = math.radians(tilt)
            rx = (dx * math.cos(rad) - dy * math.sin(rad)) * 0.84
            ry = (dx * math.sin(rad) + dy * math.cos(rad)) * 0.84
            px, py = piv_x + rx, piv_y + ry
        orb = getattr(self, "orb", None)
        if orb is None:
            return QPointF(self.width() / 2.0, self.height() * 0.65)
        scale = min(orb.width() / ORB_REF_WIDTH, orb.height() / ORB_REF_HEIGHT)
        lx = orb.x() + orb.width() / 2.0 + (px - ORB_REF_WIDTH / 2.0) * scale
        ly = orb.y() + orb.height() / 2.0 + (py - ORB_REF_HEIGHT / 2.0) * scale
        return QPointF(lx, ly)

    def _is_chest_led_hit(self, local_pt: QPointF) -> bool:
        center = self._chest_led_center_in_hud()
        dx = float(local_pt.x()) - center.x()
        dy = float(local_pt.y()) - center.y()
        return (dx * dx + dy * dy) <= (CHEST_LED_HIT_RADIUS * CHEST_LED_HIT_RADIUS)

    def _on_single_click(self) -> None:
        if self._double_click_drag or self.drag_offset is not None:
            return
        if not self._is_chest_led_hit(self._press_local):
            return
        self._last_state_toggle = 0.0
        if self._sleeping or self._peek_active:
            self._restore_full_window()
        else:
            self._enter_sleep_mode()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._press_pt = event.globalPosition().toPoint()
            self._press_local = QPointF(event.position())
            self._sync_clock_state()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # Cancel any pending chest click so double-click + drag moves freely without opening icons.
            self._single_click_timer.stop()
            self._double_click_drag = True
            self.drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._press_pt = event.globalPosition().toPoint()
            self._sync_clock_state()

    def mouseMoveEvent(self, event):
        if self.drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            moved = (event.globalPosition().toPoint() - self._press_pt).manhattanLength()
            if moved <= TAP_SLOP_PX:
                return
            self._single_click_timer.stop()
            target = self._clamp_to_available_geometry(event.globalPosition().toPoint() - self.drag_offset)
            self._move_clamped(target)

    def mouseReleaseEvent(self, event):
        if self.drag_offset is not None:
            moved = (event.globalPosition().toPoint() - self._press_pt).manhattanLength()
            was_double = self._double_click_drag
            self.drag_offset = None
            self._double_click_drag = False
            if was_double:
                self._single_click_timer.stop()
                if moved > TAP_SLOP_PX:
                    self._snap_to_nearest_edge()
                    if self._sleeping:
                        self._idle_started = time.monotonic()
            elif moved <= TAP_SLOP_PX:
                # Single-clicking the chest green light toggles the capsule icons cleanly.
                if self._is_chest_led_hit(self._press_local) or self._is_chest_led_hit(event.position()):
                    if self._is_chest_led_hit(event.position()):
                        self._press_local = QPointF(event.position())
                    self._single_click_timer.start()
            else:
                self._single_click_timer.stop()
                self._snap_to_nearest_edge()
                if not self._sleeping:
                    self.show_toast("Position snapped and saved", "info", 1200)
            self._sync_clock_state()

    def closeEvent(self, event):
        self._single_click_timer.stop()
        self.clock.stop()
        self._toast_timer.stop()
        self.capture.stop()
        self.link.shutdown()
        self._unregister_global_hotkey()
        self.card.close()
        self.correction_dialog.close()
        super().closeEvent(event)


def _log_hud_debug(message: str) -> None:
    """Append startup/geometry diagnostics to runtime/hud_debug.log."""
    try:
        log_path = runtime_dir() / "hud_debug.log"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


def _log_hud_crash(prefix: str, exc_type, exc_value, exc_tb) -> None:
    """Append unhandled exceptions to runtime/hud_crash.log so crashes are never silent."""
    try:
        log_path = runtime_dir() / "hud_crash.log"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n[{stamp}] {prefix}\n{formatted}\n")
    except Exception:
        pass


def _install_crash_hooks() -> None:
    def _sys_hook(exc_type, exc_value, exc_tb):
        _log_hud_crash("UNHANDLED_EXCEPTION", exc_type, exc_value, exc_tb)
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    def _thread_hook(args):
        _log_hud_crash(
            f"UNHANDLED_THREAD_EXCEPTION ({getattr(args.thread, 'name', 'thread')})",
            args.exc_type,
            args.exc_value,
            args.exc_traceback,
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


if __name__ == "__main__":
    _install_crash_hooks()
    _log_hud_debug(
        f"STARTUP pid={os.getpid()} python={sys.executable} "
        f"NOVA_HUD_DISABLE_MASK={os.environ.get('NOVA_HUD_DISABLE_MASK', '')!r}"
    )
    if not acquire_hud_instance_lock():
        _log_hud_debug(f"LOCK_HELD_EXIT pid={os.getpid()}")
        raise SystemExit(0)
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() != "offscreen":
        try:
            QApplication.setHighDpiScaleFactorRoundingPolicy(
                Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
            )
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("N.O.V.A. Agent OS")
    hud = NovaOrbitalCompanion()
    hud.show()
    hud._ensure_topmost()
    hud.activateWindow()
    hud._log_geometry("post_show")
    exit_code = 0
    try:
        exit_code = app.exec()
    except Exception:
        _log_hud_crash("MAIN_LOOP_EXCEPTION", *sys.exc_info())
        exit_code = 1
    finally:
        _log_hud_debug(f"EXIT pid={os.getpid()} exit_code={exit_code}")
        try:
            hud.link.shutdown()
            hud.card.close()
            hud.correction_dialog.close()
        except Exception:
            pass
        release_hud_instance_lock()
    raise SystemExit(exit_code)

