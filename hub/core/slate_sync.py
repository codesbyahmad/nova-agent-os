import json
import os
import threading
from datetime import datetime, timezone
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
        if "sync" not in self._data:
            self._data["sync"] = {"last_synced_at": None, "source": "uol_slate"}

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"deadlines": [], "notes": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"deadlines": [], "notes": [], "sync": {"last_synced_at": None, "source": "uol_slate"}}
            data.setdefault("deadlines", [])
            data.setdefault("notes", [])
            data.setdefault("sync", {"last_synced_at": None, "source": "uol_slate"})
            return data
        except (json.JSONDecodeError, OSError):
            return {"deadlines": [], "notes": [], "sync": {"last_synced_at": None, "source": "uol_slate"}}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    async def import_ics(self, content: str) -> dict[str, Any]:
        calendar = Calendar.from_ical(content)
        imported: list[dict[str, Any]] = []
        synced_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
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
                "timezone": getattr(dtstart.dt, "tzinfo", None).tzname(dtstart.dt) if dtstart is not None and hasattr(dtstart, "dt") and getattr(dtstart.dt, "tzinfo", None) is not None else "floating",
                "synced_at": synced_at,
            })
        with self._lock:
            existing = [item for item in self._data.setdefault("deadlines", []) if item.get("source") == "uol_slate"]
            existing_ids = {(item.get("title"), item.get("due_at")) for item in existing}
            for item in imported:
                if (item["title"], item["due_at"]) not in existing_ids:
                    self._data["deadlines"].append(item)
            self._data["sync"] = {
                "last_synced_at": synced_at,
                "source": "uol_slate",
                "imported_count": len(imported),
            }
            self._save()
        return {"imported": len(imported), "sync": self._data["sync"]}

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

    async def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "deadlines": [dict(item) for item in self._data.get("deadlines", [])],
                "notes_count": len(self._data.get("notes", [])),
                "sync": dict(self._data.get("sync", {})),
            }

    async def purge(self) -> None:
        with self._lock:
            self._data = {"deadlines": [], "notes": [], "sync": {"last_synced_at": None, "source": "uol_slate"}}
            self._save()
