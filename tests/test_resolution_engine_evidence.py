import json
from types import SimpleNamespace
import time

from cognition.resolution_engine import (
    ResolutionEngine,
    ResolutionState,
    _validated_resolution_outcome,
)
from cognition.thought_stream import ThoughtStream, _OpenQuestion


def test_workspace_mention_does_not_count_as_open_question_evidence(monkeypatch):
    question = _OpenQuestion(
        text="What evidence supports this idea?",
        linked_concept="camera",
        activation=0.8,
    )
    stream = ThoughtStream.__new__(ThoughtStream)
    stream._o = SimpleNamespace(workspace=SimpleNamespace(
        recent=lambda n: [SimpleNamespace(content="The camera report mentions camera twice.")],
        broadcast=lambda **_kwargs: None,
    ))
    stream._open_questions = [question]
    monkeypatch.setattr("random.random", lambda: 1.0)

    stream._reactivate_open_questions()

    assert question.evidence_count == 0
    assert question.evidence_refs == []
    assert question.uncertainty == 1.0
    assert stream._open_questions == [question]


def test_resolution_evidence_keeps_semantic_retrieval_reference_without_word_overlap():
    memory_system = SimpleNamespace(
        retrieve_memories_with_receipt=lambda _query, limit: (
            [{"id": 71, "text": "A stored observation about object handling.", "relevance": 0.73}],
            {"backend": "faiss", "embedding_model": "nomic-v1.5"},
        )
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(ai_system=SimpleNamespace(
        semantic_memory=None, memory_system=memory_system,
    ))
    question = _OpenQuestion(
        text="Can the system grasp an object?",
        linked_concept="gripper",
    )

    evidence = engine._gather_evidence(question)

    assert evidence == [{
        "source": "memory:faiss",
        "reference": "memory:71",
        "content": "A stored observation about object handling.",
        "relevance": 0.73,
    }]


def test_resolution_outcome_requires_a_cited_retrieved_reference():
    assert _validated_resolution_outcome(
        0.95, ["memory:invented"], ["memory:71"],
    ) == ("insufficient", [])
    assert _validated_resolution_outcome(
        0.70, ["memory:71"], ["memory:71"],
    ) == ("resolved", ["memory:71"])
    assert _validated_resolution_outcome(
        0.50, ["memory:71"], ["memory:71"],
    ) == ("tentative", ["memory:71"])


def test_resolution_engine_investigates_without_mention_count(monkeypatch):
    monkeypatch.setattr("cognition.resolution_engine.MIN_AGE_TO_RESOLVE_HOURS", 0.0)
    monkeypatch.setattr("cognition.resolution_engine.MIN_ACTIVATION_TO_RESOLVE", 0.0)
    monkeypatch.setattr("cognition.resolution_engine.MAX_AGE_DAYS", 30.0)
    question = _OpenQuestion(
        text="What evidence would answer this?",
        linked_concept="evidence",
        activation=0.8,
    )
    stream = SimpleNamespace(_open_questions=[question], _save_persisted=lambda: None)
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(thought_stream=stream)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._gather_evidence = lambda _question: []
    engine._save = lambda: None

    engine._attempt_resolution(15)

    assert question.last_resolution_check_cycle == 15
    assert question.evidence_count == 0
    assert stream._open_questions == [question]


def test_unresolvable_question_archive_is_persisted_after_evidence_check(monkeypatch):
    monkeypatch.setattr("cognition.resolution_engine.MIN_AGE_TO_RESOLVE_HOURS", 0.0)
    monkeypatch.setattr("cognition.resolution_engine.MIN_ACTIVATION_TO_RESOLVE", 0.0)
    monkeypatch.setattr("cognition.resolution_engine.MAX_AGE_DAYS", 0.1)
    question = _OpenQuestion(
        text="What remains unknown?",
        linked_concept="unknown",
        activation=0.8,
        created_at=time.time() - 86400,
    )
    save_count = []
    stream = SimpleNamespace(
        _open_questions=[question],
        _save_persisted=lambda: save_count.append("thought_stream"),
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(thought_stream=stream)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._gather_evidence = lambda _question: []
    engine._save = lambda: save_count.append("resolution_state")

    engine._attempt_resolution(15)

    assert question not in stream._open_questions
    assert engine._state.total_unresolvable == 1
    assert "resolution_state" in save_count
    assert save_count.count("thought_stream") == 2


def test_legacy_unattributed_evidence_reopens_question_on_load(tmp_path):
    (tmp_path / "thought_stream.json").write_text(json.dumps({
        "thoughts": [],
        "open_questions": [{
            "text": "Can this claim be supported?",
            "activation": 0.8,
            "uncertainty": 0.05,
            "linked_concept": "claim",
            "evidence_count": 3,
            "evidence_refs": [],
        }],
    }), encoding="utf-8")

    stream = ThoughtStream(SimpleNamespace(_data_dir=tmp_path))

    assert len(stream._open_questions) == 1
    assert stream._open_questions[0].uncertainty == 1.0
    assert stream._open_questions[0].evidence_count == 0
    assert stream._open_questions[0].evidence_refs == []
