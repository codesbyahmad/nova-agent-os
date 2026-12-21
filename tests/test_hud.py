"""Offline geometry / policy tests for the PyQt6 HUD overlay (headless Qt)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
SPOKE_DIR = REPO_ROOT / "spoke_windows"
for _path in (HUB_DIR, SPOKE_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NOVA_HUD_AUTOCONNECT", "0")


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(scope="module")
def hud_mod():
    import nova_hud

    return nova_hud


@pytest.fixture
def hud(qapp, hud_mod):
    instance = hud_mod.NovaOrbitalCompanion()
    instance.show()
    qapp.processEvents()
    yield instance
    instance.close()
    qapp.processEvents()


def test_hud_is_frameless_translucent_compact_and_docked(hud, hud_mod, qapp):
    from PyQt6.QtCore import QPoint, QRect
    from PyQt6.QtWidgets import QApplication

    assert 240 <= hud.width() <= 320
    assert hud.width() == hud_mod.HUD_WIDTH == 280
    assert hud.height() == hud_mod.HUD_HEIGHT == 240
    assert hud.orb.width() == hud_mod.ORB_WIDTH == 124
    assert hud.orb.height() == hud_mod.ORB_HEIGHT == 148
    assert hud.minimumSize() == hud.maximumSize()

    flags = hud.windowFlags()
    assert flags & hud_mod.Qt.WindowType.FramelessWindowHint
    assert flags & hud_mod.Qt.WindowType.WindowStaysOnTopHint
    assert flags & hud_mod.Qt.WindowType.Tool
    assert hud.testAttribute(hud_mod.Qt.WidgetAttribute.WA_TranslucentBackground) is True
    assert hud.autoFillBackground() is False
    assert hud.isMaximized() is False
    assert hud.isFullScreen() is False
    assert hud.windowOpacity() == 1.0

    # Rounded mask clips corners (click-through) while keeping the panel body.
    mask = hud.mask()
    assert mask.isEmpty() is False
    assert mask.contains(QPoint(0, 0)) is False
    assert mask.contains(QPoint(hud.width() - 1, hud.height() - 1)) is False
    assert mask.contains(QPoint(hud.width() // 2, hud.height() // 2)) is True

    # Docked inside the primary screen's available geometry near bottom-right.
    geo = QApplication.primaryScreen().availableGeometry()
    frame = hud.frameGeometry()
    assert geo.contains(frame.topLeft()) and geo.contains(frame.bottomRight())
    assert abs((geo.right() + 1) - (frame.right() + 1) - hud_mod.DOCK_MARGIN) <= 1
    assert abs((geo.bottom() + 1) - (frame.bottom() + 1) - hud_mod.DOCK_MARGIN) <= 1
    assert QRect(frame).size() == frame.size()


def test_hud_buttons_grid_has_no_overlaps_and_excludes_orb(hud, hud_mod, qapp):
    from PyQt6.QtCore import QPoint, QRect

    expected_labels = [
        "SYS",
        "MIC",
        "VOL+",
        "VOL-",
        "HOME",
        "SCAN",
        "TASKS",
        "PURGE",
        "CORRECT",
        "PATROL",
    ]
    buttons = [getattr(hud, attr) for _, attr, _ in hud._button_specs]
    assert [b.text() for b in buttons] == expected_labels
    assert len({b.objectName() for b in buttons}) == 10
    assert hud.left_col.count() >= 5
    assert hud.right_col.count() >= 4
    assert hud.bottom_row.count() >= 1

    window_rect = hud.rect()
    orb_rect = hud.orb.geometry()
    assert hud.orb.parent() is hud
    assert hud.orb.testAttribute(hud_mod.Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True
    assert window_rect.contains(orb_rect)

    rects = []
    for button in buttons:
        assert button.isVisible()
        top_left = button.mapTo(hud, QPoint(0, 0))
        rect = QRect(top_left, button.size())
        assert window_rect.contains(rect), button.text()
        assert rect.intersects(orb_rect) is False, button.text()
        assert hud.mask().contains(rect.center()), button.text()
        rects.append(rect)

    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            assert rects[i].intersects(rects[j]) is False, (
                buttons[i].text(),
                buttons[j].text(),
            )


def test_hud_paint_is_dark_panel_not_white(hud, hud_mod, qapp):
    from PyQt6.QtCore import QPoint

    image = hud.grab().toImage()
    assert image.width() == hud.width() and image.height() == hud.height()
    # Truly transparent HUD: empty space between/around robot and capsule buttons has alpha == 0
    # and is excluded from the click-through mask (zero full-window box or white canvas).
    empty_points = (
        (4, hud.height() // 2),
        (hud.width() - 4, hud.height() // 2),
        (6, hud.height() - 6),
        (hud.width() - 6, hud.height() - 6),
        (32, hud.height() - 32),
        (hud.width() - 32, hud.height() - 32),
    )
    for x, y in empty_points:
        pixel = image.pixelColor(x, y)
        assert pixel.alpha() == 0, f"expected transparent backdrop at ({x},{y}), got {pixel.getRgb()}"
        assert hud.mask().contains(QPoint(x, y)) is False, f"expected click-through at ({x},{y})"


def test_hologram_card_flags_mask_and_screen_clamping(hud_mod, qapp):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QApplication

    card = hud_mod.HologramCard()
    try:
        assert card.width() == hud_mod.CARD_WIDTH
        assert card.height() == hud_mod.CARD_HEIGHT
        flags = card.windowFlags()
        assert flags & hud_mod.Qt.WindowType.FramelessWindowHint
        assert flags & hud_mod.Qt.WindowType.WindowStaysOnTopHint
        assert flags & hud_mod.Qt.WindowType.Tool
        assert card.testAttribute(hud_mod.Qt.WidgetAttribute.WA_TranslucentBackground) is True
        assert card.mask().isEmpty() is False

        card.present("Telemetry body", QPoint(500, 500), "DECODED // 12ms")
        qapp.processEvents()
        assert card.isVisible()
        assert card.header_lbl.text() == "◈ DECODED // 12ms"
        assert card.display.toPlainText() == "Telemetry body"
        assert card.approve_btn.isVisible() is False
        geo = QApplication.primaryScreen().availableGeometry()
        assert geo.contains(card.frameGeometry().topLeft())
        assert geo.contains(card.frameGeometry().bottomRight())

        card.show_confirmation("Confirm lock_screen?", "lock_screen", QPoint(500, 500))
        qapp.processEvents()
        assert card.current_command == "lock_screen"
        assert card.approve_btn.isVisible() is True
        assert card.cancel_btn.isVisible() is True

        card.present("Done", QPoint(10, 10), "INFO")
        qapp.processEvents()
        assert card.current_command is None
        assert card.approve_btn.isVisible() is False
        assert geo.contains(card.frameGeometry().topLeft())
    finally:
        card.close()


def test_hud_link_builds_tokenized_ws_url_and_http_base(hud_mod, qapp, monkeypatch):
    monkeypatch.setenv("NOVA_ACCESS_TOKEN", "hud-secret")
    link = hud_mod.HubLinkThread("ws://127.0.0.1:8000/ws/audio?platform=windows")
    assert "token=hud-secret" in link.url
    assert link.url.count("token=") == 1
    link.shutdown()

    already = hud_mod.HubLinkThread("ws://127.0.0.1:8000/ws/audio?platform=windows&token=hud-secret")
    assert already.url.count("token=") == 1
    already.shutdown()

    monkeypatch.setenv("NOVA_HUB_HTTP", "http://127.0.0.1:9123/")
    assert hud_mod._hub_http_base() == "http://127.0.0.1:9123"
    monkeypatch.delenv("NOVA_HUB_HTTP")
    monkeypatch.setenv("NOVA_HUB_WS", "ws://127.0.0.1:9124/ws/audio?platform=windows")
    assert hud_mod._hub_http_base() == "http://127.0.0.1:9124"


def test_hud_local_actions_go_through_command_policy(hud_mod):
    assert "Blocked malformed command" in hud_mod.run_spoke_action("rm -rf /")
    assert "Blocked malformed command" in hud_mod.run_spoke_action("volume_up; calc")
    assert "Blocked non-allowlisted" in hud_mod.run_spoke_action("format_disk")
    held = hud_mod.run_spoke_action("lock_screen")
    assert "Held high-impact command" in held
    assert "requires explicit confirmation" in held
    # Non-literal confirmation values never unlock high-impact commands.
    assert "Held high-impact command" in hud_mod.run_spoke_action("go_home", confirmed="true")


def test_hud_peek_restore_and_patrol_toggle(hud):
    hud.setWindowOpacity(0.72)
    hud._peek_active = True
    hud._restore_full_window()
    assert hud._peek_active is False
    assert hud.windowOpacity() == 1.0

    assert hud.patrol_mode is False
    assert hud.btn_patrol.text() == "PATROL"
    hud.toggle_patrol()
    assert hud.patrol_mode is True
    assert hud.btn_patrol.text() == "LOCK"
    hud.toggle_patrol()
    assert hud.patrol_mode is False
    assert hud.btn_patrol.text() == "PATROL"


def test_hud_sleep_wake_dims_softly_and_stays_visible(hud, hud_mod, qapp, monkeypatch):
    from PyQt6.QtCore import QPoint

    # Awake initially: header, footer, all 10 buttons, and orb are visible at full 1.00 opacity.
    assert hud._sleeping is False
    assert hud.windowOpacity() == 1.0
    assert hud.orb.isVisible() is True
    assert hud.title_lbl.isVisible() is True
    assert hud.status_lbl.isVisible() is True
    assert hud.footer_lbl.isVisible() is True
    btn_center = hud.btn_sys.mapTo(hud, QPoint(hud.btn_sys.width() // 2, hud.btn_sys.height() // 2))
    orb_center = hud.orb.mapTo(hud, QPoint(hud.orb.width() // 2, hud.orb.height() // 2))
    assert hud.mask().contains(btn_center) is True
    assert hud.mask().contains(orb_center) is True

    # Idle hide mode (default): ONLY the 10 buttons & header/footer hide; robot stays visible at crisp 1.00 opacity!
    monkeypatch.delenv("NOVA_HUD_IDLE_HIDE", raising=False)
    hud._enter_sleep_mode()
    qapp.processEvents()
    assert hud._sleeping is True
    assert hud.windowOpacity() == 1.0
    assert hud.orb.isVisible() is True
    assert hud.title_lbl.isVisible() is False
    assert hud.status_lbl.isVisible() is False
    assert hud.footer_lbl.isVisible() is False
    for _, attr, _ in hud._button_specs:
        assert getattr(hud, attr).isVisible() is False, attr
    assert hud.mask().contains(orb_center) is True
    assert hud.mask().contains(btn_center) is False

    # Wake on click/hazard alert: all buttons + chrome reappear at full 1.00 opacity.
    # Hovering alone (enterEvent while sleeping) must NOT open buttons!
    hud.enterEvent(None)
    assert hud._sleeping is True
    assert hud.btn_sys.isVisible() is False

    hud._last_state_toggle = 0.0
    hud.on_fault("Acoustic hazard detected")
    qapp.processEvents()
    assert hud._sleeping is False
    assert hud.windowOpacity() == 1.0
    assert hud.title_lbl.isVisible() is True
    for _, attr, _ in hud._button_specs:
        assert getattr(hud, attr).isVisible() is True, attr
    assert hud.mask().contains(btn_center) is True


def test_hud_bounded_edge_peek_keeps_robot_strip_on_screen(hud, hud_mod, qapp, monkeypatch):
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QApplication

    geo = QApplication.primaryScreen().availableGeometry()
    hud._dock_to_screen()
    base = hud.pos()

    # Defaults: NOVA_HUD_EDGE_PEEK=1 & NOVA_HUD_IDLE_HIDE=1 -> steady edge peek (sway_px=0) with icons hidden.
    monkeypatch.delenv("NOVA_HUD_EDGE_PEEK", raising=False)
    monkeypatch.delenv("NOVA_HUD_IDLE_HIDE", raising=False)
    assert hud._edge_peek_enabled() is True
    assert hud._idle_hide_enabled() is True
    target = hud._compute_edge_peek_target(geo, sway_px=0)
    orb_screen_left = target.x() + hud.orb.x()
    orb_visible_on_right = (geo.right() + 1) - orb_screen_left
    assert 80 <= orb_visible_on_right <= hud_mod.PEEK_VISIBLE_WIDTH  # Head + chest green LED stay on-screen
    assert target.y() >= geo.top() and target.y() + hud.height() <= geo.bottom() + 1

    # On live non-offscreen desktop, clearMask() avoids 250% DPI QRegion clipping.
    monkeypatch.setattr(hud, "_platform_is_offscreen", lambda: False)
    hud._apply_mask()
    assert hud.mask().isEmpty() is True
    monkeypatch.setattr(hud, "_platform_is_offscreen", lambda: True)
    hud._apply_mask()
    assert hud.mask().isEmpty() is False

    # Sleep at edge: chest LED remains inside geo, clicking helmet or double-clicking must NOT open icons!
    import time

    hud._last_state_toggle = 0.0
    hud._enter_sleep_mode()
    assert hud._sleeping is True
    assert hud.windowOpacity() == 1.0
    assert hud.orb.isVisible() is True
    assert hud.btn_sys.isVisible() is False
    assert abs(hud.peek_tilt) == pytest.approx(hud_mod.PEEK_INCLINE_DEG, abs=0.5)
    hud._move_clamped(target)
    hud.enterEvent(None)
    assert hud._sleeping is True

    led_pt = hud._chest_led_center_in_hud()
    screen_led_x = target.x() + led_pt.x()
    assert geo.left() + 6 <= screen_led_x <= geo.right() - 6  # Green light is clickable on screen!

    # Single click on helmet/visor (far from chest green LED) must NOT open icons!
    head_pt = QPointF(hud.orb.x() + hud.orb.width() * 0.4, hud.orb.y() + 24.0)
    h_press = QMouseEvent(QMouseEvent.Type.MouseButtonPress, head_pt, hud.mapToGlobal(head_pt), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    h_rel = QMouseEvent(QMouseEvent.Type.MouseButtonRelease, head_pt, hud.mapToGlobal(head_pt), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    hud.mousePressEvent(h_press)
    hud.mouseReleaseEvent(h_rel)
    time.sleep(0.28)
    qapp.processEvents()
    assert hud._sleeping is True
    assert hud.btn_sys.isVisible() is False

    # Double click on chest LED must NOT open icons either (supports pick & drop)!
    press = QMouseEvent(QMouseEvent.Type.MouseButtonPress, led_pt, hud.mapToGlobal(led_pt), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    release = QMouseEvent(QMouseEvent.Type.MouseButtonRelease, led_pt, hud.mapToGlobal(led_pt), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    dbl = QMouseEvent(QMouseEvent.Type.MouseButtonDblClick, led_pt, hud.mapToGlobal(led_pt), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    hud.mousePressEvent(press)
    hud.mouseReleaseEvent(release)
    hud.mouseDoubleClickEvent(dbl)
    hud.mouseReleaseEvent(release)
    time.sleep(0.28)
    qapp.processEvents()
    assert hud._sleeping is True
    assert hud.btn_sys.isVisible() is False

    # Single click directly on chest green light opens all buttons back at base pos!
    hud.mousePressEvent(press)
    hud.mouseReleaseEvent(release)
    time.sleep(0.28)
    qapp.processEvents()
    assert hud._sleeping is False
    assert hud.pos() == base
    assert hud.peek_tilt == 0.0
    assert hud.windowOpacity() == 1.0
    assert hud.btn_sys.isVisible() is True

    # Single click on chest green light again cleanly closes icons back into 135-deg edge peek!
    open_led = hud._chest_led_center_in_hud()
    op_press = QMouseEvent(QMouseEvent.Type.MouseButtonPress, open_led, hud.mapToGlobal(open_led), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    op_rel = QMouseEvent(QMouseEvent.Type.MouseButtonRelease, open_led, hud.mapToGlobal(open_led), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    hud.mousePressEvent(op_press)
    hud.mouseReleaseEvent(op_rel)
    time.sleep(0.28)
    qapp.processEvents()
    assert hud._sleeping is True
    assert hud.btn_sys.isVisible() is False
    hud._last_state_toggle = 0.0
    hud._wake_controls()

    # Opt-out NOVA_HUD_EDGE_PEEK=0 locks dock pos; NOVA_HUD_IDLE_HIDE=0 keeps buttons visible.
    monkeypatch.setenv("NOVA_HUD_EDGE_PEEK", "0")
    monkeypatch.setenv("NOVA_HUD_IDLE_HIDE", "0")
    hud._last_state_toggle = 0.0
    hud._enter_sleep_mode()
    assert hud._peek_target_position == base
    assert hud.btn_sys.isVisible() is True
    assert geo.contains(hud.frameGeometry().topLeft()) and geo.contains(hud.frameGeometry().bottomRight())
    hud._last_state_toggle = 0.0
    hud._wake_controls()
    assert hud.windowOpacity() == 1.0
    assert hud.pos() == base


def test_hud_crash_logger_writes_runtime_log(hud_mod, tmp_path, monkeypatch):
    monkeypatch.setenv("NOVA_RUNTIME_DIR", str(tmp_path))
    try:
        raise RuntimeError("simulated hud boom")
    except RuntimeError:
        import sys

        hud_mod._log_hud_crash("TEST_CRASH", *sys.exc_info())
    crash_log = tmp_path / "hud_crash.log"
    assert crash_log.exists()
    content = crash_log.read_text(encoding="utf-8")
    assert "TEST_CRASH" in content
    assert "simulated hud boom" in content


def test_hud_clamps_and_resets_out_of_bounds_position(hud, hud_mod, qapp, tmp_path, monkeypatch):
    import json
    from PyQt6.QtWidgets import QApplication

    monkeypatch.setenv("NOVA_RUNTIME_DIR", str(tmp_path))
    pos_file = tmp_path / "hud_position.json"
    pos_file.write_text(json.dumps({"x": 99999, "y": 99999}), encoding="utf-8")

    # Out-of-bounds saved file must be reset (deleted) and return False so HUD docks cleanly.
    assert hud._restore_saved_position() is False
    assert not pos_file.exists()

    # Clamping keeps HUD strictly inside availableGeometry().
    geo = QApplication.primaryScreen().availableGeometry()
    hud._dock_to_screen()
    hud._ensure_on_screen()
    frame = hud.frameGeometry()
    assert geo.contains(frame.topLeft()) and geo.contains(frame.bottomRight())


def test_hud_source_and_imports_have_no_ai_sdk(hud_mod):
    import ast

    for relative in (
        "spoke_windows/nova_hud.py",
        "spokes/windows_spoke.py",
        "hub/core/command_executor.py",
        "hub/core/policy.py",
        "hub/core/brain.py",
        "hub/main.py",
    ):
        source = (REPO_ROOT / relative).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("google"), (relative, alias.name)
                    assert alias.name != "genai", relative
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not module.startswith("google"), (relative, module)
                assert module != "genai", relative

    # Fresh interpreter: importing the HUD and the choke point must not load any AI SDK.
    env = os.environ.copy()
    env.update(
        {
            "QT_QPA_PLATFORM": "offscreen",
            "NOVA_HUD_AUTOCONNECT": "0",
            "NO_PROXY": "127.0.0.1,localhost",
        }
    )
    script = (
        "import sys;"
        f"sys.path.insert(0, {str(SPOKE_DIR)!r});"
        f"sys.path.insert(0, {str(HUB_DIR)!r});"
        "import nova_hud, core.command_executor, core.policy;"
        "leaked = sorted(m for m in sys.modules if m == 'google' or m.startswith('google.') or m == 'google.genai');"
        "print('LEAKED=' + ','.join(leaked));"
        "assert not leaked, leaked"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "LEAKED=" in proc.stdout
