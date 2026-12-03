import json
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cognition.curiosity_engine import CuriosityEngine
from cognition.semantic_extractor import SemanticExtractor
from cognition.thought_thread_engine import ThoughtThreadEngine
from core.cognitive_event_bus import CognitiveEventBus, MEMORY_INTRUSION, wire_cognitive_bus
from core.orchestrator.execution_layer import ExecutionLayer


class _Memory:
    def upsert_concept(self, *_args, **_kwargs):
        return 1

    def record_observation(self, *_args, **_kwargs):
        return True

    def upsert_relation(self, *_args, **_kwargs):
        return True


def test_grounded_user_topic_is_the_only_semantic_path_to_curiosity():
    curiosity = Mock()
    organism = SimpleNamespace(curiosity=curiosity)
    extractor = SemanticExtractor(
        _Memory(),
        llm_fn=lambda _prompt: json.dumps({
            "turn_kind": "topic",
            "concepts": [{
                "name": "robot locomotion",
                "evidence": "robot locomotion",
            }],
            "relations": [],
            "dominant_topic": "robot locomotion",
            "cognitive_load": 0.2,
        }),
        organism=organism,
    )
    runtime_state = SimpleNamespace(acc=None)

    with patch("core.state.state", runtime_state):
        receipt = extractor._extract(
            "Je m'intéresse à robot locomotion.",
            "We can inspect that capability.",
            None,
            None,
            "user_topic",
            "turn-semantic-1",
        )

    curiosity.stimulate.assert_called_once_with(
        "robot locomotion", amount=0.15, source="user_semantic",
        source_turn_id="turn-semantic-1",
    )
    assert receipt["turn_id"] == "turn-semantic-1"
    assert receipt["curiosity_status"] == "stimulated"
    assert receipt["curiosity_topic_selected"] is True


def test_peer_topic_does_not_stimulate_human_curiosity():
    curiosity = Mock()
    extractor = SemanticExtractor(
        _Memory(),
        llm_fn=lambda _prompt: json.dumps({
            "turn_kind": "topic",
            "concepts": [{"name": "robot locomotion", "evidence": "robot locomotion"}],
            "relations": [],
            "dominant_topic": "robot locomotion",
            "cognitive_load": 0.2,
        }),
        organism=SimpleNamespace(curiosity=curiosity),
    )

    with patch("core.state.state", SimpleNamespace(acc=None)):
        receipt = extractor._extract(
            "Shared robot locomotion.", "Peer response.", None, None,
            "peer_topic", "turn-peer-1",
        )

    curiosity.stimulate.assert_not_called()
    assert receipt["curiosity_status"] == "skipped_peer_source"
    assert receipt["curiosity_topic_selected"] is True


def test_user_semantic_curiosity_uses_grounding_not_word_filter(tmp_path: Path):
    engine = CuriosityEngine(str(tmp_path / "curiosity.json"))
    behavior_gate = SimpleNamespace(may_generate_curiosity=lambda: False)
    runtime_state = SimpleNamespace(
        persona=SimpleNamespace(
            _organism=SimpleNamespace(behavior_gate=behavior_gate),
        ),
    )

    with (
        patch("core.state.state", runtime_state),
        patch("cognition.curiosity_engine.get_topic_filter") as topic_filter,
    ):
        topic_filter.return_value.is_valid.return_value = False
        engine.stimulate(
            "robot locomotion", amount=0.15, source="user_semantic",
            source_turn_id="turn-semantic-2",
        )

    assert engine.top_interests(1)[0][0] == "robot locomotion"
    topic_filter.assert_not_called()
    saved = json.loads((tmp_path / "curiosity.json").read_text(encoding="utf-8"))
    assert saved["topics"]["robot locomotion"]["source_turn_ids"] == ["turn-semantic-2"]


def test_curiosity_candidate_exposes_semantic_source_lineage(tmp_path: Path):
    engine = CuriosityEngine(str(tmp_path / "curiosity.json"))
    engine.stimulate(
        "emotion", amount=0.8, source="user_semantic",
        source_turn_id="turn-emotion-9",
    )

    candidate = engine.top_topic_candidate()

    assert candidate is not None
    assert candidate["topic"] == "emotion"
    assert candidate["source"] == "user_semantic"
    assert candidate["source_turn_ids"] == ["turn-emotion-9"]
    assert candidate["source_event_ids"] == []
    assert candidate["source_refs"] == []
    assert candidate["source_history"] == ["user_semantic"]
    assert candidate["source_history_complete"] is True


def test_grounded_user_turn_reaches_tte_with_same_turn_receipt(tmp_path: Path):
    curiosity = CuriosityEngine(str(tmp_path / "curiosity.json"))
    extractor = SemanticExtractor(
        _Memory(),
        llm_fn=lambda _prompt: json.dumps({
            "turn_kind": "topic",
            "concepts": [{"name": "emotion", "evidence": "emotion"}],
            "relations": [],
            "dominant_topic": "emotion",
            "cognitive_load": 0.2,
        }),
        organism=SimpleNamespace(curiosity=curiosity),
    )
    with patch("core.state.state", SimpleNamespace(acc=None)):
        first = extractor._extract("emotion", "acknowledged", None, None, "user_topic", "turn-emotion-a")
        second = extractor._extract("emotion", "acknowledged", None, None, "user_topic", "turn-emotion-b")

    assert first["curiosity_status"] == second["curiosity_status"] == "stimulated"
    context = ThoughtThreadEngine.collect_context(SimpleNamespace(curiosity=curiosity))
    engine = ThoughtThreadEngine(str(tmp_path / "threads.json"))
    active = engine.step(context)

    thread = next(item for item in active if item.topic == "emotion")
    assert thread.current_state["curiosity_evidence"]["source_turn_ids"] == [
        "turn-emotion-a", "turn-emotion-b",
    ]
    assert engine.last_step_report["curiosity_seed_status"] == "spawned"
    assert engine.last_step_report["curiosity_seed_thread_id"] == thread.id


def test_internal_curiosity_stimulation_does_not_replace_user_source_turn(tmp_path: Path):
    engine = CuriosityEngine(str(tmp_path / "curiosity.json"))
    engine.stimulate(
        "robot locomotion", amount=0.15, source="user_semantic",
        source_turn_id="turn-grounded-1",
    )
    engine.stimulate(
        "robot locomotion", amount=0.08, source="goal_exploration",
    )

    saved = json.loads((tmp_path / "curiosity.json").read_text(encoding="utf-8"))
    node = saved["topics"]["robot locomotion"]
    assert node["source_turn_ids"] == ["turn-grounded-1"]
    assert node["source"] == "goal_exploration"
    assert node["source_history"] == ["user_semantic", "goal_exploration"]
    assert node["source_history_complete"] is True


def test_memory_intrusion_event_and_reference_are_retained_in_curiosity(tmp_path: Path):
    engine = CuriosityEngine(str(tmp_path / "curiosity.json"))
    engine.stimulate(
        "remembered project event", amount=0.2, source="memory_intrusion",
        source_event_id="event:intrusion-1", source_ref="memory-42",
    )

    candidate = engine.top_topic_candidate()
    saved = json.loads((tmp_path / "curiosity.json").read_text(encoding="utf-8"))

    assert candidate["source_event_ids"] == ["event:intrusion-1"]
    assert candidate["source_refs"] == [{"source": "memory_intrusion", "ref": "memory-42"}]
    assert saved["topics"]["remembered project event"]["source_refs"] == candidate["source_refs"]


def test_memory_intrusion_bus_links_event_and_memory_reference_to_curiosity():
    curiosity = Mock()
    organism = SimpleNamespace(curiosity=curiosity, workspace=None, ai_system=None)
    bus = CognitiveEventBus()
    wire_cognitive_bus(organism, bus)

    bus.emit(MEMORY_INTRUSION, {
        "scope": "shared",
        "topic": "remembered project event",
        "score": 0.5,
        "source_ref": "memory-42",
    }, source="memory_intrusion")

    event_id = bus.recent(1)[0].event_id
    curiosity.stimulate.assert_called_once_with(
        "remembered project event", amount=0.1, source="memory_intrusion",
        source_event_id=event_id, source_ref="memory-42",
    )


def test_memory_intrusion_provenance_reaches_tte_thread(tmp_path: Path):
    curiosity = CuriosityEngine(str(tmp_path / "curiosity.json"))
    organism = SimpleNamespace(curiosity=curiosity, workspace=None, ai_system=None)
    bus = CognitiveEventBus()
    wire_cognitive_bus(organism, bus)
    bus.emit(MEMORY_INTRUSION, {
        "scope": "shared",
        "topic": "remembered project event",
        "score": 1.0,
        "source_ref": "memory-42",
    }, source="memory_intrusion")
    event_id = bus.recent(1)[0].event_id

    context = ThoughtThreadEngine.collect_context(organism)
    engine = ThoughtThreadEngine(str(tmp_path / "threads.json"))
    thread = next(
        item for item in engine.step(context)
        if item.topic == "remembered project event"
    )

    assert thread.current_state["curiosity_evidence"]["source_event_ids"] == [event_id]
    assert thread.current_state["curiosity_evidence"]["source_refs"] == [
        {"source": "memory_intrusion", "ref": "memory-42"},
    ]
    assert engine.last_step_report["curiosity_seed_source_event_ids"] == [event_id]
    assert engine.last_step_report["curiosity_seed_source_refs"] == [
        {"source": "memory_intrusion", "ref": "memory-42"},
    ]


def test_owner_scoped_memory_event_does_not_enter_global_workspace_or_curiosity():
    curiosity = Mock()
    workspace = Mock()
    affect = Mock()
    organism = SimpleNamespace(
        curiosity=curiosity,
        workspace=workspace,
        ai_system=SimpleNamespace(emotional_state=affect),
    )
    bus = CognitiveEventBus()
    wire_cognitive_bus(organism, bus)

    bus.emit(MEMORY_INTRUSION, {
        "scope": "user",
        "owner_user_id": "fred",
        "score": 0.8,
        "source_ref": "memory-42",
    }, source="memory_intrusion")

    event = bus.recent(1)[0]
    assert event.payload["affect_outcome"]["status"] == "skipped_private_memory_scope"
    assert event.payload["memory_intrusion_reaction"]["workspace_status"] == "skipped_private_memory_scope"
    workspace.broadcast.assert_not_called()
    curiosity.stimulate.assert_not_called()
    affect.update_from_cognitive_event.assert_not_called()


def test_legacy_private_intrusion_topics_are_quarantined_and_preserved(tmp_path: Path):
    path = tmp_path / "curiosity.json"
    legacy = {
        "curiosity": 0.9,
        "times_encountered": 3,
        "source": "memory_intrusion",
        "source_history": ["memory_intrusion"],
        "source_history_complete": True,
        "source_refs": [{"source": "memory_intrusion", "ref": "memory-42"}],
    }
    path.write_text(json.dumps({
        "global_curiosity": 0.7,
        "topics": {"private legacy topic": legacy},
    }), encoding="utf-8")

    engine = CuriosityEngine(str(path))

    assert "private legacy topic" not in engine._topics
    assert engine._quarantined_private_intrusions["private legacy topic"] == legacy
    engine.stimulate(
        "cognitive capability development", amount=0.1,
        source="user_semantic", source_turn_id="turn-public-1",
    )
    engine._save()
    restored = CuriosityEngine(str(path))

    assert "cognitive capability development" in restored._topics
    assert restored._quarantined_private_intrusions["private legacy topic"] == legacy


def test_legacy_curiosity_source_is_not_treated_as_complete_lineage(tmp_path: Path):
    path = tmp_path / "curiosity.json"
    path.write_text(json.dumps({
        "topics": {
            "cognitive architecture": {
                "curiosity": 0.9,
                "source": "goal_exploration",
                "times_encountered": 50,
            },
        },
    }), encoding="utf-8")
    engine = CuriosityEngine(str(path))

    node = engine._topics["cognitive architecture"]

    assert node.source_history == ["goal_exploration"]
    assert node.source_history_complete is False


def test_goal_exploration_broadcast_does_not_stimulate_curiosity_again():
    curiosity = Mock()
    workspace = Mock()
    organism = SimpleNamespace(curiosity=curiosity)
    layer = ExecutionLayer(organism, workspace)

    asyncio.run(layer._goal_exploration({
        "topic": "grounded topic",
        "goal": "persistent goal",
    }))

    curiosity.stimulate.assert_not_called()
    workspace.broadcast.assert_called_once()


def test_single_grounded_concept_resolves_missing_or_mismatched_dominant_topic():
    one_concept = SemanticExtractor(
        _Memory(),
        llm_fn=lambda _prompt: json.dumps({
            "turn_kind": "topic",
            "concepts": [{"name": "nomic embeddings", "evidence": "Nomic embeddings"}],
            "relations": [],
            "dominant_topic": "embedding model",
            "cognitive_load": 0.2,
        }),
    )
    concepts, _, topic, _, kind, _goal_signal, _goal_evidence = one_concept._parse(
        "Explain Nomic embeddings.", "",
    )
    assert concepts == ["nomic embeddings"]
    assert topic == "nomic embeddings"
    assert kind == "topic"

    ambiguous = SemanticExtractor(
        _Memory(),
        llm_fn=lambda _prompt: json.dumps({
            "turn_kind": "topic",
            "concepts": [
                {"name": "nomic embeddings", "evidence": "Nomic embeddings"},
                {"name": "goal scoring", "evidence": "goal scoring"},
            ],
            "relations": [],
            "dominant_topic": "unrelated topic",
            "cognitive_load": 0.2,
        }),
    )
    concepts, _, topic, _, kind, _goal_signal, _goal_evidence = ambiguous._parse(
        "Explain Nomic embeddings and goal scoring.", "",
    )
    assert len(concepts) == 2
    assert topic == ""
    assert kind == "topic"


def test_retrieval_turn_does_not_persist_or_promote_concepts():
    memory = Mock()
    curiosity = Mock()
    runtime_state = SimpleNamespace(acc=Mock())
    provider_turn_ids = []

    def classify_retrieval(_prompt):
        from core.turn_execution_context import current_turn_id
        provider_turn_ids.append(current_turn_id.get())
        return json.dumps({
            "turn_kind": "retrieval",
            "concepts": [{
                "name": "dernier objectif cognitif",
                "evidence": "dernier objectif cognitif",
            }],
            "relations": [],
            "dominant_topic": "dernier objectif cognitif",
            "cognitive_load": 0.2,
        })

    extractor = SemanticExtractor(
        memory,
        llm_fn=classify_retrieval,
        organism=SimpleNamespace(curiosity=curiosity),
    )

    with patch("core.state.state", runtime_state):
        receipt = extractor._extract(
            "Rappelle-moi le dernier objectif cognitif.",
            "It was the audit objective.", None, None, "user_topic",
            "turn-retrieval-1",
        )

    memory.upsert_concept.assert_not_called()
    memory.record_observation.assert_not_called()
    memory.upsert_relation.assert_not_called()
    runtime_state.acc.update_semantic_topics.assert_not_called()
    curiosity.stimulate.assert_not_called()
    assert receipt["turn_kind"] == "retrieval"
    assert receipt["learning_status"] == "skipped_non_topic_turn"
    assert receipt["persistence_status"] == "not_needed"
    assert provider_turn_ids == ["turn-retrieval-1"]


def test_trusted_upstream_act_skips_redundant_semantic_llm_and_learning():
    for turn_kind in ("retrieval", "social", "feedback", "other"):
        memory = Mock()
        curiosity = Mock()
        llm_fn = Mock(side_effect=AssertionError("unexpected semantic LLM call"))
        extractor = SemanticExtractor(
            memory,
            llm_fn=llm_fn,
            organism=SimpleNamespace(curiosity=curiosity),
        )

        with patch("core.state.state", SimpleNamespace(acc=Mock())):
            receipt = extractor._extract(
                "How are you?", "I am doing well.", None, None,
                "user_topic", f"turn-{turn_kind}-hint", None, turn_kind,
            )

        llm_fn.assert_not_called()
        memory.upsert_concept.assert_not_called()
        memory.record_observation.assert_not_called()
        memory.upsert_relation.assert_not_called()
        curiosity.stimulate.assert_not_called()
        assert receipt["status"] == "completed"
        assert receipt["classification_source"] == "upstream_turn_contract"
        assert receipt["turn_kind"] == turn_kind
        assert receipt["learning_status"] == "skipped_non_topic_turn"


def test_upstream_decision_classification_keeps_semantic_learning_in_background():
    memory = Mock()
    curiosity = Mock()
    runtime_state = SimpleNamespace(acc=Mock())
    provider_turn_ids = []

    def extract_decision_concepts(_prompt):
        from core.turn_execution_context import current_turn_id
        provider_turn_ids.append(current_turn_id.get())
        return json.dumps({
            "turn_kind": "topic",  # upstream decision route is authoritative
            "concepts": [{"name": "lavage auto", "evidence": "lavage auto"}],
            "relations": [],
            "dominant_topic": "lavage auto",
            "cognitive_load": 0.2,
        })

    extractor = SemanticExtractor(
        memory,
        llm_fn=extract_decision_concepts,
        organism=SimpleNamespace(curiosity=curiosity),
    )
    with patch("core.state.state", runtime_state):
        receipt = extractor._extract(
            "Dois-je prendre ma voiture pour aller au lavage auto ?",
            "Prends la voiture.", None, None, "user_topic",
            "turn-decision-learning", None, "decision",
        )

    assert provider_turn_ids == ["turn-decision-learning"]
    assert receipt["classification_source"] == "upstream_turn_contract_plus_semantic_extraction"
    assert receipt["turn_kind"] == "decision"
    assert receipt["learning_status"] == "accepted_decision_turn"
    memory.upsert_concept.assert_called_once_with("lavage auto", strength_boost=0.04)
    memory.record_observation.assert_called_once()
    curiosity.stimulate.assert_called_once_with(
        "lavage auto", amount=0.15, source="user_semantic",
        source_turn_id="turn-decision-learning",
    )
