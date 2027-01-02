"""Sanitize private reasoning markers at model output boundaries."""

from __future__ import annotations

import re
import hashlib
import time
from typing import Any


_ESCAPED_CHANNEL_MARKER = re.compile(
    r"\\+\s*(</?(?:think|analysis)>)", re.IGNORECASE,
)
_PAIRED_PRIVATE_BLOCK = re.compile(
    r"<(think|analysis|tool_call)>[\s\S]*?</\1\s*>", re.IGNORECASE,
)
_PRIVATE_OPEN = re.compile(r"<(?:think|analysis|tool_call)>[\s\S]*$", re.IGNORECASE)
_PRIVATE_CLOSE = re.compile(r"</(?:think|analysis|tool_call)\s*>", re.IGNORECASE)
STREAM_PRIVATE_OPEN_PATTERN = (
    r"<(?:think|analysis|tool_call)>|<\|channel\|>|\[INST\]|<<SYS>>|<\|im_start\|>"
)
STREAM_PRIVATE_CLOSE_PATTERN = (
    r"\\?</(?:think|analysis|tool_call)>|\\?<\|/channel\|>|\\?\[/INST\]|"
    r"\\?<</SYS>>|\\?<\|im_end\|>"
)
STREAM_PRIVATE_MARKERS = (
    "<think>", "</think>", "<analysis>", "</analysis>",
    "<tool_call>", "</tool_call>",
    "<|channel|>", "<|/channel|>", "[INST]", "[/INST]",
    "<<SYS>>", "<</SYS>>", "<|im_start|>", "<|im_end|>",
)


def hold_partial_private_marker_suffix(
    text: str, pending: str = "",
) -> tuple[str, str]:
    """Keep a possible split marker intact across provider chunk boundaries.

    Only a suffix that is a proper prefix of a known private marker is held.
    The caller feeds the returned safe prefix into its normal stream parser,
    then passes the returned suffix back with the next provider chunk.
    """
    combined = str(pending or "") + str(text or "")
    max_prefix = min(
        len(combined), max((len(marker) for marker in STREAM_PRIVATE_MARKERS), default=1) - 1,
    )
    folded = combined.casefold()
    for suffix_length in range(max_prefix, 0, -1):
        suffix = folded[-suffix_length:]
        if any(marker.casefold().startswith(suffix) for marker in STREAM_PRIVATE_MARKERS):
            return combined[:-suffix_length], combined[-suffix_length:]
    return combined, ""


def consume_private_stream_chunk(
    text: str,
    *,
    in_private: bool = False,
    private_buffer: str = "",
) -> tuple[list[str], list[str], bool, str, str]:
    """Split every private block in one chunk while retaining parser state.

    Returns public fragments, completed private blocks, the new private-state
    flag, buffered private text, and text preceding any orphaned close marker.
    The caller must pass possible split marker suffixes through
    :func:`hold_partial_private_marker_suffix` first.
    """
    value = str(text or "")
    public_parts: list[str] = []
    private_blocks: list[str] = []
    orphaned_private_prefix = ""
    cursor = 0
    buffered_private = str(private_buffer or "")
    private_open = bool(in_private)

    while cursor < len(value):
        if private_open:
            close_match = re.search(STREAM_PRIVATE_CLOSE_PATTERN, value[cursor:], re.IGNORECASE)
            if close_match is None:
                buffered_private += value[cursor:]
                break
            close_start = cursor + close_match.start()
            buffered_private += value[cursor:close_start]
            private_blocks.append(buffered_private)
            buffered_private = ""
            private_open = False
            cursor += close_match.end()
            continue

        open_match = re.search(STREAM_PRIVATE_OPEN_PATTERN, value[cursor:], re.IGNORECASE)
        close_match = re.search(STREAM_PRIVATE_CLOSE_PATTERN, value[cursor:], re.IGNORECASE)
        open_start = cursor + open_match.start() if open_match else None
        close_start = cursor + close_match.start() if close_match else None

        if close_match is not None and (open_match is None or close_start < open_start):
            orphaned_private_prefix += value[cursor:close_start]
            public_parts.clear()
            cursor += close_match.end()
            continue

        if open_match is None:
            public_parts.append(value[cursor:])
            break

        public_parts.append(value[cursor:open_start])
        cursor += open_match.end()
        private_open = True
        buffered_private = ""

    return public_parts, private_blocks, private_open, buffered_private, orphaned_private_prefix


def join_orphaned_private_prefix(
    accumulated_public: list[str], orphaned_prefix: str,
) -> str:
    """Return all text reclassified as private by an orphaned close marker.

    A closing reasoning marker may arrive in a later provider chunk than its
    missing opening marker. In that case earlier public chunks are also
    discarded and must be included in the private-content receipt.
    """
    return "".join(str(part or "") for part in accumulated_public) + str(orphaned_prefix or "")


def strip_private_reasoning(text: str) -> str:
    """Return only user-facing text, including for malformed/orphan tags.

    Some local chat templates emit a reasoning prefix followed by a closing
    ``</think>`` marker but omit its opening marker. Treat the prefix as private
    instead of preserving it as visible answer text.
    """
    value = str(text or "")
    value = _ESCAPED_CHANNEL_MARKER.sub(r"\1", value)
    value = _PAIRED_PRIVATE_BLOCK.sub("", value)
    close = _PRIVATE_CLOSE.search(value)
    if close:
        value = value[close.end():]
    value = _PRIVATE_OPEN.sub("", value)
    return value.strip()


def primary_output_filter_evidence(
    provider_content_chars: int,
    reasoning_channel_chars: int,
    channel_visible_chars: int,
    *,
    inline_reasoning_chars: int = 0,
    pre_filter_candidate_chars: int | None = None,
    channel_visible_raw_chars: int | None = None,
    reasoning_only_suppressed: bool = False,
) -> dict[str, Any]:
    """Describe why provider output did or did not become a visible candidate.

    Counts are deliberately bounded metadata. The provider text and private
    reasoning are never copied into this receipt.
    """
    def bounded_count(value: Any) -> int:
        if isinstance(value, bool):
            return 0
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            return 0
        return max(0, min(parsed, 1_000_000))

    provider_chars = bounded_count(provider_content_chars)
    reasoning_chars = bounded_count(reasoning_channel_chars)
    visible_chars = bounded_count(channel_visible_chars)
    inline_chars = bounded_count(inline_reasoning_chars)
    pre_filter_chars = bounded_count(
        channel_visible_chars
        if pre_filter_candidate_chars is None else pre_filter_candidate_chars
    )
    raw_visible_chars = bounded_count(
        visible_chars
        if channel_visible_raw_chars is None else channel_visible_raw_chars
    )
    channel_removed_chars = max(0, pre_filter_chars - raw_visible_chars)
    boundary_trimmed_chars = max(0, raw_visible_chars - visible_chars)
    if reasoning_only_suppressed:
        reason_code = "reasoning_note_suppressed"
    elif visible_chars and channel_removed_chars:
        reason_code = "visible_candidate_partially_filtered"
    elif visible_chars:
        reason_code = "visible_candidate_retained"
    elif inline_chars or provider_chars:
        reason_code = "content_removed_by_channel_filter"
    elif reasoning_chars:
        reason_code = "reasoning_channel_only"
    else:
        reason_code = "provider_emitted_no_content"

    return {
        "type": "primary_output_filter_receipt",
        "reason_code": reason_code,
        "provider_content_chars": provider_chars,
        "reasoning_channel_chars": reasoning_chars,
        "inline_reasoning_chars": inline_chars,
        "pre_filter_candidate_chars": pre_filter_chars,
        "channel_removed_chars": channel_removed_chars,
        "boundary_trimmed_chars": boundary_trimmed_chars,
        "channel_visible_chars": visible_chars,
        "reasoning_only_suppressed": bool(reasoning_only_suppressed),
    }


def primary_output_filter_source_stage(
    *, fast_round_used: bool, deterministic_response: bool,
) -> str:
    """Return the stage that actually supplied the candidate to the filter."""
    if fast_round_used:
        return "fast_direct_answer"
    if deterministic_response:
        return "deterministic_reasoning"
    return "primary_generation_input"


def response_repetition_summary(text: str) -> dict[str, Any]:
    """Measure exact repeated paragraphs without storing response content."""
    value = str(text or "")
    paragraphs = [
        " ".join(paragraph.split())
        for paragraph in re.split(r"\n\s*\n", value)
        if paragraph.strip()
    ]
    counts: dict[str, int] = {}
    for paragraph in paragraphs:
        digest = hashlib.sha256(paragraph.encode("utf-8", errors="replace")).hexdigest()
        counts[digest] = counts.get(digest, 0) + 1
    return {
        "type": "response_repetition_receipt",
        "response_chars": min(len(value), 1_000_000),
        "paragraph_count": min(len(paragraphs), 10_000),
        "exact_duplicate_paragraph_count": min(
            sum(count - 1 for count in counts.values() if count > 1), 10_000,
        ),
    }


class ProgressiveOutputGate:
    """Release currently-safe word-boundary prefixes while preserving final approval.

    This is an early-delivery gate, not a replacement for the whole-response
    output check. The caller must still run final policy and semantic guards
    before delivering the terminal response.
    """

    _SENTENCE_END = re.compile(r"(?:[.!?…][\"'”’)]*(?:\s+|$)|\n+)")
    _MIN_PREFIX_CHARS = 16

    def __init__(self, safety: Any, user_id: str = "unknown"):
        self._safety = safety
        self._user_id = user_id
        self.started_at = time.perf_counter()
        self.first_release_ms: float | None = None
        self.delivered = ""
        self.blocked = False

    def push(self, accumulated: str) -> str:
        """Return newly completed sentence text only after prefix safety passes."""
        if self.blocked or self._safety is None:
            return ""

        visible = strip_private_reasoning(accumulated)
        if not visible.startswith(self.delivered):
            # A later channel marker changed text that was already visible;
            # stop progressive delivery and let final sanitation decide.
            self.blocked = True
            return ""

        checker = getattr(self._safety, "check_output_stream", None)
        if not callable(checker):
            self.blocked = True
            return ""
        try:
            result = checker(visible, self._user_id)
        except Exception:
            self.blocked = True
            return ""
        if result is not None and bool(getattr(result, "triggered", False)):
            self.blocked = True
            return ""

        release_end = 0
        for match in self._SENTENCE_END.finditer(visible):
            if match.end() > len(self.delivered):
                release_end = match.end()

        # Waiting for a full sentence makes a short one-sentence answer appear
        # only after the provider has finished generating it. Once the checked
        # prefix is long enough, release at the last complete word boundary.
        # Sentence boundaries remain preferred, and the final output check is
        # still authoritative for the complete answer.
        if release_end <= len(self.delivered):
            eligible_end = len(self.delivered) + self._MIN_PREFIX_CHARS
            if len(visible) >= eligible_end:
                word_boundary = visible.rfind(" ", len(self.delivered), len(visible))
                newline_boundary = visible.rfind("\n", len(self.delivered), len(visible))
                release_end = max(word_boundary, newline_boundary)
                if release_end > len(self.delivered):
                    # Include the whitespace delimiter so the next fragment
                    # begins cleanly and the final-prefix check stays exact.
                    release_end += 1
        if release_end <= len(self.delivered):
            return ""

        chunk = visible[len(self.delivered):release_end]
        self.delivered += chunk
        if self.first_release_ms is None:
            self.first_release_ms = round((time.perf_counter() - self.started_at) * 1000, 1)
        return chunk

    def remaining_after_final_check(self, approved_response: str) -> str:
        """Return the tail after final approval, or the whole approved replacement."""
        approved = str(approved_response or "")
        if self.delivered and approved.startswith(self.delivered):
            return approved[len(self.delivered):]
        return approved
