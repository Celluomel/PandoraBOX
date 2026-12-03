"""Structured language-model selection for cognitive goal operations.

This module asks the configured language model to interpret a goal in its
original language and order registered capabilities. It does not route by
matching words or phrases. A selection is a plan proposal, not proof that the
operations will achieve the goal.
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
    """Ask for a bounded semantic plan; fail to the registered order explicitly."""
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

    prompt = _planning_prompt(objective, candidates)
    schema = {
        "name": "goal_operation_sequence",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "follow_up_operations": {
                    "type": "array",
                    "items": {"type": "string", "enum": follow_up_candidates},
                    "minItems": 1,
                    "maxItems": min(_MAX_FOLLOW_UP_OPERATIONS, len(follow_up_candidates)),
                    "uniqueItems": True,
                },
            },
            "required": ["follow_up_operations"],
            "additionalProperties": False,
        },
    }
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
            max_tokens=128,
            temperature=0.1,
            json_schema=schema,
            _allow_interactive_turn=False,
            _allow_empty_stream_fallback=False,
            _stream_structured_output=True,
            _retry_structured_on_length=False,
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

    try:
        payload = json.loads(str(completion.get("text") or ""))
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


def _planning_prompt(objective: str, candidates: list[str]) -> str:
    capability_lines = "\n".join(
        f"- {operation}: {_OPERATION_DESCRIPTIONS[operation]}"
        for operation in candidates
    )
    return (
        "Choose and order one to three follow-up operations that are most relevant "
        "to making grounded progress on the goal below. Interpret the goal in its "
        "original language. The system will perform memory_recall first when that "
        "capability is registered. Choose only operations that are actually listed; "
        "do not invent actions or claim success.\n\n"
        f"Goal: {str(objective).strip()[:1000]}\n"
        f"Registered capabilities:\n{capability_lines}"
    )
