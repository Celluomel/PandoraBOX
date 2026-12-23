import json
import asyncio
import tempfile
import unittest
from contextlib import contextmanager
from types import ModuleType
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

# Import the executor without triggering cognition.__init__'s optional FAISS
# native loader; this suite exercises planner/receipt behavior only.
ROOT = Path(__file__).resolve().parents[1]
cognition_package = ModuleType("cognition")
cognition_package.__path__ = [str(ROOT / "cognition")]
import sys
sys.modules.setdefault("cognition", cognition_package)

from cognition.goal_action_executor import (
    GoalActionExecutor,
    _generation_completion_problem,
    _retain_generated_text,
    _usable_model_text,
)


class GoalActionResolutionFeedbackTests(unittest.TestCase):
    def test_generated_text_is_never_silently_truncated(self):
        complete = "A hypothesis that is longer than the old 180-character cutoff " + "x" * 150

        self.assertEqual(_retain_generated_text(complete, max_chars=800), complete)
        self.assertIsNone(_retain_generated_text(complete + "x" * 700, max_chars=800))

    def test_empty_or_error_model_text_is_not_usable_cognitive_output(self):
        self.assertFalse(_usable_model_text(""))
        self.assertFalse(_usable_model_text("Error: provider offline"))
        self.assertFalse(_usable_model_text("too short"))
        self.assertTrue(_usable_model_text("A complete hypothesis grounded in evidence."))

    def test_cognitive_llm_action_requires_verified_provider_completion(self):
        self.assertEqual(
            _generation_completion_problem({"status": "truncated", "completion_verified": False}),
            "provider_output_truncated",
        )
        self.assertEqual(
            _generation_completion_problem({"status": "ok", "completion_verified": False}),
            "provider_completion_unverified",
        )
        self.assertEqual(
            _generation_completion_problem({"status": "ok", "completion_verified": True}),
            "",
        )

    def test_provider_connect_timeout_defers_once_instead_of_failing_goal_action(self):
        class OfflineLLM:
            calls = 0

            def generate_bare_result(self, *_args, **_kwargs):
                self.calls += 1
                return {"text": "", "status": "error", "reason": "ConnectTimeout"}

        @contextmanager
        def acquired_slot(**_kwargs):
            yield True

        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        llm = OfflineLLM()
        with patch("core.llm_scheduler.llm_scheduler.sync_slot", side_effect=acquired_slot):
            result = asyncio.run(executor._generate_background_llm(
                llm, "hypothesis", "test_action", 100, 0.4,
                execution_id="exec-1", cycle_id=7,
            ))

        self.assertEqual(result["status"], "deferred")
        self.assertTrue(result["defer_current_cycle"])
        self.assertIn("provider transport unavailable", result["reason"])
        self.assertEqual(llm.calls, 1)

    def test_deferred_goal_action_records_nonfailure_on_origin_cycle(self):
        record = Mock(return_value=True)
        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        executor._pending_predictions = {}
        executor._o = SimpleNamespace(_loop=SimpleNamespace(record_async_cycle_stage=record))

        executor._defer_async_action(
            SimpleNamespace(id="goal-1"), "self_question",
            "provider transport unavailable: ConnectTimeout",
            execution_id="exec-1", cycle_id=7,
        )

        args, kwargs = record.call_args
        self.assertEqual(args[:3], (7, "goal_action_executor.self_question", "deferred"))
        self.assertEqual(kwargs["metrics"]["reason_code"], "provider_transport_unavailable")
        self.assertNotIn("success", kwargs["metrics"])
        self.assertFalse(kwargs["metrics"]["goal_state_persisted"])

    def test_deferred_goal_action_preserves_bounded_contention_cause(self):
        cases = (
            ("interactive turn active", "deferred_interactive_turn"),
            ("provider busy", "deferred_provider_busy"),
            ("scheduler busy", "deferred_scheduler_busy"),
            ("provider transport unavailable: timeout", "provider_transport_unavailable"),
            ("opaque wait result", "deferred_unclassified"),
        )
        for reason, expected_code in cases:
            with self.subTest(reason=reason):
                record = Mock(return_value=True)
                executor = GoalActionExecutor.__new__(GoalActionExecutor)
                executor._pending_predictions = {}
                executor._o = SimpleNamespace(
                    _loop=SimpleNamespace(record_async_cycle_stage=record)
                )

                executor._defer_async_action(
                    SimpleNamespace(id="goal-1"), "self_question", reason,
                    execution_id="exec-1", cycle_id=7,
                )

                _args, kwargs = record.call_args
                self.assertEqual(kwargs["metrics"]["reason_code"], expected_code)
                self.assertEqual(
                    kwargs["output"]["reason_code"], expected_code
                )
                self.assertNotIn("success", kwargs["metrics"])

    def test_terminal_plan_outcome_is_forwarded_to_tte_with_goal_provenance(self):
        recorded = []
        planner = SimpleNamespace(
            record_goal_action_outcome=lambda *args, **kwargs: None
        )
        tte = SimpleNamespace(
            record_action_receipt=lambda *args, **kwargs: recorded.append((args, kwargs))
        )
        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        executor._o = SimpleNamespace(_loop=SimpleNamespace(
            _long_horizon_planner=planner,
            _tte=tte,
        ))
        goal = SimpleNamespace(id="goal-1")

        executor._record_plan_outcome(
            goal, "memory_recall", True, "recalled evidence",
            execution_id="exec-17", cycle_id=23,
        )

        assert recorded == [(("goal-1",), {
            "action": "memory_recall",
            "success": True,
            "execution_id": "exec-17",
            "cycle_id": 23,
            "result": "recalled evidence",
            "evidence_ref": "execution:exec-17",
        })]

    def test_generated_insight_text_cannot_change_evaluator_weights(self):
        with tempfile.TemporaryDirectory() as folder:
            data_dir = Path(folder)
            sma = SimpleNamespace(_tension_priority=0.65, propose_change=lambda *_a: True)
            executor = GoalActionExecutor.__new__(GoalActionExecutor)
            executor._o = SimpleNamespace(
                ai_system=SimpleNamespace(liberty_self_mod=sma),
                _data_dir=data_dir,
            )

            result = executor._record_resolution_outcome(
                SimpleNamespace(origin="test_hypothesis"),
                "This could perhaps be a concrete and useful insight.",
            )

            self.assertFalse(result)
            self.assertEqual(sma._tension_priority, 0.65)
            self.assertFalse((data_dir / "evaluator_weights.json").exists())


if __name__ == "__main__":
    unittest.main()
