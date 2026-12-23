import json
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

from core.data.access import data_access_transaction
from cognition.goal_engine import Goal, GoalEngine
from cognition.goal_quality_filter import GoalQualityFilter
from cognition.thought_goal_linker import ThoughtGoalLinker


def _trusted_source(kind="autonomous_motivation", method="goal_engine.derive_motivations", ref="autonomous_domain:test"):
    return [{"kind": kind, "method": method, "ref": ref}]


def test_goal_engine_write_preserves_dal_quality_and_archived_records(tmp_path):
    path = tmp_path / "goals.json"
    existing_live = Goal(
        id="live-1", topic="understand cognitive cycles", origin="manual",
        priority=0.6, energy=0.6, created_cycle=3, last_active=3,
        source_concept_kind="autonomous_motivation",
        source_concept_method="goal_engine.derive_motivations",
        source_concept_ref="autonomous_domain:understand cognitive cycles",
        source_provenance_records=_trusted_source(ref="autonomous_domain:understand cognitive cycles"),
    )
    archived = {
        "id": "archived-1", "name": "old noisy goal", "topic": "old noisy goal",
        "origin": "goal_quality_filter", "priority": 0.2, "energy": 0.1,
        "created_cycle": 1, "last_active": 1, "status": "low_quality",
        "quality_score": 0.0, "low_quality_reason": "quality gate",
    }
    live_record = {
        **existing_live.__dict__, "quality_score": 0.82,
        "quality_reasons": ["embedding alignment"],
    }
    path.write_text(json.dumps({
        "cycle_counter": 3,
        "goals": {"live-1": live_record, "archived-1": archived},
    }), encoding="utf-8")

    engine = GoalEngine(None, persistence_file=str(path))
    admitted = Goal(
        id="new-1", topic="investigate cognitive pipeline persistence",
        origin="test", priority=0.7, energy=0.7, created_cycle=4, last_active=4,
        source_concept_kind="autonomous_motivation", source_concept_method="test",
        source_concept_ref="domain:test", source_provenance_records=_trusted_source(method="test", ref="domain:test"),
    )
    assert engine.add_goal(admitted)

    persisted = json.loads(path.read_text(encoding="utf-8"))["goals"]
    assert persisted["archived-1"]["status"] == "low_quality"
    assert persisted["archived-1"]["quality_score"] == 0.0
    assert persisted["live-1"]["quality_score"] == 0.82
    assert persisted["live-1"]["quality_reasons"] == ["embedding alignment"]
    assert "new-1" in persisted


def test_goal_engine_explicit_recycle_removes_only_the_selected_record(tmp_path):
    path = tmp_path / "goals.json"
    recyclable = Goal(
        id="old-1", topic="retired cognitive question", origin="test",
        priority=0.2, energy=0.1, created_cycle=1, last_active=1,
        status="dormant",
    )
    archived = {
        "id": "archived-1", "name": "archived record", "topic": "archived record",
        "origin": "goal_quality_filter", "priority": 0.2, "energy": 0.1,
        "created_cycle": 1, "last_active": 1, "status": "low_quality",
        "quality_score": 0.0,
    }
    path.write_text(json.dumps({
        "cycle_counter": 1,
        "goals": {"old-1": recyclable.__dict__, "archived-1": archived},
    }), encoding="utf-8")

    engine = GoalEngine(None, persistence_file=str(path))
    engine.MAX_TOTAL_GOALS = 1
    duplicate = Goal(
        id="duplicate-1", topic="retired cognitive question", origin="test",
        priority=0.5, energy=0.5, created_cycle=2, last_active=2,
    )
    assert not engine.add_goal(duplicate)
    assert "old-1" in json.loads(path.read_text(encoding="utf-8"))["goals"]

    candidate = Goal(
        id="new-1", topic="investigate cognitive pipeline persistence",
        origin="test", priority=0.7, energy=0.7, created_cycle=2, last_active=2,
        source_concept_kind="autonomous_motivation", source_concept_method="test",
        source_concept_ref="domain:test", source_provenance_records=_trusted_source(method="test", ref="domain:test"),
    )
    assert engine.add_goal(candidate)

    persisted = json.loads(path.read_text(encoding="utf-8"))["goals"]
    assert "old-1" not in persisted
    assert "new-1" in persisted
    assert persisted["archived-1"]["quality_score"] == 0.0


def test_archived_and_merged_history_does_not_exhaust_live_goal_capacity(tmp_path):
    path = tmp_path / "goals.json"
    history = {
        "archived-1": {
            "id": "archived-1", "name": "historical archived goal",
            "topic": "historical archived goal", "quality_score": 0.73,
            "status": "archived", "origin": "test", "priority": 0.2,
            "energy": 0.1, "created_cycle": 1, "last_active": 1,
        },
        "merged-1": {
            "id": "merged-1", "topic": "historical merged goal",
            "status": "merged", "origin": "test", "priority": 0.2,
            "energy": 0.1, "created_cycle": 1, "last_active": 1,
        },
    }
    path.write_text(json.dumps({"cycle_counter": 1, "goals": history}), encoding="utf-8")

    engine = GoalEngine(None, persistence_file=str(path))
    engine.MAX_TOTAL_GOALS = 1
    assert engine.get_metrics()["total_goals"] == 0
    assert engine.get_goal_by_id("archived-1").status == "archived"
    assert engine.get_goal_by_id("merged-1").status == "merged"

    candidate = Goal(
        id="new-1", topic="investigate current cognitive pipeline",
        origin="test", priority=0.7, energy=0.7, created_cycle=2, last_active=2,
        source_concept_kind="autonomous_motivation", source_concept_method="test",
        source_concept_ref="domain:test", source_provenance_records=_trusted_source(method="test", ref="domain:test"),
    )
    assert engine.add_goal(candidate)

    persisted = json.loads(path.read_text(encoding="utf-8"))["goals"]
    assert persisted["archived-1"] == history["archived-1"]
    assert persisted["merged-1"] == history["merged-1"]
    assert "new-1" in persisted


def test_loader_rebases_future_lifecycle_counter_but_preserves_creation_provenance(tmp_path):
    path = tmp_path / "goals.json"
    path.write_text(json.dumps({
        "cycle_counter": 10,
        "goals": {
            "legacy-dormant": {
                "id": "legacy-dormant", "topic": "legacy lifecycle test",
                "origin": "internal_need", "priority": 0.5, "energy": 0.1,
                "created_cycle": 5000, "last_active": 5000,
                "status": "dormant",
            },
        },
    }), encoding="utf-8")

    # The Windows sandbox denies atomic replacement in pytest's private temp
    # directory. Keep this test about migration semantics, while replacing
    # the standard-library rename with equivalent test-local file persistence.
    def replace_in_fixture(src, dst):
        Path(dst).write_bytes(Path(src).read_bytes())
        Path(src).unlink()

    with patch("os.replace", side_effect=replace_in_fixture):
        engine = GoalEngine(None, persistence_file=str(path))

        loaded = engine._goals["legacy-dormant"]
        assert loaded.last_active == 10
        assert loaded.created_cycle == 5000
        persisted = json.loads(path.read_text(encoding="utf-8"))
        assert persisted["goals"]["legacy-dormant"]["last_active"] == 10
        assert persisted["goals"]["legacy-dormant"]["created_cycle"] == 5000

        # Advance only the GoalEngine cycle domain. A reload must preserve the
        # normalized last_active value instead of rebasing it and erasing age.
        engine._cycle_counter = 12
        assert engine._save_goals()
        with patch.object(engine, "_save_goals", wraps=engine._save_goals) as save:
            engine.reload_from_disk()
        assert engine._goals["legacy-dormant"].last_active == 10
        assert engine._cycle_counter - engine._goals["legacy-dormant"].last_active == 2
        assert save.call_count == 0


def test_loader_preserves_future_lifecycle_counters_for_terminal_history(tmp_path):
    path = tmp_path / "goals.json"
    engine = GoalEngine(None, persistence_file=str(tmp_path / "empty.json"))
    path.write_text(json.dumps({
        "cycle_counter": 10,
        "goals": {
            "completed-history": {
                "id": "completed-history", "topic": "completed record",
                "origin": "test", "priority": 0.5, "energy": 0.5,
                "created_cycle": 5000, "last_active": 5000,
                "status": "completed",
            },
            "abandoned-history": {
                "id": "abandoned-history", "topic": "abandoned record",
                "origin": "test", "priority": 0.5, "energy": 0.5,
                "created_cycle": 5001, "last_active": 5001,
                "status": "abandoned",
            },
        },
    }), encoding="utf-8")
    engine._persistence_file = path
    engine._goals.clear()
    engine._cycle_counter = 0

    with patch.object(engine, "_save_goals", wraps=engine._save_goals) as save:
        engine._load_goals()

    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert engine._goals["completed-history"].last_active == 5000
    assert engine._goals["abandoned-history"].last_active == 5001
    assert persisted["goals"]["completed-history"]["created_cycle"] == 5000
    assert persisted["goals"]["abandoned-history"]["created_cycle"] == 5001
    assert save.call_count == 0


def test_goal_engine_save_serializes_with_data_access_writers(tmp_path):
    path = tmp_path / "goals.json"
    path.write_text(json.dumps({
        "cycle_counter": 2,
        "goals": {
            "live": {
                "id": "live", "topic": "shared persistence test",
                "origin": "test", "priority": 0.6, "energy": 0.6,
                "created_cycle": 1, "last_active": 1, "status": "active",
            },
        },
    }), encoding="utf-8")
    engine = GoalEngine(None, persistence_file=str(path))
    started = Event()
    finished = Event()
    result = []

    def save_from_goal_engine():
        started.set()
        result.append(engine._save_goals())
        finished.set()

    def replace_in_fixture(src, dst):
        Path(dst).write_bytes(Path(src).read_bytes())
        Path(src).unlink()

    with patch("os.replace", side_effect=replace_in_fixture):
        worker = Thread(target=save_from_goal_engine)
        with data_access_transaction():
            worker.start()
            assert started.wait(1.0)
            assert not finished.wait(0.05)
        worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert result == [True]


def test_thought_goal_linker_fallback_serializes_with_data_access_writers(tmp_path):
    goals_path = tmp_path / "goals.json"
    goals_path.write_text(json.dumps({"cycle_counter": 1, "goals": {}}), encoding="utf-8")
    linker = ThoughtGoalLinker(persona_dir=str(tmp_path))
    started = Event()
    finished = Event()

    def replace_in_fixture(src, dst):
        Path(dst).write_bytes(Path(src).read_bytes())
        Path(src).unlink()

    def save_with_forced_dal_failure():
        started.set()
        linker._save_goals_data({
            "cycle_counter": 1,
            "goals": {"goal-a": {"id": "goal-a", "name": "serialized fallback"}},
        })
        finished.set()

    with patch("core.data.access.DataAccess.save_goal", side_effect=OSError("forced DAL failure")), \
         patch("os.replace", side_effect=replace_in_fixture):
        worker = Thread(target=save_with_forced_dal_failure)
        with data_access_transaction():
            worker.start()
            assert started.wait(1.0)
            assert not finished.wait(0.05)
        worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert finished.is_set()


def test_legacy_active_goal_without_source_is_preserved_but_deferred(tmp_path):
    path = tmp_path / "goals.json"
    record = {
        "id": "legacy-rappelle", "topic": "rappelle",
        "origin": "goal_quality_filter", "priority": 0.82, "energy": 0.82,
        "created_cycle": 5, "last_active": 5, "status": "active",
        "tension_source": "curiosity_drive",
        "source_concept_kind": "state_record",
        "source_concept_method": "cognition.tension_topics.generate_curiosity_topic",
        "source_concept_ref": "curiosity.json#/topics/rappelle",
        "source_concept_sha256": "a" * 64,
    }
    path.write_text(json.dumps({"goals": {record["id"]: record}}), encoding="utf-8")

    with patch("cognition.goal_semantics.batch_topic_quality_diagnostics", return_value={
        "rappelle": {
            "good_similarity": 0.6, "noise_similarity": 0.3,
            "good_noise_margin": 0.3, "subject_similarity": 0.7,
            "command_similarity": 0.2, "subject_command_margin": 0.5,
            "accepted": True,
        },
    }):
        engine = GoalEngine(None, persistence_file=str(path))

    persisted = json.loads(path.read_text(encoding="utf-8"))["goals"][record["id"]]
    assert engine.get_goal_by_id(record["id"]).status == "deferred"
    assert persisted["status"] == "deferred"
    assert persisted["source_provenance_status"] == "unverified"
    assert engine.get_active_goals() == []


def test_tick_admits_persists_and_activates_goal_with_terminal_history_present(tmp_path):
    path = tmp_path / "goals.json"
    history = {
        f"archived-{index}": {
            "id": f"archived-{index}", "topic": f"old archived goal {index}",
            "origin": "test", "priority": 0.2, "energy": 0.1,
            "created_cycle": 1, "last_active": 1, "status": "archived",
        }
        for index in range(21)
    }
    history.update({
        f"merged-{index}": {
            "id": f"merged-{index}", "topic": f"old merged goal {index}",
            "origin": "test", "priority": 0.2, "energy": 0.1,
            "created_cycle": 1, "last_active": 1, "status": "merged",
        }
        for index in range(4)
    })
    path.write_text(json.dumps({"cycle_counter": 1, "goals": history}), encoding="utf-8")

    engine = GoalEngine(
        SimpleNamespace(
            identity_system=SimpleNamespace(get_identity=lambda: {}),
            _organism=SimpleNamespace(
                semantic_memory=SimpleNamespace(recent_user_topics=lambda **_kwargs: []),
                curiosity=None,
            ),
        ),
        persistence_file=str(path),
    )
    engine.derive_motivations = lambda _identity, _pressures: [
        SimpleNamespace(name="understand_user", strength=0.8, origin="test")
    ]
    engine.get_current_pressures = lambda: {}

    with patch(
        "cognition.goal_semantics.batch_topic_quality",
        side_effect=lambda topics: {
            topic: (0.8, 0.2, True) for topic in topics
        },
    ):
        engine.tick()

    report = engine.get_last_tick_report()
    assert report["candidate_count"] == 3
    assert report["accepted_candidate_count"] == 3
    assert report["active_goal_count"] == 3
    assert report["total_goal_count"] == 3
    assert engine.get_goal_by_id("archived-0").status == "archived"

    persisted = json.loads(path.read_text(encoding="utf-8"))["goals"]
    assert persisted["archived-0"] == history["archived-0"]
    assert persisted["merged-0"] == history["merged-0"]
    live_ids = set(persisted) - set(history)
    assert len(live_ids) == 3
    assert all(persisted[goal_id]["status"] == "active" for goal_id in live_ids)


def test_quality_filter_submits_new_tension_goal_through_goal_engine(tmp_path):
    submissions = []
    (tmp_path / "curiosity.json").write_text(json.dumps({
        "topics": {
            "memory consolidation": {
                "curiosity": 0.91,
                "source_turn_ids": ["turn-curiosity-grounded"],
                "questions": ["How does memory consolidation work?"],
            },
        },
    }), encoding="utf-8")

    class _Dal:
        def get_goals(self):
            return []

        def save_goal(self, _goal):
            raise AssertionError("new goal bypassed GoalEngine admission")

    filter_ = GoalQualityFilter(str(tmp_path))
    user_evidence = [{
        "topic": "memory consolidation", "concept_id": 17,
        "turn_ids": ["turn-one", "turn-two"], "confidence": 0.9, "strength": 0.8,
        "user_id": "fred",
    }]
    semantic_query_args = {}
    fake_engine = SimpleNamespace(
        add_goal=lambda goal: submissions.append(goal) or True,
        ai_system=SimpleNamespace(
            _active_user_id="fred",
            _organism=SimpleNamespace(
                semantic_memory=SimpleNamespace(
                    recent_user_topic_evidence=lambda **kwargs: (
                        semantic_query_args.update(kwargs) or user_evidence
                    ),
                ),
            ),
        ),
    )
    generated = filter_._generate_tension_goals(
        {"curiosity_drive": 0.9}, [], _Dal(),
        goal_engine=fake_engine,
    )

    assert len(generated) == 1
    assert len(submissions) == 1
    assert isinstance(submissions[0], Goal)
    assert submissions[0].origin == "goal_quality_filter"
    assert submissions[0].tension_source == "curiosity_drive"
    assert submissions[0].source_concept_method == "semantic_memory.recent_user_topic_evidence"
    assert generated[0]["source_concept_method"] == submissions[0].source_concept_method
    assert submissions[0].source_concept_kind == "user_semantic_commitment"
    assert submissions[0].source_evidence_turn_ids == ["turn-one", "turn-two"]
    assert submissions[0].source_user_id == "fred"
    assert semantic_query_args["user_id"] == "fred"
    assert generated[0]["source_concept_kind"] == submissions[0].source_concept_kind


def test_quality_filter_defers_curiosity_goal_without_grounded_source_turn(tmp_path):
    (tmp_path / "curiosity.json").write_text(json.dumps({
        "topics": {
            "rappelle": {
                "curiosity": 0.99,
                "source": "goal_exploration",
                "times_encountered": 276,
                "times_researched": 1,
                "questions": ["What can I learn about rappelle?"],
            },
        },
    }), encoding="utf-8")
    submissions = []

    class _Dal:
        def get_goals(self):
            return []

    filter_ = GoalQualityFilter(str(tmp_path))
    generated = filter_._generate_tension_goals(
        {"curiosity_drive": 0.9}, [], _Dal(),
        goal_engine=SimpleNamespace(add_goal=lambda goal: submissions.append(goal) or True),
    )

    assert generated == []
    assert submissions == []


def test_tension_source_receipt_survives_goal_engine_persistence(tmp_path):
    path = tmp_path / "goals.json"
    engine = GoalEngine(None, persistence_file=str(path))
    goal = Goal(
        id="provenance-1", topic="How does memory consolidation work?",
        origin="goal_quality_filter", priority=0.7, energy=0.7,
        created_cycle=3, last_active=3, tension_source="curiosity_drive",
        source_concept_method="semantic_memory.recent_user_topic_evidence",
        source_concept_kind="user_semantic_commitment",
        source_concept_ref="concept:17",
        source_evidence_turn_ids=["turn-one", "turn-two"],
        source_provenance_records=[{
            "kind": "user_semantic_commitment",
            "method": "semantic_memory.recent_user_topic_evidence",
            "ref": "concept:17",
            "source_turn_ids": ["turn-one", "turn-two"],
        }],
    )

    with patch(
        "cognition.goal_semantics.batch_topic_quality_diagnostics",
        return_value={
            "how does memory consolidation work?": {
                "good_similarity": 0.7, "noise_similarity": 0.2,
                "good_noise_margin": 0.5, "subject_similarity": 0.8,
                "command_similarity": 0.2, "subject_command_margin": 0.6,
                "accepted": True,
            },
        },
    ):
        assert engine.add_goal(goal)
    saved = json.loads(path.read_text(encoding="utf-8"))["goals"][goal.id]
    restored = GoalEngine(None, persistence_file=str(path)).get_goal_by_id(goal.id)

    assert saved["source_concept_kind"] == "user_semantic_commitment"
    assert saved["source_concept_ref"] == "concept:17"
    assert saved["source_evidence_turn_ids"] == ["turn-one", "turn-two"]
    assert restored.source_concept_ref == goal.source_concept_ref
    assert restored.source_concept_sha256 == goal.source_concept_sha256
