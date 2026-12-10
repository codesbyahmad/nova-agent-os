import json
import os
import threading
from pathlib import Path
from typing import Any
from icalendar import Calendar
from .compliance import redact_sensitive_info


class SlateStore:
    def __init__(self, path: str | None = None):
        hub_dir = Path(__file__).resolve().parent.parent
        self.path = Path(path or os.environ.get("NOVA_SLATE_FILE") or hub_dir / "nova_slate.json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"deadlines": [], "notes": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"deadlines": [], "notes": []}
        except (json.JSONDecodeError, OSError):
            return {"deadlines": [], "notes": []}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    async def import_ics(self, content: str) -> dict[str, Any]:
        calendar = Calendar.from_ical(content)
        imported: list[dict[str, Any]] = []
        for component in calendar.walk("VEVENT"):
            dtstart = component.get("DTSTART")
            due = component.get("DTEND")
            title = str(component.get("SUMMARY", "Untitled deadline"))
            description = str(component.get("DESCRIPTION", ""))
            start = dtstart.dt.isoformat() if dtstart is not None and hasattr(dtstart, "dt") else None
            end = due.dt.isoformat() if due is not None and hasattr(due, "dt") else None
            imported.append({
                "source": "uol_slate",
                "title": redact_sensitive_info(title),
                "description": redact_sensitive_info(description),
                "starts_at": start,
                "due_at": end,
            })
        with self._lock:
            existing = [item for item in self._data.setdefault("deadlines", []) if item.get("source") == "uol_slate"]
            existing_ids = {(item.get("title"), item.get("due_at")) for item in existing}
            for item in imported:
                if (item["title"], item["due_at"]) not in existing_ids:
                    self._data["deadlines"].append(item)
            self._save()
        return {"imported": len(imported)}

    async def ingest_notes(self, course: str, title: str, content: str) -> dict[str, Any]:
        note = {
            "source": "uol_slate",
            "course": redact_sensitive_info(course),
            "title": redact_sensitive_info(title),
            "content": redact_sensitive_info(content),
        }
        with self._lock:
            self._data.setdefault("notes", []).append(note)
            self._save()
        return note

    async def deadlines(self) -> list[dict[str, Any]]:
        with self._lock:
            deadlines = [dict(item) for item in self._data.get("deadlines", [])]
        deadlines.sort(key=lambda item: str(item.get("due_at") or item.get("starts_at") or ""))
        return deadlines

    async def purge(self) -> None:
        with self._lock:
            self._data = {"deadlines": [], "notes": []}
            self._save()
