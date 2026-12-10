import os
import time
import uuid
import asyncio
import logging
from pathlib import Path
from typing import Any, Optional, cast
import chromadb

logger = logging.getLogger(__name__)


class EpisodicMemoryStore:
    def __init__(self, persist_dir: Optional[str] = None):
        default_dir = Path(__file__).resolve().parent.parent / "nova_memory_db"
        path = persist_dir or os.environ.get("CHROMA_DIR") or str(default_dir)
        os.makedirs(path, exist_ok=True)
        self.client = chromadb.PersistentClient(path=path)
        self.collection = self.client.get_or_create_collection(
            name="nova_episodic_logs",
            metadata={"hnsw:space": "cosine"},
        )

    def _add_sync(self, transcript: str, bullets: list[str], platform: str) -> str:
        ep_id = f"nova_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        summary = " | ".join(bullets)
        doc = f"Transcript: {transcript}\nSummary: {summary}"
        self.collection.add(
            ids=[ep_id],
            documents=[doc],
            metadatas=[{"timestamp": int(time.time()), "platform": platform, "summary": summary[:400]}],
        )
        return ep_id

    async def save_episode(self, transcript: str, bullets: list[str], platform: str) -> str:
        if not transcript.strip():
            return ""
        try:
            return await asyncio.to_thread(self._add_sync, transcript, bullets, platform)
        except Exception:
            logger.exception("Could not persist episodic memory")
            return ""

    def _query_sync(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        total = self.collection.count()
        if total == 0:
            return []
        res = self.collection.query(query_texts=[query], n_results=min(limit, total))
        document_groups = res.get("documents")
        metadata_groups = res.get("metadatas")
        distance_groups = res.get("distances")
        if document_groups is None or metadata_groups is None or distance_groups is None:
            return []
        documents = cast(list[list[str]], document_groups)
        metadata_rows = cast(list[list[dict[str, Any] | None]], metadata_groups)
        distances = cast(list[list[float | None]], distance_groups)
        if not documents or not metadata_rows or not distances:
            return []
        hits = []
        for doc, meta, dist in zip(
            documents[0],
            metadata_rows[0],
            distances[0],
        ):
            if meta is not None and dist is not None and dist < 0.65:
                hits.append({"content": doc, "metadata": meta, "distance": round(float(dist), 3)})
        return hits

    async def search(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        if not query.strip():
            return []
        try:
            return await asyncio.to_thread(self._query_sync, query, limit)
        except Exception:
            logger.exception("Could not search episodic memory")
            return []

    def _recent_sync(self, limit: int = 5) -> list[dict[str, Any]]:
        data = self.collection.get(limit=limit, include=["documents", "metadatas"])
        ids = data.get("ids")
        documents = data.get("documents")
        metadatas = data.get("metadatas")
        if not isinstance(ids, list) or not isinstance(documents, list) or not isinstance(metadatas, list):
            return []
        items = [
            {"id": i, "content": d, "metadata": m}
            for i, d, m in zip(ids, documents, metadatas)
            if isinstance(i, str) and isinstance(d, str) and isinstance(m, dict)
        ]
        items.sort(key=lambda x: x["metadata"].get("timestamp", 0), reverse=True)
        return items

    async def recent(self, limit: int = 5) -> list[dict[str, Any]]:
        try:
            return await asyncio.to_thread(self._recent_sync, limit)
        except Exception:
            logger.exception("Could not read recent episodic memory")
            return []

    async def purge(self) -> None:
        try:
            data = await asyncio.to_thread(self.collection.get)
            ids = data.get("ids", []) if isinstance(data, dict) else []
            if isinstance(ids, list) and ids:
                await asyncio.to_thread(self.collection.delete, ids=ids)
        except Exception:
            logger.exception("Could not purge episodic memory")