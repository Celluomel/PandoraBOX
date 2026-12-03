from __future__ import annotations

import importlib
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cognition.persona_bridge import PersonaBridge


class _Selection:
    dominant = SimpleNamespace(id="thread-17")

    @staticmethod
    def to_prompt_block() -> str:
        return "[DOMINANT THOUGHT] continue the causal audit"


def _bridge(
    selection: _Selection, *, selected_at: float | None = None,
    meta_report=None,
) -> PersonaBridge:
    organism = SimpleNamespace(
        _dominant_thought=selection,
        _dominant_thought_cycle=42,
        _dominant_thought_updated_at=time.time() if selected_at is None else selected_at,
        _meta_thread_report=meta_report,
        self_model=SimpleNamespace(prompt_fragment=Mock(return_value="")),
        attractors=SimpleNamespace(prompt_fragment=Mock(return_value="")),
    )
    bridge = PersonaBridge.__new__(PersonaBridge)
    bridge._organism = organism
    bridge._turn_trace_lock = threading.Lock()
    bridge._last_turn_trace = {"turn_id": "turn-1", "stages": {}}
    bridge._turn_trace_history = []
    return bridge


def _empty_cognitive_state():
    return SimpleNamespace(acc=None, empathy_engine=None, sce=None, are=None)


def test_primary_human_prompt_injects_fresh_dts_selection_with_provenance():
    bridge = _bridge(_Selection())
    core_state = importlib.import_module("core.state")

    with patch.object(core_state, "state", _empty_cognitive_state()):
        prompt = bridge._append_cognitive_prompt_context(
            "base", user_id="fred", audit_turn_id="turn-1",
        )

    assert "[DOMINANT THOUGHT] continue the causal audit" in prompt
    stage = bridge._last_turn_trace["stages"]["dominant_thought_context"]
    assert stage["status"] == "injected"
    evidence = bridge._last_turn_trace["context_sources"]["dominant_thought"]
    assert evidence["status"] == "injected"
    assert evidence["source_cycle"] == 42
    assert evidence["thread_id"] == "thread-17"
    assert stage["output_fingerprint"]


def test_stale_dts_selection_is_not_injected():
    bridge = _bridge(_Selection(), selected_at=time.time() - 1000)
    core_state = importlib.import_module("core.state")

    with patch.object(core_state, "state", _empty_cognitive_state()):
        prompt = bridge._append_cognitive_prompt_context(
            "base", user_id="fred", audit_turn_id="turn-1",
        )

    assert "[DOMINANT THOUGHT]" not in prompt
    stage = bridge._last_turn_trace["stages"]["dominant_thought_context"]
    assert stage["status"] == "skipped_stale"
    evidence = bridge._last_turn_trace["context_sources"]["dominant_thought"]
    assert evidence["status"] == "stale"
    assert evidence["source_cycle"] == 42


def test_peer_prompt_does_not_receive_global_dts_selection():
    bridge = _bridge(_Selection())
    core_state = importlib.import_module("core.state")

    with patch.object(core_state, "state", _empty_cognitive_state()):
        prompt = bridge._append_cognitive_prompt_context(
            "base", user_id="peer:flux", peer_name="FLUX", audit_turn_id="turn-1",
        )

    assert "[DOMINANT THOUGHT]" not in prompt
    stage = bridge._last_turn_trace["stages"]["dominant_thought_context"]
    assert stage["status"] == "skipped_by_scope"


def _mte_report(*, cycle=42, thread_id="thread-17", timestamp=None):
    return SimpleNamespace(
        source_cycle_id=cycle,
        dominant_thread_id=thread_id,
        cycle_evidence_ref="mte-cycle-evidence-42",
        timestamp=time.time() if timestamp is None else timestamp,
        dominant_assessment=SimpleNamespace(
            observation="No terminal action receipt is linked.",
            directive="Do not infer that the broader goal was achieved.",
            goal_outcome_status="unverified",
            evidence_status="no_terminal_action_receipt",
        ),
    )


def test_current_focus_injects_mte_only_when_cycle_and_thread_match():
    bridge = _bridge(_Selection(), meta_report=_mte_report())
    core_state = importlib.import_module("core.state")

    with patch.object(core_state, "state", _empty_cognitive_state()):
        prompt = bridge._append_cognitive_prompt_context(
            "base", user_id="fred", audit_turn_id="turn-1",
            include_dominant_thought=True,
        )

    assert "[META-THREAD ASSESSMENT — advisory, not a verified goal outcome]" in prompt
    assert "goal outcome: unverified" in prompt
    evidence = bridge._last_turn_trace["context_sources"]["meta_thread_assessment"]
    assert evidence["status"] == "injected"
    assert evidence["source_cycle"] == 42
    assert evidence["thread_id"] == "thread-17"
    assert evidence["source_evidence_ref"] == "mte-cycle-evidence-42"
    stage = bridge._last_turn_trace["stages"]["meta_thread_context"]
    assert stage["status"] == "injected"
    assert stage["consumes"][0]["stage"] == "dominant_thought_context"
    assert stage["consumes"][0]["fingerprint"]
    assert stage["output_summary"]["quality"] != "unknown"


def test_mismatched_mte_cycle_or_thread_is_not_injected():
    for report in (
        _mte_report(cycle=41),
        _mte_report(thread_id="another-thread"),
    ):
        bridge = _bridge(_Selection(), meta_report=report)
        core_state = importlib.import_module("core.state")
        with patch.object(core_state, "state", _empty_cognitive_state()):
            prompt = bridge._append_cognitive_prompt_context(
                "base", user_id="fred", audit_turn_id="turn-1",
                include_dominant_thought=True,
            )
        assert "[META-THREAD ASSESSMENT" not in prompt
        assert bridge._last_turn_trace["stages"]["meta_thread_context"]["status"] == (
            "skipped_unverified_link"
        )


def test_stale_mte_report_is_not_injected():
    bridge = _bridge(
        _Selection(), meta_report=_mte_report(timestamp=time.time() - 1000),
    )
    core_state = importlib.import_module("core.state")
    with patch.object(core_state, "state", _empty_cognitive_state()):
        prompt = bridge._append_cognitive_prompt_context(
            "base", user_id="fred", audit_turn_id="turn-1",
            include_dominant_thought=True,
        )
    assert "[META-THREAD ASSESSMENT" not in prompt
    assert bridge._last_turn_trace["stages"]["meta_thread_context"]["status"] == (
        "skipped_unverified_link"
    )


def test_fresh_mte_report_does_not_rescue_stale_dts_selection():
    bridge = _bridge(
        _Selection(), selected_at=time.time() - 1000, meta_report=_mte_report(),
    )
    core_state = importlib.import_module("core.state")
    with patch.object(core_state, "state", _empty_cognitive_state()):
        prompt = bridge._append_cognitive_prompt_context(
            "base", user_id="fred", audit_turn_id="turn-1",
            include_dominant_thought=True,
        )
    assert "[DOMINANT THOUGHT]" not in prompt
    assert "[META-THREAD ASSESSMENT" not in prompt
    assert bridge._last_turn_trace["stages"]["meta_thread_context"]["status"] == (
        "skipped_unverified_link"
    )


def test_mte_is_excluded_from_ordinary_and_peer_prompts():
    core_state = importlib.import_module("core.state")
    for kwargs in (
        {"include_dominant_thought": False},
        {"include_dominant_thought": True, "peer_name": "FLUX", "user_id": "peer:flux"},
    ):
        bridge = _bridge(_Selection(), meta_report=_mte_report())
        with patch.object(core_state, "state", _empty_cognitive_state()):
            prompt = bridge._append_cognitive_prompt_context(
                "base", audit_turn_id="turn-1", user_id=kwargs.pop("user_id", "fred"),
                **kwargs,
            )
        assert "[META-THREAD ASSESSMENT" not in prompt
        assert bridge._last_turn_trace["stages"]["meta_thread_context"]["status"] in {
            "skipped_not_requested", "skipped_by_scope",
        }
