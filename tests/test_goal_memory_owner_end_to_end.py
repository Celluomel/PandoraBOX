from pathlib import Path
from types import SimpleNamespace

from cognition.goal_action_executor import GoalActionExecutor
from cognition.goal_engine import Goal
from cognition.semantic_extractor import SemanticExtractor
from cognition.semantic_memory import SemanticMemory


class _OwnerAwareMemory:
    def __init__(self):
        self.calls = []

    def retrieve_memories_with_receipt(self, query, limit=3, owner_user_id=None):
        self.calls.append((query, limit, owner_user_id))
        return ([{"text": "A stored episode about robot navigation and its user."}], {
            "backend": "faiss", "fallback_reason": None,
            "vector_candidate_count": 1, "returned_count": 1,
        })


def test_user_owner_survives_extraction_goal_provenance_and_delayed_recall(tmp_path: Path):
    semantic = SemanticMemory(str(tmp_path / "semantic.sqlite"))
    extractor = SemanticExtractor(semantic)
    extractor._parse = lambda user_text, *_args, **_kwargs: (
        ["robot navigation"], [], "robot navigation", 0.2, "topic",
        "continuing_commitment", user_text,
    )

    for turn_id in ("fred-turn-1", "fred-turn-2"):
        receipt = extractor._extract(
            "I will continue developing robot navigation.", "Recorded.",
            None, None, turn_id=turn_id, goal_commitment_candidate=True,
            user_id="fred",
        )
        assert receipt["status"] == "completed"
        assert receipt["owner_user_id"] == "fred"

    extractor._extract(
        "I will continue developing robot navigation.", "Recorded.",
        None, None, turn_id="other-turn-1", goal_commitment_candidate=True,
        user_id="other-user",
    )

    fred_evidence = semantic.recent_user_topic_evidence(user_id="fred")
    other_evidence = semantic.recent_user_topic_evidence(user_id="other-user")
    assert len(fred_evidence) == 1
    assert fred_evidence[0]["turn_ids"] == ["fred-turn-1", "fred-turn-2"]
    assert other_evidence == []

    goal = Goal(
        id="owner-scoped-recall", topic=fred_evidence[0]["topic"],
        origin="user_semantic_commitment", priority=0.7, energy=0.7,
        created_cycle=1, last_active=1,
        source_turn_id="fred-turn-2",
        source_evidence_turn_ids=fred_evidence[0]["turn_ids"],
        source_user_id=fred_evidence[0]["user_id"],
    )
    memory = _OwnerAwareMemory()
    executor = GoalActionExecutor.__new__(GoalActionExecutor)
    executor._o = SimpleNamespace(
        semantic_memory=semantic,
        ai_system=SimpleNamespace(memory_system=memory, _active_user_id="other-user"),
    )
    executor._add_thought = lambda *args, **kwargs: {
        "thought_stream_recorded": True, "workspace_broadcast": True,
    }

    result = executor._try_memory_recall(goal)

    assert result["success"] is True
    assert memory.calls == [("robot navigation", 3, "fred")]
