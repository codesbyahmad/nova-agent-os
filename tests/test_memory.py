"""Offline tests for the episodic memory vault, ChromaDB sync/fallback and mission store."""

import asyncio
import itertools
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from core.memory import EpisodicMemoryStore  # noqa: E402
from core.missions import MissionQueueStore  # noqa: E402
import core.memory as memory_module  # noqa: E402


def _freeze_clock(monkeypatch, start: int = 1000):
    """Deterministic strictly-increasing clock for recent() ordering assertions."""
    ticks = itertools.count(start)
    monkeypatch.setattr(memory_module, "time", types.SimpleNamespace(time=lambda: next(ticks)))


class _FakeCollection:
    def __init__(self):
        self.docs: dict[str, str] = {}
        self.deleted: list[list[str]] = []
        self.fail_add = False

    def add(self, ids, documents, metadatas):
        if self.fail_add:
            raise RuntimeError("chroma unavailable")
        assert len(ids) == len(documents) == len(metadatas)
        for ep_id, doc in zip(ids, documents):
            self.docs[ep_id] = doc

    def get(self):
        return {"ids": list(self.docs)}

    def delete(self, ids):
        self.deleted.append(list(ids))
        for ep_id in ids:
            self.docs.pop(ep_id, None)


class _FakeChromaModule(types.ModuleType):
    def __init__(self):
        super().__init__("chromadb")
        self.collection = _FakeCollection()
        self.client_paths: list[str] = []

    def PersistentClient(self, path):  # noqa: N802 (mirrors chromadb API)
        self.client_paths.append(path)
        return self

    def get_or_create_collection(self, name, metadata=None):
        self.collection_name = name
        self.collection_metadata = metadata
        return self.collection


def _save(store: EpisodicMemoryStore, **overrides):
    kwargs = dict(
        transcript="Aaj shaam 6 baje meeting hai",
        bullets=["Meeting at 6 PM"],
        platform="unit",
    )
    kwargs.update(overrides)
    return asyncio.run(store.save_episode(**kwargs))


def test_memory_crud_recent_pin_delete_and_persistence(tmp_path, monkeypatch):
    _freeze_clock(monkeypatch)
    vault = str(tmp_path / "vault")
    store = EpisodicMemoryStore(persist_dir=vault)
    assert store.engine_name in {"sqlite-hybrid-vector", "hybrid-chroma+sqlite"}

    ep1 = _save(store, transcript="Pehla episode", bullets=["First"])
    ep2 = _save(
        store,
        transcript="Doosra episode with OTP 123456",
        bullets=["Second"],
        urgency_score=85,
        latency_ms=120,
        source_type="vision",
    )
    assert ep1 and ep2 and ep1 != ep2

    recent = asyncio.run(store.recent(limit=10))
    assert [item["id"] for item in recent] == [ep2, ep1]
    assert recent[0]["urgency_score"] == 85
    assert recent[0]["source_type"] == "vision"
    assert recent[0]["metadata"]["platform"] == "unit"

    # Toggle pin twice.
    assert asyncio.run(store.toggle_pin(ep1)) is True
    assert asyncio.run(store.toggle_pin("ep_missing")) is None
    pinned = asyncio.run(store.recent(limit=10, pinned_only=True))
    assert [item["id"] for item in pinned] == [ep1]
    assert asyncio.run(store.toggle_pin(ep1)) is False
    assert asyncio.run(store.recent(limit=10, pinned_only=True)) == []

    # Empty transcript is rejected without persisting.
    assert _save(store, transcript="   ") == ""

    # Delete.
    assert asyncio.run(store.delete_episode(ep1)) is True
    assert asyncio.run(store.delete_episode(ep1)) is False
    assert [item["id"] for item in asyncio.run(store.recent(limit=10))] == [ep2]

    # Persistence across instances sharing the same vault directory.
    reopened = EpisodicMemoryStore(persist_dir=vault)
    assert [item["id"] for item in asyncio.run(reopened.recent(limit=10))] == [ep2]

    # Purge removes everything.
    assert asyncio.run(store.purge_all()) == 1
    assert asyncio.run(store.recent(limit=10)) == []
    assert asyncio.run(store.get_stats())["total_episodes"] == 0


def test_memory_search_relevance_roman_urdu_and_exclusion(tmp_path):
    store = EpisodicMemoryStore(persist_dir=str(tmp_path / "vault"))
    doctor = _save(
        store,
        transcript="Aaj shaam 6 baje doctor ke paas jana hai",
        bullets=["Doctor appointment shaam 6 baje"],
        english_translation="Doctor appointment today at 6 PM",
    )
    bank = _save(
        store,
        transcript="Bank account ka balance check karna hai",
        bullets=["Check bank balance"],
        english_translation="Need to check bank account balance",
    )
    weather = _save(
        store,
        transcript="Weather is sunny today",
        bullets=["Sunny weather"],
        english_translation="Sunny day",
    )

    doctor_hits = asyncio.run(store.search("doctor appointment shaam", limit=5))
    assert doctor_hits and doctor_hits[0]["id"] == doctor
    assert doctor_hits[0]["similarity"] >= 0.14
    assert "distance" in doctor_hits[0]

    bank_hits = asyncio.run(store.search("bank balance", limit=5))
    assert bank_hits and bank_hits[0]["id"] == bank

    assert asyncio.run(store.search("   ")) == []
    excluded = asyncio.run(store.search("doctor appointment", exclude_id=doctor))
    assert all(item["id"] != doctor for item in excluded)

    limited = asyncio.run(store.search("aaj shaam bank doctor", limit=1))
    assert len(limited) == 1
    assert weather  # silence unused warning; weather is intentionally dissimilar


def test_memory_stats_and_constellation_graph(tmp_path):
    store = EpisodicMemoryStore(persist_dir=str(tmp_path / "vault"))
    ep1 = _save(
        store,
        transcript="Team meeting at 6 PM in office",
        bullets=["Team meeting"],
        english_translation="Team meeting at 6 PM",
        urgency_score=75,
        latency_ms=100,
        source_type="audio",
    )
    ep2 = _save(
        store,
        transcript="Team meeting at 6 PM with client",
        bullets=["Client meeting"],
        english_translation="Client meeting at 6 PM",
        urgency_score=20,
        latency_ms=300,
        source_type="vision",
    )
    ep3 = _save(
        store,
        transcript="Grocery list: milk bread eggs",
        bullets=["Groceries"],
        urgency_score=10,
        latency_ms=50,
    )
    asyncio.run(store.toggle_pin(ep3))

    stats = asyncio.run(store.get_stats())
    assert stats["total_episodes"] == 3
    assert stats["pinned_episodes"] == 1
    assert stats["high_urgency_events"] == 1
    assert stats["avg_latency_ms"] == 150
    assert stats["audio_episodes"] == 2
    assert stats["vision_episodes"] == 1
    assert stats["engine"] == store.engine_name

    graph = asyncio.run(store.build_constellation_graph(limit=45))
    assert {n["id"] for n in graph["nodes"]} == {ep1, ep2, ep3}
    pairs = {frozenset((e["source"], e["target"])) for e in graph["edges"]}
    assert frozenset((ep1, ep2)) in pairs
    assert all(0.2 <= e["weight"] <= 1.0 for e in graph["edges"])
    limited = asyncio.run(store.build_constellation_graph(limit=2))
    assert len(limited["nodes"]) == 2


def test_memory_chroma_sync_is_mocked_and_failures_are_swallowed(tmp_path, monkeypatch):
    _freeze_clock(monkeypatch, start=5000)
    fake_chroma = _FakeChromaModule()
    monkeypatch.setitem(sys.modules, "chromadb", fake_chroma)
    vault = str(tmp_path / "vault")
    store = EpisodicMemoryStore(persist_dir=vault)
    assert store.engine_name == "hybrid-chroma+sqlite"
    assert fake_chroma.client_paths == [vault]
    assert fake_chroma.collection_name == "nova_episodic_logs"

    ep1 = _save(store, transcript="Chroma synced memory")
    assert ep1 in fake_chroma.collection.docs
    assert "Chroma synced memory" in fake_chroma.collection.docs[ep1]

    # A Chroma add failure must not break the primary SQLite vault.
    fake_chroma.collection.fail_add = True
    ep2 = _save(store, transcript="Still saved in sqlite")
    assert ep2 not in fake_chroma.collection.docs
    assert [i["id"] for i in asyncio.run(store.recent(limit=5))] == [ep2, ep1]
    fake_chroma.collection.fail_add = False

    assert asyncio.run(store.delete_episode(ep1)) is True
    assert [ep1] in fake_chroma.collection.deleted
    assert ep1 not in fake_chroma.collection.docs

    _save(store, transcript="Another synced memory")
    assert len(fake_chroma.collection.docs) == 1
    deleted = asyncio.run(store.purge_all())
    assert deleted == 2
    assert fake_chroma.collection.docs == {}


def test_memory_falls_back_to_sqlite_when_chromadb_import_fails(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "chromadb", None)
    store = EpisodicMemoryStore(persist_dir=str(tmp_path / "vault"))
    assert store.engine_name == "sqlite-hybrid-vector"
    assert store._chroma_collection is None
    ep_id = _save(store, transcript="Fallback still works")
    assert asyncio.run(store.recent(limit=1))[0]["id"] == ep_id
    hits = asyncio.run(store.search("Fallback works"))
    assert hits and hits[0]["id"] == ep_id
    assert asyncio.run(store.purge_all()) == 1


def test_memory_defaults_to_chroma_dir_env(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "chromadb", None)
    env_vault = tmp_path / "env_vault"
    monkeypatch.setenv("CHROMA_DIR", str(env_vault))
    store = EpisodicMemoryStore()
    assert store.persist_dir == str(env_vault)
    assert (env_vault / "nova_neural_vault.db").exists()


# ─── MissionQueueStore ────────────────────────────────────────────────────────


def test_mission_store_lifecycle_and_priority_sorting(tmp_path):
    store = MissionQueueStore(persist_dir=str(tmp_path / "vault"))

    low = asyncio.run(store.add_mission(title="Low task", priority="low"))
    critical = asyncio.run(
        store.add_mission(title="Critical task", priority="critical", due_hint="abhi", source_episode_id="ep_1")
    )
    high = asyncio.run(store.add_mission(title="High task", priority="high"))
    assert critical["status"] == "active"
    assert critical["due_hint"] == "abhi"
    assert critical["source_episode_id"] == "ep_1"

    active = asyncio.run(store.list_missions(status="active"))
    assert [m["priority"] for m in active] == ["critical", "high", "low"]
    assert asyncio.run(store.list_missions(status="completed")) == []

    completed = asyncio.run(store.update_status(high["id"], "completed"))
    assert completed["status"] == "completed"
    assert completed["completed_at"] is not None
    assert asyncio.run(store.update_status("msn_missing", "completed")) is None

    # Active missions sort before completed ones; priority orders within groups.
    everything = asyncio.run(store.list_missions(status="all"))
    assert [m["id"] for m in everything] == [critical["id"], low["id"], high["id"]]
    assert [m["id"] for m in asyncio.run(store.list_missions(status="completed"))] == [high["id"]]

    dismissed = asyncio.run(store.update_status(low["id"], "dismissed"))
    assert dismissed["status"] == "dismissed"
    assert asyncio.run(store.delete_mission(high["id"])) is True
    assert asyncio.run(store.delete_mission(high["id"])) is False

    # Persistence across instances.
    reopened = MissionQueueStore(persist_dir=str(tmp_path / "vault"))
    assert {m["id"] for m in asyncio.run(reopened.list_missions(status="all"))} == {
        critical["id"],
        low["id"],
    }

    assert asyncio.run(store.purge_all()) == 2
    assert asyncio.run(store.list_missions(status="all")) == []
