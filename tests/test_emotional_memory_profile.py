import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from cognition.emotional_memory import EmotionalMemorySystem
from cognition.emotional_state import EmotionalStateManager


class EmotionalMemoryProfileTests(unittest.TestCase):
    def test_baseline_adjustment_persists_a_timestamped_source_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            affect_path = Path(directory) / "affect.json"
            affect = EmotionalStateManager(str(affect_path))
            before = affect.emotions["warmth"].baseline

            changes = affect.adjust_baselines(
                {"warmth": 0.02}, source="dream_relationship_processing",
            )
            reloaded = EmotionalStateManager(str(affect_path))
            receipt = reloaded.get_recent_affect_events(1)[-1]

        self.assertAlmostEqual(changes["warmth"], 0.02, places=4)
        self.assertAlmostEqual(
            reloaded.emotions["warmth"].baseline, before + 0.02, places=4,
        )
        self.assertEqual(receipt["event_type"], "baseline_shift")
        self.assertEqual(receipt["source"], "dream_relationship_processing")
        self.assertAlmostEqual(
            receipt["baseline_changes"]["warmth"], 0.02, places=4,
        )

    def test_interaction_trace_preserves_mixed_affect_and_turn_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            affect = EmotionalStateManager(str(Path(directory) / "affect.json"))
            affect.update_from_cognitive_event(
                "contradiction_detected", intensity=1.0,
                source="belief_review", turn_id="affect-turn-7",
            )
            # Construct a strong mixed state: the signed projection can be
            # small while both channels remain meaningfully above baseline.
            affect.emotions["curiosity"].value = 1.0
            affect.emotions["anxiety"].value = 1.0
            organism = SimpleNamespace(
                ai_system=SimpleNamespace(emotional_state=affect),
            )
            memory = EmotionalMemorySystem(
                organism, str(Path(directory) / "emotional_memory.json"),
            )

            memory.record_from_interaction(
                "Describe the current self", "A long answer does not define arousal.",
                "fred", turn_id="affect-turn-7",
            )
            trace = memory._state.traces[-1]
            residue = memory.compute_residue()

        self.assertEqual(trace["turn_id"], "affect-turn-7")
        self.assertEqual(trace["evidence_source"], "turn_scoped_affect_events")
        self.assertEqual(trace["dominant_emotion_basis"], "turn_scoped_channel_change")
        self.assertEqual(len(trace["affect_profile"]["channels"]), 12)
        self.assertEqual(trace["affect_profile"]["recent_causes"][-1]["turn_id"], "affect-turn-7")
        self.assertEqual(trace["affect_profile"]["causal_attribution"]["status"], "not_established")
        source_event = next(
            event for event in trace["affect_profile"]["recent_causes"]
            if event["event_type"] == "contradiction_detected"
        )
        self.assertEqual(
            trace["event_channel_changes"]["anxiety"],
            source_event["changes"]["anxiety"],
        )
        self.assertIn("curiosity", residue.channel_deviations)
        self.assertIn("anxiety", residue.channel_deviations)
        self.assertGreater(residue.channel_deviations["curiosity"], 0.0)
        self.assertGreater(residue.channel_deviations["anxiety"], 0.0)

    def test_current_turn_affect_does_not_inherit_global_relief_as_its_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            affect = EmotionalStateManager(str(Path(directory) / "affect.json"))
            # A strong old relief state is deliberately present before this
            # mild positive interaction. It must remain background state.
            affect.emotions["relief"].value = 0.95
            affect.update_from_interaction(
                "Positive", None, intensity=0.78,
                turn_id="social-turn", source="multilingual_embedding",
            )
            organism = SimpleNamespace(
                ai_system=SimpleNamespace(emotional_state=affect),
            )
            memory = EmotionalMemorySystem(
                organism, str(Path(directory) / "emotional_memory.json"),
            )

            memory.record_from_interaction(
                "How are you doing today?", "I am doing well.",
                "fred", turn_id="social-turn",
            )
            trace = memory._state.traces[-1]
            residue = memory.compute_residue()

        self.assertEqual(trace["dominant_emotion"], "warmth")
        self.assertEqual(trace["dominant_emotion_basis"], "turn_scoped_channel_change")
        self.assertEqual(trace["evidence_source"], "turn_scoped_affect_events")
        self.assertEqual(trace["event_channel_changes"]["relief"], 0.0)
        self.assertEqual(residue.channel_deviations.get("relief", 0.0), 0.0)
        self.assertGreater(trace["affect_profile"]["channels"]["relief"]["deviation"], 0.5)

    def test_global_affect_snapshot_without_matching_turn_receipt_is_not_an_interaction_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            affect = EmotionalStateManager(str(Path(directory) / "affect.json"))
            affect.emotions["relief"].value = 0.95
            affect.update_from_interaction(
                "Positive", None, intensity=0.78,
                turn_id="other-turn", source="multilingual_embedding",
            )
            organism = SimpleNamespace(
                ai_system=SimpleNamespace(emotional_state=affect),
            )
            memory = EmotionalMemorySystem(
                organism, str(Path(directory) / "emotional_memory.json"),
            )

            memory.record_from_interaction(
                "A different turn", "A response", "fred", turn_id="unmatched-turn",
            )

        self.assertEqual(memory._state.traces, [])

    def test_ephemeral_turn_does_not_persist_user_affect_text(self):
        with tempfile.TemporaryDirectory() as directory:
            affect = EmotionalStateManager(str(Path(directory) / "affect.json"))
            organism = SimpleNamespace(
                ai_system=SimpleNamespace(emotional_state=affect),
                _last_user_affect_read=SimpleNamespace(
                    timestamp=time.time(), source_text="I feel good TEMP-MARKER",
                    scope="self", valence="positive", arousal="medium",
                    confidence=0.9, dominant_emotion="joy",
                    source="multilingual_embedding", turn_id="ephemeral-turn",
                ),
                _last_user_affect_user_id="fred",
            )
            memory_path = Path(directory) / "emotional_memory.json"
            memory = EmotionalMemorySystem(organism, str(memory_path))

            memory.record_from_interaction(
                "I feel good TEMP-MARKER", "I hear you.", "fred",
                turn_id="ephemeral-turn", durable_memory_allowed=False,
            )

            assert all(item.get("perspective") != "user" for item in memory._state.traces)
            if memory_path.exists():
                assert "TEMP-MARKER" not in memory_path.read_text(encoding="utf-8")

    def test_residue_reapplies_channel_mix_instead_of_nonexistent_label(self):
        with tempfile.TemporaryDirectory() as directory:
            affect = EmotionalStateManager(str(Path(directory) / "affect.json"))
            organism = SimpleNamespace(ai_system=SimpleNamespace(emotional_state=affect))
            memory = EmotionalMemorySystem(
                organism, str(Path(directory) / "emotional_memory.json"),
            )
            profile = {
                "channels": {
                    "curiosity": {"value": 0.8, "baseline": 0.3, "deviation": 0.5},
                    "anxiety": {"value": 0.7, "baseline": 0.3, "deviation": 0.4},
                },
                "valence": -0.1,
                "arousal": 0.8,
                "recent_causes": [],
            }
            memory.record_if_significant(
                valence=-0.1, arousal=0.8, affect_profile=profile,
                evidence_source="emotional_state_snapshot",
            )
            before = affect.get_current_values()
            residue = memory.compute_residue()
            memory.apply_residue_to_emotional_state(residue)
            after = affect.get_current_values()
            applied_at = memory._state.last_residue_applied
            memory.apply_residue_to_emotional_state()
            after_repeat = affect.get_current_values()
            restored_memory = EmotionalMemorySystem(
                organism, str(Path(directory) / "emotional_memory.json"),
            )
            restored_memory.apply_residue_to_emotional_state()
            after_restart = affect.get_current_values()

            # A genuinely new source trace should be eligible for a later
            # residue update; the prior aggregate must not be replayed.
            memory.record_if_significant(
                valence=0.8, arousal=0.8, affect_profile=profile,
                evidence_source="emotional_state_snapshot",
                turn_id="new-residue-source",
            )
            memory.apply_residue_to_emotional_state()
            after_new_trace = affect.get_current_values()

        self.assertGreater(after["curiosity"], before["curiosity"])
        self.assertGreater(after["anxiety"], before["anxiety"])
        self.assertEqual(after_repeat, after)
        self.assertEqual(after_restart, after)
        self.assertGreater(memory._state.last_residue_applied, applied_at)
        self.assertGreater(after_new_trace["curiosity"], after_restart["curiosity"])
        self.assertNotIn("melancholy", after)

    def test_recent_self_affect_history_is_structured_and_excludes_user_trace_text(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = EmotionalMemorySystem(
                SimpleNamespace(), str(Path(directory) / "emotional_memory.json"),
            )
            profile = {
                "channels": {
                    "curiosity": {"value": 0.82, "baseline": 0.30, "deviation": 0.52},
                    "anxiety": {"value": 0.61, "baseline": 0.20, "deviation": 0.41},
                },
                "valence": 0.1,
                "arousal": 0.7,
            }
            memory.record_if_significant(
                valence=0.1, arousal=0.9, affect_profile=profile,
                perspective="organism", description="private internal prose",
                turn_id="self-turn-1",
            )
            memory.record_if_significant(
                valence=-0.3, arousal=0.9, affect_profile=profile,
                perspective="user", description="user said something private",
                turn_id="user-turn-2",
            )

            traces = memory.recent_self_affect_traces()

        self.assertEqual(len(traces), 1)
        self.assertEqual(traces[0]["turn_id"], "self-turn-1")
        self.assertIn("curiosity", traces[0]["affect_profile"]["channels"])
        self.assertNotIn("description", traces[0])
        self.assertNotIn("private", str(traces))


if __name__ == "__main__":
    unittest.main()
