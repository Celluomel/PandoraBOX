"""Regression tests for PandoraBOX's intention -> plan -> outcome loop."""
import json
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
import sys
from types import ModuleType
from types import SimpleNamespace as NS

# Keep this test independent of optional numerical/audio packages imported by
# cognition/__init__.py; the planning modules themselves are stdlib-only.
ROOT = Path(__file__).resolve().parents[1]
cognition_package = ModuleType("cognition")
cognition_package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", cognition_package)
core_package = ModuleType("core")
core_package.__path__ = [str(ROOT / "core")]
sys.modules.setdefault("core", core_package)
from cognition.long_horizon_planner import LongHorizonPlanner, Plan, PlanStep
from cognition.goal_action_executor import GoalActionExecutor
from cognition.goal_engine import Goal, GoalEngine, Motivation
from cognition.intention_reasoner import IntentionReasoner
from cognition.prompt_context_budget import PromptContextBudget
from core.planning.multi_step_planner import MultiStepPlanner
from managers.llm_manager import LLMManager, LMStudioProvider


def _reserve_step(planner, goal, execution_id, cycle_id=None):
    operation = planner.next_action_for_goal(goal)
    assert operation
    assert planner.reserve_goal_action_execution(
        str(goal.id), operation, execution_id, cycle_id,
    )
    return operation


def _reserve_aspiration_step(
    planner, domain, operation, execution_id, *, step_index=0, cycle_id=None,
):
    assert planner.reserve_autonomous_action_execution(
        domain,
        operation,
        execution_id,
        expected_step_index=step_index,
        cycle_id=cycle_id,
    )


class _Prediction:
    def __init__(self, cost=0.04, gain=0.03, confidence=0.8):
        self.self_deltas = {"cognitive_energy": -cost}
        self.world_deltas = {"user_trust": gain}
        self.confidence = confidence


class _WorldModel:
    def __init__(self):
        self.contexts = []

    def read_state(self):
        return [0.9, 0.8, 0.8, 0.7, 0.5, 0.6, 0.2, 0.3]

    def predict_from_context(self, action_type, context):
        self.contexts.append((action_type, list(context)))
        return _Prediction()


class _Workspace:
    def __init__(self):
        self.events = []

    def broadcast(self, **event):
        self.events.append(event)
        return True


class _GoalOperationLLM:
    def __init__(self):
        self.calls = []

    def generate_bare_result(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return {
            "text": json.dumps({
                "follow_up_operations": [
                    "self_question", "bisociative_hypothesis", "web_search",
                ],
            }),
            "status": "ok",
            "completion_verified": True,
            "provider_call_count": 1,
        }


class IntentionPlanningTests(unittest.TestCase):
    def _planner(self, folder):
        world_model = _WorldModel()
        loop = NS(_world_self_dynamics=world_model, _causal_mechanism=None)
        aspiration = NS(
            domain="epistemic",
            description="Understand an unresolved question",
            tension=0.8,
        )
        organism = NS(
            _loop=loop,
            aspirational_self=NS(aspirations={"legacy-id": aspiration}),
            workspace=_Workspace(),
            goal_operation_llm=_GoalOperationLLM(),
        )
        planner = LongHorizonPlanner(
            organism, NS(), path=str(Path(folder) / "plans.json")
        )
        return planner, world_model, aspiration

    def test_status_prioritizes_active_plans_and_bounds_archived_plan_list(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            planner._plans = {
                f"completed:{index}": Plan(
                    aspiration_domain=f"completed:{index}", steps=[],
                    resource_reserve=0.2, revision_trigger=0.25, horizon=0,
                    status="completed", created_at=float(index), last_revised=float(index),
                )
                for index in range(30)
            }
            planner._plans["goal:active"] = Plan(
                aspiration_domain="goal:active", steps=[], resource_reserve=0.2,
                revision_trigger=0.25, horizon=0, status="active",
                created_at=1.0, last_revised=1.0,
            )

            status = planner.status()

        self.assertEqual(status["active_plans"], 1)
        self.assertEqual(status["total_plans"], 31)
        self.assertEqual(status["plans_returned"], 20)
        self.assertEqual(status["plans"][0]["domain"], "goal:active")
        self.assertEqual(status["plans"][0]["status"], "active")
        self.assertEqual(status["plans"][1]["status"], "completed")

    def test_read_only_status_and_self_report_do_not_close_stale_goal_plans(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="stale-goal", topic="persisted goal", status="completed")
            planner._ai = NS(goal_engine=NS(
                get_goal_by_id=lambda goal_id: goal if goal_id == goal.id else None,
            ))
            plan = Plan(
                aspiration_domain="goal:stale-goal",
                steps=[PlanStep(
                    sequence=0, action_type="analytical", operation="memory_recall",
                    expected_cost=0.03, expected_gain=0.02,
                )],
                resource_reserve=0.22,
                revision_trigger=0.25,
                horizon=1,
                source="goal",
                source_id=goal.id,
                status="active",
            )
            planner._plans["goal:stale-goal"] = plan

            status = planner.status()
            planner.factual_self_report_snapshot()

            self.assertEqual(status["plans"][0]["status"], "active")
            self.assertEqual(plan.status, "active")

    def test_self_report_carries_goal_source_provenance_into_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="goal-provenance", topic="cognitive architecture", status="active",
                origin="develop_capabilities", priority=0.8, energy=0.7,
                created_cycle=14, source_turn_id="turn-22",
                source_evidence_turn_ids=["turn-21", "turn-22"],
                source_concept_method="semantic_memory.recent_user_topic_evidence",
                source_concept_kind="user_semantic_commitment",
                source_concept_ref="concept:17",
                source_provenance_records=[{
                    "kind": "user_semantic_commitment",
                    "method": "semantic_memory.recent_user_topic_evidence",
                    "ref": "concept:17",
                    "source_turn_ids": ["turn-21", "turn-22"],
                }],
            )
            planner._organism.ai_system = NS(goal_engine=NS(
                get_cached_active_goals_for_reporting=lambda min_activation=0.1: [goal],
                get_active_goals=lambda min_activation=0.1: [goal],
            ))

            snapshot = planner.factual_self_report_snapshot()
            fragment = planner.factual_self_report_fragment()

            self.assertEqual(
                snapshot["active_goals"][0]["source_concept_kind"],
                "user_semantic_commitment",
            )
            self.assertEqual(
                snapshot["active_goals"][0]["source_evidence_turn_ids"],
                ["turn-21", "turn-22"],
            )
            self.assertIn("concept_ref=concept:17", fragment)
            self.assertIn("evidence_turns=turn-21,turn-22", fragment)
            self.assertIn("merged_source[kind=user_semantic_commitment", fragment)

    def test_aspiration_plan_uses_public_context_prediction(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, world_model, aspiration = self._planner(folder)
            plan = planner._build_plan(aspiration)

            self.assertIsNotNone(plan)
            self.assertEqual(plan.source, "aspiration")
            self.assertTrue(plan.steps)
            self.assertTrue(world_model.contexts)
            self.assertTrue(all(step.operation for step in plan.steps))
            self.assertTrue(all(
                step.operation in GoalActionExecutor.AUTONOMOUS_PLAN_OPERATORS
                for step in plan.steps
            ))

    def test_aspiration_plan_advances_predicted_state_between_operator_choices(self):
        class StateSensitiveWorldModel(_WorldModel):
            def predict_from_context(self, action_type, context):
                self.contexts.append((action_type, list(context)))
                trust_gain = (
                    0.18 if action_type in {"philosophical", "deep_reasoning"}
                    else 0.03
                )
                if context[5] >= 0.78:
                    trust_gain = 0.20 if action_type == "analytical" else 0.01
                return _Prediction(cost=0.04, gain=trust_gain, confidence=0.8)

            @staticmethod
            def advance_context(context, self_deltas, world_deltas):
                projected = list(context)
                projected[0] = max(
                    0.0, min(1.0, projected[0] + self_deltas.get("cognitive_energy", 0.0))
                )
                projected[5] = max(
                    0.0, min(1.0, projected[5] + world_deltas.get("user_trust", 0.0))
                )
                return projected

        with tempfile.TemporaryDirectory() as folder:
            planner, _, aspiration = self._planner(folder)
            world_model = StateSensitiveWorldModel()
            planner._organism._loop._world_self_dynamics = world_model

            plan = planner._build_plan(aspiration)

            self.assertIsNotNone(plan)
            self.assertGreaterEqual(len(plan.steps), 2)
            self.assertEqual(plan.steps[0].action_type, "philosophical")
            self.assertEqual(plan.steps[0].operation, "self_question")
            self.assertEqual(plan.steps[1].action_type, "analytical")
            self.assertEqual(plan.steps[1].operation, "memory_recall")
            first_context = world_model.contexts[0][1]
            second_context = next(
                context for _, context in world_model.contexts
                if context != first_context
            )
            self.assertGreater(second_context[5], first_context[5])
            # Planning an internal operator must not invent another user
            # interaction just because it advances the hypothetical state.
            self.assertEqual(second_context[6], first_context[6])

    def test_aspiration_planner_does_not_score_unmodeled_operators(self):
        class PartiallyModeledWorldModel(_WorldModel):
            def predict_from_context(self, action_type, context):
                self.contexts.append((action_type, list(context)))
                if action_type in {"philosophical", "deep_reasoning"}:
                    return None
                return _Prediction(cost=0.04, gain=0.03, confidence=0.8)

        with tempfile.TemporaryDirectory() as folder:
            planner, _, aspiration = self._planner(folder)
            model = PartiallyModeledWorldModel()
            planner._organism._loop._world_self_dynamics = model

            plan = planner._build_plan(aspiration)

        self.assertIsNotNone(plan)
        self.assertEqual(plan.steps[0].action_type, "analytical")
        self.assertEqual(plan.steps[0].operation, "memory_recall")
        self.assertTrue(all(step.action_type == "analytical" for step in plan.steps))

    def test_aspiration_planner_returns_no_plan_without_modeled_consequences(self):
        class UnmodeledWorldModel(_WorldModel):
            def predict_from_context(self, action_type, context):
                self.contexts.append((action_type, list(context)))
                return None

        with tempfile.TemporaryDirectory() as folder:
            planner, _, aspiration = self._planner(folder)
            planner._organism._loop._world_self_dynamics = UnmodeledWorldModel()

            self.assertIsNone(planner._build_plan(aspiration))

    def test_stale_aspiration_plan_refresh_preserves_completed_evidence(self):
        class StateSensitiveWorldModel(_WorldModel):
            def predict_from_context(self, action_type, context):
                self.contexts.append((action_type, list(context)))
                gain = 0.18 if action_type in {"philosophical", "deep_reasoning"} else 0.03
                if context[5] >= 0.78:
                    gain = 0.20 if action_type == "analytical" else 0.01
                return _Prediction(cost=0.04, gain=gain, confidence=0.8)

            @staticmethod
            def advance_context(context, self_deltas, world_deltas):
                projected = list(context)
                projected[0] += self_deltas.get("cognitive_energy", 0.0)
                projected[5] += world_deltas.get("user_trust", 0.0)
                return projected

        with tempfile.TemporaryDirectory() as folder:
            planner, _, aspiration = self._planner(folder)
            planner._organism._loop._world_self_dynamics = StateSensitiveWorldModel()
            completed = PlanStep(
                sequence=0, action_type="philosophical", operation="self_question",
                expected_cost=0.04, expected_gain=0.18, status="completed",
                result="prior supported result", execution_id="exec-1",
                cycle_id=12, output_ref="output-ref-1",
            )
            stale = Plan(
                aspiration_domain="epistemic",
                steps=[
                    completed,
                    PlanStep(sequence=1, action_type="philosophical", operation="self_question",
                             expected_cost=0.04, expected_gain=0.18),
                ],
                resource_reserve=0.22, revision_trigger=0.25, horizon=2,
                steps_completed=1, planning_model_version=1,
                last_outcome={"status": "completed", "execution_id": "exec-1"},
            )
            planner._plans["epistemic"] = stale

            refreshed = planner._refresh_aspiration_plan_model(aspiration, stale)

            self.assertTrue(refreshed)
            replacement = planner._plans["epistemic"]
            self.assertEqual(replacement.planning_model_version, 2)
            self.assertEqual(replacement.steps_completed, 1)
            self.assertEqual(replacement.steps[0].output_ref, "output-ref-1")
            self.assertEqual(replacement.steps[0].execution_id, "exec-1")
            self.assertEqual(replacement.last_outcome["execution_id"], "exec-1")
            self.assertEqual(len(replacement.superseded_steps), 1)
            self.assertEqual(
                replacement.superseded_steps[0]["superseded_reason"],
                "planner_model_state_simulation_updated",
            )

    def test_stale_plan_refresh_bypasses_long_regular_planning_cadence(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            planner._plans["epistemic"] = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="philosophical", operation="self_question",
                    expected_cost=0.04, expected_gain=0.18,
                )],
                resource_reserve=0.22, revision_trigger=0.25, horizon=1,
                planning_model_version=1,
            )

            with patch(
                "cognition.long_horizon_planner.threading.Thread",
                return_value=NS(start=Mock()),
            ):
                report = planner.tick(22399)

        self.assertTrue(report["aspiration_plan_model_refresh_due"])
        self.assertEqual(report["aspiration_planning"], "scheduled")

    def test_stale_plan_without_modeled_operator_is_blocked_without_losing_receipts(self):
        class UnmodeledWorldModel(_WorldModel):
            def predict_from_context(self, action_type, context):
                self.contexts.append((action_type, list(context)))
                return None

        with tempfile.TemporaryDirectory() as folder:
            planner, _, aspiration = self._planner(folder)
            planner._organism._loop._world_self_dynamics = UnmodeledWorldModel()
            completed = PlanStep(
                sequence=0, action_type="philosophical", operation="self_question",
                expected_cost=0.04, expected_gain=0.18, status="completed",
                result="recorded result", execution_id="exec-kept",
                cycle_id=7, output_ref="output-kept",
            )
            stale = Plan(
                aspiration_domain="epistemic",
                steps=[
                    completed,
                    PlanStep(sequence=1, action_type="philosophical", operation="self_question",
                             expected_cost=0.04, expected_gain=0.18),
                ],
                resource_reserve=0.22, revision_trigger=0.25, horizon=2,
                steps_completed=1, planning_model_version=1,
            )
            planner._plans["epistemic"] = stale

            handled = planner._refresh_aspiration_plan_model(aspiration, stale)

            self.assertTrue(handled)
            self.assertEqual(stale.status, "blocked")
            self.assertEqual(stale.planning_model_version, 2)
            self.assertEqual(stale.steps_completed, 1)
            self.assertEqual(len(stale.steps), 1)
            self.assertEqual(stale.steps[0].execution_id, "exec-kept")
            self.assertEqual(stale.steps[0].output_ref, "output-kept")
            self.assertEqual(len(stale.superseded_steps), 1)
            self.assertEqual(
                stale.superseded_steps[0]["superseded_reason"],
                "no_modeled_operator_consequence",
            )

    def test_empty_store_bootstraps_and_persists_aspiration_plan(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            planner._run()

            self.assertEqual(planner.status()["active_plans"], 1)
            self.assertTrue((Path(folder) / "plans.json").exists())
            snapshot = planner.factual_self_report_snapshot()
            self.assertEqual(snapshot["dominant_plan"]["source"], "aspiration")
            self.assertEqual(
                snapshot["dominant_plan"]["next_operation_dispatch_path"],
                "none_advisory_aspiration",
            )
            self.assertIsNone(snapshot["dominant_plan"]["last_outcome"])
            self.assertIn(
                planner.preferred_next_action(),
                {"analytical", "philosophical", "deep_reasoning", "social",
                 "creative", "technical", "emotional"},
            )

    def test_tick_reserves_goal_plan_work_until_worker_finishes(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            planner._organism.aspirational_self = None
            planner._plans["existing-aspiration"] = Plan(
                aspiration_domain="existing-aspiration", steps=[PlanStep(
                    sequence=0, action_type="analytical", operation="memory_recall",
                    expected_cost=0.03, expected_gain=0.02,
                )], resource_reserve=0.22, revision_trigger=0.25, horizon=1,
                source="aspiration",
            )
            goals = [
                NS(id="goal-a", topic="first", status="active"),
                NS(id="goal-b", topic="second", status="active"),
            ]
            planner._ai = NS(goal_engine=NS(
                get_cached_active_goals_for_reporting=lambda min_activation=0.10: goals,
                get_active_goals=lambda min_activation=0.10: goals,
            ))
            workers = []

            class DeferredThread:
                def __init__(self, target, args=(), **kwargs):
                    self.target, self.args = target, args
                    workers.append(self)

                def start(self):
                    return None

            with patch("cognition.long_horizon_planner.threading.Thread", DeferredThread):
                first = planner.tick(21)
                second = planner.tick(22)

            self.assertEqual(first["goal_plans_scheduled"], 2)
            self.assertEqual(second["goal_plans_scheduled"], 0)
            self.assertEqual(second["goal_plans_pending"], 2)
            self.assertEqual(len(workers), 1)

            workers[0].target(*workers[0].args)
            third = planner.tick(23)
            self.assertEqual(third["goal_plans_pending"], 0)
            self.assertEqual(third["goal_plans_scheduled"], 0)

    def test_tick_bootstraps_aspiration_once_while_worker_is_pending(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            workers = []

            class DeferredThread:
                def __init__(self, target, args=(), **kwargs):
                    self.target, self.args = target, args
                    workers.append(self)

                def start(self):
                    return None

            with patch("cognition.long_horizon_planner.threading.Thread", DeferredThread):
                first = planner.tick(21)
                second = planner.tick(22)

            self.assertEqual(first["aspiration_planning"], "scheduled")
            self.assertEqual(second["aspiration_planning"], "already_pending")
            aspiration_workers = [w for w in workers if w.args == (21,)]
            self.assertEqual(len(aspiration_workers), 1)

            aspiration_workers[0].target(*aspiration_workers[0].args)
            third = planner.tick(23)
            self.assertEqual(third["aspiration_planning"], "cadence_deferred")
            self.assertTrue(third["aspiration_plan_exists"])

    def test_trace_reports_active_goal_plan_separately_from_persistent_aspiration(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-1", topic="current cognitive goal", status="active")
            second_goal = NS(id="g-2", topic="second active goal", status="active")
            unplanned_goal = NS(
                id="g-3", topic="active goal without a plan", status="active",
                desired_effect="Create a grounded understanding",
            )
            planner._ai = NS(goal_engine=NS(
                get_cached_active_goals_for_reporting=lambda min_activation=0.10: [goal, second_goal, unplanned_goal],
                get_active_goals=lambda min_activation=0.10: [goal, second_goal, unplanned_goal],
                get_goal_by_id=lambda goal_id: {
                    goal.id: goal,
                    second_goal.id: second_goal,
                    unplanned_goal.id: unplanned_goal,
                }.get(goal_id),
            ))
            aspiration_plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(sequence=0, action_type="analytical", operation="memory_recall",
                                expected_cost=0.03, expected_gain=0.02)],
                resource_reserve=0.22, revision_trigger=0.25, horizon=1,
                source="aspiration", objective="Persistent background aspiration",
            )
            goal_plan = Plan(
                aspiration_domain="goal:g-1",
                steps=[PlanStep(sequence=0, action_type="analytical", operation="self_question",
                                expected_cost=0.03, expected_gain=0.02)],
                resource_reserve=0.22, revision_trigger=0.25, horizon=1,
                source="goal", source_id="g-1", objective="Plan for current cognitive goal",
            )
            second_goal_plan = Plan(
                aspiration_domain="goal:g-2",
                steps=[PlanStep(sequence=0, action_type="analytical", operation="web_search",
                                expected_cost=0.03, expected_gain=0.02)],
                resource_reserve=0.22, revision_trigger=0.25, horizon=1,
                source="goal", source_id="g-2", objective="Plan for second active goal",
                steps_completed=1,
                last_outcome={
                    "operation": "memory_recall", "success": True,
                    "result": "recalled grounded source", "execution_id": "act-latest",
                    "observed_at": 1234.0, "cycle_id": 31,
                },
            )
            planner._plans = {
                "epistemic": aspiration_plan,
                "goal:g-1": goal_plan,
                "goal:g-2": second_goal_plan,
            }

            snapshot = planner.factual_self_report_snapshot()

        self.assertEqual(snapshot["dominant_plan"]["source"], "goal")
        self.assertEqual(snapshot["dominant_plan"]["objective"], "Plan for second active goal")
        self.assertEqual(snapshot["dominant_plan"]["source_id"], "g-2")
        self.assertEqual(snapshot["dominant_plan"]["selection_basis"], "latest_terminal_execution_receipt")
        self.assertEqual(snapshot["active_goal_plan"]["source_id"], "g-1")
        self.assertEqual(snapshot["active_goal_plan"]["objective"], "Plan for current cognitive goal")
        self.assertEqual(snapshot["active_goal_plan"]["next_operation"], "self_question")
        self.assertEqual(snapshot["background_aspiration"]["objective"], "Persistent background aspiration")
        self.assertEqual(
            [item["source_id"] for item in snapshot["active_goal_plans"]],
            ["g-1", "g-2", "g-3"],
        )
        unplanned = snapshot["active_goal_plans"][2]
        self.assertEqual(unplanned["status"], "not_planned")
        self.assertEqual(unplanned["steps_total"], 0)
        self.assertEqual(unplanned["next_operation_status"], "not_planned")
        self.assertIsNone(unplanned["last_outcome"])

    def test_goal_intention_advances_only_on_verified_success(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="g-1", topic="understand causal planning",
                origin="resolve_uncertainty", created_cycle=17,
                source_turn_id="turn-goal-source",
            )
            plan = planner.ensure_goal_plan(goal, planning_cycle_id=33)

            self.assertEqual(
                [step.operation for step in plan.steps],
                ["memory_recall", "self_question", "bisociative_hypothesis", "web_search"],
            )
            self.assertTrue(plan.reasoning_episode_id)
            self.assertGreater(plan.reasoning_confidence, 0.0)
            self.assertEqual(plan.planning_cycle_id, 33)
            self.assertEqual(plan.goal_source_cycle_id, 17)
            self.assertEqual(plan.source_turn_id, "turn-goal-source")
            self.assertIn("language-model plan", plan.decision_rationale)
            planner_llm = planner._organism.goal_operation_llm
            self.assertEqual(len(planner_llm.calls), 1)
            _, planning_kwargs = planner_llm.calls[0]
            self.assertEqual(planning_kwargs["_audit_cycle_id"], 33)
            self.assertEqual(planning_kwargs["audit_turn_id"], "turn-goal-source")
            episode = planner._get_reasoner().get(plan.reasoning_episode_id)
            self.assertEqual(episode.planning_cycle_id, 33)
            self.assertEqual(episode.goal_source_cycle_id, 17)
            self.assertEqual(episode.operation_selection["planning_cycle_id"], 33)
            self.assertEqual(episode.operation_selection["goal_source_cycle_id"], 17)
            initial_decision = plan.decision_rationale
            initial_confidence = plan.reasoning_confidence
            _reserve_step(planner, goal, "exec-g-1-fail")
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", False, "no memory",
                execution_id="exec-g-1-fail",
            )
            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(planner.next_action_for_goal(goal), "memory_recall")
            self.assertIn("retry it once", plan.current_decision)
            self.assertEqual(plan.decision_revision, 1)
            self.assertEqual(plan.reasoning_confidence, initial_confidence)

            _reserve_step(planner, goal, "exec-g-1-success")
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "recalled evidence",
                execution_id="exec-g-1-success",
            )
            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(planner.next_action_for_goal(goal), "self_question")
            episode = planner._get_reasoner().get(plan.reasoning_episode_id)
            self.assertEqual(episode.status, "outcome_unverified")
            self.assertEqual(episode.outcomes[-1]["operation"], "memory_recall")
            self.assertIsNone(episode.outcomes[-1]["success"])
            self.assertTrue(episode.outcomes[-1]["execution_success"])
            self.assertFalse(episode.outcomes[-1]["effect_measured"])
            self.assertIn("objective effect remains unverified", plan.current_decision)
            self.assertIn("proceed with self_question", plan.current_decision)
            self.assertNotIn("memory_recall succeeded", plan.current_decision)
            self.assertEqual(plan.decision_revision, 2)
            self.assertEqual(plan.decision_rationale, initial_decision)
            self.assertEqual(episode.decision_rationale, plan.current_decision)

    def test_tick_goal_plan_job_keeps_scheduling_cycle_into_episode(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="g-background-cycle", topic="understand a live planning event",
                origin="explore", status="active", priority=0.7, created_cycle=None,
                source_turn_id="",
            )
            goal_engine = NS(
                get_cached_active_goals_for_reporting=lambda min_activation=0.1: [goal],
                get_active_goals=lambda min_activation=0.1: [goal],
                get_goal_by_id=lambda goal_id: goal if goal_id == goal.id else None,
            )
            planner._ai = NS(goal_engine=goal_engine)
            captured_threads = []

            class CapturedThread:
                def __init__(self, *, target, args=(), daemon=None, name=None):
                    self.target = target
                    self.args = args
                    self.daemon = daemon
                    self.name = name

                def start(self):
                    captured_threads.append(self)

            with patch("cognition.long_horizon_planner.threading.Thread", CapturedThread):
                tick = planner.tick(87)
            goal_job = next(
                item for item in captured_threads
                if item.target == planner._prepare_goal_plans_job
            )
            self.assertEqual(goal_job.args, ([goal], 87))
            self.assertEqual(tick["goal_plan_schedule_status"], "scheduled")
            goal_job.target(*goal_job.args)
            plan = planner._plans["goal:g-background-cycle"]
            episode = planner._get_reasoner().get(plan.reasoning_episode_id)
            llm = planner._organism.goal_operation_llm

        self.assertEqual(plan.planning_cycle_id, 87)
        self.assertEqual(episode.planning_cycle_id, 87)
        self.assertEqual(episode.goal_source_cycle_id, None)
        self.assertEqual(episode.operation_selection["planning_cycle_id"], 87)
        self.assertEqual(llm.calls[0][1]["_audit_cycle_id"], 87)

    def test_goal_planner_uses_structured_manager_not_persona_string_adapter(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            # Production's EnhancedAISystem.llm is an ExternalLLMAdapter that
            # returns strings. The shared AppState LLMManager is separately
            # injected on the organism and owns verified structured results.
            planner._ai = NS(llm=NS(generate_bare=lambda *_args, **_kwargs: "text only"))
            goal = NS(
                id="g-structured-manager", topic="compare evidence for an objective",
                origin="resolve_uncertainty", created_cycle=41,
                source_turn_id="turn-structured-manager",
            )

            plan = planner.ensure_goal_plan(goal)
            episode = planner._get_reasoner().get(plan.reasoning_episode_id)
            llm = planner._organism.goal_operation_llm

        self.assertEqual(episode.operation_selection["status"], "planned")
        self.assertEqual(episode.operation_selection["provider_call_count"], 1)
        self.assertEqual(len(llm.calls), 1)
        self.assertIn("language-model plan", plan.decision_rationale)

    def test_goal_outcome_persists_action_execution_provenance(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-provenance", topic="learn causal audit", origin="resolve_uncertainty")
            plan = planner.ensure_goal_plan(goal)

            _reserve_step(planner, goal, "act-cycle-31-1", 31)
            planner.record_goal_action_outcome(
                goal.id,
                "memory_recall",
                True,
                "recalled one relevant record",
                execution_id="act-cycle-31-1",
                cycle_id=31,
            )

            self.assertEqual(plan.last_outcome["execution_id"], "act-cycle-31-1")
            self.assertEqual(plan.last_outcome["cycle_id"], 31)
            self.assertEqual(plan.last_outcome["operation"], "memory_recall")

    def test_completed_memory_step_exposes_its_output_ref_to_the_next_step(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-output-chain", topic="understand causal memory", origin="resolve_uncertainty")
            plan = planner.ensure_goal_plan(goal)
            self.assertTrue(planner.reserve_goal_action_execution(
                goal.id, "memory_recall", "memory-exec-1", 73,
            ))
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "one source retrieved",
                execution_id="memory-exec-1", cycle_id=73,
                output_ref="sha256:thought-output-ref",
            )

            context = planner.previous_completed_step_output("goal:g-output-chain")
            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(plan.steps[0].output_ref, "sha256:thought-output-ref")
            self.assertEqual(context, {
                "operation": "memory_recall",
                "output_ref": "sha256:thought-output-ref",
                "execution_id": "memory-exec-1",
                "cycle_id": 73,
            })
            planner._save()
            reloaded, _, _ = self._planner(folder)
            reloaded_plan = reloaded._plans["goal:g-output-chain"]
            self.assertEqual(reloaded_plan.steps[0].output_ref, "sha256:thought-output-ref")
            self.assertEqual(
                reloaded.previous_completed_step_output("goal:g-output-chain"),
                context,
            )

    def test_unverified_or_non_memory_step_does_not_expose_prior_output(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="goal:g-unverified-output",
                steps=[
                    PlanStep(0, "memory_recall", 0.04, 0.03, operation="memory_recall",
                             status="unverified", output_ref="do-not-consume"),
                    PlanStep(1, "self_question", 0.04, 0.03, operation="self_question"),
                ],
                resource_reserve=0.2, revision_trigger=0.25, horizon=2,
                steps_completed=1,
            )
            planner._plans["goal:g-unverified-output"] = plan
            self.assertIsNone(planner.previous_completed_step_output("goal:g-unverified-output"))

    def test_replayed_execution_receipt_cannot_advance_repeated_operation_step(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-replay", topic="reject replayed receipts", origin="resolve_uncertainty")
            plan = planner.ensure_goal_plan(goal)
            plan.steps = [
                PlanStep(0, "memory_recall", 0.04, 0.03, operation="memory_recall"),
                PlanStep(1, "memory_recall", 0.04, 0.03, operation="memory_recall"),
            ]
            plan.steps_completed = 0

            self.assertTrue(planner.reserve_goal_action_execution(
                goal.id, "memory_recall", "execution-first", 10,
            ))
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "first retrieval completed",
                execution_id="execution-first", cycle_id=10,
            )
            self.assertEqual(plan.steps_completed, 1)

            self.assertTrue(planner.reserve_goal_action_execution(
                goal.id, "memory_recall", "execution-second", 11,
            ))
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "replayed first receipt",
                execution_id="execution-first", cycle_id=10,
            )
            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(plan.steps[1].status, "pending")

            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "second retrieval completed",
                execution_id="execution-second", cycle_id=11,
            )
            self.assertEqual(plan.steps_completed, 2)

    def test_goal_success_without_execution_receipt_is_not_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-unverified", topic="learn receipt discipline", origin="resolve_uncertainty")
            plan = planner.ensure_goal_plan(goal)

            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "claimed recall without execution id"
            )

            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].status, "unverified")
            self.assertIsNone(plan.last_outcome["success"])
            self.assertEqual(plan.last_outcome["status"], "unverified")
            self.assertIn("execution receipt", plan.current_decision)

    def test_failed_autonomous_action_does_not_complete_aspiration_step(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[
                    PlanStep(
                        sequence=0,
                        action_type="analytical",
                        operation="memory_recall",
                        expected_cost=0.05,
                        expected_gain=0.05,
                    ),
                ],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan
            _reserve_aspiration_step(
                planner, "epistemic", "memory_recall", "exec-failed", cycle_id=9,
            )

            planner.record_autonomous_action_outcome(
                "memory_recall", False, "no usable evidence",
                aspiration_domain="epistemic", execution_id="exec-failed",
                cycle_id=9, expected_step_index=0,
            )

            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].status, "pending")
            self.assertEqual(plan.steps[0].attempts, 1)
            self.assertEqual(plan.last_outcome["success"], False)
            self.assertIn("progress was not advanced", plan.current_decision)

    def test_async_failure_reason_reaches_aspiration_plan_and_cycle_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="philosophical",
                    operation="self_question", expected_cost=0.05,
                    expected_gain=0.05,
                )],
                resource_reserve=0.2, revision_trigger=0.25, horizon=1,
                source="aspiration", status="active",
            )
            planner._plans["epistemic"] = plan
            _reserve_aspiration_step(
                planner, "epistemic", "self_question", "exec-provider-failure",
                cycle_id=61,
            )
            executor = GoalActionExecutor(planner._organism)
            executor._record_async_cycle_evidence = Mock()
            executor._autonomous_plan_contexts["exec-provider-failure"] = {
                "planner": planner,
                "aspiration_domain": "epistemic",
                "expected_step_index": 0,
                "operation": "self_question",
                "execution_id": "exec-provider-failure",
                "cycle_id": 61,
            }

            receipt = executor._finalize_async_action(
                NS(id="aspiration:epistemic", topic="cognitive audit"),
                "self_question", False,
                "provider completion could not be verified",
                evidence={"reason_code": "provider_completion_unverified"},
                execution_id="exec-provider-failure", cycle_id=61,
            )

            self.assertEqual(receipt["reason_code"], "provider_completion_unverified")
            self.assertEqual(
                plan.last_outcome["reason_code"], "provider_completion_unverified"
            )
            self.assertEqual(plan.last_outcome["execution_id"], "exec-provider-failure")
            self.assertEqual(plan.steps_completed, 0)
            cycle_receipt = executor._record_async_cycle_evidence.call_args
            self.assertEqual(
                cycle_receipt.kwargs["metrics"]["reason_code"],
                "provider_completion_unverified",
            )

    def test_autonomous_action_without_plan_provenance_cannot_advance_aspiration(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="analytical", operation="memory_recall",
                    expected_cost=0.05, expected_gain=0.05,
                )],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan
            _reserve_aspiration_step(
                planner, "epistemic", "memory_recall", "turn-abc", cycle_id=42,
            )

            planner.record_autonomous_action_outcome(
                "memory_recall", True, "result without source plan"
            )

            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.last_outcome, {})

    def test_successful_aspiration_step_persists_its_own_result_and_execution_link(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="analytical", operation="memory_recall",
                    expected_cost=0.05, expected_gain=0.05,
                )],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan
            _reserve_aspiration_step(
                planner, "epistemic", "memory_recall", "turn-abc", cycle_id=42,
            )

            planner.record_autonomous_action_outcome(
                "memory_recall", True, "recalled one relevant user-authored record",
                aspiration_domain="epistemic", execution_id="turn-abc", cycle_id=42,
                expected_step_index=0,
            )

            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(plan.steps[0].status, "completed")
            self.assertEqual(plan.steps[0].result, "recalled one relevant user-authored record")
            self.assertEqual(plan.steps[0].execution_id, "turn-abc")
            self.assertEqual(plan.steps[0].cycle_id, 42)
            self.assertGreater(plan.steps[0].observed_at, 0)
            self.assertEqual(plan.last_outcome["result"], plan.steps[0].result)
            self.assertEqual(plan.last_outcome["execution_id"], "turn-abc")
            self.assertEqual(plan.last_outcome["cycle_id"], 42)
            self.assertTrue(plan.last_outcome["result_provided"])
            self.assertFalse(plan.last_outcome["effect_measured"])

            persisted = json.loads(planner._path.read_text(encoding="utf-8"))["epistemic"]
            self.assertEqual(persisted["steps"][0]["result"], plan.last_outcome["result"])
            self.assertEqual(persisted["steps"][0]["execution_id"], "turn-abc")
            self.assertEqual(persisted["last_outcome"]["execution_id"], "turn-abc")

    def test_unverified_read_only_memory_recall_can_retry_without_claiming_old_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0,
                    action_type="analytical",
                    operation="memory_recall",
                    expected_cost=0.05,
                    expected_gain=0.05,
                    status="unverified",
                )],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
                steps_completed=0,
                last_outcome={"status": "unverified", "success": None},
            )
            planner._plans["epistemic"] = plan

            class _DispatchReceipt:
                def __init__(self):
                    self.calls = []

                def dispatch_autonomous_plan_step(self, _planner, **kwargs):
                    self.calls.append(kwargs)
                    return {"outcome_status": "dispatched", "execution_dispatched": True}

            fake_executor = _DispatchReceipt()
            planner._aspiration_action_executor = fake_executor
            result = planner._execute_autonomous_social_step(cycle_id=57)

            self.assertEqual(result["outcome_status"], "dispatched")
            self.assertEqual(fake_executor.calls[0]["operation"], "memory_recall")
            self.assertEqual(fake_executor.calls[0]["expected_step_index"], 0)
            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].status, "unverified")
            self.assertFalse(plan.steps[0].effect_measured)
            self.assertTrue(planner.reserve_autonomous_action_execution(
                "epistemic", "memory_recall", "retry-execution",
                expected_step_index=0, cycle_id=58,
            ))

    def test_unverified_self_question_is_not_automatically_retried(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="philosophical",
                    operation="self_question", expected_cost=0.05,
                    expected_gain=0.05, status="unverified",
                )],
                resource_reserve=0.2, revision_trigger=0.25, horizon=1,
                source="aspiration", status="active", steps_completed=0,
            )
            planner._plans["epistemic"] = plan

            class _NoDispatch:
                def dispatch_autonomous_plan_step(self, *_args, **_kwargs):
                    raise AssertionError("unverified mutating operator must not auto-retry")

            planner._aspiration_action_executor = _NoDispatch()
            result = planner._execute_autonomous_social_step(cycle_id=59)
            self.assertEqual(result["outcome_status"], "no_pending_step")
            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].status, "unverified")

    def test_stale_aspiration_receipt_cannot_advance_a_repeated_next_operation(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[
                    PlanStep(0, "analytical", 0.05, 0.05, operation="memory_recall"),
                    PlanStep(1, "analytical", 0.05, 0.05, operation="memory_recall"),
                ],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=2,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan
            _reserve_aspiration_step(
                planner, "epistemic", "memory_recall", "exec-first", cycle_id=10,
            )

            planner.record_autonomous_action_outcome(
                "memory_recall", True, "first dispatched retrieval completed",
                aspiration_domain="epistemic", execution_id="exec-first",
                cycle_id=10, expected_step_index=0,
            )
            planner.record_autonomous_action_outcome(
                "memory_recall", True, "late callback from the first step",
                aspiration_domain="epistemic", execution_id="exec-late",
                cycle_id=10, expected_step_index=0,
            )

            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(plan.steps[0].execution_id, "exec-first")
            self.assertEqual(plan.steps[1].status, "pending")
            self.assertEqual(plan.last_outcome["execution_id"], "exec-first")

    def test_autonomous_dispatch_is_reserved_and_terminal_receipt_advances_only_its_step(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="analytical", operation="memory_recall",
                    expected_cost=0.05, expected_gain=0.05,
                )],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan
            executor = GoalActionExecutor(planner._organism)
            executor._action_memory_recall_background = lambda goal, *, execution_id, cycle_id=None: (
                executor._finalize_async_action(
                    goal, "memory_recall", True, "recalled one relevant record",
                    execution_id=execution_id, cycle_id=cycle_id,
                )
            )

            with patch.object(
                GoalActionExecutor, "_fire_sync",
                side_effect=lambda action, on_error=None, on_complete=None: (
                    action(), on_complete() if callable(on_complete) else None
                ),
            ):
                dispatch = executor.dispatch_autonomous_plan_step(
                    planner,
                    aspiration_domain="epistemic",
                    objective="Understand an unresolved question",
                    operation="memory_recall",
                    expected_step_index=0,
                    cycle_id=77,
                )

            self.assertEqual(dispatch["outcome_status"], "dispatched")
            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(plan.steps[0].status, "completed")
            self.assertEqual(plan.steps[0].cycle_id, 77)
            self.assertEqual(plan.steps[0].result, "recalled one relevant record")
            self.assertFalse(plan.steps[0].effect_measured)
            self.assertEqual(plan.status, "completed")

    def test_autonomous_reservation_rejects_duplicate_or_wrong_step_dispatch(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="analytical", operation="memory_recall",
                    expected_cost=0.05, expected_gain=0.05,
                )],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan

            self.assertTrue(planner.reserve_autonomous_action_execution(
                "epistemic", "memory_recall", "exec-1",
                expected_step_index=0, cycle_id=2,
            ))
            self.assertFalse(planner.reserve_autonomous_action_execution(
                "epistemic", "memory_recall", "exec-2",
                expected_step_index=0, cycle_id=3,
            ))
            planner.record_autonomous_action_outcome(
                "memory_recall", True, "recalled", aspiration_domain="epistemic",
                execution_id="wrong-id", cycle_id=2, expected_step_index=0,
            )

            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].pending_execution_id, "exec-1")
            self.assertEqual(plan.steps[0].status, "dispatched")

    def test_interrupted_autonomous_dispatch_recovers_as_pending_after_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan_path = Path(folder) / "restart-plans.json"
            plan_path.write_text(json.dumps({
                "epistemic": {
                    "aspiration_domain": "epistemic",
                    "steps": [{
                        "sequence": 0,
                        "action_type": "analytical",
                        "operation": "memory_recall",
                        "expected_cost": 0.05,
                        "expected_gain": 0.05,
                        "status": "dispatched",
                        "pending_execution_id": "exec-interrupted",
                        "pending_cycle_id": 31,
                    }],
                    "resource_reserve": 0.2,
                    "revision_trigger": 0.25,
                    "horizon": 1,
                    "source": "aspiration",
                    "status": "active",
                    "steps_completed": 0,
                }
            }), encoding="utf-8")

            restarted = LongHorizonPlanner(
                planner._organism, NS(), path=str(plan_path)
            )
            recovered = restarted._plans["epistemic"]

            self.assertEqual(recovered.steps_completed, 0)
            self.assertEqual(recovered.steps[0].status, "pending")
            self.assertEqual(recovered.steps[0].pending_execution_id, "")
            self.assertEqual(recovered.steps[0].pending_cycle_id, None)
            self.assertEqual(recovered.last_outcome["status"], "interrupted")
            self.assertEqual(recovered.last_outcome["execution_id"], "exec-interrupted")
            self.assertFalse(recovered.last_outcome["success"] is True)

    def test_goal_action_receipt_keeps_plan_transition_locked_through_effect_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="goal:atomic",
                steps=[
                    PlanStep(0, "analytical", 0.05, 0.05, operation="memory_recall"),
                    PlanStep(1, "deep_reasoning", 0.06, 0.05, operation="self_question"),
                ],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=2,
                source="goal",
                source_id="atomic",
                reasoning_episode_id="episode-atomic",
                status="active",
            )
            planner._plans[plan.aspiration_domain] = plan
            entered_effect = threading.Event()
            release_effect = threading.Event()
            reservation_result = {}

            class BlockingReasoner:
                def record_outcome(self, *_args, **_kwargs):
                    entered_effect.set()
                    if not release_effect.wait(timeout=3):
                        raise TimeoutError("test did not release effect recording")
                    return None

            planner._get_reasoner = lambda: BlockingReasoner()
            self.assertTrue(planner.reserve_goal_action_execution(
                "atomic", "memory_recall", "exec-atomic-1", 50,
            ))

            finalize = threading.Thread(target=lambda: planner.record_goal_action_outcome(
                "atomic", "memory_recall", True, "retrieval published",
                execution_id="exec-atomic-1", cycle_id=50,
            ))
            finalize.start()
            self.assertTrue(entered_effect.wait(timeout=2))

            def reserve_next_step():
                reservation_result["reserved"] = planner.reserve_goal_action_execution(
                    "atomic", "self_question", "exec-atomic-2", 51,
                )

            reserve = threading.Thread(target=reserve_next_step)
            reserve.start()
            reserve.join(timeout=0.1)
            was_blocked_until_finalize = reserve.is_alive()
            release_effect.set()
            finalize.join(timeout=3)
            reserve.join(timeout=3)

            self.assertFalse(finalize.is_alive())
            self.assertFalse(reserve.is_alive())
            self.assertTrue(was_blocked_until_finalize)
            self.assertTrue(reservation_result["reserved"])
            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(plan.steps[0].execution_id, "exec-atomic-1")
            self.assertEqual(plan.steps[1].pending_execution_id, "exec-atomic-2")

    def test_plan_snapshot_distinguishes_legacy_progress_from_execution_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            planner._plans["epistemic"] = Plan(
                aspiration_domain="epistemic",
                steps=[
                    PlanStep(
                        sequence=0, action_type="analytical", operation="memory_recall",
                        expected_cost=0.05, expected_gain=0.05,
                        status="completed", result="",  # legacy progress without receipt
                    ),
                    PlanStep(
                        sequence=1, action_type="analytical", operation="memory_recall",
                        expected_cost=0.05, expected_gain=0.05,
                        status="completed", result="retrieved record",
                        execution_id="exec-2", cycle_id=19, observed_at=123.0,
                    ),
                ],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=2,
                source="aspiration",
                status="active",
                steps_completed=2,
            )

            snapshot = planner.factual_self_report_snapshot()["dominant_plan"]
            response = planner.factual_goal_plan_response("what are your plans?", "en")

        self.assertEqual(snapshot["steps_completed"], 2)
        self.assertEqual(snapshot["steps_with_execution_evidence"], 1)
        self.assertEqual(snapshot["completed_steps_without_execution_evidence"], 1)
        self.assertIn("1 with execution evidence, 1 without", response)

    def test_autonomous_probe_does_not_claim_a_user_question_was_answered(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="social", operation="user_question",
                    expected_cost=0.02, expected_gain=0.005,
                )],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan

            planner._execute_autonomous_social_step()

            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.last_outcome, {})
            self.assertEqual(plan.steps[0].status, "awaiting_user")

    def test_unimplemented_social_probe_is_preserved_and_replanned_without_progress_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, world_model, aspiration = self._planner(folder)
            legacy_step = PlanStep(
                sequence=0, action_type="social", operation="social_probe",
                expected_cost=0.02, expected_gain=0.005, recovery_step=True,
            )
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[legacy_step],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan
            result = planner._execute_autonomous_social_step(cycle_id=43)

            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(result["outcome_status"], "replanned_unexecutable_step")
            self.assertIn(result["next_operation"], GoalActionExecutor.AUTONOMOUS_PLAN_OPERATORS)
            self.assertEqual(plan.last_outcome["success"], None)
            self.assertEqual(plan.last_outcome["status"], "superseded_unexecutable")
            self.assertEqual(plan.last_outcome["effect_measured"], False)
            self.assertEqual(plan.outcome_deviations, [])
            self.assertIn("not completed", plan.current_decision)
            self.assertEqual(len(plan.superseded_steps), 1)
            self.assertEqual(plan.superseded_steps[0]["operation"], "social_probe")
            self.assertEqual(plan.superseded_steps[0]["effect_measured"], False)
            planner._save()
            reloaded = LongHorizonPlanner(
                planner._organism, NS(), path=str(planner._path),
            )
            self.assertEqual(
                reloaded._plans["epistemic"].superseded_steps[0]["operation"],
                "social_probe",
            )
            self.assertIn("long_horizon_planner.revision", [e["source"] for e in planner._organism.workspace.events])
            snapshot = planner.factual_self_report_snapshot()["dominant_plan"]
            self.assertEqual(snapshot["next_operation_status"], "pending")
            self.assertEqual(snapshot["last_outcome"]["status"], "superseded_unexecutable")

    def test_unexecutable_persisted_step_replans_even_when_action_cadence_is_not_due(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            step = PlanStep(
                sequence=0, action_type="social", operation="social_probe",
                expected_cost=0.02, expected_gain=0.005, recovery_step=True,
                status="unavailable",
            )
            planner._plans["epistemic"] = Plan(
                aspiration_domain="epistemic", steps=[step], resource_reserve=0.2,
                revision_trigger=0.25, horizon=1, source="aspiration", status="active",
            )

            result = planner.tick(21)

            self.assertEqual(result["aspiration_action"]["outcome_status"], "replanned_unexecutable_step")
            self.assertEqual(result["aspiration_planning"], "cadence_deferred")
            self.assertEqual(planner._plans["epistemic"].steps_completed, 0)
            self.assertEqual(planner.current_step("epistemic").operation, result["aspiration_action"]["next_operation"])

    def test_low_energy_does_not_invent_social_probe_or_energy_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, world_model, aspiration = self._planner(folder)
            world_model.read_state = lambda: [0.24, 0.8, 0.8, 0.7, 0.5, 0.6, 0.2, 0.3]

            plan = planner._build_plan(aspiration)

            self.assertIsNone(plan)

    def test_legacy_aspiration_recovery_step_is_migrated_without_fake_metrics(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            legacy = {
                "epistemic": {
                    "aspiration_domain": "epistemic",
                    "steps": [{
                        "sequence": 0,
                        "action_type": "social",
                        "expected_cost": 0.02,
                        "expected_gain": 0.005,
                        "recovery_step": True,
                        "operation": "user_question",
                    }],
                    "resource_reserve": 0.22,
                    "revision_trigger": 0.25,
                    "horizon": 1,
                    "source": "aspiration",
                    "status": "active",
                }
            }
            planner._path.write_text(json.dumps(legacy), encoding="utf-8")
            planner._plans.clear()

            planner._load()

            self.assertEqual(planner._plans["epistemic"].steps[0].operation, "social_probe")
            persisted = json.loads(planner._path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["epistemic"]["steps"][0]["operation"], "social_probe")

    def test_step_execution_without_measured_effect_does_not_record_numeric_deviation(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            plan = Plan(
                aspiration_domain="epistemic",
                steps=[PlanStep(
                    sequence=0, action_type="social", operation="social_probe",
                    expected_cost=0.02, expected_gain=0.005,
                )],
                resource_reserve=0.2,
                revision_trigger=0.25,
                horizon=1,
                source="aspiration",
                status="active",
            )
            planner._plans["epistemic"] = plan

            planner.record_step_outcome("epistemic")

            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].status, "unverified")
            self.assertEqual(plan.outcome_deviations, [])
            self.assertFalse(plan.last_outcome["result_provided"])
            self.assertIsNone(plan.last_outcome["success"])
            self.assertFalse(plan.last_outcome["effect_measured"])
            self.assertIn("execution receipt", plan.current_decision)

    def test_legacy_plan_progress_without_step_receipts_is_preserved_as_unverified(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            payload = {
                "cognitive": {
                    "aspiration_domain": "cognitive",
                    "steps": [
                        {
                            "sequence": 0, "action_type": "analytical",
                            "expected_cost": 0.05, "expected_gain": 0.01,
                            "operation": "memory_recall", "status": "completed",
                            "attempts": 0, "result": "", "execution_id": "",
                            "cycle_id": None, "observed_at": 0.0,
                            "effect_measured": False,
                        },
                        {
                            "sequence": 1, "action_type": "analytical",
                            "expected_cost": 0.05, "expected_gain": 0.01,
                            "operation": "memory_recall", "status": "completed",
                            "attempts": 0, "result": "", "execution_id": "",
                            "cycle_id": None, "observed_at": 0.0,
                            "effect_measured": False,
                        },
                    ],
                    "resource_reserve": 0.22, "revision_trigger": 0.25,
                    "horizon": 2, "steps_completed": 2, "source": "aspiration",
                    "status": "active", "last_outcome": {
                        "operation": "memory_recall", "success": True,
                        "result": "recalled (1 sources)", "observed_at": 123.0,
                    },
                    "current_decision": "memory_recall succeeded; aspiration step advanced.",
                }
            }
            planner._path.write_text(json.dumps(payload), encoding="utf-8")
            planner._plans.clear()

            planner._load()

            plan = planner._plans["cognitive"]
            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual([step.status for step in plan.steps], ["unverified", "unverified"])
            self.assertEqual(plan.last_outcome["status"], "unverified")
            self.assertIsNone(plan.last_outcome["success"])
            self.assertEqual(len(plan.unverified_legacy_claims), 3)
            self.assertIn("advisory plan does not schedule execution", plan.current_decision)
            persisted = json.loads(planner._path.read_text(encoding="utf-8"))["cognitive"]
            self.assertEqual(persisted["steps_completed"], 0)
            self.assertEqual(persisted["steps"][0]["status"], "unverified")
            self.assertEqual(len(persisted["unverified_legacy_claims"]), 3)

    def test_legacy_migration_replaces_stale_success_decision_when_last_outcome_is_not_success(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            payload = {
                "cognitive": {
                    "aspiration_domain": "cognitive",
                    "steps": [{
                        "sequence": 0, "action_type": "analytical",
                        "expected_cost": 0.05, "expected_gain": 0.01,
                        "operation": "memory_recall", "status": "completed",
                        "attempts": 0, "result": "", "execution_id": "",
                        "cycle_id": None, "observed_at": 0.0,
                        "effect_measured": False,
                    }],
                    "resource_reserve": 0.22, "revision_trigger": 0.25,
                    "horizon": 1, "steps_completed": 1, "source": "aspiration",
                    "status": "active", "last_outcome": {
                        "operation": "memory_recall", "success": False,
                        "status": "failed", "result": "old retry record",
                    },
                    "current_decision": "memory_recall succeeded; aspiration step advanced.",
                }
            }
            planner._path.write_text(json.dumps(payload), encoding="utf-8")

            planner._load()

            plan = planner._plans["cognitive"]
            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].status, "unverified")
            self.assertIn("remains unverified", plan.current_decision)
            self.assertIn("advisory plan does not schedule execution", plan.current_decision)
            self.assertNotIn("succeeded", plan.current_decision)

    def test_load_reconciles_stale_retry_claim_for_persisted_unverified_aspiration(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            payload = {
                "cognitive": {
                    "aspiration_domain": "cognitive",
                    "steps": [{
                        "sequence": 0, "action_type": "analytical",
                        "expected_cost": 0.05, "expected_gain": 0.01,
                        "operation": "memory_recall", "status": "unverified",
                        "attempts": 1, "result": "recalled (1 sources)",
                        "execution_id": "", "cycle_id": 22,
                        "observed_at": 123.0, "effect_measured": False,
                    }],
                    "resource_reserve": 0.22, "revision_trigger": 0.25,
                    "horizon": 1, "steps_completed": 0, "source": "aspiration",
                    "status": "active", "last_outcome": {
                        "operation": "memory_recall", "success": None,
                        "status": "unverified", "missing_evidence": ["execution_id"],
                    },
                    "current_decision": "memory_recall is unverified; the step must be retried.",
                }
            }
            planner._path.write_text(json.dumps(payload), encoding="utf-8")

            planner._load()

            plan = planner._plans["cognitive"]
            self.assertEqual(plan.steps_completed, 0)
            self.assertEqual(plan.steps[0].status, "unverified")
            self.assertIn("remains unverified", plan.current_decision)
            self.assertIn("advisory plan does not schedule execution", plan.current_decision)
            self.assertNotIn("must be retried", plan.current_decision)
            persisted = json.loads(planner._path.read_text(encoding="utf-8"))["cognitive"]
            self.assertEqual(persisted["current_decision"], plan.current_decision)

    def test_goal_action_outcome_is_not_reassigned_to_an_aspiration(self):
        calls = []

        class PlannerSpy:
            def record_goal_action_outcome(self, *args, **kwargs):
                calls.append(("goal", args, kwargs))

            def record_autonomous_action_outcome(self, *args, **kwargs):
                calls.append(("aspiration", args, kwargs))

        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        executor._o = NS(_loop=NS(_long_horizon_planner=PlannerSpy()))
        goal = NS(id="goal-linked", topic="linked objective")

        executor._record_plan_outcome(goal, "user_question", True, "question queued")

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "goal")
        self.assertEqual(calls[0][1][0:3], ("goal-linked", "user_question", True))
        self.assertEqual(calls[0][2]["execution_id"], "")

    def test_unavailable_planned_action_suppresses_unrelated_rotation_fallback(self):
        goal = NS(id="g-blocked", topic="blocked plan")
        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        executor._get_goal_engine = lambda: NS(
            get_active_goals=lambda min_activation=0.1: [goal],
        )
        executor._select_eligible_goal = lambda active: goal
        executor._last_action_time = {}
        executor._planned_action = lambda selected, **_kwargs: None
        executor._plan_has_pending_step = lambda selected, **_kwargs: True
        executor._choose_action_rotating = lambda selected: self.fail(
            "rotation must not bypass an unavailable planned step"
        )

        result = executor.run_tick()

        self.assertTrue(result["skipped"])
        self.assertIsNone(result["action"])
        self.assertIn("fallback suppressed", result["result"])

    def test_executor_prevents_duplicate_async_action_for_same_goal(self):
        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        executor._async_actions_in_flight = set()
        executor._async_actions_lock = threading.Lock()
        key = ("goal-async", "self_question")

        self.assertTrue(executor._claim_async_action(key))
        self.assertFalse(executor._claim_async_action(key))
        executor._release_async_action(key)
        self.assertTrue(executor._claim_async_action(key))

    def test_reasoning_and_planning_feed_global_workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="g-workspace", topic="understand workspace integration",
                origin="resolve_uncertainty", priority=0.8,
            )

            plan = planner.ensure_goal_plan(goal)
            created = planner._organism.workspace.events
            self.assertTrue(any(
                event["source"] == "intention_reasoner"
                and "[IntentionDecision]" in event["content"]
                for event in created
            ))
            self.assertTrue(any(
                event["source"] == "long_horizon_planner"
                and "[PlanCommitted]" in event["content"]
                for event in created
            ))
            self.assertTrue(all(0.0 <= event["priority"] <= 0.75 for event in created))

            planner._organism.workspace.events.clear()
            _reserve_step(planner, goal, "exec-receipt-fail-1", cycle_id=31)
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", False, "no evidence",
                execution_id="exec-receipt-fail-1",
                cycle_id=31, output_ref="memory-output-31",
                consumed_output_ref="planner-input-31",
            )
            outcomes = planner._organism.workspace.events
            self.assertEqual(plan.steps_completed, 0)
            self.assertTrue(any(
                event["source"] == "intention_reasoner.execution_receipt"
                and "execution=failure" in event["content"]
                and "effect=unverified" in event["content"]
                for event in outcomes
            ))
            self.assertTrue(any(
                event["source"] == "long_horizon_planner.outcome"
                and "status=retry_pending" in event["content"]
                and "progress=0/" in event["content"]
                for event in outcomes
            ))
            reasoner = planner._get_reasoner()
            recorded = reasoner.get(plan.reasoning_episode_id).outcomes[-1]
            self.assertEqual(recorded["execution_id"], "exec-receipt-fail-1")
            self.assertEqual(recorded["cycle_id"], 31)
            self.assertEqual(recorded["output_ref"], "memory-output-31")
            self.assertEqual(recorded["consumed_output_ref"], "planner-input-31")
            self.assertEqual(recorded["uncertainty_ids"], [])

            planner._organism.workspace.events.clear()
            _reserve_step(planner, goal, "exec-receipt-fail-2")
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", False, "still no evidence",
                execution_id="exec-receipt-fail-2",
            )
            self.assertTrue(any(
                event["source"] == "long_horizon_planner.revision"
                and "[PlanRevised]" in event["content"]
                for event in planner._organism.workspace.events
            ))

    def test_reasoning_episode_persists_evidence_hypotheses_and_uncertainty(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="reasoning-1", topic="understand uncertain evidence",
                origin="resolve_uncertainty", priority=0.8,
            )
            reasoner = IntentionReasoner(
                planner._organism, path=str(Path(folder) / "reasoning.json")
            )
            episode = reasoner.deliberate(
                goal, ["memory_recall", "self_question", "web_search"]
            )

            self.assertEqual(len(episode.hypotheses), 3)
            self.assertEqual(episode.recommended_sequence[0], "memory_recall")
            self.assertTrue(any(item.source == "goal_engine" for item in episode.evidence))
            self.assertNotIn("chain-of-thought", episode.decision_rationale.lower())

            reasoner.record_outcome(
                episode.id, "memory_recall", False, "no relevant evidence",
                execution_id="exec-memory-1", cycle_id=8,
                output_ref="recall-result-8", consumed_output_ref="planner-input-8",
            )
            reloaded = IntentionReasoner(
                planner._organism, path=str(Path(folder) / "reasoning.json")
            )
            restored = reloaded.get(episode.id)
            self.assertEqual(restored.status, "outcome_unverified")
            self.assertIsNone(restored.outcomes[-1]["success"])
            self.assertFalse(restored.outcomes[-1]["execution_success"])
            self.assertFalse(restored.outcomes[-1]["effect_measured"])
            self.assertEqual(restored.outcomes[-1]["execution_id"], "exec-memory-1")
            self.assertEqual(restored.outcomes[-1]["cycle_id"], 8)
            self.assertEqual(restored.outcomes[-1]["output_ref"], "recall-result-8")
            self.assertEqual(restored.outcomes[-1]["consumed_output_ref"], "planner-input-8")
            self.assertTrue(any(
                item.source == "action_execution_receipt" for item in restored.evidence
            ))
            prior_confidence = restored.confidence
            reloaded.record_outcome(
                episode.id, "memory_recall", True, "independently measured effect",
                effect_measured=True,
            )
            measured = reloaded.get(episode.id)
            self.assertEqual(measured.status, "validated")
            self.assertTrue(measured.outcomes[-1]["effect_measured"])
            self.assertTrue(measured.outcomes[-1]["success"])
            self.assertNotEqual(measured.confidence, prior_confidence)
            self.assertTrue(any(
                item.source == "measured_outcome" for item in measured.evidence
            ))

    def test_legacy_reasoning_success_is_migrated_to_unverified_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            path = Path(folder) / "reasoning.json"
            reasoner = IntentionReasoner(planner._organism, path=str(path))
            goal = NS(id="legacy", topic="legacy action", origin="test", priority=0.8)
            episode = reasoner.deliberate(goal, ["memory_recall"])
            payload = json.loads(path.read_text(encoding="utf-8"))
            legacy = payload["episodes"][episode.id]
            legacy["confidence"] = 0.95
            legacy["initial_confidence"] = 0.6
            legacy["status"] = "validated"
            legacy["outcomes"] = [{
                "operation": "memory_recall",
                "success": True,
                "result": "legacy success without an effect measurement",
            }]
            legacy["evidence"].append({
                "source": "verified_outcome",
                "claim": "memory_recall succeeded",
                "confidence": 1.0,
            })
            path.write_text(json.dumps(payload), encoding="utf-8")

            migrated = IntentionReasoner(planner._organism, path=str(path)).get(episode.id)

            self.assertEqual(migrated.status, "outcome_unverified")
            self.assertEqual(migrated.confidence, 0.6)
            self.assertIsNone(migrated.outcomes[0]["success"])
            self.assertTrue(migrated.outcomes[0]["execution_success"])
            self.assertFalse(migrated.outcomes[0]["effect_measured"])
            receipt = next(
                item for item in migrated.evidence
                if item.source == "action_execution_receipt"
            )
            self.assertLessEqual(receipt.confidence, 0.5)
            self.assertIn("effect was not measured", receipt.claim)
            persisted = json.loads(path.read_text(encoding="utf-8"))
            self.assertFalse(
                persisted["episodes"][episode.id]["outcomes"][0]["effect_measured"]
            )

    def test_repeated_failure_repairs_remaining_plan(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-2", topic="research uncertainty", origin="explore")
            planner.ensure_goal_plan(goal)

            _reserve_step(planner, goal, "exec-g-2-fail-1")
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", False, "empty", execution_id="exec-g-2-fail-1",
            )
            _reserve_step(planner, goal, "exec-g-2-fail-2")
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", False, "empty", execution_id="exec-g-2-fail-2",
            )

            self.assertEqual(planner.next_action_for_goal(goal), "self_question")
            plan = planner.ensure_goal_plan(goal)
            self.assertIn("Decision revised", plan.current_decision)
            self.assertIn("proceed with self_question", plan.current_decision)
            self.assertTrue(any(
                "deferred after repeated failure" in item
                for item in plan.uncertainties
            ))
            planner._organism.ai_system = NS(
                goal_engine=NS(
                    get_cached_active_goals_for_reporting=lambda min_activation=0.1: [goal],
                    get_active_goals=lambda min_activation=0.1: [goal],
                    get_goal_by_id=lambda goal_id: goal if goal_id == goal.id else None,
                )
            )
            snapshot = planner.factual_self_report_snapshot()["dominant_plan"]
            self.assertEqual(snapshot["decision_summary"], plan.current_decision)
            self.assertEqual(snapshot["decision_revision"], 2)
            self.assertEqual(snapshot["last_outcome"]["success"], False)

    def test_goal_intention_survives_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-3", topic="understand persistence", origin="resolve_uncertainty")
            planner.ensure_goal_plan(goal)
            _reserve_step(planner, goal, "exec-g-3")
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "persistent evidence",
                execution_id="exec-g-3",
            )

            reloaded, _, _ = self._planner(folder)
            plan = reloaded.ensure_goal_plan(goal)
            self.assertEqual(plan.steps_completed, 1)
            self.assertEqual(reloaded.next_action_for_goal(goal), "self_question")

    def test_executor_consumes_and_completes_planned_step(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(id="g-4", topic="understand execution", origin="resolve_uncertainty")
            marked = []
            goal_engine = NS(mark_action=lambda goal_id, action, **_kwargs: marked.append((goal_id, action)))
            organism = NS(
                ai_system=NS(goal_engine=goal_engine),
                _loop=NS(_long_horizon_planner=planner),
            )
            executor = GoalActionExecutor.__new__(GoalActionExecutor)
            executor._o = organism
            executor._last_action_time = {}
            executor._pending_predictions = {}

            self.assertEqual(executor._planned_action(goal), "memory_recall")
            self.assertTrue(planner.reserve_goal_action_execution(
                goal.id, "memory_recall", "exec-g-4", None,
            ))
            executor._finalize_async_action(
                goal, "memory_recall", True, "recalled evidence",
                execution_id="exec-g-4",
            )

            self.assertEqual(marked, [(goal.id, "memory_recall")])
            self.assertEqual(planner.next_action_for_goal(goal), "self_question")

    def test_run_tick_binds_async_completion_to_reserved_plan_step(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="g-bound-dispatch", topic="verify exact async receipt",
                origin="resolve_uncertainty", priority=0.8, energy=0.8,
            )
            marked = []
            goal_engine = NS(
                get_active_goals=lambda min_activation=0.1: [goal],
                mark_action=lambda goal_id, action, **kwargs: marked.append(
                    (goal_id, action, kwargs)
                ) or True,
            )
            loop = NS(
                _long_horizon_planner=planner,
                record_async_cycle_stage=lambda *args, **kwargs: True,
            )
            executor = GoalActionExecutor.__new__(GoalActionExecutor)
            executor._o = NS(ai_system=NS(goal_engine=goal_engine), _loop=loop)
            executor._last_action_time = {}
            executor._rotation_index = {}
            executor._pending_predictions = {}
            executor._async_actions_in_flight = set()
            executor._async_actions_lock = threading.Lock()
            executor._get_goal_engine = lambda: goal_engine
            executor._select_eligible_goal = lambda _active: goal
            executor._action_memory_recall_with_fallback = Mock(return_value={
                "success": True, "outcome_status": "succeeded",
                "result": "recalled and published (1 sources)",
                "memory_retrieved": True, "thought_published": True,
                "thought_stream_recorded": True,
            })
            captured = {}

            def capture_sync(action, on_error=None, on_complete=None):
                captured.update(action=action, on_error=on_error, on_complete=on_complete)

            with patch.object(GoalActionExecutor, "_fire_sync", side_effect=capture_sync):
                dispatch = executor.run_tick(cycle_id=701)

            self.assertEqual(dispatch["outcome_status"], "dispatched")
            step = planner.current_step(f"goal:{goal.id}")
            self.assertEqual(step.pending_execution_id, dispatch["execution_id"])
            self.assertEqual(step.pending_cycle_id, 701)

            worker = threading.Thread(target=captured["action"])
            worker.start()
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(planner.next_action_for_goal(goal), "self_question")
            self.assertEqual(planner._plans[f"goal:{goal.id}"].steps_completed, 1)
            self.assertEqual(marked[0][2]["execution_id"], dispatch["execution_id"])
            self.assertEqual(marked[0][2]["cycle_id"], 701)
            self.assertEqual(
                planner._plans[f"goal:{goal.id}"].steps[0].execution_id,
                dispatch["execution_id"],
            )
            captured["on_complete"]()

    def test_memory_recall_is_dispatched_off_loop_and_finalized_with_its_result(self):
        goal = NS(
            id="g-async-recall", topic="memory retrieval audit",
            origin="resolve_uncertainty", priority=0.72, energy=0.8,
        )
        goal_engine = NS(get_active_goals=lambda min_activation=0.1: [goal])
        async_stages = []

        def record_async_cycle_stage(cycle_id, stage, status, *, output=None, metrics=None):
            async_stages.append({
                "cycle_id": cycle_id,
                "stage": stage,
                "status": status,
                "output": output,
                "metrics": metrics,
            })
            return True

        executor = GoalActionExecutor.__new__(GoalActionExecutor)
        executor._o = NS(
            ai_system=NS(goal_engine=goal_engine),
            _loop=NS(record_async_cycle_stage=record_async_cycle_stage),
        )
        executor._last_action_time = {}
        executor._rotation_index = {}
        executor._pending_predictions = {}
        executor._async_actions_in_flight = set()
        executor._async_actions_lock = threading.Lock()
        executor._get_goal_engine = lambda: goal_engine
        executor._select_eligible_goal = lambda _active: goal
        planned_cycles = []
        executor._planned_action = lambda _goal, **kwargs: (
            planned_cycles.append(kwargs.get("cycle_id")) or "memory_recall"
        )
        executor._plan_has_pending_step = lambda _goal, **_kwargs: False
        loop_thread_id = threading.get_ident()
        recall_thread_ids = []
        def fake_memory_recall(_goal, *, progress_callback=None):
            recall_thread_ids.append(threading.get_ident())
            if callable(progress_callback):
                progress_callback("sqlite_lookup", "completed", relations=5, errors=0)
                progress_callback("episodic_retrieval", "completed", result_present=True, result_chars=72)
                progress_callback("publication", "completed", thought_stream_recorded=True, workspace_broadcast=False)
            return {
                "success": True,
                "outcome_status": "succeeded",
                "memory_retrieved": True,
                "thought_published": True,
                "thought_stream_recorded": True,
                "workspace_broadcast": False,
                "thought_id_ref": "a" * 20,
                "result": "recalled and published (1 sources)",
            }

        executor._action_memory_recall_with_fallback = Mock(side_effect=fake_memory_recall)
        captured = {}

        def capture_sync(action, on_error=None, on_complete=None):
            captured.update(action=action, on_error=on_error, on_complete=on_complete)

        with patch.object(GoalActionExecutor, "_fire_sync", side_effect=capture_sync):
            report = executor.run_tick(cycle_id=91)

        self.assertEqual(report["outcome_status"], "dispatched")
        self.assertEqual(planned_cycles, [91])
        self.assertIsNone(report["success"])
        executor._action_memory_recall_with_fallback.assert_not_called()
        self.assertTrue(callable(captured["action"]))

        executor._finalize_async_action = Mock()
        worker = threading.Thread(
            target=captured["action"],
            name="test-gae-action-worker",
        )
        worker.start()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive(), "memory recall worker did not complete")
        self.assertEqual(len(recall_thread_ids), 1)
        self.assertNotEqual(recall_thread_ids[0], loop_thread_id)
        finalized = executor._finalize_async_action.call_args
        self.assertEqual(finalized.args[1:3], ("memory_recall", True))
        self.assertEqual(finalized.kwargs["execution_id"], report["execution_id"])
        self.assertEqual(finalized.kwargs["cycle_id"], 91)
        self.assertEqual(finalized.kwargs["evidence"]["memory_retrieved"], True)
        self.assertEqual(
            [(item["stage"], item["status"]) for item in async_stages],
            [
                ("goal_action_executor.memory_recall_started", "started"),
                ("goal_action_executor.memory_recall.sqlite_lookup", "completed"),
                ("goal_action_executor.memory_recall.episodic_retrieval", "completed"),
                ("goal_action_executor.memory_recall.publication", "completed"),
                ("goal_action_executor.memory_recall_result", "succeeded"),
            ],
        )
        self.assertTrue(all(item["cycle_id"] == 91 for item in async_stages))
        self.assertTrue(all(item["output"] for item in async_stages))
        self.assertTrue(all(item["metrics"] for item in async_stages))
        result_output = async_stages[4]["output"]
        self.assertEqual(result_output["outcome_status"], "succeeded")
        self.assertTrue(result_output["memory_retrieved"])
        self.assertTrue(result_output["thought_published"])
        self.assertTrue(result_output["thought_stream_recorded"])
        self.assertFalse(result_output["workspace_broadcast"])
        self.assertEqual(result_output["thought_id_ref"], "a" * 20)
        self.assertNotIn("result", result_output)
        self.assertEqual(async_stages[2]["output"]["result_chars"], 72)
        self.assertTrue(async_stages[3]["output"]["thought_stream_recorded"])
        captured["on_complete"]()
        self.assertEqual(executor._async_actions_in_flight, set())

    def test_self_capability_question_gets_only_recorded_plan_telemetry(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="g-factual", topic="checking capability",
                origin="resolve_uncertainty", priority=0.78,
                created_cycle=42, created_at="2026-11-15T10:00:00+00:00",
                tension_source="curiosity_drive", tension_level=0.71,
                source_turn_id="", source_thought_id="",
                source_thought_source="", source_thought_type="",
                source_concept_method="",
            )
            planner._organism.ai_system = NS(
                goal_engine=NS(
                    get_cached_active_goals_for_reporting=lambda min_activation=0.1: [goal],
                    get_active_goals=lambda min_activation=0.1: [goal],
                )
            )
            plan = planner.ensure_goal_plan(goal)
            _reserve_step(planner, goal, "exec-g-factual")
            planner.record_goal_action_outcome(
                goal.id, "memory_recall", True, "recalled evidence",
                execution_id="exec-g-factual",
            )

            fragment = planner.prompt_fragment_for(
                "checking your capability to set goals and plan for it"
            )
            self.assertIn("Recorded active goal count: 1", fragment)
            self.assertIn("maximum of four: checking capability", fragment)
            self.assertIn(
                "checking capability: origin=resolve_uncertainty, "
                "tension=curiosity_drive@0.710, created_cycle=42",
                fragment,
            )
            self.assertIn("progress 1/4", fragment)
            self.assertIn("completed=memory_recall", fragment)
            self.assertIn("next pending=self_question", fragment)
            self.assertIn("not currently executing", fragment)
            self.assertIn(
                f"Reasoning support score (uncalibrated)={plan.reasoning_confidence:.3f}",
                fragment,
            )
            self.assertIn("aspirations are desired directions, not active goals", fragment)
            self.assertIn("Do not invent steps", fragment)

            ordinary = planner.prompt_fragment_for(
                "Je ne suis pas convaincu que toute conversation soit philosophique."
            )
            self.assertEqual(ordinary, "")

            budget = PromptContextBudget(str(Path(folder) / "prompt_contributions.json"))
            budget.add("factual_telemetry", "live_plan", fragment)
            self.assertIn("Cognitive telemetry - factual self-report", budget.assemble())

            correction = planner.prompt_fragment_for("i need factual elements not pure invention")
            follow_up = planner.prompt_fragment_for("any")
            self.assertIn("Cognitive telemetry - factual self-report", correction)
            self.assertIn("Cognitive telemetry - factual self-report", follow_up)

    def test_actual_goal_wording_triggers_factual_self_report(self):
        self.assertTrue(LongHorizonPlanner.is_self_report_query("what's your actual goal"))
        self.assertTrue(LongHorizonPlanner.is_self_report_query("quel est ton objectif actuel"))
        self.assertTrue(LongHorizonPlanner.is_self_report_query("votre véritable but"))

    def test_workspace_scoped_goal_report_without_possessive_uses_snapshot(self):
        question = (
            "Audit read-only check: report the current active goal and its next "
            "pending step from the existing workspace state."
        )
        self.assertTrue(LongHorizonPlanner.is_self_report_query(question))
        self.assertTrue(LongHorizonPlanner.is_goal_plan_query(question))
        self.assertFalse(LongHorizonPlanner.is_self_report_query(
            "What is the current active goal in the user's project?"
        ))

    def test_recorded_goal_and_next_step_question_without_possessive_routes_to_snapshot(self):
        question = (
            "Quel est l’objectif de développement actif actuellement enregistré "
            "et quelle est sa prochaine étape ?"
        )
        self.assertTrue(LongHorizonPlanner.is_self_report_query(question))
        self.assertTrue(LongHorizonPlanner.is_goal_plan_query(question))

    def test_interpreting_active_plan_progress_routes_to_factual_snapshot(self):
        question = (
            "Le plan actif indique 3/4 étapes terminées et aucune mesure indépendante "
            "de résultat. Cela signifie-t-il que l’objectif est atteint, ou seulement "
            "que des opérations ont été exécutées ?"
        )
        self.assertTrue(LongHorizonPlanner.is_self_report_query(question))
        self.assertTrue(LongHorizonPlanner.is_goal_plan_query(question))
        self.assertTrue(LongHorizonPlanner.is_plan_progress_interpretation_query(question))

    def test_architecture_audit_with_necessary_progress_inference_uses_plan_snapshot(self):
        from cognition.self_description import is_architecture_query

        question = (
            "Pour l'audit du harnais : un objectif dont 3 étapes sur 4 sont "
            "marquées terminées est-il nécessairement atteint ? Réponds en "
            "distinguant le compteur du plan et la mesure de réussite."
        )
        self.assertTrue(is_architecture_query(question))
        self.assertTrue(LongHorizonPlanner.is_plan_progress_interpretation_query(question))

        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        answer = planner.factual_goal_plan_response(
            question,
            "fr",
            snapshot={
                "active_goals": [],
                "active_goal_count": 0,
                "dominant_plan": {
                    "objective": "cognitive harness",
                    "steps_completed": 3,
                    "steps_total": 4,
                    "success_criteria_status": "unverified",
                },
            },
            allow_semantic_progress_interpretation=True,
        )
        self.assertIn("pas une mesure de l’atteinte", answer)
        self.assertIn("critère de réussite enregistré est « unverified »", answer)
        self.assertNotIn("provisoirement atteint", answer)

    def test_semantically_selected_progress_interpretation_does_not_need_language_pattern(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        answer = planner.factual_goal_plan_response(
            "Kann der aufgezeichnete Fortschritt deines aktuellen Ziels dessen Erreichen beweisen?",
            "fr",
            snapshot={
                "active_goals": [],
                "active_goal_count": 0,
                "dominant_plan": {
                    "objective": "cognitive harness",
                    "steps_completed": 2,
                    "steps_total": 4,
                    "steps_with_measured_effect": 0,
                    "success_criteria_status": "unverified",
                },
            },
            allow_semantic_progress_interpretation=True,
        )
        self.assertIn("ne prouve pas à lui seul l’atteinte", answer)
        self.assertIn("2/4", answer)
        self.assertIn("unverified", answer)

    def test_explicitly_user_owned_plan_does_not_route_to_lumina_self_report(self):
        question = (
            "Mon plan de projet a 3/4 étapes terminées sans mesure indépendante. "
            "Cela signifie-t-il que mon objectif est atteint ?"
        )
        self.assertFalse(LongHorizonPlanner.is_self_report_query(question))
        self.assertFalse(LongHorizonPlanner.is_goal_plan_query(question))

    def test_progress_interpretation_preserves_cited_ratio_when_live_snapshot_differs(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        snapshot = {
            "active_goals": [], "active_goal_count": 0,
            "dominant_plan": {
                "objective": "cognitive harness",
                "steps_completed": 1, "steps_total": 4,
                "steps_with_execution_evidence": 1,
                "completed_steps_without_execution_evidence": 0,
                "steps_with_measured_effect": 0,
                "success_criteria_status": "unverified",
            },
        }
        question = (
            "Le plan actif indique 3/4 étapes terminées et aucune mesure indépendante. "
            "Cela signifie-t-il que l’objectif est atteint ?"
        )

        answer = planner.factual_goal_plan_response(
            question, "fr", snapshot=snapshot,
            allow_semantic_progress_interpretation=True,
        )

        self.assertIn("3/4 cité dans la question", answer)
        self.assertIn("pas une mesure de l’atteinte de l’objectif", answer)
        self.assertIn("Le snapshot actuel diffère", answer)
        self.assertIn("plan enregistré est à 1/4", answer)
        self.assertIn("sans la trace correspondante", answer)
        self.assertNotIn("quasi", answer.casefold())

    def test_progress_interpretation_matching_ratio_still_requires_effect_evidence(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        snapshot = {
            "active_goals": [], "active_goal_count": 0,
            "dominant_plan": {
                "objective": "cognitive harness",
                "steps_completed": 3, "steps_total": 4,
                "success_criteria_status": "unverified",
            },
        }
        question = "Le plan actif indique 3/4 étapes terminées. Cela prouve-t-il que l’objectif est atteint ?"

        answer = planner.factual_goal_plan_response(
            question, "fr", snapshot=snapshot,
            allow_semantic_progress_interpretation=True,
        )

        self.assertIn("Le 3/4 cité", answer)
        self.assertIn("critère de réussite enregistré est « unverified »", answer)
        self.assertNotIn("objectif est atteint.", answer)

    def test_count_question_about_owned_goals_routes_to_live_self_report(self):
        question = "For this audit, how many active goals do you currently have?"
        self.assertTrue(LongHorizonPlanner.is_self_report_query(question))
        self.assertTrue(LongHorizonPlanner.is_goal_plan_query(question))
        self.assertTrue(LongHorizonPlanner.is_self_report_query("Combien d'objectifs actifs as-tu ?"))

    def test_goal_action_receipt_question_routes_by_outcome_to_step_relation(self):
        question = (
            "What is the latest recorded GoalActionExecutor outcome in your current audit state, "
            "and did it advance the matching long-horizon plan step?"
        )
        self.assertTrue(LongHorizonPlanner.is_self_report_query(question))
        self.assertTrue(LongHorizonPlanner.is_goal_plan_query(question))
        self.assertTrue(LongHorizonPlanner.is_goal_execution_report_query(question))
        self.assertFalse(LongHorizonPlanner.is_self_report_query(
            "What was the latest execution outcome in the CI pipeline, and did it advance a plan step?"
        ))

    def test_goal_action_receipt_report_requires_matching_completed_step_receipt(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        question = (
            "What is the latest recorded GoalActionExecutor outcome in your current audit state, "
            "and did it advance the matching long-horizon plan step?"
        )
        planner.factual_self_report_snapshot = lambda: {
            "active_goals": [],
            "active_goal_count": 0,
            "dominant_plan": {
                "last_outcome": {
                    "operation": "memory_recall", "success": True,
                    "effect_measured": False,
                    "execution_id": "act-123", "cycle_id": 12045,
                    "result": "recalled and published",
                },
                "completed_step_receipts": [{
                    "operation": "memory_recall", "execution_id": "act-123",
                    "result_recorded": True,
                }],
            },
        }
        report = planner.factual_goal_plan_response(
            "Quel résultat a produit ta dernière opération, et quel reçu enregistre son effet sur le plan ?",
            "en", allow_semantic_execution_report=True,
        )
        self.assertIn("memory_recall, action executed; objective effect not measured", report)
        self.assertIn("cycle=12045", report)
        self.assertIn("receipt=act-123", report)
        self.assertIn("yes; a matching completed-step receipt", report)

        planner.factual_self_report_snapshot = lambda: {
            "active_goals": [], "active_goal_count": 0,
            "dominant_plan": {
                "last_outcome": {
                    "operation": "memory_recall", "success": True,
                    "execution_id": "act-123", "cycle_id": 12045,
                },
                "completed_step_receipts": [],
            },
        }
        report = planner.factual_goal_plan_response(
            "What happened in the latest completed cognitive operation?",
            "en", allow_semantic_execution_report=True,
        )
        self.assertIn("unconfirmed", report)

    def test_execution_report_renderer_requires_semantic_route_evidence(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        snapshot = {
            "active_goals": [], "active_goal_count": 0,
            "dominant_plan": {
                "objective": "cognitive harness",
                "steps_completed": 1, "steps_total": 4,
                "steps_with_execution_evidence": 1,
                "completed_steps_without_execution_evidence": 0,
                "steps_with_measured_effect": 0,
                "success_criteria_status": "unverified",
                "next_operation": "bisociative_hypothesis",
                "next_operation_status": "pending",
                "last_outcome": {
                    "operation": "memory_recall", "success": True,
                    "effect_measured": False, "execution_id": "act-456",
                    "cycle_id": 81, "result": "recalled one source",
                },
                "completed_step_receipts": [],
            },
        }
        execution_question = "Que s’est-il passé lors de la dernière étape cognitive exécutée ?"
        generic = planner.factual_goal_plan_response(
            execution_question, "en", snapshot=snapshot,
            allow_semantic_active_plan_report=True,
        )
        semantic = planner.factual_goal_plan_response(
            execution_question, "en", snapshot=snapshot,
            allow_semantic_execution_report=True,
        )

        self.assertIn("1/4 steps complete", generic)
        self.assertNotIn("act-456", generic)
        self.assertIn("memory_recall", semantic)
        self.assertIn("receipt=act-456", semantic)
        self.assertIn("objective effect not measured", semantic)

    def test_chat_resolved_semantic_router_disables_lexical_planner_activation(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        snapshot = {
            "active_goals": [], "active_goal_count": 0,
            "dominant_plan": {
                "objective": "cognitive harness",
                "steps_completed": 1, "steps_total": 4,
                "steps_with_execution_evidence": 1,
                "completed_steps_without_execution_evidence": 0,
                "steps_with_measured_effect": 0,
                "success_criteria_status": "unverified",
                "next_operation": "bisociative_hypothesis",
                "next_operation_status": "pending",
            },
        }

        with patch.object(
            LongHorizonPlanner, "is_goal_plan_query",
            side_effect=AssertionError("lexical activation must not run after semantic routing"),
        ):
            report = planner.factual_goal_plan_response(
                "What is the status of your plan?", "en", snapshot=snapshot,
                semantic_routing_resolved=True,
            )

        self.assertEqual(report, "")

    def test_architecture_audit_question_receives_live_plan_evidence(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner._self_report_grounding_until = 0.0
        planner.factual_self_report_fragment = lambda _text: (
            "[Cognitive telemetry - factual self-report] progress 2/4; confidence=0.461"
        )

        fragment = planner.prompt_fragment_for(
            "For the audit, explain the objective of your cognitive harness and what evidence is missing."
        )

        self.assertIn("factual self-report", fragment)
        self.assertIn("progress 2/4", fragment)
        self.assertGreater(planner._self_report_grounding_until, 0.0)

    def test_semantically_routed_self_report_injects_planner_context_without_text_match(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner._self_report_grounding_until = 0.0
        planner.factual_self_report_fragment = lambda _text: (
            "[Cognitive telemetry - factual self-report] semantic route"
        )

        with patch(
            "cognition.memory_retrieval.is_explicit_memory_recall_query",
            return_value=False,
        ):
            fragment = planner.prompt_fragment_for(
                "ما آخر حالة مسجلة؟",
                allow_semantic_self_report=True,
            )

        self.assertIn("semantic route", fragment)
        self.assertGreater(planner._self_report_grounding_until, 0.0)

    def test_historical_recall_does_not_inject_current_planner_state(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner._self_report_grounding_until = 0.0
        planner.factual_self_report_fragment = lambda _text: "current planner state"

        with patch(
            "cognition.memory_retrieval.is_explicit_memory_recall_query",
            return_value=True,
        ):
            fragment = planner.prompt_fragment_for(
                "What do you remember about how I want the cognitive harness audit conducted?"
            )

        self.assertEqual(fragment, "")
        self.assertEqual(planner._self_report_grounding_until, 0.0)

    def test_goal_count_response_uses_snapshot_count(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner.factual_self_report_snapshot = lambda: {
            "active_goals": [{"topic": "grounded topic"}, {"topic": "second topic"}],
            "active_goal_count": 5,
            "dominant_plan": None,
        }

        english = planner.factual_goal_plan_response(
            "how many active goals do you currently have?", "en"
        )
        french = planner.factual_goal_plan_response(
            "combien d'objectifs actifs as-tu ?", "fr"
        )

        self.assertIn("5 recorded active goal(s)", english)
        self.assertIn("5 objectif(s) actif(s) enregistré(s)", french)
        self.assertIn("grounded topic", english)
        self.assertIn("second topic", english)

    def test_singular_active_goal_report_selects_highest_activation_without_mixing_plan(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner.factual_self_report_snapshot = lambda: {
            "active_goals": [
                {"topic": "primary recorded goal"},
                {"topic": "secondary recorded goal"},
            ],
            "active_goal_count": 5,
            "dominant_plan": {
                "objective": "independent aspiration plan",
                "steps_completed": 1,
                "steps_total": 4,
                "steps_with_execution_evidence": 1,
                "completed_steps_without_execution_evidence": 0,
                "success_criteria_status": "unverified",
                "next_operation": "memory_recall",
                "next_operation_status": "pending",
                "reasoning_confidence": 0.33,
                "uncertainties": [],
            },
        }

        answer = planner.factual_goal_plan_response(
            "Quel est ton objectif actif actuel ?", "fr",
        )

        self.assertIn("primary recorded goal", answer)
        self.assertIn("5 objectif(s) actif(s)", answer)
        self.assertNotIn("secondary recorded goal", answer)
        self.assertNotIn("independent aspiration plan", answer)
        self.assertNotIn("memory_recall", answer)

    def test_factual_goal_report_includes_only_recorded_confidence_and_uncertainties(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner.factual_self_report_snapshot = lambda: {
            "active_goals": [{"topic": "memory about knowledge"}],
            "active_goal_count": 1,
            "dominant_plan": {
                "objective": "memory about knowledge",
                "steps_completed": 2,
                "steps_total": 4,
                "steps_with_execution_evidence": 2,
                "completed_steps_without_execution_evidence": 0,
                "success_criteria_status": "unverified",
                "next_operation": "bisociative_hypothesis",
                "next_operation_status": "pending",
                "reasoning_confidence": 0.413,
                "uncertainties": ["Decision-support score is uncalibrated"],
            },
        }

        english = planner.factual_goal_plan_response("what is your active plan?", "en")
        french = planner.factual_goal_plan_response("quel est ton plan actif ?", "fr")

        self.assertIn("Recorded planner support score (uncalibrated; not a probability): 0.413", english)
        self.assertIn("Recorded uncertainties: Decision-support score is uncalibrated", english)
        self.assertIn("Score indicatif non calibré du planificateur (pas une probabilité) : 0,413", french)
        self.assertIn("Incertitudes enregistrées : Decision-support score is uncalibrated", french)

    def test_factual_goal_report_renders_the_supplied_snapshot_without_rereading_live_state(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner.factual_self_report_snapshot = lambda: self.fail(
            "report must use the same snapshot that was recorded in the turn trace"
        )
        snapshot = {
            "active_goals": [{"topic": "memory about knowledge"}],
            "active_goal_count": 1,
            "dominant_plan": {
                "objective": "memory about knowledge",
                "steps_completed": 1,
                "steps_total": 4,
                "steps_with_execution_evidence": 1,
                "completed_steps_without_execution_evidence": 0,
                "success_criteria_status": "unverified",
                "next_operation": "self_question",
                "next_operation_status": "pending",
                "reasoning_confidence": 0.33,
                "uncertainties": [],
            },
        }

        report = planner.factual_goal_plan_response(
            "quel est ton plan actif ?", "fr", snapshot=snapshot,
        )

        self.assertIn("memory about knowledge", report)
        self.assertIn("1/4 étapes terminées", report)
        self.assertIn("0 avec effet de plan mesuré", report)
        self.assertIn("ce compteur ne prouve pas que l’objectif est atteint", report)
        self.assertIn("critère de réussite n’est pas vérifié", report)
        self.assertIn("self_question (état : pending)", report)

    def test_semantically_routed_active_plan_report_needs_no_keyword_match(self):
        planner = LongHorizonPlanner.__new__(LongHorizonPlanner)
        planner.factual_self_report_snapshot = lambda: self.fail(
            "the route must render the snapshot captured for the same turn"
        )
        snapshot = {
            "active_goals": [{"topic": "cognitive harness"}],
            "active_goal_count": 1,
            "dominant_plan": {
                "objective": "cognitive harness",
                "steps_completed": 2,
                "steps_total": 4,
                "steps_with_execution_evidence": 2,
                "completed_steps_without_execution_evidence": 0,
                "success_criteria_status": "unverified",
                "next_operation": "bisociative_hypothesis",
                "next_operation_status": "pending",
                "reasoning_confidence": 0.33,
                "uncertainties": [],
            },
        }
        question = "Quelle tâche cognitive poursuis-tu actuellement, et quelle est la prochaine étape enregistrée ?"

        self.assertEqual(planner.factual_goal_plan_response(question, "fr", snapshot=snapshot), "")
        report = planner.factual_goal_plan_response(
            question, "fr", snapshot=snapshot, allow_semantic_active_plan_report=True,
        )

        self.assertIn("cognitive harness", report)
        self.assertIn("2/4 étapes terminées", report)
        self.assertIn("bisociative_hypothesis (état : pending)", report)

    def test_user_practical_task_cannot_become_autonomous_goal(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = GoalEngine(
                NS(), persistence_file=str(Path(folder) / "goals.json")
            )
            existing = Goal(
                id="external-existing", topic="voiture lavage",
                origin="resolve_uncertainty", priority=0.8, energy=0.8,
                created_cycle=1, last_active=1,
            )
            engine._goals[existing.id] = existing

            retired = engine.register_external_task(
                "Je dois laver ma voiture: à pied ou en voiture?",
                "laver voiture",
                ["à pied", "en voiture"],
            )

            self.assertEqual(retired, 1)
            self.assertEqual(existing.status, "abandoned")
            # Exercise GoalEngine's gate deterministically; this unit test
            # should not depend on LM Studio being reachable.
            with patch(
                "cognition.goal_semantics.batch_topic_quality",
                side_effect=lambda topics: {
                    topic: (
                        0.32, 0.18, topic == "architecture cognitive",
                    )
                    for topic in topics
                },
            ):
                candidates = engine.generate_candidates(
                    [Motivation("explore", 0.8, "test")],
                    ["voiture", "what's actual", "architecture cognitive"],
                    topic_source_provenance={"architecture cognitive": {
                        "kind": "autonomous_motivation",
                        "method": "goal_engine.derive_motivations",
                        "ref": "autonomous_domain:architecture cognitive",
                    }},
                )
            self.assertEqual(
                [candidate.topic for candidate in candidates],
                ["architecture cognitive"],
            )
            reloaded = GoalEngine(
                NS(), persistence_file=str(Path(folder) / "goals.json")
            )
            self.assertTrue(reloaded._is_external_task_topic("lavage voiture"))

    def test_fragment_topics_are_not_durable_goals(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = GoalEngine(
                NS(), persistence_file=str(Path(folder) / "goals.json")
            )
            # Keep this gate test offline and deterministic. The scorer's own
            # embedding math is covered separately by goal_semantics tests.
            with patch(
                "cognition.goal_semantics.batch_topic_quality",
                side_effect=lambda topics: {
                    topic: (0.14, 0.22, False)
                    if topic == "travaille certains"
                    else (0.34, 0.20, True)
                    for topic in topics
                },
            ):
                self.assertFalse(engine._is_valid_goal_topic("travaille certains"))
                self.assertTrue(engine._is_valid_goal_topic("cognitive architecture"))
            fragment = Goal(
                id="fragment", topic="travaille certains",
                origin="resolve_uncertainty", priority=0.9, energy=0.9,
                created_cycle=1, last_active=1,
            )
            engine.add_goal(fragment)
            self.assertNotIn(fragment.id, engine._goals)

    def test_self_report_preserves_dominant_internal_plan_even_if_unrelated(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            relevant = NS(
                id="g-relevant", topic="detail process",
                origin="resolve_uncertainty", priority=0.7,
            )
            unrelated = NS(
                id="g-newer", topic="modern",
                origin="resolve_uncertainty", priority=0.8,
            )
            planner.ensure_goal_plan(relevant)
            planner.ensure_goal_plan(unrelated)
            planner._organism.ai_system = NS(
                goal_engine=NS(
                    get_cached_active_goals_for_reporting=lambda min_activation=0.1: [unrelated, relevant],
                    get_active_goals=lambda min_activation=0.1: [unrelated, relevant]
                )
            )

            fragment = planner.prompt_fragment_for(
                "checking your capability to plan, detail the full process"
            )

            self.assertIn("may be independent of the current conversation", fragment)
            self.assertIn("objective='modern'", fragment)

    def test_completed_goal_closes_plan_and_disappears_from_live_telemetry(self):
        with tempfile.TemporaryDirectory() as folder:
            planner, _, _ = self._planner(folder)
            goal = NS(
                id="g-finished", topic="reddish", origin="resolve_uncertainty",
                priority=0.95, energy=0.4, status="active",
            )
            plan = planner.ensure_goal_plan(goal)
            plan.uncertainties = [
                "memory_recall was deferred after repeated failure",
                "self_question was deferred after repeated failure",
            ]
            goal.status = "completed"
            planner._organism.ai_system = NS(
                goal_engine=NS(
                    get_cached_active_goals_for_reporting=lambda min_activation=0.1: [],
                    get_active_goals=lambda min_activation=0.1: [],
                    get_goal_by_id=lambda goal_id: goal if goal_id == goal.id else None,
                )
            )

            # Goal-plan lifecycle changes belong to the planner's mutating
            # synchronization pass, not a telemetry read. Exercise that pass
            # explicitly before inspecting the resulting snapshot.
            planner._synchronize_goal_plans()
            snapshot = planner.factual_self_report_snapshot()

            self.assertEqual(plan.status, "completed")
            self.assertEqual(snapshot["active_goals"], [])
            self.assertIsNone(snapshot["dominant_plan"])
            self.assertIn("source goal is completed", plan.current_decision)

    def test_background_llm_reports_contention_without_provider_failure(self):
        calls = []

        class _Provider:
            model = "test-model"

            def _generate_messages(self, messages, **kwargs):
                calls.append(messages)
                return "A grounded internal observation."

        manager = LLMManager.__new__(LLMManager)
        manager.provider = _Provider()
        manager.text_model = "test-model"
        manager._provider_lock = threading.Lock()
        manager._chat_active = threading.Event()

        manager._chat_active.set()
        result = manager.generate_bare_result("reflect")
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["reason"], "interactive turn active")
        self.assertEqual(calls, [])

        manager._chat_active.clear()
        manager._provider_lock.acquire()
        try:
            result = manager.generate_bare_result("reflect")
        finally:
            manager._provider_lock.release()
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["reason"], "provider busy")
        self.assertEqual(calls, [])

        result = manager.generate_bare_result("reflect")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "A grounded internal observation.")
        self.assertEqual(len(calls), 1)

    def test_explicit_foreground_judgment_can_run_during_chat_reservation(self):
        calls = []

        class _Provider:
            model = "test-model"

            def _generate_messages(self, messages, **kwargs):
                calls.append((messages, kwargs))
                return "YES"

        manager = LLMManager.__new__(LLMManager)
        manager.provider = _Provider()
        manager.text_model = "test-model"
        manager._provider_lock = threading.Lock()
        manager._chat_active = threading.Event()
        manager._chat_active.set()

        result = manager.generate_bare_result(
            "Need outside research?", "Answer only YES or NO.",
            max_tokens=48, _allow_interactive_turn=True,
        )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "YES")
        self.assertEqual(len(calls), 1)

    def test_background_llm_recovers_empty_nonstream_completion_from_content_stream(self):
        class _Provider:
            model = "test-model"

            def _generate_messages(self, messages, **kwargs):
                return ""

            def _generate_messages_stream(self, messages, **kwargs):
                yield {"type": "reasoning", "text": "private reasoning must be ignored"}
                yield "A concise carry-forward note."
                yield {"type": "finish", "reason": "stop"}

        manager = LLMManager.__new__(LLMManager)
        manager.provider = _Provider()
        manager.text_model = "test-model"
        manager._provider_lock = threading.Lock()
        manager._chat_active = threading.Event()

        result = manager.generate_bare_result("review this exchange")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "A concise carry-forward note.")
        self.assertEqual(result["reason"], "stream_fallback")

    def test_background_llm_keeps_empty_status_when_stream_has_no_content(self):
        class _Provider:
            model = "test-model"

            def _generate_messages(self, messages, **kwargs):
                return ""

            def _generate_messages_stream(self, messages, **kwargs):
                yield {"type": "reasoning", "text": "not assistant content"}

        manager = LLMManager.__new__(LLMManager)
        manager.provider = _Provider()
        manager.text_model = "test-model"
        manager._provider_lock = threading.Lock()
        manager._chat_active = threading.Event()

        result = manager.generate_bare_result("review this exchange")

        self.assertEqual(result["status"], "empty")

    def test_lmstudio_background_uses_native_reasoning_off_endpoint(self):
        provider = LMStudioProvider(
            model="test-model", base_url="http://127.0.0.1:1234/v1",
        )
        response = NS(
            status_code=200,
            json=lambda: {"output": [{"type": "message", "content": "NONE"}]},
        )
        with patch("managers.llm_manager.requests.post", return_value=response) as post:
            text = provider.generate_background_messages(
                [
                    {"role": "system", "content": "Keep it concise."},
                    {"role": "user", "content": "Review this exchange."},
                ],
                max_tokens=120,
                temperature=0.1,
            )

        self.assertEqual(text, "NONE")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "http://127.0.0.1:1234/api/v1/chat")
        self.assertEqual(kwargs["json"]["reasoning"], "off")
        self.assertEqual(kwargs["json"]["max_output_tokens"], 120)
        self.assertEqual(kwargs["json"]["system_prompt"], "Keep it concise.")
        self.assertEqual(kwargs["json"]["input"], "Review this exchange.")

    def test_lmstudio_background_result_marks_output_limit_as_truncated(self):
        provider = LMStudioProvider(
            model="test-model", base_url="http://127.0.0.1:1234/v1",
        )
        response = NS(
            status_code=200,
            json=lambda: {
                "output": [{"type": "message", "content": "unfinished hypothesis"}],
                "stats": {"total_output_tokens": 120},
            },
        )
        with patch("managers.llm_manager.requests.post", return_value=response):
            result = provider.generate_background_result(
                [{"role": "user", "content": "Write a hypothesis."}],
                max_tokens=120,
            )

        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["reason"], "output_token_limit_reached")
        self.assertFalse(result["completion_verified"])
        self.assertEqual(result["output_tokens"], 120)

    def test_background_manager_preserves_native_completion_metadata(self):
        class _Provider:
            model = "test-model"

            def generate_background_result(self, messages, **kwargs):
                return {
                    "text": "unfinished hypothesis",
                    "status": "truncated",
                    "reason": "length",
                    "completion_reason": "length",
                    "completion_verified": False,
                    "output_tokens": 100,
                    "max_output_tokens": 100,
                }

        manager = LLMManager.__new__(LLMManager)
        manager.provider = _Provider()
        manager.text_model = "test-model"
        manager._provider_lock = threading.Lock()
        manager._chat_active = threading.Event()

        result = manager.generate_bare_result("write a hypothesis")

        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["completion_reason"], "length")
        self.assertEqual(result["output_tokens"], 100)

    def test_background_llm_prefers_provider_native_background_method(self):
        class _Provider:
            model = "test-model"

            def generate_background_messages(self, messages, **kwargs):
                return "NONE"

            def _generate_messages(self, messages, **kwargs):
                raise AssertionError("regular chat completion should not be used")

        manager = LLMManager.__new__(LLMManager)
        manager.provider = _Provider()
        manager.text_model = "test-model"
        manager._provider_lock = threading.Lock()
        manager._chat_active = threading.Event()

        result = manager.generate_bare_result("review this exchange")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "NONE")

    def test_embedding_text_model_falls_back_to_chat_model(self):
        class _Provider:
            model = "gemma-chat"

        manager = LLMManager(_Provider(), text_model="text-embedding-nomic-embed-text-v1.5")
        self.assertEqual(manager.text_model, "gemma-chat")

    def test_factual_telemetry_has_prompt_priority(self):
        with tempfile.TemporaryDirectory() as folder:
            budget = PromptContextBudget(str(Path(folder) / "contributions.json"))
            budget.add("identity", "large_narrative", "narrative " * 500)
            budget.add("factual_telemetry", "plan", "RECORDED PLAN FACTS")
            assembled = budget.assemble()

            self.assertIn("RECORDED PLAN FACTS", assembled)

    def test_template_planner_preserves_dependency_order(self):
        planner = MultiStepPlanner()
        plan = planner.generate_plan(
            [{"id": "help", "name": "help Fred", "type": "help_user", "priority": 1.0}],
            {"total": 0.5},
        )

        self.assertEqual(
            [step["action"] for step in plan],
            ["understand_need", "gather_resources", "formulate_response", "deliver_help"],
        )
        self.assertEqual([step["depends_on"] for step in plan], [None, 1, 2, 3])


    def test_single_operation_plan_does_not_claim_a_model_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            llm = _GoalOperationLLM()
            reasoner = IntentionReasoner(
                NS(workspace=_Workspace(), goal_operation_llm=llm),
                path=str(Path(folder) / "episodes.json"),
            )
            goal = NS(
                id="single-op", topic="one eligible capability", origin="test",
                created_cycle=5, source_turn_id="turn-single",
            )
            episode = reasoner.deliberate(goal, ["memory_recall"])

        self.assertEqual(episode.operation_selection["status"], "single_candidate")
        self.assertEqual(episode.operation_selection["provider_call_count"], 0)
        self.assertEqual(llm.calls, [])
        self.assertIn("only eligible operation", episode.decision_rationale)
        self.assertNotIn("structured language-model plan", episode.decision_rationale)


if __name__ == "__main__":
    unittest.main()

