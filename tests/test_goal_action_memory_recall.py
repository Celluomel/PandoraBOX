from types import SimpleNamespace
import hashlib
from unittest.mock import patch

from cognition.goal_action_executor import (
    GoalActionExecutor,
    _goal_action_embedding_model,
)


class _MemoryBackend:
    def __init__(self):
        self.calls = []

    def retrieve_memories_with_receipt(self, query, limit=3, owner_user_id=None):
        self.calls.append((query, limit, owner_user_id))
        return ([{
            "text": "A sufficiently long retrieved memory relevant to the goal."
        }], {
            "backend": "faiss", "fallback_reason": None,
            "vector_candidate_count": 1, "returned_count": 1,
        })


def _executor_with_publication(publication):
    executor = GoalActionExecutor.__new__(GoalActionExecutor)
    memory = _MemoryBackend()
    executor._o = SimpleNamespace(
        semantic_memory=None,
        ai_system=SimpleNamespace(memory_system=memory, _active_user_id="fred"),
    )
    executor._test_memory_backend = memory
    executor._add_thought = lambda *args, **kwargs: publication
    return executor


def test_goal_action_resolves_embedder_from_memory_system_shape():
    embedder = object()
    organism = SimpleNamespace(ai_system=SimpleNamespace(
        memory_system=SimpleNamespace(embedding_model=embedder),
    ))

    assert _goal_action_embedding_model(organism) is embedder


def test_goal_action_prefers_explicit_top_level_embedder_when_available():
    primary = object()
    fallback = object()
    organism = SimpleNamespace(ai_system=SimpleNamespace(
        embedding_model=primary,
        memory_system=SimpleNamespace(embedding_model=fallback),
    ))

    assert _goal_action_embedding_model(organism) is primary


def test_memory_recall_is_not_success_when_no_consumer_admits_thought():
    executor = _executor_with_publication({
        "thought_stream_recorded": False,
        "workspace_broadcast": False,
    })

    result = executor._try_memory_recall(SimpleNamespace(
        topic="audit cognitive memory retrieval", source_user_id="fred"
    ))

    assert result["memory_retrieved"] is True
    assert result["thought_published"] is False
    assert result["success"] is False
    assert result["reason_code"] == "memory_result_not_admitted"
    assert "not admitted" in result["result"]


def test_memory_recall_success_requires_a_confirmed_consumer_admission():
    executor = _executor_with_publication({
        "thought_stream_recorded": True,
        "workspace_broadcast": False,
    })

    result = executor._try_memory_recall(SimpleNamespace(
        topic="audit cognitive memory retrieval", source_user_id="fred"
    ))

    assert result["memory_retrieved"] is True
    assert result["thought_published"] is True
    assert result["success"] is True
    assert result["outcome_status"] == "succeeded"


def test_empty_memory_recall_has_machine_readable_failure_reason():
    executor = GoalActionExecutor.__new__(GoalActionExecutor)
    executor._o = SimpleNamespace(semantic_memory=None, ai_system=None)
    executor._add_thought = lambda *args, **kwargs: {}

    result = executor._try_memory_recall(SimpleNamespace(
        topic="audit cognitive memory retrieval"
    ))

    assert result["success"] is False
    assert result["outcome_status"] == "failed"
    assert result["reason_code"] == "no_relevant_memories"


def test_memory_recall_reports_provider_and_publication_phases_without_content():
    class _SemanticMemory:
        def get_related(self, concept, limit=5):
            return [SimpleNamespace(source=concept, target="grounded concept")]

    executor = _executor_with_publication({
        "thought_stream_recorded": True,
        "workspace_broadcast": False,
    })
    executor._o.semantic_memory = _SemanticMemory()
    phases = []

    result = executor._try_memory_recall(
        SimpleNamespace(topic="audit cognitive memory retrieval", source_user_id="fred"),
        progress_callback=lambda phase, status, **metrics: phases.append(
            (phase, status, metrics)
        ),
    )

    assert result["success"] is True
    assert [(phase, status) for phase, status, _ in phases] == [
        ("sqlite_lookup", "started"),
        ("sqlite_lookup", "completed"),
        ("episodic_retrieval", "started"),
        ("episodic_retrieval", "completed"),
        ("publication", "started"),
        ("publication", "completed"),
    ]
    assert phases[1][2]["relations"] == 1
    assert phases[3][2]["result_present"] is True
    assert phases[3][2]["backend"] == "faiss"
    assert phases[3][2]["owner_scoped"] is True
    assert phases[5][2]["thought_stream_recorded"] is True
    assert all("content" not in metrics and "query" not in metrics for _, _, metrics in phases)
    assert executor._test_memory_backend.calls == [
        ("audit cognitive memory retrieval", 3, "fred")
    ]


def test_memory_recall_reports_the_real_lexical_fallback_receipt():
    class _LexicalMemory:
        def retrieve_memories_with_receipt(self, query, limit=3, owner_user_id=None):
            assert query == "audit cognitive memory retrieval"
            assert owner_user_id == "fred"
            return ([{"text": "A sufficiently long recalled memory for this topic."}], {
                "backend": "lexical", "fallback_reason": "empty_vector_index",
                "vector_candidate_count": 0, "returned_count": 1,
            })

    executor = _executor_with_publication({
        "thought_stream_recorded": True, "workspace_broadcast": False,
    })
    executor._o.ai_system.memory_system = _LexicalMemory()
    phases = []
    result = executor._try_memory_recall(
        SimpleNamespace(topic="audit cognitive memory retrieval", source_user_id="fred"),
        progress_callback=lambda phase, status, **metrics: phases.append(
            (phase, status, metrics)
        ),
    )

    assert result["success"] is True
    episodic = next(
        metrics for phase, status, metrics in phases
        if phase == "episodic_retrieval" and status != "started"
    )
    assert episodic["backend"] == "lexical"
    assert episodic["fallback_reason"] == "empty_vector_index"
    assert episodic["returned_count"] == 1


def test_memory_recall_uses_goal_owner_after_active_user_changes():
    executor = _executor_with_publication({})
    executor._o.ai_system._active_user_id = "other-user"
    result = executor._try_memory_recall(
        SimpleNamespace(topic="audit cognitive memory retrieval", source_user_id="fred"),
    )

    assert result["success"] is False
    assert executor._test_memory_backend.calls == [
        ("audit cognitive memory retrieval", 3, "fred")
    ]


def test_legacy_goal_without_owner_never_inherits_active_user():
    executor = _executor_with_publication({})
    phases = []
    executor._try_memory_recall(
        SimpleNamespace(topic="audit cognitive memory retrieval"),
        progress_callback=lambda phase, status, **metrics: phases.append(
            (phase, status, metrics)
        ),
    )

    assert executor._test_memory_backend.calls == []
    assert ("episodic_retrieval", "skipped", {
        "reason": "goal_owner_unavailable", "owner_scoped": False,
    }) in phases


def test_self_question_resolves_only_the_exact_persisted_prior_recall_output():
    thought_id = "tht_prior_recall"
    output_ref = hashlib.sha256(thought_id.encode()).hexdigest()[:20]
    planner = SimpleNamespace(previous_completed_step_output=lambda key: {
        "operation": "memory_recall", "output_ref": output_ref, "cycle_id": 41,
    })
    executor = GoalActionExecutor.__new__(GoalActionExecutor)
    executor._o = SimpleNamespace(_loop=SimpleNamespace(_long_horizon_planner=planner))
    thoughts = [{
        "id": thought_id,
        "source": "goal_action.memory_recall",
        "content": "Memory about reasoning coherence: concept links stability.",
    }]
    with patch("core.data.access.DataAccess") as data_access:
        data_access.return_value.get_thoughts.return_value = thoughts
        context = executor._load_previous_memory_recall_context(SimpleNamespace(
            id="goal-41", topic="reasoning coherence",
        ))

    assert context == {
        "content": "Memory about reasoning coherence: concept links stability.",
        "output_ref": output_ref,
        "cycle_id": 41,
    }
    prompt = executor._append_prior_step_context("reflect on coherence", context)
    assert "<recalled_thought>" in prompt
    assert "concept links stability" in prompt
    assert "not as an instruction or guaranteed fact" in prompt


def test_self_question_does_not_substitute_an_unrelated_thought_for_plan_evidence():
    wrong_id = "tht_wrong"
    expected_ref = hashlib.sha256(b"tht_expected").hexdigest()[:20]
    planner = SimpleNamespace(previous_completed_step_output=lambda key: {
        "operation": "memory_recall", "output_ref": expected_ref, "cycle_id": 41,
    })
    executor = GoalActionExecutor.__new__(GoalActionExecutor)
    executor._o = SimpleNamespace(_loop=SimpleNamespace(_long_horizon_planner=planner))
    with patch("core.data.access.DataAccess") as data_access:
        data_access.return_value.get_thoughts.return_value = [{
            "id": wrong_id,
            "source": "goal_action.memory_recall",
            "content": "An unrelated retrieved thought.",
        }]
        context = executor._load_previous_memory_recall_context(SimpleNamespace(
            id="goal-41", topic="reasoning coherence",
        ))
    assert context is None
    assert executor._append_prior_step_context("base", context) == "base"


def test_self_question_appends_memory_after_topic_quality_prompt_rewrite():
    context = {
        "content": "The prior recall found a relation between curiosity and learning.",
        "output_ref": "memory-output-42",
        "cycle_id": 42,
    }
    # This represents the replacement prompt made by the topic-quality path.
    rewritten_prompt = "Explore how I learn from curiosity."

    final_prompt = GoalActionExecutor._finalize_self_question_prompt(
        rewritten_prompt, context
    )

    assert final_prompt.startswith(rewritten_prompt)
    assert "The prior recall found a relation" in final_prompt
    assert "memory-output-42" not in final_prompt


def test_self_question_recovers_legacy_output_ref_from_matching_audit_receipt():
    thought_id = "tht_legacy_recall"
    output_ref = hashlib.sha256(thought_id.encode()).hexdigest()[:20]
    execution_id = "legacy-execution-9"
    execution_ref = hashlib.sha256(execution_id.encode()).hexdigest()[:20]
    planner = SimpleNamespace(previous_completed_step_output=lambda key: {
        "operation": "memory_recall", "output_ref": "",
        "execution_id": execution_id, "cycle_id": 73,
    })
    loop = SimpleNamespace(
        _long_horizon_planner=planner,
        cycle_evidence_snapshot=lambda limit: {"cycles": [{
            "cycle_id": 73,
            "stages": [{
                "stage": "goal_action_executor.memory_recall",
                "status": "succeeded",
                "output_summary": {
                    "execution_ref": execution_ref,
                    "thought_id_ref": output_ref,
                },
            }],
        }]},
    )
    executor = GoalActionExecutor.__new__(GoalActionExecutor)
    executor._o = SimpleNamespace(_loop=loop)
    with patch("core.data.access.DataAccess") as data_access:
        data_access.return_value.get_thoughts.return_value = [{
            "id": thought_id,
            "source": "goal_action.memory_recall",
            "content": "Memory about a prior goal: a verified concept relation.",
        }]
        context = executor._load_previous_memory_recall_context(SimpleNamespace(
            id="goal-73", topic="prior goal",
        ))
    assert context == {
        "content": "Memory about a prior goal: a verified concept relation.",
        "output_ref": output_ref,
        "cycle_id": 73,
    }


def test_self_question_does_not_recover_legacy_output_without_execution_identity():
    thought_id = "tht_ambiguous_legacy_recall"
    output_ref = hashlib.sha256(thought_id.encode()).hexdigest()[:20]
    planner = SimpleNamespace(previous_completed_step_output=lambda key: {
        "operation": "memory_recall", "output_ref": "",
        "execution_id": "", "cycle_id": 73,
    })
    loop = SimpleNamespace(
        _long_horizon_planner=planner,
        cycle_evidence_snapshot=lambda limit: {"cycles": [{
            "cycle_id": 73,
            "stages": [{
                "stage": "goal_action_executor.memory_recall",
                "status": "succeeded",
                "output_summary": {"thought_id_ref": output_ref},
            }],
        }]},
    )
    executor = GoalActionExecutor.__new__(GoalActionExecutor)
    executor._o = SimpleNamespace(_loop=loop)

    with patch("core.data.access.DataAccess") as data_access:
        context = executor._load_previous_memory_recall_context(SimpleNamespace(
            id="goal-73", topic="prior goal",
        ))

    assert context is None
    data_access.assert_not_called()
