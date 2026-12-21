import asyncio
import json
import math
import os
import re
import sqlite3
import time
import uuid
from collections import Counter
from typing import Any, Optional


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _vectorize(text: str) -> Counter[str]:
    """Fast hybrid word + character-trigram sparse vector for Roman Urdu & English semantic matching."""
    lowered = (text or "").lower()
    words = _TOKEN_RE.findall(lowered)
    vec: Counter[str] = Counter()
    for w in words:
        vec[f"w:{w}"] += 2.0
        if len(w) >= 4:
            for i in range(len(w) - 2):
                vec[f"g:{w[i:i+3]}"] += 0.5
    return vec


def _cosine_similarity(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class EpisodicMemoryStore:
    """
    Hybrid Neural Episodic Vault (v5.0):
    - Primary zero-crash persistent SQLite vault with hybrid word+trigram cosine similarity & Knowledge Constellation graph.
    - Optional secondary ChromaDB sync when ChromaDB imports cleanly without OpenTelemetry conflicts.
    """

    def __init__(self, persist_dir: Optional[str] = None):
        path = persist_dir or os.environ.get("CHROMA_DIR", "./nova_memory_db")
        os.makedirs(path, exist_ok=True)
        self.persist_dir = path
        self.db_path = os.path.join(path, "nova_neural_vault.db")
        self._init_db()

        self._chroma_collection = None
        self._engine_name = "sqlite-hybrid-vector"
        try:
            import chromadb  # type: ignore

            chroma_client = chromadb.PersistentClient(path=path)
            self._chroma_collection = chroma_client.get_or_create_collection(
                name="nova_episodic_logs",
                metadata={"hnsw:space": "cosine"},
            )
            self._engine_name = "hybrid-chroma+sqlite"
        except Exception:
            self._chroma_collection = None

    @property
    def engine_name(self) -> str:
        return self._engine_name

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    id TEXT PRIMARY KEY,
                    timestamp INTEGER NOT NULL,
                    platform TEXT NOT NULL,
                    source_type TEXT NOT NULL DEFAULT 'audio',
                    transcript TEXT NOT NULL,
                    english_translation TEXT NOT NULL DEFAULT '',
                    bullets_json TEXT NOT NULL DEFAULT '[]',
                    summary TEXT NOT NULL DEFAULT '',
                    emotion_state TEXT NOT NULL DEFAULT 'neutral',
                    urgency_score INTEGER NOT NULL DEFAULT 20,
                    sound_events_json TEXT NOT NULL DEFAULT '[]',
                    entities_json TEXT NOT NULL DEFAULT '[]',
                    device_command TEXT NOT NULL DEFAULT 'none',
                    model_used TEXT NOT NULL DEFAULT '',
                    latency_ms INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_ts ON episodes(timestamp DESC)")
            conn.commit()

    def _row_to_item(self, row: sqlite3.Row) -> dict[str, Any]:
        bullets = json.loads(row["bullets_json"] or "[]")
        sound_events = json.loads(row["sound_events_json"] or "[]")
        entities = json.loads(row["entities_json"] or "[]")
        summary = row["summary"] or " | ".join(bullets)
        content = f"Transcript: {row['transcript']}\nSummary: {summary}"
        return {
            "id": row["id"],
            "content": content,
            "transcript": row["transcript"],
            "english_translation": row["english_translation"],
            "bullets": bullets,
            "summary": summary,
            "emotion_state": row["emotion_state"],
            "urgency_score": row["urgency_score"],
            "sound_events": sound_events,
            "entities": entities,
            "device_command": row["device_command"],
            "model_used": row["model_used"],
            "latency_ms": row["latency_ms"],
            "pinned": bool(row["pinned"]),
            "source_type": row["source_type"],
            "metadata": {
                "timestamp": row["timestamp"],
                "platform": row["platform"],
                "summary": summary[:400],
                "emotion_state": row["emotion_state"],
                "urgency_score": row["urgency_score"],
                "source_type": row["source_type"],
                "pinned": bool(row["pinned"]),
            },
        }

    def _add_sync(
        self,
        transcript: str,
        bullets: list[str],
        platform: str,
        english_translation: str = "",
        emotion_state: str = "neutral",
        urgency_score: int = 20,
        sound_events: Optional[list[str]] = None,
        entities: Optional[list[dict[str, Any]]] = None,
        device_command: str = "none",
        model_used: str = "",
        latency_ms: int = 0,
        source_type: str = "audio",
    ) -> str:
        ep_id = f"nova_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        ts = int(time.time())
        summary = " | ".join(bullets) if bullets else transcript[:220]
        sound_events = sound_events or []
        entities = entities or []

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO episodes (
                    id, timestamp, platform, source_type, transcript, english_translation,
                    bullets_json, summary, emotion_state, urgency_score,
                    sound_events_json, entities_json, device_command, model_used, latency_ms, pinned
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    ep_id,
                    ts,
                    platform,
                    source_type,
                    transcript,
                    english_translation,
                    json.dumps(bullets, ensure_ascii=False),
                    summary[:500],
                    emotion_state,
                    int(urgency_score),
                    json.dumps(sound_events, ensure_ascii=False),
                    json.dumps(entities, ensure_ascii=False),
                    device_command,
                    model_used,
                    int(latency_ms),
                ),
            )
            conn.commit()

        if self._chroma_collection is not None:
            try:
                doc = f"Transcript: {transcript}\nEnglish: {english_translation}\nSummary: {summary}"
                self._chroma_collection.add(
                    ids=[ep_id],
                    documents=[doc],
                    metadatas=[
                        {
                            "timestamp": ts,
                            "platform": platform,
                            "summary": summary[:400],
                            "emotion_state": emotion_state,
                            "urgency_score": int(urgency_score),
                            "source_type": source_type,
                        }
                    ],
                )
            except Exception:
                pass

        return ep_id

    async def save_episode(
        self,
        transcript: str,
        bullets: list[str],
        platform: str,
        english_translation: str = "",
        emotion_state: str = "neutral",
        urgency_score: int = 20,
        sound_events: Optional[list[str]] = None,
        entities: Optional[list[dict[str, Any]]] = None,
        device_command: str = "none",
        model_used: str = "",
        latency_ms: int = 0,
        source_type: str = "audio",
    ) -> str:
        if not transcript.strip():
            return ""
        return await asyncio.to_thread(
            self._add_sync,
            transcript,
            bullets,
            platform,
            english_translation,
            emotion_state,
            urgency_score,
            sound_events,
            entities,
            device_command,
            model_used,
            latency_ms,
            source_type,
        )

    def _query_sync(self, query: str, limit: int = 5, exclude_id: Optional[str] = None) -> list[dict[str, Any]]:
        q_vec = _vectorize(query)
        q_lower = query.lower().strip()
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM episodes ORDER BY timestamp DESC LIMIT 500").fetchall()

        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            if exclude_id and row["id"] == exclude_id:
                continue
            item = self._row_to_item(row)
            corpus = " ".join(
                [
                    item["transcript"],
                    item["english_translation"],
                    item["summary"],
                    " ".join(item["sound_events"]),
                    " ".join(e.get("value", "") for e in item["entities"] if isinstance(e, dict)),
                ]
            )
            sim = _cosine_similarity(q_vec, _vectorize(corpus))
            if q_lower and q_lower in corpus.lower():
                sim = min(1.0, sim + 0.35)
            if sim >= 0.14:
                item["similarity"] = round(sim, 3)
                item["distance"] = round(1.0 - sim, 3)
                scored.append((sim, item))

        scored.sort(key=lambda pair: (pair[0], pair[1]["metadata"]["timestamp"]), reverse=True)
        return [item for _, item in scored[:limit]]

    async def search(self, query: str, limit: int = 5, exclude_id: Optional[str] = None) -> list[dict[str, Any]]:
        if not query.strip():
            return []
        return await asyncio.to_thread(self._query_sync, query, limit, exclude_id)

    def _recent_sync(self, limit: int = 20, pinned_only: bool = False) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if pinned_only:
                rows = conn.execute(
                    "SELECT * FROM episodes WHERE pinned = 1 ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM episodes ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_item(r) for r in rows]

    async def recent(self, limit: int = 20, pinned_only: bool = False) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._recent_sync, limit, pinned_only)

    def _toggle_pin_sync(self, episode_id: str) -> Optional[bool]:
        with self._connect() as conn:
            row = conn.execute("SELECT pinned FROM episodes WHERE id = ?", (episode_id,)).fetchone()
            if not row:
                return None
            new_val = 0 if row["pinned"] else 1
            conn.execute("UPDATE episodes SET pinned = ? WHERE id = ?", (new_val, episode_id))
            conn.commit()
            return bool(new_val)

    async def toggle_pin(self, episode_id: str) -> Optional[bool]:
        return await asyncio.to_thread(self._toggle_pin_sync, episode_id)

    def _delete_sync(self, episode_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM episodes WHERE id = ?", (episode_id,))
            conn.commit()
            deleted = cur.rowcount > 0
        if deleted and self._chroma_collection is not None:
            try:
                self._chroma_collection.delete(ids=[episode_id])
            except Exception:
                pass
        return deleted

    async def delete_episode(self, episode_id: str) -> bool:
        return await asyncio.to_thread(self._delete_sync, episode_id)

    def _purge_all_sync(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM episodes")
            conn.commit()
            deleted = int(cur.rowcount or 0)
        if self._chroma_collection is not None:
            try:
                existing = self._chroma_collection.get()
                ids = existing.get("ids") or []
                if ids:
                    self._chroma_collection.delete(ids=ids)
            except Exception:
                pass
        return deleted

    async def purge_all(self) -> int:
        return await asyncio.to_thread(self._purge_all_sync)

    def _stats_sync(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            pinned = conn.execute("SELECT COUNT(*) FROM episodes WHERE pinned = 1").fetchone()[0]
            urgent = conn.execute("SELECT COUNT(*) FROM episodes WHERE urgency_score >= 70").fetchone()[0]
            avg_lat = conn.execute("SELECT AVG(latency_ms) FROM episodes WHERE latency_ms > 0").fetchone()[0]
            vision_cnt = conn.execute("SELECT COUNT(*) FROM episodes WHERE source_type = 'vision'").fetchone()[0]
            audio_cnt = conn.execute("SELECT COUNT(*) FROM episodes WHERE source_type = 'audio'").fetchone()[0]
        return {
            "total_episodes": int(total),
            "pinned_episodes": int(pinned),
            "high_urgency_events": int(urgent),
            "avg_latency_ms": int(avg_lat or 0),
            "audio_episodes": int(audio_cnt),
            "vision_episodes": int(vision_cnt),
            "engine": self._engine_name,
        }

    async def get_stats(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._stats_sync)

    def _graph_sync(self, limit: int = 45) -> dict[str, Any]:
        items = self._recent_sync(limit=limit)
        vectors = []
        nodes = []
        for item in items:
            corpus = f"{item['transcript']} {item['english_translation']} {item['summary']}"
            vectors.append(_vectorize(corpus))
            label = item["transcript"][:42] + ("..." if len(item["transcript"]) > 42 else "")
            nodes.append(
                {
                    "id": item["id"],
                    "label": label or "Untitled Memory",
                    "transcript": item["transcript"],
                    "english_translation": item["english_translation"],
                    "summary": item["summary"],
                    "bullets": item["bullets"],
                    "emotion_state": item["emotion_state"],
                    "urgency_score": item["urgency_score"],
                    "source_type": item["source_type"],
                    "sound_events": item["sound_events"],
                    "entities": item["entities"],
                    "pinned": item["pinned"],
                    "timestamp": item["metadata"]["timestamp"],
                    "platform": item["metadata"]["platform"],
                }
            )

        edges = []
        n = len(nodes)
        for i in range(n):
            for j in range(i + 1, n):
                sim = _cosine_similarity(vectors[i], vectors[j])
                if sim >= 0.20:
                    edges.append(
                        {
                            "source": nodes[i]["id"],
                            "target": nodes[j]["id"],
                            "weight": round(sim, 3),
                        }
                    )
        return {"nodes": nodes, "edges": edges}

    async def build_constellation_graph(self, limit: int = 45) -> dict[str, Any]:
        return await asyncio.to_thread(self._graph_sync, limit)
