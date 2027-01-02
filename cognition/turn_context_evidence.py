"""Privacy-preserving provenance receipts for context injected into chat turns."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Iterable, Mapping


USER_PROFILE_PROVENANCE_POLICY = (
    "User-profile evidence policy: the named UserManager profile is the source for "
    "explicitly recorded user facts. A profile display name without a source receipt is "
    "only an identity label, not proof that the user explicitly stated that name. Treat "
    "only entries labeled 'User-stated' with a source receipt as explicit user statements; "
    "entries labeled legacy/unverified are "
    "not confirmed facts. The WorldModel behavioral interaction model, communication "
    "style estimates, inferred familiarity, relationship estimates, time-pattern estimates, "
    "conversation topics, and retrieved memories are separate evidence sources. Never "
    "present any of those estimates or memories as explicit facts stored in the named "
    "profile. When asked what is explicitly recorded, the authoritative named-profile "
    "provenance counts control: never infer an entry or its count from memories or another "
    "model. List only provenance-backed entries; if the count is zero, say there are none. "
    "Do not pad empty categories with generic legacy labels. Keep historical recall separate "
    "from profile facts."
)

_MEMORY_RETRIEVAL_LANES = {
    "primary", "user_authored", "personal", "visual", "event",
    "explicit_recall_secondary", "session_visual_buffer",
}


def _safe_memory_retrieval_lane(value: Any) -> str:
    lane = str(value or "unattributed")[:40]
    return lane if lane in _MEMORY_RETRIEVAL_LANES else "unattributed"


def tag_memory_retrieval_lane(
    memories: Iterable[Mapping[str, Any]], lane: str,
) -> list[dict[str, Any]]:
    """Copy retrieved rows with a bounded, auditable lane label."""
    safe_lane = _safe_memory_retrieval_lane(lane)
    return [dict(memory, retrieval_lane=safe_lane)
            for memory in memories if isinstance(memory, Mapping)]


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def _safe_profile_fact_scope(value: Any) -> dict[str, Any] | None:
    """Keep the semantic profile-category decision without query/profile text."""
    if not isinstance(value, dict):
        return None
    scope = str(value.get("scope") or "")
    if scope not in {"all", "preference", "dislike", "interest", "characteristic"}:
        scope = "all"
    status = str(value.get("status") or "")
    if status not in {
        "classified", "uncertain_includes_all", "router_unavailable_includes_all",
        "not_applicable", "unavailable",
    }:
        status = "unavailable"
    receipt: dict[str, Any] = {"scope": scope, "status": status}
    for key in ("top_similarity", "margin"):
        number = value.get(key)
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            numeric = float(number)
            if math.isfinite(numeric):
                receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
    scores = value.get("scores")
    if isinstance(scores, dict):
        safe_scores = {}
        for key, number in scores.items():
            if key not in {"preference", "dislike", "interest", "characteristic"}:
                continue
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    safe_scores[key] = round(max(-2.0, min(2.0, numeric)), 4)
        if safe_scores:
            receipt["scores"] = safe_scores
    if "not a probability" in str(value.get("score_semantics") or ""):
        receipt["score_semantics"] = "uncalibrated Nomic cosine score; not a probability"
    return receipt


def _safe_affect_cause_context(value: Any) -> dict[str, str]:
    """Keep bounded categorical affect provenance and discard arbitrary text."""
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, str] = {}
    for key in (
        "drive", "origin", "phase_from", "phase_to", "reason", "mechanism",
        "strong_threshold", "strong_fraction", "moderate_threshold",
        "moderate_fraction",
    ):
        token = str(value.get(key) or "").strip().casefold()
        limit = 32 if key in {"drive", "reason"} else 48
        if token and len(token) <= limit and re.fullmatch(r"[a-z0-9_.-]+", token):
            result[key] = token
    return result


def deterministic_reasoning_dependencies(
    *,
    selected: bool,
    memory_recall: bool = False,
    cognitive_audit_report: bool = False,
    planner_snapshot: bool = False,
    api_route_answer: bool = False,
    named_profile_facts: bool = False,
    source_provenance_report: bool = False,
    workspace_state_report: bool = False,
    affect_status_report: bool = False,
    personal_worldview_evidence: bool = False,
) -> tuple[str, ...]:
    """Return only the recorded inputs that actually support a direct answer."""
    if not selected:
        return ()
    sources = ["turn_input"]
    if memory_recall:
        sources.append("memory_recall_answer")
    if cognitive_audit_report:
        sources.append("cognitive_audit_status_report")
    if planner_snapshot:
        # The answer renderer consumes the snapshot; deterministic reasoning
        # consumes that rendered answer, preserving the intermediate causal edge.
        sources.append("planner_factual_answer")
    if api_route_answer:
        sources.append("api_route_answer")
    if named_profile_facts:
        sources.append("explicit_profile_facts_answer")
    if source_provenance_report:
        sources.append("turn_source_provenance_answer")
    if workspace_state_report:
        sources.append("global_workspace_state_answer")
    if affect_status_report:
        sources.append("affect_status_report")
    if personal_worldview_evidence:
        sources.append("personal_worldview_evidence_projection")
    return tuple(sources)


def verify_history_exchange_append(
    before: Iterable[Any], after: Iterable[Any], prompt: str, response: str,
) -> bool:
    """Verify an exchange append even when bounded history trims old entries.

    At the history cap an append can evict an equal number of older messages,
    so list length does not prove whether this exchange was recorded. Verify
    the final user/assistant entries by role, content, and object identity.
    """
    before_items = tuple(before) if isinstance(before, Iterable) else ()
    after_items = tuple(after) if isinstance(after, Iterable) else ()
    if len(after_items) < 2:
        return False
    previous_ids = {id(item) for item in before_items}
    user_entry, assistant_entry = after_items[-2:]
    if id(user_entry) in previous_ids or id(assistant_entry) in previous_ids:
        return False
    return (
        isinstance(user_entry, Mapping)
        and user_entry.get("role") == "user"
        and user_entry.get("content") == str(prompt or "")
        and isinstance(assistant_entry, Mapping)
        and assistant_entry.get("role") == "assistant"
        and assistant_entry.get("content") == str(response or "")
    )


def format_memory_for_prompt(memory: Mapping[str, Any], max_chars: int = 720) -> str:
    """Render stored conversation turns with explicit speaker provenance."""
    text = str(memory.get("text", "")).strip()
    limit = max(160, min(1200, int(max_chars)))
    memory_type = str(memory.get("memory_type", "memory"))[:40]
    if memory.get("source") == "legacy_episodic_user_source":
        user_text = str(memory.get("user_authored_text", "")).strip()
        return (
            "- [user-authored segment extracted from a legacy dialogue; "
            "assistant reply omitted]\n"
            "  USER MESSAGE (evidence of what the user asked or stated; "
            "a question alone does not establish its answer): "
            + user_text[:min(900, limit)]
        )[:limit]
    if memory_type == "user_message":
        user_text = re.sub(r"^User message:\s*", "", text, flags=re.IGNORECASE).strip()
        return (
            "- [separately indexed, user-authored message]\n"
            "  USER MESSAGE (evidence of what the user asked or stated; a question alone does not establish its answer): "
            + user_text[:min(900, limit)]
        )[:limit]
    match = re.match(r"^Conversation\s+[—–-]\s*User:\s*(.*)$", text, re.IGNORECASE | re.DOTALL)
    if not match:
        return f"- [{memory_type}] {text[:min(300, limit)]}"

    content = match.group(1)
    parts = re.split(r"\s+\|\s+(?:Lumina|Assistant):\s*", content, maxsplit=1, flags=re.IGNORECASE)
    user_text = parts[0].strip()[:360]
    assistant_text = parts[1].strip()[:300] if len(parts) > 1 else ""
    rendered = [
        "- [episodic dialogue record; speaker provenance preserved]",
        f"  USER MESSAGE (evidence of what the user asked or stated; a question alone does not establish its answer): {user_text}",
    ]
    if assistant_text:
        rendered.append(
            "  LUMINA REPLY (evidence only of what Lumina previously said; unverified and not proof of truth or agreement): "
            + assistant_text
        )
    result = "\n".join(rendered)
    return result[:limit]


def memory_embedding_text(text: str, memory_type: str = "") -> str:
    """Keep user-authored conversation embeddings free of assistant wording."""
    value = str(text or "").strip()
    if str(memory_type or "") == "user_message":
        return re.sub(r"^User message:\s*", "", value, flags=re.IGNORECASE).strip()
    return value


def memory_retrieval_evidence(
    query: str,
    memories: Iterable[Mapping[str, Any]],
    *,
    query_source: str = "user_input",
    attention_mode: str | None = None,
    retrieval_receipt: Mapping[str, Any] | None = None,
    explicit_recall: bool = False,
    candidate_count_before_recall_filter: int | None = None,
    candidate_memories_before_recall_filter: Iterable[Mapping[str, Any]] | None = None,
) -> dict:
    """Describe recalled candidates without copying their private text to traces."""
    candidates = []
    for memory in memories:
        text = str(memory.get("text", ""))
        has_user_message = bool(re.match(
            r"^\s*Conversation\s+[—–-]\s*User:", text, re.IGNORECASE
        )) or str(memory.get("memory_type", "")) == "user_message"
        has_assistant_reply = bool(re.search(
            r"\s+\|\s+(?:Lumina|Assistant):", text, re.IGNORECASE
        ))
        stable_key = str(memory.get("id") or memory.get("faiss_id") or text)
        relevance = memory.get("relevance")
        try:
            relevance = round(max(0.0, min(1.0, float(relevance))), 4)
        except (TypeError, ValueError, OverflowError):
            relevance = None
        candidates.append({
            "ref": _sha256(stable_key)[:20],
            "memory_tier": str(memory.get("memory_tier") or "unknown")[:24],
            "memory_type": str(memory.get("memory_type") or "unknown")[:40],
            "source": str(memory.get("source") or "memory_store")[:40],
            "retrieval_lane": _safe_memory_retrieval_lane(memory.get("retrieval_lane")),
            "timestamp_present": bool(memory.get("timestamp")),
            "relevance": relevance,
            "has_user_message": has_user_message,
            "has_assistant_reply": has_assistant_reply,
        })
    evidence = {
        "query_sha256": _sha256(str(query)),
        "query_source": str(query_source)[:32],
        "attention_mode": str(attention_mode or "unavailable")[:24],
        "explicit_recall": bool(explicit_recall),
        "candidate_count": len(candidates),
        "candidates": candidates,
    }
    if candidate_count_before_recall_filter is not None:
        try:
            evidence["candidate_count_before_recall_filter"] = max(
                0, min(1000, int(candidate_count_before_recall_filter))
            )
        except (TypeError, ValueError, OverflowError):
            evidence["candidate_count_before_recall_filter"] = len(candidates)
    if candidate_memories_before_recall_filter is not None:
        before_filter = []
        seen_refs = set()
        for memory in candidate_memories_before_recall_filter:
            if not isinstance(memory, Mapping):
                continue
            stable_key = str(memory.get("id") or memory.get("faiss_id") or memory.get("text") or "")
            ref = _sha256(stable_key)[:20]
            if not stable_key or ref in seen_refs:
                continue
            seen_refs.add(ref)
            before_filter.append({
                "ref": ref,
                "memory_type": str(memory.get("memory_type") or "unknown")[:40],
            })
            if len(before_filter) >= 24:
                break
        evidence["candidates_before_recall_filter"] = before_filter
    if isinstance(retrieval_receipt, Mapping):
        try:
            elapsed_ms = max(0.0, min(600000.0, float(retrieval_receipt.get("elapsed_ms", 0))))
        except (TypeError, ValueError, OverflowError):
            elapsed_ms = None
        try:
            vector_candidate_count = max(
                0, min(100000, int(retrieval_receipt.get("vector_candidate_count", 0)))
            )
        except (TypeError, ValueError, OverflowError):
            vector_candidate_count = 0
        try:
            primary_returned_count = max(
                0, min(100000, int(retrieval_receipt.get("returned_count", 0)))
            )
        except (TypeError, ValueError, OverflowError):
            primary_returned_count = 0
        evidence["retrieval"] = {
            "backend": str(retrieval_receipt.get("backend") or "unreported")[:24],
            "fallback_reason": str(retrieval_receipt.get("fallback_reason") or "")[:64],
            "vector_candidate_count": vector_candidate_count,
            "primary_returned_count": primary_returned_count,
            "final_pool_count": len(candidates),
            "elapsed_ms": elapsed_ms,
        }
        # Keep the actual FAISS vector-space identity visible in the audit
        # receipt.  The configured quality embedder is not necessarily the
        # model used by episodic memory (which may use the FAST tier).
        if str(retrieval_receipt.get("backend") or "") == "faiss":
            model = str(retrieval_receipt.get("embedding_model") or "")
            model = model.replace("\\", "/").rsplit("/", 1)[-1]
            model = re.sub(r"[^A-Za-z0-9._-]", "_", model)[:96]
            if model:
                evidence["retrieval"]["embedding_model"] = model
            dimension = retrieval_receipt.get("embedding_dim")
            if isinstance(dimension, int) and not isinstance(dimension, bool) and 0 < dimension <= 10000:
                evidence["retrieval"]["embedding_dim"] = dimension
    return evidence


def memory_prompt_injection_evidence(memories: Iterable[Mapping[str, Any]]) -> dict:
    """Identify which recalled records actually entered this turn's prompt."""
    injected = []
    for memory in memories:
        text = str(memory.get("text", ""))
        stable_key = str(memory.get("id") or memory.get("faiss_id") or text)
        injected.append({
            "ref": _sha256(stable_key)[:20],
            "memory_tier": str(memory.get("memory_tier") or "unknown")[:24],
            "memory_type": str(memory.get("memory_type") or "unknown")[:40],
            "retrieval_lane": _safe_memory_retrieval_lane(memory.get("retrieval_lane")),
        })
    return {"injected_count": len(injected), "records": injected[:12]}


def response_learning_evidence(receipt: Mapping[str, Any]) -> dict:
    """Keep persistence outcomes visible in traces without retaining message text."""
    def _count(name: str) -> int:
        try:
            return max(0, min(1000, int(receipt.get(name, 0))))
        except (TypeError, ValueError, OverflowError):
            return 0

    status = str(receipt.get("status") or "unreported")[:32]
    failed = receipt.get("failed_operations", [])
    if not isinstance(failed, (list, tuple)):
        failed = []
    kinds = receipt.get("memory_write_kinds", [])
    if not isinstance(kinds, (list, tuple)):
        kinds = []
    quality = "failed" if status == "failed" else "present" if status == "completed" else "unverified"
    return {
        "type": "response_learning_receipt",
        "status": status,
        "memory_write_count": _count("memory_write_count"),
        "memory_write_kinds": [str(item)[:40] for item in kinds[:8]],
        "memory_persisted_count": _count("memory_persisted_count"),
        "memory_deduplicated_count": _count("memory_deduplicated_count"),
        "personal_fact_attempted_count": _count("personal_fact_attempted_count"),
        "personal_fact_persisted_count": _count("personal_fact_persisted_count"),
        "durable_memory_scope": (
            str(receipt.get("durable_memory_scope"))
            if receipt.get("durable_memory_scope") in {"durable", "ephemeral_only"}
            else "unreported"
        ),
        "durable_memory_suppressed": bool(receipt.get("durable_memory_suppressed")),
        "failed_operations": [str(item)[:48] for item in failed[:8]],
        "quality": quality,
    }


def affect_learning_evidence(affect_read: Any, turn_id: str) -> dict:
    """Project a same-turn, model-backed affect result without retaining text."""
    actual_turn = str(getattr(affect_read, "turn_id", "") or "")
    source = str(getattr(affect_read, "source", "") or "")
    valence = str(getattr(affect_read, "valence", "") or "").casefold()
    accepted = (
        bool(turn_id)
        and actual_turn == str(turn_id)
        and source == "multilingual_embedding"
        and valence in {"positive", "neutral", "negative"}
    )
    return {
        "status": "assessed" if accepted else "unassessed",
        "source": source if accepted else "unassessed",
        "valence": valence if accepted else None,
        "arousal": None,
        "turn_id": str(turn_id or "")[:120],
    }


def profile_context_evidence(
    status: str, source: str, context: str, provenance_summary: Mapping[str, Any] | None = None,
) -> dict:
    """Fingerprint profile prompt material without exposing its contents."""
    status = str(status)
    quality_by_status = {
        "injected": "present",
        "fallback_identity_only": "present",
        "empty": "empty",
        "skipped_by_scope": "skipped",
        "skipped_by_subject": "skipped",
        "unavailable": "unavailable",
        "learning_pending": "unavailable",
        "failed": "failed",
    }
    result = {
        "status": status,
        "source": str(source),
        "context_sha256": _sha256(str(context)),
        "quality": quality_by_status.get(status, "unverified"),
    }
    if isinstance(provenance_summary, Mapping):
        def safe_count(value: Any) -> int:
            try:
                return max(0, min(100000, int(value)))
            except (TypeError, ValueError, OverflowError):
                return 0

        categories = {}
        raw_categories = provenance_summary.get("categories")
        if isinstance(raw_categories, Mapping):
            for category in ("preferences", "dislikes", "interests", "characteristics"):
                counts = raw_categories.get(category)
                if isinstance(counts, Mapping):
                    categories[category] = {
                        "explicit_user_stated": safe_count(counts.get("explicit_user_stated", 0)),
                        "legacy_unverified": safe_count(counts.get("legacy_unverified", 0)),
                    }
        result["provenance_summary"] = {
            "explicit_user_stated_entries": safe_count(
                provenance_summary.get("explicit_user_stated_entries", 0)
            ),
            "legacy_unverified_entries": safe_count(
                provenance_summary.get("legacy_unverified_entries", 0)
            ),
            "display_name_source": str(
                provenance_summary.get("display_name_source", "unknown")
            )[:40],
            "categories": categories,
        }
    return result


def audit_safe_turn_summary(
    value: Any, *, current_turn_id: str | None = None
) -> dict[str, Any] | None:
    """Expose bounded provenance fields while keeping private prompt/memory text hidden."""
    if not isinstance(value, Mapping):
        return None

    def safe_number(item: Any, *, low: float = -10.0, high: float = 10.0):
        if isinstance(item, bool):
            return None
        try:
            parsed = float(item)
        except (TypeError, ValueError, OverflowError):
            return None
        return round(parsed, 6) if math.isfinite(parsed) and low <= parsed <= high else None

    def safe_score_evidence(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, Mapping):
            return {}

        safe: dict[str, Any] = {}
        base = raw.get("base_signal")
        if isinstance(base, Mapping):
            name = re.sub(r"[^A-Za-z0-9_.:-]", "", str(base.get("name") or ""))[:48]
            score = safe_number(base.get("value"))
            if name and score is not None:
                safe["base_signal"] = {"name": name, "value": score}
        modifiers = raw.get("modifiers")
        if isinstance(modifiers, (list, tuple)):
            rows = []
            for item in modifiers[:8]:
                if not isinstance(item, Mapping):
                    continue
                name = re.sub(r"[^A-Za-z0-9_.:-]", "", str(item.get("name") or ""))[:48]
                score = safe_number(item.get("value"))
                if name and score is not None:
                    rows.append({"name": name, "value": score})
            if rows:
                safe["modifiers"] = rows
        before = safe_number(raw.get("score_before_persistence"))
        uncapped = safe_number(raw.get("uncapped_score"))
        cap = safe_number(raw.get("score_cap"), low=0.0, high=10.0)
        final = safe_number(raw.get("final_score"))
        if uncapped is not None:
            safe["uncapped_score"] = uncapped
        if cap is not None:
            safe["score_cap"] = cap
        if before is not None:
            safe["score_before_persistence"] = before
        for key in (
            "pre_penalty_score", "stagnation_penalty", "tie_break_noise",
            "unscaled_score", "score_scale",
        ):
            score = safe_number(raw.get(key))
            if score is not None:
                safe[key] = score
        if final is not None:
            safe["final_score"] = final
        persistence = raw.get("persistence")
        if isinstance(persistence, Mapping):
            multiplier = safe_number(persistence.get("multiplier"), low=0.0, high=10.0)
            if multiplier is not None:
                try:
                    cycle = max(0, min(100000, int(persistence.get("cycle", 0))))
                    limit = max(0, min(100000, int(persistence.get("limit", 0))))
                except (TypeError, ValueError, OverflowError):
                    cycle = limit = 0
                safe["persistence"] = {
                    "applied": persistence.get("applied") is True,
                    "multiplier": multiplier,
                    "cycle": cycle,
                    "limit": limit,
                }
        return safe

    def safe_selection_evidence(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, Mapping) or raw.get("policy") != "maximum_candidate_score":
            return {}
        try:
            count = max(1, min(10000, int(raw.get("candidate_count"))))
        except (TypeError, ValueError, OverflowError):
            return {}
        safe: dict[str, Any] = {"policy": "maximum_candidate_score", "candidate_count": count}
        for key in ("winner_score", "runner_up_score", "winning_margin"):
            if key == "runner_up_score" and raw.get(key) is None:
                safe[key] = None
                continue
            score = safe_number(raw.get(key))
            if score is None:
                return {}
            safe[key] = score
        return safe

    if value.get("type") == "foreground_worker_dispatch_receipt":
        queue_wait = safe_number(value.get("queue_wait_ms"), low=0.0, high=600000.0)
        duration = safe_number(value.get("duration_ms"), low=0.0, high=600000.0)
        thread_name = re.sub(r"[^A-Za-z0-9_.:-]", "", str(value.get("thread_name") or ""))[:80]
        operation = re.sub(r"[^A-Za-z0-9_.:-]", "", str(value.get("operation") or ""))[:64]
        receipt: dict[str, Any] = {
            "type": "foreground_worker_dispatch_receipt",
            "quality": "present" if queue_wait is not None and thread_name else "unverified",
            "thread_name": thread_name,
        }
        if operation:
            receipt["operation"] = operation
        if queue_wait is not None:
            receipt["queue_wait_ms"] = queue_wait
        if duration is not None:
            receipt["duration_ms"] = duration
        return receipt

    if value.get("type") == "organism_pre_interaction_timing":
        durations = value.get("durations_ms")
        safe_durations: dict[str, float] = {}
        if isinstance(durations, Mapping):
            for name, raw_duration in list(durations.items())[:12]:
                operation = re.sub(r"[^A-Za-z0-9_.:-]", "", str(name or ""))[:64]
                duration = safe_number(raw_duration, low=0.0, high=600000.0)
                if operation and duration is not None:
                    safe_durations[operation] = duration
        try:
            cycle = max(0, min(2**31 - 1, int(value.get("internal_loop_cycle_at_entry") or 0)))
            pending_count = max(0, min(1000, int(value.get("pending_thought_count") or 0)))
        except (TypeError, ValueError, OverflowError):
            cycle = pending_count = 0
        lock_held = value.get("internal_loop_lock_held_at_entry")
        receipt = {
            "type": "organism_pre_interaction_timing",
            "quality": "present" if safe_durations else "unverified",
            "duration_ms": safe_number(value.get("duration_ms"), low=0.0, high=600000.0),
            "durations_ms": safe_durations,
            "internal_loop_cycle_at_entry": cycle,
            "internal_loop_lock_held_at_entry": lock_held if isinstance(lock_held, bool) else None,
            "pending_thought_count": pending_count,
        }
        return receipt

    if value.get("type") == "primary_output_filter_receipt":
        reason_code = str(value.get("reason_code") or "")
        allowed_reasons = {
            "reasoning_note_suppressed", "visible_candidate_retained",
            "visible_candidate_partially_filtered",
            "content_removed_by_channel_filter", "reasoning_channel_only",
            "provider_emitted_no_content",
        }
        if reason_code not in allowed_reasons:
            reason_code = "provider_emitted_no_content"
        receipt: dict[str, Any] = {
            "type": "primary_output_filter_receipt",
            "quality": "present",
            "reason_code": reason_code,
            "reasoning_only_suppressed": value.get("reasoning_only_suppressed") is True,
        }
        for key in (
            "provider_content_chars", "reasoning_channel_chars", "inline_reasoning_chars",
            "pre_filter_candidate_chars", "channel_removed_chars", "boundary_trimmed_chars",
            "channel_visible_chars",
        ):
            count = value.get(key)
            if isinstance(count, int) and not isinstance(count, bool):
                receipt[key] = max(0, min(count, 1_000_000))
        return receipt

    if value.get("type") == "response_repetition_receipt":
        def bounded_count(raw: Any) -> int:
            if isinstance(raw, bool):
                return 0
            try:
                return max(0, min(int(raw), 1_000_000))
            except (TypeError, ValueError, OverflowError):
                return 0

        return {
            "type": "response_repetition_receipt",
            "quality": "present",
            "response_chars": bounded_count(value.get("response_chars")),
            "paragraph_count": bounded_count(value.get("paragraph_count")),
            "exact_duplicate_paragraph_count": bounded_count(
                value.get("exact_duplicate_paragraph_count")
            ),
        }

    if value.get("type") == "progressive_output_receipt":
        released = value.get("characters_released_before_finalization")
        if not isinstance(released, int) or isinstance(released, bool):
            released = 0
        first_release_ms = safe_number(
            value.get("first_sentence_ms"), low=0.0, high=600000.0,
        )
        blocked = value.get("prefix_gate_blocked")
        final_safety_ran = value.get("final_safety_ran")
        receipt = {
            "type": "progressive_output_receipt",
            "quality": "present" if first_release_ms is not None else "unverified",
            "characters_released_before_finalization": max(0, min(released, 1_000_000)),
            "prefix_gate_blocked": blocked if isinstance(blocked, bool) else None,
            "final_safety_ran": final_safety_ran if isinstance(final_safety_ran, bool) else None,
        }
        if first_release_ms is not None:
            receipt["first_sentence_ms"] = first_release_ms
        return receipt

    if value.get("type") == "semantic_turn_classification_receipt":
        allowed_statuses = {"classified", "uncertain", "unavailable"}
        status = str(value.get("status") or "unavailable")
        if status not in allowed_statuses:
            status = "unavailable"
        allowed_kinds = {
            "follow_up", "selection", "topic", "independent_topic", "profile_lookup",
            "history_recall", "social", "other", "uncertain", "unavailable",
            "delegated_choice", "decision", "prior_answer_content_recall",
            "prior_answer_revision", "external_research_required", "computation",
        }
        kind = str(value.get("kind") or "unavailable")
        if kind not in allowed_kinds:
            kind = "unavailable"
        source = str(value.get("source") or "")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}", source):
            source = "unavailable"
        receipt: dict[str, Any] = {
            "type": "semantic_turn_classification_receipt",
            "quality": "present" if status in {"classified", "uncertain"} else "unverified",
            "status": status,
            "kind": kind,
            "source": source,
        }
        for key in ("similarity", "margin"):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        return receipt

    if value.get("type") == "semantic_route_precedence_receipt":
        reason = str(value.get("reason_code") or "no_external_research_conflict")
        if reason not in {
            "external_research_precedence",
            "specific_affect_route_preserved",
            "no_external_research_conflict",
        }:
            reason = "no_external_research_conflict"
        return {
            "type": "semantic_route_precedence_receipt",
            "quality": "present",
            "external_research_selected": bool(
                value.get("external_research_selected")
            ),
            "specific_affect_route_preserved": bool(
                value.get("specific_affect_route_preserved")
            ),
            "generic_affect_routes_preempted": bool(
                value.get("generic_affect_routes_preempted")
            ),
            "social_affect_status_query": bool(
                value.get("social_affect_status_query")
            ),
            "historical_affect_followup_query": bool(
                value.get("historical_affect_followup_query")
            ),
            "reason_code": reason,
        }

    if value.get("type") == "empathy_read_receipt":
        allowed_scopes = {"self", "other", "unassessed"}
        allowed_scope_sources = {
            "turn_semantic_route", "multilingual_embedding", "unassessed",
        }
        allowed_affect_sources = {
            "explicit_self_report", "multilingual_embedding", "unassessed",
        }
        allowed_valences = {"positive", "neutral", "negative", "unassessed"}
        allowed_arousal = {"high", "medium", "low", "unassessed"}
        scope = str(value.get("affect_scope") or "unassessed")
        scope_source = str(value.get("affect_scope_source") or "unassessed")
        affect_source = str(value.get("affect_source") or "unassessed")
        valence = str(value.get("affect_valence") or "unassessed")
        arousal = str(value.get("affect_arousal") or "unassessed")
        if scope not in allowed_scopes:
            scope = "unassessed"
        if scope_source not in allowed_scope_sources:
            scope_source = "unassessed"
        if affect_source not in allowed_affect_sources:
            affect_source = "unassessed"
        if valence not in allowed_valences:
            valence = "unassessed"
        if arousal not in allowed_arousal:
            arousal = "unassessed"
        confidence = safe_number(value.get("affect_confidence"), low=0.0, high=1.0)
        scope_margin = safe_number(value.get("affect_scope_margin"), low=0.0, high=1.0)
        turn_id = str(value.get("turn_id") or "")
        turn_linked = bool(
            turn_id and (not current_turn_id or turn_id == current_turn_id)
        )
        return {
            "type": "empathy_read_receipt",
            "quality": "present" if scope != "unassessed" else "incomplete",
            "affect_scope": scope,
            "affect_scope_source": scope_source,
            "affect_source": affect_source,
            "affect_valence": valence,
            "affect_arousal": arousal,
            "affect_confidence": confidence,
            "affect_scope_margin": scope_margin,
            "turn_linked": turn_linked,
        }

    if value.get("type") == "response_language_delivery_receipt":
        language = str(value.get("language") or "auto").casefold().replace("_", "-")
        if not re.fullmatch(r"(?:[a-z]{2}(?:-[a-z]{2})?|auto)", language):
            language = "auto"
        position = str(value.get("position") or "")
        if position != "final_system_prompt_tail":
            position = "unverified"
        retained = value.get("instruction_retained") is True
        return {
            "type": "response_language_delivery_receipt",
            "quality": "present" if position == "final_system_prompt_tail" else "unverified",
            "language": language,
            "instruction_retained": retained,
            "position": position,
        }

    if value.get("type") == "response_style_delivery_receipt":
        verbosity = str(value.get("verbosity") or "unavailable")
        if verbosity not in {"concise", "verbose"}:
            verbosity = "unavailable"
        position = str(value.get("position") or "")
        if position != "final_system_prompt_tail":
            position = "unverified"
        word_limit = value.get("concise_word_limit")
        if not isinstance(word_limit, int) or isinstance(word_limit, bool):
            word_limit = None
        elif not 1 <= word_limit <= 500:
            word_limit = None
        return {
            "type": "response_style_delivery_receipt",
            "quality": "present" if position == "final_system_prompt_tail" else "unverified",
            "verbosity": verbosity,
            "concise_word_limit": word_limit,
            "first_person_self_reference": value.get("first_person_self_reference") is True,
            "instruction_retained": value.get("instruction_retained") is True,
            "position": position,
        }

    if value.get("type") == "interaction_pressure_receipt":
        status = str(value.get("status") or "unavailable")
        if status not in {"recorded", "no_pressure_change", "unavailable"}:
            status = "unavailable"
        turn_id = str(value.get("turn_id") or "")
        if current_turn_id and turn_id != current_turn_id:
            turn_id = ""
        receipt: dict[str, Any] = {
            "type": "interaction_pressure_receipt",
            "quality": "present",
            "status": status,
            "affect_eligible": value.get("affect_eligible") is True,
            "turn_linked": bool(turn_id),
            "pressure_changes": {},
            "event_receipts": [],
        }
        for drive in ("social", "expression"):
            raw_change = value.get("pressure_changes", {}).get(drive)
            if not isinstance(raw_change, Mapping):
                continue
            measured = {}
            for key in ("before", "after", "reduction"):
                try:
                    number = float(raw_change.get(key))
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(number) and 0.0 <= number <= 1.0:
                    measured[key] = round(number, 4)
            if len(measured) == 3:
                receipt["pressure_changes"][drive] = measured
        raw_events = value.get("event_receipts")
        if isinstance(raw_events, list):
            allowed_event_types = {"drive_satisfied", "tension_released"}
            allowed_affect_statuses = {
                "skipped_no_independent_affect_outcome", "already_counted",
                "applied", "missing_salience", "affect_engine_unavailable",
                "failed", "unreported",
            }
            for raw_event in raw_events[:4]:
                if not isinstance(raw_event, Mapping):
                    continue
                event_type = str(raw_event.get("event_type") or "")
                event_id = str(raw_event.get("event_id") or "")
                affect_status = str(raw_event.get("affect_status") or "unreported")
                if (event_type not in allowed_event_types
                        or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", event_id)
                        or affect_status not in allowed_affect_statuses):
                    continue
                drive = str(raw_event.get("drive") or "")
                if drive not in {"social", "expression"}:
                    continue
                try:
                    handlers_called = int(raw_event.get("handlers_called", 0))
                except (TypeError, ValueError, OverflowError):
                    handlers_called = 0
                safe_event = {
                    "event_type": event_type,
                    "event_id": event_id,
                    "drive": drive,
                    "handlers_called": max(0, min(100, handlers_called)),
                    "affect_eligible": raw_event.get("affect_eligible") is True,
                    "affect_status": affect_status,
                }
                for key in ("pressure_before", "pressure_after", "pressure_reduction"):
                    try:
                        number = float(raw_event.get(key))
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if math.isfinite(number) and 0.0 <= number <= 1.0:
                        safe_event[key] = round(number, 4)
                receipt["event_receipts"].append(safe_event)
        if not receipt["pressure_changes"]:
            receipt["quality"] = "incomplete"
        return receipt

    if value.get("type") == "dialogue_route_arbitration_receipt":
        route = str(value.get("route") or "")
        if route not in {
            "dialogue_response_revision", "profile_history_recall", "normal_conversation",
        }:
            route = "normal_conversation"
        reason = str(value.get("reason_code") or "")
        if reason not in {
            "sourced_response_revision_is_more_specific", "no_sourced_response_revision",
            "semantic_antecedent_selected", "ambiguous_turn_defaults_to_adjacent_exchange",
            "semantic_adjacent_reply_selected",
            "verbatim_assistant_quote_matched",
            "classified_prior_answer_content_recall",
        }:
            reason = "unavailable"
        receipt: dict[str, Any] = {
            "type": "dialogue_route_arbitration_receipt",
            "quality": "present",
            "route": route,
            "reason_code": reason,
            "overrode_profile_recall": value.get("overrode_profile_recall") is True,
            "response_revision": value.get("response_revision") is True,
            "antecedent_selected": value.get("antecedent_selected") is True,
            "adjacent_context_selected": value.get("adjacent_context_selected") is True,
            "historical_quote_supported": value.get("historical_quote_supported") is True,
            "shared_user_reference_source_selected": (
                value.get("shared_user_reference_source_selected") is True
            ),
            "response_revision_suppressed_by_shared_user_reference": (
                value.get("response_revision_suppressed_by_shared_user_reference") is True
            ),
        }
        source_count = value.get("shared_user_reference_source_count")
        if isinstance(source_count, int) and not isinstance(source_count, bool):
            receipt["shared_user_reference_source_count"] = max(0, min(source_count, 8))
        adjacent_reason = str(value.get("adjacent_context_reason_code") or "")
        if adjacent_reason in {
            "adjacent_exchange_not_selected", "no_preceding_exchange",
            "semantic_turn_kind_unavailable", "semantic_turn_kind_not_uncertain",
            "semantic_scores_unavailable", "semantic_scores_invalid",
            "act_ambiguity_is_not_relation_evidence",
            "semantic_support_below_context_threshold",
            "topic_follow_up_margin_not_ambiguous",
            "strong_topic_follow_up_ambiguity_defaults_to_adjacency",
        }:
            receipt["adjacent_context_reason_code"] = adjacent_reason
        for key in ("topic_similarity", "follow_up_similarity", "topic_follow_up_margin"):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-1.0, min(1.0, numeric)), 4)
        intent = str(value.get("semantic_memory_intent") or "")
        if intent in {"history_recall", "uncertain", "none", "profile_lookup"}:
            receipt["semantic_memory_intent"] = intent
        for key in ("user_source_ref", "assistant_source_ref"):
            source_ref = str(value.get(key) or "")
            if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", source_ref):
                receipt[key] = source_ref
        return receipt

    if value.get("type") in {
        "dialogue_source_quote_integrity_receipt",
        "dialogue_user_quote_integrity_receipt",
        "dialogue_source_quote_repair_receipt",
    }:
        receipt: dict[str, Any] = {
            "type": str(value.get("type")),
            "quality": "present",
        }
        status = str(value.get("status") or "")
        allowed_status = {
            "passed", "no_quoted_spans", "source_unavailable",
            "unsupported_quote", "repaired", "repair_failed",
        }
        if status in allowed_status:
            receipt["status"] = status
        for key in (
            "quoted_span_count", "unsupported_span_count",
            "redacted_span_count",
            "initial_unsupported_span_count", "repair_quoted_span_count",
            "repair_unsupported_span_count",
        ):
            count = value.get(key)
            if isinstance(count, int) and not isinstance(count, bool):
                receipt[key] = max(0, min(count, 1000))
        return receipt

    if value.get("type") == "dialogue_reference_revision_receipt":
        receipt: dict[str, Any] = {
            "type": "dialogue_reference_revision_receipt",
            "quality": "present",
            "route": "dialogue_response_revision",
        }
        selection = str(value.get("reference_selection") or "")
        if selection in {
            "semantic_antecedent", "semantic_adjacent_relation", "adjacent_exchange_default",
        }:
            receipt["reference_selection"] = selection
        route_reason = str(value.get("route_reason_code") or "")
        if route_reason in {
            "semantic_antecedent_selected",
            "ambiguous_turn_defaults_to_adjacent_exchange",
            "sourced_response_revision_is_more_specific",
        }:
            receipt["route_reason_code"] = route_reason
        source_ref = str(value.get("source_ref") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", source_ref):
            receipt["source_ref"] = source_ref
        for key in ("passage_fingerprint", "request_fingerprint"):
            fingerprint = str(value.get(key) or "")
            if re.fullmatch(r"[a-fA-F0-9]{64}", fingerprint):
                receipt[key] = fingerprint.lower()
        for key in (
            "source_is_unverified_conversation",
            "no_reason_in_source_must_be_reported",
            "historical_quote_supported",
        ):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        source_count = value.get("quote_source_message_count")
        if isinstance(source_count, int) and not isinstance(source_count, bool):
            receipt["quote_source_message_count"] = max(0, min(source_count, 20))
        return receipt

    if value.get("type") == "prior_assistant_claim_provenance_receipt":
        status = str(value.get("status") or "unknown")
        if status not in {"recorded", "not_recorded", "unknown"}:
            status = "unknown"
        validation = str(value.get("claim_validation") or "unknown")
        if validation not in {
            "not_independently_assessed", "scoped_only", "general_claim_reviewed", "unknown",
        }:
            validation = "unknown"
        receipt: dict[str, Any] = {
            "type": "prior_assistant_claim_provenance_receipt",
            "quality": "present" if status != "unknown" else "unverified",
            "status": status,
            "claim_validation": validation,
            "source_contexts_are_claim_evidence": False,
        }
        source_turn_id = str(value.get("source_turn_id") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", source_turn_id):
            receipt["source_turn_id"] = source_turn_id
        source_count = value.get("source_context_count")
        if isinstance(source_count, int) and not isinstance(source_count, bool):
            receipt["source_context_count"] = max(0, min(source_count, 16))
        return receipt

    if value.get("type") == "session_archive_context_receipt":
        receipt: dict[str, Any] = {
            "type": "session_archive_context_receipt",
            "quality": "present",
            "available": value.get("available") is True,
        }
        count = value.get("character_count")
        if isinstance(count, int) and not isinstance(count, bool):
            receipt["character_count"] = max(0, min(count, 10000))
        fingerprint = str(value.get("archive_fingerprint") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", fingerprint):
            receipt["archive_fingerprint"] = fingerprint.lower()
        return receipt

    if value.get("type") == "conversation_antecedent_resolution_receipt":
        status = str(value.get("resolution_status") or "unavailable")
        if status not in {
            "selected", "no_semantic_match", "ambiguous", "no_assistant_candidates",
            "no_scored_candidates", "empty_query", "embedding_failed", "unavailable",
            "not_attempted",
        }:
            status = "unavailable"
        receipt: dict[str, Any] = {
            "type": "conversation_antecedent_resolution_receipt",
            "quality": "present",
            "resolution_status": status,
        }
        reason_code = str(value.get("reason_code") or "")
        if reason_code in {
            "not_evaluated", "below_similarity_threshold",
            "candidate_margin_too_small", "source_question_relation_below_threshold",
            "semantic_assistant_antecedent_selected",
        }:
            receipt["reason_code"] = reason_code
        for key in (
            "candidate_count", "eligible_candidate_count",
            "source_question_rejected_count",
        ):
            count = value.get(key)
            if isinstance(count, int) and not isinstance(count, bool):
                receipt[key] = max(0, min(count, 18))
        candidate_scope = str(value.get("candidate_scope") or "")
        if candidate_scope in {
            "latest_assistant_only", "bounded_dialogue",
            "bounded_dialogue_and_archive",
        }:
            receipt["candidate_scope"] = candidate_scope
        source_kind = str(value.get("source_kind") or "")
        if source_kind in {
            "active_dialogue", "archive_summary", "semantic_candidate_set",
        }:
            receipt["source_kind"] = source_kind
        supporting = value.get("supporting_candidates")
        if isinstance(supporting, list):
            safe_candidates = []
            for item in supporting[:3]:
                if not isinstance(item, dict):
                    continue
                source_ref = str(item.get("source_ref") or "")
                kind = str(item.get("source_kind") or "")
                if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", source_ref):
                    continue
                if kind not in {"active_dialogue", "archive_summary"}:
                    continue
                candidate = {"source_ref": source_ref, "source_kind": kind}
                try:
                    similarity = float(item.get("similarity"))
                except (TypeError, ValueError, OverflowError):
                    similarity = None
                if similarity is not None and math.isfinite(similarity):
                    candidate["similarity"] = round(max(-1.0, min(1.0, similarity)), 4)
                question_ref = str(item.get("source_question_ref") or "")
                if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", question_ref):
                    candidate["source_question_ref"] = question_ref
                safe_candidates.append(candidate)
            receipt["supporting_candidates"] = safe_candidates
        for key in (
            "cache_hit_inputs", "cache_miss_inputs", "endpoint_requests", "endpoint_inputs",
        ):
            count = value.get(key)
            if isinstance(count, int) and not isinstance(count, bool):
                receipt[key] = max(0, min(count, 100000))
        for key in (
            "similarity", "margin", "source_question_similarity",
        ):
            try:
                number = float(value.get(key))
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(number):
                receipt[key] = round(max(-1.0, min(1.0, number)), 4)
        source_ref = str(value.get("source_ref") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", source_ref):
            receipt["source_ref"] = source_ref
        source_question_ref = str(value.get("source_question_ref") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", source_question_ref):
            receipt["source_question_ref"] = source_question_ref
        fingerprint = str(value.get("passage_fingerprint") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", fingerprint):
            receipt["passage_fingerprint"] = fingerprint.lower()
        space = str(value.get("embedding_space") or "")
        if space and len(space) <= 64:
            receipt["embedding_space"] = space
        return receipt

    if value.get("type") == "conversation_turn_scope_receipt":
        receipt: dict[str, Any] = {
            "type": "conversation_turn_scope_receipt",
            "quality": "present",
        }
        for key in (
            "dialogue_available", "prior_assistant_reply_included",
            "archive_summary_included", "selection_without_linked_source",
            "prior_user_request_included", "shared_user_reference_selected",
            "adjacent_reply_suppressed_by_shared_reference",
            "shared_user_reference_sources_retained",
        ):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        shared_refs = value.get("shared_user_reference_source_refs_in_scope")
        if isinstance(shared_refs, list):
            receipt["shared_user_reference_source_refs_in_scope"] = [
                ref for ref in shared_refs[:8]
                if isinstance(ref, str) and re.fullmatch(r"[a-f0-9]{20}", ref)
            ]
        candidate_count = value.get("retrieved_candidate_count")
        if isinstance(candidate_count, int) and not isinstance(candidate_count, bool):
            receipt["retrieved_candidate_count"] = max(0, min(candidate_count, 3))
        candidate_refs = value.get("retrieved_candidate_refs")
        if isinstance(candidate_refs, list):
            receipt["retrieved_candidate_refs"] = [
                str(ref)[:24] for ref in candidate_refs[:3]
                if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", str(ref or ""))
            ]
        candidate_kinds = value.get("retrieved_candidate_kinds")
        if isinstance(candidate_kinds, list):
            receipt["retrieved_candidate_kinds"] = [
                kind for kind in candidate_kinds[:3]
                if kind in {"active_dialogue", "archive_summary"}
            ]
        for key in ("semantic_status", "semantic_kind"):
            item = str(value.get(key) or "")
            if item and len(item) <= 32:
                receipt[key] = item
        selection_ref = str(value.get("dialogue_selection_source_ref") or "")
        if re.fullmatch(r"[a-f0-9]{20}", selection_ref):
            receipt["dialogue_selection_source_ref"] = selection_ref
        selection_label = str(value.get("dialogue_selection_option_label") or "")
        if re.fullmatch(r"[A-Z]|\d{1,2}", selection_label):
            receipt["dialogue_selection_option_label"] = selection_label
        if isinstance(value.get("dialogue_selection_source_in_scope"), bool):
            receipt["dialogue_selection_source_in_scope"] = value[
                "dialogue_selection_source_in_scope"
            ]
        context_source = str(value.get("context_source") or "")
        if context_source in {
            "verified_adjacent_exchange", "semantic_candidate_set",
            "retrieved_antecedent_or_native_scope", "shared_user_reference",
        }:
            receipt["context_source"] = context_source
        relation_status = str(value.get("adjacent_exchange_relation_status") or "")
        if relation_status in {"selected", "no_semantic_match", "unavailable", "not_checked"}:
            receipt["adjacent_exchange_relation_status"] = relation_status
        for key in (
            "adjacent_exchange_user_source_ref",
            "adjacent_exchange_assistant_source_ref",
        ):
            source_ref = str(value.get(key) or "")
            if re.fullmatch(r"[a-f0-9]{20}", source_ref):
                receipt[key] = source_ref
        antecedent_status = str(value.get("antecedent_resolution_status") or "")
        if antecedent_status in {
            "selected", "no_semantic_match", "ambiguous", "no_assistant_candidates",
            "no_scored_candidates", "empty_query", "embedding_failed", "unavailable",
            "not_attempted",
        }:
            receipt["antecedent_resolution_status"] = antecedent_status
        antecedent_ref = str(value.get("antecedent_source_ref") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", antecedent_ref):
            receipt["antecedent_source_ref"] = antecedent_ref
        source_ref = str(value.get("prior_assistant_source_ref") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", source_ref):
            receipt["prior_assistant_source_ref"] = source_ref
        archive_ref = str(value.get("archive_source_ref") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", archive_ref):
            receipt["archive_source_ref"] = archive_ref
        fingerprint = str(value.get("prior_assistant_reply_fingerprint") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", fingerprint):
            receipt["prior_assistant_reply_fingerprint"] = fingerprint.lower()
        request_fingerprint = str(value.get("prior_user_request_fingerprint") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", request_fingerprint):
            receipt["prior_user_request_fingerprint"] = request_fingerprint.lower()
        chars = value.get("prior_assistant_reply_chars")
        if isinstance(chars, int) and not isinstance(chars, bool):
            receipt["prior_assistant_reply_chars"] = max(0, min(chars, 1200))
        archive_fingerprint = str(value.get("archive_summary_fingerprint") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", archive_fingerprint):
            receipt["archive_summary_fingerprint"] = archive_fingerprint.lower()
        archive_chars = value.get("archive_summary_chars")
        if isinstance(archive_chars, int) and not isinstance(archive_chars, bool):
            receipt["archive_summary_chars"] = max(0, min(archive_chars, 1200))
        policy = str(value.get("reference_policy") or "")
        if policy in {
            "quoted_conditional_not_evidence", "native_history_only",
            "semantically_matched_unverified",
            "compressed_archive_summary_unverified",
        }:
            receipt["reference_policy"] = policy
        return receipt

    if value.get("type") == "shared_user_reference_receipt":
        status = str(value.get("status") or "unavailable")
        if status not in {"selected", "not_found", "not_checked"}:
            status = "unavailable"
        refs = value.get("source_refs")
        safe_refs = [
            ref for ref in refs[:8]
            if isinstance(ref, str) and re.fullmatch(r"[a-f0-9]{20}", ref)
        ] if isinstance(refs, list) else []
        count = value.get("source_count")
        if not isinstance(count, int) or isinstance(count, bool):
            count = len(safe_refs)
        scope = str(value.get("candidate_scope") or "")
        if scope != "bounded_user_authored_dialogue":
            scope = "unavailable"
        return {
            "type": "shared_user_reference_receipt",
            "quality": "present" if status in {"selected", "not_found"} else "unverified",
            "status": status,
            "candidate_scope": scope,
            "source_count": max(0, min(count, 8)),
            "source_refs": safe_refs,
            "adjacent_reply_cannot_replace_user_source": (
                value.get("adjacent_reply_cannot_replace_user_source") is True
            ),
        }

    if value.get("type") == "final_turn_scope_budget_receipt":
        refs = value.get("shared_user_reference_source_refs_in_scope")
        safe_refs = [
            ref for ref in refs[:8]
            if isinstance(ref, str) and re.fullmatch(r"[a-f0-9]{20}", ref)
        ] if isinstance(refs, list) else []
        count = value.get("shared_user_reference_source_count")
        if not isinstance(count, int) or isinstance(count, bool):
            count = 0
        return {
            "type": "final_turn_scope_budget_receipt",
            "quality": "present",
            "final_scope_present": value.get("final_scope_present") is True,
            "protected_tail_preserved": value.get("protected_tail_preserved") is True,
            "shared_user_reference_source_count": max(0, min(count, 8)),
            "shared_user_reference_source_refs_in_scope": safe_refs,
            "shared_user_reference_sources_retained": (
                value.get("shared_user_reference_sources_retained") is True
            ),
        }

    if value.get("type") == "provider_history_context_receipt":
        def bounded_count(key: str, *, maximum: int) -> int | None:
            raw = value.get(key)
            if isinstance(raw, bool):
                return None
            try:
                parsed = int(raw)
            except (TypeError, ValueError, OverflowError):
                return None
            return parsed if 0 <= parsed <= maximum else None

        count = bounded_count("provider_history_message_count", maximum=20)
        limit = bounded_count("history_message_limit", maximum=20)
        chars = bounded_count("provider_history_character_count", maximum=12000)
        reason = str(value.get("history_policy_reason") or "")
        if not re.fullmatch(r"[a-z0-9_]{1,80}", reason):
            reason = "unavailable"
        antecedent = str(value.get("antecedent_resolution_status") or "")
        if antecedent not in {
            "selected", "ambiguous", "no_semantic_match", "not_admitted",
            "unavailable", "embedding_failed", "not_attempted", "",
        }:
            antecedent = "unavailable"
        receipt = {
            "type": "provider_history_context_receipt",
            "quality": "present" if count is not None and limit is not None else "unverified",
            "provider_history_message_count": count,
            "history_message_limit": limit,
            "provider_history_character_count": chars,
            "history_policy_reason": reason,
            "antecedent_resolution_status": antecedent or "not_attempted",
            "durable_history_preserved": value.get("durable_history_preserved") is True,
        }
        relation_status = str(value.get("adjacent_exchange_relation_status") or "")
        if relation_status in {"selected", "no_semantic_match", "unavailable", "not_checked"}:
            receipt["adjacent_exchange_relation_status"] = relation_status
        for key in (
            "adjacent_exchange_user_source_ref",
            "adjacent_exchange_assistant_source_ref",
        ):
            source_ref = str(value.get(key) or "")
            if re.fullmatch(r"[a-f0-9]{20}", source_ref):
                receipt[key] = source_ref
        return receipt

    if value.get("type") == "semantic_intent_preflight_receipt":
        status = str(value.get("status") or "unavailable")
        if not re.fullmatch(r"[a-z0-9_]{1,64}", status):
            status = "unavailable"
        routes = []
        raw_routes = value.get("selected_routes")
        if isinstance(raw_routes, list):
            routes = sorted({
                str(item) for item in raw_routes[:32]
                if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", str(item or ""))
            })[:16]
        try:
            route_count = int(value.get("selected_route_count"))
        except (TypeError, ValueError, OverflowError):
            route_count = -1
        route_count = route_count if 0 <= route_count <= 64 else None
        space = str(value.get("embedding_space") or "")
        if space not in {"nomic_v1.5", "unavailable"}:
            space = "unavailable"
        route_evidence = {}
        raw_route_evidence = value.get("route_evidence")
        if isinstance(raw_route_evidence, dict):
            for name in (
                "global_workspace_state",
                "current_cognitive_focus",
                "current_focus_progress_evidence",
                "active_goal_plan_state",
                "active_goal_progress_interpretation",
                "affect_self_evidence",
            ):
                raw_route = raw_route_evidence.get(name)
                if not isinstance(raw_route, dict):
                    continue
                route_status = str(raw_route.get("status") or "unavailable")
                if not re.fullmatch(r"[a-z0-9_]{1,64}", route_status):
                    route_status = "unavailable"
                reason_code = str(raw_route.get("reason_code") or "unavailable")
                if not re.fullmatch(r"[a-z0-9_]{1,80}", reason_code):
                    reason_code = "unavailable"
                route = {
                    "status": route_status,
                    "selected": raw_route.get("selected") is True,
                    "reason_code": reason_code,
                }
                for metric in (
                    "positive_similarity", "negative_similarity", "margin",
                ):
                    raw_metric = raw_route.get(metric)
                    try:
                        number = float(raw_metric)
                    except (TypeError, ValueError, OverflowError):
                        number = float("nan")
                    route[metric] = (
                        round(number, 4)
                        if math.isfinite(number) and -2.0 <= number <= 2.0
                        else None
                    )
                route_evidence[name] = route
        return {
            "type": "semantic_intent_preflight_receipt",
            "quality": "present" if status != "unavailable" and route_count is not None else "unverified",
            "status": status,
            "embedding_space": space,
            "selected_routes": routes,
            "selected_route_count": route_count,
            "route_evidence": route_evidence,
            "score_semantics": "uncalibrated_similarity_not_probability",
        }

    if value.get("type") == "body_observation_intent_preflight_receipt":
        status = str(value.get("status") or "unavailable")
        if not re.fullmatch(r"[a-z0-9_]{1,64}", status):
            status = "unavailable"
        reason = str(value.get("reason_code") or "unavailable")
        if not re.fullmatch(r"[a-z0-9_]{1,80}", reason):
            reason = "unavailable"
        space = str(value.get("embedding_space") or "")
        if space not in {"nomic_v1.5", "unavailable"}:
            space = "unavailable"
        numeric: dict[str, float | None] = {}
        for key in ("positive_similarity", "margin"):
            raw = value.get(key)
            try:
                number = float(raw)
            except (TypeError, ValueError, OverflowError):
                number = float("nan")
            numeric[key] = round(number, 4) if math.isfinite(number) and -2.0 <= number <= 2.0 else None
        return {
            "type": "body_observation_intent_preflight_receipt",
            "quality": "present" if status != "unavailable" else "unverified",
            "status": status,
            "route": value.get("route") is True,
            "reason_code": reason,
            "embedding_space": space,
            **numeric,
        }

    if value.get("type") == "body_observation_route_arbitration_receipt":
        status = str(value.get("status") or "unavailable")
        if status not in {
            "deferred_to_semantic_route", "body_route_unopposed",
            "unavailable", "not_applicable_peer_scope",
        }:
            status = "unavailable"
        routes = []
        raw_routes = value.get("competing_semantic_routes")
        if isinstance(raw_routes, list):
            routes = sorted({
                str(item) for item in raw_routes[:32]
                if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", str(item or ""))
            })[:16]
        try:
            route_count = int(value.get("competing_semantic_route_count"))
        except (TypeError, ValueError, OverflowError):
            route_count = -1
        route_count = route_count if 0 <= route_count <= 64 else None
        return {
            "type": "body_observation_route_arbitration_receipt",
            "quality": "present" if status != "unavailable" and route_count is not None else "unverified",
            "status": status,
            "competing_semantic_routes": routes,
            "competing_semantic_route_count": route_count,
            "body_route_suppressed": value.get("body_route_suppressed") is True,
        }

    if value.get("type") == "conditional_prior_affect_scope_preflight_receipt":
        status = str(value.get("status") or "not_selected")
        if status not in {"selected", "not_selected"}:
            status = "unavailable"
        source_turn_id = str(value.get("source_turn_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", source_turn_id):
            source_turn_id = ""
        return {
            "type": "conditional_prior_affect_scope_preflight_receipt",
            "quality": "present" if status in {"selected", "not_selected"} else "unverified",
            "status": status,
            "source_turn_id": source_turn_id or None,
            "suppress_unrelated_cognitive_pressure": (
                value.get("suppress_unrelated_cognitive_pressure") is True
            ),
        }

    if value.get("type") == "cognitive_pressure_prompt_context_receipt":
        status = str(value.get("status") or "unverified")
        if status not in {"included", "suppressed_linked_prior_affect_scope"}:
            status = "unavailable"
        return {
            "type": "cognitive_pressure_prompt_context_receipt",
            "quality": "present" if status != "unavailable" else "unverified",
            "status": status,
            "suppressed": value.get("suppressed") is True,
        }

    if value.get("type") == "dialogue_selection_source_receipt":
        receipt: dict[str, Any] = {
            "type": "dialogue_selection_source_receipt",
            "quality": "present",
            "raw_dialogue_logged": False,
        }
        status = str(value.get("status") or "unavailable")
        if status in {
            "selected", "advisory_candidate", "no_structured_option_set", "unavailable",
        }:
            receipt["status"] = status
        semantic_status = str(value.get("semantic_status") or "")
        if semantic_status in {"classified", "uncertain"}:
            receipt["semantic_status"] = semantic_status
        semantic_kind = str(value.get("semantic_kind") or "")
        if semantic_kind in {"selection", "delegated_choice"}:
            receipt["semantic_kind"] = semantic_kind
        source_kind = str(value.get("source_kind") or "")
        if source_kind in {"active_dialogue_structured_options", "unavailable"}:
            receipt["source_kind"] = source_kind
        for key in ("source_ref", "source_question_ref"):
            ref = str(value.get(key) or "")
            if re.fullmatch(r"[a-f0-9]{20}", ref):
                receipt[key] = ref
        scheme = str(value.get("label_scheme") or "")
        if scheme in {"alpha", "numeric", "bullet"}:
            receipt["label_scheme"] = scheme
        selected_label = str(value.get("selected_option_label") or "")
        if re.fullmatch(r"[A-Z]|\d{1,2}", selected_label):
            receipt["selected_option_label"] = selected_label
        option_fingerprint = str(value.get("selected_option_fingerprint") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", option_fingerprint):
            receipt["selected_option_fingerprint"] = option_fingerprint.lower()
        for key, maximum in (
            ("option_count", 100), ("message_count", 20), ("character_count", 12000),
        ):
            count = value.get(key)
            if isinstance(count, int) and not isinstance(count, bool):
                receipt[key] = max(0, min(count, maximum))
        return receipt

    if value.get("type") == "dialogue_selection_scope_receipt":
        receipt = {
            "type": "dialogue_selection_scope_receipt",
            "quality": "present",
            "delivery_channel": "system_prompt",
        }
        status = str(value.get("status") or "")
        if status in {
            "applied", "advisory_candidate_applied", "omitted_prompt_budget",
        }:
            receipt["status"] = status
        if isinstance(value.get("advisory_candidate"), bool):
            receipt["advisory_candidate"] = value["advisory_candidate"]
        ref = str(value.get("source_ref") or "")
        if re.fullmatch(r"[a-f0-9]{20}", ref):
            receipt["source_ref"] = ref
        for key in ("source_present_after_budgeting", "requested_action_contract_present"):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        selected_label = str(value.get("selected_option_label") or "")
        if re.fullmatch(r"[A-Z]|\d{1,2}", selected_label):
            receipt["selected_option_label"] = selected_label
        return receipt

    if value.get("type") == "dialogue_continuity_capsule_receipt":
        receipt: dict[str, Any] = {
            "type": "dialogue_continuity_capsule_receipt",
            "quality": "present",
        }
        source_kind = str(value.get("source_kind") or "")
        if source_kind in {"active_dialogue", "archive_summary", "semantic_candidate_set"}:
            receipt["source_kind"] = source_kind
        candidates = value.get("candidate_refs")
        if isinstance(candidates, list):
            receipt["candidate_refs"] = [
                str(ref)[:24] for ref in candidates[:3]
                if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", str(ref or ""))
            ]
        kinds = value.get("candidate_kinds")
        if isinstance(kinds, list):
            receipt["candidate_kinds"] = [
                kind for kind in kinds[:3]
                if kind in {"active_dialogue", "archive_summary"}
            ]
        for key in (
            "source_ref", "source_question_ref", "source_answer_ref",
        ):
            source_ref = str(value.get(key) or "")
            if re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", source_ref):
                receipt[key] = source_ref
        summary_mode = str(value.get("summary_mode") or "")
        if summary_mode in {
            "extractive_role_attributed", "semantic_archive_excerpt",
            "semantic_candidate_set",
        }:
            receipt["summary_mode"] = summary_mode
        if isinstance(value.get("llm_summary_call"), bool):
            receipt["llm_summary_call"] = value["llm_summary_call"]
        chars = value.get("character_count")
        if isinstance(chars, int) and not isinstance(chars, bool):
            receipt["character_count"] = max(0, min(chars, 2000))
        return receipt

    if value.get("type") == "affect_checkin_prompt_delivery_receipt":
        return {
            "type": "affect_checkin_prompt_delivery_receipt",
            "quality": "present",
            **{
                key: value[key]
                for key in (
                    "semantic_route_required",
                    "affect_snapshot_included",
                    "scope_suppressed_by_prior_review",
                    "scope_suppressed_by_historical_query",
                    "compact_snapshot_retained",
                    "structured_snapshot_retained",
                    "route_selected",
                )
                if isinstance(value.get(key), bool)
            },
        }

    if value.get("type") == "historical_affect_followup_prompt_delivery_receipt":
        status = str(value.get("status") or "")
        if status not in {"retained", "missing"}:
            status = "unknown"
        receipt = {
            "type": "historical_affect_followup_prompt_delivery_receipt",
            "quality": "present",
            "status": status,
        }
        for key in (
            "source_note_retained",
            "correction_contract_retained",
            "query_scope_contract_retained",
            "prior_exchange_retained",
            "prior_exchange_available",
            "prior_source_record_retained",
            "current_affect_values_withheld",
            "protected_tail_preserved",
        ):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        for key in (
            "prior_exchange_user_source_ref",
            "prior_exchange_assistant_source_ref",
        ):
            ref = value.get(key)
            if isinstance(ref, str) and ref and len(ref) <= 24 and ref.isalnum():
                receipt[key] = ref
        chars = value.get("prior_exchange_chars")
        if isinstance(chars, int) and not isinstance(chars, bool):
            receipt["prior_exchange_chars"] = max(0, min(chars, 2400))
        source_turn_id = str(value.get("prior_source_turn_id") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", source_turn_id):
            receipt["prior_source_turn_id"] = source_turn_id
        cause_status = str(value.get("prior_source_cause_recording_status") or "")
        if cause_status in {
            "unavailable", "no_event_records", "events_without_recorded_cause",
            "internal_drive_tags_only", "mixed_recorded_attribution",
            "mixed_or_incomplete_cause_records",
        }:
            receipt["prior_source_cause_recording_status"] = cause_status
        event_count = value.get("prior_source_event_count")
        if isinstance(event_count, int) and not isinstance(event_count, bool):
            receipt["prior_source_event_count"] = max(0, min(event_count, 8))
        return receipt

    if value.get("type") == "historical_affect_source_evidence_receipt":
        status = str(value.get("status") or "")
        if status not in {"linked_source_record", "source_unavailable"}:
            status = "source_unavailable"
        cause_status = str(value.get("cause_recording_status") or "")
        if cause_status not in {
            "unavailable", "no_event_records", "events_without_recorded_cause",
            "internal_drive_tags_only", "mixed_recorded_attribution",
            "mixed_or_incomplete_cause_records",
        }:
            cause_status = "unavailable"
        receipt = {
            "type": "historical_affect_source_evidence_receipt",
            "quality": "present",
            "status": status,
            "cause_recording_status": cause_status,
        }
        try:
            receipt["event_count"] = max(0, min(8, int(value.get("event_count", 0))))
        except (TypeError, ValueError, OverflowError):
            receipt["event_count"] = 0
        source_turn_id = str(value.get("source_turn_id") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", source_turn_id):
            receipt["source_turn_id"] = source_turn_id
        linked_exchange_turn_id = str(value.get("linked_exchange_turn_id") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", linked_exchange_turn_id):
            receipt["linked_exchange_turn_id"] = linked_exchange_turn_id
        chain_type = str(value.get("evidence_chain_type") or "")
        if chain_type in {"direct_source_turn", "linked_historical_receipt"}:
            receipt["evidence_chain_type"] = chain_type
        try:
            chain_depth = int(value.get("evidence_chain_depth", 0))
        except (TypeError, ValueError, OverflowError):
            chain_depth = 0
        if 1 <= chain_depth <= 8:
            receipt["evidence_chain_depth"] = chain_depth
        for key in ("source_response_fingerprint", "context_fingerprint"):
            digest = str(value.get(key) or "")
            if re.fullmatch(r"[a-f0-9]{64}", digest):
                receipt[key] = digest
        raw_snapshot = value.get("modeled_affect_snapshot")
        if isinstance(raw_snapshot, Mapping):
            snapshot: dict[str, Any] = {}
            source = str(raw_snapshot.get("source") or "")
            if re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", source):
                snapshot["source"] = source
            raw_channels = raw_snapshot.get("channel_values")
            channels: dict[str, float] = {}
            if isinstance(raw_channels, Mapping):
                for raw_name, raw_number in list(raw_channels.items())[:32]:
                    name = str(raw_name or "").casefold()
                    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,47}", name):
                        continue
                    try:
                        number = float(raw_number)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if math.isfinite(number) and 0.0 <= number <= 1.0:
                        channels[name] = round(number, 4)
            snapshot["channel_values"] = dict(sorted(channels.items()))
            for axis_name in ("instant_affect", "slow_mood"):
                raw_axes = raw_snapshot.get(axis_name)
                axes: dict[str, float] = {}
                if isinstance(raw_axes, Mapping):
                    for axis in ("valence", "arousal"):
                        try:
                            number = float(raw_axes.get(axis))
                        except (TypeError, ValueError, OverflowError):
                            continue
                        lower = -1.0 if axis == "valence" else 0.0
                        if math.isfinite(number) and lower <= number <= 1.0:
                            axes[axis] = round(number, 4)
                snapshot[axis_name] = axes
            receipt["modeled_affect_snapshot"] = snapshot
        safe_events = []
        raw_events = value.get("events")
        if isinstance(raw_events, list):
            for event in raw_events[:8]:
                if not isinstance(event, Mapping):
                    continue
                safe_event: dict[str, Any] = {}
                for key, allowed in (
                    ("event_type", {"affect_regulation", "affect_appraisal", "affect_update", "drive_satisfied"}),
                    ("effect_relation", {"recorded_channel_delta_applied", "recorded_channel_update", "unknown"}),
                    ("cause_attribution", {"no_cause_recorded", "internal_drive_tag_only", "cause_recorded", "unknown"}),
                    ("current_turn_link", {"no_turn_id_recorded", "linked_to_current_turn", "not_established", "unknown"}),
                    ("current_turn_causal_link", {"not_established", "established", "unknown"}),
                ):
                    item = str(event.get(key) or "")
                    if item in allowed:
                        safe_event[key] = item
                drive_tag = str(event.get("recorded_drive_tag") or "").casefold()
                if re.fullmatch(r"[a-z0-9_]{1,32}", drive_tag):
                    safe_event["recorded_drive_tag"] = drive_tag
                source = str(event.get("source") or "")
                if re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", source):
                    safe_event["source"] = source
                if isinstance(event.get("external_cause_recorded"), bool):
                    safe_event["external_cause_recorded"] = event["external_cause_recorded"]
                age = event.get("age_seconds")
                if isinstance(age, (int, float)) and math.isfinite(float(age)):
                    safe_event["age_seconds"] = round(max(0.0, min(86400.0, float(age))), 2)
                if safe_event:
                    safe_events.append(safe_event)
        receipt["events"] = safe_events
        return receipt

    if value.get("type") == "goal_persistence_intent_receipt":
        receipt: dict[str, Any] = {
            "type": "goal_persistence_intent_receipt",
            "quality": "present",
        }
        for route in ("write", "verification", "progress"):
            route_flag = value.get(f"{route}_route")
            if isinstance(route_flag, bool):
                receipt[f"{route}_route"] = route_flag
            status = str(value.get(f"{route}_status") or "")
            allowed = {
                f"goal_persistence_{route}_intent",
                f"not_goal_persistence_{route}_intent",
                f"goal_persistence_{route}_intent_uncertain",
                "active_goal_progress_interpretation_intent",
                "not_active_goal_progress_interpretation_intent",
                "active_goal_progress_interpretation_intent_uncertain",
                "router_unavailable", "empty_input", "not_checked",
            }
            if status in allowed:
                receipt[f"{route}_status"] = status
            for suffix in ("positive_similarity", "negative_similarity", "margin"):
                key = f"{route}_{suffix}"
                number = value.get(key)
                if isinstance(number, (int, float)) and not isinstance(number, bool):
                    numeric = float(number)
                    if math.isfinite(numeric):
                        receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        reason = str(value.get("reason") or "")
        if reason in {
            "nearest_semantic_prototype_margin", "router_unavailable",
            "empty_input", "semantic_route_arbitration",
        }:
            receipt["reason"] = reason
        for route in ("write", "verification", "progress"):
            reason_value = str(value.get(f"{route}_reason") or "")
            if reason_value in {
                "nearest_semantic_prototype_margin", "router_unavailable",
                "empty_input", "semantic_route_arbitration",
            }:
                receipt[f"{route}_reason"] = reason_value
        return receipt

    # The shared semantic gate carries two independent routes (action
    # planning and abstract reasoning). Preserve only bounded enums/scores so
    # a live audit can tell which optional module was selected without
    # exposing the user's text or prototype prompts.
    abstract_route = value.get("abstract_reasoning")
    if isinstance(abstract_route, Mapping) and "route" in value:
        route = str(value.get("route") or "unknown")
        if route not in {"analyze", "skip"}:
            route = "unknown"
        status = str(value.get("status") or "unknown")
        if status not in {
            "semantic_action_candidate", "semantic_boundary_uncertain",
            "semantic_action_candidate_corroborated",
            "semantic_non_action_or_low_evidence", "router_unavailable",
            "empty_input", "unavailable", "unknown",
            "skipped_by_scope", "skipped_not_selected",
            "skipped_current_focus_report_scope", "skipped_focus_progress_report_scope",
            "skipped_workspace_state_report_scope", "skipped_active_goal_plan_report_scope",
            "skipped_delegated_conversational_choice_scope",
            "skipped_independent_conversational_topic_scope",
            "skipped_dialogue_follow_up_scope", "skipped_semantically_related_dialogue_scope",
        }:
            status = "unknown"
        nested_route = str(abstract_route.get("route") or "unknown")
        if nested_route not in {"analyze", "skip"}:
            nested_route = "unknown"
        nested_status = str(abstract_route.get("status") or "unknown")
        if nested_status not in {
            "semantic_abstract_candidate", "semantic_non_abstract_or_uncertain",
            "semantic_router_unavailable", "unknown",
        }:
            nested_status = "unknown"
        receipt = {
            "type": "goal_means_semantic_route_receipt",
            "quality": "present",
            "route": route,
            "status": status,
            "abstract_reasoning_route": nested_route,
            "abstract_reasoning_status": nested_status,
        }
        for key in ("positive_similarity", "negative_similarity", "margin"):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                number = float(number)
                if math.isfinite(number):
                    receipt[key] = round(max(-1.0, min(1.0, number)), 4)
        base_route = str(value.get("base_route") or "")
        if base_route in {"analyze", "skip"}:
            receipt["base_route"] = base_route
        base_status = str(value.get("base_status") or "")
        if base_status in {
            "semantic_action_candidate", "semantic_boundary_uncertain",
            "semantic_non_action_or_low_evidence", "router_unavailable",
            "empty_input", "unavailable", "unknown",
        }:
            receipt["base_status"] = base_status
        reason_code = str(value.get("reason_code") or "")
        if reason_code == "same_turn_decision_act_corroborates_goal_means_boundary":
            receipt["reason_code"] = reason_code
        corroboration = value.get("route_corroboration")
        if isinstance(corroboration, Mapping):
            if (
                corroboration.get("semantic_turn_kind") == "decision"
                and corroboration.get("semantic_turn_kind_source")
                == "cross_lingual_semantic_centroid"
            ):
                safe_corroboration: dict[str, Any] = {
                    "semantic_turn_kind": "decision",
                    "semantic_turn_kind_source": "cross_lingual_semantic_centroid",
                }
                for source_key, target_key in (
                    ("semantic_turn_kind_similarity", "semantic_turn_kind_similarity"),
                    ("semantic_turn_kind_margin", "semantic_turn_kind_margin"),
                    ("goal_means_positive_floor", "goal_means_positive_floor"),
                    ("goal_means_minimum_margin", "goal_means_minimum_margin"),
                ):
                    number = corroboration.get(source_key)
                    if isinstance(number, (int, float)) and not isinstance(number, bool):
                        number = float(number)
                        if math.isfinite(number):
                            safe_corroboration[target_key] = round(
                                max(-1.0, min(1.0, number)), 4,
                            )
                safe_corroboration["embedding_space"] = (
                    "same_semantic_space"
                    if corroboration.get("embedding_space_matched") is True
                    else "unverified"
                )
                safe_corroboration["embedding_space_matched"] = (
                    corroboration.get("embedding_space_matched") is True
                )
                safe_corroboration["score_semantics"] = (
                    "uncalibrated semantic cosine scores; not probabilities"
                )
                receipt["route_corroboration"] = safe_corroboration
        for key, source in (
            ("abstract_positive_similarity", "positive_similarity"),
            ("abstract_negative_similarity", "negative_similarity"),
            ("abstract_margin", "margin"),
        ):
            number = abstract_route.get(source)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                number = float(number)
                if math.isfinite(number):
                    receipt[key] = round(max(-1.0, min(1.0, number)), 4)
        if value.get("embedding_space") == "nomic_v1.5":
            receipt["embedding_space"] = "nomic_v1.5"
        return receipt

    # Research routing is a semantic decision, and its category is necessary
    # to audit whether a missing source should abstain or merely qualify an
    # otherwise answerable response. Expose only finite enums and counters.
    if value.get("type") == "research_decision_receipt":
        category = str(value.get("category") or "none")
        if category not in {"required", "advisory", "none"}:
            category = "none"
        mode = str(value.get("mode") or "unknown").casefold()
        if mode not in {"off", "auto", "always", "unknown"}:
            mode = "unknown"
        reason = str(value.get("reason") or "unknown")
        if reason not in {
            "semantic_judge", "semantic_judge_with_search_receipts",
            "semantic_judge_failed", "semantic_judge_unavailable",
            "decision_path_unavailable", "decision_path_error", "disabled", "skipped_by_policy",
            "skipped_explicit_user_opt_out", "research_disabled",
            "skipped_affect_self_report", "skipped_historical_affect_followup",
            "skipped_explicit_memory_recall", "skipped_peer_scope",
            "skipped_voice_mode",
            "required_without_semantic_act_corroboration",
            "semantic_computation_no_external_search",
            "semantic_continuing_commitment_no_external_search",
            "semantic_current_focus_no_external_search",
            "contextual_dialogue_selection_no_external_search",
            "semantic_external_evidence_required",
        }:
            reason = "unknown"
        semantic_turn_kind_status = str(
            value.get("semantic_turn_kind_status") or "unavailable"
        )
        if semantic_turn_kind_status not in {"classified", "uncertain", "unavailable"}:
            semantic_turn_kind_status = "unavailable"
        semantic_turn_kind = str(value.get("semantic_turn_kind") or "uncertain")
        if semantic_turn_kind not in {
            "topic", "decision", "follow_up", "feedback", "social", "instruction",
            "retrieval", "self_report", "selection", "independent_topic",
            "delegated_choice", "prior_answer_content_recall",
            "prior_answer_revision",
            "external_research_required", "computation", "uncertain",
        }:
            semantic_turn_kind = "uncertain"
        source_requirement_corroborated = bool(
            value.get("source_requirement_corroborated")
        )
        receipt = {
            "type": "research_decision_receipt",
            "quality": "present",
            "category": category,
            "sources_required": (
                bool(value.get("sources_required"))
                and category == "required"
                and source_requirement_corroborated
            ),
            "search_recommended": bool(value.get("search_recommended")),
            "semantic_judge_called": bool(value.get("semantic_judge_called")),
            "semantic_turn_kind_status": semantic_turn_kind_status,
            "semantic_turn_kind": semantic_turn_kind,
            "continuing_commitment_candidate": bool(
                value.get("continuing_commitment_candidate")
            ),
            "current_cognitive_focus_query": bool(
                value.get("current_cognitive_focus_query")
            ),
            "resolved_contextual_dialogue_selection": bool(
                value.get("resolved_contextual_dialogue_selection")
            ),
            "source_requirement_corroborated": source_requirement_corroborated,
            "mode": mode,
            "reason": reason,
        }
        error_type = str(value.get("error_type") or "")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", error_type):
            receipt["error_type"] = error_type
        return receipt

    if value.get("type") == "external_research_receipt":
        status = str(value.get("status") or "unknown")
        allowed_status = {
            "results_injected", "no_results", "failed", "disabled",
            "not_evaluated", "judge_skipped_search", "policy_skipped_search",
            "skipped_by_policy", "skipped_explicit_user_opt_out",
        }
        if status not in allowed_status:
            status = "unknown"
        mode = str(value.get("mode") or "unknown").casefold()
        if mode not in {"off", "auto", "always", "unknown"}:
            mode = "unknown"
        try:
            source_count = max(0, min(1000, int(value.get("source_count", 0) or 0)))
        except (TypeError, ValueError, OverflowError):
            source_count = 0
        try:
            provider_count = max(0, min(100, int(value.get("provider_count", 0) or 0)))
        except (TypeError, ValueError, OverflowError):
            provider_count = 0
        receipt = {
            "type": "external_research_receipt",
            "quality": "present",
            "attempted": bool(value.get("attempted")),
            "mode": mode,
            "status": status,
            "source_count": source_count,
            "provider_count": provider_count,
            "source_context_injected": bool(value.get("source_context_injected")),
        }
        retrieval_outcome = str(value.get("retrieval_outcome") or "unknown")
        if retrieval_outcome in {
            "ranked_results", "all_candidates_rejected", "no_candidates", "unknown",
        }:
            receipt["retrieval_outcome"] = retrieval_outcome

        def _safe_count_map(raw: Any, allowed_names: set[str]) -> dict[str, int]:
            if not isinstance(raw, dict):
                return {}
            safe: dict[str, int] = {}
            for name, count in raw.items():
                key = str(name or "")
                if key not in allowed_names:
                    continue
                if isinstance(count, bool):
                    continue
                try:
                    safe[key] = max(0, min(100, int(count)))
                except (TypeError, ValueError, OverflowError):
                    continue
            return safe

        provider_result_counts = _safe_count_map(
            value.get("provider_result_counts"),
            {"brave", "claude", "serpapi", "rss", "stealth"},
        )
        if provider_result_counts:
            receipt["provider_result_counts"] = provider_result_counts
        stealth_counts = _safe_count_map(
            value.get("stealth_subprovider_result_counts"),
            {"ddg_stealth", "bing_stealth"},
        )
        if stealth_counts:
            receipt["stealth_subprovider_result_counts"] = stealth_counts
        provider_statuses = value.get("stealth_subprovider_statuses")
        if isinstance(provider_statuses, dict):
            safe_statuses = {
                str(name): str(status)
                for name, status in provider_statuses.items()
                if str(name) in {"ddg_stealth", "bing_stealth"}
                and str(status) in {"completed", "failed"}
            }
            if safe_statuses:
                receipt["stealth_subprovider_statuses"] = safe_statuses
        feed_status_counts = value.get("feed_status_counts")
        allowed_feed_statuses = {
            "parsed", "http_403", "http_429", "http_5xx", "http_other",
            "failed:network", "failed:timeout", "failed:parse", "failed:other",
        }
        safe_feed_statuses = _safe_count_map(
            feed_status_counts, allowed_feed_statuses,
        )
        if safe_feed_statuses:
            receipt["feed_status_counts"] = safe_feed_statuses
        try:
            candidates_before_rank = max(
                0, min(1000, int(value.get("candidate_count_before_relevance", 0) or 0))
            )
        except (TypeError, ValueError, OverflowError):
            candidates_before_rank = 0
        receipt["candidate_count_before_relevance"] = candidates_before_rank
        try:
            context_chars = max(0, min(100000, int(value.get("source_context_characters", 0) or 0)))
        except (TypeError, ValueError, OverflowError):
            context_chars = 0
        receipt["source_context_characters"] = context_chars
        context_digest = str(value.get("source_context_sha256") or "")
        receipt["source_context_sha256"] = (
            context_digest if re.fullmatch(r"[a-f0-9]{64}", context_digest) else None
        )
        return receipt

    if value.get("type") == "prompt_source_route_arbitration_receipt":
        selected = str(value.get("selected_route") or "unknown")
        suppressed = str(value.get("suppressed_route") or "unknown")
        if selected not in {"required_research", "unknown"}:
            selected = "unknown"
        if suppressed not in {"prompt_source_provenance", "unknown"}:
            suppressed = "unknown"
        research_status = str(value.get("research_status") or "unknown")
        if research_status not in {"results_injected", "no_results", "failed", "unknown"}:
            research_status = "unknown"
        try:
            source_count = max(0, min(1000, int(value.get("source_count", 0) or 0)))
        except (TypeError, ValueError, OverflowError):
            source_count = 0
        return {
            "type": "prompt_source_route_arbitration_receipt",
            "quality": "present",
            "selected_route": selected,
            "suppressed_route": suppressed,
            "research_status": research_status,
            "source_count": source_count,
        }

    if value.get("type") == "external_research_context_receipt":
        status = str(value.get("status") or "unknown")
        if status not in {
            "results_injected", "no_results", "failed", "disabled",
            "not_evaluated", "judge_skipped_search", "policy_skipped_search",
            "skipped_by_policy", "skipped_explicit_user_opt_out",
        }:
            status = "unknown"
        try:
            context_chars = max(0, min(100000, int(value.get("context_characters", 0) or 0)))
        except (TypeError, ValueError, OverflowError):
            context_chars = 0
        digest = str(value.get("context_sha256") or "")
        receipt = {
            "type": "external_research_context_receipt",
            "quality": "present",
            "status": status,
            "attempted": bool(value.get("attempted")),
            "source_context_injected": bool(value.get("source_context_injected")),
            "context_characters": context_chars,
            "context_sha256": digest if re.fullmatch(r"[a-f0-9]{64}", digest) else None,
        }
        try:
            source_chars = max(0, min(100000, int(value.get("source_context_characters", 0) or 0)))
        except (TypeError, ValueError, OverflowError):
            source_chars = 0
        source_digest = str(value.get("source_context_sha256") or "")
        receipt["source_context_characters"] = source_chars
        receipt["source_context_sha256"] = (
            source_digest if re.fullmatch(r"[a-f0-9]{64}", source_digest) else None
        )
        return receipt

    if value.get("type") == "external_research_prompt_delivery_receipt":
        source_chars = value.get("source_context_characters", 0)
        try:
            source_chars = max(0, min(100000, int(source_chars or 0)))
        except (TypeError, ValueError, OverflowError):
            source_chars = 0
        digest = str(value.get("source_context_sha256") or "")
        return {
            "type": "external_research_prompt_delivery_receipt",
            "quality": "present",
            "source_context_retained": bool(value.get("source_context_retained")),
            "source_contract_retained": bool(value.get("source_contract_retained")),
            "protected_tail_preserved": bool(value.get("protected_tail_preserved")),
            "source_context_characters": source_chars,
            "source_context_sha256": digest if re.fullmatch(r"[a-f0-9]{64}", digest) else None,
        }

    if value.get("type") == "deterministic_response_selection":
        digest = str(value.get("response_sha256") or "")
        return {
            "type": "deterministic_response_selection",
            "quality": "present",
            "source_stage": (
                "research_unavailable_response"
                if value.get("source_stage") == "research_unavailable_response"
                else "unknown"
            ),
            "response_sha256": digest if re.fullmatch(r"[a-f0-9]{64}", digest) else None,
        }

    if value.get("type") == "response_format_revision_prompt_delivery_receipt":
        user_ref = re.sub(r"[^A-Za-z0-9_.:-]", "", str(value.get("target_question_ref") or ""))[:64]
        try:
            target_chars = max(0, min(1200, int(value.get("target_question_chars", 0))))
        except (TypeError, ValueError, OverflowError):
            target_chars = 0
        return {
            "type": "response_format_revision_prompt_delivery_receipt",
            "quality": "present",
            "contract_retained": bool(value.get("contract_retained")),
            "source_retained": bool(value.get("source_retained")),
            "source_verified": bool(value.get("source_verified")),
            "protected_tail_preserved": bool(value.get("protected_tail_preserved")),
            "target_question_ref": user_ref,
            "target_question_chars": target_chars,
            "max_sentences": max(1, min(2, int(value.get("max_sentences", 2) or 2))),
        }

    if value.get("type") in {
        "current_focus_source_projection_receipt",
        "current_focus_unavailable_answer_receipt",
    }:
        source_verified = value.get("source_verified") is True
        receipt: dict[str, Any] = {
            "type": str(value.get("type")),
            "quality": "present" if source_verified else "unverified",
            "source_verified": source_verified,
        }
        for key in ("answer_fingerprint", "focus_subject_sha256"):
            digest = str(value.get(key) or "")
            if re.fullmatch(r"[a-fA-F0-9]{64}", digest):
                receipt[key] = digest.lower()
        for key in ("source_kind", "source_origin"):
            item = str(value.get(key) or "")[:96]
            if item and re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", item):
                receipt[key] = item
        candidate_type = re.sub(
            r"[^A-Za-z0-9_.:-]", "", str(value.get("candidate_type") or ""),
        )[:48]
        if candidate_type:
            receipt["candidate_type"] = candidate_type
        selection_reason = " ".join(
            str(value.get("selection_reason") or "").split()
        )[:240]
        if selection_reason:
            receipt["selection_reason"] = selection_reason
        components = safe_score_evidence(value.get("score_components"))
        if components:
            receipt["score_components"] = components
        selection = safe_selection_evidence(value.get("selection_evidence"))
        if selection:
            receipt["selection_evidence"] = selection
        try:
            updated_at = float(value.get("source_updated_at"))
        except (TypeError, ValueError, OverflowError):
            updated_at = 0.0
        if math.isfinite(updated_at) and updated_at > 0:
            receipt["source_updated_at"] = updated_at
        return receipt

    if value.get("type") in {
        "current_cognitive_focus_context_receipt",
        "current_focus_answer_receipt",
        "current_focus_progress_answer_receipt",
    }:
        receipt_type = str(value.get("type"))
        source_verified = value.get("source_verified") is True
        receipt: dict[str, Any] = {
            "type": receipt_type,
            "quality": "present" if source_verified else "unverified",
            "source_verified": source_verified,
        }
        for key in (
            "source_kind", "source_origin", "source_status", "progress_status",
            "assessment_status", "goal_outcome_status", "evidence_status",
            "selected_answer_source", "candidate_type", "claim_validation",
        ):
            item = str(value.get(key) or "")[:96]
            if item and re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", item):
                receipt[key] = item
        selection_reason = " ".join(
            str(value.get("selection_reason") or "").split()
        )[:240]
        if selection_reason:
            receipt["selection_reason"] = selection_reason
        components = safe_score_evidence(value.get("score_components"))
        if components:
            receipt["score_components"] = components
        selection = safe_selection_evidence(value.get("selection_evidence"))
        if selection:
            receipt["selection_evidence"] = selection
        try:
            source_cycle = int(value.get("source_cycle"))
        except (TypeError, ValueError, OverflowError):
            source_cycle = 0
        if 0 < source_cycle <= 2**63 - 1:
            receipt["source_cycle"] = source_cycle
        for key in ("source_age_seconds", "source_updated_at"):
            try:
                number = float(value.get(key))
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(number) and number >= 0:
                receipt[key] = number
        for key in ("answer_fingerprint", "focus_subject_sha256"):
            digest = str(value.get(key) or "")
            if re.fullmatch(r"[a-fA-F0-9]{64}", digest):
                receipt[key] = digest.lower()
        return receipt

    if value.get("type") == "prior_focus_answer_grounding_receipt":
        status = str(value.get("status") or "unlinked")
        if status not in {
            "linked_focus_answer", "linked_unverified_focus_answer", "unlinked",
        }:
            status = "unlinked"
        cause_status = str(value.get("cause_status") or "unknown")
        if cause_status not in {"linked", "not_recorded_in_focus_answer_receipt", "unknown"}:
            cause_status = "unknown"
        receipt: dict[str, Any] = {
            "type": "prior_focus_answer_grounding_receipt",
            "quality": "present",
            "status": status,
            "cause_status": cause_status,
            "source_verified": value.get("source_verified") is True,
            "cause_evidence_available": value.get("cause_evidence_available") is True,
        }
        for key in (
            "prior_turn_id", "source_kind", "source_origin", "source_stage",
            "source_status", "candidate_type",
        ):
            item = str(value.get(key) or "")[:96]
            if item and re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", item):
                receipt[key] = item
        selection_reason = " ".join(
            str(value.get("selection_reason") or "").split()
        )[:240]
        if selection_reason:
            receipt["selection_reason"] = selection_reason
        components = safe_score_evidence(value.get("score_components"))
        if components:
            receipt["score_components"] = components
        selection = safe_selection_evidence(value.get("selection_evidence"))
        if selection:
            receipt["selection_evidence"] = selection
        try:
            source_cycle = int(value.get("source_cycle"))
        except (TypeError, ValueError, OverflowError):
            source_cycle = 0
        if 0 < source_cycle <= 2**63 - 1:
            receipt["source_cycle"] = source_cycle
        link_method = str(value.get("link_method") or "")
        if link_method in {
            "focus_answer_receipt", "final_response_receipt",
            "adjacent_answer_text", "adjacent_final_response_text",
        }:
            receipt["link_method"] = link_method
        link_reason = str(value.get("link_reason") or "")
        if link_reason in {
            "trace_unavailable", "no_prior_focus_receipt",
            "adjacent_answer_fingerprint_mismatch",
        }:
            receipt["link_reason"] = link_reason
        for key in ("recent_human_turn_count", "prior_focus_receipt_count"):
            try:
                receipt[key] = max(0, min(100, int(value.get(key, 0))))
            except (TypeError, ValueError, OverflowError):
                receipt[key] = 0
        for key in ("source_ref_available", "adjacent_answer_available"):
            receipt[key] = value.get(key) is True
        for key in ("answer_fingerprint", "cause_evidence_ref"):
            digest = str(value.get(key) or "")
            if re.fullmatch(r"[a-fA-F0-9]{64}", digest):
                receipt[key] = digest.lower()
        return receipt

    if value.get("type") == "prior_focus_followup_grounding_delivery_receipt":
        status = str(value.get("status") or "missing_after_prompt_budget")
        if status not in {"retained", "missing_after_prompt_budget"}:
            status = "missing_after_prompt_budget"
        cause_status = str(value.get("cause_status") or "unknown")
        if cause_status not in {"linked", "not_recorded_in_focus_answer_receipt", "unknown"}:
            cause_status = "unknown"
        receipt: dict[str, Any] = {
            "type": "prior_focus_followup_grounding_delivery_receipt",
            "quality": "present" if status == "retained" else "incomplete",
            "status": status,
            "cause_status": cause_status,
        }
        prior_turn_id = str(value.get("prior_turn_id") or "")
        if prior_turn_id and re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", prior_turn_id):
            receipt["prior_turn_id"] = prior_turn_id
        link_method = str(value.get("link_method") or "")
        if link_method in {
            "focus_answer_receipt", "final_response_receipt",
            "adjacent_answer_text", "adjacent_final_response_text",
        }:
            receipt["link_method"] = link_method
        digest = str(value.get("grounding_sha256") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            receipt["grounding_sha256"] = digest.lower()
        return receipt

    if value.get("type") == "prior_focus_cause_answer_receipt":
        status = str(value.get("status") or "unavailable")
        if status not in {"rendered_unrecorded_cause", "unavailable"}:
            status = "unavailable"
        cause_status = str(value.get("cause_status") or "unknown")
        if cause_status not in {"not_recorded_in_focus_answer_receipt", "unknown"}:
            cause_status = "unknown"
        receipt: dict[str, Any] = {
            "type": "prior_focus_cause_answer_receipt",
            "quality": "present" if status == "rendered_unrecorded_cause" else "unverified",
            "status": status,
            "cause_status": cause_status,
        }
        for key in ("prior_turn_id", "source_kind", "source_origin"):
            item = str(value.get(key) or "")[:96]
            if item and re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", item):
                receipt[key] = item
        digest = str(value.get("response_sha256") or "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            receipt["response_sha256"] = digest.lower()
        return receipt

    if value.get("type") == "current_cognitive_focus_prompt_delivery_receipt":
        source_status = str(value.get("source_status") or "unavailable")
        if source_status not in {
            "injected", "empty", "skipped_stale", "skipped_unverified_source",
            "skipped_unavailable", "skipped_by_scope", "failed", "unavailable",
        }:
            source_status = "unavailable"
        try:
            source_cycle = max(0, min(2**31 - 1, int(value.get("source_cycle") or 0)))
        except (TypeError, ValueError, OverflowError):
            source_cycle = 0
        try:
            age = float(value.get("source_age_seconds"))
            age = round(max(0.0, min(86400.0, age)), 3) if math.isfinite(age) else None
        except (TypeError, ValueError, OverflowError):
            age = None
        return {
            "type": "current_cognitive_focus_prompt_delivery_receipt",
            "quality": "present",
            "contract_retained": bool(value.get("contract_retained")),
            "protected_tail_preserved": bool(value.get("protected_tail_preserved")),
            "source_status": source_status,
            "source_cycle": source_cycle or None,
            "source_age_seconds": age,
        }

    if value.get("type") == "affect_self_report_prompt_delivery_receipt":
        return {
            "type": "affect_self_report_prompt_delivery_receipt",
            "quality": "present",
            "marker_retained": bool(value.get("marker_retained")),
            "full_affect_block_retained": bool(value.get("full_affect_block_retained")),
            "causal_contract_retained": bool(value.get("causal_contract_retained")),
            "protected_tail_requested": bool(value.get("protected_tail_requested")),
            "protected_tail_preserved": bool(value.get("protected_tail_preserved")),
        }

    if value.get("type") == "current_observation_availability_receipt":
        availability = str(value.get("availability") or "unavailable")
        if availability not in {
            "fresh", "stale_only", "no_current_evidence", "unavailable",
            "failed", "fresh_evidence_not_in_prompt",
        }:
            availability = "unavailable"
        receipt: dict[str, Any] = {
            "type": "current_observation_availability_receipt",
            "quality": "present",
            "source": "body_runtime",
            "availability": availability,
            "context_included": bool(value.get("context_included")),
        }
        context_scope = str(value.get("context_scope") or "")
        if context_scope in {
            "current_observation", "body_action", "skipped_non_body_intent",
            "not_requested",
        }:
            receipt["context_scope"] = context_scope
        for field_name in ("observation_count", "fresh_count", "stale_count"):
            number = value.get(field_name)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[field_name] = max(0, min(100000, number))
        phase = str(value.get("failure_phase") or "")
        if phase in {
            "resolve_adapter", "snapshot", "sensor_scope_selection",
            "format_selected_sensor", "classify_observation_intent",
            "format_body_observations", "read_body_brain_context",
            "append_body_prompt", "derive_observation_freshness",
            "workspace_source_metadata",
        }:
            receipt["failure_phase"] = phase
        exception_type = str(value.get("exception_type") or "").rsplit(".", 1)[-1]
        if exception_type and exception_type.replace("_", "").isalnum():
            receipt["exception_type"] = exception_type[:64]
        return receipt

    if value.get("type") == "global_workspace_prompt_receipt":
        try:
            source_count = max(
                0, min(100000, int(value.get("open_uncertainty_source_count", 0)))
            )
        except (TypeError, ValueError, OverflowError):
            source_count = 0
        refs = []
        raw_refs = value.get("uncertainty_source_refs")
        if isinstance(raw_refs, (list, tuple)):
            for raw_ref in raw_refs[:64]:
                ref = re.sub(r"[^A-Za-z0-9_.:-]", "", str(raw_ref or ""))[:96]
                if ref:
                    refs.append(ref)
        turns = []
        raw_turns = value.get("uncertainty_source_turn_ids")
        if isinstance(raw_turns, (list, tuple)):
            for raw_turn in raw_turns[:64]:
                turn = re.sub(r"[^A-Za-z0-9_.:-]", "", str(raw_turn or ""))[:96]
                if turn:
                    turns.append(turn)
        source_types = []
        raw_types = value.get("uncertainty_source_types")
        if isinstance(raw_types, (list, tuple)):
            for raw_type in raw_types[:32]:
                source_type = re.sub(r"[^A-Za-z0-9_.:-]", "", str(raw_type or ""))[:64]
                if source_type:
                    source_types.append(source_type)
        investigation_source_ids = []
        investigation_attempt_ids = []
        investigation_outcomes = []
        for field_name, target in (
            ("uncertainty_investigation_source_ids", investigation_source_ids),
            ("uncertainty_investigation_attempt_ids", investigation_attempt_ids),
            ("uncertainty_investigation_outcomes", investigation_outcomes),
        ):
            raw_items = value.get(field_name)
            if isinstance(raw_items, (list, tuple)):
                for raw_item in raw_items[:8]:
                    clean = re.sub(r"[^A-Za-z0-9_.:-]", "", str(raw_item or ""))[:96]
                    if clean:
                        target.append(clean)
        context_names = []
        raw_context_names = value.get("context_source_names")
        if isinstance(raw_context_names, (list, tuple)):
            for raw_name in raw_context_names[:64]:
                name = re.sub(r"[^A-Za-z0-9_.:-]", "", str(raw_name or ""))[:120]
                if name:
                    context_names.append(name)
        raw_context_fields = value.get("context_source_fields")
        context_fields = {}
        if isinstance(raw_context_fields, dict):
            for raw_source, raw_fields in list(raw_context_fields.items())[:64]:
                source = re.sub(r"[^A-Za-z0-9_.:-]", "", str(raw_source or ""))[:120]
                if not source or not isinstance(raw_fields, (list, tuple)):
                    continue
                context_fields[source] = [
                    re.sub(r"[^A-Za-z0-9_.:-]", "", str(field or ""))[:120]
                    for field in raw_fields[:64] if field
                ]
        suppressed_context_fields = []
        raw_suppressed = value.get("context_fields_suppressed")
        if isinstance(raw_suppressed, (list, tuple)):
            for item in raw_suppressed[:80]:
                if not isinstance(item, dict):
                    continue
                source = re.sub(
                    r"[^A-Za-z0-9_.:-]", "", str(item.get("source") or "")
                )[:120]
                field = re.sub(
                    r"[^A-Za-z0-9_.:-]", "", str(item.get("field") or "")
                )[:120]
                reason = re.sub(
                    r"[^A-Za-z0-9_.:-]", "", str(item.get("reason") or "")
                )[:40]
                safe_item = {"source": source, "field": field, "reason": reason}
                age = item.get("age_seconds")
                if isinstance(age, (int, float)) and not isinstance(age, bool) and math.isfinite(float(age)):
                    safe_item["age_seconds"] = max(0.0, min(315360000.0, float(age)))
                suppressed_context_fields.append(safe_item)

        receipt = {
            "type": "global_workspace_prompt_receipt",
            "quality": "present",
            "context_included": bool(value.get("context_included")),
            "workspace_focus_included": bool(value.get("workspace_focus_included")),
            "scope_reason": (
                value.get("scope_reason")
                if value.get("scope_reason") in {
                    "current_turn_workspace_context",
                    "prior_exchange_focus_followup",
                }
                else "unknown"
            ),
            "context_source_count": max(
                0, min(100000, int(value.get("context_source_count", len(context_names)) or 0))
            ),
            "context_source_names": context_names,
            "context_source_fields": context_fields,
            "context_contributions_included": bool(value.get("context_contributions_included")),
            "context_fields_included": bool(value.get("context_fields_included")),
            "context_fields_suppressed": suppressed_context_fields,
            "context_projection_fingerprint": re.sub(
                r"[^A-Fa-f0-9]", "", str(value.get("context_projection_fingerprint") or "")
            )[:64],
            "source_cycle": None,
            "age_cycles": None,
            "source_evidence_ref": re.sub(
                r"[^A-Fa-f0-9]", "", str(value.get("source_evidence_ref") or "")
            )[:64],
            "focus_type": re.sub(
                r"[^A-Za-z0-9_.:-]", "", str(value.get("focus_type") or "")
            )[:40],
            "focus_score": None,
            "focus_ref": re.sub(
                r"[^A-Fa-f0-9]", "", str(value.get("focus_ref") or "")
            )[:20],
            "open_uncertainty_source_count": source_count,
            "uncertainty_synthesis_included": bool(
                value.get("uncertainty_synthesis_included")
            ),
            "uncertainty_source_refs_truncated": bool(
                value.get("uncertainty_source_refs_truncated")
            ),
            "uncertainty_source_fingerprint": re.sub(
                r"[^A-Fa-f0-9]", "", str(value.get("uncertainty_source_fingerprint") or "")
            )[:64],
            "uncertainty_investigations_included": bool(
                value.get("uncertainty_investigations_included")
            ),
            "uncertainty_investigation_source_ids": investigation_source_ids,
            "uncertainty_investigation_attempt_ids": investigation_attempt_ids,
            "uncertainty_investigation_outcomes": investigation_outcomes,
            "uncertainty_investigation_fingerprint": re.sub(
                r"[^A-Fa-f0-9]", "", str(value.get("uncertainty_investigation_fingerprint") or "")
            )[:64],
            "uncertainty_source_refs": refs,
            "uncertainty_source_turn_ids": turns,
            "uncertainty_source_types": source_types,
        }
        for field_name in ("source_cycle", "age_cycles"):
            number = value.get(field_name)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[field_name] = max(0, min(1000000000, number))
        focus_score = value.get("focus_score")
        if (
            isinstance(focus_score, (int, float))
            and not isinstance(focus_score, bool)
            and math.isfinite(float(focus_score))
        ):
            receipt["focus_score"] = max(0.0, min(1.0, float(focus_score)))
        return receipt

    if value.get("type") == "global_workspace_state_snapshot_receipt":
        def _safe_names(raw: Any, limit: int = 32) -> list[str]:
            if not isinstance(raw, (list, tuple)):
                return []
            return [
                re.sub(r"[^A-Za-z0-9_.:-]", "", str(item or ""))[:120]
                for item in raw[:limit] if item
            ]

        def _safe_count(raw: Any) -> int:
            try:
                return max(0, min(100000, int(raw)))
            except (TypeError, ValueError, OverflowError):
                return 0

        snapshot = {
            "type": "global_workspace_state_snapshot_receipt",
            "quality": "present",
            "capture_status": str(value.get("capture_status") or "unverified")[:32],
            "focus_present": bool(value.get("focus_present")),
            "intention_present": bool(value.get("intention_present")),
            "context_source_names": _safe_names(value.get("context_source_names")),
            "broadcast_item_count": _safe_count(value.get("broadcast_item_count")),
            "broadcast_capacity": _safe_count(value.get("broadcast_capacity")),
            "broadcast_source_names": _safe_names(value.get("broadcast_source_names")),
            "recent_broadcast_count": _safe_count(value.get("recent_broadcast_count")),
            "uncertainty_total_count": _safe_count(value.get("uncertainty_total_count")),
            "uncertainty_open_count": _safe_count(value.get("uncertainty_open_count")),
            "uncertainty_resolved_count": _safe_count(value.get("uncertainty_resolved_count")),
            "uncertainty_source_fingerprint": re.sub(
                r"[^A-Fa-f0-9]", "",
                str(value.get("uncertainty_source_fingerprint") or ""),
            )[:64],
            "uncertainty_investigations_included": bool(
                value.get("uncertainty_investigations_included")
            ),
            "uncertainty_investigation_source_ids": _safe_names(
                value.get("uncertainty_investigation_source_ids"), limit=5,
            ),
            "uncertainty_investigation_attempt_ids": _safe_names(
                value.get("uncertainty_investigation_attempt_ids"), limit=5,
            ),
            "uncertainty_investigation_outcomes": _safe_names(
                value.get("uncertainty_investigation_outcomes"), limit=5,
            ),
            "uncertainty_investigation_fingerprint": re.sub(
                r"[^A-Fa-f0-9]", "",
                str(value.get("uncertainty_investigation_fingerprint") or ""),
            )[:64],
            "snapshot_fingerprint": re.sub(
                r"[^A-Fa-f0-9]", "", str(value.get("snapshot_fingerprint") or "")
            )[:64],
        }
        return snapshot

    if value.get("type") == "prompt_context_component_timing_receipt":
        receipt: dict[str, Any] = {
            "type": "prompt_context_component_timing_receipt",
            "quality": "present",
            "status": "measured" if value.get("status") == "measured" else "unverified",
        }
        if value.get("measurement") == (
            "sequential elapsed time by named code segment; includes nested calls"
        ):
            receipt["measurement"] = "sequential_segment_elapsed_includes_nested_calls"
        for key in ("overall_ms", "budget_finalize_ms"):
            number = safe_number(value.get(key), low=0.0, high=600000.0)
            if number is not None:
                receipt[key] = number
        allowed_components = {
            "self_model_fragment", "identity_grounding", "phenomenal_binding",
            "energy_and_arbitration_context", "global_workspace_context",
            "attention_context_and_snapshot", "homeostasis_and_metacognition",
            "self_correction_context", "narrative_identity_context",
            "introspective_observer_context", "behavioral_user_model_context",
            "pressure_system_context", "ethical_context",
            "active_empathy_context", "creative_divergence_context",
            "communication_calibrator_context",
            "memory_ethics_empathy_creativity_communication",
            "experiential_learning_context", "social_skill_and_preference_context",
            "autonomy_identity_and_remaining_modules",
        }
        raw_components = value.get("components_ms")
        if isinstance(raw_components, Mapping):
            components: dict[str, float] = {}
            for name, raw_duration in raw_components.items():
                name = str(name)
                if name not in allowed_components:
                    continue
                duration = safe_number(raw_duration, low=0.0, high=600000.0)
                if duration is not None:
                    components[name] = duration
            if components:
                receipt["components_ms"] = components
        raw_budget_components = value.get("budget_components_ms")
        if isinstance(raw_budget_components, Mapping):
            budget_components: dict[str, float] = {}
            for name in ("assemble_ms", "save_enqueue_ms", "receipt_build_ms"):
                duration = safe_number(
                    raw_budget_components.get(name), low=0.0, high=600000.0,
                )
                if duration is not None:
                    budget_components[name] = duration
            if budget_components:
                receipt["budget_components_ms"] = budget_components
        raw_workspace_snapshot = value.get("workspace_snapshot")
        if isinstance(raw_workspace_snapshot, Mapping):
            workspace_snapshot: dict[str, float | int] = {}
            for name in ("lock_wait_ms", "copy_ms"):
                duration = safe_number(
                    raw_workspace_snapshot.get(name), low=0.0, high=600000.0,
                )
                if duration is not None:
                    workspace_snapshot[name] = duration
            try:
                records_copied = max(0, min(
                    1_000_000,
                    int(raw_workspace_snapshot.get("uncertainty_records_copied", 0)),
                ))
            except (TypeError, ValueError, OverflowError):
                records_copied = 0
            workspace_snapshot["uncertainty_records_copied"] = records_copied
            if workspace_snapshot:
                receipt["workspace_snapshot"] = workspace_snapshot
        return receipt

    if value.get("type") == "body_action_gate_receipt":
        trigger = str(value.get("classifier_trigger") or "unknown")
        if trigger not in {
            "pending_plan", "body_action_candidate", "no_body_action_candidate",
            "semantic_non_action", "semantic_action_candidate",
            "semantic_action_uncertain", "read_only_factual_question",
            "semantic_current_observation", "bare_body_clarification",
            "developmental_audit_route", "disabled_by_policy", "unknown",
        }:
            trigger = "unknown"
        allowed_routes = {
            "body_diagnostic", "body_action", "normal", "confirm", "cancel",
            "new_action", "body_status", "unreported",
        }
        route = str(value.get("classifier_route") or "")
        confirmation_route = str(value.get("confirmation_probe_route") or "")
        receipt = {
            "type": "body_action_gate_receipt",
            "quality": "present",
            "action_detected": bool(value.get("action_detected")),
            "allowed": bool(value.get("allowed")),
            "pending_plan_present": bool(value.get("pending_plan_present")),
            "classifier_invoked": bool(value.get("classifier_invoked")),
            "classifier_trigger": trigger,
        }
        if route in allowed_routes:
            receipt["classifier_route"] = route
        if isinstance(value.get("confirmation_probe_invoked"), bool):
            receipt["confirmation_probe_invoked"] = value["confirmation_probe_invoked"]
        if confirmation_route in allowed_routes:
            receipt["confirmation_probe_route"] = confirmation_route
        action_status = str(value.get("action_intent_status") or "")
        if action_status in {
            "body_action_candidate", "non_body_action_intent",
            "action_intent_uncertain", "action_intent_unavailable",
        }:
            receipt["action_intent_status"] = action_status
        if isinstance(value.get("action_intent_route"), bool):
            receipt["action_intent_route"] = value["action_intent_route"]
        for score_name in (
            "action_positive_similarity", "action_negative_similarity", "action_margin",
        ):
            score = value.get(score_name)
            if isinstance(score, (int, float)) and -2.0 <= float(score) <= 2.0:
                receipt[score_name] = round(float(score), 4)
        reason_code = str(value.get("reason_code") or "")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", reason_code):
            receipt["reason_code"] = reason_code
        return receipt

    if value.get("type") == "body_source_sufficiency_receipt":
        availability = str(value.get("source_availability") or "unavailable")
        if availability not in {
            "fresh", "stale_only", "no_current_evidence", "unavailable",
            "failed", "fresh_evidence_not_in_prompt",
        }:
            availability = "unavailable"
        intent_status = str(value.get("intent_status") or "unavailable")
        if intent_status not in {
            "body_observation_intent", "non_body_observation_intent",
            "intent_uncertain", "router_unavailable", "empty_input",
        }:
            intent_status = "unavailable"
        receipt = {
            "type": "body_source_sufficiency_receipt",
            "quality": "present",
            "source_availability": availability,
            "intent_status": intent_status,
            "route": bool(value.get("route")),
        }
        for key in ("positive_similarity", "negative_similarity", "margin"):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                number = float(number)
                if math.isfinite(number):
                    receipt[key] = round(max(-1.0, min(1.0, number)), 4)
        if value.get("embedding_space") == "nomic_v1.5":
            receipt["embedding_space"] = "nomic_v1.5"
        if value.get("reason_code") in {
            "cross_lingual_semantic_centroid_margin", "router_unavailable",
            "empty_input", "unknown",
        }:
            receipt["reason_code"] = value["reason_code"]
        return receipt

    if value.get("type") == "body_observation_answer_receipt":
        availability = str(value.get("source_availability") or "unavailable")
        if availability not in {
            "stale_only", "no_current_evidence", "unavailable", "failed",
            "fresh_evidence_not_in_prompt",
        }:
            availability = "unavailable"
        return {
            "type": "body_observation_answer_receipt",
            "quality": "present",
            "source_availability": availability,
            "validation_method": "deterministic_body_observation_availability_projection",
        }

    if value.get("type") == "body_observation_validation_receipt":
        availability = str(value.get("source_availability") or "unavailable")
        if availability not in {
            "stale_only", "no_current_evidence", "unavailable", "failed",
            "fresh_evidence_not_in_prompt",
        }:
            availability = "unavailable"
        return {
            "type": "body_observation_validation_receipt",
            "quality": "present",
            "source_availability": availability,
            "intent_status": (
                str(value.get("intent_status"))
                if value.get("intent_status") in {
                    "body_observation_intent", "non_body_observation_intent",
                    "intent_uncertain", "router_unavailable", "empty_input",
                } else "unavailable"
            ),
            "route": bool(value.get("route")),
            "validation_method": "exact_body_source_availability_abstention",
            "response_matched_source": bool(value.get("response_matched_source")),
            "final_response_matches_source": bool(value.get("final_response_matches_source")),
            "response_replaced": bool(value.get("response_replaced")),
        }

    if value.get("type") == "affect_advisory_context_receipt":
        receipt: dict[str, Any] = {
            "type": "affect_advisory_context_receipt",
            "quality": "present",
            "source": "emotional_state_manager_state_description",
        }
        for key in ("description_present",):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        for key in ("description_chars", "context_chars"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(4000, number))
        for key in ("description_sha256", "context_sha256"):
            digest = str(value.get(key) or "")
            if re.fullmatch(r"[a-f0-9]{64}", digest):
                receipt[key] = digest
        return receipt

    if value.get("type") == "affect_self_report_context_receipt":
        receipt: dict[str, Any] = {
            "type": "affect_self_report_context_receipt",
            "quality": "present",
            "source": "EmotionalStateManager.affective_profile",
        }
        context_mode = str(value.get("context_mode") or "")
        if context_mode in {
            "typed_evidence_snapshot",
            "integrated_narrative_evidence",
            "compact_social_checkin_snapshot",
            "omitted_for_historical_affect_followup",
        }:
            receipt["context_mode"] = context_mode
        for source_key, receipt_key in (
            ("channel_values", "channel_values"),
            ("channel_baselines", "channel_baselines"),
        ):
            raw_values = value.get(source_key)
            safe_values: dict[str, Any] = {}
            if isinstance(raw_values, Mapping):
                for raw_name, raw_number in list(raw_values.items())[:64]:
                    name = str(raw_name).casefold()
                    if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
                        continue
                    if source_key == "channel_values":
                        try:
                            number = float(raw_number)
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if math.isfinite(number):
                            safe_values[name] = round(max(0.0, min(1.0, number)), 3)
                    elif isinstance(raw_number, Mapping):
                        pair: dict[str, float] = {}
                        for field_name, lower, upper in (
                            ("baseline", 0.0, 1.0), ("deviation", -1.0, 1.0),
                        ):
                            try:
                                number = float(raw_number.get(field_name))
                            except (TypeError, ValueError, OverflowError):
                                continue
                            if math.isfinite(number):
                                pair[field_name] = round(max(lower, min(upper, number)), 3)
                        if pair:
                            safe_values[name] = pair
            receipt[receipt_key] = dict(sorted(safe_values.items()))
        raw_updates = value.get("channel_update_receipts")
        safe_updates: dict[str, dict[str, Any]] = {}
        if isinstance(raw_updates, Mapping):
            allowed_update_statuses = {
                "recorded", "legacy_backfilled", "legacy_unattributed",
                "baseline_only", "unavailable",
            }
            for raw_name, raw_update in list(raw_updates.items())[:64]:
                name = str(raw_name).casefold()
                if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
                    continue
                if not isinstance(raw_update, Mapping):
                    continue
                status = str(raw_update.get("status") or "unavailable")
                update: dict[str, Any] = {
                    "status": status if status in allowed_update_statuses else "unavailable",
                }
                try:
                    age = float(raw_update.get("age_seconds"))
                except (TypeError, ValueError, OverflowError):
                    age = float("nan")
                if math.isfinite(age):
                    update["age_seconds"] = round(max(0.0, min(1e12, age)), 1)
                for field_name in (
                    "event_type", "source", "turn_id", "cycle_id", "event_id",
                ):
                    token = str(raw_update.get(field_name) or "")
                    if re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", token):
                        update[field_name] = token
                cause_context = _safe_affect_cause_context(
                    raw_update.get("cause_context")
                )
                if cause_context:
                    update["cause_context"] = cause_context
                safe_updates[name] = update
        if isinstance(raw_updates, Mapping):
            receipt["channel_update_receipts"] = dict(sorted(safe_updates.items()))
        # The prompt-retention verifier compares this redacted receipt against
        # the exact compact projection sent to the model. Preserve the small,
        # typed event-appraisal projection; dropping it made a correctly
        # retained prompt look incomplete whenever the snapshot had evidence.
        raw_appraisals = value.get("event_appraisals")
        safe_appraisals = []
        if isinstance(raw_appraisals, (list, tuple)):
            for raw_event in raw_appraisals[:3]:
                if not isinstance(raw_event, Mapping):
                    continue
                event_ref = str(raw_event.get("event_ref") or "")
                event_type = str(raw_event.get("event_type") or "")
                link_status = str(raw_event.get("link_status") or "")
                if (
                    not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", event_ref)
                    or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,47}", event_type)
                    or link_status != "same_event_applied_channel_delta"
                ):
                    continue
                appraisal: dict[str, float] = {}
                raw_appraisal = raw_event.get("appraisal")
                if isinstance(raw_appraisal, Mapping):
                    for raw_name, raw_number in list(raw_appraisal.items())[:12]:
                        name = str(raw_name)
                        try:
                            number = float(raw_number)
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,40}", name) and math.isfinite(number) and -1.0 <= number <= 1.0:
                            appraisal[name] = round(number, 4)
                refs: dict[str, str] = {}
                raw_refs = raw_event.get("measurement_refs")
                if isinstance(raw_refs, Mapping):
                    for raw_name, raw_ref in list(raw_refs.items())[:12]:
                        name, ref = str(raw_name), str(raw_ref)
                        if (
                            re.fullmatch(r"[A-Za-z0-9_.:-]{1,40}", name)
                            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", ref)
                        ):
                            refs[name] = ref
                if (
                    len(appraisal) < 2 or set(appraisal) != set(refs)
                    or len(set(refs.values())) < 2
                ):
                    continue
                deltas: dict[str, float] = {}
                raw_deltas = raw_event.get("channel_deltas")
                if isinstance(raw_deltas, Mapping):
                    for raw_name, raw_delta in list(raw_deltas.items())[:64]:
                        name = str(raw_name).casefold()
                        try:
                            number = float(raw_delta)
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if name in safe_values and math.isfinite(number):
                            deltas[name] = round(max(-1.0, min(1.0, number)), 4)
                if not any(delta != 0.0 for delta in deltas.values()):
                    continue
                safe_event: dict[str, Any] = {
                    "event_ref": event_ref,
                    "event_type": event_type,
                    "turn_id": None,
                    "cycle_id": None,
                    "age_seconds": None,
                    "appraisal": appraisal,
                    "measurement_refs": refs,
                    "channel_deltas": deltas,
                    "link_status": link_status,
                }
                source = str(raw_event.get("source") or "")
                if re.fullmatch(r"[a-zA-Z0-9_.:-]{1,80}", source):
                    safe_event["source"] = source
                cause_context = _safe_affect_cause_context(
                    raw_event.get("cause_context")
                )
                if cause_context or isinstance(raw_event.get("cause_context"), Mapping):
                    safe_event["cause_context"] = cause_context
                cause_attribution = str(raw_event.get("cause_attribution") or "")
                if cause_attribution in {
                    "recorded_internal_trigger_context", "internal_drive_tag_only",
                    "no_cause_recorded", "cause_recorded", "unknown",
                }:
                    safe_event["cause_attribution"] = cause_attribution
                external_cause_recorded = raw_event.get("external_cause_recorded")
                if isinstance(external_cause_recorded, bool):
                    safe_event["external_cause_recorded"] = external_cause_recorded
                for field_name in ("current_turn_link", "current_turn_causal_link"):
                    link_value = str(raw_event.get(field_name) or "")
                    if link_value in {
                        "no_turn_id_recorded", "linked_to_current_turn", "not_established",
                        "same_turn", "different_turn", "established", "unknown",
                    }:
                        safe_event[field_name] = link_value
                for field_name in ("turn_id", "cycle_id"):
                    token = str(raw_event.get(field_name) or "")
                    if re.fullmatch(r"[A-Za-z0-9_-]{1,96}", token):
                        safe_event[field_name] = token
                try:
                    age = float(raw_event.get("age_seconds"))
                except (TypeError, ValueError, OverflowError):
                    age = float("nan")
                if math.isfinite(age):
                    safe_event["age_seconds"] = round(max(0.0, min(1e12, age)), 1)
                safe_appraisals.append(safe_event)
        if isinstance(raw_appraisals, (list, tuple)):
            receipt["event_appraisals"] = safe_appraisals
        evidence_scopes = {
            "temporal_evidence": {
                "latest_change_receipt_per_channel; no_full_time_series",
                "single_current_snapshot",
            },
            "causal_evidence": {
                "producer_and_operation_do_not_establish_external_trigger_or_complete_cause",
                "no_event_journal_or_causal_edges_in_projection",
            },
        }
        for key, allowed_scopes in evidence_scopes.items():
            raw_evidence = value.get(key)
            if not isinstance(raw_evidence, Mapping):
                continue
            status = str(raw_evidence.get("status") or "")
            scope = str(raw_evidence.get("scope") or "")
            allowed_statuses = (
                {"latest_per_channel_change_receipts", "not_supplied"}
                if key == "temporal_evidence" else
                {"software_update_provenance_only", "external_cause_not_established", "not_supplied"}
            )
            if status in allowed_statuses and scope in allowed_scopes:
                receipt[key] = {"status": status, "scope": scope}
        for source_key in ("instant_affect", "slow_mood"):
            raw_pair = value.get(source_key)
            safe_pair = None
            if isinstance(raw_pair, Mapping):
                try:
                    valence = float(raw_pair.get("valence"))
                    arousal = float(raw_pair.get("arousal"))
                except (TypeError, ValueError, OverflowError):
                    pass
                else:
                    if math.isfinite(valence) and math.isfinite(arousal):
                        safe_pair = {
                            "valence": round(max(-1.0, min(1.0, valence)), 3),
                            "arousal": round(max(0.0, min(1.0, arousal)), 3),
                        }
            receipt[source_key] = safe_pair
        for key in ("context_chars", "recent_event_count", "historical_self_affect_trace_count"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(10000, number))
        raw_patterns = value.get("learned_patterns")
        safe_patterns: dict[str, Any] = {}
        if isinstance(raw_patterns, Mapping):
            for raw_id, raw_pattern in list(raw_patterns.items())[:8]:
                concept_id = str(raw_id)
                if not re.fullmatch(r"affect_[a-zA-Z0-9_.:-]{1,40}", concept_id):
                    continue
                if not isinstance(raw_pattern, Mapping):
                    continue
                pattern: dict[str, Any] = {}
                episodes = raw_pattern.get("episodes")
                if isinstance(episodes, int) and not isinstance(episodes, bool):
                    pattern["episodes"] = max(0, min(1_000_000, episodes))
                strength = raw_pattern.get("pattern_strength")
                try:
                    strength_value = float(strength)
                except (TypeError, ValueError, OverflowError):
                    strength_value = float("nan")
                if math.isfinite(strength_value):
                    pattern["pattern_strength"] = round(
                        max(0.0, min(1.0, strength_value)), 3
                    )
                dimensions = raw_pattern.get("appraisal_dimensions")
                safe_dimensions: dict[str, float] = {}
                if isinstance(dimensions, Mapping):
                    for raw_name, raw_number in list(dimensions.items())[:16]:
                        name = str(raw_name).casefold()
                        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
                            continue
                        try:
                            number = float(raw_number)
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if math.isfinite(number):
                            safe_dimensions[name] = round(max(-1.0, min(1.0, number)), 4)
                pattern["appraisal_dimensions"] = dict(sorted(safe_dimensions.items()))
                raw_refs = raw_pattern.get("measurement_refs")
                safe_refs: dict[str, str] = {}
                if isinstance(raw_refs, Mapping):
                    for raw_name, raw_ref in list(raw_refs.items())[:16]:
                        name = str(raw_name).casefold()
                        ref = str(raw_ref or "")
                        if (
                            re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name)
                            and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", ref)
                        ):
                            safe_refs[name] = ref
                pattern["measurement_refs"] = dict(sorted(safe_refs.items()))
                interpretation = raw_pattern.get("interpretation")
                if isinstance(interpretation, Mapping):
                    status = str(interpretation.get("status") or "")
                    if status in {"hypothesis", "accepted", "rejected", "superseded"}:
                        pattern["interpretation_status"] = status
                    source_turn_id = str(interpretation.get("source_turn_id") or "")
                    if re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", source_turn_id):
                        pattern["interpretation_source_turn_id"] = source_turn_id
                    review = interpretation.get("review")
                    if isinstance(review, Mapping):
                        review_status = str(review.get("status") or "")
                        if review_status in {"reviewed_advisory", "flagged_advisory", "unavailable_advisory"}:
                            pattern["interpretation_review_status"] = review_status
                safe_patterns[concept_id] = pattern
        receipt["learned_patterns"] = dict(sorted(safe_patterns.items()))
        raw_events = value.get("recorded_events")
        raw_latest = value.get("latest_recorded_event")
        try:
            from cognition.self_description import sanitize_affect_event_receipts
            known_channels = set(receipt.get("channel_values", {}))
            if isinstance(raw_events, list):
                receipt["recorded_events"] = sanitize_affect_event_receipts(
                    raw_events, known_channels=known_channels,
                    current_turn_id=current_turn_id,
                )
            if isinstance(raw_latest, Mapping):
                latest = sanitize_affect_event_receipts(
                    [raw_latest], known_channels=known_channels,
                    current_turn_id=current_turn_id,
                )
                receipt["latest_recorded_event"] = latest[-1] if latest else None
        except Exception:
            # The rest of the numeric snapshot remains useful if event
            # provenance cannot be safely serialized.
            pass
        digest = str(value.get("context_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", digest):
            receipt["context_sha256"] = digest
        return receipt

    if value.get("type") == "affect_self_review_evidence_receipt":
        receipt = {
            "type": "affect_self_review_evidence_receipt",
            "quality": "present",
            "contains_private_prompt": False,
        }
        count = value.get("context_chars")
        if isinstance(count, int) and not isinstance(count, bool):
            receipt["context_chars"] = max(0, min(8000, count))
        digest = str(value.get("context_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", digest):
            receipt["context_sha256"] = digest
        return receipt

    if value.get("type") == "semantic_response_review_receipt":
        scope = str(value.get("scope") or "")
        if scope not in {
            "post_response_historical_affect_evidence_advisory",
            "post_response_affect_evidence_advisory",
            "post_response_research_evidence_advisory",
            "post_response_relevance_and_constraints_only",
        }:
            scope = "post_response_relevance_and_constraints_only"
        receipt = {
            "type": "semantic_response_review_receipt",
            "quality": "present",
            "scope": scope,
            "live_facts_verified": False,
            "response_replaced": False,
            "reference_evidence_available": bool(value.get("reference_evidence_available")),
        }
        count = value.get("reference_evidence_chars")
        if isinstance(count, int) and not isinstance(count, bool):
            # Affect evidence is an atomic structured receipt, bounded to 8k
            # chars before review. Keep the audit receipt's count truthful;
            # clamping it to the old 4k reviewer window hid complete evidence.
            receipt["reference_evidence_chars"] = max(0, min(8000, count))
        digest = str(value.get("reference_evidence_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", digest):
            receipt["reference_evidence_sha256"] = digest
        reviewer_status = str(value.get("reviewer_status") or "")
        if reviewer_status in {"passed", "needs_revision", "unavailable", "invalid_review_output"}:
            receipt["reviewer_status"] = reviewer_status
        if value.get("evidence_support") in {
            "supported", "partially_supported", "unsupported", "insufficient_evidence",
        }:
            receipt["evidence_support"] = value["evidence_support"]
        if value.get("causal_claim_kind") in {
            "affirmative", "absence_report", "none", "unclear",
        }:
            receipt["causal_claim_kind"] = value["causal_claim_kind"]
        if value.get("causal_claim_assessment") in {
            "none", "supported", "unsupported", "unassessed",
        }:
            receipt["causal_claim_assessment"] = value["causal_claim_assessment"]
        provider_status = str(value.get("provider_status") or "")
        if provider_status in {"ok", "empty", "error", "deferred", "unverified"}:
            receipt["provider_status"] = provider_status
        completion_reason = str(value.get("completion_reason") or "")
        if completion_reason in {"stop", "length", "max_tokens", "max_output_tokens", "unknown"}:
            receipt["completion_reason"] = completion_reason
        if isinstance(value.get("completion_verified"), bool):
            receipt["completion_verified"] = value["completion_verified"]
        call_count = value.get("provider_call_count")
        if isinstance(call_count, int) and not isinstance(call_count, bool):
            receipt["provider_call_count"] = max(0, min(8, call_count))
        if isinstance(value.get("contract_compliant"), bool):
            receipt["contract_compliant"] = value["contract_compliant"]
        if isinstance(value.get("relevant"), bool):
            receipt["relevant"] = value["relevant"]
        count = value.get("material_issue_count")
        if isinstance(count, int) and not isinstance(count, bool):
            receipt["material_issue_count"] = max(0, min(8, count))
        return receipt

    if value.get("type") in {
        "semantic_followup_advisory_receipt",
        "prior_turn_review_advisory_receipt",
    }:
        receipt_type = str(value.get("type"))
        receipt = {
            "type": receipt_type,
            "quality": "present",
            "contains_private_note": False,
            "contains_advisory_text": False,
        }
        delivery = str(value.get("delivery_status") or "")
        if delivery in {
            "queued_for_next_turn", "attached_to_active_followup",
            "missed_followup_window",
        }:
            receipt["delivery_status"] = delivery
        status = str(value.get("status") or "")
        if status in {"injected", "no_prior_advisory"}:
            receipt["status"] = status
        source_turn_id = str(value.get("source_turn_id") or "")
        if source_turn_id and len(source_turn_id) <= 120:
            receipt["source_turn_id"] = source_turn_id
        advisory_scope = str(value.get("advisory_scope") or "")
        if advisory_scope in {
            "affect_self_report", "affect_self_evidence", "affect_self_integration",
        }:
            receipt["advisory_scope"] = advisory_scope
        source_ids = value.get("source_turn_ids")
        if isinstance(source_ids, list):
            receipt["source_turn_ids"] = [
                str(item)[:120] for item in source_ids[:4]
                if isinstance(item, str) and item
            ]
        advisory_scopes = value.get("advisory_scopes")
        if isinstance(advisory_scopes, list):
            receipt["advisory_scopes"] = [
                str(item) for item in advisory_scopes[:4]
                if item in {
                    "affect_self_report", "affect_self_evidence", "affect_self_integration",
                }
            ]
        for key in ("source_turn_epoch", "target_turn_epoch"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool) and number >= 0:
                receipt[key] = number
        source_epochs = value.get("source_turn_epochs")
        if isinstance(source_epochs, list):
            receipt["source_turn_epochs"] = [
                item for item in source_epochs[:4]
                if isinstance(item, int) and not isinstance(item, bool) and item >= 0
            ]
        chars = value.get("advisory_chars")
        if isinstance(chars, int) and not isinstance(chars, bool):
            receipt["advisory_chars"] = max(0, min(8000, chars))
        evidence_chars = value.get("source_evidence_chars")
        if isinstance(evidence_chars, int) and not isinstance(evidence_chars, bool):
            receipt["source_evidence_chars"] = max(0, min(4000, evidence_chars))
        digest = str(value.get("advisory_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", digest):
            receipt["advisory_sha256"] = digest
        evidence_digest = str(value.get("source_evidence_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", evidence_digest):
            receipt["source_evidence_sha256"] = evidence_digest
        return receipt

    if value.get("type") in {
        "profile_learning_predecessor_receipt", "memory_learning_predecessor_receipt",
    }:
        receipt_type = str(value.get("type"))
        status = str(value.get("status") or "unverified")[:40]
        if status not in {
            "no_predecessor", "not_applicable_peer", "predecessor_completed",
            "predecessor_pending", "predecessor_unverified", "predecessor_failed",
        }:
            status = "unverified"
        receipt = {
            "type": receipt_type,
            "status": status,
            "quality": (
                "present" if status in {"no_predecessor", "predecessor_completed"}
                else "failed" if status == "predecessor_failed" else "unverified"
            ),
        }
        learning_status = str(value.get("learning_status") or "")[:48]
        if learning_status and learning_status.replace("_", "").isalnum():
            receipt["learning_status"] = learning_status
        if isinstance(value.get("persisted"), bool):
            receipt["persisted"] = value["persisted"]
        predecessor_turn_id = str(value.get("predecessor_turn_id") or "")[:120]
        if predecessor_turn_id and all(
            char.isalnum() or char in "-_." for char in predecessor_turn_id
        ):
            receipt["predecessor_turn_id"] = predecessor_turn_id
        error_type = str(value.get("error_type") or "")[:64]
        if error_type and error_type.replace("_", "").isalnum():
            receipt["error_type"] = error_type
        return receipt

    profile_receipt_types = {
        "behavioral_user_model_context_receipt": {
            "source": "world_model_behavioral_model",
            "counts": ("interaction_count", "topic_count", "expertise_count"),
        },
        "communication_calibrator_context_receipt": {
            "source": "communication_calibrator",
            "counts": ("sample_count", "calibration_count"),
        },
    }
    receipt_type = value.get("type")
    if receipt_type in profile_receipt_types:
        policy = profile_receipt_types[receipt_type]
        status = str(value.get("status") or "unknown")[:40]
        receipt: dict[str, Any] = {
            "type": receipt_type,
            "status": status if status in {
                "injected", "empty", "omitted_by_prompt_budget", "unavailable", "failed",
            } else "unverified",
            "source": policy["source"],
            "quality": (
                "present" if status == "injected" else
                "omitted" if status == "omitted_by_prompt_budget" else
                "empty" if status == "empty" else "unverified"
            ),
        }
        included = value.get("context_included")
        if isinstance(included, bool):
            receipt["context_included"] = included
        source_available = value.get("source_available")
        if isinstance(source_available, bool):
            receipt["source_available"] = source_available
        budget_reason = str(value.get("budget_reason") or "")
        if budget_reason in {
            "budget_ok", "category_full", "total_cap", "empty",
            "not_registered", "not_assembled", "not_selected",
        }:
            receipt["budget_reason"] = budget_reason
        for key in policy["counts"]:
            raw = value.get(key)
            if isinstance(raw, int) and not isinstance(raw, bool):
                receipt[key] = max(0, min(1_000_000, raw))
        budget_tokens = value.get("budget_tokens")
        if isinstance(budget_tokens, int) and not isinstance(budget_tokens, bool):
            receipt["budget_tokens"] = max(0, min(1_000_000, budget_tokens))
        if receipt_type == "behavioral_user_model_context_receipt":
            if isinstance(value.get("profile_present"), bool):
                receipt["profile_present"] = value["profile_present"]
        digest = str(value.get("context_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", digest):
            receipt["context_sha256"] = digest
        return receipt

    if value.get("type") == "api_route_answer_receipt":
        receipt: dict[str, Any] = {
            "type": "api_route_answer_receipt",
            "status": str(value.get("status") or "unknown")[:40],
            "source": str(value.get("source") or "unknown")[:40],
            "resolution_source": str(value.get("resolution_source") or "unknown")[:64],
            "prior_route_context": str(value.get("prior_route_context") or "unknown")[:48],
        }
        receipt["quality"] = (
            "present" if receipt["status"] in {
                "matched_registered_route", "matched_live_route_followup",
            } else "empty" if receipt["status"] in {
                "no_unique_registered_route", "unresolved_route_followup",
            } else "unverified"
        )
        count = value.get("route_count")
        if isinstance(count, int) and not isinstance(count, bool):
            receipt["route_count"] = max(0, min(10000, count))
        selected = value.get("selected_route")
        if isinstance(selected, Mapping):
            method = str(selected.get("method") or "").upper()
            path = str(selected.get("path") or "")
            handler = str(selected.get("handler") or "")
            if re.fullmatch(r"[A-Z]{3,10}", method) and re.fullmatch(r"/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{0,240}", path):
                receipt["selected_route"] = {
                    "method": method,
                    "path": path,
                    "handler": handler[:80],
                }
        digest = str(value.get("routes_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", digest):
            receipt["routes_sha256"] = digest
        return receipt

    if value.get("type") == "planner_factual_answer_receipt":
        report_kind = str(value.get("report_kind") or "unknown")
        if report_kind not in {
            "goal_execution_outcome",
            "goal_progress_interpretation",
            "active_goal_plan_state",
        }:
            report_kind = "unknown"
        receipt: dict[str, Any] = {
            "type": "planner_factual_answer_receipt",
            "quality": "present",
            "report_kind": report_kind,
        }
        operation = str(value.get("operation") or "")
        if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", operation):
            receipt["operation"] = operation
        execution_id = str(value.get("execution_id") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", execution_id):
            receipt["execution_id"] = execution_id
        effect_measured = value.get("effect_measured")
        if isinstance(effect_measured, bool):
            receipt["effect_measured"] = effect_measured
        for key in ("response_sha256", "snapshot_sha256"):
            digest = str(value.get(key) or "")
            if re.fullmatch(r"[a-f0-9]{64}", digest):
                receipt[key] = digest
        return receipt

    if value.get("type") == "conversation_history_write_receipt":
        status = str(value.get("status") or "unknown")[:40]
        record_history_enabled = value.get("record_history_enabled") is True
        manager_available = value.get("manager_available") is True
        tail_matches = value.get("in_memory_tail_matches") is True
        history_unchanged = value.get("in_memory_history_unchanged")
        if not isinstance(history_unchanged, bool):
            history_unchanged = None
        verified_write = (
            status == "recorded_in_memory"
            and record_history_enabled
            and manager_available
            and tail_matches
        )
        verified_no_write = (
            status == "not_enabled"
            and not record_history_enabled
            and manager_available
            and history_unchanged is True
        )
        quality = (
            "present" if verified_write or verified_no_write else
            "failed" if status in {"unexpected_history_change", "failed"} else
            "unverified"
        )
        receipt = {
            "type": "conversation_history_write_receipt",
            "quality": quality,
            "status": status,
            "record_history_enabled": record_history_enabled,
            "manager_available": manager_available,
            "in_memory_tail_matches": tail_matches,
            "durable_persistence": str(value.get("durable_persistence") or "unverified")[:24],
        }
        if history_unchanged is not None:
            receipt["in_memory_history_unchanged"] = history_unchanged
        for key in ("before_message_count", "after_message_count", "appended_message_count"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(100000, number))
        error_type = str(value.get("error_type") or "")
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", error_type):
            receipt["error_type"] = error_type
        return receipt

    if value.get("type") == "adjacent_user_question_relation_receipt":
        status = str(value.get("status") or "unavailable")
        if status not in {"selected", "related_topic_only", "no_semantic_match", "unavailable"}:
            status = "unavailable"
        reason = str(value.get("reason_code") or "")
        if reason not in {
            "semantic_adjacent_user_question_match", "below_similarity_threshold",
            "missing_question_text", "quality_embedder_unavailable",
            "embedding_shape_or_values_invalid", "similarity_invalid",
            "semantic_prior_answer_relation", "topic_overlap_without_answer_relation",
            "prior_answer_required_for_dialogue_relation",
        } and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", reason):
            reason = "unavailable"
        receipt: dict[str, Any] = {
            "type": "adjacent_user_question_relation_receipt",
            "quality": "present" if status in {"selected", "related_topic_only", "no_semantic_match"} else "unverified",
            "status": status,
            "reason_code": reason,
        }
        for key in ("similarity", "question_similarity", "answer_similarity"):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-1.0, min(1.0, numeric)), 4)
        for key in (
            "whole_answer_similarity", "relation_margin", "minimum_similarity",
            "contextual_min_similarity", "minimum_relation_margin",
            "strong_margin_min_similarity", "strong_minimum_relation_margin",
        ):
            threshold = value.get(key)
            if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
                continue
            numeric = float(threshold)
            if math.isfinite(numeric):
                receipt[key] = round(max(-1.0, min(1.0, numeric)), 4)
        for key in ("answer_segment_count", "matched_answer_segment_index"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(12, number))
        source_ref = str(value.get("source_ref") or "")
        if re.fullmatch(r"[a-f0-9]{20}", source_ref):
            receipt["source_ref"] = source_ref
        answer_source_ref = str(value.get("answer_source_ref") or "")
        if re.fullmatch(r"[a-f0-9]{20}", answer_source_ref):
            receipt["answer_source_ref"] = answer_source_ref
        if value.get("matched_role") == "assistant_reply":
            receipt["matched_role"] = "assistant_reply"
        if value.get("embedding_space") == "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5":
            receipt["embedding_space"] = "text-embedding-nomic-embed-text-v1.5"
        embedding_work = value.get("embedding_work")
        if isinstance(embedding_work, Mapping):
            safe_work = {}
            for key in ("cache_hit_inputs", "cache_miss_inputs", "endpoint_requests", "endpoint_inputs"):
                count = embedding_work.get(key)
                if isinstance(count, int) and not isinstance(count, bool):
                    safe_work[key] = max(0, min(100000, count))
            if safe_work:
                receipt["embedding_work"] = safe_work
        return receipt

    if value.get("type") == "contextual_dialogue_selection_receipt":
        status = str(value.get("status") or "not_resolved")
        if status not in {"contextual_selection", "not_resolved"}:
            status = "not_resolved"
        reason = str(value.get("reason_code") or "")
        allowed_reasons = {
            "no_preceding_exchange", "semantic_act_unavailable",
            "semantic_act_not_uncertain", "no_selection_like_semantic_candidate",
            "semantic_context_scores_unavailable", "semantic_context_scores_invalid",
            "adjacent_relation_already_resolved_or_unavailable",
            "selection_candidate_below_similarity_floor",
            "prior_user_request_relation_below_floor",
            "prior_request_not_stronger_than_answer_relation",
            "prior_assistant_reply_has_no_multiple_segments",
            "uncertain_choice_candidate_linked_to_active_request",
            "classified_selection_linked_to_active_assistant_reply",
            "classified_delegated_choice_linked_by_reply_margin",
            "classified_delegated_choice_linked_to_active_assistant_reply",
            "classified_delegated_choice_linked_to_active_request",
            "competitive_selection_candidate_linked_to_active_assistant_offer",
            "revision_selection_competition_not_corroborated_by_offer",
            "revision_selection_competition_scores_invalid",
            "contextual_selection_evidence_incomplete",
        }
        if reason not in allowed_reasons:
            reason = "unavailable"
        receipt: dict[str, Any] = {
            "type": "contextual_dialogue_selection_receipt",
            "quality": "present" if status in {"contextual_selection", "not_resolved"} else "unverified",
            "status": status,
            "reason_code": reason,
            "semantic_classification_preserved": bool(
                value.get("semantic_classification_preserved")
            ),
        }
        kind = str(value.get("candidate_kind") or "")
        if kind in {"selection", "delegated_choice"}:
            receipt["candidate_kind"] = kind
        for key in (
            "candidate_similarity", "question_similarity", "answer_similarity",
            "question_answer_gap",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-1.0, min(1.0, numeric)), 4)
        count = value.get("answer_segment_count")
        if isinstance(count, int) and not isinstance(count, bool):
            receipt["answer_segment_count"] = max(0, min(12, count))
        for key in ("source_ref", "answer_source_ref"):
            ref = str(value.get(key) or "")
            if re.fullmatch(r"[a-f0-9]{20}", ref):
                receipt[key] = ref
        return receipt

    routing_fields = (
        "factual_plan_query", "closed_world_report", "architecture_query",
        "cognitive_trace_query", "runtime_execution_query", "explicit_memory_recall",
    )
    if all(isinstance(value.get(key), bool) for key in routing_fields):
        receipt = {
            "type": "turn_evidence_routing_receipt",
            "quality": "present",
            **{key: value[key] for key in routing_fields},
            "api_route_query": bool(value.get("api_route_query", False)),
            "explicit_named_profile_query": bool(
                value.get("explicit_named_profile_query", False)
            ),
            "prompt_source_provenance_query": bool(
                value.get("prompt_source_provenance_query", False)
            ),
        }
        if isinstance(value.get("software_architecture_query"), bool):
            receipt["software_architecture_query"] = value["software_architecture_query"]
        if isinstance(value.get("global_workspace_state_query"), bool):
            receipt["global_workspace_state_query"] = value["global_workspace_state_query"]
        if isinstance(value.get("affect_self_integration_query"), bool):
            receipt["affect_self_integration_query"] = value["affect_self_integration_query"]
        if isinstance(value.get("affect_self_evidence_query"), bool):
            receipt["affect_self_evidence_query"] = value["affect_self_evidence_query"]
        query_chars = value.get("semantic_router_query_chars")
        if isinstance(query_chars, int) and not isinstance(query_chars, bool):
            receipt["semantic_router_query_chars"] = max(0, min(20000, query_chars))
        query_digest = str(value.get("semantic_router_query_sha256") or "")
        if re.fullmatch(r"[a-f0-9]{64}", query_digest):
            receipt["semantic_router_query_sha256"] = query_digest
        embedding_space = str(value.get("semantic_router_embedding_space") or "")
        if embedding_space.endswith(":text-embedding-nomic-embed-text-v1.5"):
            receipt["semantic_router_embedding_space"] = (
                "text-embedding-nomic-embed-text-v1.5"
            )
        if isinstance(value.get("affect_history_memory_route_overridden"), bool):
            receipt["affect_history_memory_route_overridden"] = value[
                "affect_history_memory_route_overridden"
            ]
        planner_route_arbitration = value.get("factual_plan_route_arbitration")
        if isinstance(planner_route_arbitration, Mapping):
            allowed_arbitration_statuses = {
                "not_compared", "planner_only_selected_route",
                "clearer_competing_route", "ambiguous_routes_planner_deferred",
                "ambiguous_semantic_candidate_planner_deferred",
                "stronger_semantic_candidate_planner_deferred",
                "planner_route_dominant", "incomplete_scores_planner_deferred",
            }
            allowed_selected_routes = {
                "none", "factual_plan_report", "semantic_generation",
                "affect_self_integration_query", "affect_self_evidence_query",
                "social_affect_status_query", "current_focus_progress_evidence_query",
                "current_cognitive_focus_query",
            }
            status = str(planner_route_arbitration.get("status") or "")
            selected_route = str(planner_route_arbitration.get("selected_route") or "")
            if status in allowed_arbitration_statuses and selected_route in allowed_selected_routes:
                safe_arbitration = {
                    "status": status,
                    "selected_route": selected_route,
                    "score_basis": "same_query_nomic_positive_prototype_similarity",
                }
                for key in (
                    "factual_plan_similarity", "competing_similarity",
                    "route_similarity_delta", "dominance_margin",
                ):
                    number = planner_route_arbitration.get(key)
                    if isinstance(number, (int, float)) and not isinstance(number, bool):
                        numeric = float(number)
                        if math.isfinite(numeric):
                            safe_arbitration[key] = round(max(-2.0, min(2.0, numeric)), 4)
                classified = planner_route_arbitration.get("competing_route_classified")
                if isinstance(classified, bool):
                    safe_arbitration["competing_route_classified"] = classified
                competitor = str(planner_route_arbitration.get("competing_route") or "")
                if competitor in allowed_selected_routes:
                    safe_arbitration["competing_route"] = competitor
                receipt["factual_plan_route_arbitration"] = safe_arbitration
        history_memory_reason = str(
            value.get("affect_history_memory_route_reason") or ""
        )
        if history_memory_reason in {
            "specific_historical_affect_followup", "current_affect_evidence_route",
            "no_override",
        }:
            receipt["affect_history_memory_route_reason"] = history_memory_reason
        if isinstance(value.get("social_affect_status_query"), bool):
            receipt["social_affect_status_query"] = value["social_affect_status_query"]
        if isinstance(
            value.get("social_affect_status_route_recovered_after_focus_deferral"), bool
        ):
            receipt["social_affect_status_route_recovered_after_focus_deferral"] = value[
                "social_affect_status_route_recovered_after_focus_deferral"
            ]
        focus_dialogue_status = str(value.get("current_focus_dialogue_status") or "")
        if focus_dialogue_status in {
            "not_applicable", "kept", "deferred_to_dialogue", "unavailable",
        }:
            receipt["current_focus_dialogue_status"] = focus_dialogue_status
        focus_dialogue_reason = str(value.get("current_focus_dialogue_reason") or "")
        if focus_dialogue_reason in {
            "focus_route_not_selected", "no_preceding_exchange",
            "speech_act_unavailable", "classified_non_self_report_act",
            "classified_delegated_conversation_choice",
            "classified_independent_topic_is_not_focus_report",
            "uncertain_non_self_report_act_leads_semantically",
            "unavailable_act_same_question_topic_continues_dialogue",
            "unavailable_act_prior_answer_relation_selected",
            "focus_self_report_repeats_prior_question_topic", "classified_follow_up",
            "classified_turn_semantically_relates_to_prior_question",
            "current_turn_semantically_relates_to_prior_question",
            "ambiguous_act_without_selected_dialogue_relation",
            "speech_act_not_ambiguous", "semantic_turn_relation_rejected",
        }:
            receipt["current_focus_dialogue_reason"] = focus_dialogue_reason
        semantic_turn_kind_status = str(value.get("semantic_turn_kind_status") or "")
        if semantic_turn_kind_status in {"classified", "uncertain", "unavailable"}:
            receipt["semantic_turn_kind_status"] = semantic_turn_kind_status
        semantic_turn_kind = str(value.get("semantic_turn_kind") or "")
        if semantic_turn_kind in {
            "topic", "retrieval", "social", "instruction", "feedback", "follow_up",
            "decision", "self_report", "selection", "independent_topic",
            "delegated_choice", "prior_answer_content_recall",
            "prior_answer_revision",
            "external_research_required", "computation", "uncertain", "unavailable",
        }:
            receipt["semantic_turn_kind"] = semantic_turn_kind
        semantic_turn_kind_top_kind = str(
            value.get("semantic_turn_kind_top_kind") or ""
        )
        if semantic_turn_kind_top_kind in {
            "topic", "retrieval", "social", "instruction", "feedback", "follow_up",
            "decision", "self_report", "selection", "independent_topic",
            "delegated_choice", "prior_answer_content_recall",
            "prior_answer_revision",
            "autobiographical_retrieval", "computation", "uncertain", "unavailable",
        }:
            receipt["semantic_turn_kind_top_kind"] = semantic_turn_kind_top_kind
        if value.get("semantic_turn_kind_source") == "cross_lingual_semantic_centroid":
            receipt["semantic_turn_kind_source"] = "cross_lingual_semantic_centroid"
        for key in (
            "semantic_turn_kind_similarity", "semantic_turn_kind_top_similarity",
            "semantic_turn_kind_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        adjacent_relation_status = str(
            value.get("adjacent_user_question_relation_status") or ""
        )
        if adjacent_relation_status in {
            "selected", "no_semantic_match", "ambiguous", "unavailable",
            "not_attempted", "not_applicable",
        }:
            receipt["adjacent_user_question_relation_status"] = adjacent_relation_status
        antecedent_status = str(value.get("conversation_antecedent_status") or "")
        if antecedent_status in {
            "selected", "no_match", "ambiguous", "unavailable", "not_attempted",
            "not_applicable", "rejected",
        }:
            receipt["conversation_antecedent_status"] = antecedent_status
        antecedent_source_kind = str(value.get("conversation_antecedent_source_kind") or "")
        if antecedent_source_kind in {
            "recent_dialogue", "recent_assistant", "archive_summary", "unavailable",
        }:
            receipt["conversation_antecedent_source_kind"] = antecedent_source_kind
        if isinstance(value.get("contextual_dialogue_selection_active"), bool):
            receipt["contextual_dialogue_selection_active"] = value[
                "contextual_dialogue_selection_active"
            ]
        recovery_reason = str(value.get("social_affect_status_recovery_reason") or "")
        if recovery_reason in {
            "already_selected", "restored_after_focus_dialogue_deferral",
            "focus_not_deferred_to_dialogue", "no_prior_focus_suppression",
            "not_checked",
        }:
            receipt["social_affect_status_recovery_reason"] = recovery_reason
        if isinstance(value.get("current_cognitive_focus_query"), bool):
            receipt["current_cognitive_focus_query"] = value["current_cognitive_focus_query"]
        for key in (
            "active_goal_plan_state_query",
            "active_goal_execution_report_query",
            "active_goal_progress_interpretation_query",
        ):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        for route_name, status_key in (
            ("active_goal_plan_state", "active_goal_plan_state_intent_status"),
            ("active_goal_execution_report", "active_goal_execution_report_status"),
            (
                "active_goal_progress_interpretation",
                "active_goal_progress_interpretation_status",
            ),
        ):
            route_status = str(value.get(status_key) or "")
            accepted_statuses = {
                f"{route_name}_intent",
                f"not_{route_name}_intent",
                f"{route_name}_intent_uncertain",
                "router_unavailable", "empty_input", "not_checked",
            }
            if route_status in accepted_statuses:
                receipt[status_key] = route_status
            for suffix in (
                "positive_similarity", "negative_similarity", "margin",
            ):
                key = f"{route_name}_{suffix}"
                number = value.get(key)
                if isinstance(number, (int, float)) and not isinstance(number, bool):
                    numeric = float(number)
                    if math.isfinite(numeric):
                        receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
            reason_key = f"{route_name}_reason"
            reason = str(value.get(reason_key) or "")
            if reason in {
                "nearest_semantic_prototype_margin",
                "semantic_route_arbitration", "router_unavailable", "empty_input",
            }:
                receipt[reason_key] = reason
        progress_status = str(
            value.get("active_goal_progress_interpretation_status") or ""
        )
        if progress_status in {
            "active_goal_progress_interpretation_intent",
            "not_active_goal_progress_interpretation_intent",
            "active_goal_progress_interpretation_intent_uncertain",
            "router_unavailable", "empty_input", "not_checked",
        }:
            receipt["active_goal_progress_interpretation_status"] = progress_status
        for key in (
            "active_goal_progress_interpretation_positive_similarity",
            "active_goal_progress_interpretation_negative_similarity",
            "active_goal_progress_interpretation_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        progress_reason = str(
            value.get("active_goal_progress_interpretation_reason") or ""
        )
        if progress_reason in {
            "nearest_semantic_prototype_margin", "router_unavailable",
            "empty_input", "semantic_route_arbitration",
        }:
            receipt["active_goal_progress_interpretation_reason"] = progress_reason
        current_focus_status = str(value.get("current_cognitive_focus_intent_status") or "")
        if current_focus_status in {
            "current_cognitive_focus_intent", "not_current_cognitive_focus_intent",
            "current_cognitive_focus_intent_uncertain", "router_unavailable",
            "empty_input", "not_checked",
        }:
            receipt["current_cognitive_focus_intent_status"] = current_focus_status
        for key in (
            "current_cognitive_focus_positive_similarity",
            "current_cognitive_focus_negative_similarity",
            "current_cognitive_focus_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        current_focus_reason = str(value.get("current_cognitive_focus_reason") or "")
        if current_focus_reason in {
            "nearest_semantic_prototype_margin", "semantic_route_arbitration",
            "router_unavailable", "empty_input",
        }:
            receipt["current_cognitive_focus_reason"] = current_focus_reason
        if isinstance(value.get("current_focus_progress_evidence_query"), bool):
            receipt["current_focus_progress_evidence_query"] = value[
                "current_focus_progress_evidence_query"
            ]
        focus_progress_status = str(
            value.get("current_focus_progress_evidence_status") or ""
        )
        if focus_progress_status in {
            "current_focus_progress_evidence_intent",
            "not_current_focus_progress_evidence_intent",
            "current_focus_progress_evidence_intent_uncertain",
            "router_unavailable", "empty_input", "not_checked",
        }:
            receipt["current_focus_progress_evidence_status"] = focus_progress_status
        for key in (
            "current_focus_progress_positive_similarity",
            "current_focus_progress_negative_similarity",
            "current_focus_progress_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        focus_progress_reason = str(value.get("current_focus_progress_reason") or "")
        if focus_progress_reason in {
            "cross_lingual_semantic_prototype_margin",
            "router_unavailable", "empty_input",
        }:
            receipt["current_focus_progress_reason"] = focus_progress_reason
        arbitration = value.get("semantic_route_arbitration")
        allowed_routes = {
            "current_cognitive_focus", "affect_self_evidence",
            "affect_self_integration", "social_affect_status",
            "prompt_source_provenance", "active_goal_plan_state",
        }
        if isinstance(arbitration, list):
            safe_decisions = []
            for decision in arbitration[:4]:
                if not isinstance(decision, dict):
                    continue
                suppressed = str(decision.get("suppressed_route") or "")
                retained = str(decision.get("retained_route") or "")
                margin = decision.get("positive_score_margin")
                score_basis = str(decision.get("score_basis") or "")
                score_difference = decision.get("score_difference")
                if (
                    suppressed not in allowed_routes
                    or retained not in allowed_routes
                    or decision.get("reason_code") != "clearer_semantic_intent"
                ):
                    continue
                if (
                    isinstance(margin, (int, float))
                    and not isinstance(margin, bool)
                    and math.isfinite(float(margin))
                ):
                    safe_decisions.append({
                        "suppressed_route": suppressed,
                        "retained_route": retained,
                        "positive_score_margin": round(max(0.0, min(2.0, float(margin))), 4),
                        "reason_code": "clearer_semantic_intent",
                    })
                elif (
                    score_basis in {
                        "route_margin", "nearest_positive_prototype_similarity",
                    }
                    and isinstance(score_difference, (int, float))
                    and not isinstance(score_difference, bool)
                    and math.isfinite(float(score_difference))
                ):
                    safe_decisions.append({
                        "suppressed_route": suppressed,
                        "retained_route": retained,
                        "score_difference": round(max(0.0, min(2.0, float(score_difference))), 4),
                        "score_basis": score_basis,
                        "reason_code": "clearer_semantic_intent",
                    })
            if safe_decisions:
                receipt["semantic_route_arbitration"] = safe_decisions
        social_affect_status = str(value.get("social_affect_status_intent") or "")
        if social_affect_status in {
            "social_affect_status_intent", "not_social_affect_status_intent",
            "social_affect_status_intent_uncertain", "router_unavailable",
            "empty_input", "not_checked",
        }:
            receipt["social_affect_status_intent"] = social_affect_status
        for key in (
            "social_affect_status_positive_similarity",
            "social_affect_status_negative_similarity",
            "social_affect_status_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        social_affect_reason = str(value.get("social_affect_status_reason") or "")
        if social_affect_reason in {
            "cross_lingual_semantic_centroid_margin", "semantic_route_arbitration",
            "router_unavailable", "empty_input",
        }:
            receipt["social_affect_status_reason"] = social_affect_reason
        workspace_state_status = str(value.get("global_workspace_state_intent_status") or "")
        if workspace_state_status in {
            "global_workspace_state_intent", "not_global_workspace_state_intent",
            "workspace_state_intent_uncertain", "router_unavailable", "empty_input",
            "not_checked",
        }:
            receipt["global_workspace_state_intent_status"] = workspace_state_status
        for key in (
            "global_workspace_state_positive_similarity",
            "global_workspace_state_negative_similarity",
            "global_workspace_state_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        workspace_state_reason = str(value.get("global_workspace_state_reason") or "")
        if workspace_state_reason in {
            "cross_lingual_semantic_centroid_margin", "router_unavailable", "empty_input",
        }:
            receipt["global_workspace_state_reason"] = workspace_state_reason
        affect_status = str(value.get("affect_self_integration_intent_status") or "")
        if affect_status in {
            "affect_self_integration_intent", "not_affect_self_integration_intent",
            "affect_self_integration_intent_uncertain", "router_unavailable",
            "empty_input", "not_checked",
        }:
            receipt["affect_self_integration_intent_status"] = affect_status
        for key in (
            "affect_self_integration_positive_similarity",
            "affect_self_integration_negative_similarity",
            "affect_self_integration_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        affect_reason = str(value.get("affect_self_integration_reason") or "")
        if affect_reason in {
            "cross_lingual_semantic_centroid_margin", "semantic_route_arbitration",
            "router_unavailable", "empty_input",
        }:
            receipt["affect_self_integration_reason"] = affect_reason
        affect_evidence_status = str(value.get("affect_self_evidence_status") or "")
        if affect_evidence_status in {
            "affect_self_evidence_intent", "not_affect_self_evidence_intent",
            "affect_self_evidence_intent_uncertain", "router_unavailable",
            "empty_input", "not_checked",
        }:
            receipt["affect_self_evidence_status"] = affect_evidence_status
        for key in (
            "affect_self_evidence_positive_similarity",
            "affect_self_evidence_negative_similarity",
            "affect_self_evidence_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        affect_evidence_reason = str(value.get("affect_self_evidence_reason") or "")
        if affect_evidence_reason in {
            "cross_lingual_semantic_prototype_margin", "semantic_route_arbitration",
            "router_unavailable",
            "empty_input",
        }:
            receipt["affect_self_evidence_reason"] = affect_evidence_reason
        historical_followup_query = value.get(
            "affect_historical_followup_query",
            value.get("affect_historical_followup_route"),
        )
        if isinstance(historical_followup_query, bool):
            receipt["affect_historical_followup_query"] = historical_followup_query
        historical_affect_status = str(
            value.get("affect_historical_followup_status") or ""
        )
        if historical_affect_status in {
            "historical_affect_followup_intent",
            "not_historical_affect_followup_intent",
            "historical_affect_followup_intent_uncertain",
            "router_unavailable", "empty_input", "not_checked",
        }:
            receipt["affect_historical_followup_status"] = historical_affect_status
        for key in (
            "affect_historical_followup_positive_similarity",
            "affect_historical_followup_negative_similarity",
            "affect_historical_followup_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        historical_affect_reason = str(
            value.get("affect_historical_followup_reason")
            or value.get("affect_historical_followup_reason_code") or ""
        )
        if historical_affect_reason in {
            "cross_lingual_semantic_prototype_margin", "router_unavailable",
            "empty_input",
        }:
            receipt["affect_historical_followup_reason"] = historical_affect_reason
        provenance_status = str(
            value.get("prompt_source_provenance_intent_status") or ""
        )
        if provenance_status in {
            "prompt_provenance_intent", "not_prompt_provenance_intent",
            "intent_uncertain", "router_unavailable", "empty_input", "not_checked",
        }:
            receipt["prompt_source_provenance_intent_status"] = provenance_status
        for key in (
            "prompt_source_provenance_positive_similarity",
            "prompt_source_provenance_negative_similarity",
            "prompt_source_provenance_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        provenance_reason = str(value.get("prompt_source_provenance_reason") or "")
        if provenance_reason in {
            "cross_lingual_semantic_centroid_margin", "semantic_route_arbitration",
            "router_unavailable", "empty_input",
        }:
            receipt["prompt_source_provenance_reason"] = provenance_reason
        architecture_status = str(
            value.get("software_architecture_intent_status") or ""
        )
        if architecture_status in {
            "software_architecture_intent", "not_software_architecture_intent",
            "architecture_intent_uncertain", "router_unavailable", "empty_input",
            "not_checked",
        }:
            receipt["software_architecture_intent_status"] = architecture_status
        for key in (
            "software_architecture_positive_similarity",
            "software_architecture_negative_similarity",
            "software_architecture_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        architecture_reason = str(value.get("software_architecture_reason") or "")
        if architecture_reason in {
            "cross_lingual_semantic_centroid_margin", "router_unavailable", "empty_input",
        }:
            receipt["software_architecture_reason"] = architecture_reason
        route_status = str(value.get("api_route_intent_status") or "")
        if route_status in {
            "api_route_intent", "non_api_route_intent", "intent_uncertain",
            "router_unavailable", "empty_input", "not_checked",
        }:
            receipt["api_route_intent_status"] = route_status
        for key in (
            "api_route_intent_positive_similarity",
            "api_route_intent_negative_similarity",
            "api_route_intent_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        if value.get("api_route_intent_space") in {"nomic_v1.5", "unavailable"}:
            receipt["api_route_intent_space"] = value["api_route_intent_space"]
        reason = str(value.get("api_route_intent_reason") or "")
        if reason in {"cross_lingual_semantic_centroid_margin", "router_unavailable"}:
            receipt["api_route_intent_reason"] = reason
        memory_profile_intent = str(value.get("memory_profile_intent") or "")
        if memory_profile_intent in {"profile_lookup", "history_recall", "uncertain"}:
            receipt["memory_profile_intent"] = memory_profile_intent
        memory_profile_status = str(value.get("memory_profile_intent_status") or "")
        if memory_profile_status in {
            "profile_lookup", "history_recall", "intent_uncertain",
            "router_unavailable", "empty_input",
        }:
            receipt["memory_profile_intent_status"] = memory_profile_status
        if isinstance(value.get("last_user_question_recall"), bool):
            receipt["last_user_question_recall"] = value["last_user_question_recall"]
        if isinstance(value.get("durable_memory_opt_out"), bool):
            receipt["durable_memory_opt_out"] = value["durable_memory_opt_out"]
        if isinstance(value.get("durable_memory_opt_in"), bool):
            receipt["durable_memory_opt_in"] = value["durable_memory_opt_in"]
        durable_memory_scope_status = str(value.get("durable_memory_scope_status") or "")
        if durable_memory_scope_status in {
            "classified_ephemeral_only", "inherited_ephemeral_followup",
            "durable_allowed_or_uncertain", "router_unavailable",
        }:
            receipt["durable_memory_scope_status"] = durable_memory_scope_status
        scope_reason = str(value.get("durable_memory_scope_reason_code") or "")
        if scope_reason in {
            "explicit_current_turn_opt_out", "explicit_current_turn_opt_in",
            "inherited_recent_ephemeral_history_recall",
            "no_relevant_recent_ephemeral_source",
            "current_turn_not_linked_to_ephemeral_history",
        }:
            receipt["durable_memory_scope_reason_code"] = scope_reason
        source_offset = value.get("durable_memory_scope_source_user_offset")
        if isinstance(source_offset, int) and not isinstance(source_offset, bool):
            receipt["durable_memory_scope_source_user_offset"] = max(-12, min(0, source_offset))
        source_hash = str(
            value.get("durable_memory_scope_source_user_input_sha256")
            or value.get("source_user_input_sha256") or ""
        )
        if re.fullmatch(r"[a-fA-F0-9]{64}", source_hash):
            receipt["durable_memory_scope_source_user_input_sha256"] = source_hash.lower()
        if isinstance(value.get("response_format_revision"), bool):
            receipt["response_format_revision"] = value["response_format_revision"]
        response_revision_reason = str(value.get("response_format_revision_reason") or "")
        if response_revision_reason in {
            "semantic_previous_answer_revision", "below_semantic_revision_margin",
        }:
            receipt["response_format_revision_reason"] = response_revision_reason
        question_candidate_count = value.get("historical_question_candidate_count")
        if isinstance(question_candidate_count, int) and not isinstance(question_candidate_count, bool):
            receipt["historical_question_candidate_count"] = max(0, min(24, question_candidate_count))
        question_candidate_source = str(value.get("historical_question_candidate_source") or "")
        if question_candidate_source in {"cross_lingual_semantic_posture", "no_recent_user_history"}:
            receipt["historical_question_candidate_source"] = question_candidate_source
        for key in (
            "memory_profile_intent_profile_similarity",
            "memory_profile_intent_history_similarity",
            "memory_profile_intent_general_similarity",
            "memory_profile_intent_margin",
            "last_user_question_similarity",
            "other_history_target_similarity",
            "last_user_question_margin",
            "response_format_revision_similarity",
            "response_format_revision_competitor_similarity",
            "response_format_revision_margin",
            "durable_memory_opt_out_similarity",
            "durable_memory_default_similarity",
            "durable_memory_opt_out_margin",
            "durable_memory_opt_in_similarity",
            "durable_memory_opt_in_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        if value.get("memory_profile_intent_space") in {"nomic_v1.5", "unavailable"}:
            receipt["memory_profile_intent_space"] = value["memory_profile_intent_space"]
        memory_profile_reason = str(value.get("memory_profile_intent_reason") or "")
        if memory_profile_reason in {
            "cross_lingual_semantic_centroid_margin",
            "semantic_last_user_question_target",
            "router_unavailable",
            "empty_input",
        }:
            receipt["memory_profile_intent_reason"] = memory_profile_reason
        if isinstance(value.get("uncertainty_signal_candidate"), bool):
            receipt["uncertainty_signal_candidate"] = value["uncertainty_signal_candidate"]
        for key in (
            "uncertainty_positive_similarity",
            "uncertainty_negative_similarity",
            "uncertainty_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        uncertainty_reason = str(value.get("uncertainty_router_reason") or "")
        if uncertainty_reason in {
            "cross_lingual_semantic_centroid_margin",
            "below_uncertainty_signal_threshold", "router_unavailable",
        }:
            receipt["uncertainty_router_reason"] = uncertainty_reason
        if isinstance(value.get("continuing_commitment_candidate"), bool):
            receipt["continuing_commitment_candidate"] = value[
                "continuing_commitment_candidate"
            ]
        for key in (
            "commitment_positive_similarity",
            "commitment_negative_similarity",
            "commitment_margin",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        commitment_reason = str(value.get("commitment_router_reason") or "")
        if commitment_reason in {
            "cross_lingual_semantic_centroid_margin",
            "below_commitment_signal_threshold", "router_unavailable",
        }:
            receipt["commitment_router_reason"] = commitment_reason
        return receipt

    if value.get("type") == "cognitive_deliberation_receipt":
        receipt: dict[str, Any] = {
            "type": "cognitive_deliberation_receipt",
            "quality": "present",
            "status": str(value.get("status") or "unknown")[:32],
        }
        for key in ("cycles_run", "candidates_considered"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(10000, number))
        for key in (
            "final_utility", "internal_pressure", "internal_pressure_delta",
            "internal_meta_error", "efficacy_observation_meta_error",
            "efficacy_multiplier", "efficacy_score_delta",
        ):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = max(-10000.0, min(10000.0, numeric))
        candidate_type = str(value.get("selected_candidate_type") or "unknown")
        if candidate_type in {"goal", "thought", "tension", "curiosity", "memory", "relational", "creative", "narrative", "aspiration", "unknown"}:
            receipt["selected_candidate_type"] = candidate_type
        for key in (
            "synthesized", "efficacy_candidate_present", "efficacy_applied_to_focus",
            "efficacy_prediction_recorded",
        ):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        return receipt

    if value.get("type") == "cognitive_effect_receipt":
        receipt: dict[str, Any] = {"type": "cognitive_effect_receipt", "quality": "present"}
        status = str(value.get("status") or "")[:48]
        if status:
            receipt["status"] = status
        for key in (
            "relational_interaction_increment", "attractor_traits_changed",
            "beliefs_updated",
        ):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(1_000_000, number))
        if isinstance(value.get("causal_pair_available"), bool):
            receipt["causal_pair_available"] = value["causal_pair_available"]
        persistence = value.get("persistence")
        if persistence in {
            "not_attempted", "attempted_unverified",
            "operation_returned_effect_unverified",
        }:
            receipt["persistence"] = persistence
        return receipt

    if value.get("type") == "cognitive_organism_durable_scope_receipt":
        scope = str(value.get("scope") or "")
        if scope not in {"durable", "ephemeral_only"}:
            return None
        receipt: dict[str, Any] = {
            "type": "cognitive_organism_durable_scope_receipt",
            "scope": scope,
            "suppressed": bool(value.get("suppressed")),
        }
        writers = value.get("suppressed_writers")
        if isinstance(writers, (list, tuple)):
            safe_writers = []
            for writer in writers[:24]:
                name = str(writer or "")
                if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name):
                    safe_writers.append(name)
            if safe_writers:
                receipt["suppressed_writers"] = safe_writers
        return receipt

    if value.get("type") == "response_learning_receipt":
        return response_learning_evidence(value)

    if value.get("type") == "memory_profile_intent_receipt":
        receipt: dict[str, Any] = {
            "type": "memory_profile_intent_receipt",
            "quality": "present",
        }
        embedding_work = value.get("embedding_work")
        if isinstance(embedding_work, Mapping):
            safe_work = {}
            for key in (
                "cache_hit_inputs", "cache_miss_inputs",
                "endpoint_requests", "endpoint_inputs",
            ):
                number = embedding_work.get(key)
                if isinstance(number, int) and not isinstance(number, bool):
                    safe_work[key] = max(0, min(100000, number))
            if safe_work:
                receipt["embedding_work"] = safe_work
        intent = str(value.get("intent") or "")[:32]
        if intent in {"profile_lookup", "history_recall", "uncertain"}:
            receipt["intent"] = intent
        intent_candidate = str(value.get("intent_candidate") or "")[:32]
        if intent_candidate in {"profile_lookup", "history_recall", "uncertain"}:
            receipt["intent_candidate"] = intent_candidate
        resolution_reason = str(value.get("intent_resolution_reason") or "")[:64]
        if resolution_reason in {
            "memory_profile_centroid_thresholds",
            "rejected_conflicting_semantic_turn_kind",
        }:
            receipt["intent_resolution_reason"] = resolution_reason
        for key in (
            "last_user_question_recall",
            "last_user_question_recall_candidate",
        ):
            if isinstance(value.get(key), bool):
                receipt[key] = value[key]
        reason_code = str(value.get("reason_code") or "")[:64]
        if reason_code in {
            "semantic_last_user_question_target",
            "semantic_history_recall_target",
            "memory_profile_centroid_thresholds",
            "intent_uncertain",
        }:
            receipt["reason_code"] = reason_code
        for source_key in (
            "last_user_question_similarity",
            "other_history_target_similarity",
            "last_user_question_margin",
        ):
            number = value.get(source_key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[source_key] = round(max(-2.0, min(2.0, numeric)), 4)
        profile_subject = value.get("profile_subject")
        if isinstance(profile_subject, dict):
            subject = str(profile_subject.get("subject") or "")
            status = str(profile_subject.get("status") or "")
            if subject in {"user", "assistant", "uncertain"}:
                receipt["profile_subject"] = subject
            if status in {"classified", "uncertain", "unavailable"}:
                receipt["profile_subject_status"] = status
            for source_key, target_key in (
                ("user_similarity", "profile_subject_user_similarity"),
                ("assistant_similarity", "profile_subject_assistant_similarity"),
                ("margin", "profile_subject_margin"),
            ):
                number = profile_subject.get(source_key)
                if isinstance(number, (int, float)) and not isinstance(number, bool):
                    numeric = float(number)
                    if math.isfinite(numeric):
                        receipt[target_key] = round(max(-2.0, min(2.0, numeric)), 4)
        profile_shape = value.get("profile_query_shape")
        if isinstance(profile_shape, dict):
            shape = str(profile_shape.get("shape") or "")
            status = str(profile_shape.get("status") or "")
            if shape in {"broad_summary", "specific_fact", "uncertain"}:
                receipt["profile_query_shape"] = shape
            if status in {"classified", "uncertain", "unavailable"}:
                receipt["profile_query_shape_status"] = status
            for source_key, target_key in (
                ("broad_similarity", "profile_query_broad_similarity"),
                ("specific_similarity", "profile_query_specific_similarity"),
                ("margin", "profile_query_shape_margin"),
            ):
                number = profile_shape.get(source_key)
                if isinstance(number, (int, float)) and not isinstance(number, bool):
                    numeric = float(number)
                    if math.isfinite(numeric):
                        receipt[target_key] = round(max(-2.0, min(2.0, numeric)), 4)
        safe_scope = _safe_profile_fact_scope(value.get("profile_fact_scope"))
        if safe_scope is not None:
            receipt["profile_fact_scope"] = safe_scope
        semantic_act = value.get("semantic_turn_kind")
        if isinstance(semantic_act, dict):
            act_status = str(semantic_act.get("status") or "")
            act_kind = str(semantic_act.get("kind") or "")
            if act_status in {"classified", "uncertain", "unavailable"}:
                receipt["semantic_turn_kind_status"] = act_status
            if act_kind in {
                "topic", "retrieval", "social", "instruction", "feedback", "follow_up",
                "decision", "self_report", "selection", "independent_topic",
                "delegated_choice", "prior_answer_content_recall",
                "prior_answer_revision",
                "external_research_required", "computation", "uncertain",
            }:
                receipt["semantic_turn_kind"] = act_kind
            for source_key, target_key in (
                ("top_similarity", "semantic_turn_kind_similarity"),
                ("margin", "semantic_turn_kind_margin"),
            ):
                number = semantic_act.get(source_key)
                if isinstance(number, (int, float)) and not isinstance(number, bool):
                    numeric = float(number)
                    if math.isfinite(numeric):
                        receipt[target_key] = round(max(-2.0, min(2.0, numeric)), 4)
            if semantic_act.get("source") == "cross_lingual_semantic_centroid":
                receipt["semantic_turn_kind_source"] = semantic_act["source"]
            if "not a probability" in str(semantic_act.get("score_semantics") or ""):
                receipt["score_semantics"] = "uncalibrated Nomic cosine score; not a probability"
        return receipt

    if value.get("type") == "named_profile_fact_selection_receipt":
        query_shape = str(value.get("query_shape") or "uncertain")
        if query_shape not in {"broad_summary", "specific_fact", "uncertain"}:
            query_shape = "uncertain"
        match_status = str(value.get("match_status") or "unverified")
        if match_status not in {
            "not_applicable", "matched_provenanced_fact",
            "no_confident_provenanced_fact_match", "no_facts_in_requested_scope",
            "ambiguous_provenanced_candidates",
            "ambiguous_provenanced_candidates_delegated", "unverified",
        } and not match_status.startswith("fact_match_unavailable:"):
            match_status = "unverified"
        receipt = {
            "type": "named_profile_fact_selection_receipt",
            "quality": "present",
            "query_shape": query_shape,
            "match_status": match_status,
        }
        safe_scope = _safe_profile_fact_scope(value.get("profile_fact_scope"))
        if safe_scope is not None:
            receipt["profile_fact_scope"] = safe_scope
        for key in ("fact_count", "selected_fact_count", "source_ref_count", "candidate_fact_count"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(1000, number))
        for key in ("match_similarity", "match_margin"):
            number = value.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                numeric = float(number)
                if math.isfinite(numeric):
                    receipt[key] = round(max(-2.0, min(2.0, numeric)), 4)
        return receipt

    if value.get("type") == "semantic_topic_handoff_receipt":
        allowed_statuses = {
            "queued", "completed", "partial", "failed", "deferred",
            "skipped_non_topic_turn",
        }
        status = str(value.get("status") or "unverified")
        if status not in allowed_statuses:
            status = "unverified"
        receipt = {
            "type": "semantic_topic_handoff_receipt",
            "status": status,
            "quality": (
                "present" if status in {
                    "completed", "skipped_non_topic_turn",
                }
                else "failed" if status == "failed" else "unverified"
            ),
        }
        for key in (
            "extraction_status", "learning_status", "turn_kind",
            "persistence_status", "cag_status", "workspace_status",
            "curiosity_status", "profile_learning_status",
            "world_model_topic_profile_status",
        ):
            item = str(value.get(key) or "unknown")
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", item):
                receipt[key] = item
        for key in ("concepts_parsed", "concepts_persisted", "observations_persisted"):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(1000, number))
        if isinstance(value.get("profile_persisted"), bool):
            receipt["profile_persisted"] = value["profile_persisted"]
        if isinstance(value.get("world_model_topic_profile_persisted"), bool):
            receipt["world_model_topic_profile_persisted"] = value[
                "world_model_topic_profile_persisted"
            ]
        topic_concepts = value.get("world_model_topic_concepts_added")
        if isinstance(topic_concepts, int) and not isinstance(topic_concepts, bool):
            receipt["world_model_topic_concepts_added"] = max(
                0, min(1000, topic_concepts)
            )
        return receipt

    if value.get("type") == "semantic_extraction_receipt":
        receipt: dict[str, Any] = {
            "type": "semantic_extraction_receipt",
            "quality": "present",
            "status": str(value.get("status") or "unknown")[:32],
            "persistence_status": str(value.get("persistence_status") or "unverified")[:24],
            "cag_status": str(value.get("cag_status") or "unknown")[:24],
            "workspace_status": str(value.get("workspace_status") or "unknown")[:24],
        }
        turn_kind = str(value.get("turn_kind") or "")[:24]
        if turn_kind in {"topic", "retrieval", "social", "instruction", "feedback", "follow_up", "selection", "decision", "other", "unclassified"}:
            receipt["turn_kind"] = turn_kind
        goal_signal = str(value.get("goal_signal") or "")[:32]
        if goal_signal in {"continuing_commitment", "topic_only", "none"}:
            receipt["goal_signal"] = goal_signal
        learning_status = str(value.get("learning_status") or "")[:32]
        if learning_status in {
            "accepted_topic_turn", "accepted_decision_turn", "skipped_non_topic_turn",
            "skipped_semantic_parse_failure", "deferred_provider_busy",
            "deferred_retry_exhausted",
        }:
            receipt["learning_status"] = learning_status
        parse_status = str(value.get("parse_status") or "")[:40]
        if parse_status in {
            "completed", "failed", "unavailable", "not_needed_upstream_classification",
        }:
            receipt["parse_status"] = parse_status
        affect_interpretation_status = str(
            value.get("affect_interpretation_status") or ""
        )[:48]
        if affect_interpretation_status in {
            "skipped_upstream_deterministic_projection",
            "skipped_upstream_affect_policy",
        }:
            receipt["affect_interpretation_status"] = affect_interpretation_status
        parse_error_type = str(value.get("parse_error_type") or "").rsplit(".", 1)[-1][:48]
        if parse_error_type and parse_error_type.replace("_", "").isalnum():
            receipt["parse_error_type"] = parse_error_type
        if isinstance(value.get("retry_exhausted"), bool):
            receipt["retry_exhausted"] = value["retry_exhausted"]
        for key in (
            "concepts_parsed", "concept_upsert_calls_returned", "concepts_persisted",
            "observation_calls_returned", "observations_persisted",
            "relation_upsert_calls_returned", "relations_persisted",
        ):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(1000, number))
        if isinstance(value.get("dominant_topic_selected"), bool):
            receipt["dominant_topic_selected"] = value["dominant_topic_selected"]
        if isinstance(value.get("goal_signal_evidence_valid"), bool):
            receipt["goal_signal_evidence_valid"] = value["goal_signal_evidence_valid"]
        if isinstance(value.get("continuing_commitment_candidate"), bool):
            receipt["continuing_commitment_candidate"] = value[
                "continuing_commitment_candidate"
            ]
        if isinstance(value.get("uncertainty_candidate"), bool):
            receipt["uncertainty_candidate"] = value["uncertainty_candidate"]
        uncertainty_source = value.get("uncertainty_source_receipt")
        if isinstance(uncertainty_source, Mapping):
            source_receipt = {
                "status": str(uncertainty_source.get("status") or "unknown")[:40],
                "recorded": bool(uncertainty_source.get("recorded")),
            }
            persistence_status = str(uncertainty_source.get("persistence_status") or "")
            if persistence_status in {"persisted", "not_configured", "persistence_failed"}:
                source_receipt["persistence_status"] = persistence_status
            uncertainty_id = str(uncertainty_source.get("uncertainty_id") or "")
            if uncertainty_id and re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", uncertainty_id):
                source_receipt["uncertainty_id"] = uncertainty_id
            receipt["uncertainty_source_receipt"] = source_receipt
        affect_receipt = value.get("affect_interpretation_receipt")
        if isinstance(affect_receipt, Mapping):
            affect_status = str(affect_receipt.get("status") or "")
            safe_affect = {}
            if affect_status in {
                "recorded", "no_grounded_update", "not_requested",
                "skipped_non_user_source", "failed",
            }:
                safe_affect["status"] = affect_status
            feedback_parse_status = str(
                affect_receipt.get("feedback_parse_status") or ""
            )
            if feedback_parse_status in {
                "not_evaluated", "no_pending_candidate", "payload_missing",
                "missing_target", "candidate_id_unmatched", "invalid_action",
                "evidence_not_grounded", "revision_text_missing",
                "accepted_candidate", "candidate_payload_rejected",
            }:
                safe_affect["feedback_parse_status"] = feedback_parse_status
            candidate_count = affect_receipt.get("pending_event_candidate_count")
            if isinstance(candidate_count, int) and not isinstance(candidate_count, bool):
                safe_affect["pending_event_candidate_count"] = max(
                    0, min(1000, candidate_count)
                )
            for key in ("proposals_recorded", "feedback_recorded"):
                count = affect_receipt.get(key)
                if isinstance(count, int) and not isinstance(count, bool):
                    safe_affect[key] = max(0, min(1000, count))
            if safe_affect:
                receipt["affect_interpretation_receipt"] = safe_affect
        curiosity_status = str(value.get("curiosity_status") or "")[:32]
        if curiosity_status in {
            "stimulated", "unavailable", "failed", "skipped_peer_source",
            "no_grounded_dominant_topic", "skipped_non_topic_turn",
        }:
            receipt["curiosity_status"] = curiosity_status
        if isinstance(value.get("curiosity_topic_selected"), bool):
            receipt["curiosity_topic_selected"] = value["curiosity_topic_selected"]
        curiosity_level = value.get("curiosity_level_after")
        if isinstance(curiosity_level, (int, float)) and not isinstance(curiosity_level, bool):
            numeric = float(curiosity_level)
            if math.isfinite(numeric):
                receipt["curiosity_level_after"] = max(0.0, min(1.0, numeric))
        curiosity_error = str(value.get("curiosity_error_type") or "")
        if curiosity_error and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", curiosity_error):
            receipt["curiosity_error_type"] = curiosity_error
        duration = value.get("duration_ms")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            numeric = float(duration)
            if math.isfinite(numeric):
                receipt["duration_ms"] = max(0.0, min(600000.0, numeric))
        return receipt

    if {"query_sha256", "candidate_count", "candidates"}.issubset(value):
        candidates = []
        raw_candidates = value.get("candidates")
        if isinstance(raw_candidates, Iterable) and not isinstance(raw_candidates, (str, bytes, Mapping)):
            for candidate in raw_candidates:
                if not isinstance(candidate, Mapping):
                    continue
                candidates.append({
                    "ref": str(candidate.get("ref", ""))[:20],
                    "memory_tier": str(candidate.get("memory_tier", "unknown"))[:24],
                    "memory_type": str(candidate.get("memory_type", "unknown"))[:40],
                    "source": str(candidate.get("source", "memory_store"))[:40],
                    "retrieval_lane": _safe_memory_retrieval_lane(candidate.get("retrieval_lane")),
                    "timestamp_present": bool(candidate.get("timestamp_present")),
                    "relevance": candidate.get("relevance")
                    if isinstance(candidate.get("relevance"), (int, float))
                    and 0.0 <= float(candidate.get("relevance")) <= 1.0 else None,
                    "has_user_message": bool(candidate.get("has_user_message")),
                    "has_assistant_reply": bool(candidate.get("has_assistant_reply")),
                })
                if len(candidates) >= 12:
                    break
        try:
            candidate_count = max(0, min(1000, int(value.get("candidate_count", len(candidates)))))
        except (TypeError, ValueError, OverflowError):
            candidate_count = len(candidates)
        summary = {
            "type": "memory_retrieval_evidence",
            "query_sha256": str(value.get("query_sha256", ""))[:64],
            "query_source": str(value.get("query_source", "unknown"))[:32],
            "attention_mode": str(value.get("attention_mode", "unavailable"))[:24],
            "explicit_recall": bool(value.get("explicit_recall", False)),
            "candidate_count": candidate_count,
            "candidates": candidates,
            "quality": "present" if candidate_count else "empty",
        }
        if "candidate_count_before_recall_filter" in value:
            try:
                summary["candidate_count_before_recall_filter"] = max(
                    0, min(1000, int(value.get("candidate_count_before_recall_filter", candidate_count)))
                )
            except (TypeError, ValueError, OverflowError):
                summary["candidate_count_before_recall_filter"] = candidate_count
        # Keep the pre-filter membership evidence available to live audit readers.
        # It contains only stable hashed references and memory types, never source text.
        raw_before_filter = value.get("candidates_before_recall_filter")
        if isinstance(raw_before_filter, Iterable) and not isinstance(
            raw_before_filter, (str, bytes, Mapping)
        ):
            safe_before_filter = []
            for candidate in raw_before_filter:
                if not isinstance(candidate, Mapping):
                    continue
                ref = str(candidate.get("ref") or "")[:20]
                memory_type = re.sub(
                    r"[^A-Za-z0-9_.:-]", "", str(candidate.get("memory_type") or "unknown")
                )[:40]
                if re.fullmatch(r"[a-fA-F0-9]{20}", ref):
                    safe_before_filter.append({"ref": ref, "memory_type": memory_type or "unknown"})
                if len(safe_before_filter) >= 24:
                    break
            summary["candidates_before_recall_filter"] = safe_before_filter
        retrieval = value.get("retrieval")
        if isinstance(retrieval, Mapping):
            try:
                elapsed_ms = max(0.0, min(600000.0, float(retrieval.get("elapsed_ms", 0))))
            except (TypeError, ValueError, OverflowError):
                elapsed_ms = None
            try:
                vector_candidate_count = max(
                    0, min(100000, int(retrieval.get("vector_candidate_count", 0)))
                )
            except (TypeError, ValueError, OverflowError):
                vector_candidate_count = 0
            try:
                primary_returned_count = max(
                    0, min(100000, int(retrieval.get("primary_returned_count", 0)))
                )
            except (TypeError, ValueError, OverflowError):
                primary_returned_count = 0
            try:
                final_pool_count = max(
                    0, min(100000, int(retrieval.get("final_pool_count", candidate_count)))
                )
            except (TypeError, ValueError, OverflowError):
                final_pool_count = candidate_count
            summary["retrieval"] = {
                "backend": str(retrieval.get("backend") or "unreported")[:24],
                "fallback_reason": str(retrieval.get("fallback_reason") or "")[:64],
                "vector_candidate_count": vector_candidate_count,
                "primary_returned_count": primary_returned_count,
                "final_pool_count": final_pool_count,
                "elapsed_ms": elapsed_ms,
            }
            model = retrieval.get("embedding_model")
            if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,96}", model):
                summary["retrieval"]["embedding_model"] = model
            dimension = retrieval.get("embedding_dim")
            if isinstance(dimension, int) and not isinstance(dimension, bool) and 0 < dimension <= 10000:
                summary["retrieval"]["embedding_dim"] = dimension
        return summary

    if {"injected_count", "records"}.issubset(value):
        records = []
        raw_records = value.get("records")
        if isinstance(raw_records, Iterable) and not isinstance(raw_records, (str, bytes, Mapping)):
            for record in raw_records:
                if not isinstance(record, Mapping):
                    continue
                records.append({
                    "ref": str(record.get("ref", ""))[:20],
                    "memory_tier": str(record.get("memory_tier", "unknown"))[:24],
                    "memory_type": str(record.get("memory_type", "unknown"))[:40],
                    "retrieval_lane": _safe_memory_retrieval_lane(record.get("retrieval_lane")),
                })
                if len(records) >= 12:
                    break
        try:
            injected_count = max(0, min(1000, int(value.get("injected_count", len(records)))))
        except (TypeError, ValueError, OverflowError):
            injected_count = len(records)
        return {
            "type": "memory_prompt_injection_evidence",
            "injected_count": injected_count,
            "records": records,
            "quality": "present" if injected_count else "empty",
        }

    if {"status", "source", "context_sha256"}.issubset(value):
        status = str(value.get("status", ""))[:32]
        quality_by_status = {
            "injected": "present",
            "fallback_identity_only": "present",
            "empty": "empty",
            "skipped_by_scope": "skipped",
            "skipped_by_subject": "skipped",
            "unavailable": "unavailable",
            "failed": "failed",
        }
        return {
            "type": "profile_context_evidence",
            "status": status,
            "source": str(value.get("source", ""))[:40],
            "context_sha256": str(value.get("context_sha256", ""))[:64],
            "provenance_summary": value.get("provenance_summary", {}),
            "quality": quality_by_status.get(status, "unverified"),
        }

    profile_receipt_statuses = {
        "updated", "duplicate_explicit_profile_fact", "persistence_failed",
        "no_explicit_profile_fact", "quarantined_ephemeral_profile_data",
        "skipped_by_scope", "skipped_no_named_profile", "skipped_empty_message",
        "no_profile_returned", "no_grounded_profile_claim",
        "failed", "unavailable",
    }
    if {"status", "changed"}.issubset(value) and (
        "quarantined_count" in value or "persisted" in value
        or str(value.get("status", "")) in profile_receipt_statuses
    ):
        def optional_count(field_name: str) -> int | None:
            if field_name not in value or value.get(field_name) is None:
                return None
            try:
                return max(0, min(1000, int(value[field_name])))
            except (TypeError, ValueError, OverflowError):
                return None

        quarantined_count = optional_count("quarantined_count")
        extracted_count = optional_count("extracted_count")
        try:
            interaction_count = max(0, min(1_000_000, int(value.get("interaction_count", 0))))
        except (TypeError, ValueError, OverflowError):
            interaction_count = None
        status = str(value.get("status", ""))[:48]
        persisted_value = value.get("persisted")
        persisted = persisted_value if isinstance(persisted_value, bool) else None
        if status.startswith("skipped_"):
            quality = "skipped"
        elif status in {
            "no_explicit_profile_fact", "no_profile_returned",
            "no_grounded_profile_claim", "quarantined_ephemeral_profile_data",
        }:
            quality = "empty"
        elif status in {"persistence_failed", "failed"} or persisted is False:
            quality = "failed"
        elif persisted is True:
            quality = "present"
        else:
            quality = "unverified"
        categories = value.get("categories_updated")
        if categories is not None and not isinstance(categories, (list, tuple)):
            categories = None
        receipt = {
            "type": "profile_learning_receipt",
            "status": status,
            "changed": bool(value.get("changed")),
            "persisted": persisted,
            "categories_updated": (
                [str(item)[:32] for item in categories[:8]]
                if isinstance(categories, (list, tuple)) else None
            ),
            "extracted_count": extracted_count,
            "quarantined_count": quarantined_count,
            "interaction_count": interaction_count,
            "learning_scope": str(value.get("learning_scope") or "")[:48] or None,
            "quality": quality,
        }
        for key in (
            "source_turn_records_in_memory",
            "source_turn_records_persisted",
        ):
            number = value.get(key)
            if isinstance(number, int) and not isinstance(number, bool):
                receipt[key] = max(0, min(1000, number))
        return receipt

    return None

