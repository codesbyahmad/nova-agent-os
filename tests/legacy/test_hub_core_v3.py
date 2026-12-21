import sys
import json
from pathlib import Path

HUB_DIR = Path(__file__).resolve().parent.parent / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import pytest
from fastapi.testclient import TestClient

import main as hub_main
from core.compliance import redact_sensitive_info, strip_sensitive_fields
from core.learning import LearningStore
from core.memory import EpisodicMemoryStore
from core.orchestrator import NovaOrchestrator, TelemetryResponse
from core.slate_sync import SlateStore


def make_client():
    return TestClient(hub_main.app)


# ---------------------------------------------------------------------------
# Redaction / credential stripping
# ---------------------------------------------------------------------------
def test_redact_cnics():
    text = "Reference CNIC: 12345-6789012-3"
    out = redact_sensitive_info(text)
    assert "[REDACTED ID]" in out
    assert "12345-6789012-3" not in out


def test_redact_otp():
    out = redact_sensitive_info("OTP: 123456")
    assert "[REDACTED OTP]" in out


def test_redact_card_number():
    out = redact_sensitive_info("Card 4111111111111111")
    assert "[REDACTED CARD]" in out


def test_redact_bearer_token():
    out = redact_sensitive_info("Authorization: Bearer abc.def.ghi")
    assert "Bearer [REDACTED]" in out


def test_redact_password_assignment():
    out = redact_sensitive_info("password: hunter2")
    assert "[REDACTED CREDENTIAL]" in out


def test_strip_sensitive_fields_removes_credential_keys():
    payload = {
        "password": "x",
        "passwd": "y",
        "secret": "z",
        "cookie": "c",
        "session_token": "s",
        "access_token": "a",
        "api_key": "k",
        "safe": "ok",
    }
    clean = strip_sensitive_fields(payload)
    for key in ("password", "passwd", "secret", "cookie", "session_token", "access_token", "api_key"):
        assert key not in clean
    assert clean["safe"] == "ok"


def test_strip_sensitive_fields_redacts_strings():
    payload = {"note": "OTP: 123456"}
    clean = strip_sensitive_fields(payload)
    assert "[REDACTED OTP]" in clean["note"]


# ---------------------------------------------------------------------------
# GET /health
# ---------------------------------------------------------------------------
def test_health():
    client = make_client()
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "online"
    assert data["system"] == "N.O.V.A. Agent OS"


# ---------------------------------------------------------------------------
# Tasks prioritization (P1_CRITICAL / P2_ACTION / P3_ARCHIVE)
# ---------------------------------------------------------------------------
def test_task_priorities(tmp_path, monkeypatch):
    tasks_path = tmp_path / "nova_tasks.json"
    monkeypatch.setattr(hub_main, "tasks_path", tasks_path)
    client = make_client()

    for priority in ("P1_CRITICAL", "P2_ACTION", "P3_ARCHIVE"):
        response = client.post("/api/tasks", json={"title": f"Task {priority}", "priority": priority})
        assert response.status_code == 200
        assert response.json()["task"]["priority"] == priority

    response = client.get("/api/tasks")
    tasks = response.json()["tasks"]
    assert len(tasks) == 3
    assert {t["priority"] for t in tasks} == {"P1_CRITICAL", "P2_ACTION", "P3_ARCHIVE"}


# ---------------------------------------------------------------------------
# Sentinel prioritization
# ---------------------------------------------------------------------------
def test_sentinel_priorities(tmp_path, monkeypatch):
    alerts_path = tmp_path / "nova_alerts.json"
    monkeypatch.setattr(hub_main, "alerts_path", alerts_path)
    client = make_client()

    for priority in ("P1_CRITICAL", "P2_ACTION", "P3_ARCHIVE"):
        response = client.post("/api/sentinel/ingest", json={"message": f"Alert {priority}", "priority": priority})
        assert response.status_code == 200
        assert response.json()["alert"]["priority"] == priority


# ---------------------------------------------------------------------------
# Action approval gating
# ---------------------------------------------------------------------------
def test_action_approve_and_reject(tmp_path, monkeypatch):
    actions_path = tmp_path / "nova_actions.json"
    monkeypatch.setattr(hub_main, "actions_path", actions_path)

    def seed(actions: dict) -> None:
        hub_main.write_json(actions_path, actions)

    seed(
        {
            "act_1": {
                "id": "act_1",
                "approval_id": "act_1",
                "status": "pending",
                "action": {"description": "Do the thing"},
                "requires_approval": True,
                "created_at": "2026-01-01T00:00:00+00:00",
            },
            "act_2": {
                "id": "act_2",
                "approval_id": "act_2",
                "status": "pending",
                "action": {"description": "Do something else"},
                "requires_approval": True,
                "created_at": "2026-01-01T00:00:00+00:00",
            },
        }
    )
    client = make_client()

    response = client.post("/api/actions/approve", json={"action_id": "act_1"})
    assert response.status_code == 200
    assert response.json()["action"]["status"] == "approved"

    response = client.post("/api/actions/reject", json={"action_id": "act_2"})
    assert response.status_code == 200
    assert response.json()["action"]["status"] == "rejected"

    response = client.post("/api/actions/approve", json={"action_id": "missing"})
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# SLATE ICS import + deadline listing
# ---------------------------------------------------------------------------
def test_slate_ics_import_and_deadlines(tmp_path, monkeypatch):
    slate_file = tmp_path / "nova_slate.json"
    store = SlateStore(path=str(slate_file))
    monkeypatch.setattr(hub_main, "slate_store", store)
    client = make_client()

    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:Project Deadline\r\n"
        "DTSTART:20261201T000000Z\r\n"
        "DTEND:20261202T000000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    response = client.post(
        "/api/slate/import-ics",
        files={"file": ("cal.ics", ics, "text/calendar")},
    )
    assert response.status_code == 200

    response = client.get("/api/slate/deadlines")
    assert response.status_code == 200
    deadlines = response.json()["deadlines"]
    assert any(item["title"] == "Project Deadline" for item in deadlines)


# ---------------------------------------------------------------------------
# POST /api/compliance/purge (clears persisted JSON state)
# ---------------------------------------------------------------------------
def test_compliance_purge_clears_state(tmp_path, monkeypatch):
    tasks_path = tmp_path / "nova_tasks.json"
    alerts_path = tmp_path / "nova_alerts.json"
    actions_path = tmp_path / "nova_actions.json"
    learning_path = tmp_path / "nova_learning.json"
    slate_path = tmp_path / "nova_slate.json"

    hub_main.write_json(tasks_path, [{"id": "t1", "title": "Task", "priority": "P2_ACTION"}])
    hub_main.write_json(alerts_path, [{"id": "a1", "message": "Alert", "priority": "P2_ACTION"}])
    hub_main.write_json(
        actions_path,
        {
            "act_1": {
                "id": "act_1",
                "approval_id": "act_1",
                "status": "pending",
                "action": {},
                "requires_approval": True,
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        },
    )
    learning_path.write_text(
        json.dumps(
            {"corrections": {"suno": "sonu"}, "feedback": {"useful": 1, "dismissed": 0}, "alert_priority": {}, "style": {}}
        ),
        encoding="utf-8",
    )
    slate_path.write_text(
        json.dumps(
            {
                "deadlines": [
                    {"source": "uol_slate", "title": "D", "description": "", "starts_at": None, "due_at": None, "timezone": "floating", "synced_at": "x"}
                ],
                "notes": [{"source": "uol_slate", "course": "c", "title": "t", "content": "x"}],
                "sync": {"last_synced_at": None, "source": "uol_slate"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(hub_main, "tasks_path", tasks_path)
    monkeypatch.setattr(hub_main, "alerts_path", alerts_path)
    monkeypatch.setattr(hub_main, "actions_path", actions_path)
    monkeypatch.setattr(hub_main, "learning_store", LearningStore(path=str(learning_path)))
    monkeypatch.setattr(hub_main, "slate_store", SlateStore(path=str(slate_path)))
    # purge_persisted_data() deletes live hub/*.json files; stub it so live state
    # can never be touched by this test.
    monkeypatch.setattr(hub_main, "purge_persisted_data", lambda: None)

    client = make_client()
    response = client.post("/api/compliance/purge")
    assert response.status_code == 200
    assert response.json() == {"purged": True}

    assert hub_main.read_json(tasks_path, None) == []
    assert hub_main.read_json(alerts_path, None) == []
    assert hub_main.read_json(actions_path, None) == {}

    learning = hub_main.read_json(learning_path, None)
    assert isinstance(learning, dict)
    assert learning.get("corrections") == {}
    assert learning.get("alert_priority") == {}

    slate = hub_main.read_json(slate_path, None)
    assert isinstance(slate, dict)
    assert slate.get("deadlines") == []
    assert slate.get("notes") == []


# ---------------------------------------------------------------------------
# POST /api/learn/correction
# ---------------------------------------------------------------------------
def test_learn_correction(tmp_path, monkeypatch):
    learning_path = tmp_path / "nova_learning.json"
    monkeypatch.setattr(hub_main, "learning_store", LearningStore(path=str(learning_path)))
    client = make_client()

    response = client.post("/api/learn/correction", json={"wrong": "suno", "correct": "sonu"})
    assert response.status_code == 200
    data = response.json()
    assert data["wrong"] == "suno"
    assert data["correct"] == "sonu"

    persisted = json.loads(learning_path.read_text(encoding="utf-8"))
    assert persisted["corrections"] == {"suno": "sonu"}


# ---------------------------------------------------------------------------
# POST /api/learn/feedback
# ---------------------------------------------------------------------------
def test_learn_feedback(tmp_path, monkeypatch):
    learning_path = tmp_path / "nova_learning.json"
    monkeypatch.setattr(hub_main, "learning_store", LearningStore(path=str(learning_path)))
    client = make_client()

    response = client.post("/api/learn/feedback", json={"signal": "useful", "alert_id": "a1"})
    assert response.status_code == 200
    data = response.json()
    assert data["signal"] == "useful"

    persisted = json.loads(learning_path.read_text(encoding="utf-8"))
    assert persisted["feedback"]["useful"] == 1
    assert persisted["alert_priority"]["a1"] == 1


# ---------------------------------------------------------------------------
# POST /api/copilot/assist (stub brain + memory)
# ---------------------------------------------------------------------------
def test_copilot_assist(tmp_path, monkeypatch):
    class _StubBrain:
        async def assist_text(self, instruction, context=""):
            return "stub answer"

    memory = EpisodicMemoryStore(persist_dir=str(tmp_path / "mem"))
    nova = NovaOrchestrator(brain=_StubBrain(), memory=memory, learner=None)
    monkeypatch.setattr(hub_main, "nova", nova)
    client = make_client()

    response = client.post("/api/copilot/assist", json={"instruction": "hello"})
    assert response.status_code == 200
    data = response.json()
    assert data["answer"] == "stub answer"
    assert data["memory_hits"] == 0
    assert data["approval_required"] is False


# ---------------------------------------------------------------------------
# NOVA_ACCESS_TOKEN enforcement
# ---------------------------------------------------------------------------
def test_access_token_enforcement(monkeypatch):
    monkeypatch.setenv("NOVA_ACCESS_TOKEN", "secret123")
    client = make_client()

    response = client.get("/api/tasks")
    assert response.status_code == 401

    response = client.get("/api/tasks", headers={"Authorization": "Bearer secret123"})
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# /ws/audio WebSocket lifecycle (stubbed orchestrator, no live Gemini call)
# ---------------------------------------------------------------------------
def test_ws_audio_lifecycle(monkeypatch):
    class _StubPipelineNova:
        async def execute_audio_pipeline(self, **kwargs):
            return TelemetryResponse(
                episode_id="ep_test",
                roman_urdu_transcript="test transcript",
                aasan_khulasa=["test summary"],
                formatted_display="Test result",
                robot_state="happy",
                spoke_command="none",
                latency_ms=1,
                memory_hits=0,
            )

    monkeypatch.setattr(hub_main, "nova", _StubPipelineNova())
    monkeypatch.delenv("NOVA_ACCESS_TOKEN", raising=False)
    client = make_client()

    with client.websocket_connect("/ws/audio?platform=windows") as ws:
        hello = ws.receive_json()
        assert hello == {"type": "connected", "state": "idle", "platform": "windows"}

        ws.send_json({"action": "start"})
        listening = ws.receive_json()
        assert listening == {"type": "state", "state": "listening"}

        ws.send_bytes(b"\x00\x00" * 160)

        ws.send_json({"action": "stop"})
        thinking = ws.receive_json()
        assert thinking == {"type": "state", "state": "thinking"}
        state_msg = ws.receive_json()
        assert state_msg["type"] == "state"
        result_msg = ws.receive_json()
        assert result_msg["type"] == "result"
        assert result_msg["robot_state"] == "happy"
        assert result_msg["formatted_display"] == "Test result"


# ---------------------------------------------------------------------------
# /api/slate/ingest-notes + /api/slate/deadlines
# ---------------------------------------------------------------------------
def test_slate_ingest_notes_and_deadlines(tmp_path, monkeypatch):
    slate_file = tmp_path / "nova_slate.json"
    store = SlateStore(path=str(slate_file))
    monkeypatch.setattr(hub_main, "slate_store", store)
    monkeypatch.delenv("NOVA_ACCESS_TOKEN", raising=False)
    client = make_client()

    response = client.post(
        "/api/slate/ingest-notes",
        json={"course": "CS101", "title": "Assignment", "content": "Submit report"},
    )
    assert response.status_code == 200
    note = response.json()
    assert note["course"] == "CS101"
    assert note["title"] == "Assignment"
    assert note["content"] == "Submit report"

    persisted = json.loads(slate_file.read_text(encoding="utf-8"))
    assert any(
        item["title"] == "Assignment" and item["course"] == "CS101"
        for item in persisted["notes"]
    )

    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:Midterm Exam\r\n"
        "DTSTART:20261215T000000Z\r\n"
        "DTEND:20261215T010000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    response = client.post(
        "/api/slate/import-ics",
        files={"file": ("cal.ics", ics, "text/calendar")},
    )
    assert response.status_code == 200

    response = client.get("/api/slate/deadlines")
    assert response.status_code == 200
    data = response.json()
    assert any(item["title"] == "Midterm Exam" for item in data["deadlines"])
    assert "sync" in data


# ---------------------------------------------------------------------------
# /api/sentinel/ingest: redaction + priority
# ---------------------------------------------------------------------------
def test_sentinel_ingest_redaction_and_priority(tmp_path, monkeypatch):
    alerts_path = tmp_path / "nova_alerts.json"
    monkeypatch.setattr(hub_main, "alerts_path", alerts_path)
    monkeypatch.delenv("NOVA_ACCESS_TOKEN", raising=False)
    client = make_client()

    for priority in ("P1_CRITICAL", "P2_ACTION", "P3_ARCHIVE"):
        response = client.post(
            "/api/sentinel/ingest",
            json={
                "message": f"Alert {priority}: OTP 123456 CNIC 12345-6789012-3",
                "source": "sentinel",
                "priority": priority,
            },
        )
        assert response.status_code == 200
        alert = response.json()["alert"]
        assert alert["priority"] == priority
        assert "[REDACTED OTP]" in alert["message"]
        assert "[REDACTED ID]" in alert["message"]
        assert "123456" not in alert["message"]
        assert "12345-6789012-3" not in alert["message"]

    persisted = json.loads(alerts_path.read_text(encoding="utf-8"))
    assert len(persisted) == 3
    assert {item["priority"] for item in persisted} == {
        "P1_CRITICAL", "P2_ACTION", "P3_ARCHIVE"
    }
    assert all("[REDACTED OTP]" in item["message"] for item in persisted)


# ---------------------------------------------------------------------------
# NOVA_ACCESS_TOKEN enforcement across protected routes
# ---------------------------------------------------------------------------
def test_access_token_enforcement_protected_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVA_ACCESS_TOKEN", "secret123")

    tasks_path = tmp_path / "nova_tasks.json"
    alerts_path = tmp_path / "nova_alerts.json"
    actions_path = tmp_path / "nova_actions.json"
    learning_path = tmp_path / "nova_learning.json"
    slate_path = tmp_path / "nova_slate.json"

    monkeypatch.setattr(hub_main, "tasks_path", tasks_path)
    monkeypatch.setattr(hub_main, "alerts_path", alerts_path)
    monkeypatch.setattr(hub_main, "actions_path", actions_path)
    monkeypatch.setattr(hub_main, "learning_store", LearningStore(path=str(learning_path)))
    monkeypatch.setattr(hub_main, "slate_store", SlateStore(path=str(slate_path)))
    monkeypatch.setattr(hub_main, "purge_persisted_data", lambda: None)

    hub_main.write_json(
        actions_path,
        {
            "act_1": {
                "id": "act_1",
                "approval_id": "act_1",
                "status": "pending",
                "action": {"description": "Do the thing"},
                "requires_approval": True,
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        },
    )

    client = make_client()
    auth = {"Authorization": "Bearer secret123"}

    # No token -> 401 on every protected route.
    assert client.post("/api/compliance/purge").status_code == 401
    assert client.get("/api/slate/deadlines").status_code == 401
    assert client.post("/api/actions/approve", json={"action_id": "act_1"}).status_code == 401

    # Correct token -> 200 on every protected route (approve before purge,
    # since purge clears the actions store).
    approve = client.post("/api/actions/approve", headers=auth, json={"action_id": "act_1"})
    assert approve.status_code == 200
    assert approve.json()["action"]["status"] == "approved"
    assert client.get("/api/slate/deadlines", headers=auth).status_code == 200
    assert client.post("/api/compliance/purge", headers=auth).status_code == 200
