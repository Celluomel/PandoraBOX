import ast
from concurrent.futures import ThreadPoolExecutor
import inspect
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from cognition.research_mcp import search_providers, web_agent
from cognition.persona_bridge import (
    PersonaBridge,
    _research_policy_skip_status,
    _research_decision_reason,
    _verified_adjacent_dialogue_suppresses_search,
    _required_research_preempts_prompt_source_route,
    _arbitrate_external_research_against_affect_routes,
)
from cognition.turn_context_evidence import audit_safe_turn_summary
from cognition.profile_flow import (
    _SEMANTIC_TURN_KIND_EXAMPLES,
    _semantic_turn_kind_route,
)


def _bridge(classifier):
    bridge = object.__new__(PersonaBridge)
    bridge._external_llm_fn = classifier
    bridge._system = None
    return bridge


def test_external_research_semantic_act_preempts_generic_affect_routes():
    decision = _arbitrate_external_research_against_affect_routes(
        {"status": "classified", "kind": "external_research_required"},
        social_affect_status_query=True,
        historical_affect_followup_query=True,
    )

    assert decision["external_research_selected"] is True
    assert decision["generic_affect_routes_preempted"] is True
    assert decision["social_affect_status_query"] is False
    assert decision["historical_affect_followup_query"] is False
    assert decision["reason_code"] == "external_research_precedence"


def test_non_research_semantic_act_preserves_social_affect_route():
    decision = _arbitrate_external_research_against_affect_routes(
        {"status": "classified", "kind": "social"},
        social_affect_status_query=True,
        historical_affect_followup_query=True,
    )

    assert decision["external_research_selected"] is False
    assert decision["generic_affect_routes_preempted"] is False
    assert decision["social_affect_status_query"] is True
    assert decision["historical_affect_followup_query"] is True
    assert decision["reason_code"] == "no_external_research_conflict"


def test_specific_affect_evidence_route_survives_research_conflict():
    decision = _arbitrate_external_research_against_affect_routes(
        {"status": "classified", "kind": "external_research_required"},
        social_affect_status_query=True,
        affect_self_evidence_query=True,
    )

    assert decision["external_research_selected"] is True
    assert decision["specific_affect_route_preserved"] is True
    assert decision["generic_affect_routes_preempted"] is False
    assert decision["social_affect_status_query"] is True
    assert decision["reason_code"] == "specific_affect_route_preserved"


def test_stream_resolves_semantic_research_precedence_before_prompt_routes():
    source = Path(inspect.getsourcefile(PersonaBridge)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    persona_bridge = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    stream_impl = next(
        node for node in persona_bridge.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_stream_with_full_lifecycle"
    )
    precedence_calls = [
        node for node in ast.walk(stream_impl)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_arbitrate_external_research_against_affect_routes"
    ]
    assert len(precedence_calls) == 1
    call = precedence_calls[0]
    assert any(
        keyword.arg == "social_affect_status_query"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "_social_affect_status_query"
        for keyword in call.keywords
    )
    assert any(
        keyword.arg == "affect_self_evidence_query"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "_affect_self_evidence_query"
        for keyword in call.keywords
    )
    later_route_consumers = [
        node for node in ast.walk(stream_impl)
        if isinstance(node, ast.Name)
        and node.id in {"_social_affect_status_query", "_affect_historical_followup_query"}
        and isinstance(node.ctx, ast.Load)
        and node.lineno > call.lineno
    ]
    assert later_route_consumers


def test_prompt_builder_uses_passed_semantic_turn_kind_without_caller_local():
    source = Path(inspect.getsourcefile(PersonaBridge)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    persona_bridge = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    function = next(
        node for node in persona_bridge.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_build_prompt_and_cache"
    )
    assert "semantic_turn_kind" in {
        argument.arg for argument in function.args.args
    }
    assert "semantic_user_source_selected" in {
        argument.arg for argument in function.args.args
    }
    assert not any(
        isinstance(node, ast.Name) and node.id == "_memory_profile_intent"
        for node in ast.walk(function)
    )
    calls = [
        node for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_llm_should_search"
    ]
    assert len(calls) == 2
    assert all(
        any(
            keyword.arg == "semantic_user_source_selected"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "semantic_user_source_selected"
            for keyword in call.keywords
        )
        for call in calls
    )
    assert all(
        any(
            keyword.arg == "semantic_turn_kind"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "semantic_turn_kind"
            for keyword in call.keywords
        )
        for call in calls
    )
    assert all(
        any(
            keyword.arg == "assistant_self_profile_query"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "assistant_self_profile_query"
            for keyword in call.keywords
        )
        for call in calls
    )
    assert all(
        any(
            keyword.arg == "continuing_commitment_candidate"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "continuing_commitment_candidate"
            for keyword in call.keywords
        )
        for call in calls
    )
    assert all(
        any(
            keyword.arg == "resolved_contextual_dialogue_selection"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "resolved_contextual_dialogue_selection"
            for keyword in call.keywords
        )
        for call in calls
    )
    research_receipts = [
        node for node in ast.walk(function)
        if isinstance(node, ast.Dict)
        and any(
            isinstance(key, ast.Constant)
            and key.value == "type"
            and isinstance(value, ast.Constant)
            and value.value == "research_decision_receipt"
            for key, value in zip(node.keys, node.values)
        )
    ]
    assert len(research_receipts) == 2
    assert all(
        any(
            isinstance(key, ast.Constant)
            and key.value == "resolved_contextual_dialogue_selection"
            and isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "bool"
            for key, value in zip(receipt.keys, receipt.values)
        )
        for receipt in research_receipts
    )
    stream_impl = next(
        node for node in persona_bridge.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_stream_with_full_lifecycle"
    )
    assert any(
        keyword.arg == "resolved_contextual_dialogue_selection"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "_contextual_selection_active"
        for node in ast.walk(stream_impl)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
    )
    assert all(
        any(
            keyword.arg == "focus_dialogue_generation"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "focus_dialogue_generation"
            for keyword in call.keywords
        )
        for call in calls
    )
    assert all(
        any(
            keyword.arg == "current_cognitive_focus_intent"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "current_cognitive_focus_intent"
            for keyword in call.keywords
        )
        for call in calls
    )
    policy_skip = next(
        node for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_research_policy_skip_status"
    )
    assert any(
        keyword.arg == "voice_mode"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "voice_mode"
        for keyword in policy_skip.keywords
    )
    prompt_worker_partial = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "partial"
        and any(
            isinstance(argument, ast.Name)
            and argument.id == "_run_prompt_context_worker"
            for argument in node.args
        )
    )
    assert any(
        keyword.arg == "voice_mode"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "voice_mode"
        for keyword in prompt_worker_partial.keywords
    )
    assert any(
        keyword.arg == "semantic_user_source_selected"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "_semantic_user_source_selected"
        for keyword in prompt_worker_partial.keywords
    )
    timing_markers = [
        node for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_record_turn_stage"
        and len(node.args) >= 2
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "research_judge"
        and isinstance(node.args[1], ast.Constant)
    ]
    starts = [node for node in timing_markers if node.args[1].value == "started"]
    completions = [node for node in timing_markers if node.args[1].value == "completed"]
    assert len(starts) == len(completions) == len(calls)
    for call in calls:
        assert any(
            start.lineno < call.lineno < completion.lineno
            for start in starts for completion in completions
        )


def test_research_dialogue_context_uses_explicit_dialogue_scope():
    class Manager:
        history = [{"role": "user", "content": "human-only conversation detail"}]

        def generate_stream(self, *_args, **_kwargs):
            yield "unused"

    bridge = _bridge(None)
    manager = Manager()
    bridge._llm_stream_fn = manager.generate_stream

    peer_history = [
        {"role": "user", "content": "peer asks about a paper"},
        {"role": "assistant", "content": "peer discusses a specific journal"},
    ]
    excerpt = bridge._recent_dialogue_excerpt(
        history=peer_history,
        fallback_to_manager=False,
    )
    assert "peer asks about a paper" in excerpt
    assert "specific journal" in excerpt
    assert "human-only conversation detail" not in excerpt
    assert bridge._recent_dialogue_excerpt(history=[], fallback_to_manager=False) == ""
    assert "human-only conversation detail" in bridge._recent_dialogue_excerpt()

    source = Path(inspect.getsourcefile(PersonaBridge)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    prompt_builder = next(
        node for node in next(
            item for item in tree.body
            if isinstance(item, ast.ClassDef) and item.name == "PersonaBridge"
        ).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_build_prompt_and_cache"
    )
    search_context_call = next(
        node for node in ast.walk(prompt_builder)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_recent_dialogue_excerpt"
        and any(keyword.arg == "fallback_to_manager" for keyword in node.keywords)
    )
    assert any(
        keyword.arg == "history"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "conversation_history"
        for keyword in search_context_call.keywords
    )


def test_short_status_update_is_decided_semantically_without_keyword_gate():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "NO")

    assert bridge._llm_should_search("restarted") is False
    assert len(calls) == 1
    assert "keyword lists" in calls[0][0][1]


def test_explicit_short_research_request_reaches_classifier():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "YES")

    assert bridge._llm_should_search("Find papers") is True
    assert len(calls) == 1


def test_research_decision_distinguishes_required_sources_from_advisory_search():
    calls = []

    def classifier(prompt, system, **kwargs):
        calls.append((prompt, system, kwargs))
        return "REQUIRED"

    bridge = _bridge(classifier)
    details = {}
    assert bridge._llm_should_search(
        "What are the latest findings?", decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
    ) is True
    assert details["category"] == "required"
    assert details["sources_required"] is True
    assert details["source_requirement_corroborated"] is True
    assert len(calls) == 1

    details = {}
    bridge._external_llm_fn = lambda *args, **kwargs: "ADVISORY"
    assert bridge._llm_should_search(
        "Explain the general history of the topic.", decision_details=details,
    ) is True
    assert details["category"] == "advisory"
    assert details["sources_required"] is False


def test_semantic_external_evidence_route_requires_sources_without_second_llm_call():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "NO")
    details = {}

    assert bridge._llm_should_search(
        "Quelles sont les nouvelles en France aujourd’hui ?",
        always_eligible_topics=True,
        activity_receipts=[],
        decision_details=details,
        continuing_commitment_candidate=True,
        semantic_turn_kind={
            "status": "classified", "kind": "external_research_required",
            "source": "cross_lingual_semantic_centroid",
            "similarity": 0.81, "margin": 0.12,
        },
    ) is True
    assert details["category"] == "required"
    assert details["sources_required"] is True
    assert details["source_requirement_corroborated"] is True
    assert details["semantic_judge_called"] is False
    assert details["continuing_commitment_candidate"] is True
    assert details["reason"] == "semantic_external_evidence_required"
    assert calls == []


def test_computation_semantic_prototypes_are_cross_lingual_and_not_a_phrase_gate():
    examples = _SEMANTIC_TURN_KIND_EXAMPLES["computation"]
    assert len(examples) >= 12
    assert any("Calculate" in example for example in examples)
    assert any("Combien" in example for example in examples)
    assert any("Cuánto" in example for example in examples)
    assert any("Berechne" in example for example in examples)

    routed = _semantic_turn_kind_route({
        "computation": 0.77,
        "retrieval": 0.59,
        "topic": 0.58,
    }, embedding_space="nomic_v1.5")
    assert routed["status"] == "classified"
    assert routed["kind"] == "computation"
    assert routed["source"] == "cross_lingual_semantic_centroid"

    ambiguous = _semantic_turn_kind_route({
        "computation": 0.66,
        "retrieval": 0.65,
        "topic": 0.60,
    }, embedding_space="nomic_v1.5")
    assert ambiguous["status"] == "uncertain"


def test_named_detail_recall_is_semantically_distinct_from_asking_for_a_new_name():
    examples = _SEMANTIC_TURN_KIND_EXAMPLES["retrieval"]
    assert "What name did I give my plant?" in examples
    assert "Quel nom ai-je donné à ma plante ?" in examples

    # Scores are the observed Nomic v1.5 centroid outputs after adding the two
    # prototypes. The route still uses the shared semantic margin contract.
    english_recall = _semantic_turn_kind_route({
        "retrieval": 0.6596,
        "follow_up": 0.6323,
        "topic": 0.5963,
    }, embedding_space="nomic_v1.5")
    assert english_recall["status"] == "classified"
    assert english_recall["kind"] == "retrieval"

    english_suggestion = _semantic_turn_kind_route({
        "retrieval": 0.6177,
        "follow_up": 0.6104,
        "delegated_choice": 0.6105,
    }, embedding_space="nomic_v1.5")
    assert english_suggestion["status"] == "uncertain"

    french_recall = _semantic_turn_kind_route({
        "retrieval": 0.7147,
        "follow_up": 0.6927,
        "topic": 0.6400,
    }, embedding_space="nomic_v1.5")
    assert french_recall["status"] == "classified"
    assert french_recall["kind"] == "retrieval"

    french_suggestion = _semantic_turn_kind_route({
        "follow_up": 0.7065,
        "retrieval": 0.7033,
        "delegated_choice": 0.6610,
    }, embedding_space="nomic_v1.5")
    assert french_suggestion["status"] == "uncertain"


def test_resolved_computation_skips_search_judge_but_external_research_keeps_priority():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "NO")
    details = {}

    assert bridge._llm_should_search(
        "What is 17 times 19?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={
            "status": "classified", "kind": "computation",
            "source": "cross_lingual_semantic_centroid",
            "top_similarity": 0.77, "margin": 0.18,
        },
    ) is False
    assert details["semantic_judge_called"] is False
    assert details["reason"] == "semantic_computation_no_external_search"
    assert calls == []

    details = {}
    assert bridge._llm_should_search(
        "What are today's headlines in France?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={
            "status": "classified", "kind": "external_research_required",
            "source": "cross_lingual_semantic_centroid",
            "top_similarity": 0.80, "margin": 0.12,
        },
    ) is True
    assert details["sources_required"] is True
    assert details["semantic_judge_called"] is False
    assert details["reason"] == "semantic_external_evidence_required"
    assert calls == []


def test_uncertain_computation_candidate_still_uses_semantic_research_judge():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "NO")
    details = {}

    assert bridge._llm_should_search(
        "Was ist 125 mal 72?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={
            "status": "uncertain", "kind": "uncertain",
            "top_kind": "computation", "top_similarity": 0.65,
            "margin": 0.01, "source": "cross_lingual_semantic_centroid",
        },
    ) is False
    assert len(calls) == 1
    assert details["semantic_judge_called"] is True
    assert details["reason"] == "semantic_judge"


def test_semantic_continuing_commitment_skips_research_judge_for_uncertain_instruction():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "ADVISORY")
    details = {}

    assert bridge._llm_should_search(
        "Merci. Dis-moi simplement si tu es prête à continuer l’audit.",
        always_eligible_topics=True,
        decision_details=details,
        continuing_commitment_candidate=True,
        semantic_turn_kind={
            "status": "uncertain", "kind": "uncertain",
            "top_kind": "instruction", "top_similarity": 0.7536,
            "margin": 0.0084, "source": "cross_lingual_semantic_centroid",
        },
    ) is False
    assert calls == []
    assert details["category"] == "none"
    assert details["semantic_judge_called"] is False
    assert details["continuing_commitment_candidate"] is True
    assert details["reason"] == "semantic_continuing_commitment_no_external_search"


def test_external_evidence_act_is_a_semantic_prototype_not_a_phrase_rule():
    examples = _SEMANTIC_TURN_KIND_EXAMPLES["external_research_required"]
    assert len(examples) >= 5
    assert any("aujourd’hui" in example for example in examples)
    assert any("today" in example for example in examples)
    assert any("noticias" in example for example in examples)
    assert any("Nachrichten" in example for example in examples)

    routed = _semantic_turn_kind_route({
        "external_research_required": 0.81,
        "topic": 0.67,
        "instruction": 0.61,
    }, embedding_space="nomic_v1.5")
    assert routed["status"] == "classified"
    assert routed["kind"] == "external_research_required"
    assert routed["source"] == "cross_lingual_semantic_centroid"

    ambiguous = _semantic_turn_kind_route({
        "external_research_required": 0.70,
        "topic": 0.69,
    }, embedding_space="nomic_v1.5")
    assert ambiguous["status"] == "uncertain"


def test_required_research_judgment_without_resolved_semantic_act_cannot_veto_answer():
    bridge = _bridge(lambda *args, **kwargs: "REQUIRED")
    details = {}

    assert bridge._llm_should_search(
        "I chose AMBER for this exercise. Please acknowledge it briefly.",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain", "top_kind": "instruction"},
    ) is True
    assert details["raw_category"] == "REQUIRED"
    assert details["category"] == "advisory"
    assert details["sources_required"] is False
    assert details["source_requirement_corroborated"] is False
    assert details["reason"] == "required_without_semantic_act_corroboration"


def test_resolved_social_or_history_act_cannot_be_promoted_to_required_sources():
    for kind in (
        "social", "retrieval", "self_report",
        "prior_answer_content_recall", "prior_answer_revision",
    ):
        details = {}
        calls = []
        bridge = _bridge(
            lambda *args, **kwargs: calls.append((args, kwargs)) or "REQUIRED"
        )
        assert bridge._llm_should_search(
            "Please acknowledge this conversation detail.",
            always_eligible_topics=True,
            activity_receipts=[{"query": "previous search", "sources": []}],
            decision_details=details,
            semantic_turn_kind={"status": "classified", "kind": kind},
        ) is False
        assert details["category"] == "none"
        assert details["sources_required"] is False
        assert details["reason"] == "upstream_semantic_act_no_external_search"
        assert calls == []

    details = {}
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append(args) or "REQUIRED")
    assert bridge._llm_should_search(
        "Please find recent papers.",
        decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "instruction"},
    ) is True
    assert details["category"] == "advisory"
    assert details["semantic_judge_called"] is True
    assert len(calls) == 1


def test_resolved_delegated_conversation_choice_skips_search_even_in_always_mode():
    calls = []
    details = {}
    bridge = _bridge(
        lambda *args, **kwargs: calls.append((args, kwargs)) or "ADVISORY"
    )

    result = bridge._llm_should_search(
        "Choose one concrete subject we could discuss together.",
        always_eligible_topics=True,
        activity_receipts=[{"query": "older research", "sources": []}],
        decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "delegated_choice"},
    )

    assert result is False
    assert details["category"] == "none"
    assert details["sources_required"] is False
    assert details["semantic_judge_called"] is False
    assert details["reason"] == "upstream_semantic_act_no_external_search"
    assert calls == []


def test_contextually_resolved_followup_skips_search_judge_but_explicit_research_wins():
    calls = []
    bridge = _bridge(
        lambda *args, **kwargs: calls.append((args, kwargs)) or "ADVISORY"
    )
    details = {}

    result = bridge._llm_should_search(
        "Why did you choose that one?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
        resolved_contextual_dialogue_selection=True,
    )

    assert result is False
    assert calls == []
    assert details["category"] == "none"
    assert details["sources_required"] is False
    assert details["semantic_judge_called"] is False
    assert details["resolved_contextual_dialogue_selection"] is True
    assert details["reason"] == "contextual_dialogue_selection_no_external_search"

    explicit_research_details = {}
    assert bridge._llm_should_search(
        "Find recent papers about that choice.",
        always_eligible_topics=True,
        decision_details=explicit_research_details,
        semantic_turn_kind={
            "status": "classified", "kind": "external_research_required",
        },
        resolved_contextual_dialogue_selection=True,
    ) is True
    assert explicit_research_details["reason"] == "semantic_external_evidence_required"
    assert explicit_research_details["semantic_judge_called"] is False
    assert calls == []


def test_resolved_assistant_self_profile_skips_redundant_search_judge():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "REQUIRED")
    details = {}

    assert bridge._llm_should_search(
        "In one short sentence, what are you called?",
        always_eligible_topics=True,
        activity_receipts=[{"query": "older research", "sources": []}],
        assistant_self_profile_query=True,
        decision_details=details,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
    ) is False
    assert calls == []
    assert details["category"] == "none"
    assert details["semantic_judge_called"] is False
    assert details["assistant_self_profile_query"] is True
    assert details["reason"] == "resolved_assistant_self_profile_no_external_search"


def test_current_focus_route_skips_external_search_judge_even_in_always_mode():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "REQUIRED")
    details = {}

    assert bridge._llm_should_search(
        "What is your current cognitive focus, and what recorded Workspace evidence supports it?",
        always_eligible_topics=True,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
        current_cognitive_focus_query=True,
        decision_details=details,
    ) is False
    assert calls == []
    assert details["category"] == "none"
    assert details["semantic_judge_called"] is False
    assert details["current_cognitive_focus_query"] is True
    assert details["reason"] == "semantic_current_focus_no_external_search"


def test_source_aware_focus_followup_skips_external_search_judge_in_always_mode():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "REQUIRED")
    details = {}

    assert bridge._llm_should_search(
        "What selection factors did the Workspace record for that focus?",
        always_eligible_topics=True,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
        focus_dialogue_generation=True,
        decision_details=details,
    ) is False
    assert calls == []
    assert details["category"] == "none"
    assert details["semantic_judge_called"] is False
    assert details["focus_dialogue_generation"] is True
    assert details["reason"] == "semantic_focus_dialogue_no_external_search"


def test_semantic_current_focus_intent_skips_search_even_when_direct_query_route_is_deferred():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "REQUIRED")
    details = {}

    assert bridge._llm_should_search(
        "What selection factors did the Workspace record for that focus?",
        always_eligible_topics=True,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
        current_cognitive_focus_query=False,
        current_cognitive_focus_intent=True,
        focus_dialogue_generation=False,
        decision_details=details,
    ) is False
    assert calls == []
    assert details["current_cognitive_focus_query"] is False
    assert details["current_cognitive_focus_intent"] is True
    assert details["reason"] == "semantic_current_focus_intent_no_external_search"


def test_research_judge_receives_recent_dialogue_as_context_not_as_new_request():
    calls = []

    def classifier(prompt, system, **kwargs):
        calls.append((prompt, system, kwargs))
        return "NO"

    bridge = _bridge(classifier)
    assert bridge._llm_should_search(
        "What did I say I was checking?",
        recent_dialogue=(
            "USER: I am checking whether you can keep context across turns.\n"
            "ASSISTANT: Yes, I can keep track of the conversation."
        ),
    ) is False
    prompt, system, _ = calls[0]
    assert "Current user message: What did I say I was checking?" in prompt
    assert "Recent conversation context (context only; current message controls)" in prompt
    assert "checking whether you can keep context across turns" in prompt
    assert "continuity checks" in system


def test_question_fragment_reaches_classifier():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "NO")

    assert bridge._llm_should_search("News?") is False
    assert len(calls) == 1


def test_internal_state_classifier_is_directed_to_use_runtime_evidence():
    calls = []

    def classifier(prompt, system, **kwargs):
        calls.append((prompt, system, kwargs))
        return "NO"

    bridge = _bridge(classifier)
    query = (
        "Quelles émotions fonctionnelles sont actives en toi maintenant? "
        "Décris-les selon les signaux internes disponibles."
    )

    assert bridge._llm_should_search(query) is False
    assert len(calls) == 1
    _, system, kwargs = calls[0]
    assert "assistant's live state" in system
    assert "keyword lists" in system
    assert kwargs["max_tokens"] >= 32
    assert kwargs["_allow_interactive_turn"] is True


def test_architecture_topic_can_still_request_new_external_papers():
    calls = []

    def classifier(prompt, system, **kwargs):
        calls.append((prompt, system, kwargs))
        return "YES"

    bridge = _bridge(classifier)
    query = (
        "Quels articles arXiv publiés cette semaine présentent une architecture "
        "de harnais cognitif synthétique ?"
    )
    receipts = [{
        "completed_at": "2026-11-22T19:00:00Z",
        "query": "Earlier unrelated search",
        "sources": [],
        "trace": {"providers_attempted": ["rss"], "feeds_attempted": []},
    }]

    assert bridge._llm_should_search(query, activity_receipts=receipts) is True
    assert len(calls) == 1
    assert "of REQUIRED, ADVISORY, or NO" in calls[0][1]


def test_always_mode_semantically_excludes_greetings_but_searches_eligible_topics():
    calls = []

    def classifier(prompt, system, **kwargs):
        calls.append((prompt, system, kwargs))
        return "NO" if "re bonjour" in prompt else "YES"

    bridge = _bridge(classifier)
    assert bridge._llm_should_search(
        "re bonjour Lumina", always_eligible_topics=True,
    ) is False
    assert bridge._llm_should_search(
        "Explain recent findings on Angelman syndrome", always_eligible_topics=True,
    ) is True
    assert len(calls) == 2
    assert all("meaning and dialogue context" in call[1] for call in calls)
    assert all("greetings" in call[1] for call in calls)
    assert all("NO for greetings" in call[1] for call in calls)


def test_always_mode_keeps_semantic_topic_search_eligible_if_auxiliary_judge_throws():
    def unavailable(*args, **kwargs):
        raise TimeoutError("judge unavailable")

    bridge = _bridge(unavailable)
    details = {}
    assert bridge._llm_should_search(
        "What are the latest findings about Angelman syndrome?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
    ) is True
    assert details["reason"] == "always_mode_semantic_topic_fallback_judge_error"
    assert details["sources_required"] is False
    assert details["semantic_judge_called"] is True


def test_search_receipt_preserves_semantic_fallback_reason_when_judge_is_unavailable():
    details = {}
    bridge = _bridge(None)

    assert bridge._llm_should_search(
        "What are the latest findings about Angelman syndrome?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
    ) is True
    assert details["semantic_judge_called"] is False
    assert _research_decision_reason(details) == (
        "always_mode_semantic_topic_fallback_no_judge"
    )

    source = Path(inspect.getsourcefile(PersonaBridge)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    bridge_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    prompt_builder = next(
        node for node in bridge_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_build_prompt_and_cache"
    )
    decision_receipts = [
        node for node in ast.walk(prompt_builder)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_record_turn_stage"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "research_decision"
    ]
    assert len(decision_receipts) == 2
    assert all(
        any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "_research_decision_reason"
            for child in ast.walk(receipt)
        )
        for receipt in decision_receipts
    )


def test_search_receipt_preserves_resolved_route_reason_and_explicit_skip():
    details = {}
    bridge = _bridge(lambda *args, **kwargs: "YES")
    assert bridge._llm_should_search(
        "Hello, how are you?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "social"},
    ) is False
    assert _research_decision_reason(details) == (
        "upstream_semantic_act_no_external_search"
    )
    assert _research_decision_reason(details, skip_status="skipped_by_policy") == (
        "skipped_by_policy"
    )


def test_search_policy_skip_receipt_keeps_the_structural_reason():
    reason = _research_policy_skip_status(
        affect_self_report=True,
        suppression_receipt="",
    )
    receipt = audit_safe_turn_summary({
        "type": "research_decision_receipt",
        "mode": "always",
        "category": "none",
        "search_recommended": False,
        "semantic_turn_kind_status": "classified",
        "semantic_turn_kind": "social",
        "semantic_judge_called": False,
        "reason": reason,
    })

    assert reason == "skipped_affect_self_report"
    assert receipt["reason"] == "skipped_affect_self_report"
    assert receipt["semantic_turn_kind_status"] == "classified"
    assert receipt["semantic_turn_kind"] == "social"
    assert _research_policy_skip_status(
        suppression_receipt="conditional_prior_affect_scope_preflight",
        affect_self_report=True,
    ) == "skipped_linked_prior_affect_scope"


def test_verified_adjacent_followup_skips_search_judge_but_explicit_research_remains_eligible():
    relation = {"status": "selected", "similarity": 0.79}
    assert _verified_adjacent_dialogue_suppresses_search(
        relation, {"status": "uncertain", "kind": "follow_up"},
    ) is True
    assert _verified_adjacent_dialogue_suppresses_search(
        relation, {"status": "classified", "kind": "topic"},
    ) is True
    assert _verified_adjacent_dialogue_suppresses_search(
        {"status": "no_semantic_match"},
        {"status": "uncertain", "kind": "follow_up"},
    ) is False
    assert _verified_adjacent_dialogue_suppresses_search(
        relation,
        {"status": "classified", "kind": "external_research_required"},
    ) is False
    assert _research_policy_skip_status(
        suppression_receipt="verified_adjacent_dialogue_relation",
    ) == "skipped_verified_adjacent_dialogue_followup"


def test_autobiographical_retrieval_skips_external_search_judge():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "YES")
    details = {}

    assert bridge._llm_should_search(
        "What did I say in this conversation?",
        activity_receipts=[{"query": "earlier search", "sources": []}],
        decision_details=details,
        semantic_turn_kind={
            "status": "classified", "kind": "autobiographical_retrieval",
        },
    ) is False
    assert bridge._llm_should_search(
        "What did I say in this conversation?",
        always_eligible_topics=True,
        activity_receipts=[{"query": "earlier search", "sources": []}],
        decision_details=details,
        semantic_turn_kind={
            "status": "classified", "kind": "autobiographical_retrieval",
        },
    ) is False
    assert calls == []
    assert details["reason"] == "upstream_semantic_act_no_external_search"
    assert details["semantic_turn_kind"] == "autobiographical_retrieval"


def test_selected_semantic_user_source_skips_search_judge_for_uncertain_retrieval():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "YES")
    details = {}

    assert bridge._llm_should_search(
        "Where did I put it?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={"status": "uncertain", "top_kind": "retrieval"},
        semantic_user_source_selected=True,
    ) is False

    assert calls == []
    assert details["semantic_judge_called"] is False
    assert details["semantic_user_source_selected"] is True
    assert details["reason"] == "selected_semantic_user_source_no_external_search"


def test_selected_semantic_user_source_does_not_suppress_explicit_external_research():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "NO")
    details = {}

    assert bridge._llm_should_search(
        "Find the latest research on that condition.",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={
            "status": "classified", "kind": "external_research_required",
        },
        semantic_user_source_selected=True,
    ) is True

    assert calls == []
    assert details["semantic_judge_called"] is False
    assert details["reason"] == "semantic_external_evidence_required"


def test_uncertain_external_research_candidate_keeps_judge_despite_user_source_match():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append((args, kwargs)) or "YES")
    details = {}

    assert bridge._llm_should_search(
        "What is the latest update about it?",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={
            "status": "uncertain", "top_kind": "external_research_required",
        },
        semantic_user_source_selected=True,
    ) is True

    assert len(calls) == 1
    assert details["semantic_judge_called"] is True
    assert details["semantic_user_source_selected"] is True


def test_always_mode_does_not_override_an_explicit_semantic_no_from_the_judge():
    bridge = _bridge(lambda *args, **kwargs: "NO")
    details = {}
    assert bridge._llm_should_search(
        "Explain the broad history of this subject.",
        always_eligible_topics=True,
        decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
    ) is False
    assert details["reason"] == "semantic_judge"


def test_always_mode_reuses_resolved_social_route_without_auxiliary_llm_call():
    calls = []
    bridge = _bridge(lambda *args, **kwargs: calls.append(args) or "YES")
    details = {}

    assert bridge._llm_should_search(
        "Hello, how are you?",
        always_eligible_topics=True,
        activity_receipts=[{"query": "prior search", "sources": []}],
        decision_details=details,
        semantic_turn_kind={"status": "classified", "kind": "social"},
    ) is False
    assert details["semantic_judge_called"] is False
    assert details["category"] == "none"
    assert details["reason"] == "upstream_semantic_act_no_external_search"
    assert calls == []


def test_classifier_failure_does_not_treat_generic_body_question_as_web_search():
    def unavailable(*args, **kwargs):
        raise RuntimeError("classifier unavailable")

    bridge = _bridge(unavailable)

    assert bridge._llm_should_search("what is the body battery") is False


def test_invalid_classifier_output_fails_closed_without_a_second_llm_call():
    calls = []

    def invalid(*args, **kwargs):
        calls.append((args, kwargs))
        return ""

    bridge = _bridge(invalid)
    receipts = [{"query": "earlier search", "sources": [], "trace": {}}]

    assert bridge._llm_should_search(
        "What are the latest research results?", activity_receipts=receipts,
    ) is False
    assert len(calls) == 1
    assert calls[0][1]["max_tokens"] >= 32
    assert calls[0][1]["_allow_interactive_turn"] is True


def test_explicit_per_turn_search_opt_out_overrides_always_mode_instruction():
    opt_out = PersonaBridge._explicit_search_opt_out

    assert opt_out("Do not use web search for this answer.") is True
    assert opt_out("Don't search the web; answer from our conversation.") is True
    assert opt_out("Ne fais pas de recherche sur le web.") is True
    assert opt_out("Sans recherche en ligne, réponds avec les faits connus.") is True
    assert opt_out("Use web search to find current papers.") is False
    assert opt_out("What is the next unverified audit step?") is False


def test_required_current_research_preempts_competing_prompt_provenance_route():
    assert _required_research_preempts_prompt_source_route({
        "attempted": True, "sources_required": True, "source_count": 4,
    }) is True
    assert _required_research_preempts_prompt_source_route({
        "attempted": True, "sources_required": False,
    }) is False
    assert _required_research_preempts_prompt_source_route({
        "attempted": False, "sources_required": True,
    }) is False
    assert _required_research_preempts_prompt_source_route(None) is False


def test_overlapping_research_turns_keep_sources_and_trace_scoped_to_query():
    bridge = object.__new__(PersonaBridge)
    barrier = Barrier(2)

    def search(query, cfg=None, num=5):
        barrier.wait(timeout=5)
        search_providers._SEARCH_TRACE.set({
            "query": query,
            "providers_attempted": [f"provider:{query}"],
        })
        return [{
            "title": f"title:{query}",
            "url": f"https://example.test/{query}",
            "content": f"unique evidence for {query}",
            "snippet": f"unique evidence for {query}",
            "source": f"provider:{query}",
        }]

    with patch.object(search_providers, "get_results", side_effect=search):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {
                query: pool.submit(bridge._quick_web_search, query)
                for query in ("arxiv", "nasa")
            }
            results = {query: future.result(timeout=10) for query, future in futures.items()}

    for query, result in results.items():
        assert query in result["context"]
        assert result["sources"][0]["url"].endswith(f"/{query}")
        assert result["trace"]["query"] == query
        assert result["trace"]["providers_attempted"] == [f"provider:{query}"]
        assert all(other not in result["context"] for other in ({"arxiv", "nasa"} - {query}))


def test_failed_direct_page_fetch_is_not_reported_as_empty_search():
    bridge = object.__new__(PersonaBridge)
    with patch.object(web_agent, "_sync_fetch", return_value=("Example", "", "offline")):
        result = bridge._quick_web_search("https://example.test/source")

    assert result["context"] == ""
    assert result["trace"]["status"] == "failed"
    assert result["sources"][0]["status"] == "failed"
