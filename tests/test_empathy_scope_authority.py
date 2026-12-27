import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cognition.empathy_engine import EmpathyEngine, with_affect_subject_scope
from cognition.emotional_memory import EmotionalMemorySystem
from cognition.turn_context_evidence import audit_safe_turn_summary


class _MisleadingSelfAffectClassifier:
    def classify(self, _text):
        return SimpleNamespace(
            scope="self",
            scope_margin=0.9,
            valence="negative",
            confidence=0.8,
            arousal="medium",
            dominant_emotion="sadness",
        )


class EmpathyScopeAuthorityTests(unittest.TestCase):
    def test_empathy_receipt_exposes_bounded_scope_and_drops_private_text(self):
        receipt = audit_safe_turn_summary({
            "type": "empathy_read_receipt",
            "affect_scope": "other",
            "affect_scope_source": "turn_semantic_route",
            "affect_source": "unassessed",
            "affect_valence": "unassessed",
            "affect_arousal": "unassessed",
            "affect_scope_margin": 1.0,
            "affect_confidence": 0.0,
            "turn_id": "same-turn",
            "source_text": "private user message",
            "signals": ["private text"],
        }, current_turn_id="same-turn")

        self.assertEqual(receipt["affect_scope"], "other")
        self.assertEqual(receipt["affect_scope_source"], "turn_semantic_route")
        self.assertTrue(receipt["turn_linked"])
        self.assertNotIn("source_text", receipt)
        self.assertNotIn("signals", receipt)
        self.assertNotIn("private user message", repr(receipt))

    def test_semantic_scope_preserves_posture_and_names_the_subject(self):
        result = with_affect_subject_scope(
            {"stance": "seeking_answer", "status": "classified"},
            subject_scope="other",
        )

        self.assertEqual(result["stance"], "seeking_answer")
        self.assertEqual(result["affect_subject_scope"], "other")
        self.assertEqual(result["affect_subject_scope_source"], "turn_semantic_route")

    def test_turn_route_about_lumina_overrides_misclassified_user_scope(self):
        engine = EmpathyEngine(
            organism=SimpleNamespace(),
            llm=None,
            multilingual_classifier_factory=_MisleadingSelfAffectClassifier,
        )

        read = engine.read_user(
            "fred",
            "Comment te sens-tu en ce moment ? Quelle cause est enregistrée ?",
            turn_id="lumina-affect-question",
            interaction_appraisal=with_affect_subject_scope(
                {}, subject_scope="other",
            ),
        )
        engine._affect_queue.join()

        self.assertEqual(read.scope, "other")
        self.assertEqual(read.scope_source, "turn_semantic_route")
        self.assertEqual(read.valence, "unassessed")
        self.assertEqual(read.source, "unassessed")
        self.assertEqual(engine.get_model("fred").session_valence, [])

    def test_emotional_memory_does_not_persist_affect_without_user_scope(self):
        read = SimpleNamespace(
            user_id="fred",
            timestamp=__import__("time").time(),
            source_text="Comment te sens-tu en ce moment ?",
            valence="negative",
            arousal="medium",
            confidence=0.8,
            source="multilingual_embedding",
            dominant_emotion="sadness",
            scope="other",
            turn_id="lumina-affect-question",
        )
        organism = SimpleNamespace(
            ai_system=SimpleNamespace(emotional_state=None),
            _last_user_affect_read=read,
            _last_user_affect_user_id="fred",
        )

        with tempfile.TemporaryDirectory() as directory:
            memory = EmotionalMemorySystem(
                organism, str(Path(directory) / "emotional_memory.json"),
            )
            memory.record_from_interaction(
                "Comment te sens-tu en ce moment ?",
                "Je vais bien.", "fred", turn_id="lumina-affect-question",
            )

        self.assertEqual(memory._state.traces, [])


if __name__ == "__main__":
    unittest.main()
