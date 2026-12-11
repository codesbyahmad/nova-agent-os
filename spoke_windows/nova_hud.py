import os
import sys
import msvcrt
import json
import math
import array
import ctypes
import threading
import time
import urllib.request
from queue import Queue
from typing import Optional
from pathlib import Path

from websockets.sync.client import connect as ws_connect

from dotenv import load_dotenv

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ.setdefault("QT_AUTO_SCREEN_SCALE_FACTOR", "0")
os.environ.setdefault("QT_SCALE_FACTOR", "1")

from PyQt6.QtCore import Qt, QTimer, QPoint, QRectF, pyqtSignal, QObject
from PyQt6.QtGui import (
    QPainter, QColor, QPen, QBrush, QLinearGradient, QRadialGradient, QPainterPath, QPixmap, QCursor
)
from PyQt6.QtWidgets import (
    QApplication, QWidget, QPushButton, QTextEdit, QVBoxLayout, QHBoxLayout, QLabel, QInputDialog
)

import pyaudiowpatch as pyaudio
import pyautogui

from ctypes import cast, POINTER
from comtypes import CLSCTX_ALL
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / "hub" / ".env")
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost")


HUB_WS_URL = os.environ.get("NOVA_HUB_WS", "ws://127.0.0.1:8000/ws/audio?platform=windows")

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


def acquire_hud_instance_lock() -> bool:
    global hud_lock_handle
    lock_dir = Path(__file__).resolve().parent.parent / "runtime"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / "hud.lock"
    hud_lock_handle = lock_path.open("a+", encoding="utf-8")
    try:
        hud_lock_handle.seek(0)
        msvcrt.locking(hud_lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
        hud_lock_handle.seek(0)
        hud_lock_handle.truncate()
        hud_lock_handle.write(str(os.getpid()))
        hud_lock_handle.flush()
        return True
    except OSError:
        hud_lock_handle.close()
        hud_lock_handle = None
        return False


# ---------------------------------------------------------------------------
# Local OS Hardware & Window Actions (Thin Spoke Execution Only)
# ---------------------------------------------------------------------------
def adjust_windows_volume(delta: float):
    try:
        device = AudioUtilities.GetSpeakers()
        endpoint = getattr(device, "EndpointVolume", None)
        activate_fn = getattr(device, "Activate", None)

        if endpoint is not None:
            vol = endpoint.QueryInterface(IAudioEndpointVolume)
        elif callable(activate_fn):
            iface = activate_fn(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            vol = cast(iface, POINTER(IAudioEndpointVolume))
        else:
            return

        cur = vol.GetMasterVolumeLevelScalar()
        vol.SetMasterVolumeLevelScalar(max(0.0, min(1.0, cur + delta)), None)
    except Exception as exc:
        print("Volume control error:", exc)


def run_spoke_action(cmd: str):
    if cmd == "volume_up":
        adjust_windows_volume(0.10)
    elif cmd == "volume_down":
        adjust_windows_volume(-0.10)
    elif cmd == "go_home":
        pyautogui.hotkey("win", "d")


# ---------------------------------------------------------------------------
# Bidirectional WebSocket Link to N.O.V.A. Neural Hub
# ---------------------------------------------------------------------------
class HubLinkThread(QObject):
    link_status = pyqtSignal(bool, str)
    state_update = pyqtSignal(str)
    telemetry_ready = pyqtSignal(dict)
    command_trigger = pyqtSignal(str)
    fault_alert = pyqtSignal(str)

    def __init__(self, url: str):
        super().__init__()
        token = os.environ.get("NOVA_ACCESS_TOKEN", "").strip()
        if token and "token=" not in url:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}token={token}"
        self.url = url
        self._alive = True
        self._connected = False
        self._tx_queue: Queue = Queue()
        self._ws = None
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._pump)

    @property
    def connected(self) -> bool:
        return self._connected

    def send_control(self, obj: dict):
        if self._connected:
            self._tx_queue.put(json.dumps(obj))

    def send_pcm(self, data: bytes):
        if self._connected and data:
            self._tx_queue.put(data)

    def shutdown(self):
        self._alive = False
        self._tx_queue.put(None)
        self._timer.stop()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

    def start(self):
        self._alive = True
        self._timer.start()
        self._open()

    def _open(self):
        if not self._alive:
            return
        try:
            # Use the standard websockets sync client for the RFC 6455
            # handshake (the previous hand-rolled socket handshake is gone).
            # legacy=True keeps the connection open without a context manager.
            self._ws = ws_connect(self.url, open_timeout=3, legacy=True)
            self._connected = True
            # Flush anything queued while disconnected.
            while not self._tx_queue.empty():
                item = self._tx_queue.get_nowait()
                if item is not None:
                    self._send_outgoing(item)
            self.link_status.emit(True, "NEURAL LINK ONLINE")
        except Exception:
            self._ws = None
            self._connected = False
            self.link_status.emit(False, "RE-ESTABLISHING LINK...")
            self.state_update.emit("idle")

    def _pump(self):
        if not self._alive:
            return
        if self._ws is None:
            self._open()
            return

        # Drain the outgoing queue: str items are JSON control messages
        # (Text frames), bytes items are PCM frames (Binary frames).
        while True:
            try:
                item = self._tx_queue.get_nowait()
            except Exception:
                break
            if item is None:
                continue
            try:
                self._send_outgoing(item)
            except Exception:
                break

        # Poll for at most one incoming message per tick (non-blocking).
        try:
            msg = self._ws.recv(timeout=0)
        except TimeoutError:
            return
        except Exception:
            # Connection closed or protocol error.
            self._connected = False
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
            self.link_status.emit(False, "RE-ESTABLISHING LINK...")
            self.state_update.emit("idle")
            return

        if isinstance(msg, str):
            try:
                data = json.loads(msg)
            except json.JSONDecodeError:
                return
            self._handle_message(data)
        # Binary frames from the Hub are ignored (the Hub sends JSON text only).

    def _send_outgoing(self, item):
        # websockets handles frame masking; str -> Text frame, bytes -> Binary frame.
        self._ws.send(item)

    def _handle_message(self, msg: dict):
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype in ("connected", "state"):
            self.state_update.emit(msg.get("state", "idle"))
        elif mtype == "result":
            self.telemetry_ready.emit(msg)
            cmd = msg.get("spoke_command", "none")
            if cmd and cmd != "none":
                self.command_trigger.emit(cmd)
        elif mtype == "error":
            self.fault_alert.emit(msg.get("detail", "Hub Fault"))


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
        if self.active or not self.link.connected:
            return False
        self.active = True
        self.link.send_control(
            {"action": "start", "sample_rate": 16000, "channels": 1, "mime_type": "audio/pcm"}
        )
        self._thread = threading.Thread(target=self._stream_worker, args=(loopback,), daemon=True)
        self._thread.start()
        return True

    def stop(self):
        if not self.active:
            return
        self.active = False
        self.audio_level = 0.0
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.2)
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
        p = pyaudio.PyAudio()
        stream = None
        try:
            if loopback:
                wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                spk = p.get_device_info_by_index(int(wasapi["defaultOutputDevice"]))
                if not spk.get("isLoopbackDevice", False):
                    for dev in p.get_loopback_device_info_generator():
                        if str(spk["name"]) in str(dev["name"]):
                            spk = dev
                            break
                idx = int(spk["index"])
                ch = int(spk["maxInputChannels"])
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
            self.link.fault_alert.emit(f"Audio Device Error: {exc}")
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            p.terminate()


# ---------------------------------------------------------------------------
# Holographic Telemetry & Roman Urdu Output Card
# ---------------------------------------------------------------------------
class HologramCard(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(520, 400)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)

        top = QHBoxLayout()
        self.header_lbl = QLabel("◈ N.O.V.A. TELEMETRY // READY")
        self.header_lbl.setStyleSheet(
            "color: #22d3ee; font-family: Consolas; font-weight: bold; font-size: 14px;"
        )
        btn_copy = QPushButton("COPY")
        btn_copy.setStyleSheet(
            "background: rgba(8, 145, 178, 220); color: white; border: 1px solid #67e8f9; "
            "border-radius: 5px; padding: 3px 9px; font-family: Consolas; font-weight: bold; font-size: 12px;"
        )
        btn_close = QPushButton("✕")
        btn_close.setStyleSheet(
            "background: rgba(30, 41, 59, 220); color: #94a3b8; border: 1px solid #475569; "
            "border-radius: 5px; padding: 3px 8px; font-weight: bold; font-size: 12px;"
        )
        top.addWidget(self.header_lbl)
        top.addStretch()
        top.addWidget(btn_copy)
        top.addWidget(btn_close)
        layout.addLayout(top)

        self.action_row = QHBoxLayout()
        self.approve_btn = QPushButton("APPROVE")
        self.cancel_btn = QPushButton("CANCEL")
        for button in (self.approve_btn, self.cancel_btn):
            button.setStyleSheet(
                "background: rgba(8, 145, 178, 220); color: #f8fafc; border: 1px solid #67e8f9; "
                "border-radius: 5px; padding: 6px 10px; font-family: Consolas; "
                "font-size: 12px; font-weight: bold;"
            )
            button.hide()
        self.action_row.addWidget(self.approve_btn)
        self.action_row.addWidget(self.cancel_btn)
        self.action_row.addStretch()
        layout.addLayout(self.action_row)
        self.current_action_id: Optional[str] = None

        self.display = QTextEdit()
        self.display.setReadOnly(True)
        self.display.setStyleSheet(
            "background-color: rgba(6, 12, 24, 240); color: #f8fafc; "
            "border: 1px solid rgba(34, 211, 238, 160); border-radius: 8px; "
            "padding: 12px; font-family: 'Segoe UI'; font-size: 16px; line-height: 150%;"
        )
        layout.addWidget(self.display)

        btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(self.display.toPlainText()))
        btn_close.clicked.connect(self.hide)

    def paintEvent(self, event):
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(3, 3, -3, -3)
        p.setBrush(QColor(8, 15, 30, 245))
        p.setPen(QPen(QColor(34, 211, 238, 180), 1.5))
        p.drawRoundedRect(r, 14, 14)

        # Sci-Fi Corner Reticle Brackets
        p.setPen(QPen(QColor("#38bdf8"), 2.5))
        bracket_len = 16
        p.drawLine(r.left(), r.top() + bracket_len, r.left(), r.top())
        p.drawLine(r.left(), r.top(), r.left() + bracket_len, r.top())
        p.drawLine(r.right() - bracket_len, r.bottom(), r.right(), r.bottom())
        p.drawLine(r.right(), r.bottom() - bracket_len, r.right(), r.bottom())

    def present(self, content: str, anchor: QPoint, header: str):
        self.header_lbl.setText(f"◈ {header}")
        self.display.setPlainText(content)
        self.move(max(16, anchor.x() - 520), max(16, anchor.y() - 100))
        self.show()

    def show_actions(self, content: str, action_id: Optional[str] = None) -> None:
        self.current_action_id = action_id
        self.display.setPlainText(content)
        self.header_lbl.setText("◈ AGENT TASKS // APPROVAL")
        self.approve_btn.setVisible(action_id is not None)
        self.cancel_btn.setVisible(action_id is not None)


# ---------------------------------------------------------------------------
# 60 FPS Sci-Fi Orbital Robot Companion (Thin Spoke HUD)
# ---------------------------------------------------------------------------
class NovaOrbitalCompanion(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(270, 270)

        screen = QApplication.primaryScreen()
        if screen is not None:
            geometry = screen.availableGeometry()
            x = max(geometry.left(), geometry.right() - self.width() - 20)
            y = max(geometry.top(), geometry.bottom() - self.height() - 20)
            self.move(x, y)

        self.phase = 0.0
        self.ring_angle = 0.0
        self.state = "idle"
        self.online = False
        self.patrol_mode = False
        self.patrol_vx = -1.2
        self.patrol_vy = -0.6
        self.menu_open = False
        self.drag_offset: Optional[QPoint] = None
        self._press_pt = QPoint()
        self._idle_started = time.monotonic()
        self._last_mouse_pos = QCursor.pos()
        self._peek_active = False
        self._peek_base_position = self.pos()
        self._peek_target_position = QPoint(self.pos())
        self._global_hotkey_id: Optional[int] = None
        self._hotkey_hook_installed = False
        self._hotkey_hook_cb = None
        self.setWindowOpacity(1.0)

        self.head_pm = self._bake_head()
        self.body_pm = self._bake_body()
        self.card = HologramCard()

        self.link = HubLinkThread(HUB_WS_URL)
        self.capture = PcmAudioCapture(self.link)

        self.link.link_status.connect(self.on_link)
        self.link.state_update.connect(self.on_state)
        self.link.telemetry_ready.connect(self.on_telemetry)
        self.link.command_trigger.connect(run_spoke_action)
        self.link.fault_alert.connect(self.on_fault)
        self.link.start()

        self._init_orbital_nodes()
        self._register_global_hotkey()

        self.clock = QTimer(self)
        self.clock.timeout.connect(self._tick)
        self.clock.start(16)  # 60 FPS

    def _register_global_hotkey(self):
        # Opt-in global hotkey (Ctrl+Alt+N) via NOVA_ENABLE_GLOBAL_HOTKEY=1.
        if os.environ.get("NOVA_ENABLE_GLOBAL_HOTKEY", "").strip() != "1":
            return
        try:
            user32 = ctypes.windll.user32
            if not user32.RegisterHotKey(self.winId(), HOTKEY_ID, MOD_ALT | MOD_CONTROL, VK_N):
                # Registration failed; fall back safely (hotkey stays off).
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
        if not ctypes.windll.user32.SetWindowsHookExW(self.winId(), hook_cb, WH_GETMESSAGE, 0):
            return
        self._hotkey_hook_installed = True
        self._hotkey_hook_cb = hook_cb
        # Strongly retain the callback so it cannot be garbage collected
        # while the Win32 hook is installed.
        _HOTKEY_HOOK_CALLBACKS.add(hook_cb)

    def _unregister_global_hotkey(self):
        if self._global_hotkey_id is not None:
            try:
                ctypes.windll.user32.UnregisterHotKey(self.winId(), self._global_hotkey_id)
            except Exception:
                pass
            self._global_hotkey_id = None
        if self._hotkey_hook_installed:
            try:
                ctypes.windll.user32.UnregisterWindowsHookExW(self.winId(), self._hotkey_hook_cb, WH_GETMESSAGE)
            except Exception:
                pass
            self._hotkey_hook_installed = False
            if self._hotkey_hook_cb is not None:
                _HOTKEY_HOOK_CALLBACKS.discard(self._hotkey_hook_cb)
                self._hotkey_hook_cb = None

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
        style = (
            "QPushButton { background-color: rgba(8, 15, 30, 238); color: #cffafe; "
            "border: 1.5px solid #22d3ee; border-radius: 14px; font-family: Consolas; "
            "font-size: 13px; font-weight: bold; padding: 3px 6px; }"
            "QPushButton:hover { background-color: #0891b2; color: white; }"
        )
        self.btn_sys = QPushButton("SYS", self)
        self.btn_mic = QPushButton("MIC", self)
        self.btn_vup = QPushButton("VOL+", self)
        self.btn_vdn = QPushButton("VOL-", self)
        self.btn_home = QPushButton("HOME", self)
        self.btn_patrol = QPushButton("PATROL", self)
        self.btn_scan = QPushButton("SCAN", self)
        self.btn_tasks = QPushButton("TASKS", self)
        self.btn_purge = QPushButton("PURGE", self)
        self.btn_correct = QPushButton("CORRECT", self)

        # Curved orbital command arc around the robot
        self.nodes = [
            (self.btn_sys, 26, 24),
            (self.btn_mic, 8, 66),
            (self.btn_vup, 4, 110),
            (self.btn_vdn, 12, 154),
            (self.btn_home, 42, 194),
            (self.btn_patrol, 108, 224),
            (self.btn_scan, 174, 24),
            (self.btn_tasks, 174, 66),
            (self.btn_purge, 174, 108),
            (self.btn_correct, 174, 150),
        ]
        for b, x, y in self.nodes:
            b.setGeometry(x, y, 78, 34)
            b.setStyleSheet(style)
            b.hide()

        self.btn_sys.clicked.connect(lambda: self.toggle_capture(loopback=True))
        self.btn_mic.clicked.connect(lambda: self.toggle_capture(loopback=False))
        self.btn_vup.clicked.connect(lambda: run_spoke_action("volume_up"))
        self.btn_vdn.clicked.connect(lambda: run_spoke_action("volume_down"))
        self.btn_home.clicked.connect(lambda: run_spoke_action("go_home"))
        self.btn_patrol.clicked.connect(self.toggle_patrol)
        self.btn_scan.clicked.connect(self.scan_screen)
        self.btn_tasks.clicked.connect(self.show_tasks)
        self.btn_purge.clicked.connect(self.purge_data)
        self.btn_correct.clicked.connect(self.correct_term)
        self.card.approve_btn.clicked.connect(self.approve_current_action)
        self.card.cancel_btn.clicked.connect(self.reject_current_action)

    def toggle_patrol(self):
        self.patrol_mode = not self.patrol_mode
        self.btn_patrol.setText("LOCK" if self.patrol_mode else "PATROL")

    def _hub_request(self, path: str, method: str = "GET", payload: Optional[dict] = None) -> dict:
        url = "http://127.0.0.1:8000" + path
        token = os.environ.get("NOVA_ACCESS_TOKEN", "").strip()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))

    def _clamp_to_available_geometry(self, pos: QPoint) -> QPoint:
        screen = QApplication.primaryScreen()
        if screen is None:
            return pos
        geo = screen.availableGeometry()
        x = max(geo.left(), min(pos.x(), geo.right() - self.width()))
        y = max(geo.top(), min(pos.y(), geo.bottom() - self.height()))
        return QPoint(x, y)

    def _restore_full_window(self) -> None:
        if self._peek_active:
            self._peek_base_position = self._clamp_to_available_geometry(self._peek_base_position)
            self.move(self._peek_base_position)
            self._peek_active = False
        self.setWindowOpacity(1.0)
        self._idle_started = time.monotonic()
        self._last_mouse_pos = QCursor.pos()

    def enterEvent(self, event):
        del event
        self._restore_full_window()

    def leaveEvent(self, event):
        del event
        if not self.capture.active and self.state == "idle":
            self._idle_started = time.monotonic()

    def scan_screen(self) -> None:
        self._restore_full_window()
        self.card.present("Capturing screen metadata for privacy-safe analysis...", self.pos(), "SCREEN SCAN")

        def worker() -> None:
            try:
                screen = pyautogui.screenshot()
                size = f"{screen.width}x{screen.height}"
                result = self._hub_request("/api/copilot/assist", "POST", {
                    "instruction": "Analyze this Windows screen snapshot for visible errors, code issues, and the next practical action.",
                    "context": "Screen snapshot metadata: " + size,
                    "requires_approval": False,
                })
                self.card.present(str(result.get("answer", "No analysis returned.")), self.pos(), "CO-PILOT SCAN // " + size)
            except Exception as exc:
                self.card.present("Scan unavailable: " + str(exc), self.pos(), "SCREEN SCAN")

        threading.Thread(target=worker, daemon=True).start()

    def show_tasks(self) -> None:
        self._restore_full_window()

        def worker() -> None:
            try:
                tasks = self._hub_request("/api/tasks")
                actions = self._hub_request("/api/actions")
                lines = ["TASKS"]
                for task in tasks.get("tasks", []):
                    lines.append(f"• [{task.get('priority', 'P2_ACTION')}] {task.get('title', '')}")
                if not tasks.get("tasks"):
                    lines.append("• No tasks")
                lines.append("")
                lines.append("PENDING APPROVALS")
                pending = [item for item in actions.get("actions", []) if item.get("status") == "pending"]
                if pending:
                    for item in pending:
                        action = item.get("action", {})
                        lines.append("• " + str(action.get("description", action.get("type", "High-impact action"))))
                    self.card.show_actions("\n".join(lines), pending[0].get("id"))
                else:
                    lines.append("• None")
                    self.card.show_actions("\n".join(lines), None)
                self.card.show()
            except Exception as exc:
                self.card.present("Tasks unavailable: " + str(exc), self.pos(), "AGENT TASKS")

        threading.Thread(target=worker, daemon=True).start()

    def approve_current_action(self) -> None:
        action_id = self.card.current_action_id
        if not action_id:
            return

        def worker() -> None:
            try:
                self._hub_request("/api/actions/approve", "POST", {"action_id": action_id})
                self.card.present("Action approved.", self.pos(), "APPROVAL COMPLETE")
            except Exception as exc:
                self.card.present("Approval failed: " + str(exc), self.pos(), "APPROVAL")

        threading.Thread(target=worker, daemon=True).start()

    def reject_current_action(self) -> None:
        action_id = self.card.current_action_id
        if not action_id:
            return

        def worker() -> None:
            try:
                self._hub_request("/api/actions/reject", "POST", {"action_id": action_id})
                self.card.present("Action cancelled.", self.pos(), "APPROVAL CANCELLED")
            except Exception as exc:
                self.card.present("Cancellation failed: " + str(exc), self.pos(), "APPROVAL")

        threading.Thread(target=worker, daemon=True).start()

    def purge_data(self) -> None:
        self._restore_full_window()

        def worker() -> None:
            try:
                self._hub_request("/api/compliance/purge", "POST", {})
                self.card.present("Memory, tasks, alerts, and actions purged.", self.pos(), "PRIVACY PURGE")
            except Exception as exc:
                self.card.present("Purge failed: " + str(exc), self.pos(), "PRIVACY PURGE")

        threading.Thread(target=worker, daemon=True).start()

    def correct_term(self) -> None:
        self._restore_full_window()
        wrong, wrong_ok = QInputDialog.getText(self, "N.O.V.A. Correction", "Incorrect term or name:")
        if not wrong_ok or not wrong.strip():
            return
        correct, correct_ok = QInputDialog.getText(self, "N.O.V.A. Correction", "Preferred term or name:")
        if not correct_ok or not correct.strip():
            return

        def worker() -> None:
            try:
                self._hub_request("/api/learn/correction", "POST", {
                    "wrong": wrong.strip(),
                    "correct": correct.strip(),
                })
                self.card.present(
                    f"Learned correction:\n{wrong.strip()} -> {correct.strip()}",
                    self.pos(),
                    "PERSONAL LEXICON",
                )
            except Exception as exc:
                self.card.present("Correction failed: " + str(exc), self.pos(), "PERSONAL LEXICON")

        threading.Thread(target=worker, daemon=True).start()

    def toggle_menu(self):
        self.menu_open = not self.menu_open
        for b, _, _ in self.nodes:
            b.setVisible(self.menu_open)

    def toggle_capture(self, loopback: bool):
        self._restore_full_window()
        if not self.capture.active:
            if not self.online:
                self.card.present(
                    f"Neural Hub offline.\nReconnecting to {HUB_WS_URL}...",
                    self.pos(),
                    "LINK OFFLINE",
                )
                return
            if self.capture.start(loopback=loopback):
                self.btn_sys.setText("STOP" if loopback else "SYS")
                self.btn_mic.setText("STOP" if not loopback else "MIC")
                src = "SYSTEM AUDIO" if loopback else "LIVE MICROPHONE"
                self.card.present(
                    f"Streaming 16kHz PCM from {src}...\nPress STOP to decode.",
                    self.pos(),
                    f"ACTIVE CAPTURE // {src}",
                )
        else:
            self.btn_sys.setText("SYS")
            self.btn_mic.setText("MIC")
            self.card.present("Neural Hub decoding Roman Urdu...", self.pos(), "NEURAL PROCESSING")
            self.capture.stop()

    def on_link(self, ok: bool, label: str):
        self.online = ok
        self.setToolTip(f"N.O.V.A. OS — {label}")
        if not ok and self.capture.active:
            self.capture.active = False
            self.btn_sys.setText("SYS")
            self.btn_mic.setText("MIC")

    def on_state(self, new_state: str):
        self.state = new_state
        if new_state != "idle":
            self._restore_full_window()
        if new_state in ("happy", "alert"):
            QTimer.singleShot(4500, lambda: setattr(self, "state", "idle"))

    def on_telemetry(self, data: dict):
        ms = data.get("latency_ms", 0)
        hits = data.get("memory_hits", 0)
        cmd = data.get("spoke_command", "none")
        self.on_state(data.get("robot_state", "happy"))
        hdr = f"DECODED // {ms}ms // MEM:{hits}"
        if cmd != "none":
            hdr += f" // EXEC:{cmd.upper()}"
        self.card.present(data.get("formatted_display", ""), self.pos(), hdr)

    def on_fault(self, err: str):
        self.state = "alert"
        self.btn_sys.setText("SYS")
        self.btn_mic.setText("MIC")
        self.card.present(err, self.pos(), "SYSTEM FAULT")

    def _tick(self):
        self.phase += 0.05
        self.ring_angle = (self.ring_angle + (2.5 if self.state == "thinking" else 0.7)) % 360.0

        current_mouse = QCursor.pos()
        if current_mouse != self._last_mouse_pos:
            self._last_mouse_pos = current_mouse
            if self._peek_active or self.windowOpacity() < 1.0:
                self._restore_full_window()
            else:
                self._idle_started = time.monotonic()

        idle_conditions = (
            self.state == "idle"
            and not self.menu_open
            and not self.capture.active
            and self.drag_offset is None
        )
        if idle_conditions and time.monotonic() - self._idle_started >= 5.0:
            screen = QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                base = self._peek_base_position if not self._peek_active else self.pos()
                left_distance = abs(base.x() - geo.left())
                right_distance = abs((base.x() + self.width()) - geo.right())
                if left_distance <= right_distance:
                    target_x = geo.left() - int(self.width() * 0.50)
                else:
                    target_x = geo.right() - int(self.width() * 0.50)
                target_y = min(max(self.y(), geo.top()), geo.bottom() - self.height())
                target = QPoint(target_x, target_y)
                self._peek_target_position = target
                dx = max(-16, min(16, target.x() - self.x()))
                dy = max(-16, min(16, target.y() - self.y()))
                if dx or dy:
                    self.move(self.x() + dx, self.y() + dy)
                self._peek_active = True
                # Idle opacity ~0.62 (clearly visible but faded).
                self.setWindowOpacity(0.62)
        elif not idle_conditions:
            self._restore_full_window()

        # Autonomous screen-border patrol physics when enabled and menu closed
        if self.patrol_mode and not self.menu_open and self.drag_offset is None:
            geo = QApplication.primaryScreen().availableGeometry()
            nx = self.x() + int(round(self.patrol_vx))
            ny = self.y() + int(round(self.patrol_vy))
            if nx <= 10 or nx >= geo.width() - self.width() - 10:
                self.patrol_vx *= -1
            if ny <= 10 or ny >= geo.height() - self.height() - 10:
                self.patrol_vy *= -1
            self.move(nx, ny)

        self.update()

    def mousePressEvent(self, event):
        self._restore_full_window()
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._press_pt = event.globalPosition().toPoint()

    def mouseMoveEvent(self, event):
        if self._peek_active or self.windowOpacity() < 1.0:
            # Hovering the peeking part snaps the full robot back into view.
            self._restore_full_window()
        if self.drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_offset)

    def mouseReleaseEvent(self, event):
        if self.drag_offset is not None:
            if (event.globalPosition().toPoint() - self._press_pt).manhattanLength() < 6:
                self.toggle_menu()
            self.drag_offset = None

    def closeEvent(self, event):
        del event
        self.capture.stop()
        self.link.shutdown()
        self._unregister_global_hotkey()
        super().closeEvent(event)

    def paintEvent(self, event):
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        bob = math.sin(self.phase) * 4.5
        cx, cy = 172.0, 102.0 + bob

        # 1. Rotating Holographic Telemetry Ring + Live Audio Spectrum Arc
        ring_color = QColor("#22d3ee") if self.online else QColor("#64748b")
        if self.state == "thinking":
            ring_color = QColor("#a855f7")
        elif self.state == "alert":
            ring_color = QColor("#f43f5e")

        p.save()
        p.translate(cx, cy + 16)
        p.rotate(self.ring_angle)
        pen_hud = QPen(
            QColor(ring_color.red(), ring_color.green(), ring_color.blue(), 115),
            1.5,
            Qt.PenStyle.DashLine,
        )
        p.setPen(pen_hud)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(-76, -76, 152, 152))

        if self.capture.active:
            amp = max(0.15, self.capture.audio_level)
            span_deg = int(60 + amp * 260)
            p.setPen(QPen(QColor("#22d3ee"), 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(-82, -82, 164, 164), 0, span_deg * 16)
        p.restore()

        # 2. Pre-rendered Robot Head & Body
        p.drawPixmap(int(cx - 70), int(cy - 82), self.head_pm)
        body_y = cy + 48 - bob * 0.35
        p.drawPixmap(int(cx - 45), int(body_y - 8), self.body_pm)

        # Chest Neural Link Core LED
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#22c55e") if self.online else QColor("#f59e0b"))
        p.drawEllipse(QRectF(cx - 4, body_y + 18, 8, 8))

        # 3. Visor LED Eyes
        pulse = (math.sin(self.phase * 3.2) * 2.2) if self.state in ("listening", "thinking") else 0.0
        p.setBrush(ring_color)
        r = 12.0 + pulse
        p.drawEllipse(QRectF(cx - 20 - r, cy - 2 - r, r * 2, r * 2))

        if self.state == "happy" or (
            self.state == "idle" and self.online and math.sin(self.phase * 0.5) > 0.88
        ):
            p.setPen(QPen(ring_color, 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(cx + 8, cy - 9, 24, 20), 20 * 16, 140 * 16)
        else:
            p.drawEllipse(QRectF(cx + 20 - r, cy - 2 - r, r * 2, r * 2))

        # 4. Floating Paddles
        wave = math.sin(self.phase * 1.4) * 5.0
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


if __name__ == "__main__":
    if not acquire_hud_instance_lock():
        raise SystemExit(0)
    app = QApplication(sys.argv)
    app.setApplicationName("N.O.V.A. Agent OS")
    hud = NovaOrbitalCompanion()
    hud.show()
    hud.raise_()
    hud.activateWindow()
    raise SystemExit(app.exec())