"""Persistence tests for creative divergence on the response path."""
from __future__ import annotations

import json
import threading
import time
from unittest.mock import patch

from cognition.creative_divergence import (
    CreativeDivergenceEngine,
)


def test_seed_angles_does_not_wait_for_slow_persistence(tmp_path):
    engine = CreativeDivergenceEngine(str(tmp_path / "creative.json"))
    worker_started = threading.Event()
    release_worker = threading.Event()

    def blocked_persist(snapshot, path):
        worker_started.set()
        assert release_worker.wait(2.0)
        return True

    started = time.perf_counter()
    with patch.object(engine, "_persist_delta", side_effect=blocked_persist):
        angles = engine.seed_angles("a concrete household object", curiosity_level=0.8)
        elapsed = time.perf_counter() - started
        assert worker_started.wait(1.0)
        assert angles
        assert elapsed < 0.25
        release_worker.set()
        engine._save_future.result(timeout=2.0)


def test_seed_angles_persists_snapshot_and_reloads_existing_contract(tmp_path):
    path = tmp_path / "creative.json"
    engine = CreativeDivergenceEngine(str(path))

    angles = engine.seed_angles("a concrete household object", curiosity_level=0.8)
    assert angles
    assert engine._save_future.result(timeout=2.0)

    delta_path = path.with_suffix(".jsonl")
    deltas = [json.loads(line) for line in delta_path.read_text(encoding="utf-8").splitlines()]
    assert deltas[-1]["total_angles_seeded"] == len(angles)
    assert len(deltas[-1]["exploration"]["lens_counts"]) <= 3
    reloaded = CreativeDivergenceEngine(str(path))
    assert reloaded._state.total_angles_seeded == len(angles)
    assert len(reloaded._state.explorations) == 1


def test_topic_admission_cap_preserves_existing_explorations(tmp_path):
    path = tmp_path / "creative.json"
    engine = CreativeDivergenceEngine(str(path))

    with patch("cognition.creative_divergence.MAX_TOPIC_EXPLORATIONS", 1):
        engine.seed_angles("first topic", curiosity_level=0.8)
        engine._save_future.result(timeout=2.0)
        first_key, first_value = next(iter(engine._state.explorations.items()))

        engine.seed_angles("second distinct topic", curiosity_level=0.8)
        engine._save_future.result(timeout=2.0)

    assert len(engine._state.explorations) == 1
    assert engine._state.explorations[first_key] == first_value
    delta_path = path.with_suffix(".jsonl")
    deltas = [json.loads(line) for line in delta_path.read_text(encoding="utf-8").splitlines()]
    assert len(deltas) == 2
    assert deltas[0]["topic_hash"] == first_key
    assert deltas[0]["exploration"] == first_value
    assert deltas[1]["exploration"] is None
    reloaded = CreativeDivergenceEngine(str(path))
    assert reloaded._state.explorations == {first_key: first_value}


def test_delta_journal_preserves_and_extends_legacy_json_base(tmp_path):
    path = tmp_path / "creative.json"
    topic_hash = CreativeDivergenceEngine._hash("existing topic")
    legacy = {
        "explorations": {
            topic_hash: {
                "topic_hash": topic_hash,
                "lens_counts": {"analogy": 2},
                "last_explored": 123.0,
            },
        },
        "total_angles_seeded": 12,
        "serendipity_pool": ["preserve this legacy value"],
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")
    original_bytes = path.read_bytes()

    engine = CreativeDivergenceEngine(str(path))
    engine.record_expression("existing topic", "inversion")
    assert engine._save_future.result(timeout=2.0)

    assert path.read_bytes() == original_bytes
    reloaded = CreativeDivergenceEngine(str(path))
    assert reloaded._state.explorations[topic_hash]["lens_counts"] == {
        "analogy": 2,
        "inversion": 1,
    }
    assert reloaded._state.total_angles_seeded == 12
    assert reloaded._state.serendipity_pool == ["preserve this legacy value"]
