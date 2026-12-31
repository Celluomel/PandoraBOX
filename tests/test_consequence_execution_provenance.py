import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cognition.causal_ledger import CausalLedger
from cognition.consequence_tracker import ACTION_MODEL, ConsequenceTracker
from cognition.goal_engine import Goal, GoalEngine
from cognition.goal_action_executor import GoalActionExecutor


class ConsequenceExecutionProvenanceTests(unittest.TestCase):
    def test_recent_action_receipts_expose_completed_outcomes_without_free_text(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = CausalLedger(folder)
            tracker = ConsequenceTracker(persona_dir=folder, ledger=ledger)
            ledger.record(
                kind="prediction", cause="action planned",
                refs={"goal_id": "g1", "action": "web_search"},
            )
            ledger.record(
                kind="outcome", cause="completed search",
                cycle_id=12,
                input_state={"success": True, "goal_state_persisted": True},
                output_state={"outcome": "positive", "observed": 1.0,
                              "result": "private free-form text"},
                refs={"goal_id": "g1", "goal_source_turn_id": "turn-2",
                      "action": "web_search"},
            )

            receipts = tracker.recent_action_receipts()

        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["action"], "web_search")
        self.assertEqual(receipts[0]["goal_id"], "g1")
        self.assertEqual(receipts[0]["cycle_id"], 12)
        self.assertTrue(receipts[0]["success"])
        self.assertEqual(receipts[0]["observed"], 1.0)
        self.assertNotIn("result", receipts[0])

    def test_web_search_source_citations_survive_in_causal_outcome(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = CausalLedger(folder)
            tracker = ConsequenceTracker(persona_dir=folder, ledger=ledger)
            prediction = tracker.predict(
                "goal-research", "audit source grounding", "web_search",
                cycle_id=33, execution_id="act-research-33",
            )
            sources = [{
                "title": "Primary source",
                "url": "https://example.org/report",
                "source": "test_provider",
            }]

            tracker.resolve(prediction, {
                "success": True,
                "result": "interpreted research",
                "research_item_queued": True,
                "research_sources": sources,
            })

            outcome = next(
                event for event in ledger.recent(10)
                if event["kind"] == "outcome"
            )
            self.assertEqual(outcome["output_state"]["research_sources"], sources)
            self.assertEqual(
                GoalActionExecutor._research_source_reference({
                    "title": "Primary source",
                    "url": "https://example.org/report",
                    "source": "test_provider",
                }),
                sources[0],
            )
            self.assertIsNone(GoalActionExecutor._research_source_reference({
                "title": "No citation",
                "url": "file:///private/path",
            }))

    def test_web_search_success_requires_explicit_queued_item_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = ConsequenceTracker(persona_dir=folder)
            prediction = tracker.predict("g", "research", "web_search")

            self.assertEqual(tracker._observe(prediction, {
                "success": True, "result": "search returned text, not queued",
            }), 0.0)
            self.assertEqual(tracker._observe(prediction, {
                "success": True, "research_item_queued": True,
            }), 1.0)

    def test_memory_recall_uses_structured_retrieval_and_publication_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = ConsequenceTracker(persona_dir=folder)
            prediction = tracker.predict("g", "recall", "memory_recall")

            self.assertEqual(tracker._observe(prediction, {
                "success": True,
                "result": "No relevant memories were found; this is a long diagnostic.",
            }), 0.0)
            self.assertEqual(tracker._observe(prediction, {
                "success": True, "memory_retrieved": True,
            }), 0.5)
            self.assertEqual(tracker._observe(prediction, {
                "success": True, "memory_retrieved": True,
                "thought_published": True,
            }), 1.0)

            ledger = CausalLedger(folder)
            tracker_with_ledger = ConsequenceTracker(persona_dir=folder, ledger=ledger)
            prediction = tracker_with_ledger.predict("g2", "recall", "memory_recall")
            tracker_with_ledger.resolve(prediction, {
                "success": True, "memory_retrieved": True,
                "thought_published": True,
            })
            outcome = next(event for event in ledger.recent(10) if event["kind"] == "outcome")
            self.assertTrue(outcome["output_state"]["memory_retrieved"])
            self.assertTrue(outcome["output_state"]["thought_published"])

    def test_bisociative_success_requires_hypothesis_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = ConsequenceTracker(persona_dir=folder)
            prediction = tracker.predict("g", "generate hypothesis", "bisociative")

            self.assertEqual(tracker._observe(prediction, {
                "success": True, "result": "completed",
            }), 0.0)
            self.assertEqual(tracker._observe(prediction, {
                "success": True, "hypothesis_generated": True,
            }), 1.0)

    def test_live_bisociative_action_name_uses_hypothesis_probe_and_module(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = CausalLedger(folder)
            tracker = ConsequenceTracker(persona_dir=folder, ledger=ledger)
            (Path(folder) / "cognitive_attention.json").write_text(
                json.dumps({"attention_weights": {
                    "decision_policy": 0.5,
                    "creative_divergence": 0.5,
                }}),
                encoding="utf-8",
            )
            prediction = tracker.predict(
                "g", "generate hypothesis", "bisociative_hypothesis",
                cycle_id=21, execution_id="act-bisociative-21",
            )

            self.assertEqual(prediction["predicted_effect"], "hypothesis_generated")
            self.assertEqual(prediction["probe"], "hypothesis_generated")
            self.assertEqual(prediction["attention_module"], "creative_divergence")

            resolved = tracker.resolve(prediction, {
                "success": True,
                "hypothesis_generated": True,
                "result": "hypothesis generated",
            })

            self.assertEqual(resolved["observed"], 1.0)
            self.assertFalse(resolved["pcm_resolved"])
            outcome = next(e for e in ledger.recent(10) if e["kind"] == "outcome")
            self.assertEqual(
                outcome["output_state"]["predictive_model_resolution"],
                "no_measured_state_transition",
            )
            attention = next(
                e for e in ledger.recent(10)
                if e["kind"] == "update" and e["refs"].get("target") == "attention"
            )
            self.assertEqual(attention["refs"]["module"], "creative_divergence")

    def test_deferred_prediction_is_closed_without_becoming_a_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = CausalLedger(folder)
            tracker = ConsequenceTracker(persona_dir=folder, ledger=ledger)
            prediction = tracker.predict(
                "goal-deferred", "wait for LLM capacity", "self_question",
                cycle_id=12, execution_id="act-deferred-12",
            )

            result = tracker.cancel(prediction, "LLM scheduler busy")
            report = tracker.closure_report()
            kinds = [event["kind"] for event in ledger.recent(10)]

            self.assertTrue(result["cancelled"])
            self.assertEqual(report["n_predictions"], 1)
            self.assertEqual(report["n_cancelled"], 1)
            self.assertEqual(report["n_pending"], 0)
            self.assertEqual(report["eligible_predictions"], 0)
            self.assertEqual(report["n_resolved"], 0)
            self.assertEqual(kinds, ["prediction", "deferred"])

    def test_queued_user_question_is_not_recorded_as_external_feedback(self):
        self.assertEqual(ACTION_MODEL["user_question"]["effect"], "question_queued")
        self.assertNotEqual(ACTION_MODEL["user_question"]["effect"], "external_feedback")
        with tempfile.TemporaryDirectory() as folder:
            ledger = CausalLedger(folder)
            tracker = ConsequenceTracker(persona_dir=folder, ledger=ledger)
            prediction = tracker.predict(
                "goal-social", "understand user feedback", "user_question",
                cycle_id=6, execution_id="act-question-6",
            )

            resolved = tracker.resolve(prediction, {
                "success": True,
                "result": "question queued: What is your perspective?",
            })

            self.assertEqual(resolved["observed"], 1.0)
            self.assertIsNone(resolved["attention_delta"])
            self.assertFalse(resolved["pcm_resolved"])
            outcome = next(e for e in ledger.recent(10) if e["kind"] == "outcome")
            self.assertEqual(outcome["output_state"]["outcome"], "positive")
            self.assertEqual(
                outcome["input_state"]["action"], "user_question"
            )
            self.assertFalse((ledger.persona_dir / "cognitive_attention.json").exists())

    def test_self_question_probe_requires_persisted_belief_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = ConsequenceTracker(persona_dir=folder)
            prediction = tracker.predict(
                "goal-self", "understand self model", "self_question"
            )

            self.assertEqual(tracker._observe(prediction, {
                "success": True, "result": "A long plausible reflection"
            }), 0.0)
            self.assertEqual(tracker._observe(prediction, {
                "success": True, "result": "A long plausible reflection",
                "belief_persisted": True,
            }), 1.0)

    def test_pcm_is_not_fed_synthetic_state_when_action_has_no_measurement(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = CausalLedger(folder)
            pcm = Mock()
            tracker = ConsequenceTracker(
                persona_dir=folder, consequence_model=pcm, ledger=ledger,
            )
            prediction = tracker.predict(
                "goal-self", "verify an insight", "self_question",
                cycle_id=31, execution_id="act-self-31",
            )

            result = tracker.resolve(prediction, {
                "success": True,
                "result": "generated reflective text",
                "belief_persisted": True,
            })

            self.assertFalse(result["pcm_resolved"])
            pcm.record_observed_transition.assert_not_called()
            outcome = next(e for e in ledger.recent(10) if e["kind"] == "outcome")
            self.assertFalse(outcome["output_state"]["predictive_model_resolved"])
            self.assertEqual(
                outcome["output_state"]["predictive_model_resolution"],
                "no_measured_state_transition",
            )

    def test_pcm_receives_only_the_reported_before_after_state(self):
        with tempfile.TemporaryDirectory() as folder:
            pcm = Mock()
            pcm.record_observed_transition.return_value = True
            tracker = ConsequenceTracker(persona_dir=folder, consequence_model=pcm)
            prediction = tracker.predict(
                "goal-self", "verify an insight", "self_question",
                cycle_id=32, execution_id="act-self-32",
            )

            result = tracker.resolve(prediction, {
                "success": True,
                "result": "generated reflective text",
                "belief_persisted": True,
                "cognitive_state_before": [0.2, 0.3, 0.4],
                "cognitive_state_after": [0.2, 0.35, 0.42],
            })

            self.assertTrue(result["pcm_resolved"])
            pcm.record_observed_transition.assert_called_once_with(
                "self_question", [0.2, 0.3, 0.4], [0.2, 0.35, 0.42],
                interaction_n=32, outcome="positive",
                outcome_source="validated_action_probe",
                resolve_calibration=True,
            )

    def test_pcm_resolution_requires_durable_transition_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            pcm = Mock()
            pcm.record_observed_transition.return_value = False
            ledger = CausalLedger(folder)
            tracker = ConsequenceTracker(
                persona_dir=folder, consequence_model=pcm, ledger=ledger,
            )
            prediction = tracker.predict(
                "goal-self", "verify an insight", "self_question",
                cycle_id=33, execution_id="act-self-33",
            )

            result = tracker.resolve(prediction, {
                "success": True,
                "cognitive_state_before": [0.2, 0.3],
                "cognitive_state_after": [0.2, 0.4],
            })

            self.assertFalse(result["pcm_resolved"])
            outcome = next(event for event in ledger.recent(10) if event["kind"] == "outcome")
            self.assertFalse(outcome["output_state"]["predictive_model_resolved"])

    def test_prediction_outcome_and_updates_share_exact_execution_chain(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = CausalLedger(folder)
            tracker = ConsequenceTracker(persona_dir=folder, ledger=ledger)

            prediction = tracker.predict(
                goal_id="goal-audit",
                goal_topic="audit causal chain",
                action_type="self_question",
                cycle_id=27,
                execution_id="act-audit-27-1",
                goal_source_turn_id="turn-user-origin",
                goal_source_thought_id="thought-origin",
                parent_execution_id="act-parent-search-27",
            )
            result = tracker.resolve(
                prediction,
                {
                    "goal_id": "goal-audit",
                    "action": "self_question",
                    "success": True,
                    "result": "usable answer produced",
                    "goal_state_persisted": False,
                    "belief_persisted": True,
                    "thought_stream_recorded": True,
                    "workspace_broadcast": False,
                },
            )

            self.assertTrue(result["resolved"])
            self.assertEqual(result["cycle_id"], 27)
            self.assertEqual(result["execution_id"], "act-audit-27-1")
            events = ledger.recent(20)
            related = [
                event for event in events
                if (event.get("refs") or {}).get("execution_id") == "act-audit-27-1"
            ]

            self.assertEqual(
                {event["kind"] for event in related},
                {"prediction", "outcome", "error", "update"},
            )
            self.assertTrue(all(event["cycle_id"] == 27 for event in related))
            self.assertTrue(all(
                event["refs"]["goal_source_turn_id"] == "turn-user-origin"
                and event["refs"]["goal_source_thought_id"] == "thought-origin"
                and event["refs"]["parent_execution_id"] == "act-parent-search-27"
                for event in related
            ))
            outcome = next(event for event in related if event["kind"] == "outcome")
            self.assertFalse(outcome["input_state"]["goal_state_persisted"])
            self.assertTrue(outcome["output_state"]["belief_persisted"])
            self.assertTrue(outcome["output_state"]["thought_stream_recorded"])
            self.assertFalse(outcome["output_state"]["workspace_broadcast"])
            error = next(event for event in related if event["kind"] == "error")
            update = next(event for event in related if event["kind"] == "update")
            chain = ledger.chain(update["event_id"])
            self.assertEqual(
                [event["kind"] for event in chain],
                ["prediction", "outcome", "error", "update"],
            )
            self.assertEqual(outcome["parent_event_ids"], [prediction["prediction_event_id"]])
            self.assertEqual(error["parent_event_ids"], [outcome["event_id"]])
            self.assertEqual(update["parent_event_ids"], [error["event_id"]])

    def test_goal_action_counter_is_persisted_with_execution_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = GoalEngine(None, persistence_file=f"{folder}/goals.json")
            goal = Goal(
                id="goal-origin",
                topic="audit action receipts",
                origin="user_requested_development",
                priority=0.7,
                energy=0.7,
                created_cycle=3,
                last_active=3,
                source_turn_id="turn-request-3",
                success_criteria="A verified action receipt is stored",
            )
            engine._goals[goal.id] = goal
            engine._cycle_counter = 9

            persisted = engine.mark_action(
                goal.id,
                "web_search",
                execution_id="act-cycle-9-2",
                cycle_id=9,
            )

            self.assertTrue(persisted)
            self.assertEqual(goal.actions_taken, 1)
            self.assertEqual(goal.non_introspective_actions, 1)
            self.assertEqual(goal.last_action_execution_id, "act-cycle-9-2")
            self.assertEqual(goal.last_action_cycle_id, 9)
            self.assertEqual(goal.last_action_source_turn_id, "turn-request-3")
            reloaded = GoalEngine(None, persistence_file=f"{folder}/goals.json")
            self.assertEqual(reloaded._goals[goal.id].last_action_execution_id, "act-cycle-9-2")
            self.assertEqual(reloaded._goals[goal.id].last_action_source_turn_id, "turn-request-3")

            engine._save_goals = lambda: False
            self.assertFalse(engine.mark_action(
                goal.id, "web_search", execution_id="act-save-failure", cycle_id=10
            ))
            self.assertEqual(goal.actions_taken, 1)
            self.assertEqual(goal.last_action_execution_id, "act-cycle-9-2")


if __name__ == "__main__":
    unittest.main()
