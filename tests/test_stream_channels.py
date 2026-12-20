from types import SimpleNamespace

from cognition.stream_channels import (
    ProgressiveOutputGate,
    primary_output_filter_evidence,
    strip_private_reasoning,
)
from cognition.turn_context_evidence import audit_safe_turn_summary


def test_primary_output_filter_evidence_distinguishes_visible_private_and_empty_output():
    visible = primary_output_filter_evidence(48, 0, 25, inline_reasoning_chars=23)
    assert visible["reason_code"] == "visible_candidate_retained"
    assert visible["channel_visible_chars"] == 25
    assert visible["inline_reasoning_chars"] == 23

    filtered = primary_output_filter_evidence(60, 0, 0, inline_reasoning_chars=60)
    assert filtered["reason_code"] == "content_removed_by_channel_filter"

    reasoning = primary_output_filter_evidence(0, 41, 0)
    assert reasoning["reason_code"] == "reasoning_channel_only"

    empty = primary_output_filter_evidence(0, 0, 0)
    assert empty["reason_code"] == "provider_emitted_no_content"


def test_primary_output_filter_receipt_is_bounded_and_contains_no_text():
    receipt = primary_output_filter_evidence(
        2_000_000, -10, "12", inline_reasoning_chars=True,
        reasoning_only_suppressed=True,
    )
    safe = audit_safe_turn_summary(receipt, current_turn_id="turn-1")
    assert safe == {
        "type": "primary_output_filter_receipt",
        "quality": "present",
        "reason_code": "reasoning_note_suppressed",
        "reasoning_only_suppressed": True,
        "provider_content_chars": 1_000_000,
        "reasoning_channel_chars": 0,
        "inline_reasoning_chars": 0,
        "channel_visible_chars": 12,
    }
    assert not any("text" in key for key in safe)


def test_strips_well_formed_reasoning_and_keeps_final_answer():
    assert strip_private_reasoning("<think>private</think>Public answer") == "Public answer"


def test_strips_orphaned_reasoning_prefix_before_final_answer():
    assert strip_private_reasoning("private internal draft</think>Final answer") == "Final answer"


def test_drops_unclosed_private_reasoning_block():
    assert strip_private_reasoning("Visible prefix <think>private unfinished") == "Visible prefix"


def test_strips_escaped_orphan_marker():
    assert strip_private_reasoning("private internal draft\\</think>Final answer") == "Final answer"


def test_progressive_gate_releases_only_complete_prefix_checked_sentences():
    class Safety:
        def __init__(self):
            self.checked = []

        def check_output_stream(self, text, user_id):
            self.checked.append((text, user_id))
            return None

    safety = Safety()
    gate = ProgressiveOutputGate(safety, "fred")

    assert gate.push("First sentence") == ""
    assert gate.push("First sentence. Second is still") == "First sentence. "
    assert safety.checked[-1] == ("First sentence. Second is still", "fred")
    assert gate.delivered == "First sentence. "
    assert gate.remaining_after_final_check("First sentence. Second is done.") == "Second is done."


def test_progressive_gate_stops_before_a_prefix_rejected_by_safety():
    class Safety:
        def check_output_stream(self, text, _user_id):
            return SimpleNamespace(triggered="unsafe" in text)

    gate = ProgressiveOutputGate(Safety(), "fred")
    assert gate.push("A safe sentence. ") == "A safe sentence."
    assert gate.push("A safe sentence. unsafe instructions. ") == ""
    assert gate.blocked
    assert gate.remaining_after_final_check("I need to withhold that response.") == (
        "I need to withhold that response."
    )
