"""Effect receipts must distinguish real updates from no-op outcome hooks."""
from pathlib import Path
from types import SimpleNamespace
import ast
import hashlib
import threading

from cognition.abstract_reasoning_engine import AbstractReasoningEngine, ReasoningResult
from cognition.empathy_engine import (
    AffectRead,
    EmpathyEngine,
    SIGNAL_EXPLORING,
    UserAffectModel,
)
from cognition.turn_context_evidence import (
    audit_safe_turn_summary,
    verify_history_exchange_append,
)
from core.state import _persona_relational_memory


ROOT = Path(__file__).resolve().parents[1]


class _Attractors:
    def __init__(self):
        self.values = {"curiosity": 0.5, "analytical_depth": 0.5}

    def get(self, trait):
        return self.values[trait]

    def nudge(self, trait, delta):
        self.values[trait] += delta


class _RelationalMemory:
    def __init__(self):
        self.relationship = SimpleNamespace(interaction_count=4)

    def get_or_create(self, _user_id):
        return self.relationship

    def record_exchange(self, **_kwargs):
        self.relationship.interaction_count += 1
        return self.relationship


def _empathy(*, has_read=True):
    engine = object.__new__(EmpathyEngine)
    engine._lock = threading.RLock()
    engine._last_reads = {}
    engine._models = {}
    engine._org = SimpleNamespace(attractor_system=_Attractors())
    engine._rm = _RelationalMemory()
    if has_read:
        engine._last_reads["u"] = AffectRead(
            user_id="u", signals=[SIGNAL_EXPLORING], valence="neutral", arousal="medium"
        )
        engine._models["u"] = UserAffectModel(user_id="u")
    return engine


def test_empathy_receipt_confirms_counter_and_trait_changes_without_claiming_durability():
    receipt = _empathy().record_outcome("u", "question", "answer")
    assert receipt == {
        "status": "updated",
        "relational_interaction_increment": 1,
        "attractor_traits_changed": 2,
        "persistence": "attempted_unverified",
    }


def test_empathy_without_prior_read_is_an_explicit_skip():
    receipt = _empathy(has_read=False).record_outcome("u", "question", "answer")
    assert receipt["status"] == "skipped_no_prior_affect_read"
    assert receipt["relational_interaction_increment"] == 0


def _are(result, beliefs=None):
    engine = object.__new__(AbstractReasoningEngine)
    engine._lock = threading.Lock()
    engine._cache = {"u": result} if result else {}
    engine._org = SimpleNamespace(
        world_model=SimpleNamespace(causal_beliefs=beliefs or [])
    )
    return engine


def test_abstract_reasoning_does_not_validate_its_own_insight_by_repetition():
    belief = SimpleNamespace(antecedent="a", consequent="b", confidence=0.4)
    engine = _are(ReasoningResult(user_id="u", causal_pair=("a", "b")), [belief])
    receipt = engine.record_outcome("u", "response repeats the insight")
    assert receipt == {
        "status": "skipped_no_independent_outcome_evidence",
        "beliefs_updated": 0,
        "causal_pair_available": True,
    }
    assert belief.confidence == 0.4


def test_abstract_reasoning_without_a_current_result_is_an_explicit_skip():
    engine = _are(ReasoningResult(user_id="u", causal_pair=("a", "b")))
    engine._cache.clear()
    receipt = engine.record_outcome("u", "response")
    assert receipt == {"status": "skipped_no_current_result", "beliefs_updated": 0}


def test_post_turn_reducer_handles_effect_receipts_before_generic_completed_branch():
    source = ROOT / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    bridge = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge")
    method = next(
        node for node in bridge.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_stream_with_full_lifecycle"
    )
    body = ast.get_source_segment(source.read_text(encoding="utf-8"), method)
    assert body is not None
    assert '"skipped_no_prior_affect_read"' in body
    assert '"skipped_no_independent_outcome_evidence"' in body
    assert "invalid or unreported effect receipt" in body
    effect_branch = body.index("elif stage_name in {\"empathy_outcome\", \"abstract_reasoning_outcome\"}")
    post_turn_branch = body.index("elif stage_name == \"cognitive_post_turn\" and result is False")
    assert effect_branch < post_turn_branch


def test_abstract_reasoning_is_run_before_prompt_build_and_peer_scoped_out():
    source = ROOT / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    bridge = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge")
    method = next(
        node for node in bridge.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_stream_with_full_lifecycle"
    )
    calls = [node for node in ast.walk(method) if isinstance(node, ast.Call)]
    are_call = next(
        node for node in calls
        if isinstance(node.func, ast.Name) and node.func.id == "_await_foreground_chat_work"
        and any(isinstance(arg, ast.Attribute) and arg.attr == "reason" for arg in node.args)
    )
    prompt_call = next(
        node for node in calls
        if isinstance(node.func, ast.Attribute) and node.func.attr == "run_in_executor"
        and any(
            isinstance(child, ast.Name) and child.id == "_run_prompt_context_worker"
            for arg in node.args for child in ast.walk(arg)
        )
    )
    assert are_call.lineno < prompt_call.lineno
    method_source = ast.get_source_segment(source.read_text(encoding="utf-8"), method)
    assert "if peer_name" in method_source
    assert "_are_turn_status == \"completed\"" in method_source
    assert 'else "deferred" if _are_method == "deferred"' in method_source
    assert 'else "failed" if _are_method in {"failed", "unverified"}' in method_source
    assert "allow_interactive_turn=True" in method_source
    assert '"llm_call_count"' in method_source
    assert '"reason_code"' in method_source
    builder = next(
        node for node in bridge.body
        if isinstance(node, ast.FunctionDef) and node.name == "_build_prompt_and_cache"
    )
    builder_source = ast.get_source_segment(source.read_text(encoding="utf-8"), builder)
    assert "include_are_context" in builder_source
    append_context = next(
        node for node in bridge.body
        if isinstance(node, ast.FunctionDef) and node.name == "_append_cognitive_prompt_context"
    )
    append_source = ast.get_source_segment(source.read_text(encoding="utf-8"), append_context)
    assert '"skipped_not_applicable"' in append_source
    assert '"skipped_by_scope"' in append_source


def test_workspace_uncertainty_scope_crosses_prompt_worker_boundary():
    source = ROOT / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    bridge = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    lifecycle = next(
        node for node in bridge.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_stream_with_full_lifecycle"
    )
    worker_partial = next(
        node for node in ast.walk(lifecycle)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "partial"
        and any(
            isinstance(arg, ast.Name)
            and arg.id == "_run_prompt_context_worker"
            for arg in node.args
        )
    )
    assert any(
        keyword.arg == "include_workspace_uncertainties"
        and isinstance(keyword.value, ast.Call)
        and isinstance(keyword.value.func, ast.Name)
        and keyword.value.func.id == "_should_include_workspace_uncertainty_context"
        for keyword in worker_partial.keywords
    )

    builder = next(
        node for node in bridge.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_build_prompt_and_cache"
    )
    parameter_names = {arg.arg for arg in builder.args.args}
    assert "include_workspace_uncertainties" in parameter_names
    additions_call = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_build_prompt_additions"
    )
    assert any(
        keyword.arg == "include_workspace_uncertainties"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "include_workspace_uncertainties"
        for keyword in additions_call.keywords
    )


def test_focus_dialogue_memory_scope_crosses_prompt_worker_boundary():
    source = ROOT / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    bridge = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    lifecycle = next(
        node for node in bridge.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_stream_with_full_lifecycle"
    )
    worker_partial = next(
        node for node in ast.walk(lifecycle)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "partial"
        and any(
            isinstance(arg, ast.Name)
            and arg.id == "_run_prompt_context_worker"
            for arg in node.args
        )
    )
    assert any(
        keyword.arg == "suppress_focus_dialogue_memory"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "_suppress_focus_dialogue_memory"
        for keyword in worker_partial.keywords
    )
    assert any(
        keyword.arg == "suppress_current_focus_context"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "_suppress_current_focus_context"
        for keyword in worker_partial.keywords
    )
    assert any(
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == "_suppress_current_focus_context"
            for target in node.targets
        )
        and isinstance(node.value, ast.Name)
        and node.value.id == "_focus_dialogue_generation"
        for node in ast.walk(lifecycle)
    )

    builder = next(
        node for node in bridge.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_build_prompt_and_cache"
    )
    parameter_names = {arg.arg for arg in builder.args.args}
    assert "suppress_focus_dialogue_memory" in parameter_names
    assert "suppress_current_focus_context" in parameter_names
    prompt_additions_call = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_build_prompt_additions"
    )
    assert any(
        keyword.arg == "suppress_current_workspace_focus"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "suppress_current_focus_context"
        for keyword in prompt_additions_call.keywords
    )
    assert any(
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == "_suppress_focus_dialogue_memory"
            for target in node.targets
        )
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "bool"
        and len(node.value.args) == 1
        and isinstance(node.value.args[0], ast.Name)
        and node.value.args[0].id == "suppress_focus_dialogue_memory"
        for node in ast.walk(builder)
    )
    dominant_context_call = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_append_cognitive_prompt_context"
    )
    dominant_argument = next(
        keyword.value for keyword in dominant_context_call.keywords
        if keyword.arg == "include_dominant_thought"
    )
    assert isinstance(dominant_argument, ast.BoolOp)
    assert any(
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.Not)
        and isinstance(node.operand, ast.Name)
        and node.operand.id == "suppress_current_focus_context"
        for node in ast.walk(dominant_argument)
    )
    assert any(
        isinstance(node, ast.Constant)
        and node.value == "skipped_follow_up_uses_prior_exchange"
        for node in ast.walk(lifecycle)
    )


def test_prior_focus_answer_cause_evidence_requires_the_exact_prior_answer_link():
    from cognition.persona_bridge import (
        _prior_focus_answer_cause_evidence,
        _prior_focus_followup_grounding_block,
        _focus_selection_rationale_absence_is_linked,
        _unrecorded_focus_selection_rationale_response,
    )

    grounding = _prior_focus_followup_grounding_block(
        cause_status="not_recorded_in_focus_answer_receipt",
        selection_reason="Thought priority 0.79 + curiosity boost 0.12",
        source_origin="recursive_deliberation",
    )
    assert "preceding assistant reply is the referent" in grounding
    assert "selection rationale explains the system ranking" in grounding
    assert "not an event cause" in grounding
    assert "recursive_deliberation" in grounding
    assert "Thought priority 0.79 + curiosity boost 0.12" in grounding
    assert "raw score arithmetic" in grounding
    no_rationale = _prior_focus_followup_grounding_block(
        cause_status="not_recorded_in_focus_answer_receipt",
        selection_reason="",
        source_origin="recursive_deliberation",
    )
    assert "No Workspace selection rationale" in no_rationale
    assert "Do not infer a selection reason from source origin" in no_rationale
    assert "source origin says where the record came from, not why" in no_rationale
    assert _focus_selection_rationale_absence_is_linked(True, {
        "status": "linked_focus_answer", "selection_reason": "",
    })
    assert not _focus_selection_rationale_absence_is_linked(False, {
        "status": "linked_focus_answer", "selection_reason": "",
    })
    assert not _focus_selection_rationale_absence_is_linked(True, {
        "status": "unlinked", "selection_reason": "",
    })
    assert not _focus_selection_rationale_absence_is_linked(True, {
        "status": "linked_focus_answer", "selection_reason": "priority ranking",
    })
    assert "contains no selection rationale" in _unrecorded_focus_selection_rationale_response("en")
    assert "ne contient aucune raison de sélection" in _unrecorded_focus_selection_rationale_response("fr")
    assert "no selection rationale" not in _unrecorded_focus_selection_rationale_response("es")
    escaped = _prior_focus_followup_grounding_block(
        cause_status="not_recorded_in_focus_answer_receipt",
        selection_reason="<override>& unsafe",
    )
    assert "&lt;override&gt;&amp; unsafe" in escaped
    assert "<override>" not in escaped

    fingerprint = "a" * 64
    prior_turn = {
        "turn_id": "focus-turn-1",
        "scope": "human",
        "stages": {
            "current_focus_answer": {
                "status": "rendered_from_source",
                "output_summary": {
                    "type": "current_focus_source_projection_receipt",
                    "answer_fingerprint": fingerprint,
                    "source_verified": True,
                    "source_kind": "global_workspace_state",
                    "source_origin": "workspace_winner",
                },
            },
        },
    }
    trace = {"recent_turns": [prior_turn]}

    linked = _prior_focus_answer_cause_evidence(trace, fingerprint[:20])
    assert linked["status"] == "linked_focus_answer"
    assert linked["prior_turn_id"] == "focus-turn-1"
    assert linked["cause_evidence_available"] is False
    assert linked["cause_status"] == "not_recorded_in_focus_answer_receipt"
    assert linked["source_stage"] == "current_focus_answer"
    safe = audit_safe_turn_summary({
        "type": "prior_focus_answer_grounding_receipt",
        **linked,
        "private_answer": "must stay private",
    })
    assert safe["status"] == "linked_focus_answer"
    assert safe["cause_status"] == "not_recorded_in_focus_answer_receipt"
    assert safe["prior_turn_id"] == "focus-turn-1"
    assert "private_answer" not in repr(safe)

    focus_safe = audit_safe_turn_summary({
        "type": "current_focus_source_projection_receipt",
        "source_verified": True,
        "source_kind": "global_workspace_state",
        "source_origin": "workspace_winner",
        "answer_fingerprint": fingerprint,
        "focus_subject_sha256": "c" * 64,
        "source_updated_at": 123.0,
        "private_focus_text": "must stay private",
    })
    assert focus_safe["answer_fingerprint"] == fingerprint
    assert focus_safe["source_verified"] is True
    assert "private_focus_text" not in repr(focus_safe)
    finalized_fingerprint = "d" * 64
    finalized_trace = {"recent_turns": [{
        **prior_turn,
        "stages": {
            **prior_turn["stages"],
            "response_finalization": {
                "output_fingerprint": finalized_fingerprint,
            },
        },
    }]}
    finalized = _prior_focus_answer_cause_evidence(
        finalized_trace, finalized_fingerprint[:20],
    )
    assert finalized["status"] == "linked_focus_answer"
    assert finalized["link_method"] == "final_response_receipt"
    adjacent_text = "The visible focus answer"
    prior_turn["stages"]["response_finalization"] = {
        "output_fingerprint": hashlib.sha256(adjacent_text.encode()).hexdigest(),
    }
    adjacent = _prior_focus_answer_cause_evidence(
        {"recent_turns": [prior_turn]}, "unmatched-short-ref", adjacent_text,
    )
    assert adjacent["status"] == "linked_focus_answer"
    assert adjacent["link_method"] == "adjacent_final_response_text"

    mismatch = _prior_focus_answer_cause_evidence(
        {"recent_turns": [prior_turn]}, "unmatched-short-ref", "unrelated adjacent answer",
    )
    assert mismatch["status"] == "unlinked"
    assert mismatch["link_reason"] == "adjacent_answer_fingerprint_mismatch"
    assert mismatch["prior_focus_receipt_count"] == 1
    delivery = audit_safe_turn_summary({
        "type": "prior_focus_followup_grounding_delivery_receipt",
        "status": "retained",
        "cause_status": "not_recorded_in_focus_answer_receipt",
        "prior_turn_id": "focus-turn-1",
        "link_method": "final_response_receipt",
        "grounding_sha256": "e" * 64,
        "private_text": "must stay private",
    })
    assert delivery["status"] == "retained"
    assert delivery["link_method"] == "final_response_receipt"
    assert "private_text" not in repr(delivery)

    unlinked = _prior_focus_answer_cause_evidence(trace, "b" * 20)
    assert unlinked["status"] == "unlinked"
    assert unlinked["cause_status"] == "unknown"
    assert unlinked["link_reason"] == "adjacent_answer_fingerprint_mismatch"


def test_prior_focus_progress_projection_links_to_visible_focus_answer():
    from cognition.persona_bridge import _prior_focus_answer_cause_evidence

    visible_answer = "My current focus is ‘I confronted a gap’. Progress is unverified."
    answer_fingerprint = hashlib.sha256(visible_answer.encode()).hexdigest()
    final_fingerprint = hashlib.sha256(visible_answer.encode()).hexdigest()
    trace = {"recent_turns": [{
        "turn_id": "focus-progress-turn",
        "scope": "human",
        "stages": {
            "current_focus_progress_answer": {
                "status": "rendered_from_linked_evidence",
                "output": {
                    "answer_fingerprint": answer_fingerprint,
                    "source_verified": True,
                    "progress_status": "unverified",
                    "candidate_type": "tension",
                    "selection_reason": "Tension 0.72 + identity boost 0.00",
                },
            },
            "current_cognitive_focus_context": {
                "status": "injected",
                "output": {
                    "source_kind": "dominant_thought_selection",
                    "source_origin": "recursive_deliberation",
                    "source_cycle": 19200,
                    "source_status": "injected",
                    "candidate_type": "tension",
                    "selection_reason": "Tension 0.72 + identity boost 0.00",
                },
            },
            "response_finalization": {"output_fingerprint": final_fingerprint},
        },
    }]}

    linked = _prior_focus_answer_cause_evidence(
        trace, final_fingerprint[:20], visible_answer,
    )

    assert linked["status"] == "linked_focus_answer"
    assert linked["prior_turn_id"] == "focus-progress-turn"
    assert linked["source_stage"] == "current_focus_progress_answer"
    assert linked["source_kind"] == "dominant_thought_selection"
    assert linked["source_origin"] == "recursive_deliberation"
    assert linked["source_cycle"] == 19200
    assert linked["source_status"] == "unverified"
    assert linked["candidate_type"] == "tension"
    assert linked["selection_reason"] == "Tension 0.72 + identity boost 0.00"
    assert linked["cause_status"] == "not_recorded_in_focus_answer_receipt"
    safe = audit_safe_turn_summary({
        "type": "prior_focus_answer_grounding_receipt",
        **linked,
    })
    assert safe["source_stage"] == "current_focus_progress_answer"
    assert safe["source_cycle"] == 19200
    assert safe["source_status"] == "unverified"
    assert safe["candidate_type"] == "tension"
    assert safe["selection_reason"] == "Tension 0.72 + identity boost 0.00"


def test_focus_receipt_sanitization_preserves_provenance_needed_for_followups():
    context = audit_safe_turn_summary({
        "type": "current_cognitive_focus_context_receipt",
        "source_verified": True,
        "source_kind": "dominant_thought_selection",
        "source_origin": "recursive_deliberation",
        "source_cycle": 19200,
        "source_status": "injected",
        "source_age_seconds": 1.5,
        "source_updated_at": 1234.5,
        "candidate_type": "tension",
        "selection_reason": "Tension 0.72 + identity boost 0.00",
        "score_components": {
            "base_signal": {"name": "tension", "value": 0.72},
            "modifiers": [{"name": "identity_boost", "value": 0.0}],
            "uncapped_score": 0.72,
            "score_cap": 1.0,
            "score_before_persistence": 0.72,
            "persistence": {
                "applied": True, "multiplier": 1.15, "cycle": 1, "limit": 3,
            },
            "final_score": 0.828,
        },
        "selection_evidence": {
            "policy": "maximum_candidate_score", "winner_score": 0.828,
            "runner_up_score": 0.7, "winning_margin": 0.128,
            "candidate_count": 2,
        },
        "private_focus_text": "must stay private",
    })
    assert context["source_verified"] is True
    assert context["source_kind"] == "dominant_thought_selection"
    assert context["source_origin"] == "recursive_deliberation"
    assert context["source_cycle"] == 19200
    assert context["source_status"] == "injected"
    assert context["candidate_type"] == "tension"
    assert context["selection_reason"] == "Tension 0.72 + identity boost 0.00"
    assert context["score_components"]["final_score"] == 0.828
    assert context["score_components"]["uncapped_score"] == 0.72
    assert context["selection_evidence"]["runner_up_score"] == 0.7
    assert "private_focus_text" not in repr(context)

    answer = audit_safe_turn_summary({
        "type": "current_focus_progress_answer_receipt",
        "source_verified": True,
        "source_kind": "dominant_thought_selection",
        "source_origin": "recursive_deliberation",
        "source_cycle": 19200,
        "source_status": "injected",
        "progress_status": "unverified",
        "assessment_status": "skipped_unverified_link",
        "candidate_type": "tension",
        "selection_reason": "Tension 0.72 + identity boost 0.00",
        "answer_fingerprint": "a" * 64,
        "private_answer": "must stay private",
    })
    assert answer["source_verified"] is True
    assert answer["progress_status"] == "unverified"
    assert answer["candidate_type"] == "tension"
    assert answer["selection_reason"] == "Tension 0.72 + identity boost 0.00"
    assert answer["answer_fingerprint"] == "a" * 64
    assert "private_answer" not in repr(answer)


def test_provider_history_receipt_limit_is_initialized_for_every_route():
    source = Path("cognition/persona_bridge.py").read_text(encoding="utf-8")
    policy_at = source.index("_history_policy = provider_history_policy(")
    initialized_at = source.index("_history_message_limit = 0", policy_at)
    selection_at = source.index("if _selection_turn and isinstance(_dialogue_option_context, dict):", policy_at)
    empty_scope_at = source.index("elif not _history_policy[\"include_recent_history\"]:", selection_at)
    assert policy_at < initialized_at < selection_at < empty_scope_at
    assert "_history_message_limit = len(_bounded_history)" in source[selection_at:empty_scope_at]


def test_effect_receipt_summary_preserves_only_bounded_non_text_evidence():
    summary = audit_safe_turn_summary({
        "type": "cognitive_effect_receipt",
        "status": "updated",
        "relational_interaction_increment": 1,
        "attractor_traits_changed": 2,
        "persistence": "attempted_unverified",
        "private_text": "must not appear",
    })
    assert summary == {
        "type": "cognitive_effect_receipt",
        "quality": "present",
        "status": "updated",
        "relational_interaction_increment": 1,
        "attractor_traits_changed": 2,
        "persistence": "attempted_unverified",
    }


def test_route_and_history_receipts_keep_only_bounded_provenance():
    route = audit_safe_turn_summary({
        "type": "api_route_answer_receipt",
        "status": "matched_live_route_followup",
        "source": "brain.api.routes",
        "route_count": 21,
        "selected_route": {"method": "POST", "path": "/chat", "handler": "chat"},
        "resolution_source": "prior_assistant_route_verified_against_live_registry",
        "prior_route_context": "matched_current_route",
        "routes_sha256": "a" * 64,
        "answer": "private answer text is not copied",
    })
    assert route["status"] == "matched_live_route_followup"
    assert route["selected_route"] == {"method": "POST", "path": "/chat", "handler": "chat"}
    assert "answer" not in route

    history = audit_safe_turn_summary({
        "type": "conversation_history_write_receipt",
        "status": "recorded_in_memory",
        "record_history_enabled": True,
        "manager_available": True,
        "before_message_count": 2,
        "after_message_count": 4,
        "appended_message_count": 2,
        "in_memory_tail_matches": True,
        "durable_persistence": "unverified",
        "private_text": "must not appear",
    })
    assert history["appended_message_count"] == 2
    assert history["in_memory_tail_matches"] is True
    assert history["durable_persistence"] == "unverified"
    assert "private_text" not in history


def test_history_append_verification_survives_bounded_history_eviction():
    before = [
        {"role": "user", "content": f"old user {index}"}
        if index % 2 == 0 else {"role": "assistant", "content": f"old reply {index}"}
        for index in range(20)
    ]
    user_entry = {"role": "user", "content": "route follow-up"}
    assistant_entry = {"role": "assistant", "content": "POST"}
    after = [*before[2:], user_entry, assistant_entry]

    assert len(after) == len(before)
    assert verify_history_exchange_append(before, after, "route follow-up", "POST")
    assert not verify_history_exchange_append(before, before, "route follow-up", "POST")


def test_semantic_extraction_summary_exposes_persistence_without_concept_text():
    summary = audit_safe_turn_summary({
        "type": "semantic_extraction_receipt",
        "turn_kind": "topic",
        "affect_interpretation_status": "skipped_upstream_deterministic_projection",
        "goal_signal": "continuing_commitment",
        "goal_signal_evidence_valid": True,
        "learning_status": "accepted_topic_turn",
        "status": "completed",
        "persistence_status": "confirmed",
        "cag_status": "completed",
        "workspace_status": "completed",
        "concepts_parsed": 2,
        "concept_upsert_calls_returned": 2,
        "concepts_persisted": 2,
        "observation_calls_returned": 2,
        "observations_persisted": 2,
        "relation_upsert_calls_returned": 0,
        "relations_persisted": 0,
        "dominant_topic_selected": True,
        "curiosity_status": "stimulated",
        "curiosity_topic_selected": True,
        "curiosity_level_after": 0.60,
        "duration_ms": 12.5,
        "uncertainty_candidate": True,
        "uncertainty_source_receipt": {
            "status": "recorded", "recorded": True,
            "uncertainty_id": "uncertainty-123", "evidence": "private user evidence",
        },
        "concepts": ["private concept text"],
        "curiosity_topic": "private topic text",
    })
    assert summary["type"] == "semantic_extraction_receipt"
    assert summary["turn_kind"] == "topic"
    assert summary["goal_signal"] == "continuing_commitment"
    assert summary["goal_signal_evidence_valid"] is True
    assert summary["learning_status"] == "accepted_topic_turn"
    assert summary["affect_interpretation_status"] == (
        "skipped_upstream_deterministic_projection"
    )
    assert summary["persistence_status"] == "confirmed"
    assert summary["concepts_persisted"] == 2
    assert summary["dominant_topic_selected"] is True
    assert summary["curiosity_status"] == "stimulated"
    assert summary["curiosity_topic_selected"] is True
    assert summary["curiosity_level_after"] == 0.60
    assert summary["uncertainty_candidate"] is True
    assert summary["uncertainty_source_receipt"] == {
        "status": "recorded", "recorded": True,
        "uncertainty_id": "uncertainty-123",
    }
    assert "concepts" not in summary
    assert "curiosity_topic" not in summary
    assert "private topic text" not in str(summary)
    assert "private user evidence" not in str(summary)


def test_semantic_handoff_summary_reports_effects_without_private_topic_text():
    summary = audit_safe_turn_summary({
        "type": "semantic_topic_handoff_receipt",
        "status": "completed",
        "extraction_status": "completed",
        "learning_status": "accepted_topic_turn",
        "turn_kind": "topic",
        "persistence_status": "confirmed",
        "cag_status": "completed",
        "workspace_status": "completed",
        "curiosity_status": "stimulated",
        "profile_learning_status": "no_grounded_profile_claim",
        "profile_persisted": False,
        "concepts_parsed": 2,
        "concepts_persisted": 2,
        "observations_persisted": 2,
        "topic": "private topic content",
        "source_message": "private source content",
    })

    assert summary["status"] == "completed"
    assert summary["quality"] == "present"
    assert summary["persistence_status"] == "confirmed"
    assert summary["cag_status"] == "completed"
    assert summary["concepts_persisted"] == 2
    assert summary["profile_persisted"] is False
    assert "private topic content" not in repr(summary)
    assert "private source content" not in repr(summary)


def test_semantic_handoff_summary_does_not_promote_unverified_to_success():
    summary = audit_safe_turn_summary({
        "type": "semantic_topic_handoff_receipt",
        "status": "partial",
        "persistence_status": "unverified",
        "cag_status": "failed",
    })

    assert summary["status"] == "partial"
    assert summary["quality"] == "unverified"


def test_global_workspace_prompt_receipt_proves_all_open_uncertainty_refs_included():
    summary = audit_safe_turn_summary({
        "type": "global_workspace_prompt_receipt",
        "context_included": True,
        "open_uncertainty_source_count": 5,
        "uncertainty_synthesis_included": True,
        "uncertainty_source_refs": [
            "uncertainty:user-1", "uncertainty:prediction-2",
            "uncertainty:belief-3", "uncertainty:intention-4",
            "uncertainty:user-5",
        ],
        "uncertainty_source_turn_ids": ["turn-1", "turn-5"],
        "uncertainty_source_types": [
            "user_exchange:doubt", "prediction_error", "belief_conflict",
            "decision_reasoning_limit",
        ],
        "context_source_count": 2,
        "context_source_names": ["vision", "radar"],
        "context_source_fields": {
            "vision": ["nearest_object"],
            "radar": ["nearest_object"],
        },
        "context_contributions_included": True,
        "workspace_focus_included": True,
        "scope_reason": "current_turn_workspace_context",
        "source_cycle": 41,
        "age_cycles": 1,
        "source_evidence_ref": "a" * 64,
        "focus_type": "thought",
        "focus_score": 0.63,
        "focus_ref": "b" * 20,
        "context_fields_suppressed": [{
            "source": "world_model", "field": "scene", "reason": "stale",
            "age_seconds": 912.4, "value": "private scene content must not enter audit summary",
        }],
        "evidence": "private user quote must not enter audit summary",
    })

    assert summary["open_uncertainty_source_count"] == 5
    assert summary["uncertainty_synthesis_included"] is True
    assert len(summary["uncertainty_source_refs"]) == 5
    assert summary["uncertainty_source_turn_ids"] == ["turn-1", "turn-5"]
    assert "decision_reasoning_limit" in summary["uncertainty_source_types"]
    assert summary["context_source_count"] == 2
    assert summary["context_source_names"] == ["vision", "radar"]
    assert summary["context_contributions_included"] is True
    assert summary["workspace_focus_included"] is True
    assert summary["scope_reason"] == "current_turn_workspace_context"
    assert summary["source_cycle"] == 41
    assert summary["age_cycles"] == 1
    assert summary["source_evidence_ref"] == "a" * 64
    assert summary["focus_type"] == "thought"
    assert summary["focus_score"] == 0.63
    assert summary["focus_ref"] == "b" * 20
    assert summary["context_fields_suppressed"] == [{
        "source": "world_model", "field": "scene", "reason": "stale",
        "age_seconds": 912.4,
    }]
    assert "private user quote" not in repr(summary)
    assert "private scene content" not in repr(summary)


def test_semantic_extraction_summary_preserves_non_topic_skip_reason():
    summary = audit_safe_turn_summary({
        "type": "semantic_extraction_receipt",
        "turn_kind": "retrieval",
        "learning_status": "skipped_non_topic_turn",
        "status": "completed",
        "persistence_status": "not_needed",
        "cag_status": "skipped_non_topic_turn",
        "workspace_status": "not_requested",
        "curiosity_status": "skipped_non_topic_turn",
        "curiosity_topic_selected": False,
        "concept_upsert_calls_returned": 0,
        "observations_persisted": 0,
    })
    assert summary["turn_kind"] == "retrieval"
    assert summary["learning_status"] == "skipped_non_topic_turn"
    assert summary["curiosity_status"] == "skipped_non_topic_turn"
    assert summary["concept_upsert_calls_returned"] == 0
    assert summary["observations_persisted"] == 0


def test_semantic_extraction_summary_proves_decision_learning_without_text():
    summary = audit_safe_turn_summary({
        "type": "semantic_extraction_receipt",
        "turn_kind": "decision",
        "learning_status": "accepted_decision_turn",
        "status": "completed",
        "persistence_status": "confirmed",
        "cag_status": "completed",
        "workspace_status": "not_requested",
        "concepts_parsed": 3,
        "concepts_persisted": 3,
        "curiosity_status": "no_grounded_dominant_topic",
        "curiosity_topic_selected": False,
        "concepts": ["private action details"],
    })
    assert summary["turn_kind"] == "decision"
    assert summary["learning_status"] == "accepted_decision_turn"
    assert summary["persistence_status"] == "confirmed"
    assert summary["concepts_persisted"] == 3
    assert summary["curiosity_topic_selected"] is False
    assert "private action details" not in repr(summary)


def test_semantic_extraction_summary_exposes_bounded_retry_exhaustion():
    summary = audit_safe_turn_summary({
        "type": "semantic_extraction_receipt",
        "status": "failed",
        "learning_status": "deferred_retry_exhausted",
        "retry_exhausted": True,
        "error_type": "_SemanticLearningDeferred",
        "concepts": ["private user concept"],
    })
    assert summary["status"] == "failed"
    assert summary["learning_status"] == "deferred_retry_exhausted"
    assert summary["retry_exhausted"] is True
    assert "private user concept" not in repr(summary)


def test_app_state_resolves_relational_memory_from_its_actual_owner():
    relationship_store = object()
    persona = SimpleNamespace(relational_memory=relationship_store)
    organism = SimpleNamespace()
    assert _persona_relational_memory(persona, organism) is relationship_store


def test_organism_relational_memory_takes_precedence_when_present():
    organism_store = object()
    persona = SimpleNamespace(relational_memory=object())
    organism = SimpleNamespace(relational_memory=organism_store)
    assert _persona_relational_memory(persona, organism) is organism_store
