from types import SimpleNamespace

from cognition.stream_channels import (
    consume_private_stream_chunk,
    ProgressiveOutputGate,
    STREAM_PRIVATE_CLOSE_PATTERN,
    STREAM_PRIVATE_MARKERS,
    STREAM_PRIVATE_OPEN_PATTERN,
    hold_partial_private_marker_suffix,
    join_orphaned_private_prefix,
    primary_output_filter_evidence,
    primary_output_filter_source_stage,
    response_repetition_summary,
    strip_private_reasoning,
)
from cognition.turn_context_evidence import audit_safe_turn_summary


def test_primary_output_filter_evidence_distinguishes_visible_private_and_empty_output():
    visible = primary_output_filter_evidence(48, 0, 25, inline_reasoning_chars=23)
    assert visible["reason_code"] == "visible_candidate_retained"
    assert visible["channel_visible_chars"] == 25
    assert visible["inline_reasoning_chars"] == 23

    partial = primary_output_filter_evidence(
        1129, 0, 440, inline_reasoning_chars=0,
        pre_filter_candidate_chars=1129,
    )
    assert partial["reason_code"] == "visible_candidate_partially_filtered"
    assert partial["channel_removed_chars"] == 689

    boundary_trim = primary_output_filter_evidence(
        873, 0, 268, inline_reasoning_chars=604,
        pre_filter_candidate_chars=269, channel_visible_raw_chars=269,
    )
    assert boundary_trim["reason_code"] == "visible_candidate_retained"
    assert boundary_trim["channel_removed_chars"] == 0
    assert boundary_trim["boundary_trimmed_chars"] == 1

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
        "pre_filter_candidate_chars": 12,
        "channel_removed_chars": 0,
        "boundary_trimmed_chars": 0,
        "channel_visible_chars": 12,
    }


def test_response_repetition_summary_detects_exact_duplicate_paragraphs_without_text():
    text = "Repeated response.\n\nRepeated response.\n\nAnother paragraph."
    safe = audit_safe_turn_summary(
        response_repetition_summary(text), current_turn_id="turn-1",
    )

    assert safe == {
        "type": "response_repetition_receipt",
        "quality": "present",
        "response_chars": len(text),
        "paragraph_count": 3,
        "exact_duplicate_paragraph_count": 1,
    }
    assert "Repeated response." not in str(safe)


def test_progressive_output_receipt_exposes_only_bounded_delivery_metrics():
    safe = audit_safe_turn_summary({
        "type": "progressive_output_receipt",
        "characters_released_before_finalization": 24,
        "first_sentence_ms": 52.4,
        "prefix_gate_blocked": False,
        "final_safety_ran": True,
        "private_text": "must not leak",
    }, current_turn_id="turn-1")

    assert safe == {
        "type": "progressive_output_receipt",
        "quality": "present",
        "characters_released_before_finalization": 24,
        "prefix_gate_blocked": False,
        "final_safety_ran": True,
        "first_sentence_ms": 52.4,
    }
    assert not any("text" in key for key in safe)


def test_primary_output_filter_lineage_follows_the_active_response_path():
    assert primary_output_filter_source_stage(
        fast_round_used=True, deterministic_response=True,
    ) == "fast_direct_answer"
    assert primary_output_filter_source_stage(
        fast_round_used=False, deterministic_response=True,
    ) == "deterministic_reasoning"
    assert primary_output_filter_source_stage(
        fast_round_used=False, deterministic_response=False,
    ) == "primary_generation_input"


def test_strips_well_formed_reasoning_and_keeps_final_answer():
    assert strip_private_reasoning("<think>private</think>Public answer") == "Public answer"
    assert strip_private_reasoning("<analysis>private</analysis>Public answer") == "Public answer"


def test_stream_private_markers_match_the_analysis_tags_removed_by_final_sanitizer():
    import re

    assert re.search(STREAM_PRIVATE_OPEN_PATTERN, "<analysis>private", re.IGNORECASE)
    assert re.search(STREAM_PRIVATE_CLOSE_PATTERN, "private</analysis>", re.IGNORECASE)


def test_stream_filter_keeps_private_markers_whole_across_every_chunk_boundary():
    for marker in STREAM_PRIVATE_MARKERS:
        sample = f"prefix{marker}private{marker}visible answer"
        for split_at in range(1, len(sample)):
            first, pending = hold_partial_private_marker_suffix(sample[:split_at])
            second, pending = hold_partial_private_marker_suffix(sample[split_at:], pending)
            reconstructed = first + second + pending
            assert reconstructed == sample
            closers = {
                "<think>": "</think>",
                "<analysis>": "</analysis>",
                "<tool_call>": "</tool_call>",
            }
            if marker in closers:
                closer = closers[marker]
                reasoning_sample = f"prefix{marker}private reasoning{closer}visible answer"
                expected = "prefixvisible answer"
                for reasoning_split in range(1, len(reasoning_sample)):
                    left, carry = hold_partial_private_marker_suffix(
                        reasoning_sample[:reasoning_split]
                    )
                    right, carry = hold_partial_private_marker_suffix(
                        reasoning_sample[reasoning_split:], carry
                    )
                    assert strip_private_reasoning(left + right + carry) == expected


def test_stream_parser_consumes_tool_call_channel_without_releasing_its_content():
    public, private, in_private, pending, orphaned = consume_private_stream_chunk(
        "<tool_call><function=Inner process>private prompt content</tool_call>answer"
    )
    assert "".join(public) == "answer"
    assert private == ["<function=Inner process>private prompt content"]
    assert not in_private
    assert pending == ""
    assert orphaned == ""


def test_stream_parser_holds_unclosed_tool_call_content_until_stream_end():
    public, private, in_private, pending, orphaned = consume_private_stream_chunk(
        "<tool_call><function=Inner process>private prompt content"
    )
    assert not "".join(public)
    assert private == []
    assert in_private
    assert pending == "<function=Inner process>private prompt content"
    assert orphaned == ""


def test_non_stream_sanitizer_removes_closed_or_unclosed_tool_call_content():
    assert strip_private_reasoning(
        "<tool_call>private prompt content</tool_call>answer"
    ) == "answer"
    assert strip_private_reasoning(
        "<tool_call>private prompt content"
    ) == ""


def test_stream_parser_consumes_multiple_private_blocks_in_one_chunk():
    public, private, in_private, pending, orphaned = consume_private_stream_chunk(
        "before<analysis>first</analysis>middle<think>second</think>after"
    )
    assert "".join(public) == "beforemiddleafter"
    assert private == ["first", "second"]
    assert not in_private
    assert pending == ""
    assert orphaned == ""


def test_stream_parser_keeps_private_state_across_every_open_and_close_boundary():
    sample = "before<analysis>first</analysis>middle<think>second</think>after"
    expected_public = "beforemiddleafter"
    expected_private = ["first", "second"]
    for split_at in range(1, len(sample)):
        carry = ""
        in_private = False
        pending = ""
        public_parts = []
        private_blocks = []
        for chunk in (sample[:split_at], sample[split_at:]):
            safe, carry = hold_partial_private_marker_suffix(chunk, carry)
            public, private, in_private, pending, orphaned = consume_private_stream_chunk(
                safe, in_private=in_private, private_buffer=pending,
            )
            public_parts.extend(public)
            private_blocks.extend(private)
            assert orphaned == ""
        assert carry == ""
        assert "".join(public_parts) == expected_public
        assert private_blocks == expected_private
        assert not in_private
        assert pending == ""


def test_strips_orphaned_reasoning_prefix_before_final_answer():
    assert strip_private_reasoning("private internal draft</think>Final answer") == "Final answer"


def test_orphaned_close_marker_counts_prior_chunks_reclassified_as_private():
    accumulated = ["private internal ", "draft"]
    orphaned_prefix = ""
    reclassified = join_orphaned_private_prefix(accumulated, orphaned_prefix)
    assert reclassified == "private internal draft"
    assert len(reclassified) == len("private internal draft")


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


def test_progressive_gate_releases_a_checked_word_boundary_before_sentence_end():
    class Safety:
        def __init__(self):
            self.checked = []

        def check_output_stream(self, text, user_id):
            self.checked.append((text, user_id))
            return None

    safety = Safety()
    gate = ProgressiveOutputGate(safety, "fred")

    assert gate.push("I am feeling") == ""
    assert gate.push("I am feeling steady") == "I am feeling "
    assert gate.delivered == "I am feeling "
    assert safety.checked[-1] == ("I am feeling steady", "fred")
    assert gate.remaining_after_final_check("I am feeling steady.") == "steady."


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


def test_progressive_gate_does_not_release_a_rejected_incomplete_word_prefix():
    class Safety:
        def check_output_stream(self, text, _user_id):
            return SimpleNamespace(triggered="unsafe" in text)

    gate = ProgressiveOutputGate(Safety(), "fred")
    assert gate.push("This starts unsafe") == ""
    assert gate.blocked
    assert gate.delivered == ""
