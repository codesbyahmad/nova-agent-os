import json
import os
import threading
from pathlib import Path
from typing import Any


class LearningStore:
    def __init__(self, path: str | None = None):
        hub_dir = Path(__file__).resolve().parent.parent
        self.path = Path(path or os.environ.get("NOVA_LEARNING_FILE") or hub_dir / "nova_learning.json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"corrections": {}, "feedback": {"useful": 0, "dismissed": 0}, "alert_priority": {}, "style": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {"corrections": {}, "feedback": {"useful": 0, "dismissed": 0}, "alert_priority": {}, "style": {}}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    async def correction(self, wrong: str, correct: str) -> dict[str, str]:
        with self._lock:
            corrections = self._data.setdefault("corrections", {})
            corrections[wrong] = correct
            style = self._data.setdefault("style", {})
            style["personal_vocabulary"] = f"Prefer '{correct}' instead of '{wrong}'"
            self._save()
        return {"wrong": wrong, "correct": correct}

    async def feedback(self, signal: str, alert_id: str | None = None) -> dict[str, Any]:
        if signal not in ("useful", "dismissed"):
            raise ValueError("signal must be useful or dismissed")
        with self._lock:
            feedback = self._data.setdefault("feedback", {"useful": 0, "dismissed": 0})
            feedback[signal] = int(feedback.get(signal, 0)) + 1
            if alert_id:
                scoring = self._data.setdefault("alert_priority", {})
                delta = 1 if signal == "useful" else -1
                scoring[alert_id] = int(scoring.get(alert_id, 0)) + delta
            self._save()
        return {"signal": signal, "feedback": feedback}

    async def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    async def purge(self) -> None:
        with self._lock:
            self._data = {"corrections": {}, "feedback": {"useful": 0, "dismissed": 0}, "alert_priority": {}}
            self._save()

    async def prompt_context(self) -> str:
        with self._lock:
            corrections = self._data.get("corrections", {})
            style = self._data.get("style", {})
        lines = []
        if isinstance(corrections, dict) and corrections:
            lines.append("Personal vocabulary corrections:")
            for wrong, correct in corrections.items():
                lines.append(f"- {wrong} -> {correct}")
        if isinstance(style, dict) and style:
            lines.append("Adaptive style rules:")
            for key, value in style.items():
                lines.append(f"- {key}: {value}")
        return "\n".join(lines)


class AdaptiveLearner(LearningStore):
    """Compatibility name for the adaptive learning engine."""
