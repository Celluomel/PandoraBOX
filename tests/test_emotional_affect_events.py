"""Tests for affect being caused by cognitive appraisals and reaching thought output."""
import tempfile
import json
import unittest
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

# Load the focused modules by file path so this unit test does not replace the
# process-wide cognition/core packages and alter later integration-test imports.
ROOT = Path(__file__).resolve().parents[1]


def _load_focused_module(alias, relative_path):
    spec = importlib.util.spec_from_file_location(alias, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


_emotional_state_module = _load_focused_module(
    "_lumina_test_emotional_state", "cognition/emotional_state.py",
)
EmotionalStateManager = _emotional_state_module.EmotionalStateManager
affect_self_report_context = _load_focused_module(
    "_lumina_test_self_description", "cognition/self_description.py",
).affect_self_report_context
ThoughtStream = _load_focused_module(
    "_lumina_test_thought_stream", "cognition/thought_stream.py",
).ThoughtStream
_event_bus = _load_focused_module(
    "_lumina_test_cognitive_event_bus", "core/cognitive_event_bus.py",
)
CognitiveEventBus = _event_bus.CognitiveEventBus
CONTRADICTION_DETECTED = _event_bus.CONTRADICTION_DETECTED
DRIVE_SATISFIED = _event_bus.DRIVE_SATISFIED
TENSION_RELEASED = _event_bus.TENSION_RELEASED
IDENTITY_AFFIRMED = _event_bus.IDENTITY_AFFIRMED
wire_cognitive_bus = _event_bus.wire_cognitive_bus


class EmotionalAffectEventTests(unittest.TestCase):
    def make_state(self, folder):
        return EmotionalStateManager(str(Path(folder) / "emotion.json"))

    def test_valence_arousal_projection_preserves_neutral_point_and_small_signal(self):
        baselines = dict(_emotional_state_module.EMOTION_DEFAULT_BASELINES)
        neutral = EmotionalStateManager.calculate_valence_arousal(baselines, baselines)
        self.assertEqual(neutral, (0.0, 0.4))

        epsilon = 0.01
        slightly_warm = dict(baselines)
        slightly_warm["warmth"] += epsilon
        valence, _ = EmotionalStateManager.calculate_valence_arousal(
            slightly_warm, baselines,
        )
        self.assertAlmostEqual(valence, 0.018, places=3)

        slightly_activated = dict(baselines)
        slightly_activated["surprise"] += epsilon
        _, arousal = EmotionalStateManager.calculate_valence_arousal(
            slightly_activated, baselines,
        )
        self.assertAlmostEqual(arousal, 0.404, places=3)

    def test_valence_arousal_projection_keeps_strong_states_distinguishable(self):
        baselines = dict(_emotional_state_module.EMOTION_DEFAULT_BASELINES)
        moderate = dict(baselines)
        strong = dict(baselines)
        moderate["warmth"] += 0.3
        strong["warmth"] += 0.6
        moderate_valence, _ = EmotionalStateManager.calculate_valence_arousal(
            moderate, baselines,
        )
        strong_valence, _ = EmotionalStateManager.calculate_valence_arousal(
            strong, baselines,
        )
        self.assertGreater(strong_valence, moderate_valence)
        self.assertLess(strong_valence, 1.0)

        activated = {name: baseline + 0.4 for name, baseline in baselines.items()}
        _, strong_arousal = EmotionalStateManager.calculate_valence_arousal(
            activated, baselines,
        )
        self.assertGreater(strong_arousal, 0.9)
        self.assertLess(strong_arousal, 1.0)

    def test_cognitive_event_changes_blended_emotions_and_records_cause(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            before = state.get_current_values()
            receipt = state.update_from_cognitive_event(
                CONTRADICTION_DETECTED, intensity=0.8, source="audit_test"
            )
            after = state.get_current_values()

            self.assertEqual(receipt["status"], "applied")
            self.assertGreater(after["anxiety"], before["anxiety"])
            self.assertGreater(after["frustration"], before["frustration"])
            self.assertGreater(after["curiosity"], before["curiosity"])
            self.assertIn("contradiction detected", state.get_state_description())
            self.assertEqual(state.get_recent_affect_events(1)[0]["source"], "audit_test")

    def test_channel_update_receipt_is_distinct_from_decay_clock_and_survives_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            with patch.object(_emotional_state_module.time, "time", return_value=1_000_000.0):
                state.update_from_cognitive_event(
                    "identity_threatened", intensity=0.7, source="self_model",
                    turn_id="cause-turn", cycle_id="cause-cycle",
                    source_event_id="cause-event",
                )
            caused = state.get_channel_provenance()["anxiety"]
            self.assertEqual(caused["last_change_ts"], 1_000_000.0)
            self.assertEqual(caused["last_change_event_type"], "identity_threatened")
            self.assertEqual(caused["last_change_source"], "self_model")
            self.assertEqual(caused["last_change_turn_id"], "cause-turn")
            self.assertEqual(caused["last_change_cycle_id"], "cause-cycle")
            self.assertEqual(caused["last_change_event_id"], "cause-event")
            self.assertEqual(caused["last_change_status"], "recorded")
            snapshot_receipt = state.get_self_model_snapshot()["channels"]["anxiety"]["update_receipt"]
            self.assertEqual(snapshot_receipt["event_id"], "cause-event")
            self.assertEqual(snapshot_receipt["event_type"], "identity_threatened")

            with patch.object(_emotional_state_module.time, "time", return_value=1_003_600.0):
                state.apply_time_decay()
            decayed = state.get_channel_provenance()["anxiety"]
            self.assertGreater(decayed["last_value_or_decay_update_ts"], decayed["last_change_ts"])
            self.assertEqual(decayed["last_change_ts"], 1_000_000.0)

            restored = self.make_state(folder)
            restored_cause = restored.get_channel_provenance()["anxiety"]
            self.assertEqual(restored_cause["last_change_ts"], 1_000_000.0)
            self.assertEqual(restored_cause["last_change_event_id"], "cause-event")

    def test_homeostatic_regulation_records_its_mechanism_and_event_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.emotions["satisfaction"].value = 0.9

            state.regulate()

            event = state.get_recent_affect_events(20)[-1]
            self.assertEqual(event["event_type"], "affect_regulation")
            self.assertEqual(event["source"], "emotional_state_regulator")
            self.assertTrue(event["source_event_id"].startswith("affect-regulation:"))
            self.assertEqual(event["cause_context"], {
                "reason": "baseline_deviation",
                "mechanism": "move_toward_baseline",
                "strong_threshold": "0.3",
                "strong_fraction": "0.15",
                "moderate_threshold": "0.15",
                "moderate_fraction": "0.05",
            })

            receipt = state.get_self_model_snapshot()["channels"]["satisfaction"]["update_receipt"]
            self.assertEqual(receipt["event_id"], event["source_event_id"])
            self.assertEqual(receipt["cause_context"], event["cause_context"])

            restored = self.make_state(folder)
            restored_receipt = restored.get_self_model_snapshot()["channels"]["satisfaction"]["update_receipt"]
            self.assertEqual(restored_receipt["event_id"], event["source_event_id"])
            self.assertEqual(restored_receipt["cause_context"], event["cause_context"])

    def test_schema_four_migrates_existing_regulation_cause_and_channel_link(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            path.write_text(json.dumps({
                "schema_version": 4,
                "emotions": {
                    "satisfaction": {
                        "value": 0.8, "baseline": 0.3,
                        "last_updated_ts": 500.0,
                        "last_change_ts": 500.0,
                        "last_change_event_type": "affect_regulation",
                        "last_change_source": "emotional_state_regulator",
                        "last_change_turn_id": None,
                        "last_change_cycle_id": None,
                        "last_change_event_id": None,
                        "last_change_status": "recorded",
                    },
                },
                "recent_affect_events": [{
                    "timestamp": 500.0,
                    "event_type": "affect_regulation",
                    "source": "emotional_state_regulator",
                    "intensity": 1.0,
                    "changes": {"satisfaction": -0.05},
                    "baseline_changes": {},
                    "cause_context": {},
                    "turn_id": None,
                    "cycle_id": None,
                    "source_event_id": None,
                }],
            }), encoding="utf-8")

            state = EmotionalStateManager(str(path))
            receipt = state.get_self_model_snapshot()["channels"]["satisfaction"]["update_receipt"]
            event = next(
                candidate for candidate in state.get_recent_affect_events(20)
                if candidate.get("event_type") == "affect_regulation"
                and candidate.get("source_event_id") == receipt["event_id"]
            )
            expected_context = {
                "reason": "baseline_deviation",
                "mechanism": "move_toward_baseline",
                "strong_threshold": "0.3",
                "strong_fraction": "0.15",
                "moderate_threshold": "0.15",
                "moderate_fraction": "0.05",
            }
            self.assertEqual(receipt["event_id"], event["source_event_id"])
            self.assertTrue(receipt["event_id"].startswith("affect-regulation:"))
            self.assertEqual(receipt["cause_context"], expected_context)
            self.assertEqual(event["cause_context"], expected_context)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8"))["schema_version"],
                _emotional_state_module.EMOTIONAL_STATE_SCHEMA_VERSION,
            )

    def test_schema_four_does_not_guess_between_ambiguous_regulation_events(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            base_event = {
                "timestamp": 500.0,
                "event_type": "affect_regulation",
                "source": "emotional_state_regulator",
                "intensity": 1.0,
                "changes": {"satisfaction": -0.05},
                "baseline_changes": {},
                "cause_context": {},
                "turn_id": None,
                "cycle_id": None,
            }
            path.write_text(json.dumps({
                "schema_version": 4,
                "emotions": {
                    "satisfaction": {
                        "value": 0.8, "baseline": 0.3,
                        "last_updated_ts": 500.0,
                        "last_change_ts": 500.0,
                        "last_change_event_type": "affect_regulation",
                        "last_change_source": "emotional_state_regulator",
                        "last_change_turn_id": None,
                        "last_change_cycle_id": None,
                        "last_change_event_id": None,
                        "last_change_status": "recorded",
                    },
                },
                "recent_affect_events": [
                    {**base_event, "source_event_id": None},
                    {**base_event, "source_event_id": None},
                ],
            }), encoding="utf-8")

            state = EmotionalStateManager(str(path))
            receipt = state.get_channel_provenance()["satisfaction"]
            matching_events = [
                event for event in state.get_recent_affect_events(20)
                if event.get("event_type") == "affect_regulation"
            ]
            self.assertEqual(len(matching_events), 2)
            self.assertIsNone(receipt["last_change_event_id"])
            self.assertEqual(receipt["last_change_status"], "legacy_unattributed")
            self.assertTrue(all(event["source_event_id"] for event in matching_events))

    def test_schema_two_backfills_only_from_retained_causal_events(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            path.write_text(json.dumps({
                "schema_version": 2,
                "emotions": {
                    "satisfaction": {
                        "value": 0.75, "baseline": 0.30,
                        "last_updated_ts": 500.0,
                    },
                },
                "recent_affect_events": [
                    {
                        "timestamp": 400.0, "event_type": "drive_satisfied",
                        "source": "pressure_system", "turn_id": "", "cycle_id": "cycle-4",
                        "source_event_id": "drive-event-4",
                        "changes": {"satisfaction": 0.04}, "baseline_changes": {},
                    },
                    {
                        "timestamp": 500.0, "event_type": "time_decay",
                        "source": "elapsed_time", "changes": {"satisfaction": -0.01},
                    },
                ],
            }))

            state = EmotionalStateManager(str(path))
            provenance = state.get_channel_provenance()["satisfaction"]
            self.assertAlmostEqual(provenance["value"], 0.75)
            self.assertEqual(provenance["last_change_ts"], 400.0)
            self.assertEqual(provenance["last_change_event_type"], "drive_satisfied")
            self.assertEqual(provenance["last_change_source"], "pressure_system")
            self.assertEqual(provenance["last_change_cycle_id"], "cycle-4")
            self.assertEqual(provenance["last_change_event_id"], "drive-event-4")
            self.assertEqual(provenance["last_change_status"], "legacy_backfilled")
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["schema_version"], _emotional_state_module.EMOTIONAL_STATE_SCHEMA_VERSION)

    def test_schema_three_cause_receipt_migrates_without_relabeling_it_as_cause(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            path.write_text(json.dumps({
                "schema_version": 3,
                "emotions": {
                    "satisfaction": {
                        "value": 0.74, "baseline": 0.46,
                        "last_updated_ts": 900.0,
                        "last_cause_ts": 800.0,
                        "last_cause_event_type": "drive_satisfied",
                        "last_cause_source": "pressure_system",
                        "last_cause_turn_id": "",
                        "last_cause_cycle_id": "sleep_690",
                        "last_cause_event_id": "event:abc123",
                        "last_cause_status": "recorded",
                    },
                },
                "recent_affect_events": [],
            }))

            state = EmotionalStateManager(str(path))
            receipt = state.get_channel_provenance()["satisfaction"]
            self.assertAlmostEqual(receipt["value"], 0.74)
            self.assertAlmostEqual(receipt["baseline"], 0.46)
            self.assertEqual(receipt["last_change_ts"], 800.0)
            self.assertEqual(receipt["last_change_event_type"], "drive_satisfied")
            self.assertEqual(receipt["last_change_source"], "pressure_system")
            self.assertEqual(receipt["last_change_cycle_id"], "sleep_690")
            self.assertEqual(receipt["last_change_event_id"], "event:abc123")
            self.assertEqual(receipt["last_change_status"], "recorded")
            migrated = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["schema_version"], _emotional_state_module.EMOTIONAL_STATE_SCHEMA_VERSION)
            self.assertNotIn("last_cause_ts", migrated["emotions"]["satisfaction"])

    def test_schema_three_baseline_only_marker_does_not_hide_unattributed_deviation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            path.write_text(json.dumps({
                "schema_version": 3,
                "emotions": {
                    "warmth": {
                        "value": 0.62, "baseline": 0.49,
                        "last_updated_ts": 900.0,
                        "last_change_ts": None,
                        "last_change_event_type": None,
                        "last_change_source": None,
                        "last_change_turn_id": None,
                        "last_change_cycle_id": None,
                        "last_change_event_id": None,
                        "last_change_status": "baseline_only",
                    },
                },
                "recent_affect_events": [],
            }))

            state = EmotionalStateManager(str(path))
            receipt = state.get_channel_provenance()["warmth"]
            self.assertAlmostEqual(receipt["value"], 0.62)
            self.assertAlmostEqual(receipt["baseline"], 0.49)
            self.assertIsNone(receipt["last_change_ts"])
            self.assertEqual(receipt["last_change_status"], "legacy_unattributed")
            self.assertIsNone(receipt["last_change_source"])
            migrated = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["schema_version"], _emotional_state_module.EMOTIONAL_STATE_SCHEMA_VERSION)
            self.assertEqual(
                migrated["emotions"]["warmth"]["last_change_status"],
                "legacy_unattributed",
            )

    def test_passive_decay_is_not_reported_as_the_latest_affect_event(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.update_from_cognitive_event(
                "surprise_detected", intensity=0.8, source="measured_prediction_error",
                turn_id="affect-description-turn", source_event_id="prediction-event-7",
            )
            for emotion in state.emotions.values():
                emotion.last_updated_ts -= 600.0

            state.get_current_values()
            self.assertEqual(state.get_recent_affect_events(1)[0]["event_type"], "time_decay")
            description = state.get_state_description()
            self.assertIn("surprise detected", description)
            self.assertNotIn("time decay", description)

    def test_slow_mood_divergence_does_not_invent_external_history(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state._mood_valence = -1.0
            negative_gap = state.get_state_description().casefold()
            state._mood_valence = 1.0
            positive_gap = state.get_state_description().casefold()

        self.assertNotIn("harder stretch", negative_gap)
        self.assertNotIn("things have been good", positive_gap)
        self.assertNotIn("lately", negative_gap)
        self.assertNotIn("lately", positive_gap)

    def test_unknown_event_does_not_mutate_affect(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            before = state.get_current_values()
            receipt = state.update_from_cognitive_event("unmapped", intensity=1.0)
            self.assertEqual(receipt["status"], "unmapped_event")
            self.assertEqual(state.get_current_values(), before)
            self.assertEqual(state.get_recent_affect_events(), [])

    def test_personality_changes_neutral_baselines_without_pinning_them_high(self):
        personality = NS(to_dict=lambda: {
            "curiosity": 0.64, "creativity": 0.57, "confidence": 0.52,
            "empathy_emotional": 0.78, "empathy": 0.63, "pragmatism": 0.59,
        })
        with tempfile.TemporaryDirectory() as folder:
            state = EmotionalStateManager(str(Path(folder) / "emotion.json"), personality)
            self.assertGreater(state.emotions["curiosity"].baseline, 0.30)
            self.assertLess(state.emotions["curiosity"].baseline, 0.60)
            self.assertLess(state.emotions["warmth"].baseline, 0.60)
            self.assertLess(state.emotions["satisfaction"].baseline, 0.60)

    def test_care_channel_accepts_and_persists_memory_arrival_influence(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            before = state.get_current_values()["care"]

            state.receive_self_influence(
                {"warmth": 0.02, "care": 0.014},
                source="emotional_memory_user_arrival",
                turn_id="care-turn-1",
                cause_context={"source": "recent_user_affect_history"},
            )

            self.assertGreater(state.get_current_values()["care"], before)
            receipt = state.get_recent_affect_events(1)[0]
            self.assertGreater(receipt["changes"]["care"], 0.0)
            self.assertEqual(receipt["turn_id"], "care-turn-1")
            self.assertEqual(state.get_snapshot().care, state.get_current_values()["care"])
            restored = self.make_state(folder)
            self.assertGreater(restored.get_current_values()["care"], before)
            self.assertEqual(restored.get_recent_affect_events(1)[0]["turn_id"], "care-turn-1")

    def test_noop_self_influence_does_not_refresh_affect_decay_clock(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            warmth = state.emotions["warmth"]
            warmth.value = 0.75
            warmth.last_updated_ts = 1_000.0

            with patch.object(_emotional_state_module.time, "time", return_value=2_000.0):
                state.receive_self_influence({"warmth": 0.0})

            self.assertEqual(warmth.value, 0.75)
            self.assertEqual(warmth.last_updated_ts, 1_000.0)
            self.assertEqual(state.get_recent_affect_events(), [])

            # A nonzero request clipped at the channel ceiling is also a no-op.
            warmth.value = 1.0
            warmth.last_updated_ts = 3_000.0
            with patch.object(_emotional_state_module.time, "time", return_value=4_000.0):
                state.receive_self_influence({"warmth": 0.5})

            self.assertEqual(warmth.value, 1.0)
            self.assertEqual(warmth.last_updated_ts, 3_000.0)
            self.assertEqual(state.get_recent_affect_events(), [])

    def test_legacy_high_baselines_migrate_while_preserving_affect_deviation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            now = 1_794_434_000.0
            path.write_text(json.dumps({
                "emotions": {
                    "curiosity": {"value": 0.99, "baseline": 0.85, "last_updated_ts": now},
                    "warmth": {"value": 0.98, "baseline": 0.85, "last_updated_ts": now},
                    "satisfaction": {"value": 0.95, "baseline": 0.85, "last_updated_ts": now},
                },
                "history": [], "recent_affect_events": [],
            }))
            state = EmotionalStateManager(str(path))
            self.assertAlmostEqual(state.emotions["curiosity"].baseline, 0.30)
            self.assertAlmostEqual(state.emotions["curiosity"].value, 0.44)
            migrated = json.loads(path.read_text())
            self.assertEqual(migrated["schema_version"], _emotional_state_module.EMOTIONAL_STATE_SCHEMA_VERSION)
            self.assertAlmostEqual(migrated["emotions"]["curiosity"]["baseline"], 0.30)
            self.assertEqual(
                migrated["emotions"]["warmth"]["last_change_status"],
                "legacy_unattributed",
            )

    def test_affect_event_survives_reload_and_snapshot_exposes_new_channels(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.update_from_cognitive_event("surprise_detected", intensity=1.0)
            restored = self.make_state(folder)
            self.assertEqual(
                restored.get_recent_affect_events(1)[0]["event_type"],
                "surprise_detected",
            )
            snapshot = restored.get_snapshot()
            self.assertGreater(snapshot.surprise, 0.05)

    def test_response_context_exposes_live_profile_and_appraisal_cause(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.update_from_cognitive_event(
                "identity_threatened", intensity=0.7, source="self_model"
            )
            modifiers = state.get_response_modifiers()
            self.assertEqual(len(modifiers["affective_profile"]), 12)
            self.assertEqual(
                modifiers["latest_affect_event"]["event_type"], "identity_threatened"
            )
            self.assertEqual(modifiers["latest_affect_event"]["source"], "self_model")

    def test_non_cognitive_affect_mutations_record_source_and_channel_deltas(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.update_from_interaction("Positive", "High", intensity=0.8)
            interaction = state.get_recent_affect_events(1)[0]
            self.assertEqual(interaction["event_type"], "interaction_appraisal")
            self.assertEqual(interaction["source"], "update_from_interaction")
            self.assertEqual(interaction["cause_context"], {
                "valence": "positive", "arousal": "high",
            })
            self.assertTrue(interaction["changes"])

            state.update_from_feedback(False)
            feedback = state.get_recent_affect_events(1)[0]
            self.assertEqual(feedback["event_type"], "user_feedback")
            self.assertEqual(feedback["cause_context"], {"feedback": "negative"})
            self.assertTrue(feedback["changes"])

            gap_description = state.update_from_time_gap(36.0)
            self.assertIn("Elapsed-time appraisal", gap_description)
            self.assertNotIn("rested", gap_description.casefold())
            self.assertNotIn("reconnect", gap_description.casefold())
            gap = state.get_recent_affect_events(1)[0]
            self.assertEqual(gap["event_type"], "conversation_gap")
            self.assertEqual(gap["cause_context"], {"gap_hours": "36.0"})
            self.assertTrue(gap["changes"])

            state.receive_self_influence({"warmth": 0.04}, source="threat_response")
            influence = state.get_recent_affect_events(1)[0]
            self.assertEqual(influence["event_type"], "self_influence")
            self.assertEqual(influence["source"], "threat_response")
            self.assertGreater(influence["changes"]["warmth"], 0)

    def test_affect_regulation_records_the_channels_it_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.emotions["warmth"].value = min(1.0, state.emotions["warmth"].baseline + 0.5)
            state.regulate()
            receipt = state.get_recent_affect_events(1)[0]
            self.assertEqual(receipt["event_type"], "affect_regulation")
            self.assertEqual(receipt["source"], "emotional_state_regulator")
            self.assertLess(receipt["changes"]["warmth"], 0)

    def test_pre_response_self_influence_keeps_turn_and_appraisal_provenance(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            state = EmotionalStateManager(str(path))
            state.receive_self_influence(
                {"satisfaction": 0.025, "anxiety": -0.01},
                source="self_model_influence",
                turn_id="turn-affect-provenance-1",
                cause_context={"source": "self_model_coherence", "trend": "integrating"},
            )

            receipt = state.get_recent_affect_events(1)[0]
            self.assertEqual(receipt["turn_id"], "turn-affect-provenance-1")
            self.assertIsNone(receipt["cycle_id"])
            self.assertIsNone(receipt["source_event_id"])
            self.assertEqual(
                receipt["cause_context"],
                {"source": "self_model_coherence", "trend": "integrating"},
            )
            self.assertAlmostEqual(receipt["changes"]["satisfaction"], 0.0181, places=4)

            reloaded = EmotionalStateManager(str(path))
            persisted = reloaded.get_recent_affect_events(1)[0]
            self.assertEqual(persisted["turn_id"], "turn-affect-provenance-1")
            self.assertEqual(persisted["cause_context"]["trend"], "integrating")

    def test_personality_baseline_recalibration_has_a_separate_receipt(self):
        personality = NS(to_dict=lambda: {
            "curiosity": 0.95, "creativity": 0.90, "confidence": 0.80,
            "empathy_emotional": 0.85, "empathy": 0.80, "pragmatism": 0.20,
        })
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            before = state.emotions["curiosity"].baseline
            state.recalibrate_baselines(personality)
            receipt = state.get_recent_affect_events(1)[0]
            self.assertEqual(receipt["event_type"], "baseline_recalibration")
            self.assertEqual(receipt["changes"], {})
            self.assertNotEqual(receipt["baseline_changes"]["curiosity"], 0)
            self.assertNotEqual(state.emotions["curiosity"].baseline, before)

    def test_subthreshold_decay_accumulates_until_it_can_be_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            emotion = state.emotions["warmth"]
            emotion.value = min(1.0, emotion.baseline + 0.5)
            base_ts = 1_000_000.0
            emotion.last_updated_ts = base_ts
            original_value = emotion.value

            emotion.decay(base_ts + 0.1)
            self.assertEqual(emotion.value, original_value)
            self.assertEqual(emotion.last_updated_ts, base_ts)

            with patch.object(_emotional_state_module.time, "time", return_value=base_ts + 100.0):
                state.apply_time_decay()
            recent = state.get_recent_affect_events(1)
            self.assertTrue(recent)
            self.assertEqual(recent[0]["event_type"], "time_decay")
            self.assertNotEqual(emotion.value, original_value)

    def test_repeated_decay_samples_do_not_evict_the_appraisal_source(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            base_ts = 1_000_000.0
            for emotion in state.emotions.values():
                emotion.last_updated_ts = base_ts

            with patch.object(_emotional_state_module.time, "time", return_value=base_ts):
                state.update_from_cognitive_event(
                    "identity_affirmed", intensity=0.8, source="measured_transition",
                    turn_id="affect-origin-turn",
                )

            for sample in range(1, 31):
                with patch.object(
                    _emotional_state_module.time, "time",
                    return_value=base_ts + sample * 120.0,
                ):
                    state.get_current_values()

            events = state.get_recent_affect_events(20)
            appraisal = next(
                event for event in events
                if event.get("event_type") == "identity_affirmed"
            )
            decay = [event for event in events if event.get("event_type") == "time_decay"]
            self.assertEqual(appraisal["turn_id"], "affect-origin-turn")
            self.assertEqual(appraisal["source"], "measured_transition")
            self.assertEqual(len(decay), 1)
            self.assertLess(decay[0]["changes"]["satisfaction"], 0.0)
            latest_for_prompt = state.get_response_modifiers()["latest_affect_event"]
            self.assertEqual(latest_for_prompt["event_type"], "identity_affirmed")
            self.assertEqual(latest_for_prompt["source"], "measured_transition")

            restored = EmotionalStateManager(str(Path(folder) / "emotion.json"))
            restored_events = restored.get_recent_affect_events(20)
            restored_appraisal = next(
                event for event in restored_events
                if event.get("event_type") == "identity_affirmed"
            )
            self.assertEqual(restored_appraisal["turn_id"], "affect-origin-turn")
            self.assertEqual(
                sum(event.get("event_type") == "time_decay" for event in restored_events), 1
            )

    def test_loading_a_decay_heavy_ring_keeps_latest_sample_and_causal_events(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "emotion.json"
            decay_events = [
                {
                    "timestamp": float(index), "event_type": "time_decay",
                    "source": "elapsed_time", "intensity": 0.0,
                    "changes": {"satisfaction": -0.001},
                    "baseline_changes": {}, "cause_context": {},
                    "turn_id": None, "cycle_id": None, "source_event_id": None,
                }
                for index in range(1, 20)
            ]
            appraisal = {
                "timestamp": 20.0, "event_type": "drive_satisfied",
                "source": "pressure_system", "intensity": 0.7,
                "changes": {"satisfaction": 0.03},
                "baseline_changes": {}, "cause_context": {"drive": "understand"},
                "turn_id": "surviving-appraisal", "cycle_id": "cycle-4",
                "source_event_id": "event-4",
            }
            path.write_text(json.dumps({
                "schema_version": _emotional_state_module.EMOTIONAL_STATE_SCHEMA_VERSION,
                "emotions": {}, "history": [], "recent_affect_events": decay_events + [appraisal],
            }))

            restored = EmotionalStateManager(str(path))
            events = restored.get_recent_affect_events(20)
            decays = [event for event in events if event.get("event_type") == "time_decay"]
            causes = [event for event in events if event.get("event_type") == "drive_satisfied"]
            self.assertEqual(len(events), 2)
            self.assertEqual(len(decays), 1)
            self.assertEqual(decays[0]["timestamp"], 19.0)
            self.assertAlmostEqual(decays[0]["changes"]["satisfaction"], -0.001)
            self.assertEqual(len(causes), 1)
            self.assertEqual(causes[0]["turn_id"], "surviving-appraisal")
            self.assertEqual(causes[0]["cause_context"]["drive"], "understand")

    def test_feedback_clipped_at_channel_limits_does_not_claim_an_affect_event(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            for name in ("satisfaction", "enthusiasm"):
                state.emotions[name].value = 1.0
            state.emotions["anxiety"].value = 0.0

            state.update_from_feedback(True)

            self.assertEqual(state.get_recent_affect_events(), [])

    def test_event_bus_routes_appraisal_and_deduplicates_satiation_pair(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            organism = NS(ai_system=NS(emotional_state=state))
            bus = CognitiveEventBus()
            wire_cognitive_bus(organism, bus)

            bus.emit(
                CONTRADICTION_DETECTED,
                {"pressure": 0.8, "turn_id": "turn-affect-42"},
                source="test",
            )
            self.assertEqual(
                bus.recent(1)[0].payload["affect_outcome"]["status"], "applied"
            )
            self.assertEqual(
                state.get_recent_affect_events(1)[0]["turn_id"], "turn-affect-42"
            )
            payload = {
                "drive": "social", "amount": 0.1,
                "cause_context": {
                    "drive": "social", "origin": "sleep_phase_transition",
                    "phase_from": "idle", "phase_to": "sleep",
                    "user_text": "private trigger text",
                },
            }
            bus.emit(DRIVE_SATISFIED, payload, source="pressure_system")
            bus.emit(TENSION_RELEASED, payload, source="pressure_system")

            events = state.get_recent_affect_events(20)
            self.assertEqual(sum(e["event_type"] == "drive_satisfied" for e in events), 1)
            self.assertEqual(sum(e["event_type"] == "tension_released" for e in events), 0)
            latest = state.get_response_modifiers()["latest_affect_event"]
            self.assertEqual(latest["cause_context"], {
                "drive": "social", "origin": "sleep_phase_transition",
                "phase_from": "idle", "phase_to": "sleep",
            })
            snapshot = state.get_self_model_snapshot()
            for channel_name in ("satisfaction", "relief"):
                self.assertEqual(
                    snapshot["channels"][channel_name]["update_receipt"]["cause_context"],
                    {
                        "drive": "social", "origin": "sleep_phase_transition",
                        "phase_from": "idle", "phase_to": "sleep",
                    },
                )
            affect_context = affect_self_report_context(
                state.get_current_values(), state.get_state_description(), latest
            )
            self.assertIn("drive=social", affect_context)
            self.assertEqual(
                bus.recent(1)[0].payload["affect_outcome"]["status"], "already_counted"
            )
            self.assertNotIn("private", json.dumps(latest))

    def test_event_bus_does_not_invent_default_affect_salience(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            before = state.get_current_values()
            organism = NS(ai_system=NS(emotional_state=state))
            bus = CognitiveEventBus()
            wire_cognitive_bus(organism, bus)

            event, _ = bus.emit_with_receipt(
                IDENTITY_AFFIRMED, {"coherence": 0.9}, source="test",
            )

            self.assertEqual(event.payload["affect_outcome"]["status"], "missing_salience")
            self.assertEqual(state.get_current_values(), before)
            self.assertEqual(state.get_recent_affect_events(), [])

    def test_identity_affirmation_uses_explicit_measured_significance(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            before = state.get_current_values()
            organism = NS(ai_system=NS(emotional_state=state))
            bus = CognitiveEventBus()
            wire_cognitive_bus(organism, bus)

            event, _ = bus.emit_with_receipt(
                IDENTITY_AFFIRMED,
                {"coherence": 0.9, "significance": 0.5, "cycle_id": 92},
                source="self_concept",
            )

            after = state.get_current_values()
            self.assertEqual(event.payload["affect_outcome"]["status"], "applied")
            self.assertGreater(after["warmth"], before["warmth"])
            receipt = state.get_recent_affect_events(1)[0]
            self.assertEqual(receipt["intensity"], 0.5)
            self.assertEqual(receipt["source_event_id"], event.event_id)
            self.assertEqual(receipt["cycle_id"], "92")

    def test_affect_receipt_keeps_originating_event_and_cycle(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            organism = NS(ai_system=NS(emotional_state=state))
            bus = CognitiveEventBus()
            wire_cognitive_bus(organism, bus)

            event, _ = bus.emit_with_receipt(
                CONTRADICTION_DETECTED,
                {"pressure": 0.8, "turn_id": "turn-44", "cycle_id": 91},
                source="test",
            )

            receipt = state.get_recent_affect_events(1)[0]
            self.assertEqual(receipt["turn_id"], "turn-44")
            self.assertEqual(receipt["cycle_id"], "91")
            self.assertEqual(receipt["source_event_id"], event.event_id)

    def test_contradiction_receipt_reports_each_downstream_handler_return(self):
        tension_calls = []
        curiosity_calls = []
        workspace_calls = []
        organism = NS(
            ai_system=NS(emotional_state=NS(update_from_cognitive_event=lambda *a, **k: {
                "status": "applied",
            })),
            tension_engine=NS(add_contradiction_pressure=tension_calls.append),
            curiosity=NS(stimulate=lambda *a, **k: curiosity_calls.append((a, k))),
            workspace=NS(broadcast=lambda **kwargs: workspace_calls.append(kwargs)),
        )
        bus = CognitiveEventBus()
        wire_cognitive_bus(organism, bus)

        handled = bus.emit(
            CONTRADICTION_DETECTED,
            {"topic": "memory consistency", "pressure": 0.75},
            source="audit_test",
        )

        event = bus.recent_of_type(CONTRADICTION_DETECTED, 1)[0]
        reaction = event.payload["contradiction_reaction"]
        self.assertEqual(handled, 2)
        self.assertEqual(event.payload["affect_outcome"]["status"], "applied")
        self.assertEqual(reaction, {
            "tension_status": "returned",
            "curiosity_status": "returned",
            "workspace_status": "returned",
        })
        self.assertEqual(len(tension_calls), 1)
        self.assertEqual(len(curiosity_calls), 1)
        self.assertEqual(len(workspace_calls), 1)

        exact_event, exact_handled = bus.emit_with_receipt(
            CONTRADICTION_DETECTED,
            {"topic": "second event", "pressure": 0.4},
            source="audit_test",
        )
        self.assertIs(exact_event, bus.recent_of_type(CONTRADICTION_DETECTED, 1)[0])
        self.assertEqual(exact_handled, 2)
        self.assertEqual(
            exact_event.payload["contradiction_reaction"]["workspace_status"],
            "returned",
        )

    def test_contradiction_receipt_distinguishes_missing_and_failed_handlers(self):
        def fail(*_args, **_kwargs):
            raise RuntimeError("private details must not enter receipt")

        organism = NS(
            tension_engine=NS(add_contradiction_pressure=fail),
            curiosity=None,
            workspace=NS(broadcast=lambda **_kwargs: None),
        )
        bus = CognitiveEventBus()
        wire_cognitive_bus(organism, bus)
        bus.emit(CONTRADICTION_DETECTED, {"pressure": 0.5}, source="audit_test")

        reaction = bus.recent_of_type(CONTRADICTION_DETECTED, 1)[0].payload[
            "contradiction_reaction"
        ]
        self.assertEqual(reaction["tension_status"], "failed_RuntimeError")
        self.assertEqual(reaction["curiosity_status"], "unavailable")
        self.assertEqual(reaction["workspace_status"], "returned")
        self.assertNotIn("private details", repr(reaction))

    def test_partial_model_affect_does_not_invent_arousal_and_keeps_source(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.update_from_interaction(
                "Negative", None, intensity=0.74,
                turn_id="turn-affect-9", source="multilingual_embedding",
            )

            event = state.get_recent_affect_events(1)[0]
            self.assertEqual(event["event_type"], "interaction_appraisal")
            self.assertEqual(event["turn_id"], "turn-affect-9")
            self.assertEqual(event["cause_context"], {
                "valence": "negative",
                "arousal": "unassessed",
                "source": "multilingual_embedding",
            })
            self.assertTrue(event["changes"])

    def test_affect_event_context_does_not_persist_free_text(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.update_from_cognitive_event(
                "drive_satisfied", intensity=0.5, source="pressure_system",
                context={"drive": "social", "topic": "private free text"},
            )
            latest = state.get_recent_affect_events(1)[0]
            self.assertEqual(latest["cause_context"], {"drive": "social"})

    def test_thought_stream_uses_live_emotional_description(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(folder)
            state.update_from_cognitive_event("surprise_detected", intensity=1.0)
            stream = ThoughtStream.__new__(ThoughtStream)
            stream._o = NS(ai_system=NS(emotional_state=state))

            thought = stream._emotional_thought()
            self.assertIsNotNone(thought)
            self.assertEqual(thought.source, "emotion")
            self.assertIn("surprised", thought.content)


if __name__ == "__main__":
    unittest.main()

