"""Semantic selection for cognitive goal operations.

This module asks the configured language model to interpret a goal in its
original language and order registered capabilities. It does not route by
matching words or phrases. The model returns a bounded JSON proposal which is
validated locally; a selection is not proof that the operations will achieve
the goal.
"""
from __future__ import annotations

import json
from typing import Any, Iterable


_OPERATION_DESCRIPTIONS = {
    "memory_recall": "Retrieve prior episodic or semantic evidence relevant to the objective.",
    "self_question": "Form an internal analysis or answer using available evidence.",
    "bisociative_hypothesis": "Propose a clearly labeled hypothesis by connecting distinct evidence.",
    "web_search": "Retrieve current external information and sources relevant to the objective.",
    "user_question": "Ask the user for information needed to make progress on the objective.",
}
_MAX_FOLLOW_UP_OPERATIONS = 3


def rank_goal_operations(
    objective: str,
    operations: Iterable[str],
    *,
    llm: Any = None,
    cycle_id: int | None = None,
    turn_id: str | None = None,
) -> dict[str, Any]:
    """Ask for a bounded semantic plan; validate its JSON and capability IDs."""
    candidates = list(dict.fromkeys(
        str(operation) for operation in operations
        if str(operation) in _OPERATION_DESCRIPTIONS
    ))
    fallback = list(candidates)
    if not candidates:
        return {"status": "no_supported_candidates", "sequence": [], "provider_call_count": 0}
    if not str(objective or "").strip():
        return {
            "status": "unavailable", "sequence": fallback,
            "reason_code": "empty_objective", "provider_call_count": 0,
        }
    follow_up_candidates = [item for item in candidates if item != "memory_recall"]
    if not follow_up_candidates:
        return {
            "status": "single_candidate", "sequence": candidates,
            "provider_call_count": 0,
        }
    if llm is None:
        return {
            "status": "unavailable", "sequence": fallback,
            "reason_code": "planner_llm_unavailable", "provider_call_count": 0,
        }

    generate = getattr(llm, "generate_bare_result", None)
    if not callable(generate):
        return {
            "status": "unavailable", "sequence": fallback,
            "reason_code": "structured_generation_unavailable", "provider_call_count": 0,
        }

    prompt = _planning_prompt(
        objective,
        follow_up_candidates,
        memory_recall_first="memory_recall" in candidates,
    )
    try:
        completion = generate(
            prompt,
            system_prompt=(
                "You are the planning component of a cognitive system. Interpret the "
                "objective by meaning in its original language. Select only from the "
                "provided registered operations. Do not use phrase matching, do not "
                "claim any operation has run, and do not provide hidden reasoning. "
                "Return only the requested structured object."
            ),
            max_tokens=192,
            temperature=0.1,
            _allow_interactive_turn=False,
            _allow_empty_stream_fallback=False,
            _audit_origin="cognition.intention_reasoner.goal_operation_selection",
            _audit_cycle_id=cycle_id,
            _audit_operation="select_goal_operations",
            audit_turn_id=turn_id or "",
        )
    except Exception as exc:
        return {
            "status": "unavailable", "sequence": fallback,
            "reason_code": type(exc).__name__, "provider_call_count": None,
        }

    if not isinstance(completion, dict):
        return {
            "status": "unverified", "sequence": fallback,
            "reason_code": "invalid_completion_receipt", "provider_call_count": None,
        }
    call_count = max(0, int(completion.get("provider_call_count", 0) or 0))
    completion_status = str(completion.get("status") or "unknown").strip().casefold()
    if completion_status != "ok" or completion.get("completion_verified") is not True:
        return {
            "status": "deferred" if completion_status == "deferred" else "unverified",
            "sequence": fallback,
            "reason_code": str(completion.get("reason") or completion_status)[:80],
            "provider_call_count": call_count,
        }

    raw_payload = str(completion.get("text") or "").strip()
    if raw_payload.startswith("```"):
        lines = raw_payload.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            raw_payload = "\n".join(lines[1:-1]).strip()
    try:
        payload = json.loads(raw_payload)
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = None
    selected = payload.get("follow_up_operations") if isinstance(payload, dict) else None
    if not isinstance(selected, list) or not selected:
        return {
            "status": "unverified", "sequence": fallback,
            "reason_code": "invalid_operation_sequence", "provider_call_count": call_count,
        }
    selected = [str(item) for item in selected]
    if (
        len(selected) > _MAX_FOLLOW_UP_OPERATIONS
        or len(selected) != len(set(selected))
        or any(item not in follow_up_candidates for item in selected)
    ):
        return {
            "status": "unverified", "sequence": fallback,
            "reason_code": "operation_sequence_outside_capabilities",
            "provider_call_count": call_count,
        }

    sequence = (["memory_recall"] if "memory_recall" in candidates else []) + selected
    return {
        "status": "planned",
        "sequence": sequence,
        "provider_call_count": call_count,
        "completion_verified": True,
        "selection_basis": "structured semantic language-model planning",
        "effect_status": "not_measured",
    }


def _planning_prompt(
    objective: str,
    candidates: list[str],
    *,
    memory_recall_first: bool,
) -> str:
    capability_lines = "\n".join(
        f"- {operation}: {_OPERATION_DESCRIPTIONS[operation]}"
        for operation in candidates
    )
    prerequisite = (
        "The system has already scheduled memory_recall as the first step; do not "
        "include it in follow_up_operations.\n"
        if memory_recall_first else ""
    )
    return (
        "Choose and order one to three follow-up operations that are most relevant "
        "to making grounded progress on the goal below. Interpret the goal in its "
        "original language. Choose follow-up operations only from the list below; "
        "do not invent actions or claim success. Return exactly one JSON object with "
        "the field follow_up_operations containing the ordered operation IDs. Do not "
        "add Markdown fences or prose.\n"
        f"{prerequisite}\n"
        f"Goal: {str(objective).strip()[:1000]}\n"
        f"Follow-up capabilities:\n{capability_lines}"
    )
