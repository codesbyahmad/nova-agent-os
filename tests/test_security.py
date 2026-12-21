"""Offline security test suite for N.O.V.A. Agent OS v5.0.

Covers:
  * NOVA_ACCESS_TOKEN enforcement on every /api/* route and every WebSocket.
  * Localhost-only CORS.
  * Centralized command execution choke point (allowlist, confirmation, args).
  * Mesh dispatch never leaks held high-impact commands to spokes.
  * Orchestrator never exposes a held/disallowed command as ``spoke_command``.
  * Input validation: uploads, IDs, platforms, models, Pydantic schemas, WS frames.
  * Destructive endpoints (purge / high-impact dispatch) require explicit confirmation.
"""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from core.brain import NeuralDecodeSchema  # noqa: E402
from core.command_executor import (  # noqa: E402
    NullBackend,
    execute_device_command,
    validate_command_args,
)
from core.learning import AdaptiveLearner  # noqa: E402
from core.memory import EpisodicMemoryStore  # noqa: E402
from core.missions import MissionQueueStore  # noqa: E402
from core.orchestrator import NovaOrchestrator  # noqa: E402
from core.policy import (  # noqa: E402
    ALLOWED_DEVICE_COMMANDS,
    HIGH_IMPACT_COMMANDS,
    evaluate_device_command,
    extract_bearer_token,
    verify_access_token,
)
from core.spokes import SpokeMeshManager, SystemTelemetryMonitor  # noqa: E402


# ─── Fixtures / stubs ─────────────────────────────────────────────────────────


class _StubBrain:
    def __init__(self, model: str = "gemini-3.5-flash-lite"):
        self.model = model
        self.tts_model = "gemini-3.8-flash-lite-tts"
        self.live_transcribe_model = "gemini-3.5-transcribe-live"

    def set_model(self, model_id: str) -> str:
        self.model = model_id
        return self.model


class _StubNova:
    """Lightweight orchestrator stand-in for HTTP validation tests."""

    def __init__(self, persist_dir: str):
        self.brain = _StubBrain()
        self.memory = EpisodicMemoryStore(persist_dir=persist_dir)
        self.missions = MissionQueueStore(persist_dir=persist_dir)
        self.mesh = SpokeMeshManager()
        self.telemetry = SystemTelemetryMonitor()
        self.learner = AdaptiveLearner()


class _RecordingWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)


@pytest.fixture
def hub_main():
    import main as module  # noqa: WPS433 (lazy import after env isolation)

    return module


@pytest.fixture
def client(hub_main, monkeypatch):
    # Never inherit a leaked orchestrator (e.g. from another test module whose
    # lifespan left ``main.nova`` bound to a removed temp vault).
    monkeypatch.setattr(hub_main, "nova", None)
    return TestClient(hub_main.app)


@pytest.fixture
def stub_nova(hub_main, tmp_path, monkeypatch):
    stub = _StubNova(str(tmp_path / "vault"))
    monkeypatch.setattr(hub_main, "nova", stub)
    return stub


@pytest.fixture
def auth_headers(monkeypatch):
    monkeypatch.setenv("NOVA_ACCESS_TOKEN", "sec-test-token")
    return {"Authorization": "Bearer sec-test-token"}


# ─── Access token helpers ─────────────────────────────────────────────────────


def test_verify_access_token_matrix(monkeypatch):
    monkeypatch.setenv("NOVA_ACCESS_TOKEN", "expected-secret")
    assert verify_access_token() is False
    assert verify_access_token(authorization="Bearer wrong") is False
    assert verify_access_token(authorization="Bearer expected-secret") is True
    assert verify_access_token(query_token="expected-secret") is True
    assert verify_access_token(authorization="expected-secret") is True
    assert verify_access_token(query_token="") is False
    assert extract_bearer_token("Bearer abc") == "abc"
    assert extract_bearer_token("abc") == "abc"
    assert extract_bearer_token(None) == ""

    # Explicit expected token override does not depend on env.
    assert verify_access_token(authorization="Bearer x", expected_token="x") is True
    assert verify_access_token(authorization="Bearer x", expected_token="y") is False
    # Unset token disables auth for local development.
    monkeypatch.setenv("NOVA_ACCESS_TOKEN", "")
    assert verify_access_token() is True


# ─── Auth middleware over every /api/* route ──────────────────────────────────


API_CALLS: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/api/policy/status", None),
    ("POST", "/api/config/model", {"model": "gemini-3.5-flash-lite"}),
    ("POST", "/api/decode", None),
    ("POST", "/api/vision/analyze", None),
    ("POST", "/api/tts/speak", {"text": "hi", "voice": "Kore"}),
    ("POST", "/api/agent/chat", {"message": "hi"}),
    ("GET", "/api/memory/search?q=test", None),
    ("GET", "/api/memory/recent", None),
    ("GET", "/api/memory/stats", None),
    ("GET", "/api/memory/graph", None),
    ("POST", "/api/memory/ep_test_1/pin", None),
    ("DELETE", "/api/memory/ep_test_1", None),
    ("GET", "/api/memory/export", None),
    ("GET", "/api/missions", None),
    ("POST", "/api/missions", {"title": "test"}),
    ("PATCH", "/api/missions/m_test_1", {"status": "active"}),
    ("DELETE", "/api/missions/m_test_1", None),
    ("GET", "/api/spokes", None),
    ("POST", "/api/spokes/dispatch", {"command": "none"}),
    ("GET", "/api/telemetry", None),
    ("POST", "/api/learn/correction", {"wrong": "a", "correct": "b"}),
    ("POST", "/api/learn/feedback", {"signal": "useful"}),
    ("GET", "/api/learn/snapshot", None),
    ("POST", "/api/compliance/purge", {"confirm": True}),
]


@pytest.mark.parametrize("method,path,payload", API_CALLS)
def test_every_api_route_requires_token(client, auth_headers, method, path, payload):
    # 1. No credentials -> 401.
    res = client.request(method, path, json=payload)
    assert res.status_code == 401, (method, path, res.status_code)
    assert "sec-test-token" not in res.text

    # 2. Wrong token -> 401.
    res = client.request(method, path, json=payload, headers={"Authorization": "Bearer nope"})
    assert res.status_code == 401, (method, path, res.status_code)

    # 3. Valid bearer token -> passes the auth gate (may fail validation/503 later).
    res = client.request(method, path, json=payload, headers=auth_headers)
    assert res.status_code != 401, (method, path, res.status_code)


def test_unknown_api_path_is_gated_before_routing(client, auth_headers):
    assert client.get("/api/does-not-exist").status_code == 401
    assert client.post("/api/does-not-exist", json={}).status_code == 401
    assert client.get("/api/does-not-exist", headers=auth_headers).status_code == 404


def test_health_and_root_stay_public(client, auth_headers):
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code in (200, 404)


def test_query_token_accepted_on_get(client, auth_headers):
    res = client.get("/api/policy/status?token=sec-test-token")
    assert res.status_code == 200
    assert res.json()["auth_enabled"] is True


# ─── WebSocket auth ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/ws/audio?platform=windows", "/ws/telemetry", "/ws/live"])
def test_ws_endpoints_reject_missing_or_wrong_token(client, auth_headers, path):
    for attempt in (path, path + ("&" if "?" in path else "?") + "token=wrong"):
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(attempt):
                pass
        assert excinfo.value.code == 1008


def test_ws_audio_accepts_valid_token(client, stub_nova, auth_headers):
    with client.websocket_connect("/ws/audio?platform=windows&token=sec-test-token") as ws:
        hello = ws.receive_json()
        while hello.get("type") != "connected":
            hello = ws.receive_json()
        assert hello["type"] == "connected"
        assert hello["platform"] == "windows"
        assert hello["spoke_id"].startswith("spk_")


def test_ws_audio_rejects_invalid_platform(client, stub_nova):
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect("/ws/audio?platform=bad%20platform!"):
            pass
    assert excinfo.value.code == 1008


def test_ws_audio_control_frame_validation(client, stub_nova, hub_main, monkeypatch):
    with client.websocket_connect("/ws/audio?platform=windows") as ws:
        hello = ws.receive_json()
        while hello.get("type") != "connected":
            hello = hello  # pragma: no cover
            hello = ws.receive_json()

        # Malformed JSON frame.
        ws.send_text("{not json")
        assert ws.receive_json() == {"type": "error", "detail": "Malformed JSON control frame"}

        # Non-dict JSON frame.
        ws.send_text("[1, 2, 3]")
        assert ws.receive_json()["type"] == "error"

        # Invalid audio params (booleans, unsupported rate/channels).
        ws.send_json({"action": "start", "sample_rate": True})
        assert ws.receive_json()["detail"] == "Invalid audio parameters"
        ws.send_json({"action": "start", "sample_rate": 12345})
        assert ws.receive_json()["detail"] == "Unsupported audio parameters"
        ws.send_json({"action": "start", "channels": 9})
        assert ws.receive_json()["detail"] == "Unsupported audio parameters"
        ws.send_json({"action": "start", "mime_type": "text/html"})
        assert ws.receive_json()["detail"] == "Unsupported audio mime_type"
        ws.send_json({"action": "start", "model": "gpt-4o"})
        error = ws.receive_json()
        assert error["type"] == "error" and "Unsupported or disallowed model" in error["detail"]

        # Oversized audio buffer.
        with monkeypatch.context() as patch:
            patch.setattr(hub_main, "MAX_WS_AUDIO_BYTES", 8)
            ws.send_bytes(b"\x00" * 16)
            first, second = ws.receive_json(), ws.receive_json()
            assert {"type": "error", "detail": "Audio buffer limit exceeded"} in (first, second)

        # Stop without audio -> explicit error, not a crash.
        ws.send_json({"action": "stop"})
        messages = [ws.receive_json(), ws.receive_json()]
        assert any(m.get("type") == "error" for m in messages)


# ─── CORS ─────────────────────────────────────────────────────────────────────


def test_cors_allows_localhost_only(client):
    preflight = {
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "Authorization",
    }
    ok = client.options(
        "/api/policy/status", headers={"Origin": "http://localhost:5173", **preflight}
    )
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"

    ok_loopback = client.options(
        "/api/policy/status", headers={"Origin": "http://127.0.0.1:8000", **preflight}
    )
    assert ok_loopback.headers.get("access-control-allow-origin") == "http://127.0.0.1:8000"

    bad = client.options(
        "/api/policy/status", headers={"Origin": "https://evil.example", **preflight}
    )
    assert "access-control-allow-origin" not in bad.headers

    bad_simple = client.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad_simple.headers


# ─── Central command choke point ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "payload",
    [
        "rm -rf /",
        "volume_up; calc.exe",
        "volume_up && whoami",
        "$(whoami)",
        "`whoami`",
        "../../windows/system32",
        "volume_up\nlock_screen",
        "volume_up " + "A" * 40,
        "",
        "   ",
        None,
        123,
        ["volume_up"],
        {"command": "volume_up"},
        "format_disk",
        "powershell",
        "cmd",
    ],
)
def test_choke_point_blocks_malformed_and_non_allowlisted(payload):
    backend = NullBackend()
    result = execute_device_command(payload, confirmed=True, backend=backend)
    assert result.executed is False
    assert result.approved is False
    assert result.allowed is False
    assert result.reason in {"invalid_command_format", "invalid_command_type", "command_not_allowlisted"}
    assert backend.executed == []


def test_choke_point_normalizes_allowlisted_low_impact_command():
    backend = NullBackend()
    result = execute_device_command("  VOLUME_UP  ", backend=backend)
    assert result.executed is True
    assert result.allowed is True
    assert result.reason == "approved"
    assert result.command == "volume_up"
    assert backend.executed == [("volume_up", {})]


@pytest.mark.parametrize("command", sorted(HIGH_IMPACT_COMMANDS))
def test_high_impact_commands_are_held_without_literal_confirmation(command):
    for bad_confirm in (False, None, "true", "1", 1, 2, [True], {"yes": True}):
        backend = NullBackend()
        result = execute_device_command(command, confirmed=bad_confirm, backend=backend)
        assert result.allowed is True
        assert result.executed is False
        assert result.approved is False
        assert result.requires_confirmation is True
        assert result.reason == "confirmation_required"
        assert backend.executed == []

    backend = NullBackend()
    confirmed = execute_device_command(command, confirmed=True, backend=backend)
    assert confirmed.executed is True
    assert confirmed.approved is True
    assert confirmed.requires_confirmation is True
    assert backend.executed == [(command, {})]


def test_none_command_is_noop():
    backend = NullBackend()
    result = execute_device_command("none", confirmed=True, backend=backend)
    assert result.allowed is True
    assert result.executed is False
    assert result.reason == "noop"
    assert backend.executed == []


def test_validate_command_args_accepts_scalar_values_and_rejects_bad_payloads():
    clean = validate_command_args({"count": 3, "ratio": 0.5, "flag": True, "label": "hello", "none": None})
    assert clean == {"count": 3, "ratio": 0.5, "flag": True, "label": "hello", "none": None}
    assert validate_command_args(None) == {}

    bad_payloads: list[Any] = [
        "not-a-dict",
        ["a"],
        {"BadKey": 1},
        {"1key": 1},
        {"key-with-dash": 1},
        {"x" * 33: 1},
        {"a": {"nested": 1}},
        {"a": [1, 2]},
        {"a": "line\nbreak"},
        {"a": "null\x00byte"},
        {"a": "x" * 129},
        {"a": float("nan")},
        {"a": float("inf")},
        {f"k{i}": i for i in range(9)},
    ]
    for payload in bad_payloads:
        with pytest.raises(ValueError):
            validate_command_args(payload)


def test_choke_point_reports_invalid_args_and_backend_errors():
    backend = NullBackend()
    result = execute_device_command("volume_up", args={"bad": {"nested": True}}, backend=backend)
    assert result.executed is False
    assert result.reason == "invalid_args"
    assert backend.executed == []

    class _ExplodingBackend:
        def execute(self, command: str, args: dict[str, Any]) -> str:
            raise RuntimeError("boom")

    failed = execute_device_command("volume_up", backend=_ExplodingBackend())
    assert failed.executed is False
    assert failed.reason == "backend_error"
    assert "RuntimeError" in failed.detail


def test_policy_decision_table():
    assert evaluate_device_command("volume_up").approved is True
    assert evaluate_device_command("none").reason == "noop"
    blocked = evaluate_device_command("rm -rf /")
    assert blocked.allowed is False and blocked.approved is False
    held = evaluate_device_command("lock_screen")
    assert held.allowed is True and held.requires_confirmation is True and held.approved is False
    approved = evaluate_device_command("lock_screen", confirmed=True)
    assert approved.approved is True
    assert "none" in ALLOWED_DEVICE_COMMANDS


# ─── Mesh dispatch re-validates policy (defense in depth) ─────────────────────


def _run_mesh_dispatch(mesh: SpokeMeshManager, command: str, **kwargs):
    async def _run():
        return await mesh.dispatch_command(command, **kwargs)

    return asyncio.run(_run())


def _register_recording_spoke(mesh: SpokeMeshManager, capabilities: list[str] | None = None):
    ws = _RecordingWebSocket()
    spoke = asyncio.run(
        mesh.register(
            websocket=ws,
            platform="windows",
            name="Test Spoke",
            role="audio-spoke",
            capabilities=capabilities if capabilities is not None else ["os-commands", "audio"],
        )
    )
    ws.sent.clear()  # Drop the mesh_update broadcast triggered by register().
    return spoke, ws


def test_mesh_dispatch_blocks_non_allowlisted_and_held_commands():
    mesh = SpokeMeshManager()
    _, ws = _register_recording_spoke(mesh)

    blocked = _run_mesh_dispatch(mesh, "rm -rf /", confirmed=True)
    assert blocked["status"] == "command_not_allowlisted"
    assert blocked["count"] == 0
    assert ws.sent == []

    held = _run_mesh_dispatch(mesh, "lock_screen")
    assert held["status"] == "confirmation_required"
    assert held["requires_confirmation"] is True
    assert held["count"] == 0
    assert ws.sent == []

    # Callers cannot smuggle confirmation through args or non-bool values.
    smuggled = _run_mesh_dispatch(mesh, "go_home", confirmed="true", args={"confirmed": True})
    assert smuggled["status"] == "confirmation_required"
    assert ws.sent == []

    noop = _run_mesh_dispatch(mesh, "none", confirmed=True)
    assert noop["status"] == "noop"
    assert ws.sent == []


def test_mesh_dispatch_packet_contains_confirmed_flag_and_validated_args():
    mesh = SpokeMeshManager()
    spoke, ws = _register_recording_spoke(mesh)

    low = _run_mesh_dispatch(mesh, "volume_up", args={"steps": 2})
    assert low["status"] == "dispatched"
    assert low["count"] == 1
    assert low["delivered_to"] == [spoke.spoke_id]
    assert ws.sent[-1]["type"] == "spoke_command"
    assert ws.sent[-1]["command"] == "volume_up"
    assert ws.sent[-1]["confirmed"] is False
    assert ws.sent[-1]["args"] == {"steps": 2}

    high = _run_mesh_dispatch(mesh, "lock_screen", confirmed=True)
    assert high["status"] == "dispatched"
    assert ws.sent[-1]["command"] == "lock_screen"
    assert ws.sent[-1]["confirmed"] is True

    bad_args = _run_mesh_dispatch(mesh, "volume_up", args={"bad": {"nested": 1}})
    assert bad_args["status"] == "invalid_args"
    assert bad_args["count"] == 0
    assert len(ws.sent) == 2


def test_mesh_dispatch_skips_spokes_without_os_command_capability():
    mesh = SpokeMeshManager()
    _, ws = _register_recording_spoke(mesh, capabilities=["audio"])
    result = _run_mesh_dispatch(mesh, "volume_up")
    assert result["status"] == "dispatched"
    assert result["count"] == 0
    assert ws.sent == []


# ─── Orchestrator policy behaviour ────────────────────────────────────────────


class _CommandBrain(_StubBrain):
    def __init__(self, device_command: str):
        super().__init__()
        self.device_command = device_command

    async def infer_audio(self, **_kwargs):
        decoded = NeuralDecodeSchema.model_construct(
            roman_urdu_transcript="Volume barha do",
            english_translation="Increase the volume",
            aasan_khulasa=["Volume barhao"],
            emotion_state="happy",
            urgency_score=10,
            sound_events=["speech"],
            device_command=self.device_command,
        )
        return decoded, self.model


def _run_orchestrator(device_command: str):
    async def _run():
        vault = os.environ["CHROMA_DIR"]
        memory = EpisodicMemoryStore(persist_dir=vault)
        missions = MissionQueueStore(persist_dir=vault)
        mesh = SpokeMeshManager()
        ws = _RecordingWebSocket()
        await mesh.register(
            websocket=ws,
            platform="windows",
            name="Spoke",
            role="audio-spoke",
            capabilities=["os-commands"],
        )
        ws.sent.clear()
        orch = NovaOrchestrator(
            brain=_CommandBrain(device_command),
            memory=memory,
            missions=missions,
            mesh=mesh,
            telemetry=SystemTelemetryMonitor(),
            learner=AdaptiveLearner(),
        )
        response = await orch.execute_audio_pipeline(audio_bytes=b"\x00\x00" * 160, platform="unit")
        saved = await memory.recent(limit=1)
        return response, ws.sent, saved

    return asyncio.run(_run())


def test_orchestrator_holds_high_impact_command_for_confirmation():
    response, sent, saved = _run_orchestrator("lock_screen")
    assert response.spoke_command == "none"
    assert response.pending_command == "lock_screen"
    assert response.command_confirmation_required is True
    assert "command_confirmation_required" in response.policy_flags
    assert not any(m.get("type") == "spoke_command" for m in sent)
    confirm_events = [m for m in sent if m.get("type") == "command_confirmation_request"]
    assert confirm_events and confirm_events[0]["command"] == "lock_screen"
    assert saved[0]["device_command"] == "none"


def test_orchestrator_blocks_disallowed_command_from_model():
    response, sent, saved = _run_orchestrator("rm -rf /")
    assert response.spoke_command == "none"
    assert response.pending_command == "none"
    assert response.command_confirmation_required is False
    assert "disallowed_command_blocked" in response.policy_flags
    assert not any(m.get("type") in {"spoke_command", "command_confirmation_request"} for m in sent)
    assert saved[0]["device_command"] == "none"


def test_orchestrator_dispatches_low_impact_command():
    response, sent, saved = _run_orchestrator("volume_up")
    assert response.spoke_command == "volume_up"
    assert response.command_confirmation_required is False
    packets = [m for m in sent if m.get("type") == "spoke_command"]
    assert packets and packets[0]["command"] == "volume_up"
    assert packets[0]["confirmed"] is False
    assert saved[0]["device_command"] == "volume_up"


# ─── HTTP input validation ────────────────────────────────────────────────────


def test_decode_upload_validation(client, stub_nova, auth_headers, monkeypatch, hub_main):
    url = "/api/decode"
    audio = ("clip.wav", b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav")

    # Unsupported content type.
    res = client.post(
        url, headers=auth_headers, files={"file": ("note.txt", b"hello", "text/plain")}
    )
    assert res.status_code == 415

    # Invalid platform identifier.
    res = client.post(
        url,
        headers=auth_headers,
        files={"file": audio},
        data={"platform": "bad platform!"},
    )
    assert res.status_code == 400

    # Empty audio payload.
    res = client.post(
        url, headers=auth_headers, files={"file": ("empty.wav", b"", "audio/wav")}
    )
    assert res.status_code == 400

    # Oversized payload.
    with monkeypatch.context() as patch:
        patch.setattr(hub_main, "MAX_AUDIO_UPLOAD_BYTES", 8)
        res = client.post(url, headers=auth_headers, files={"file": audio})
        assert res.status_code == 413

    # Disallowed model rejected before any provider call.
    res = client.post(
        url, headers=auth_headers, files={"file": audio}, data={"model": "gpt-4o"}
    )
    assert res.status_code == 400
    assert "Unsupported or disallowed model" in res.json()["detail"]


def test_vision_upload_validation(client, stub_nova, auth_headers, monkeypatch, hub_main):
    url = "/api/vision/analyze"
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

    res = client.post(
        url,
        headers=auth_headers,
        files={"file": ("screen.txt", b"hello", "text/plain")},
    )
    assert res.status_code == 415

    res = client.post(
        url,
        headers=auth_headers,
        files={"file": ("screen.png", b"", "image/png")},
    )
    assert res.status_code == 400

    res = client.post(
        url,
        headers=auth_headers,
        files={"file": ("screen.png", png, "image/png")},
        data={"platform": "bad platform!"},
    )
    assert res.status_code == 400

    with monkeypatch.context() as patch:
        patch.setattr(hub_main, "MAX_IMAGE_UPLOAD_BYTES", 8)
        res = client.post(
            url,
            headers=auth_headers,
            files={"file": ("screen.png", png, "image/png")},
        )
        assert res.status_code == 413

    res = client.post(
        url,
        headers=auth_headers,
        files={"file": ("screen.png", png, "image/png")},
        data={"model": "deepseek-v4.1-flash-free"},
    )
    # DeepSeek is not configured in tests, so its model id is not selectable.
    assert res.status_code == 400


def test_request_schema_validation(client, stub_nova, auth_headers):
    # TTS: unknown voice, blank text, oversized text.
    assert (
        client.post(
            "/api/tts/speak", headers=auth_headers, json={"text": "hi", "voice": "EvilVoice"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/tts/speak", headers=auth_headers, json={"text": "   ", "voice": "Kore"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/tts/speak", headers=auth_headers, json={"text": "x" * 1300, "voice": "Kore"}
        ).status_code
        == 422
    )

    # Chat: blank message, bad history role, too many history turns.
    assert client.post("/api/agent/chat", headers=auth_headers, json={"message": "  "}).status_code == 422
    assert (
        client.post(
            "/api/agent/chat",
            headers=auth_headers,
            json={"message": "hi", "history": [{"role": "root", "text": "x"}]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/agent/chat",
            headers=auth_headers,
            json={"message": "hi", "history": [{"role": "user", "text": "x"}] * 21},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/agent/chat", headers=auth_headers, json={"message": "hi", "model": "gpt-4o"}
        ).status_code
        == 400
    )

    # Model switch: disallowed model rejected, allowlisted model accepted.
    assert (
        client.post(
            "/api/config/model", headers=auth_headers, json={"model": "gemini-2.5-flash"}
        ).status_code
        == 400
    )
    switched = client.post(
        "/api/config/model", headers=auth_headers, json={"model": "gemini-4-neon"}
    )
    assert switched.status_code == 200
    assert switched.json()["model"] == "gemini-4-neon"
    assert stub_nova.brain.model == "gemini-4-neon"


def test_memory_and_mission_id_validation(client, stub_nova, auth_headers):
    assert client.get("/api/memory/search?q=", headers=auth_headers).status_code == 422
    assert client.get("/api/memory/search?q=x&limit=999", headers=auth_headers).status_code == 422
    assert client.post("/api/memory/bad.id/pin", headers=auth_headers).status_code == 400
    assert client.delete("/api/memory/bad.id", headers=auth_headers).status_code == 400
    assert client.delete("/api/memory/ep_missing", headers=auth_headers).status_code == 404

    assert client.get("/api/missions?status=bogus", headers=auth_headers).status_code == 400
    assert (
        client.post(
            "/api/missions", headers=auth_headers, json={"title": "   "}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/missions",
            headers=auth_headers,
            json={"title": "Test", "priority": "super-urgent"},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            "/api/missions/bad.id", headers=auth_headers, json={"status": "active"}
        ).status_code
        == 400
    )
    assert (
        client.patch(
            "/api/missions/m_missing", headers=auth_headers, json={"status": "active"}
        ).status_code
        == 404
    )
    created = client.post(
        "/api/missions", headers=auth_headers, json={"title": "Security mission", "priority": "high"}
    )
    assert created.status_code == 200
    mission_id = created.json()["id"]
    patched = client.patch(
        f"/api/missions/{mission_id}", headers=auth_headers, json={"status": "completed"}
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "completed"


def test_spoke_dispatch_http_validation(client, stub_nova, auth_headers):
    url = "/api/spokes/dispatch"

    # Non-allowlisted commands rejected with 400.
    for bad in ("rm -rf /", "volume_up; calc", "unknown_command"):
        res = client.post(url, headers=auth_headers, json={"command": bad, "confirmed": True})
        assert res.status_code == 400, bad

    # High-impact command without literal confirmation is held, never dispatched.
    held = client.post(url, headers=auth_headers, json={"command": "lock_screen"})
    assert held.status_code == 200
    assert held.json()["status"] == "confirmation_required"
    assert held.json()["count"] == 0
    assert stub_nova.mesh.list_spokes() == []

    # Truthy non-boolean confirmation is rejected by schema validation.
    for bad_confirm in ("true", 1, "yes"):
        res = client.post(
            url, headers=auth_headers, json={"command": "lock_screen", "confirmed": bad_confirm}
        )
        assert res.status_code == 422, bad_confirm

    # Invalid args rejected.
    res = client.post(
        url,
        headers=auth_headers,
        json={"command": "volume_up", "args": {"nested": {"x": 1}}},
    )
    assert res.status_code == 400

    # Invalid target spoke id rejected.
    res = client.post(
        url,
        headers=auth_headers,
        json={"command": "volume_up", "target_spoke_id": "bad id!"},
    )
    assert res.status_code == 422

    # Valid low-impact command dispatches (count 0 with no spokes connected).
    ok = client.post(url, headers=auth_headers, json={"command": "volume_up", "args": {"steps": 1}})
    assert ok.status_code == 200
    assert ok.json()["status"] == "dispatched"

    # Explicitly confirmed high-impact command dispatches.
    confirmed = client.post(url, headers=auth_headers, json={"command": "lock_screen", "confirmed": True})
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "dispatched"
    assert confirmed.json()["requires_confirmation"] is True


def test_compliance_purge_requires_explicit_confirmation(client, stub_nova, auth_headers, monkeypatch, hub_main):
    calls: list[str] = []
    monkeypatch.setattr(hub_main, "purge_persisted_data", lambda: calls.append("purged"))

    # Seed data.
    asyncio.run(
        stub_nova.memory.save_episode(
            transcript="Test episode", bullets=["bullet"], platform="unit"
        )
    )
    asyncio.run(stub_nova.missions.add_mission(title="Test mission", priority="medium"))
    asyncio.run(stub_nova.learner.correction(wrong="nova", correct="N.O.V.A."))

    # Missing or non-literal confirmation is rejected.
    assert client.post("/api/compliance/purge", headers=auth_headers, json={}).status_code == 400
    assert (
        client.post(
            "/api/compliance/purge", headers=auth_headers, json={"confirm": "true"}
        ).status_code
        == 422
    )
    assert calls == []
    assert len(asyncio.run(stub_nova.memory.recent(limit=5))) == 1

    res = client.post("/api/compliance/purge", headers=auth_headers, json={"confirm": True})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "purged"
    assert body["episodes_deleted"] == 1
    assert body["missions_deleted"] == 1
    assert calls == ["purged"]
    assert asyncio.run(stub_nova.memory.recent(limit=5)) == []
    assert asyncio.run(stub_nova.missions.list_missions(status="all")) == []
    assert asyncio.run(stub_nova.learner.snapshot())["corrections"] == {}


def test_learning_endpoints_validate_and_persist(client, stub_nova, auth_headers):
    bad = client.post(
        "/api/learn/correction", headers=auth_headers, json={"wrong": " ", "correct": "x"}
    )
    assert bad.status_code == 422
    ok = client.post(
        "/api/learn/correction",
        headers=auth_headers,
        json={"wrong": "hyperion", "correct": "HYPERION"},
    )
    assert ok.status_code == 200
    assert ok.json()["wrong"] == "hyperion"

    bad_feedback = client.post(
        "/api/learn/feedback", headers=auth_headers, json={"signal": "amazing"}
    )
    assert bad_feedback.status_code == 422
    ok_feedback = client.post(
        "/api/learn/feedback",
        headers=auth_headers,
        json={"signal": "useful", "alert_id": "alert_1"},
    )
    assert ok_feedback.status_code == 200
    snapshot = client.get("/api/learn/snapshot", headers=auth_headers)
    assert snapshot.status_code == 200
    data = snapshot.json()
    assert data["corrections"]["hyperion"] == "HYPERION"
    assert data["feedback"]["useful"] == 1
    assert data["alert_priority"]["alert_1"] == 1
