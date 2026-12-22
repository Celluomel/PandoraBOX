from types import SimpleNamespace
import json
from unittest.mock import Mock, patch

from cognition.goal_completion import record_goal_completion
from cognition.goal_engine import Goal, GoalEngine
from cognition.thought_thread_engine import ThoughtThreadEngine, ThoughtThreadStatus
from cognition.thought_thread_engine import TTEContext


class _Narrative:
    def __init__(self):
        self.chapters = []

    def record_chapter(self, **chapter):
        self.chapters.append(chapter)


def test_completion_does_not_claim_or_narrate_when_engine_rejects_write():
    narrative = _Narrative()
    engine = SimpleNamespace(complete_goal=lambda *_args, **_kwargs: False)
    with patch("cognition.goal_completion.get_narrative_identity", return_value=narrative):
        result = record_goal_completion(
            {
                "id": "goal-1", "topic": "cognitive integrity", "origin": "autonomous",
                "actions_taken": 1, "non_introspective_actions": 1,
            },
            goal_engine=engine,
        )

    assert result is False
    assert narrative.chapters == []


def test_completion_requires_dal_to_confirm_persistence_before_narrative():
    narrative = _Narrative()
    dal = SimpleNamespace(save_goal=lambda _goal: False)
    goal = {
        "id": "goal-2", "topic": "cognitive integrity", "origin": "autonomous",
        "status": "active", "completion": 0.25,
        "actions_taken": 1, "non_introspective_actions": 1,
    }
    with patch("cognition.goal_completion.get_narrative_identity", return_value=narrative):
        result = record_goal_completion(
            goal,
            dal=dal,
        )

    assert result is False
    assert goal["status"] == "active"
    assert goal["completion"] == 0.25
    assert narrative.chapters == []


def test_completion_dal_failure_restores_object_state():
    goal = SimpleNamespace(
        id="goal-object-failure", topic="cognitive integrity", origin="autonomous",
        status="dormant", completion=0.4,
        actions_taken=1, non_introspective_actions=1,
    )
    dal = SimpleNamespace(save_goal=lambda _goal: False)

    assert record_goal_completion(goal, dal=dal) is False
    assert goal.status == "dormant"
    assert goal.completion == 0.4


def test_completion_narrative_follows_confirmed_engine_write():
    narrative = _Narrative()
    engine = SimpleNamespace(complete_goal=Mock(return_value=True))
    with patch("cognition.goal_completion.get_narrative_identity", return_value=narrative):
        result = record_goal_completion(
            {
                "id": "goal-3", "topic": "cognitive integrity", "origin": "autonomous",
                "actions_taken": 1, "non_introspective_actions": 1,
            },
            goal_engine=engine,
            reason="criterion met",
        )

    assert result is True
    assert len(narrative.chapters) == 1
    assert "criterion met" in narrative.chapters[0]["description"]
    receipt = engine.complete_goal.call_args.kwargs["completion_outcome"]
    assert receipt["schema"] == "goal_completion.v1"
    assert receipt["verifier"] == "goal_completion_eligible"
    assert receipt["evidence_ref"].startswith("goal_completion:goal-3:")


def test_goal_engine_persists_only_canonical_verified_completion_outcomes(tmp_path):
    engine = GoalEngine(None, persistence_file=str(tmp_path / "goals.json"))
    goal = Goal(
        id="goal-receipt", topic="verify goal outcome", origin="autonomous",
        priority=0.8, energy=0.8, created_cycle=1, last_active=1,
        actions_taken=1, non_introspective_actions=1,
    )
    engine._goals[goal.id] = goal

    receipt = {
        "schema": "goal_completion.v1",
        "status": "success",
        "evidence_ref": "goal_completion:goal-receipt:receipt-1",
        "outcome_statement": "The canonical completion gate passed.",
        "confidence": 1.0,
        "verifier": "goal_completion_eligible",
        "private_text": "must not persist",
    }
    assert engine.complete_goal(goal.id, completion_outcome=receipt) is True

    loaded = GoalEngine(None, persistence_file=str(tmp_path / "goals.json"))
    outcomes = loaded.get_completed_goal_outcomes()
    assert outcomes == [{
        "schema": "goal_completion.v1",
        "goal_id": "goal-receipt",
        "status": "success",
        "evidence_ref": "goal_completion:goal-receipt:receipt-1",
        "outcome_statement": "The canonical completion gate passed.",
        "confidence": 1.0,
        "verifier": "goal_completion_eligible",
    }]


def test_goal_engine_rejects_unverified_completion_outcome_receipt(tmp_path):
    engine = GoalEngine(None, persistence_file=str(tmp_path / "goals.json"))
    goal = Goal(
        id="goal-unverified", topic="unverified goal", origin="autonomous",
        priority=0.8, energy=0.8, created_cycle=1, last_active=1,
    )
    engine._goals[goal.id] = goal

    assert engine.complete_goal(goal.id, completion_outcome={
        "schema": "goal_completion.v1", "status": "success",
        "evidence_ref": "invented", "outcome_statement": "claimed",
        "confidence": 1.0, "verifier": "llm",
    }) is True
    assert engine.get_completed_goal_outcomes() == []


def test_goal_engine_retains_dal_completed_receipt_in_history(tmp_path):
    receipt = {
        "schema": "goal_completion.v1",
        "goal_id": "dal-goal-1",
        "status": "success",
        "evidence_ref": "goal_completion:dal-goal-1:receipt-1",
        "outcome_statement": "The canonical completion gate passed.",
        "confidence": 1.0,
        "verifier": "goal_completion_eligible",
    }
    path = tmp_path / "goals.json"
    path.write_text(json.dumps({"goals": {
        "dal-goal-1": {
            "id": "dal-goal-1", "name": "DAL completed goal",
            "status": "completed", "completion": 1.0,
            "completion_outcome": receipt,
        }
    }}), encoding="utf-8")

    engine = GoalEngine(None, persistence_file=str(path))

    assert engine.get_goal_by_id("dal-goal-1").status == "completed"
    assert engine.get_completed_goal_outcomes() == [receipt]


def test_goal_completion_receipt_flows_from_goal_engine_into_tte(tmp_path):
    goals = GoalEngine(None, persistence_file=str(tmp_path / "goals.json"))
    goal = Goal(
        id="goal-e2e", topic="end-to-end verified goal", origin="autonomous",
        priority=0.8, energy=0.8, created_cycle=1, last_active=1,
        actions_taken=1, non_introspective_actions=1,
    )
    goals._goals[goal.id] = goal
    tte = ThoughtThreadEngine(str(tmp_path / "threads.json"))
    thread = tte.spawn_thread(TTEContext(), {
        "topic": goal.topic,
        "goal": goal.desired_effect,
        "source": "goal_engine",
        "source_ref": goal.id,
    })

    with patch("cognition.goal_completion.load_current_tensions", return_value={}):
        assert record_goal_completion(goal, goal_engine=goals) is True

    context = ThoughtThreadEngine.collect_context(
        SimpleNamespace(ai_system=SimpleNamespace(goal_engine=goals))
    )
    assert context.world_state["goal_threads"] == []
    assert len(context.world_state["completed_goal_outcomes"]) == 1
    assert tte.step(context) == []

    outcome = thread.current_state["verified_outcome"]
    assert thread.status is ThoughtThreadStatus.COMPLETED
    assert outcome["status"] == "success"
    assert outcome["evidence_ref"].startswith("goal_completion:goal-e2e:")
    assert tte.last_step_report["goal_threads_resolved_from_receipt"] == 1


def test_goal_engine_does_not_skip_lifecycle_when_completion_write_fails(tmp_path):
    engine = GoalEngine(None, persistence_file=str(tmp_path / "goals.json"))
    goal = Goal(
        id="goal-lifecycle", topic="investigate cognitive lifecycle",
        origin="autonomous", priority=0.8, energy=0.10,
        created_cycle=1, last_active=1, persistence=10,
        actions_taken=3, non_introspective_actions=1,
        source_concept_kind="autonomous_motivation",
        source_concept_method="goal_engine.derive_motivations",
        source_concept_ref="autonomous_domain:investigate cognitive lifecycle",
        source_provenance_records=[{
            "kind": "autonomous_motivation",
            "method": "goal_engine.derive_motivations",
            "ref": "autonomous_domain:investigate cognitive lifecycle",
        }],
    )
    assert engine.add_goal(goal)

    with (
        patch("cognition.goal_completion.goal_completion_eligible", return_value=(True, "eligible")),
        patch("cognition.goal_completion.load_current_tensions", return_value={}),
        patch("cognition.goal_completion.record_goal_completion", return_value=False),
    ):
        engine.update_goals()

    assert engine.get_goal_by_id(goal.id).status == "dormant"
