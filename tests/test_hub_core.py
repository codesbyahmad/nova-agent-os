import sys
from pathlib import Path

HUB_DIR = Path(__file__).resolve().parent.parent / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import pytest
from fastapi.testclient import TestClient

import main as hub_main
from core.compliance import redact_sensitive_info, strip_sensitive_fields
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
