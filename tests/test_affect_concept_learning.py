"""Behavioral tests for evidence-based expansion of modeled affect channels."""
import json
import tempfile
import unittest
from pathlib import Path

from cognition.affect_concept_learning import (
    AffectConceptLearner,
    format_learned_affect_context,
)
from cognition.affect_composition import affect_profile_change
from cognition.emotional_state import EmotionalStateManager
from cognition.phenomenal_binder import PhenomenalBinder
from cognition.pressure_system import PressureSystem
from core.cognitive_event_bus import CognitiveEventBus, SURPRISE_DETECTED, wire_cognitive_bus


class AffectConceptLearningTests(unittest.TestCase):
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
            pressure.satiate("social", amount=0.2, turn_id="turn-pressure", cycle_id="cycle-1")

        event_type, payload, _source = organism.event_bus.events[0]
        appraisal = payload["affect_appraisal"]
        refs = payload["affect_appraisal_measurement_refs"]
        self.assertEqual(event_type, "drive_satisfied")
        self.assertEqual(set(appraisal), set(refs))
        self.assertEqual(len(set(refs.values())), 2)
        self.assertEqual(appraisal["drive_pressure_before"], payload["before"])
        self.assertEqual(appraisal["drive_pressure_reduction"], payload["amount"])
        self.assertNotEqual(appraisal["drive_pressure_before"], appraisal["drive_pressure_reduction"])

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
            self.assertEqual(len(manager.get_self_model_snapshot()["learned_channels"]), 1)

    def test_prompt_receives_numeric_patterns_without_unvalidated_labels(self):
        context = format_learned_affect_context({
            "affect_0001": {
                "status": "consolidated", "value": 0.7, "episodes": 4,
                "pattern_strength": 0.7,
                "dimensions": {"novelty": 0.8, "activation": 0.6},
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
        self.assertNotIn("relief", context)
        self.assertNotIn("untrusted", context)
        self.assertNotIn("affect_0002", context)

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
