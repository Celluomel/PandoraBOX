import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cognition.profile_flow import (
    has_explicit_profile_learning_opt_out,
    update_behavioral_user_profile,
)
from cognition.world_model import TopicEntry, UserProfile, WorldModel


class WorldModelProfilePersistenceTests(unittest.TestCase):
    def test_topic_profile_uses_semantic_user_concepts_not_surface_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            model = WorldModel(None, path=str(Path(directory) / "world.json"))
            profile = model.update_from_interaction(
                user_id="fred",
                user_text="Can you help with my robot sensors?",
                response="Quasars and nebulae are fascinating astronomy topics.",
                emotion="neutral",
            )
            self.assertEqual(profile.topic_entries, {})
            receipt = model.update_semantic_topics_with_receipt(
                "fred", ["robot", "sensors"], source_turn_id="robot-turn-1",
            )

        self.assertEqual(receipt["concepts_added"], 2)
        self.assertIn("robot", profile.topic_entries)
        self.assertIn("sensors", model.related_topics("robot"))
        self.assertNotIn("quasars", profile.topic_entries)
        self.assertNotIn("nebulae", profile.topic_entries)
        self.assertNotIn("quasars", model._global_topic_df)
        self.assertNotIn("nebulae", model._global_topic_df)
        self.assertNotIn("quasars", model.topic_graph)
        self.assertNotIn("nebulae", model.topic_graph)

    def test_behavioral_topic_context_does_not_claim_user_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            model = WorldModel(None, path=str(Path(directory) / "world.json"))
            profile = model.update_from_interaction(
                user_id="fred",
                user_text="Can you explain photosynthesis?",
                response="Photosynthesis converts light into chemical energy.",
                emotion="neutral",
            )
            model.update_semantic_topics_with_receipt(
                "fred", ["photosynthesis"], source_turn_id="photosynthesis-turn",
            )

            fragment = profile.prompt_fragment()

        self.assertIn("Topics only (not preferences)", fragment)
        self.assertIn("photosynthesis", fragment)

    def test_world_model_estimates_are_never_labeled_as_explicit_profile_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            model = WorldModel(None, path=str(Path(directory) / "world.json"))
            profile = model.update_from_interaction(
                user_id="fred",
                user_text="Can you explain photosynthesis?",
                response="Photosynthesis converts light into chemical energy.",
                emotion="neutral",
            )
            profile.preferred_depth = "deep"
            profile.formality = "casual"
            fragment = profile.prompt_fragment()

        self.assertIn("Inferred interaction model", fragment)
        self.assertIn("not explicit user-stated facts", fragment)
        self.assertIn("Possible reply style (inferred", fragment)
        self.assertNotIn("Style: deep, casual", fragment)
        self.assertLessEqual(len(fragment), 200)

    def test_human_profile_receipt_follows_verified_atomic_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "world.json"
            model = WorldModel(None, path=str(path))

            receipt = update_behavioral_user_profile(
                model,
                user_id="fred",
                user_text="I prefer concise technical answers.",
                response="Understood.",
                emotion="neutral",
                human_interaction=True,
            )

            self.assertEqual(receipt["status"], "updated")
            self.assertTrue(receipt["persisted"])
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["user_profiles"]["fred"]["interaction_count"], 1)

    def test_profile_receipt_reports_actual_topic_and_interaction_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            model = WorldModel(None, path=str(Path(directory) / "world.json"))

            receipt = update_behavioral_user_profile(
                model,
                user_id="fred",
                user_text="Can you help with my robot?",
                response="I can help.",
                emotion="neutral",
                human_interaction=True,
            )

        self.assertEqual(receipt["status"], "updated")
        self.assertTrue(receipt["persisted"])
        self.assertEqual(receipt["extracted_count"], 0)
        self.assertNotIn("topic_profile", receipt["categories_updated"])
        self.assertIn("interaction_dynamics", receipt["categories_updated"])
        self.assertNotIn("robot", str(receipt))

    def test_semantic_topic_profile_is_idempotent_and_survives_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "world.json"
            model = WorldModel(None, path=str(path))
            profile = model.user_profiles.setdefault("fred", UserProfile(user_id="fred"))
            profile.topic_entries["legacy_surface_noise"] = TopicEntry(
                name="legacy_surface_noise", raw_count=50,
            )
            model._save()
            first = model.update_semantic_topics_with_receipt(
                "fred", ["cambio climatico"], source_turn_id="lang-es-turn-1",
            )
            duplicate = model.update_semantic_topics_with_receipt(
                "fred", ["cambio climatico"], source_turn_id="lang-es-turn-1",
            )
            fragment = profile.prompt_fragment()
            reloaded = WorldModel(None, path=str(path))
            restored = reloaded.get_user("fred")

        self.assertEqual(first["concepts_added"], 1)
        self.assertEqual(duplicate["status"], "already_recorded")
        self.assertIn("cambio climatico", fragment)
        self.assertNotIn("legacy_surface_noise", fragment)
        self.assertEqual(restored.topic_entries["cambio climatico"].source_turn_ids, ["lang-es-turn-1"])
        self.assertEqual(restored.topic_entries["legacy_surface_noise"].evidence_kind, "legacy_surface")

    def test_low_frequency_grounded_topic_survives_tfidf_noise_pruning(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "world.json"
            model = WorldModel(None, path=str(path))
            # Force the lexical noise threshold above any possible TF-IDF
            # score so this regression exercises the precise pruning branch.
            model.TFIDF_PRUNE_THRESHOLD = 10.0

            receipt = model.update_semantic_topics_with_receipt(
                "fred", ["rare marine ecosystem concept"],
                source_turn_id="grounded-low-frequency-turn",
            )
            reloaded = WorldModel(None, path=str(path))
            profile = reloaded.get_user("fred")

        entry = profile.topic_entries["rare marine ecosystem concept"]
        self.assertTrue(receipt["persisted"])
        self.assertEqual(receipt["concepts_added"], 1)
        self.assertEqual(entry.evidence_kind, "grounded_semantic")
        self.assertEqual(entry.source_turn_ids, ["grounded-low-frequency-turn"])

    def test_topic_write_fails_closed_when_source_turn_is_absent_from_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            model = WorldModel(None, path=str(Path(directory) / "world.json"))
            with patch.object(model, "_save", return_value=True):
                receipt = model.update_semantic_topics_with_receipt(
                    "fred", ["ocean ecology"], source_turn_id="missing-disk-turn",
                )

        self.assertEqual(receipt["status"], "persistence_failed")
        self.assertFalse(receipt["persisted"])
        self.assertEqual(receipt["source_turn_records_persisted"], 0)

    def test_grounded_topics_beyond_legacy_sixty_entry_slice_are_serialized(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "world.json"
            model = WorldModel(None, path=str(path))
            profile = UserProfile(user_id="fred")
            profile.topic_entries = {
                f"legacy topic {index}": TopicEntry(
                    name=f"legacy topic {index}", raw_count=3,
                    first_seen=float(index), last_seen=float(index),
                )
                for index in range(65)
            }
            model.user_profiles["fred"] = profile
            self.assertTrue(model._save())

            receipt = model.update_semantic_topics_with_receipt(
                "fred", ["source grounded concept"],
                source_turn_id="topic-after-sixty-turn",
            )
            reloaded = WorldModel(None, path=str(path))
            restored = reloaded.get_user("fred")

        self.assertEqual(receipt["status"], "updated")
        self.assertEqual(receipt["source_turn_records_in_memory"], 1)
        self.assertEqual(receipt["source_turn_records_persisted"], 1)
        entry = restored.topic_entries["source grounded concept"]
        self.assertEqual(entry.evidence_kind, "grounded_semantic")
        self.assertEqual(entry.source_turn_ids, ["topic-after-sixty-turn"])

    def test_non_topic_turn_updates_interaction_dynamics_only(self):
        with tempfile.TemporaryDirectory() as directory:
            model = WorldModel(None, path=str(Path(directory) / "world.json"))

            receipt = update_behavioral_user_profile(
                model,
                user_id="fred",
                user_text="A long closed-world audit question about current plan telemetry.",
                response="The current snapshot is 2/4 and does not verify goal attainment.",
                emotion="neutral",
                human_interaction=True,
                learn_semantic_profile=False,
            )
            profile = model.user_profiles["fred"]

        self.assertEqual(receipt["learning_scope"], "interaction_dynamics_and_style_only")
        self.assertEqual(receipt["extracted_count"], 0)
        self.assertIn("interaction_dynamics", receipt["categories_updated"])
        self.assertIn("interaction_style", receipt["categories_updated"])
        self.assertEqual(profile.interaction_count, 1)
        self.assertEqual(profile.topic_entries, {})
        self.assertEqual(profile.expertise, {})
        self.assertEqual(profile.preferred_depth, "medium")
        self.assertGreater(profile.relational.avg_message_length, 0)

    def test_explicit_profile_opt_out_skips_all_behavioral_profile_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "world.json"
            model = WorldModel(None, path=str(path))
            message = (
                "For this temporary continuity test, remember code NIMBUS-472 "
                "for my next question; don't add it to my profile."
            )

            self.assertTrue(has_explicit_profile_learning_opt_out(message))
            receipt = update_behavioral_user_profile(
                model,
                user_id="fred",
                user_text=message,
                response="Understood.",
                emotion="neutral",
                human_interaction=True,
            )

            self.assertEqual(receipt["status"], "skipped_explicit_opt_out")
            self.assertEqual(receipt["learning_scope"], "none")
            self.assertFalse(receipt["changed"])
            self.assertFalse(path.exists())

    def test_french_profile_opt_out_is_recognized_without_rejecting_neutral_instruction(self):
        self.assertTrue(has_explicit_profile_learning_opt_out(
            "Ne l'ajoute pas à mon profil."
        ))
        self.assertFalse(has_explicit_profile_learning_opt_out(
            "Retiens ce code pour ma prochaine question."
        ))

    def test_legacy_mixed_topic_graph_is_preserved_but_rebuilt_from_user_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "world.json"
            path.write_text(json.dumps({
                "user_profiles": {
                    "fred": {
                        "user_id": "fred",
                        "interaction_count": 1,
                        "_recent_topic_windows": [["robot", "sensors"]],
                    },
                },
                "topic_graph": {
                    "robot": {"sensors": 1, "quasars": 3},
                    "sensors": {"robot": 1},
                    "quasars": {"robot": 3},
                },
            }), encoding="utf-8")

            model = WorldModel(None, path=str(path))
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertIn("sensors", model.related_topics("robot"))
        self.assertNotIn("quasars", model.related_topics("robot"))
        self.assertEqual(saved["topic_graph_schema_version"], WorldModel.TOPIC_GRAPH_SCHEMA_VERSION)
        self.assertIn("quasars", saved["legacy_topic_graph_unverified"]["robot"])

    def test_failed_profile_write_is_not_reported_as_updated(self):
        with tempfile.TemporaryDirectory() as directory:
            blocked_path = Path(directory) / "world.json"
            blocked_path.mkdir()
            model = WorldModel(None, path=str(Path(directory) / "working.json"))
            model._path = blocked_path

            receipt = update_behavioral_user_profile(
                model,
                user_id="fred",
                user_text="I prefer concise technical answers.",
                response="Understood.",
                emotion="neutral",
                human_interaction=True,
            )

            self.assertEqual(receipt["status"], "persistence_failed")
            self.assertFalse(receipt["persisted"])
            self.assertTrue(receipt["changed"])
            self.assertEqual(receipt["categories_updated"], [])
            self.assertFalse((Path(directory) / "world.json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
