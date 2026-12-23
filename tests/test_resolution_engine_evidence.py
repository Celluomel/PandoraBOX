import json
from types import SimpleNamespace
import time

from cognition.resolution_engine import (
    ResolutionEngine,
    ResolutionAttempt,
    ResolutionState,
    _validated_resolution_outcome,
)
from cognition.global_workspace import GlobalWorkspace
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
    queries = []

    def retrieve(query, limit):
        queries.append(query)
        return (
            [{"id": 71, "text": "A stored observation about object handling.", "relevance": 0.73}],
            {"backend": "faiss", "embedding_model": "nomic-v1.5"},
        )

    memory_system = SimpleNamespace(
        retrieve_memories_with_receipt=retrieve
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(ai_system=SimpleNamespace(
        semantic_memory=None, memory_system=memory_system,
    ))
    question = SimpleNamespace(
        text="Can the system grasp an object?",
        linked_concept="gripper",
        source_evidence="I do not know whether the gripper can hold the object.",
    )

    evidence = engine._gather_evidence(question)

    assert evidence == [{
        "source": "memory:faiss",
        "reference": "memory:71",
        "content": "A stored observation about object handling.",
        "relevance": 0.73,
    }]
    assert "Can the system grasp an object?" in queries[0]
    assert "I do not know whether the gripper can hold the object." in queries[0]


def test_resolution_outcome_requires_a_cited_retrieved_reference():
    assert _validated_resolution_outcome(
        0.95, ["memory:invented"], ["memory:71"], "resolved",
    ) == ("insufficient", [])
    assert _validated_resolution_outcome(
        0.70, ["memory:71"], ["memory:71"], "resolved",
    ) == ("resolved", ["memory:71"])
    assert _validated_resolution_outcome(
        0.50, ["memory:71"], ["memory:71"], "resolved",
    ) == ("tentative", ["memory:71"])
    assert _validated_resolution_outcome(
        0.95, ["memory:71"], ["memory:71"], "insufficient",
    ) == ("insufficient", [])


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


def test_workspace_investigation_is_source_scoped_persistent_and_non_closing(tmp_path):
    ledger_path = tmp_path / "uncertainties.json"
    workspace = GlobalWorkspace(uncertainty_path=ledger_path)
    source = workspace.record_uncertainty(
        source_type="user_stated_doubt", source_module="semantic_extractor",
        source_ref="source-turn-a", turn_id="source-turn-a",
        question="Did the retrieval preserve the requested source?", salience=0.8,
    )
    peer = workspace.record_uncertainty(
        source_type="prediction_error", source_module="predictive_mind",
        source_ref="prediction-b", cycle_id=17,
        question="Will the next result remain stable?", salience=0.6,
    )

    receipt = workspace.record_uncertainty_investigation(
        source["uncertainty_id"], {
            "attempt_id": "resolution:test-a",
            "outcome": "candidate_resolution",
            "confidence": 0.82,
            "evidence_refs": ["memory:71"],
            "supporting_evidence_refs": ["memory:71"],
            "conclusion": "The retrieved record matches the stored source id.",
            "slow_cycle": 30,
        },
    )

    assert receipt["recorded"] is True
    assert receipt["source_status"] == "open"
    restored = GlobalWorkspace(uncertainty_path=ledger_path).get_state()
    by_id = {item["uncertainty_id"]: item for item in restored.uncertainty_sources}
    assert by_id[source["uncertainty_id"]]["status"] == "open"
    assert by_id[source["uncertainty_id"]]["investigation_attempts"][0]["evidence_refs"] == ["memory:71"]
    assert by_id[peer["uncertainty_id"]]["status"] == "open"
    assert "investigation_attempts" not in by_id[peer["uncertainty_id"]]


def test_workspace_investigation_rejects_mismatched_source_lineage(tmp_path):
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    source = workspace.record_uncertainty(
        source_type="user_stated_doubt", source_module="semantic_extractor",
        source_ref="source-turn-lineage", turn_id="source-turn-lineage",
        cycle_id=8, question="Was this source actually consumed?",
    )

    receipt = workspace.record_uncertainty_investigation(
        source["uncertainty_id"], {
            "attempt_id": "resolution:wrong-lineage",
            "uncertainty_source_type": "prediction_error",
            "uncertainty_source_module": "predictive_mind",
            "uncertainty_source_ref": "wrong-source",
            "uncertainty_turn_id": "wrong-turn",
            "uncertainty_source_cycle_id": 9,
            "outcome": "insufficient",
            "confidence": 0.2,
        },
    )

    assert receipt["status"] == "rejected_source_lineage_mismatch"
    record = workspace.get_state().uncertainty_sources[0]
    assert record["uncertainty_id"] == source["uncertainty_id"]
    assert "investigation_attempts" not in record


def test_resolution_engine_investigates_workspace_source_without_closing_sibling(monkeypatch, tmp_path):
    monkeypatch.setattr("cognition.resolution_engine.MIN_AGE_TO_RESOLVE_HOURS", 0.0)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    source = workspace.record_uncertainty(
        source_type="user_stated_doubt", source_module="semantic_extractor",
        source_ref="source-turn-c", turn_id="source-turn-c",
        question="Which memory record answers the user's concern?", salience=0.9,
    )
    sibling = workspace.record_uncertainty(
        source_type="prediction_error", source_module="predictive_mind",
        source_ref="prediction-d", cycle_id=20,
        question="Does another prediction remain uncertain?", salience=0.7,
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(workspace=workspace)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._save = lambda: None
    engine._gather_evidence = lambda _question: [{
        "source": "memory:faiss", "reference": "memory:89",
        "content": "A stored record with the requested provenance.", "relevance": 0.9,
    }]
    engine._resolve_with_llm = lambda _question, _evidence, cycle: ResolutionAttempt(
        question_text=source["uncertainty_id"],
        confidence=0.8,
        outcome="resolved",
        evidence_refs=["memory:89"],
        supporting_evidence_refs=["memory:89"],
        slow_cycle=cycle,
        conclusion="Candidate answer with a retrieved reference.",
    )

    engine.tick(30)
    state = workspace.get_state()
    by_id = {item["uncertainty_id"]: item for item in state.uncertainty_sources}
    assert by_id[source["uncertainty_id"]]["status"] == "open"
    saved_attempt = by_id[source["uncertainty_id"]]["investigation_attempts"][-1]
    assert saved_attempt["outcome"] == "candidate_resolution"
    assert saved_attempt["slow_cycle"] == 30
    assert saved_attempt["supporting_evidence_refs"] == ["memory:89"]
    assert by_id[sibling["uncertainty_id"]]["status"] == "open"
    assert "investigation_attempts" not in by_id[sibling["uncertainty_id"]]


def test_workspace_source_without_retrieved_evidence_stays_open(monkeypatch, tmp_path):
    monkeypatch.setattr("cognition.resolution_engine.MIN_AGE_TO_RESOLVE_HOURS", 0.0)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    source = workspace.record_uncertainty(
        source_type="user_stated_doubt", source_module="semantic_extractor",
        source_ref="source-turn-e", turn_id="source-turn-e",
        question="What remains unverified?", salience=0.75,
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(workspace=workspace)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._save = lambda: None
    engine._gather_evidence = lambda _question: []
    engine._resolve_with_llm = lambda *_args: (_ for _ in ()).throw(
        AssertionError("LLM must not run without retrieved evidence")
    )

    assert engine._attempt_workspace_uncertainty(60) is True
    restored = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json").get_state()
    record = next(item for item in restored.uncertainty_sources
                  if item["uncertainty_id"] == source["uncertainty_id"])
    assert record["status"] == "open"
    assert record["investigation_attempts"][-1]["outcome"] == "no_evidence"
    assert record["investigation_attempts"][-1]["evidence_refs"] == []


def test_workspace_analysis_unavailable_is_reason_coded_and_source_scoped(monkeypatch, tmp_path):
    monkeypatch.setattr("cognition.resolution_engine.MIN_AGE_TO_RESOLVE_HOURS", 0.0)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    source = workspace.record_uncertainty(
        source_type="user_stated_doubt", source_module="semantic_extractor",
        source_ref="source-turn-f", turn_id="source-turn-f", cycle_id=12,
        question="Was the selected memory actually used?", salience=0.82,
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(workspace=workspace)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._save = lambda: None
    engine._gather_evidence = lambda _question: [{
        "source": "memory:faiss", "reference": "memory:144",
        "content": "A candidate record.", "relevance": 0.8,
    }]
    engine._resolve_with_llm = lambda *_args: None

    assert engine._attempt_workspace_uncertainty(75) is True
    restored = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json").get_state()
    record = next(item for item in restored.uncertainty_sources
                  if item["uncertainty_id"] == source["uncertainty_id"])
    attempt = record["investigation_attempts"][-1]
    assert record["status"] == "open"
    assert attempt["outcome"] == "analysis_unavailable"
    assert attempt["failure_reason"] == "resolver_returned_no_attempt"
    assert attempt["source_module"] == "semantic_extractor"
    assert attempt["source_ref"] == "source-turn-f"
    assert attempt["source_turn_id"] == "source-turn-f"
    assert attempt["source_cycle_id"] == 12
    assert attempt["execution_cycle_id"] == 75


def test_resolution_scheduler_busy_is_recorded_without_calling_provider(monkeypatch):
    class BusySlot:
        def __enter__(self):
            return False

        def __exit__(self, *_args):
            return False

    class BusyScheduler:
        def sync_slot(self, **kwargs):
            assert kwargs["caller"] == "resolution_engine"
            return BusySlot()

    class MustNotCallAI:
        def get_response(self, **_kwargs):
            raise AssertionError("provider must not run when scheduler denies the slot")

    monkeypatch.setattr("core.llm_scheduler.llm_scheduler", BusyScheduler())
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._ai = MustNotCallAI()

    attempt = engine._resolve_with_llm(
        SimpleNamespace(text="What remains uncertain?", linked_concept="uncertainty"),
        [{"reference": "memory:busy-test", "source": "memory", "content": "candidate"}],
        90,
    )

    assert attempt.outcome == "analysis_unavailable"
    assert attempt.failure_reason == "scheduler_busy"
    assert attempt.evidence_refs == ["memory:busy-test"]
    assert attempt.execution_cycle_id == 90


def test_turn_linked_uncertainty_is_not_blocked_by_six_hour_background_age(monkeypatch, tmp_path):
    monkeypatch.setattr("cognition.resolution_engine.MIN_AGE_TO_RESOLVE_HOURS", 6.0)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    user_source = workspace.record_uncertainty(
        source_type="user_exchange:methodological uncertainty",
        source_module="semantic_extractor", source_ref="fresh-turn-source",
        turn_id="fresh-turn", question="What remains uncertain from this exchange?",
        salience=0.4,
    )
    autonomous = workspace.record_uncertainty(
        source_type="decision_reasoning_limit", source_module="intention_reasoner",
        source_ref="fresh-autonomous-source", question="What remains uncertain internally?",
        salience=0.99,
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(workspace=workspace)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._save = lambda: None
    selected = []

    def gather(question):
        selected.append(question.source_ref)
        return []

    engine._gather_evidence = gather

    assert engine._attempt_workspace_uncertainty(6) is True
    state = workspace.get_state()
    by_id = {item["uncertainty_id"]: item for item in state.uncertainty_sources}
    assert selected == ["fresh-turn-source"]
    assert by_id[user_source["uncertainty_id"]]["investigation_attempts"][-1]["outcome"] == "no_evidence"
    assert "investigation_attempts" not in by_id[autonomous["uncertainty_id"]]


def test_workspace_source_class_fairness_prevents_reasoner_queue_starvation(monkeypatch, tmp_path):
    monkeypatch.setattr("cognition.resolution_engine.MIN_AGE_TO_RESOLVE_HOURS", 0.0)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    for index in range(5):
        workspace.record_uncertainty(
            source_type="decision_reasoning_limit", source_module="intention_reasoner",
            source_ref=f"reasoner-{index}",
            question=f"What reasoning limit {index} remains?", salience=0.9,
        )
    workspace.record_uncertainty(
        source_type="user_exchange:conceptual uncertainty",
        source_module="semantic_extractor", source_ref="user-source",
        turn_id="user-turn", question="What did the user leave uncertain?", salience=0.4,
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(workspace=workspace)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._save = lambda: None
    selected = []

    def gather(question):
        selected.append(bool(question.turn_id))
        return []

    engine._gather_evidence = gather
    assert engine._attempt_workspace_uncertainty(15) is True
    assert engine._attempt_workspace_uncertainty(30) is True

    assert selected == [True, False]


def test_new_turn_linked_source_is_examined_on_next_slow_cycle(monkeypatch, tmp_path):
    monkeypatch.setattr("cognition.resolution_engine.RESOLVE_EVERY_N", 5)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    source = workspace.record_uncertainty(
        source_type="user_exchange:uncertainty",
        source_module="semantic_extractor", source_ref="turn-next-cycle",
        turn_id="turn-next-cycle", question="What remains unresolved from this exchange?",
        salience=0.6,
    )
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(workspace=workspace)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._save = lambda: None
    engine._gather_evidence = lambda _question: []

    # Cycle 31 is outside the normal five-cycle cadence. A new user-linked
    # source must be investigated immediately, then not retried on cycle 32
    # merely because the source correctly remains open.
    engine.tick(31)
    record = next(
        item for item in workspace.get_state().uncertainty_sources
        if item["uncertainty_id"] == source["uncertainty_id"]
    )
    assert record["status"] == "open"
    assert len(record["investigation_attempts"]) == 1
    assert record["investigation_attempts"][0]["slow_cycle"] == 31

    engine.tick(32)
    record = next(
        item for item in workspace.get_state().uncertainty_sources
        if item["uncertainty_id"] == source["uncertainty_id"]
    )
    assert len(record["investigation_attempts"]) == 1


def test_expedited_turn_source_is_not_displaced_by_recent_autonomous_service(
    monkeypatch, tmp_path,
):
    monkeypatch.setattr("cognition.resolution_engine.RESOLVE_EVERY_N", 5)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    user_source = workspace.record_uncertainty(
        source_type="user_exchange:uncertainty",
        source_module="semantic_extractor", source_ref="source-turn-priority",
        turn_id="source-turn-priority", question="What remains unresolved from this exchange?",
        salience=0.4,
    )
    autonomous = workspace.record_uncertainty(
        source_type="decision_reasoning_limit", source_module="intention_reasoner",
        source_ref="recent-autonomous-service",
        question="What reasoning limit remains unresolved?", salience=0.99,
    )
    # Model a previously served autonomous lane. General lane fairness would
    # choose the user source next, but any newer autonomous receipt currently
    # wins the timestamp ordering and consumes the expedited tick instead.
    auto_record = next(
        item for item in workspace._state.uncertainty_sources
        if item["uncertainty_id"] == autonomous["uncertainty_id"]
    )
    auto_record["investigation_attempts"] = [{
        "attempt_id": "resolution:prior-autonomous",
        "timestamp": __import__("time").time(),
        "slow_cycle": 30,
        "outcome": "insufficient",
    }]

    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace(workspace=workspace)
    engine._state = ResolutionState()
    engine._lock = __import__("threading").RLock()
    engine._save = lambda: None
    selected = []
    engine._gather_evidence = lambda question: selected.append(question.source_ref) or []

    engine.tick(31)

    state = workspace.get_state()
    by_id = {item["uncertainty_id"]: item for item in state.uncertainty_sources}
    assert selected == ["source-turn-priority"]
    assert len(by_id[user_source["uncertainty_id"]]["investigation_attempts"]) == 1
    assert len(by_id[autonomous["uncertainty_id"]]["investigation_attempts"]) == 1


def test_workspace_resolution_provider_call_keeps_parent_turn_and_cycle(monkeypatch):
    from core import llm_scheduler as scheduler_module
    from core.turn_execution_context import current_turn_id
    from managers.llm_manager import (
        current_llm_call_cycle_id,
        current_llm_call_execution_id,
        current_llm_call_operation,
        current_llm_call_origin,
        current_llm_call_role,
    )

    class OpenSlot:
        def __enter__(self):
            return True

        def __exit__(self, *_args):
            return False

    class Scheduler:
        def sync_slot(self, **kwargs):
            assert kwargs["caller"] == "resolution_engine"
            return OpenSlot()

    observed = {}

    class LLMAdapter:
        def get_response(self, **kwargs):
            observed.update({
                "turn_id": current_turn_id.get(),
                "role": current_llm_call_role.get(),
                "origin": current_llm_call_origin.get(),
                "execution_id": current_llm_call_execution_id.get(),
                "cycle_id": current_llm_call_cycle_id.get(),
                "operation": current_llm_call_operation.get(),
                "audit_origin": kwargs.get("_audit_origin"),
                "audit_execution_id": kwargs.get("_audit_execution_id"),
                "audit_cycle_id": kwargs.get("_audit_cycle_id"),
                "audit_operation": kwargs.get("_audit_operation"),
                "max_tokens": kwargs.get("max_tokens"),
                "messages": kwargs.get("messages"),
            })
            return '{"resolution_status":"resolved",' \
                '"conclusion":"Supported","confidence":0.8,' \
                '"supporting_evidence_refs":["memory:71"]}'

    class AI:
        llm = LLMAdapter()

        def get_response(self, **_kwargs):
            raise AssertionError("production outer user-input contract must not be used")

    monkeypatch.setattr(scheduler_module, "llm_scheduler", Scheduler())
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._ai = AI()
    attempt = engine._resolve_with_llm(
        SimpleNamespace(
            text="What remains uncertain?", linked_concept="uncertainty",
            uncertainty_id="uncertainty:test", turn_id="source-turn-88",
            source_evidence="I do not know whether the prior explanation was supported.",
        ),
        [{"reference": "memory:71", "source": "memory", "content": "Evidence"}],
        88,
    )

    assert attempt is not None and attempt.outcome == "resolved"
    assert {key: value for key, value in observed.items() if key != "messages"} == {
        "turn_id": "source-turn-88",
        "role": "background",
        "origin": "cognition.resolution_engine._resolve_with_llm",
        "execution_id": "uncertainty:test",
        "cycle_id": "88",
        "operation": "workspace_uncertainty_resolution",
        "audit_origin": "cognition.resolution_engine._resolve_with_llm",
        "audit_execution_id": "uncertainty:test",
        "audit_cycle_id": "88",
        "audit_operation": "workspace_uncertainty_resolution",
        "max_tokens": 320,
    }
    assert len(observed["messages"]) == 1
    assert observed["messages"][0]["role"] == "user"
    assert "What remains uncertain?" in observed["messages"][0]["content"]
    assert "I do not know whether the prior explanation was supported." in observed["messages"][0]["content"]
    assert "it is not evidence that any proposed answer is true" in observed["messages"][0]["content"]
    assert current_turn_id.get() == ""
    assert current_llm_call_role.get() == ""
    assert current_llm_call_origin.get() == ""
    assert current_llm_call_execution_id.get() == ""
    assert current_llm_call_cycle_id.get() == ""
    assert current_llm_call_operation.get() == ""


def test_resolution_engine_uses_five_slow_cycle_cadence_and_alternates_lanes(monkeypatch):
    from cognition import resolution_engine as module

    monkeypatch.setattr(module, "RESOLVE_EVERY_N", 5)
    engine = ResolutionEngine.__new__(ResolutionEngine)
    engine._o = SimpleNamespace()
    calls = []
    engine._attempt_resolution = lambda cycle: calls.append((cycle, "thought_stream")) or False
    engine._attempt_workspace_uncertainty = lambda cycle: calls.append((cycle, "workspace")) or True

    engine.tick(4)
    assert calls == []
    engine.tick(5)
    assert calls == [(5, "thought_stream"), (5, "workspace")]
    engine.tick(10)
    assert calls[-1] == (10, "workspace")
