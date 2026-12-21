import asyncio
import os
import sqlite3
import time
import uuid
from typing import Any, Literal, Optional


class MissionQueueStore:
    """Persistent Tactical Mission & Action Queue auto-populated by N.O.V.A. decodes and manual commands."""

    def __init__(self, persist_dir: Optional[str] = None):
        path = persist_dir or os.environ.get("CHROMA_DIR", "./nova_memory_db")
        os.makedirs(path, exist_ok=True)
        self.db_path = os.path.join(path, "nova_neural_vault.db")
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS missions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    priority TEXT NOT NULL DEFAULT 'medium',
                    status TEXT NOT NULL DEFAULT 'active',
                    due_hint TEXT NOT NULL DEFAULT '',
                    source_episode_id TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    completed_at INTEGER
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_missions_status ON missions(status, created_at DESC)")
            conn.commit()

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "priority": row["priority"],
            "status": row["status"],
            "due_hint": row["due_hint"],
            "source_episode_id": row["source_episode_id"],
            "created_at": row["created_at"],
            "completed_at": row["completed_at"],
        }

    def _add_sync(
        self,
        title: str,
        priority: Literal["low", "medium", "high", "critical"] = "medium",
        due_hint: str = "",
        source_episode_id: str = "",
    ) -> dict[str, Any]:
        m_id = f"msn_{int(time.time())}_{uuid.uuid4().hex[:5]}"
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO missions (id, title, priority, status, due_hint, source_episode_id, created_at, completed_at)
                VALUES (?, ?, ?, 'active', ?, ?, ?, NULL)
                """,
                (m_id, title.strip(), priority, due_hint.strip(), source_episode_id, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM missions WHERE id = ?", (m_id,)).fetchone()
        return self._row_to_dict(row)

    async def add_mission(
        self,
        title: str,
        priority: Literal["low", "medium", "high", "critical"] = "medium",
        due_hint: str = "",
        source_episode_id: str = "",
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._add_sync, title, priority, due_hint, source_episode_id)

    def _list_sync(self, status: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        priority_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        with self._connect() as conn:
            if status and status != "all":
                rows = conn.execute(
                    "SELECT * FROM missions WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM missions ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        items = [self._row_to_dict(r) for r in rows]
        items.sort(key=lambda m: (0 if m["status"] == "active" else 1, priority_rank.get(m["priority"], 2), -m["created_at"]))
        return items

    async def list_missions(self, status: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_sync, status, limit)

    def _update_status_sync(self, mission_id: str, status: Literal["active", "completed", "dismissed"]) -> Optional[dict[str, Any]]:
        completed_at = int(time.time()) if status == "completed" else None
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE missions SET status = ?, completed_at = ? WHERE id = ?",
                (status, completed_at, mission_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM missions WHERE id = ?", (mission_id,)).fetchone()
        return self._row_to_dict(row)

    async def update_status(self, mission_id: str, status: Literal["active", "completed", "dismissed"]) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(self._update_status_sync, mission_id, status)

    def _delete_sync(self, mission_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM missions WHERE id = ?", (mission_id,))
            conn.commit()
            return cur.rowcount > 0

    async def delete_mission(self, mission_id: str) -> bool:
        return await asyncio.to_thread(self._delete_sync, mission_id)

    def _purge_all_sync(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM missions")
            conn.commit()
            return int(cur.rowcount or 0)

    async def purge_all(self) -> int:
        return await asyncio.to_thread(self._purge_all_sync)
