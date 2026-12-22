"""Behavioral tests for evidence-based expansion of modeled affect channels."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cognition.affect_concept_learning import (
    AffectConceptLearner,
    format_learned_affect_context,
)
from cognition.affect_composition import affect_profile_change
from cognition.emotional_state import EmotionalStateManager
from cognition.phenomenal_binder import PhenomenalBinder
from cognition.pressure_system import PressureSystem
from cognition.semantic_extractor import SemanticExtractor
from core.cognitive_event_bus import (
    CognitiveEventBus, DRIVE_SATISFIED, SURPRISE_DETECTED, TENSION_RELEASED,
    wire_cognitive_bus,
)


class AffectConceptLearningTests(unittest.TestCase):
    def test_interaction_pressure_reduction_does_not_invent_satisfaction_or_relief(self):
        with tempfile.TemporaryDirectory() as folder:
            state = EmotionalStateManager(str(Path(folder) / "emotion.json"))
            before = state.get_current_values()
            bus = CognitiveEventBus()
            organism = SimpleNamespace(
                event_bus=bus,
                ai_system=SimpleNamespace(emotional_state=state),
                workspace=None,
            )
            wire_cognitive_bus(organism, bus)
            pressure = PressureSystem(organism, str(Path(folder) / "pressure.json"))
            social_before = pressure.reservoirs["social"].level
            expression_before = pressure.reservoirs["expression"].level

            contact_receipt = pressure.record_interaction(turn_id="ordinary-contact")

            self.assertLess(pressure.reservoirs["social"].level, social_before)
            self.assertLess(pressure.reservoirs["expression"].level, expression_before)
            self.assertEqual(state.get_current_values(), before)
            self.assertEqual(contact_receipt["status"], "recorded")
            self.assertEqual(contact_receipt["turn_id"], "ordinary-contact")
            self.assertFalse(contact_receipt["affect_eligible"])
            self.assertEqual(len(contact_receipt["event_receipts"]), 4)
            self.assertEqual(
                contact_receipt["pressure_changes"]["social"]["reduction"],
                contact_receipt["event_receipts"][0]["pressure_reduction"],
            )
            self.assertEqual(
                [item["affect_status"] for item in contact_receipt["event_receipts"]],
                [
                    "skipped_no_independent_affect_outcome", "already_counted",
                    "skipped_no_independent_affect_outcome", "already_counted",
                ],
            )
            events = bus.recent(10)
            self.assertEqual(len(events), 4)
            self.assertEqual(
                {event.event_type for event in events},
                {DRIVE_SATISFIED, TENSION_RELEASED},
            )
            for event in events:
                self.assertFalse(event.payload["affect_eligible"])
                expected_status = (
                    "skipped_no_independent_affect_outcome"
                    if event.event_type == DRIVE_SATISFIED
                    else "already_counted"
                )
                self.assertEqual(event.payload["affect_outcome"]["status"], expected_status)
            self.assertEqual(state.get_recent_affect_events(), [])

            # An independently modeled satiation keeps its affect response.
            pressure.reservoirs["epistemic"].level = 0.8
            pressure.satiate("epistemic", 0.2, turn_id="measured-insight")
            self.assertGreater(state.get_current_values()["satisfaction"], before["satisfaction"])

    def test_pressure_source_emits_distinct_measures_not_duplicated_aliases(self):
        class Bus:
            def __init__(self):
                self.events = []

            def emit(self, event_type, payload, source=""):
                self.events.append((event_type, dict(payload), source))

        with tempfile.TemporaryDirectory() as folder:
            organism = type("Organism", (), {})()
            organism.event_bus = Bus()
            pressure = PressureSystem(organism, str(Path(folder) / "pressure.json"))
            pressure.reservoirs["social"].level = 0.8
            pressure.satiate(
                "social", amount=0.2, turn_id="turn-pressure", cycle_id="cycle-1",
                cause_context={
                    "origin": "sleep_phase_transition",
                    "phase_from": "idle", "phase_to": "sleep",
                    "user_text": "must not be persisted",
                },
            )

        event_type, payload, _source = organism.event_bus.events[0]
        appraisal = payload["affect_appraisal"]
        refs = payload["affect_appraisal_measurement_refs"]
        self.assertEqual(event_type, "drive_satisfied")
        self.assertEqual(set(appraisal), set(refs))
        self.assertEqual(len(set(refs.values())), 2)
        self.assertEqual(appraisal["drive_pressure_before"], payload["before"])
        self.assertEqual(appraisal["drive_pressure_reduction"], payload["amount"])
        self.assertNotEqual(appraisal["drive_pressure_before"], appraisal["drive_pressure_reduction"])
        self.assertIn("pressure_reservoir.social.", refs["drive_pressure_before"])
        self.assertIn("pressure_reservoir.social.", refs["drive_pressure_reduction"])
        self.assertEqual(payload["cause_context"], {
            "drive": "social", "origin": "sleep_phase_transition",
            "phase_from": "idle", "phase_to": "sleep",
        })

    def test_equal_pressure_appraisals_from_distinct_drives_do_not_merge(self):
        class Bus:
            def __init__(self):
                self.events = []

            def emit(self, event_type, payload, source=""):
                self.events.append((event_type, dict(payload), source))

        with tempfile.TemporaryDirectory() as folder:
            organism = type("Organism", (), {})()
            organism.event_bus = Bus()
            pressure = PressureSystem(organism, str(Path(folder) / "pressure.json"))
            for drive, cycle in (("social", "cycle-social"), ("epistemic", "cycle-epistemic")):
                pressure.reservoirs[drive].level = 0.8
                pressure.satiate(drive, amount=0.2, turn_id=f"turn-{drive}", cycle_id=cycle)

        payloads = [organism.event_bus.events[index][1] for index in (0, 2)]
        self.assertEqual(payloads[0]["affect_appraisal"], payloads[1]["affect_appraisal"])
        self.assertNotEqual(
            payloads[0]["affect_appraisal_measurement_refs"],
            payloads[1]["affect_appraisal_measurement_refs"],
        )
        learner = AffectConceptLearner()
        for payload in payloads:
            learner.observe(
                payload["affect_appraisal"], source="pressure_system",
                turn_id=payload["turn_id"], cycle_id=payload["cycle_id"],
                source_event_id=f"event-{payload['drive']}", timestamp=100.0,
                measurement_refs=payload["affect_appraisal_measurement_refs"],
            )
        self.assertEqual(len(learner.concepts), 2)

    def test_legacy_pressure_pattern_without_drive_scope_needs_revalidation(self):
        learner = AffectConceptLearner({
            "concepts": {
                "affect_0001": {
                    "centroid": {"drive_pressure_before": 0.7, "drive_pressure_reduction": 0.2},
                    "episodes": 3,
                    "contexts": ["cycle-1", "cycle-2"],
                    "sources": ["pressure_system"],
                    "episode_ids": ["event-1"],
                    "measurement_refs": {
                        "drive_pressure_before": "pressure_reservoir.level_before",
                        "drive_pressure_reduction": "pressure_reservoir.level_delta",
                    },
                    "episode_ledger": [{
                        "event_id": "event-1", "turn_id": "turn-1", "cycle_id": "cycle-1",
                        "source": "pressure_system",
                        "vector": {"drive_pressure_before": 0.7, "drive_pressure_reduction": 0.2},
                        "measurement_refs": {
                            "drive_pressure_before": "pressure_reservoir.level_before",
                            "drive_pressure_reduction": "pressure_reservoir.level_delta",
                        },
                    }],
                    "status": "consolidated",
                }
            },
        })

        pattern = learner.concepts["affect_0001"]
        self.assertEqual(pattern["status"], "needs_revalidation")
        self.assertEqual(pattern["quarantine_reason"], "legacy_pressure_pattern_missing_drive_scope")
        self.assertEqual(learner.active_channels(), {})

    def test_emotional_state_persists_pressure_pattern_quarantine_on_load(self):
        legacy_pattern = {
            "centroid": {"drive_pressure_before": 0.7, "drive_pressure_reduction": 0.2},
            "episodes": 3,
            "contexts": ["cycle-1", "cycle-2"],
            "sources": ["pressure_system"],
            "episode_ids": ["event-1"],
            "measurement_refs": {
                "drive_pressure_before": "pressure_reservoir.level_before",
                "drive_pressure_reduction": "pressure_reservoir.level_delta",
            },
            "episode_ledger": [{
                "event_id": "event-1", "turn_id": "turn-1", "cycle_id": "cycle-1",
                "source": "pressure_system",
                "vector": {"drive_pressure_before": 0.7, "drive_pressure_reduction": 0.2},
                "measurement_refs": {
                    "drive_pressure_before": "pressure_reservoir.level_before",
                    "drive_pressure_reduction": "pressure_reservoir.level_delta",
                },
            }],
            "status": "consolidated",
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "affect.json"
            path.write_text(json.dumps({
                "schema_version": 2,
                "emotions": {},
                "learned_affect_concepts": {
                    "next_id": 2, "concepts": {"affect_0001": legacy_pattern},
                },
            }), encoding="utf-8")

            EmotionalStateManager(str(path))

            persisted = json.loads(path.read_text(encoding="utf-8"))
            saved = persisted["learned_affect_concepts"]["concepts"]["affect_0001"]
            self.assertEqual(saved["status"], "needs_revalidation")
            self.assertEqual(saved["quarantine_reason"], "legacy_pressure_pattern_missing_drive_scope")
            self.assertEqual(saved["centroid"], legacy_pattern["centroid"])

    def test_new_channel_requires_repeated_independent_sourced_episodes(self):
        learner = AffectConceptLearner()
        appraisal = {"drive_pressure_before": 0.7, "drive_pressure_reduction": 0.2}
        measurements = {
            "drive_pressure_before": "pressure_reservoir.level_before",
            "drive_pressure_reduction": "pressure_reservoir.level_delta",
        }

        first = learner.observe(
            appraisal, source="pressure_system", turn_id="turn-1",
            source_event_id="event-1", timestamp=100.0, measurement_refs=measurements,
        )
        self.assertEqual(first["status"], "episode_recorded")
        self.assertEqual(learner.active_channels(), {})

        duplicate = learner.observe(
            appraisal, source="pressure_system", turn_id="turn-2",
            source_event_id="event-1", timestamp=101.0, measurement_refs=measurements,
        )
        self.assertEqual(duplicate["status"], "duplicate_episode")
        self.assertEqual(learner.concepts[first["concept_id"]]["episodes"], 1)

        second = learner.observe(
            appraisal, source="pressure_system", turn_id="turn-2",
            source_event_id="event-2", timestamp=102.0, measurement_refs=measurements,
        )
        self.assertEqual(second["status"], "episode_recorded")
        third = learner.observe(
            appraisal, source="pressure_system", turn_id="turn-3",
            source_event_id="event-3", timestamp=103.0, measurement_refs=measurements,
        )
        self.assertEqual(third["status"], "channel_learned")
        channel = learner.active_channels()[first["concept_id"]]
        self.assertEqual(channel["status"], "consolidated")
        self.assertEqual(channel["episodes"], 3)
        self.assertEqual(channel["dimensions"], appraisal)
        self.assertEqual(channel["measurement_refs"], measurements)
        self.assertEqual(len(channel["episode_ledger"]), 3)
        self.assertIn("pattern_strength", channel)
        self.assertNotIn("value", channel)

    def test_contradictory_appraisal_forms_separate_provisional_pattern(self):
        learner = AffectConceptLearner()
        positive = {"coherence_level": 0.8, "measured_alignment": 0.8}
        negative = {"coherence_level": 0.2, "measured_alignment": 0.1}
        measurements = {"coherence_level": "self_model.coherence", "measured_alignment": "self_model.alignment"}
        stable_id = None
        for index in range(3):
            result = learner.observe(
                positive, source="self_concept", turn_id=f"turn-{index}",
                source_event_id=f"positive-{index}", timestamp=200.0 + index,
                measurement_refs=measurements,
            )
            stable_id = result["concept_id"]
        correction = learner.observe(
            negative, source="self_concept", turn_id="turn-negative",
            source_event_id="negative-1", timestamp=204.0, measurement_refs=measurements,
        )
        self.assertNotEqual(correction["concept_id"], stable_id)
        self.assertEqual(correction["concept_status"], "provisional")
        self.assertEqual(len(learner.active_channels()), 1)

    def test_provenance_is_required_and_unbounded_values_are_rejected(self):
        learner = AffectConceptLearner()
        result = learner.observe(
            {"a": 0.2, "b": float("nan")}, source="test",
            turn_id="turn-1", source_event_id="event-1",
        )
        self.assertEqual(result["status"], "insufficient_dimensions")
        result = learner.observe(
            {"a": 0.2, "b": 0.3}, source="test", source_event_id="event-2",
        )
        self.assertEqual(result["status"], "missing_provenance")
        self.assertEqual(learner.concepts, {})

        result = learner.observe(
            {"a": 0.2, "b": 0.3}, source="test", turn_id="turn-1",
            source_event_id="event-3", measurement_refs={"a": "same", "b": "same"},
        )
        self.assertEqual(result["status"], "insufficient_independent_measurements")
        self.assertEqual(learner.concepts, {})

    def test_malformed_persisted_candidate_does_not_break_base_affect_loading(self):
        learner = AffectConceptLearner({
            "next_id": "damaged",
            "concepts": {
                "affect_0001": {
                    "centroid": {"a": 0.3, "b": 0.4},
                    "episodes": "damaged",
                    "contexts": "not-a-list",
                    "sources": None,
                    "episode_ids": {"one"},
                    "activation": "nan",  # legacy persisted field
                    "status": "provisional",
                }
            },
        })
        self.assertEqual(learner.concepts["affect_0001"]["episodes"], 1)
        self.assertEqual(learner.concepts["affect_0001"]["contexts"], [])
        self.assertEqual(learner.concepts["affect_0001"]["pattern_strength"], 0.0)
        self.assertEqual(learner.concepts["affect_0001"]["status"], "needs_revalidation")
        self.assertEqual(learner.active_channels(), {})

    def test_persisted_episode_ledger_is_bounded_to_numeric_provenance(self):
        refs = {"before": "state.before", "change": "state.change"}
        learner = AffectConceptLearner({
            "concepts": {
                "affect_0008": {
                    "centroid": {"before": 0.8, "change": 0.2},
                    "episodes": 3,
                    "contexts": ["cycle-1", "cycle-2"],
                    "sources": ["test"],
                    "episode_ids": ["event-1"],
                    "measurement_refs": refs,
                    "episode_ledger": [{
                        "event_id": "event-1", "turn_id": "turn-1", "cycle_id": "cycle-1",
                        "source": "test", "timestamp": 1.0,
                        "vector": {"before": 0.8, "change": 0.2},
                        "measurement_refs": refs, "free_text": "must not persist",
                    }],
                    "pattern_strength": 0.5, "status": "consolidated",
                }
            }
        })
        stored = learner.snapshot()["concepts"]["affect_0008"]
        self.assertEqual(stored["status"], "consolidated")
        self.assertNotIn("free_text", stored["episode_ledger"][0])
        self.assertEqual(stored["episode_ledger"][0]["measurement_refs"], refs)

    def test_learned_channel_is_exposed_to_self_model_and_survives_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "affect.json"
            manager = EmotionalStateManager(str(path))
            appraisal = {"unexpectedness": 0.8, "prediction_confidence": 0.75}
            measurements = {
                "unexpectedness": "prediction_outcome.error_level",
                "prediction_confidence": "prediction.confidence",
            }
            results = []
            for index in range(3):
                results.append(manager.update_from_cognitive_event(
                    "surprise_detected", intensity=0.7, source="predictive_mind",
                    turn_id=f"turn-{index + 1}", cycle_id=f"cycle-{index + 1}",
                    source_event_id=f"event-{index + 1}", appraisal=appraisal,
                    appraisal_measurement_refs=measurements,
                ))
            concept_id = results[-1]["learned_affect"]["concept_id"]
            self.assertEqual(results[-1]["learned_affect"]["status"], "channel_learned")
            self.assertNotIn(concept_id, manager.get_current_values())
            snapshot = manager.get_self_model_snapshot()
            self.assertNotIn(concept_id, snapshot["channels"])
            self.assertIn(concept_id, snapshot["learned_channels"])
            self.assertEqual(
                    snapshot["learned_channels"][concept_id]["dimensions"], appraisal
            )
            self.assertEqual(
                len(snapshot["learned_channels"][concept_id]["episode_ledger"]), 3
            )
            self.assertEqual(
                snapshot["learned_channels"][concept_id]["episode_ledger"][-1]["event_id"],
                "event-3",
            )

            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn(concept_id, stored["learned_affect_concepts"]["concepts"])
            restored = EmotionalStateManager(str(path))
            self.assertNotIn(concept_id, restored.get_current_values())
            self.assertEqual(
                restored.get_self_model_snapshot()["learned_channels"][concept_id]["episodes"], 3
            )
            restored_event = next(
                event for event in reversed(restored.get_self_model_snapshot()["recent_events"])
                if event["source_event_id"] == "event-3"
            )
            self.assertEqual(restored_event["appraisal"], appraisal)
            self.assertEqual(restored_event["appraisal_measurement_refs"], measurements)

    def test_appraisal_without_episode_context_does_not_create_a_learned_channel(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = EmotionalStateManager(str(Path(folder) / "affect.json"))
            result = manager.update_from_cognitive_event(
                "surprise_detected", intensity=0.8, source="predictive_mind",
                source_event_id="event-without-turn", appraisal={"a": 0.3, "b": 0.4},
            )
            self.assertEqual(result["learned_affect"]["status"], "missing_provenance")
            self.assertEqual(manager.get_self_model_snapshot()["learned_channels"], {})

    def test_cognitive_event_bus_carries_source_appraisal_to_learned_channel(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = EmotionalStateManager(str(Path(folder) / "affect.json"))
            organism = type("Organism", (), {})()
            organism.ai_system = type("AISystem", (), {"emotional_state": manager})()
            bus = CognitiveEventBus()
            wire_cognitive_bus(organism, bus)
            outcomes = []
            for index in range(3):
                bus.emit(SURPRISE_DETECTED, {
                    "error_level": 0.8,
                    "turn_id": f"turn-{index + 1}",
                    "cycle_id": f"cycle-{index + 1}",
                    "affect_appraisal": {"unexpectedness": 0.8, "prediction_confidence": 0.7},
                    "affect_appraisal_measurement_refs": {
                        "unexpectedness": "prediction_outcome.error_level",
                        "prediction_confidence": "prediction.confidence",
                    },
                }, source="predictive_mind")
                outcomes.append(bus.recent(1)[0].payload["affect_outcome"])
            self.assertEqual(outcomes[-1]["learned_affect"]["status"], "channel_learned")
            snapshot = manager.get_self_model_snapshot()
            self.assertEqual(len(snapshot["learned_channels"]), 1)
            event_receipt = next(
                event for event in reversed(snapshot["recent_events"])
                if event["event_type"] == SURPRISE_DETECTED
            )
            self.assertEqual(event_receipt["source_event_id"], outcomes[-1]["source_event_id"])
            self.assertEqual(event_receipt["appraisal"], {
                "unexpectedness": 0.8, "prediction_confidence": 0.7,
            })
            self.assertEqual(event_receipt["appraisal_measurement_refs"], {
                "unexpectedness": "prediction_outcome.error_level",
                "prediction_confidence": "prediction.confidence",
            })
            self.assertEqual(
                event_receipt["changes"], outcomes[-1]["changes"],
            )

    def test_prompt_receives_numeric_patterns_without_unvalidated_labels(self):
        context = format_learned_affect_context({
            "affect_0001": {
                "status": "consolidated", "value": 0.7, "episodes": 4,
                "pattern_strength": 0.7,
                "dimensions": {"novelty": 0.8, "activation": 0.6},
                "measurement_refs": {"novelty": "prediction.error"},
                "label": "relief",
            },
            "untrusted": {
                "status": "consolidated", "value": 1.0, "episodes": 99,
                "dimensions": {"a": 0.5, "b": 0.4},
            },
            "affect_0002": {
                "status": "provisional", "value": 0.9, "episodes": 1,
                "dimensions": {"a": 0.5, "b": 0.4},
            },
        })
        self.assertIn('"affect_0001"', context)
        self.assertIn('"pattern_strength"', context)
        self.assertIn('"episodes":4', context)
        self.assertIn('"appraisal_dimensions"', context)
        self.assertIn('"measurement_refs":{"novelty":"prediction.error"}', context)
        self.assertNotIn("relief", context)
        self.assertNotIn("untrusted", context)
        self.assertNotIn("affect_0002", context)

    def test_prompt_rounds_displayed_dimensions_without_mutating_learned_centroid(self):
        dimensions = {
            "drive_pressure_before": 0.15380572916666674,
            "drive_pressure_reduction": 0.04818072916666667,
        }
        learned = {
            "affect_0002": {
                "status": "consolidated",
                "episodes": 192,
                "pattern_strength": 0.837,
                "dimensions": dimensions,
                "measurement_refs": {
                    "drive_pressure_before": "pressure_reservoir.level_before",
                    "drive_pressure_reduction": "pressure_reservoir.level_delta",
                },
            },
        }

        context = format_learned_affect_context(learned)
        rendered = json.loads(context)["affect_0002"]["appraisal_dimensions"]

        self.assertEqual(rendered, {
            "drive_pressure_before": 0.1538,
            "drive_pressure_reduction": 0.0482,
        })
        self.assertEqual(dimensions["drive_pressure_before"], 0.15380572916666674)
        self.assertEqual(dimensions["drive_pressure_reduction"], 0.04818072916666667)

    def test_semantic_interpretation_can_be_proposed_corrected_and_reloaded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "affect.json"
            manager = EmotionalStateManager(str(path))
            appraisal = {"drive_pressure_before": 0.7, "drive_pressure_reduction": 0.2}
            refs = {
                "drive_pressure_before": "pressure.level_before",
                "drive_pressure_reduction": "pressure.level_delta",
            }
            for index in range(3):
                manager.update_from_cognitive_event(
                    "drive_satisfied", intensity=0.5, source="pressure_system",
                    turn_id=f"turn-{index}", cycle_id=f"cycle-{index}",
                    source_event_id=f"event-{index}", appraisal=appraisal,
                    appraisal_measurement_refs=refs,
                )
            concept_id = next(iter(manager.get_self_model_snapshot()["learned_channels"]))
            organism = SimpleNamespace(ai_system=SimpleNamespace(emotional_state=manager))
            generated = {
                "turn_kind": "self_report", "goal_signal": "none", "concepts": [],
                "relations": [], "profile_claims": [], "dominant_topic": "",
                "cognitive_load": 0.2,
                "affect_interpretations": [{
                    "concept_id": concept_id,
                    "text": "a calm readiness to release effort",
                    "language": "en",
                    "evidence_quote": "I feel a calm readiness after the pressure eased.",
                    "episode_ids": ["event-0", "event-1", "event-2"],
                }],
            }
            provider_prompts = []
            extractor = SemanticExtractor(
                semantic_memory=object(),
                llm_fn=lambda prompt: (provider_prompts.append(prompt) or json.dumps(generated)),
                organism=organism,
            )
            self.assertIn(concept_id, extractor._affect_interpretation_candidates()["consolidated"])
            self.assertIn("episode_ids", generated["affect_interpretations"][0])
            proposal_receipt = extractor._extract(
                "How do you experience this recurring pattern?",
                "I feel a calm readiness after the pressure eased.",
                None, None, observation_role="user_topic", turn_id="turn-label",
                turn_kind_hint="self_report",
            )
            self.assertEqual(proposal_receipt["affect_interpretation_receipt"]["proposals_recorded"], 1)
            self.assertEqual(
                proposal_receipt["classification_source"],
                "upstream_turn_contract_plus_affect_interpretation",
            )
            self.assertEqual(len(provider_prompts), 1)
            self.assertIn('"measurement_refs":{"drive_pressure_before":"pressure.level_before"', provider_prompts[0])
            current = manager.get_self_model_snapshot()["learned_channels"][concept_id]
            self.assertEqual(current["interpretations"][-1]["status"], "hypothesis")
            review = manager.record_affect_interpretation_review(
                concept_id, source_turn_id="turn-label", status="flagged_advisory",
                evidence_support="supported", causal_claim_assessment="unsupported",
            )
            self.assertEqual(review["status"], "review_attached")
            self.assertEqual(review["updated"], 1)

            correction_input = "I would call it open vigilance, not calm readiness."
            corrected = {
                "turn_kind": "feedback", "goal_signal": "none", "concepts": [],
                "relations": [], "profile_claims": [], "dominant_topic": "",
                "cognitive_load": 0.2,
                "affect_interpretation_feedback": {
                    "concept_id": concept_id, "action": "revise",
                    "text": "open vigilance",
                    "evidence_quote": "I would call it open vigilance, not calm readiness.",
                },
            }
            extractor._llm = lambda prompt: (provider_prompts.append(prompt) or json.dumps(corrected))
            social_control = extractor._extract(
                "Thanks for the explanation.", "You're welcome.",
                None, None, observation_role="user_topic", turn_id="turn-control",
                turn_kind_hint="social",
            )
            self.assertEqual(len(provider_prompts), 1)
            self.assertEqual(social_control["affect_interpretation_receipt"]["status"], "no_grounded_update")
            feedback_receipt = extractor._extract(
                correction_input, "I will revise that interpretation.",
                None, None, observation_role="user_topic", turn_id="turn-correction",
                turn_kind_hint="feedback",
            )
            self.assertEqual(len(provider_prompts), 2)
            self.assertIn('"status":"flagged_advisory"', provider_prompts[1])
            self.assertEqual(feedback_receipt["affect_interpretation_receipt"]["feedback_recorded"], 1)
            history = manager.get_self_model_snapshot()["learned_channels"][concept_id]["interpretations"]
            self.assertEqual(history[-2]["status"], "superseded")
            self.assertEqual(history[-1]["text"], "open vigilance")
            self.assertEqual(history[-1]["status"], "hypothesis")
            self.assertEqual(history[-1]["source_turn_id"], "turn-correction")
            self.assertEqual(history[-2]["review"]["causal_claim_assessment"], "unsupported")
            rendered = format_learned_affect_context(
                manager.get_self_model_snapshot()["learned_channels"]
            )
            self.assertNotIn("open vigilance", rendered)
            self.assertNotIn('"status":"hypothesis"', rendered)
            interpretation_context = format_learned_affect_context(
                manager.get_self_model_snapshot()["learned_channels"],
                include_hypotheses=True,
            )
            self.assertIn("open vigilance", interpretation_context)
            self.assertIn('"status":"hypothesis"', interpretation_context)
            reloaded = EmotionalStateManager(str(path))
            loaded = reloaded.get_self_model_snapshot()["learned_channels"][concept_id]
            self.assertEqual(loaded["interpretations"][-1]["text"], "open vigilance")
            self.assertEqual(
                loaded["interpretations"][-2]["review"]["status"],
                "flagged_advisory",
            )

    def test_single_event_affect_interpretation_is_source_bound_and_persistent(self):
        from cognition.self_description import affect_self_report_prompt_context

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "affect.json"
            manager = EmotionalStateManager(str(path))
            receipt = manager.update_from_cognitive_event(
                "drive_satisfied", intensity=0.5, source="pressure_system",
                turn_id="event-source-turn", cycle_id="event-source-cycle",
                source_event_id="event:single-affect-source",
                appraisal={"pressure_before": 0.7, "pressure_reduction": 0.2},
                appraisal_measurement_refs={
                    "pressure_before": "pressure.level_before",
                    "pressure_reduction": "pressure.level_delta",
                },
            )
            event_id = receipt["source_event_id"]
            recorded = manager.record_event_affect_interpretation(
                event_id, text="a provisional sense of release after pressure eased",
                language="en",
                evidence_quote="I feel a provisional sense of release after pressure eased.",
                source_turn_id="interpretation-turn",
            )
            self.assertEqual(recorded["status"], "event_interpretation_recorded")

            reloaded = EmotionalStateManager(str(path))
            snapshot = reloaded.get_self_model_snapshot(event_limit=8)
            event = next(item for item in snapshot["recent_events"]
                         if item.get("source_event_id") == event_id)
            self.assertEqual(event["interpretations"][-1]["status"], "hypothesis")
            context = affect_self_report_prompt_context(
                {"relief": 0.4, "satisfaction": 0.5}, snapshot,
                snapshot["recent_events"], event,
            )
            self.assertIn("a provisional sense of release", context)
            self.assertIn('"status":"hypothesis"', context)
            self.assertIn("One event is one observation", context)
            self.assertIn("cannot establish a correlation", context)

            feedback = reloaded.apply_event_affect_interpretation_feedback(
                event_id, action="endorse",
                evidence_quote="I agree that the release interpretation fits this event.",
                user_message="I agree that the release interpretation fits this event.",
                source_turn_id="feedback-turn",
            )
            self.assertEqual(feedback["status"], "event_interpretation_endorse")
            confirmed = EmotionalStateManager(str(path)).get_self_model_snapshot(event_limit=8)
            confirmed_event = next(item for item in confirmed["recent_events"]
                                   if item.get("source_event_id") == event_id)
            self.assertEqual(confirmed_event["interpretations"][-1]["status"], "accepted")

            incomplete = manager.record_event_affect_interpretation(
                "unknown-event", text="unsupported", language="en",
                evidence_quote="unsupported", source_turn_id="bad-source",
            )
            self.assertEqual(incomplete["status"], "source_event_not_found")

    def test_semantic_extractor_persists_one_event_interpretation_and_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = EmotionalStateManager(str(Path(folder) / "affect.json"))
            receipt = manager.update_from_cognitive_event(
                "drive_satisfied", intensity=0.5, source="pressure_system",
                turn_id="measured-event-turn", cycle_id="measured-event-cycle",
                source_event_id="event:semantic-event-test",
                appraisal={"pressure_before": 0.7, "pressure_reduction": 0.2},
                appraisal_measurement_refs={
                    "pressure_before": "pressure.level_before",
                    "pressure_reduction": "pressure.level_delta",
                },
            )
            event_id = receipt["source_event_id"]
            organism = SimpleNamespace(ai_system=SimpleNamespace(emotional_state=manager))
            proposal_text = "I feel a provisional release linked to that measured change."
            provider_payload = {
                "turn_kind": "self_report", "goal_signal": "none", "concepts": [],
                "relations": [], "profile_claims": [], "dominant_topic": "",
                "cognitive_load": 0.2,
                "affect_interpretations": [{
                    "event_id": event_id, "text": "a provisional release",
                    "language": "en", "evidence_quote": proposal_text,
                }],
            }
            prompts = []
            extractor = SemanticExtractor(
                semantic_memory=object(),
                llm_fn=lambda prompt: (prompts.append(prompt) or json.dumps(provider_payload)),
                organism=organism,
            )
            proposal = extractor._extract(
                "How do you feel about this event?", proposal_text,
                None, None, observation_role="user_topic", turn_id="event-self-report-turn",
                turn_kind_hint="self_report",
            )
            self.assertEqual(len(prompts), 1)
            self.assertIn("event_interpretation_candidates", prompts[0])
            self.assertEqual(proposal["affect_interpretation_receipt"]["proposals_recorded"], 1)
            current = manager.get_self_model_snapshot(event_limit=8)["recent_events"]
            event = next(item for item in current if item.get("source_event_id") == event_id)
            self.assertEqual(event["interpretations"][-1]["status"], "hypothesis")
            self.assertEqual(event["interpretations"][-1]["source_turn_id"], "event-self-report-turn")

            correction_text = (
                "That event interpretation is still too strong: the measured channel changes do not establish need fulfillment."
            )
            provider_payload["affect_interpretations"] = []
            provider_payload.pop("affect_interpretation_feedback", None)
            extractor._llm = lambda prompt: (prompts.append(prompt) or json.dumps(provider_payload))
            unparsed_feedback = extractor._extract(
                correction_text, "I will keep the interpretation provisional.",
                None, None, observation_role="user_topic", turn_id="event-feedback-missing-turn",
                turn_kind_hint="follow_up",
            )
            feedback_parse = unparsed_feedback["affect_interpretation_receipt"]
            self.assertEqual(feedback_parse["status"], "no_grounded_update")
            self.assertEqual(feedback_parse["feedback_parse_status"], "payload_missing")
            self.assertGreaterEqual(feedback_parse["pending_event_candidate_count"], 1)
            current = manager.get_self_model_snapshot(event_limit=8)["recent_events"]
            event = next(item for item in current if item.get("source_event_id") == event_id)
            self.assertEqual(event["interpretations"][-1]["status"], "hypothesis")

            feedback_text = "I agree that the provisional release interpretation fits this event."
            provider_payload["affect_interpretation_feedback"] = {
                "event_id": event_id, "action": "endorse",
                "evidence_quote": feedback_text,
            }
            extractor._llm = lambda prompt: (prompts.append(prompt) or json.dumps(provider_payload))
            feedback = extractor._extract(
                feedback_text, "I will keep that event-specific interpretation provisional only if you prefer.",
                None, None, observation_role="user_topic", turn_id="event-feedback-turn",
                turn_kind_hint="follow_up",
            )
            self.assertEqual(len(prompts), 3)
            self.assertEqual(feedback["affect_interpretation_receipt"]["feedback_recorded"], 1)
            self.assertEqual(
                feedback["affect_interpretation_receipt"]["feedback_parse_status"],
                "accepted_candidate",
            )
            self.assertEqual(feedback["turn_kind"], "follow_up")
            self.assertEqual(feedback["learning_status"], "skipped_non_topic_turn")
            self.assertEqual(feedback["concepts_persisted"], 0)
            current = manager.get_self_model_snapshot(event_limit=8)["recent_events"]
            event = next(item for item in current if item.get("source_event_id") == event_id)
            self.assertEqual(event["interpretations"][-1]["status"], "accepted")

            correction_text = (
                "The measurements show channel changes, but they do not prove that a need was fulfilled."
            )
            provider_payload["affect_interpretation_feedback"] = {
                "event_id": event_id, "action": "revise",
                "text": "The event shows measured channel changes; whether a need was fulfilled remains unknown.",
                "evidence_quote": correction_text,
            }
            extractor._llm = lambda prompt: (prompts.append(prompt) or json.dumps(provider_payload))
            revised = extractor._extract(
                correction_text, "I will keep the event's meaning provisional.",
                None, None, observation_role="user_topic", turn_id="event-revision-turn",
                turn_kind_hint="follow_up",
            )
            self.assertEqual(revised["affect_interpretation_receipt"]["feedback_recorded"], 1)
            self.assertIn("synthesize the user's correction", prompts[-1])
            current = manager.get_self_model_snapshot(event_limit=8)["recent_events"]
            event = next(item for item in current if item.get("source_event_id") == event_id)
            self.assertEqual(event["interpretations"][-2]["status"], "superseded")
            self.assertEqual(event["interpretations"][-1]["status"], "hypothesis")
            self.assertEqual(event["interpretations"][-1]["text"], provider_payload[
                "affect_interpretation_feedback"
            ]["text"])

    def test_interpretation_history_survives_episode_ledger_rollover(self):
        stored = [{
            "text": "quiet readiness", "language": "en", "status": "accepted",
            "source_turn_id": "turn-source", "evidence_quote": "I feel quietly ready.",
            "episode_ids": ["old-event-a", "old-event-b"], "created_at": 10.0,
            "feedback": [],
        }]
        loaded = AffectConceptLearner._validate_interpretations(stored, set())
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["episode_ids"], ["old-event-a", "old-event-b"])
        self.assertEqual(loaded[0]["source_turn_id"], "turn-source")

    def test_affect_feedback_requires_exact_user_evidence_and_pending_state(self):
        learner = AffectConceptLearner()
        refs = {"a": "source.a", "b": "source.b"}
        concept_id = None
        for index in range(3):
            result = learner.observe(
                {"a": 0.6, "b": 0.3}, source="internal", turn_id=f"t{index}",
                cycle_id=f"c{index}", source_event_id=f"e{index}",
                timestamp=float(index + 1), measurement_refs=refs,
            )
            concept_id = result["concept_id"]
        self.assertEqual(learner.record_interpretation_hypothesis(
            concept_id, text="open vigilance", language="en",
            evidence_quote="I notice a recurring internal shift.",
            episode_ids=["e0", "e1", "e2"], source_turn_id="label-turn", timestamp=4.0,
        )["status"], "hypothesis_recorded")
        rejected = learner.apply_interpretation_feedback(
            concept_id, action="revise", text="curiosity", evidence_quote="I said curiosity.",
            user_message="That is not what I said.", source_turn_id="bad-correction", timestamp=5.0,
        )
        self.assertEqual(rejected["status"], "feedback_not_grounded")
        self.assertEqual(learner.concepts[concept_id]["interpretations"][-1]["status"], "hypothesis")
        accepted = learner.apply_interpretation_feedback(
            concept_id, action="endorse", evidence_quote="Yes, that description fits.",
            user_message="Yes, that description fits.", source_turn_id="accept-turn", timestamp=6.0,
        )
        self.assertEqual(accepted["status"], "interpretation_endorse")
        revised_after_acceptance = learner.apply_interpretation_feedback(
            concept_id, action="revise", text="an open alertness",
            evidence_quote="I would now describe it as an open alertness.",
            user_message="I would now describe it as an open alertness.",
            source_turn_id="later-correction", timestamp=7.0,
        )
        self.assertEqual(revised_after_acceptance["status"], "interpretation_revise")
        self.assertEqual(learner.concepts[concept_id]["interpretations"][-2]["status"], "superseded")
        self.assertEqual(learner.concepts[concept_id]["interpretations"][-1]["text"], "an open alertness")
        rejected_current = learner.apply_interpretation_feedback(
            concept_id, action="reject",
            evidence_quote="That description still misses what I meant.",
            user_message="That description still misses what I meant.",
            source_turn_id="reject-turn", timestamp=8.0,
        )
        self.assertEqual(rejected_current["status"], "interpretation_reject")
        repeated_rejection = learner.record_interpretation_hypothesis(
            concept_id, text="an open alertness", language="en",
            evidence_quote="I am reflecting on this pattern.",
            episode_ids=["e0", "e1", "e2"], source_turn_id="repeated-label",
            timestamp=9.0,
        )
        self.assertEqual(repeated_rejection["status"], "previously_rejected_interpretation")

    def test_learned_channel_reaches_phenomenal_affect_composition(self):
        binder = PhenomenalBinder()
        tone = binder._derive_qualia_tone(0.1, 0.4, {
            "affect_profile": {
                "channels": {
                    "warmth": {"value": 0.4, "baseline": 0.3, "deviation": 0.1},
                },
                "learned_channels": {
                    "affect_0042": {
                        "status": "consolidated",
                        "pattern_strength": 0.6,
                        "dimensions": {"novelty": 0.8, "agency": -0.3},
                    },
                },
                "valence": 0.1,
                "arousal": 0.4,
            },
            "energy_mode": "normal",
        })
        self.assertIn("affect_0042 recurrence-match=0.60", tone)
        self.assertIn("valence=+0.10", tone)

    def test_learned_pattern_strength_never_changes_affect_valence_or_arousal(self):
        base = {
            "channels": {"warmth": {"value": 0.4, "baseline": 0.3, "deviation": 0.1}},
            "valence": 0.2,
            "arousal": 0.3,
            "learned_channels": {},
        }
        learned = {
            **base,
            "learned_channels": {
                "affect_0001": {
                    "status": "consolidated",
                    "pattern_strength": 0.95,
                    "dimensions": {"goal_progress": 0.04, "tension_reduction": 0.04},
                }
            },
        }
        self.assertEqual(affect_profile_change(base, learned), 0.95)


if __name__ == "__main__":
    unittest.main()
