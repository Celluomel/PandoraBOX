"""FAISS index writes must survive a normal Lumina shutdown."""
from pathlib import Path
from threading import Event, Lock, RLock, Thread
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

import cognition.ai_system as ai_system_module
from cognition.ai_system import BackgroundWorker, EnhancedAISystem, EnhancedMemorySystem
from cognition.cognitive_organism import CognitiveOrganism


def test_save_index_atomically_replaces_the_persisted_file(tmp_path, monkeypatch):
    target = tmp_path / "faiss_index.bin"
    target.write_bytes(b"old-index")

    class FakeFaiss:
        @staticmethod
        def write_index(index, path):
            assert index == "updated-index"
            Path(path).write_bytes(b"updated-index")

    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory._lock = RLock()
    memory.faiss_index = "updated-index"
    memory.config = SimpleNamespace(
        faiss=SimpleNamespace(index_path=str(target)),
        embedding_model_name="all-MiniLM-L6-v2",
    )
    memory.embedding_dim = 384
    monkeypatch.setattr(ai_system_module, "faiss", FakeFaiss)

    assert memory._save_index() is True
    assert target.read_bytes() == b"updated-index"
    manifest = target.with_suffix(target.suffix + ".meta.json")
    assert manifest.exists()
    assert memory._index_manifest_matches(target)
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(
        [target.name, manifest.name]
    )


def test_faiss_manifest_rejects_model_change_and_index_tampering(tmp_path, monkeypatch):
    target = tmp_path / "faiss_index.bin"

    class FakeFaiss:
        @staticmethod
        def write_index(index, path):
            Path(path).write_bytes(index)

    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory._lock = RLock()
    memory.faiss_index = b"index-for-minilm"
    memory.embedding_dim = 384
    memory.config = SimpleNamespace(
        faiss=SimpleNamespace(index_path=str(target)),
        embedding_model_name="all-MiniLM-L6-v2",
    )
    monkeypatch.setattr(ai_system_module, "faiss", FakeFaiss)

    assert memory._save_index() is True
    assert memory._index_manifest_matches(target)

    memory.config.embedding_model_name = "some-other-384d-model"
    assert memory._index_manifest_matches(target) is False

    memory.config.embedding_model_name = "all-MiniLM-L6-v2"
    target.write_bytes(b"tampered-index")
    assert memory._index_manifest_matches(target) is False


def test_legacy_faiss_index_without_manifest_is_not_trusted(tmp_path):
    target = tmp_path / "legacy.bin"
    target.write_bytes(b"old-index-without-model-provenance")
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory.embedding_dim = 384
    memory.config = SimpleNamespace(
        embedding_model_name="all-MiniLM-L6-v2",
    )

    assert memory._index_manifest_matches(target) is False


def test_rebuilding_faiss_index_batch_encodes_memories_and_preserves_ids(monkeypatch):
    rows = [(11, "User message: remember this"), (12, "A stored observation")]

    class Cursor:
        def execute(self, query):
            assert "SELECT faiss_id, text FROM memories" in query

        def fetchall(self):
            return rows

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def cursor(self):
            return Cursor()

    class Index:
        def __init__(self):
            self.added_vectors = None
            self.added_ids = None

        def add_with_ids(self, vectors, ids):
            self.added_vectors = vectors.copy()
            self.added_ids = ids.copy()

    index = Index()

    class FakeFaiss:
        @staticmethod
        def IndexIDMap(_flat_index):
            return index

        @staticmethod
        def IndexFlatL2(dim):
            assert dim == 3
            return "flat-index"

    class Embedder:
        def __init__(self):
            self.calls = []

        def encode(self, texts, **kwargs):
            self.calls.append((texts, kwargs))
            return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]

    embedder = Embedder()
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory.embedding_dim = 3
    memory.embedding_model = embedder
    memory.faiss_index = None
    memory.persistence = SimpleNamespace(get_connection=Connection)
    memory._save_index = Mock(return_value=True)
    monkeypatch.setattr(ai_system_module, "faiss", FakeFaiss)

    built = memory._build_index_from_db()

    assert built is index
    assert len(embedder.calls) == 1
    encoded_texts, kwargs = embedder.calls[0]
    assert encoded_texts == [
        ai_system_module.memory_embedding_text(rows[0][1], "user_message"),
        ai_system_module.memory_embedding_text(rows[1][1], ""),
    ]
    assert kwargs == {"show_progress_bar": False, "batch_size": 128}
    assert index.added_ids.tolist() == [11, 12]
    assert index.added_vectors.tolist() == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    memory._save_index.assert_called_once_with(index)


def test_startup_synchronizes_only_db_tail_without_full_rebuild(monkeypatch):
    rows = [(11, "Stored before snapshot"), (12, "User message: new memory")]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, query):
            assert "SELECT faiss_id, text FROM memories" in query
            return self

        def fetchall(self):
            return rows

    class Index:
        def __init__(self):
            self.id_map = np.asarray([11], dtype=np.int64)
            self.added_vectors = None
            self.added_ids = None

        @property
        def ntotal(self):
            return len(self.id_map)

        def add_with_ids(self, vectors, ids):
            self.added_vectors = vectors.copy()
            self.added_ids = ids.copy()
            self.id_map = np.concatenate([self.id_map, ids])

    class FakeFaiss:
        @staticmethod
        def vector_to_array(id_map):
            return id_map

    class Embedder:
        def __init__(self):
            self.calls = []

        def encode(self, texts, **kwargs):
            self.calls.append((texts, kwargs))
            return [[0.0, 1.0, 0.0]]

    index = Index()
    embedder = Embedder()
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory.embedding_dim = 3
    memory.embedding_model = embedder
    memory.persistence = SimpleNamespace(get_connection=Connection)
    memory._save_index = Mock(return_value=True)
    monkeypatch.setattr(ai_system_module, "faiss", FakeFaiss)

    assert memory._synchronize_index_with_memory_db(index) is True
    assert len(embedder.calls) == 1
    assert embedder.calls[0][0] == [
        ai_system_module.memory_embedding_text(rows[1][1], "user_message"),
    ]
    assert embedder.calls[0][1] == {"show_progress_bar": False, "batch_size": 128}
    assert index.added_ids.tolist() == [12]
    assert index.ntotal == 2
    memory._save_index.assert_called_once_with(index)


def test_startup_reconciles_stale_and_missing_db_ids_without_full_rebuild(monkeypatch):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, _query):
            return self

        def fetchall(self):
            return [(11, "Still persisted"), (14, "New memory"), (15, "Another new memory")]

    class Index:
        def __init__(self):
            self.id_map = np.asarray([11, 12, 13], dtype=np.int64)
            self.removed_ids = None
            self.added_ids = None

        @property
        def ntotal(self):
            return len(self.id_map)

        def remove_ids(self, selector):
            self.removed_ids = selector.copy()
            keep = ~np.isin(self.id_map, selector)
            removed_count = int((~keep).sum())
            self.id_map = self.id_map[keep]
            return removed_count

        def add_with_ids(self, vectors, ids):
            assert vectors.shape == (2, 3)
            self.added_ids = ids.copy()
            self.id_map = np.concatenate([self.id_map, ids])

    class FakeFaiss:
        @staticmethod
        def vector_to_array(id_map):
            return id_map

        @staticmethod
        def IDSelectorArray(_size, ids):
            return ids

        @staticmethod
        def swig_ptr(ids):
            return ids

    class Embedder:
        def __init__(self):
            self.calls = []

        def encode(self, texts, **kwargs):
            self.calls.append((texts, kwargs))
            return [[0.0, 1.0, 0.0], [0.0, 0.5, 1.0]]

    index = Index()
    embedder = Embedder()
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory.embedding_dim = 3
    memory.persistence = SimpleNamespace(get_connection=Connection)
    memory.embedding_model = embedder
    memory._save_index = Mock(return_value=True)
    monkeypatch.setattr(ai_system_module, "faiss", FakeFaiss)

    assert memory._synchronize_index_with_memory_db(index) is True
    assert index.removed_ids.tolist() == [12, 13]
    assert index.added_ids.tolist() == [14, 15]
    assert index.id_map.tolist() == [11, 14, 15]
    assert index.ntotal == 3
    assert len(embedder.calls) == 1
    assert embedder.calls[0][1] == {"show_progress_bar": False, "batch_size": 128}
    memory._save_index.assert_called_once_with(index)


def test_startup_does_not_claim_sync_when_differential_snapshot_save_fails(monkeypatch):
    rows = [(11, "Existing memory"), (12, "New memory")]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, _query):
            return self

        def fetchall(self):
            return rows

    class Index:
        def __init__(self):
            self.id_map = np.asarray([11], dtype=np.int64)

        @property
        def ntotal(self):
            return len(self.id_map)

        def add_with_ids(self, _vectors, ids):
            self.id_map = np.concatenate([self.id_map, ids])

    class FakeFaiss:
        @staticmethod
        def vector_to_array(id_map):
            return id_map

    class Embedder:
        def encode(self, texts, **kwargs):
            assert len(texts) == 1
            assert kwargs == {"show_progress_bar": False, "batch_size": 128}
            return [[0.0, 1.0, 0.0]]

    index = Index()
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory.embedding_dim = 3
    memory.persistence = SimpleNamespace(get_connection=Connection)
    memory.embedding_model = Embedder()
    memory._save_index = Mock(return_value=False)
    monkeypatch.setattr(ai_system_module, "faiss", FakeFaiss)

    assert memory._synchronize_index_with_memory_db(index) is False
    assert index.id_map.tolist() == [11, 12]
    memory._save_index.assert_called_once_with(index)


def test_failed_index_write_preserves_previous_persisted_file(tmp_path, monkeypatch):
    target = tmp_path / "faiss_index.bin"
    target.write_bytes(b"known-good-index")

    class BrokenFaiss:
        @staticmethod
        def write_index(index, path):
            Path(path).write_bytes(b"partial")
            raise OSError("simulated disk error")

    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory._lock = RLock()
    memory.faiss_index = "updated-index"
    memory.config = SimpleNamespace(
        faiss=SimpleNamespace(index_path=str(target)),
        embedding_model_name="all-MiniLM-L6-v2",
    )
    memory.embedding_dim = 384
    monkeypatch.setattr(ai_system_module, "faiss", BrokenFaiss)

    assert memory._save_index() is False
    assert target.read_bytes() == b"known-good-index"
    assert list(tmp_path.iterdir()) == [target]


def test_organism_shutdown_flushes_index_after_stopping_internal_loop():
    organism = CognitiveOrganism.__new__(CognitiveOrganism)
    organism.thought_stream = SimpleNamespace(flush=Mock())
    events = []
    organism._loop = SimpleNamespace(shutdown=lambda: events.append("loop"))
    organism.ai_system = SimpleNamespace(
        background_worker=SimpleNamespace(
            shutdown=lambda timeout=10.0: events.append(("background_worker", timeout)) or True
        ),
        flush_memory_index=lambda: events.append("flush_index") or True,
    )

    organism.shutdown()

    assert events == ["loop", ("background_worker", 60.0), "flush_index"]


def test_organism_skips_index_flush_if_background_worker_did_not_stop():
    organism = CognitiveOrganism.__new__(CognitiveOrganism)
    organism.thought_stream = SimpleNamespace(flush=Mock())
    organism._loop = SimpleNamespace(shutdown=Mock())
    flush = Mock(return_value=True)
    organism.ai_system = SimpleNamespace(
        background_worker=SimpleNamespace(shutdown=Mock(return_value=False)),
        flush_memory_index=flush,
    )

    organism.shutdown()

    organism.ai_system.background_worker.shutdown.assert_called_once_with(timeout=60.0)
    flush.assert_not_called()


def test_background_worker_drains_accepted_tasks_and_rejects_work_after_stop():
    completed = []
    worker = BackgroundWorker.__new__(BackgroundWorker)
    worker.ai_system = SimpleNamespace()
    worker._queue = Queue()
    worker._state_lock = Lock()
    worker._stopping = False
    worker._thread = Thread(target=worker._run, daemon=True)
    worker._execute = completed.append
    worker._thread.start()

    assert worker.submit("accepted-before-stop") is True
    assert worker.shutdown(timeout=1.0) is True

    assert completed == ["accepted-before-stop"]
    assert worker.submit("rejected-after-stop") is False


def test_enhanced_ai_system_delegates_index_flush():
    system = EnhancedAISystem.__new__(EnhancedAISystem)
    system.memory_system = SimpleNamespace(_save_index=Mock(return_value=True))

    assert system.flush_memory_index() is True
    system.memory_system._save_index.assert_called_once_with()


def test_transient_embedding_contention_does_not_invalidate_loaded_index():
    class BusyEmbedder:
        def encode_strict_with_metadata(self, _texts, **_kwargs):
            raise RuntimeError("quality embedding request already in progress")

    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory.embedding_dim = 3
    memory.embedding_model = BusyEmbedder()
    memory.faiss_index = object()

    try:
        memory._embed("a query")
    except RuntimeError as exc:
        assert "request already in progress" in str(exc)
    else:
        raise AssertionError("transient contention must be surfaced to the caller")

    assert memory.embedding_model is not None
    assert memory.faiss_index is not None


def test_retrieval_uses_one_call_lexical_fallback_and_keeps_faiss_for_retry():
    index = SimpleNamespace(ntotal=1)
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory.embedding_dim = 3
    memory.embedding_model = object()
    memory.faiss_index = index
    memory.config = SimpleNamespace(max_memory_retrieval=4)
    memory._embed = Mock(side_effect=RuntimeError("request already in progress"))
    memory._retrieve_lexically = Mock(return_value=[{"text": "recent exchange"}])

    memories, receipt = memory.retrieve_memories_with_receipt("follow-up")

    assert memories == [{"text": "recent exchange"}]
    assert receipt["backend"] == "lexical"
    assert receipt["fallback_reason"] == "vector_error:RuntimeError"
    assert memory.faiss_index is index
    assert memory.embedding_model is not None
    memory._retrieve_lexically.assert_called_once()


def test_pending_index_reconciliation_uses_fast_lexical_recall_without_syncing_inline():
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory._lock = RLock()
    memory._index_reconcile_required = True
    memory.faiss_index = object()
    memory.embedding_model = object()
    memory.config = SimpleNamespace(max_memory_retrieval=4)
    memory._schedule_index_reconciliation = Mock(return_value=True)
    memory._synchronize_index_with_memory_db = Mock(
        side_effect=AssertionError("reconciliation must stay off the chat path")
    )
    memory._retrieve_lexically = Mock(return_value=[{"text": "recent exchange"}])

    memories, receipt = memory.retrieve_memories_with_receipt("follow-up")

    assert memories == [{"text": "recent exchange"}]
    assert receipt["backend"] == "lexical"
    assert receipt["fallback_reason"] == "pending_index_reconciliation"
    assert receipt["index_reconciliation"] == "background_scheduled"
    memory._schedule_index_reconciliation.assert_called_once_with()
    memory._synchronize_index_with_memory_db.assert_not_called()
    memory._retrieve_lexically.assert_called_once_with(
        "follow-up", 4, current_valence=None, owner_user_id=None,
    )


def test_background_reconciliation_is_single_flight_and_clears_pending_state(monkeypatch):
    from utils import shared_embedder

    monkeypatch.setattr(shared_embedder, "interactive_priority_active", lambda: False)
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory._lock = RLock()
    memory._index_reconcile_required = True
    memory.faiss_index = object()
    sync_started = Event()
    allow_sync_to_finish = Event()

    def synchronize(_index):
        sync_started.set()
        assert allow_sync_to_finish.wait(timeout=2.0)
        return True

    memory._synchronize_index_with_memory_db = Mock(side_effect=synchronize)

    assert memory._schedule_index_reconciliation() is True
    assert sync_started.wait(timeout=2.0)
    assert memory._schedule_index_reconciliation() is False
    allow_sync_to_finish.set()

    deadline = ai_system_module.time.monotonic() + 2.0
    while memory._index_reconcile_worker_active and ai_system_module.time.monotonic() < deadline:
        ai_system_module.time.sleep(0.01)

    assert memory._index_reconcile_worker_active is False
    assert memory._index_reconcile_required is False
    memory._synchronize_index_with_memory_db.assert_called_once_with(memory.faiss_index)


def test_memory_persisted_during_embedding_contention_marks_index_for_reconcile():
    index = SimpleNamespace(add_with_ids=Mock())
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory._lock = RLock()
    memory._counter = 0
    memory._index_reconcile_required = False
    memory._schedule_index_reconciliation = Mock()
    memory.faiss_index = index
    memory.persistence = SimpleNamespace(add_memory=Mock(return_value=41))
    memory.config = SimpleNamespace(faiss=SimpleNamespace(save_interval=100))
    memory._embed = Mock(side_effect=RuntimeError("request already in progress"))

    assert memory.add_memory("retain this exchange", owner_user_id="fred") is True

    memory.persistence.add_memory.assert_called_once()
    memory._embed.assert_called_once()
    index.add_with_ids.assert_not_called()
    assert memory.faiss_index is index
    assert memory._index_reconcile_required is True
    memory._schedule_index_reconciliation.assert_called_once_with()


def test_memory_embedding_does_not_hold_index_lock():
    memory = EnhancedMemorySystem.__new__(EnhancedMemorySystem)
    memory._lock = RLock()
    memory._counter = 0
    memory._index_reconcile_required = False
    memory._index_snapshot_dirty = False
    memory.faiss_index = SimpleNamespace(add_with_ids=Mock())
    memory.persistence = SimpleNamespace(add_memory=Mock(return_value=41))
    memory.config = SimpleNamespace(faiss=SimpleNamespace(save_interval=100))
    embedding_lock_was_available = Event()

    def embed_while_another_thread_checks_the_lock(_text):
        def acquire_memory_lock():
            with memory._lock:
                embedding_lock_was_available.set()

        observer = Thread(target=acquire_memory_lock)
        observer.start()
        observer.join(timeout=1.0)
        assert not observer.is_alive(), "embedding ran while the memory lock was held"
        return np.ones((1, 3), dtype=np.float32)

    memory._embed = Mock(side_effect=embed_while_another_thread_checks_the_lock)

    assert memory.add_memory("retain this exchange", owner_user_id="fred") is True

    assert embedding_lock_was_available.is_set()
    memory.persistence.add_memory.assert_called_once()
    memory.faiss_index.add_with_ids.assert_called_once()


def test_shutdown_reconciles_pending_sqlite_rows_before_saving_index():
    index = object()
    memory = SimpleNamespace(
        faiss_index=index,
        _index_reconcile_required=True,
        _index_snapshot_dirty=True,
        _synchronize_index_with_memory_db=Mock(return_value=True),
        _save_index=Mock(return_value=True),
    )
    system = EnhancedAISystem.__new__(EnhancedAISystem)
    system.memory_system = memory

    assert system.flush_memory_index() is True

    memory._synchronize_index_with_memory_db.assert_called_once_with(index)
    memory._save_index.assert_called_once_with()
    assert memory._index_reconcile_required is False
    assert memory._index_snapshot_dirty is False
