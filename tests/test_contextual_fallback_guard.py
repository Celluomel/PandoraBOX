"""The contextless legacy fallback must not answer live-context questions."""

import ast
from pathlib import Path

from cognition.conversation_context import (
    arbitrate_focus_route_with_dialogue,
    current_turn_scope_instruction,
    previous_round_continuity_capsule,
    should_attach_previous_round_capsule,
    recent_dialogue_anchor,
    recent_dialogue_messages,
)
from cognition.persona_bridge import PersonaBridge, _prompt_assembly_dependencies

ROOT = Path(__file__).parents[1]


def _persona_stream_method():
    tree = ast.parse((ROOT / "cognition" / "persona_bridge.py").read_text(encoding="utf-8"))
    bridge = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge")
    return next(
        node for node in bridge.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_get_response_stream_impl"
    )


def test_live_body_camera_and_trace_turns_are_gated_before_legacy_generation():
    method = _persona_stream_method()
    fallback_guard = next(
        node for node in method.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "_needs_live_context"
    )
    legacy_generation = next(
        node for node in ast.walk(method)
        if isinstance(node, ast.Attribute)
        and node.attr == "get_response"
    )
    assert fallback_guard.lineno < legacy_generation.lineno

    context_assignment = next(
        node for node in method.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "_needs_live_context"
            for target in node.targets
        )
    )
    guard_source = ast.unparse(context_assignment.value)
    # The UI supplies working-memory vision to ordinary turns too; it must not
    # disable the legacy fallback unless the user's intent needs that evidence.
    assert "vision_context" not in guard_source
    assert "_trace_query" in guard_source
    assert "_may_route_to_body" in guard_source
    assert "_may_route_to_local_camera" in guard_source


def test_contextless_fallback_records_failure_and_explicit_terminal_error():
    method = _persona_stream_method()
    fallback_guard = next(
        node for node in method.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "_needs_live_context"
    )
    branch_source = ast.unparse(fallback_guard)
    assert "fallback_generation" in branch_source and "blocked_context" in branch_source
    assert "_finish_turn_trace('failed', audit_turn_id)" in branch_source
    assert "contextual_fallback_blocked" in branch_source
    assert "response_finalization" in branch_source and "completed" in branch_source


def test_empty_blocking_fallback_is_failed_before_any_success_finalization():
    method = _persona_stream_method()
    empty_guard = next(
        node for node in method.body
        if isinstance(node, ast.If)
        and "not response.strip()" in ast.unparse(node.test)
    )
    guard_source = ast.unparse(empty_guard)
    assert "fallback_generation" in guard_source and "failed" in guard_source
    assert "EmptyFallbackResponse" in guard_source
    assert "empty_fallback_response" in guard_source
    assert "_finish_turn_trace('failed', audit_turn_id)" in guard_source


def test_conversation_context_helper_is_imported_and_callable():
    history = [
        {"role": "user", "content": "We are comparing organic and synthetic states."},
        {"role": "assistant", "content": "The latter are computational variables."},
    ]
    excerpt, message_count = recent_dialogue_anchor(history, "And the first case?")
    assert message_count == 2
    assert "organic and synthetic states" in excerpt
    assert "computational variables" in excerpt


def test_local_camera_fallback_guard_resolves_at_runtime():
    assert PersonaBridge._may_route_to_local_camera("Can you see me through the camera?")
    assert not PersonaBridge._may_route_to_local_camera("How are you doing today?")


def test_history_source_and_continuity_are_linked_into_final_prompt():
    stages = {
        "conversation_continuity_context": {
            "status": "injected",
            "output_fingerprint": "a" * 64,
            "output_quality": "present",
        },
        "memory_prompt_context": {
            "output_fingerprint": "b" * 64,
            "output_quality": "empty",
        },
    }
    dependencies = _prompt_assembly_dependencies(stages)
    assert "turn_input" in dependencies
    assert "conversation_continuity_context" in dependencies
    assert "memory_prompt_context" not in dependencies


def test_primary_generation_transports_history_as_role_tagged_messages():
    source = (ROOT / "cognition" / "persona_bridge.py").read_text(encoding="utf-8")

    assert "recent_dialogue_messages" in source
    assert "_history_for_anchor" in source and "effective_input" in source
    assert "history_override" in source and "_bounded_history" in source
    assert "bounded_role_tagged_context" in source
    assert "Actual preceding chat messages" not in source


def test_llm_manager_passes_followup_history_to_provider_without_thinking_dependency():
    from managers.llm_manager import LLMManager

    class CaptureProvider:
        model = "test-model"

        def __init__(self):
            self.messages = None
            self.system_prompt = None

        def generate_with_history_stream(self, prompt, history, system_prompt=None, **_kwargs):
            self.messages = [dict(item) for item in history]
            self.system_prompt = system_prompt
            yield "answer"

    provider = CaptureProvider()
    manager = LLMManager(provider, text_model="test-model")
    prior = [
        {"role": "user", "content": "Which two states did we discuss?"},
        {"role": "assistant", "content": "The biological and synthetic states."},
    ]

    result = list(manager.generate_stream(
        "How do they act?",
        "Resolve the follow-up from the prior turns.",
        history_override=prior,
        record_history=False,
    ))

    assert result == ["answer"]
    assert provider.messages == prior
    assert provider.messages[-1]["role"] == "assistant"


def test_ambiguous_focus_followup_preserves_exchange_through_provider_boundary():
    from managers.llm_manager import LLMManager

    class CaptureProvider:
        model = "test-model"

        def __init__(self):
            self.messages = None
            self.system_prompt = None

        def generate_with_history_stream(self, prompt, history, system_prompt=None, **_kwargs):
            self.messages = [dict(item) for item in history]
            self.system_prompt = system_prompt
            yield "It refers to the previous answer."

    history = [
        {"role": "user", "content": "hi there"},
        {"role": "assistant", "content": "Hello! How are things?"},
        {"role": "user", "content": "what's on your mind"},
        {"role": "assistant", "content": "No specific cognitive focus can be confirmed."},
    ]
    current = "meaning what's on your mind"
    semantic_turn_kind = {
        "status": "uncertain",
        "kind": "uncertain",
        "scores": {"self_report": 0.6495, "follow_up": 0.6348},
        "minimum_margin": 0.03,
    }

    arbitration = arbitrate_focus_route_with_dialogue(
        True, semantic_turn_kind, has_preceding_exchange=True,
        prior_question_relation={"status": "selected"},
    )
    assert arbitration["status"] == "deferred_to_dialogue"
    assert arbitration["route"] is False

    provider_history = recent_dialogue_messages(history, current)
    assert provider_history == history
    scope = current_turn_scope_instruction(
        semantic_turn_kind,
        has_recent_dialogue=True,
        focus_route_deferred=(arbitration["status"] == "deferred_to_dialogue"),
        previous_assistant_reply=history[-1]["content"],
    )
    assert "clarify the specific claim or label" in scope
    assert history[-1]["content"] in scope

    provider = CaptureProvider()
    manager = LLMManager(provider, text_model="test-model")
    assert list(manager.generate_stream(
        current,
        f"Resolve this turn from dialogue.\n\n{scope}",
        history_override=provider_history,
        record_history=False,
    )) == ["It refers to the previous answer."]
    assert provider.messages == history
    assert provider.messages[-2:] == history[-2:]
    assert provider.messages[-1]["role"] == "assistant"
    assert "specialized current-focus route was deferred" in provider.system_prompt
    assert "clarify the specific claim or label" in provider.system_prompt
    assert history[-1]["content"] in provider.system_prompt


def test_semantically_linked_question_defers_focus_report_and_summarizes_prior_round():
    arbitration = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "uncertain", "kind": "uncertain"},
        has_preceding_exchange=True,
        prior_question_relation={"status": "selected"},
    )

    assert arbitration["route"] is False
    assert arbitration["status"] == "deferred_to_dialogue"
    assert arbitration["reason_code"] == "current_turn_semantically_relates_to_prior_question"

    capsule = previous_round_continuity_capsule({
        "question_text": "What's on your mind?",
        "answer_text": "No specific cognitive focus can be confirmed.",
    })
    assert "User asked: What's on your mind?" in capsule
    assert "Lumina replied: No specific cognitive focus can be confirmed." in capsule
    assert "assistant claims are unverified" in capsule
    assert "do not invent an unstated cause or rationale" in capsule
    assert previous_round_continuity_capsule({"question_text": "Only a question"}) == ""
    assert should_attach_previous_round_capsule(
        {"status": "deferred_to_dialogue"},
        {"question_text": "What's on your mind?", "answer_text": "No focus was confirmed."},
        adjacent_exchange_relation_status="selected",
    )
    assert not should_attach_previous_round_capsule(
        {"status": "kept"},
        {"question_text": "What's on your mind?", "answer_text": "No focus was confirmed."},
    )
    assert not should_attach_previous_round_capsule(
        {"status": "deferred_to_dialogue"},
        {"question_text": "What's on your mind?", "answer_text": "No focus was confirmed."},
        focus_progress_route_active=True,
    )
    assert not should_attach_previous_round_capsule(
        {"status": "kept"},
        {"question_text": "What's on your mind?", "answer_text": "No focus was confirmed."},
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
    )
    assert not should_attach_previous_round_capsule(
        {"status": "kept"},
        {"question_text": "What's on your mind?", "answer_text": "No focus was confirmed."},
        semantic_turn_kind={"status": "classified", "kind": "independent_topic"},
    )
