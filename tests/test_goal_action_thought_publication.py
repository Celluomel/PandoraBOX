import hashlib
import tempfile
import unittest
from types import SimpleNamespace

from cognition.goal_action_executor import (
    GoalActionExecutor,
    _self_question_belief_provenance,
    _self_question_quality_status,
)
from cognition.thought_stream import ThoughtStream
from core.data.access import DataAccess
from core.data.schemas import make_belief


class GoalActionThoughtPublicationTests(unittest.TestCase):
    def test_unverified_active_goal_is_refused_before_action_dispatch(self):
        goal = SimpleNamespace(
            id="legacy-rappelle", topic="rappelle", priority=0.9, energy=0.9,
        )
        engine = SimpleNamespace(
            get_active_goals=lambda **_kwargs: [goal],
            goal_provenance_verdict=lambda _goal: (
                False, "source_receipt_incomplete_or_ineligible",
            ),
        )
        executor = GoalActionExecutor(SimpleNamespace(
            ai_system=SimpleNamespace(goal_engine=engine),
        ))

        result = executor.run_tick(
            preferred_goal_id=goal.id,
            selection_is_authoritative=True,
            cycle_id=42,
        )

        self.assertIsNone(result)
        self.assertEqual(
            executor._last_tick_outcome["reason_code"],
            "goal_source_provenance_unverified",
        )

    def test_external_thought_is_visible_and_survives_stream_persistence(self):
        with tempfile.TemporaryDirectory() as folder:
            stream = ThoughtStream(SimpleNamespace(_data_dir=folder))

            self.assertTrue(stream.add(
                "Validated self-reflection",
                source="goal_action.self_question",
                priority=0.55,
                thought_type="goal_action",
                topic="audit",
            ))
            self.assertEqual(stream.recent(1)[0].content, "Validated self-reflection")
            self.assertTrue(stream._persist_dirty)
            stream.flush()

            restored = ThoughtStream(SimpleNamespace(_data_dir=folder))
            thought = restored.recent(1)[0]
            self.assertEqual(thought.content, "Validated self-reflection")
            self.assertEqual(thought.source, "goal_action.self_question")
            self.assertEqual(thought.thought_type, "goal_action")
            self.assertEqual(thought.topic, "audit")

    def test_executor_reports_workspace_and_thoughtstream_acceptance(self):
        stream = ThoughtStream(SimpleNamespace())

        class Workspace:
            def broadcast(self, **_kwargs):
                return True

        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        executor._o = SimpleNamespace(thought_stream=stream, workspace=Workspace())

        result = executor._add_thought(
            "Validated reflection", source="goal_action.self_question",
            topic="memory retrieval audit",
        )

        self.assertTrue(result["thought_stream_recorded"])
        self.assertTrue(result["workspace_broadcast"])
        self.assertEqual(
            result["thought_id_ref"],
            hashlib.sha256(stream.recent(1)[0].id.encode()).hexdigest()[:20],
        )
        self.assertEqual(stream.recent(1)[0].content, "Validated reflection")
        self.assertEqual(stream.recent(1)[0].topic, "memory retrieval audit")

    def test_publication_is_admitted_when_any_cognitive_consumer_accepts(self):
        admitted = GoalActionExecutor._publication_was_admitted
        self.assertTrue(admitted({
            "thought_stream_recorded": True,
            "workspace_broadcast": False,
        }))
        self.assertTrue(admitted({
            "thought_stream_recorded": False,
            "workspace_broadcast": True,
        }))
        self.assertFalse(admitted({
            "thought_stream_recorded": False,
            "workspace_broadcast": False,
        }))
        self.assertFalse(admitted(None))

    def test_empty_external_thought_is_rejected(self):
        stream = ThoughtStream(SimpleNamespace())
        self.assertFalse(stream.add("  "))
        self.assertFalse(stream.add("not valid priority", priority=float("nan")))
        self.assertEqual(stream.recent(), [])

    def test_goal_receipt_failure_is_reported_without_raising(self):
        class GoalEngine:
            def mark_action(self, *_args, **_kwargs):
                raise OSError("persistence unavailable")

        self.assertFalse(GoalActionExecutor._persist_goal_action_receipt(
            GoalEngine(), "goal-a", "self_question", "execution-a", 4
        ))

    def test_self_question_belief_persists_exact_action_and_cycle_provenance(self):
        with tempfile.TemporaryDirectory() as folder:
            goal = SimpleNamespace(
                id="goal-audit-1",
                topic="cognitive architecture",
                source_thought_id="thought-source-7",
                source_turn_id="turn-source-9",
            )
            insight = "A generated reflection about how I organize reasoning."
            source = _self_question_belief_provenance(
                goal,
                execution_id="act-audit-16305",
                cycle_id=16305,
                process_instance_id="34420:instance-audit",
                insight=insight,
                quality_status=_self_question_quality_status(None),
            )
            belief = make_belief(
                name="insight_cognitive_architecture",
                value=0.6,
                confidence=0.45,
            )
            belief.update(source)
            belief["statement"] = insight
            belief["category"] = "insight"

            dal = DataAccess(persona_dir=folder)
            self.assertTrue(dal.save_belief(belief))
            stored = dal.get_belief_by_name("insight_cognitive_architecture")

            self.assertEqual(stored["statement"], insight)
            self.assertEqual(stored["epistemic_status"], "provisional_generated_insight")
            self.assertEqual(stored["semantic_quality_status"], "semantic_validator_unavailable")
            self.assertEqual(stored["source_action_execution_id"], "act-audit-16305")
            self.assertEqual(stored["source_cycle_id"], 16305)
            self.assertEqual(stored["source_process_instance_id"], "34420:instance-audit")
            self.assertEqual(stored["source_goal_id"], "goal-audit-1")
            self.assertEqual(stored["source_goal_thought_id"], "thought-source-7")
            self.assertEqual(stored["source_turn_id"], "turn-source-9")
            self.assertEqual(stored["provenance_status"], "complete")

    def test_unavailable_semantic_validation_is_reported_not_replaced_by_language_gate(self):
        self.assertEqual(
            _self_question_quality_status(None),
            "semantic_validator_unavailable",
        )
        self.assertEqual(
            _self_question_quality_status(True),
            "semantic_embedding_passed",
        )
        self.assertEqual(
            _self_question_quality_status(False),
            "semantic_embedding_rejected",
        )

    def test_self_question_source_receipt_is_incomplete_without_action_identity(self):
        source = _self_question_belief_provenance(
            SimpleNamespace(id="goal-audit-2", topic="audit"),
            execution_id="",
            cycle_id=None,
            process_instance_id="",
            insight="A provisional reflection.",
            quality_status="semantic_validator_unavailable",
        )

        self.assertEqual(source["provenance_status"], "incomplete")
        self.assertEqual(source["source_action_execution_id"], "")
        self.assertIsNone(source["source_cycle_id"])

if __name__ == "__main__":
    unittest.main()
