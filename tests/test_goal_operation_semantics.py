"""Structured goal planning uses model intent and validates capability IDs."""
import json
from pathlib import Path
import sys
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", package)

from cognition.goal_operation_semantics import rank_goal_operations


class StructuredPlanner:
    def __init__(self, operations=None, *, status="ok", completion_verified=True):
        self.operations = operations or ["web_search", "self_question"]
        self.status = status
        self.completion_verified = completion_verified
        self.calls = []

    def generate_bare_result(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return {
            "text": json.dumps({"follow_up_operations": self.operations}),
            "status": self.status,
            "completion_verified": self.completion_verified,
            "provider_call_count": 1,
        }


def test_original_language_goal_is_sent_to_structured_planner_once():
    operations = ["memory_recall", "self_question", "web_search", "user_question"]
    for objective in (
        "Find recent evidence for a research question",
        "Trouver des preuves récentes pour une question de recherche",
    ):
        provider = StructuredPlanner(["web_search", "self_question"])
        result = rank_goal_operations(
            objective, operations, llm=provider, cycle_id=17, turn_id="turn-source-9",
        )

        assert result["status"] == "planned"
        assert result["sequence"] == ["memory_recall", "web_search", "self_question"]
        assert result["provider_call_count"] == 1
        assert result["effect_status"] == "not_measured"
        assert len(provider.calls) == 1
        prompt, kwargs = provider.calls[0]
        assert objective in prompt
        assert kwargs["_allow_interactive_turn"] is False
        assert kwargs["_audit_cycle_id"] == 17
        assert kwargs["audit_turn_id"] == "turn-source-9"


def test_plan_call_carries_source_turn_and_created_cycle_provenance():
    provider = StructuredPlanner(["self_question"])
    result = rank_goal_operations(
        "Quel est le but ?", ["memory_recall", "self_question"],
        llm=provider, cycle_id=23, turn_id="turn-source-4",
    )
    assert result["status"] == "planned"
    assert provider.calls[0][1]["_audit_cycle_id"] == 23
    assert provider.calls[0][1]["audit_turn_id"] == "turn-source-4"


def test_unavailable_or_unverified_provider_keeps_neutral_candidate_order():
    candidates = ["memory_recall", "self_question", "web_search"]
    unavailable = rank_goal_operations("Quel est le but ?", candidates)
    assert unavailable["status"] == "unavailable"
    assert unavailable["sequence"] == candidates

    incomplete = rank_goal_operations(
        "Quel est le but ?", candidates,
        llm=StructuredPlanner(status="unverified", completion_verified=False),
    )
    assert incomplete["status"] == "unverified"
    assert incomplete["sequence"] == candidates


def test_provider_cannot_inject_an_unregistered_operation():
    candidates = ["memory_recall", "self_question", "web_search"]
    result = rank_goal_operations(
        "Resolve a question", candidates,
        llm=StructuredPlanner(["write_firmware", "self_question"]),
    )
    assert result["status"] == "unverified"
    assert result["reason_code"] == "operation_sequence_outside_capabilities"
    assert result["sequence"] == candidates


def test_single_capability_needs_no_provider_call():
    result = rank_goal_operations("relevant objective", ["memory_recall"])
    assert result["status"] == "single_candidate"
    assert result["sequence"] == ["memory_recall"]
    assert result["provider_call_count"] == 0


def test_provider_exception_does_not_invent_call_count():
    class RaisingPlanner:
        def generate_bare_result(self, *_args, **_kwargs):
            raise RuntimeError("provider failure")

    result = rank_goal_operations(
        "Resolve a question", ["memory_recall", "self_question"],
        llm=RaisingPlanner(),
    )
    assert result["status"] == "unavailable"
    assert result["provider_call_count"] is None
