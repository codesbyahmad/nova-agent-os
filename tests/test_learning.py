"""Offline tests for the adaptive learning store (corrections, feedback, purge)."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from core.learning import AdaptiveLearner, LearningStore  # noqa: E402


def test_learning_corrections_feedback_and_snapshot(tmp_path):
    path = tmp_path / "learning.json"
    store = LearningStore(path=str(path))
    assert store.path == path
    assert asyncio.run(store.snapshot()) == {
        "corrections": {},
        "feedback": {"useful": 0, "dismissed": 0},
        "alert_priority": {},
        "style": {},
    }
    assert asyncio.run(store.prompt_context()) == ""

    result = asyncio.run(store.correction(wrong="hyperion", correct="HYPERION"))
    assert result == {"wrong": "hyperion", "correct": "HYPERION"}
    asyncio.run(store.correction(wrong="nova os", correct="N.O.V.A. Agent OS"))

    useful = asyncio.run(store.feedback(signal="useful", alert_id="alert_1"))
    assert useful["feedback"]["useful"] == 1
    dismissed = asyncio.run(store.feedback(signal="dismissed", alert_id="alert_1"))
    assert dismissed["feedback"]["dismissed"] == 1
    asyncio.run(store.feedback(signal="dismissed", alert_id="alert_2"))

    snapshot = asyncio.run(store.snapshot())
    assert snapshot["corrections"] == {
        "hyperion": "HYPERION",
        "nova os": "N.O.V.A. Agent OS",
    }
    assert snapshot["feedback"] == {"useful": 1, "dismissed": 2}
    assert snapshot["alert_priority"] == {"alert_1": 0, "alert_2": -1}
    assert snapshot["style"]["personal_vocabulary"] == "Prefer 'N.O.V.A. Agent OS' instead of 'nova os'"

    # Snapshot is a defensive copy.
    snapshot["corrections"]["mutated"] = "nope"
    assert "mutated" not in asyncio.run(store.snapshot())["corrections"]

    context = asyncio.run(store.prompt_context())
    assert "Personal vocabulary corrections:" in context
    assert "- hyperion -> HYPERION" in context
    assert "Adaptive style rules:" in context
    assert "personal_vocabulary" in context

    # Atomic persistence: valid JSON on disk and survives a reload.
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["corrections"]["hyperion"] == "HYPERION"
    reloaded = AdaptiveLearner(path=str(path))
    assert asyncio.run(reloaded.snapshot())["corrections"]["hyperion"] == "HYPERION"

    # Invalid feedback signal is rejected without mutating state.
    with pytest.raises(ValueError):
        asyncio.run(store.feedback(signal="maybe"))
    assert asyncio.run(store.snapshot())["feedback"] == {"useful": 1, "dismissed": 2}

    # Feedback without alert_id only updates counters.
    asyncio.run(store.feedback(signal="useful"))
    assert asyncio.run(store.snapshot())["feedback"]["useful"] == 2
    assert set(asyncio.run(store.snapshot())["alert_priority"]) == {"alert_1", "alert_2"}

    # Purge wipes corrections, feedback and alert scoring.
    asyncio.run(store.purge())
    purged = asyncio.run(store.snapshot())
    assert purged["corrections"] == {}
    assert purged["feedback"] == {"useful": 0, "dismissed": 0}
    assert purged["alert_priority"] == {}
    assert asyncio.run(store.prompt_context()) == ""


def test_learning_corrupt_file_falls_back_to_defaults(tmp_path):
    path = tmp_path / "corrupt.json"
    path.write_text("{not valid json", encoding="utf-8")
    store = LearningStore(path=str(path))
    snapshot = asyncio.run(store.snapshot())
    assert snapshot["corrections"] == {}
    assert snapshot["feedback"] == {"useful": 0, "dismissed": 0}

    # Non-dict JSON payload also falls back safely.
    path.write_text('["a", "list"]', encoding="utf-8")
    store2 = LearningStore(path=str(path))
    assert asyncio.run(store2.snapshot()) == {}


def test_learning_honours_env_path(tmp_path, monkeypatch):
    env_path = tmp_path / "env_learning.json"
    monkeypatch.setenv("NOVA_LEARNING_FILE", str(env_path))
    store = LearningStore()
    assert store.path == env_path
    asyncio.run(store.correction(wrong="a", correct="b"))
    assert env_path.exists()
    assert json.loads(env_path.read_text(encoding="utf-8"))["corrections"] == {"a": "b"}
