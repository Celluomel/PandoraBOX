import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", package)

from cognition.memory_intrusion import MemoryIntrusionSystem
from cognition.emotional_memory import EmotionalMemorySystem
from cognition.empathy_engine import EmpathyEngine
from cognition.active_empathy import ActiveEmpathy
from cognition.relational_memory import RelationalMemorySystem
from cognition.semantic_extractor import SemanticExtractor
from cognition.semantic_memory import SemanticMemory
from cognition.meta_cognition import MetaCognition
from cognition.tension_topics import generate_social_topic


class _Memory:
    def __init__(self):
        self.concepts = []
        self.capabilities = []

    def retrieve_memories(self, query, limit=None, current_valence=None, owner_user_id=None):
        self.request = (query, limit, owner_user_id)
        return [{
            "text": "A useful remembered event about the project.",
            "timestamp": "2026-09-14T12:00:00",
            "emotional_valence": "Positive",
            "arousal_level": "High",
            "relevance": 0.9,
            "owner_user_id": owner_user_id,
        }]

    def upsert_concept(self, concept, strength_boost=0.04):
        self.concepts.append(concept)

    def upsert_relation(self, source, target, rel_type, weight_boost=0.05):
        pass

    def update_capability(self, name, value):
        self.capabilities.append((name, value))


class _Workspace:
    def broadcast(self, **kwargs):
        pass


class _EmotionalState:
    def __init__(self):
        self.influences = []

    def receive_self_influence(self, values, **_kwargs):
        self.influences.append(values)


class _EmotionAnalyzer:
    def analyze_emotional_context(self, text):
        if "broken" in text.lower() or "wrong" in text.lower():
            return {"valence": "Negative", "arousal": "High"}
        return {"valence": "Neutral", "arousal": "Low"}


class MemoryReliabilityTests(unittest.TestCase):
    def test_meta_cognition_does_not_report_placeholder_consistency_as_measured(self):
        with tempfile.TemporaryDirectory() as directory:
            meta = MetaCognition(str(Path(directory) / "meta.json"))
            evaluation = meta.post_response_eval(
                response="A concise response.", user_input="A question."
            )

        self.assertIsNone(evaluation.consistency_score)

    def test_style_proxy_is_diagnostic_but_not_durable_reflection_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meta.json"
            meta = MetaCognition(str(path))
            meta.post_response_eval(
                response="word " * 601, user_input="Please summarize."
            )

            self.assertTrue(meta.recent_observations(n=3))
            self.assertEqual(meta.recent_reflection_observations(n=3), [])

            # The trigger-based exclusion also covers old entries whose
            # category was stored as clarity before this boundary existed.
            data = json.loads(path.read_text(encoding="utf-8"))
            data["log"][0]["category"] = "clarity"
            path.write_text(json.dumps(data), encoding="utf-8")
            reloaded = MetaCognition(str(path))

        self.assertEqual(reloaded.recent_reflection_observations(n=3), [])

    def test_significant_legacy_interaction_trace_is_not_goal_eligible(self):
        emotions = {
            name: type("Emotion", (), {"value": 0.99})()
            for name in ("satisfaction", "warmth", "enthusiasm")
        }
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {
                "emotional_state": type("State", (), {"emotions": emotions})(),
            })(),
        })()
        with tempfile.TemporaryDirectory() as directory:
            memory = EmotionalMemorySystem(organism, str(Path(directory) / "emotion.json"))
            memory.record_from_interaction("Réponds uniquement : CONNECTÉ", "A response." * 80)

            self.assertTrue(memory._state.traces)
            self.assertFalse(memory._state.traces[0]["goal_eligible"])

    def test_social_goal_topic_ignores_unqualified_memory_and_session_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            persona_dir = Path(directory)
            (persona_dir / "emotional_memory.json").write_text(json.dumps({
                "traces": [{
                    "timestamp": time.time(),
                    "description": "raw audit prompt must not become a goal",
                    "category": "interaction",
                    "perspective": "organism",
                }],
            }), encoding="utf-8")
            (persona_dir / "session_summary.json").write_text(json.dumps({
                "text": "another raw conversational summary",
            }), encoding="utf-8")

            topic = generate_social_topic(persona_dir)

            self.assertNotIn("raw audit prompt", topic)
            self.assertNotIn("raw conversational summary", topic)

    def test_social_goal_topic_accepts_explicitly_goal_eligible_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            persona_dir = Path(directory)
            (persona_dir / "emotional_memory.json").write_text(json.dumps({
                "traces": [{
                    "timestamp": time.time(),
                    "description": "verify the unresolved calibration hypothesis",
                    "category": "reflection",
                    "perspective": "organism",
                    "goal_eligible": True,
                }],
            }), encoding="utf-8")

            topic = generate_social_topic(persona_dir)

            self.assertIn("verify the unresolved calibration hypothesis", topic)

    def test_intrusion_reads_memory_dict_and_uses_supported_limit_argument(self):
        memory = _Memory()
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {
                "memory_system": memory, "_active_user_id": "fred",
            })(),
        })()
        system = MemoryIntrusionSystem(organism)

        candidates = system._search_memories(
            "a sufficiently detailed current context", owner_user_id="fred",
        )

        self.assertEqual(memory.request[1], 8)
        self.assertEqual(memory.request[2], "fred")
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].content, "A useful remembered event about the project.")
        self.assertEqual(candidates[0].owner_user_id, "fred")
        self.assertGreater(candidates[0].score, 0.8)

    def test_intrusion_fails_closed_without_an_owner(self):
        memory = _Memory()
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {
                "memory_system": memory, "_active_user_id": None,
            })(),
        })()
        system = MemoryIntrusionSystem(organism)

        self.assertEqual(
            system._search_memories("a sufficiently detailed current context"), []
        )
        self.assertFalse(hasattr(memory, "request"))

    def test_intrusion_tick_uses_the_active_users_memory_scope(self):
        memory = _Memory()
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {
                "memory_system": memory, "_active_user_id": "fred",
            })(),
            "workspace": None,
            "event_bus": None,
            "thought_stream": None,
        })()
        system = MemoryIntrusionSystem(organism)
        system._build_context_query = lambda: "a sufficiently detailed current context"

        intruded = system.tick()

        self.assertEqual(memory.request[2], "fred")
        self.assertEqual(len(intruded), 1)
        self.assertEqual(intruded[0].owner_user_id, "fred")

    def test_intrusion_filters_legacy_adapter_rows_to_explicit_owner(self):
        class _LegacyMemory:
            def retrieve_memories(self, query, limit=None):
                return [
                    {
                        "text": "A private memory owned by another user.",
                        "relevance": 0.99,
                        "owner_user_id": "other",
                    },
                    {
                        "text": "A useful remembered event about the project.",
                        "relevance": 0.9,
                        "owner_user_id": "fred",
                    },
                ]

        organism = type("Organism", (), {
            "ai_system": type("AI", (), {
                "memory_system": _LegacyMemory(), "_active_user_id": "fred",
            })(),
        })()
        system = MemoryIntrusionSystem(organism)

        candidates = system._search_memories(
            "a sufficiently detailed current context", owner_user_id="fred",
        )

        self.assertEqual([candidate.owner_user_id for candidate in candidates], ["fred"])

    def test_intrusion_candidate_keeps_memory_reference(self):
        memory = MemoryIntrusionSystem.__new__(MemoryIntrusionSystem)
        candidate = memory._score_candidate({
            "text": "A useful remembered event about the project.",
            "relevance": 0.9,
            "faiss_id": 42,
            "owner_user_id": "fred",
        }, "a sufficiently detailed current context")

        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.source_ref, "42")
        self.assertEqual(candidate.owner_user_id, "fred")

    def test_intrusion_event_includes_originating_memory_reference(self):
        captured = {}
        organism = type("Organism", (), {
            "workspace": None,
            "event_bus": type("Bus", (), {
                "emit_with_receipt": lambda _self, _event_type, payload, **_kwargs: (
                    type("Event", (), {"event_id": "intrusion-event-42"})(),
                    captured.update(payload) or 1,
                ),
            })(),
            "thought_stream": None,
        })()
        system = MemoryIntrusionSystem(organism)
        candidate = type("Candidate", (), {
            "content": "A useful remembered event about the project.",
            "topic": "remembered project event", "score": 0.9,
            "similarity": 0.9, "source_ref": "42", "owner_user_id": "fred",
        })()

        system._intrude(candidate)

        self.assertEqual(captured["source_ref"], "42")
        self.assertEqual(captured["owner_user_id"], "fred")
        self.assertEqual(captured["scope"], "user")
        self.assertNotIn("content", captured)
        self.assertEqual(candidate.source_event_id, "intrusion-event-42")

    def test_private_intrusion_is_queued_only_for_its_owner(self):
        captured = {}
        workspace_calls = []
        organism = type("Organism", (), {
            "workspace": type("Workspace", (), {
                "broadcast": lambda _self, **kwargs: workspace_calls.append(kwargs),
            })(),
            "event_bus": type("Bus", (), {
                "emit_with_receipt": lambda _self, _event_type, payload, **_kwargs: (
                    type("Event", (), {"event_id": "intrusion-event-7"})(),
                    captured.update(payload) or 1,
                ),
            })(),
            "thought_stream": type("ThoughtStream", (), {"_buffer": []})(),
        })()
        system = MemoryIntrusionSystem(organism)
        candidate = type("Candidate", (), {
            "content": "Fred's private remembered event about the project.",
            "topic": "private remembered event", "score": 0.9,
            "similarity": 0.9, "source_ref": "memory-42", "owner_user_id": "fred",
            "source_event_id": "",
        })()

        system._intrude(candidate)

        self.assertNotIn("content", captured)
        self.assertNotIn("topic", captured)
        self.assertEqual(captured["scope"], "user")
        self.assertEqual(workspace_calls, [])
        self.assertEqual(organism.thought_stream._buffer, [])
        self.assertEqual(system.consume_for_user("other"), [])
        self.assertEqual(system.consume_for_user("fred"), [candidate])
        self.assertEqual(candidate.source_event_id, "intrusion-event-7")

    def test_semantic_extractor_queues_rapid_turns_instead_of_dropping_them(self):
        memory = _Memory()
        extractor = SemanticExtractor(memory)
        extractor._parse = lambda user, response, **_kwargs: ([user], [], user, 0.1)

        extractor.extract_async("first topic", "first answer", workspace=_Workspace())
        extractor.extract_async("second topic", "second answer", workspace=_Workspace())
        extractor._queue.join()

        self.assertEqual(memory.concepts, ["first topic", "second topic"])

    def test_semantic_extractor_returns_completion_receipt_for_originating_turn(self):
        class _ReceiptMemory:
            def __init__(self):
                self.concepts = []
                self.observations = []

            def upsert_concept(self, concept, strength_boost=0.04):
                self.concepts.append(concept)
                return len(self.concepts)

            def record_observation(self, name, **kwargs):
                self.observations.append((name, kwargs))

            def upsert_relation(self, *_args, **_kwargs):
                return None

        memory = _ReceiptMemory()
        extractor = SemanticExtractor(memory)
        extractor._parse = lambda _user, _response, **_kwargs: (
            ["memory retrieval"], [], "memory retrieval", 0.2,
        )
        extractor._keyword_extract = lambda _text: ["memory retrieval"]
        receipts = []
        extractor.extract_async(
            "memory retrieval audit", "A bounded reply.",
            workspace=None, turn_id="semantic-turn-17",
            completion_callback=receipts.append,
        )
        extractor._queue.join()

        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["status"], "completed")
        self.assertEqual(receipts[0]["turn_id"], "semantic-turn-17")
        self.assertEqual(receipts[0]["concepts_parsed"], 1)
        self.assertEqual(receipts[0]["concept_upsert_calls_returned"], 1)
        self.assertEqual(receipts[0]["observation_calls_returned"], 1)

    def test_semantic_extraction_rejects_ungrounded_concepts_and_relations(self):
        extractor = SemanticExtractor(_Memory())
        source = "The camera feed enables face recognition in this interface."
        concepts = extractor._ground_concepts([
            {"name": "camera feed", "evidence": "camera feed"},
            {"name": "face recognition", "evidence": "face recognition"},
            {"name": "quantum gravity", "evidence": "quantum gravity"},
        ], source)
        relations = extractor._ground_relations([
            {"from": "camera feed", "to": "face recognition", "type": "enables",
             "evidence": "camera feed enables face recognition"},
            {"from": "camera feed", "to": "face recognition", "type": "causes",
             "evidence": "camera feed causes face recognition"},
            {"from": "quantum gravity", "to": "face recognition", "type": "related_to",
             "evidence": "quantum gravity relates to face recognition"},
        ], concepts, source)

        self.assertEqual(concepts, ["camera feed", "face recognition"])
        self.assertEqual(relations, [{
            "from": "camera feed", "to": "face recognition", "type": "enables",
        }])

    def test_keyword_fallback_extracts_french_concepts(self):
        concepts = SemanticExtractor(_Memory())._keyword_extract(
            "Je dois laver ma voiture au système de lavage automatique."
        )
        self.assertIn("voiture", concepts)
        self.assertIn("lavage", concepts)
        self.assertNotIn("voiture au", concepts)

    def test_llm_extraction_never_persists_response_only_concepts_or_relations(self):
        extractor = SemanticExtractor(_Memory(), llm_fn=lambda _prompt: json.dumps({
            "turn_kind": "topic",
            "concepts": [
                {"name": "camera movement", "evidence": "camera movement"},
                {"name": "future embodiment", "evidence": "future embodiment"},
            ],
            "relations": [{
                "from": "camera movement", "to": "future embodiment",
                "type": "enables", "evidence": "camera movement enables future embodiment",
            }],
            "dominant_topic": "future embodiment",
            "cognitive_load": 0.4,
        }))

        concepts, _, topic, _, turn_kind, _goal_signal, _goal_evidence = extractor._parse(
            "I am.",
            "Camera movement enables future embodiment. " * 20,
        )

        self.assertEqual(concepts, [])
        self.assertEqual(topic, "")
        self.assertEqual(turn_kind, "topic")

    def test_llm_semantics_are_not_unionized_with_surface_keyword_candidates(self):
        extractor = SemanticExtractor(_Memory(), llm_fn=lambda _prompt: json.dumps({
            "turn_kind": "topic",
            "concepts": [
                {"name": "semantic extractor", "evidence": "semantic extractor"},
                {"name": "profil utilisateur", "evidence": "profil utilisateur"},
                {"name": "harnais cognitif", "evidence": "harnais cognitif"},
            ],
            "relations": [],
            "dominant_topic": "harnais cognitif",
            "cognitive_load": 0.3,
        }))

        concepts, relations, topic, _, turn_kind, _goal_signal, _goal_evidence = extractor._parse(
            "Décris le rôle du semantic extractor et du profil utilisateur dans le harnais cognitif.",
            "",
        )

        self.assertEqual(concepts, [
            "semantic extractor", "profil utilisateur", "harnais cognitif",
        ])
        self.assertEqual(relations, [])
        self.assertEqual(topic, "harnais cognitif")
        self.assertEqual(turn_kind, "topic")
        self.assertNotIn("décris", concepts)
        self.assertNotIn("rôle", concepts)

    def test_semantic_observations_use_the_accepted_concept_set(self):
        class _ObservationMemory:
            def __init__(self):
                self.concepts = []
                self.observations = []

            def upsert_concept(self, concept, strength_boost=0.04):
                self.concepts.append(concept)
                return len(self.concepts)

            def record_observation(self, name, **kwargs):
                self.observations.append(name)

            def upsert_relation(self, *_args, **_kwargs):
                pass

        memory = _ObservationMemory()
        extractor = SemanticExtractor(memory)
        extractor._parse = lambda _user, _response, **_kwargs: (
            ["accepted semantic concept"], [], "accepted semantic concept", 0.2,
        )
        extractor._keyword_extract = lambda _text: [
            "accepted semantic concept", "surface wording noise",
        ]

        receipt = extractor._extract(
            "surface wording noise", "", None, None,
            turn_id="semantic-observation-1",
        )

        self.assertEqual(memory.concepts, ["accepted semantic concept"])
        self.assertEqual(memory.observations, ["accepted semantic concept"])
        self.assertEqual(receipt["observation_calls_returned"], 1)

    def test_semantic_extraction_receipt_confirms_sqlite_commits(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = SemanticMemory(str(Path(directory) / "semantic.sqlite"))
            response = json.dumps({
                "turn_kind": "topic",
                "concepts": [
                    {"name": "robot cognition", "evidence": "robot cognition"},
                    {"name": "semantic memory", "evidence": "semantic memory"},
                ],
                "relations": [{
                    "from": "robot cognition", "to": "semantic memory",
                    "type": "enables",
                    "evidence": "robot cognition enables semantic memory",
                }],
                "dominant_topic": "robot cognition",
                "cognitive_load": 0.2,
            })
            extractor = SemanticExtractor(memory, llm_fn=lambda _prompt: response)

            receipt = extractor._extract(
                "robot cognition enables semantic memory", "", None, None,
                turn_id="semantic-sqlite-commit-1",
            )

            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(receipt["persistence_status"], "confirmed")
            self.assertEqual(receipt["concepts_persisted"], 2)
            self.assertEqual(receipt["observations_persisted"], 2)
            self.assertEqual(receipt["relations_persisted"], 1)
            self.assertEqual(memory.concept_count(), 2)
            self.assertEqual(memory.relation_count(), 1)

    def test_semantic_extractor_does_not_persist_heuristic_capability_scores(self):
        memory = _Memory()
        extractor = SemanticExtractor(memory)
        extractor._parse = lambda _user, _response: ([], [], "", 0.3)
        extractor._extract(
            "", "", {"clarity": 1.0, "depth": 0.5, "alignment": 0.5,
                     "confidence": 0.5}, None,
        )

        self.assertEqual(memory.capabilities, [])

    def test_legacy_semantic_capability_scores_migrate_as_unmeasured(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "semantic.sqlite"
            conn = sqlite3.connect(database)
            try:
                conn.execute(
                    "CREATE TABLE capabilities (name TEXT PRIMARY KEY, confidence REAL, "
                    "trend REAL, sample_count INTEGER, last_updated REAL)"
                )
                conn.execute(
                    "INSERT INTO capabilities VALUES ('reasoning', 0.83, 0.12, 7, 123.0)"
                )
                conn.commit()
            finally:
                conn.close()

            memory = SemanticMemory(str(database))
            capability = memory.get_capabilities()["reasoning"]

            self.assertEqual(capability["confidence"], 0.83)
            self.assertEqual(capability["sample_count"], 7)
            self.assertEqual(capability["validated_sample_count"], 0)
            self.assertEqual(capability["measurement_status"], "unmeasured_legacy_or_proxy_updates")

    def test_capability_consolidation_does_not_fabricate_new_samples(self):
        from cognition.semantic_consolidator import SemanticConsolidator

        class _Capabilities:
            updates = []

            def get_capabilities(self):
                return {"reasoning": {"confidence": 0.8, "trend": 0.5, "sample_count": 4}}

            def update_capability(self, name, score):
                self.updates.append((name, score))

        memory = _Capabilities()
        consolidator = object.__new__(SemanticConsolidator)
        consolidator._memory = memory

        self.assertEqual(consolidator._consolidate_capabilities(), 0)
        self.assertEqual(memory.updates, [])

    def test_user_affect_uses_confident_empathy_read_and_requires_repeated_evidence(self):
        emotional_state = _EmotionalState()
        read = type("Read", (), {
            "valence": "negative", "arousal": "high", "confidence": 0.82,
            "dominant_emotion": "frustrated", "source": "llm",
            "scope": "self",
            "timestamp": time.time(),
        })()
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {"emotional_state": emotional_state})(),
            "_last_user_affect_read": read,
            "_last_user_affect_user_id": "fred",
        })()
        with tempfile.TemporaryDirectory() as directory:
            memory = EmotionalMemorySystem(organism, str(Path(directory) / "emotion.json"))
            memory.record_from_interaction("That answer is wrong and frustrating.", "A short reply", "fred")

            self.assertEqual(memory._state.traces[0]["perspective"], "user")
            self.assertEqual(memory._state.traces[0]["evidence_source"], "llm")
            self.assertAlmostEqual(memory._state.traces[0]["confidence"], 0.82)
            self.assertEqual(memory.compute_residue().total_weight, 0.0)

            memory.record_from_interaction("I am still frustrated.", "A reply", "fred")
            memory.on_user_arrival("fred")
            self.assertTrue(emotional_state.influences)

    def test_low_confidence_affect_does_not_prime_arrival(self):
        emotional_state = _EmotionalState()
        read = type("Read", (), {
            "valence": "negative", "arousal": "high", "confidence": 0.55,
            "dominant_emotion": "frustrated", "source": "heuristic",
            "timestamp": time.time(),
        })()
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {"emotional_state": emotional_state})(),
            "_last_user_affect_read": read,
            "_last_user_affect_user_id": "fred",
        })()
        with tempfile.TemporaryDirectory() as directory:
            memory = EmotionalMemorySystem(organism, str(Path(directory) / "emotion.json"))
            memory.record_from_interaction("I feel bad.", "A reply", "fred")
            memory.record_from_interaction("Still bad.", "A reply", "fred")
            memory.on_user_arrival("fred")

        self.assertEqual(emotional_state.influences, [])

    def test_affect_calibration_uses_only_matched_explicit_self_reports_and_persists(self):
        read = type("Read", (), {
            "valence": "negative", "arousal": "medium", "confidence": 0.9,
            "dominant_emotion": "sad", "source": "heuristic",
            "source_text": "I feel happy and content.", "timestamp": time.time(),
        })()
        organism = type("Organism", (), {
            "_last_user_affect_read": read,
            "_last_user_affect_user_id": "fred",
        })()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "emotion.json"
            memory = EmotionalMemorySystem(organism, str(path))
            for _ in range(3):
                memory.record_from_interaction("I feel happy and content.", "A reply", "fred")

            calibrated = memory.calibrate_affect_read("fred", read)
            stored = json.loads(path.read_text(encoding="utf-8"))

            self.assertAlmostEqual(calibrated, 2 / 7)
            self.assertEqual(stored["affect_calibration"]["fred:heuristic"], {
                "samples": 3, "correct": 0,
            })
            reloaded = EmotionalMemorySystem(organism, str(path))
            self.assertAlmostEqual(reloaded.calibrate_affect_read("fred", read), 2 / 7)

    def test_affect_calibration_ignores_unmatched_and_ambiguous_text(self):
        read = type("Read", (), {
            "valence": "negative", "arousal": "medium", "confidence": 0.9,
            "dominant_emotion": "sad", "source": "llm",
            "source_text": "The answer is wrong.", "timestamp": time.time(),
        })()
        organism = type("Organism", (), {
            "_last_user_affect_read": read,
            "_last_user_affect_user_id": "fred",
        })()
        with tempfile.TemporaryDirectory() as directory:
            memory = EmotionalMemorySystem(organism, str(Path(directory) / "emotion.json"))
            memory.record_from_interaction("The answer is wrong.", "A reply", "fred")
            self.assertEqual(memory._state.affect_calibration, {})
            self.assertEqual(memory.calibrate_affect_read("fred", read), 0.9)

    def test_lexical_self_report_does_not_replace_semantic_affect_result(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = EmotionalMemorySystem(type("Organism", (), {})(), str(Path(directory) / "emotion.json"))
            organism = type("Organism", (), {"emotional_memory": memory})()
            engine = EmpathyEngine(
                organism, llm=None,
                multilingual_classifier_factory=lambda: type("Classifier", (), {
                    "classify": lambda _self, _text: type("Classification", (), {
                        "valence": "neutral", "confidence": 0.0,
                        "scope": "self", "scope_margin": 0.2,
                    })(),
                })(),
            )
            llm_calls = []
            engine._llm_read = lambda *_args: llm_calls.append(True)

            read = engine.read_user("fred", "Je me sens épuisé et inquiet.")
            engine._affect_queue.join()

            self.assertEqual(read.valence, "unassessed")
            self.assertEqual(read.source, "unassessed")
            self.assertEqual(read.confidence, 0.0)
            self.assertEqual(llm_calls, [])

    def test_explicit_affect_language_cases_distinguish_self_reports_from_context(self):
        cases = {
            "I'm feeling relieved.": "positive",
            "Je vais bien.": "positive",
            "Je ne me sens pas bien.": "negative",
            "Je suis déçue.": "negative",
            "I'm not happy today.": "negative",
            "That answer is wrong.": None,
            "Je parle d'une personne épuisée.": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(EmotionalMemorySystem._explicit_self_report(text), expected)

    def test_affect_read_flows_into_persisted_emotional_memory_and_calibration(self):
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {"emotional_state": type("State", (), {"emotions": {}})()})(),
        })()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "emotion.json"
            memory = EmotionalMemorySystem(organism, str(path))
            organism.emotional_memory = memory
            engine = EmpathyEngine(
                organism, llm=None,
                multilingual_classifier_factory=lambda: type("Classifier", (), {
                    "classify": lambda _self, _text: type("Classification", (), {
                        "valence": "negative", "confidence": 0.71,
                        "scope": "self", "scope_margin": 0.2,
                    })(),
                })(),
            )

            read = engine.read_user("fred", "Je me sens épuisé et inquiet.")
            engine._affect_queue.join()
            memory.record_from_interaction("Je me sens épuisé et inquiet.", "Je comprends.", "fred")

            self.assertEqual(read.source, "multilingual_embedding")
            self.assertEqual(memory._state.affect_calibration["fred:multilingual_embedding"], {
                "samples": 1, "correct": 1,
            })
            self.assertEqual(memory._state.traces[0]["perspective"], "user")
            self.assertEqual(memory._state.traces[0]["evidence_source"], "multilingual_embedding")
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["affect_calibration"]["fred:multilingual_embedding"]["correct"], 1)

    def test_multilingual_affect_is_background_and_does_not_call_chat_llm(self):
        class _Classifier:
            def classify(self, _text):
                return type("Classification", (), {
                    "valence": "negative", "confidence": 0.71,
                    "scope": "self", "scope_margin": 0.2,
                })()

        engine = EmpathyEngine(
            type("Organism", (), {})(),
            llm=type("LLM", (), {"generate_bare": lambda *_args, **_kwargs: self.fail("chat LLM must not be called")})(),
            multilingual_classifier_factory=_Classifier,
        )

        read = engine.read_user("nino", "Estoy agotado y preocupado.")
        engine._affect_queue.join()

        self.assertEqual(read.valence, "negative")
        self.assertEqual(read.source, "multilingual_embedding")
        self.assertAlmostEqual(read.confidence, 0.71)

    def test_empathy_does_not_infer_emotion_or_stance_from_surface_words(self):
        engine = EmpathyEngine(type("Organism", (), {})(), llm=None)
        read = engine.read_user("fred", "I wonder if this is fascinating.", turn_id="turn-42")

        self.assertEqual(read.source, "unassessed")
        self.assertEqual(read.dominant_emotion, "unassessed")
        self.assertEqual(read.signals, [])
        self.assertEqual(read.turn_id, "turn-42")
        self.assertEqual(engine.get_model("fred").session_valence, [])
        self.assertEqual(engine.get_prompt_fragment("fred"), "")

    def test_legacy_conversation_appraisal_abstains_for_unverified_text_in_any_language(self):
        from cognition.ai_system import EnhancedMemorySystem

        samples = (
            "I am happy, but also worried and frustrated!",
            "Je suis heureux, puis inquiet et frustré.",
            "Estoy feliz, pero también preocupado.",
            "Oggi mi sento triste e stanco.",
            "今日は悲しくて疲れています。",
            "我今天很高兴，但也很担心。",
        )
        for text in samples:
            with self.subTest(text=text):
                result = EnhancedMemorySystem.analyze_emotional_context(None, text)
                self.assertEqual(result["valence"], "Unassessed")
                self.assertEqual(result["arousal"], "Unassessed")
                self.assertEqual(result["source"], "unassessed")

    def test_memory_persistence_keeps_unassessed_affect_as_null(self):
        from cognition.ai_system import EnhancedMemorySystem

        saved = []
        memory = object.__new__(EnhancedMemorySystem)
        memory._lock = threading.RLock()
        memory.persistence = type("Persistence", (), {
            "add_memory": lambda _self, row: saved.append(dict(row)) or 7,
        })()
        memory.faiss_index = None
        memory._counter = 0
        memory.config = type("Config", (), {
            "faiss": type("Faiss", (), {"save_interval": 100})(),
        })()

        self.assertTrue(memory.add_memory(
            "Conversation with no measured affect.",
            emotional_valence=None, arousal_level=None,
        ))
        self.assertIsNone(saved[0]["emotional_valence"])
        self.assertIsNone(saved[0]["arousal_level"])

    def test_semantic_user_affect_does_not_overwrite_lumina_self_affect(self):
        updates = []

        class _EmotionalState:
            def update_from_interaction(self, valence, arousal, **kwargs):
                updates.append((valence, arousal, kwargs))

        classifier = lambda: type("Classifier", (), {
            "classify": lambda _self, _text: type("Classification", (), {
                "valence": "negative", "confidence": 0.74,
                "scope": "self", "scope_margin": 0.2,
            })(),
        })()
        organism = type("Organism", (), {
            "ai_system": type("AI", (), {"emotional_state": _EmotionalState()})(),
        })()
        engine = EmpathyEngine(
            organism, llm=None, multilingual_classifier_factory=classifier,
        )

        read = engine.read_user("fred", "A semantically negative example.", turn_id="turn-affect-9")
        engine._affect_queue.join()

        self.assertEqual(read.source, "multilingual_embedding")
        self.assertEqual(updates, [])
        self.assertEqual(read.turn_id, "turn-affect-9")
        self.assertEqual(read.scope, "self")
        self.assertEqual(engine.get_model("fred").session_valence[-1], 0.0)

    def test_semantic_posture_is_separate_from_affect_and_scoped_to_turn(self):
        engine = EmpathyEngine(type("Organism", (), {})(), llm=None)
        read = engine.read_user(
            "fred",
            "No estoy de acuerdo con esa conclusión; revisa las pruebas.",
            interaction_appraisal={
                "status": "classified", "stance": "challenging",
                "source": "cross_lingual_semantic_centroid", "top_similarity": 0.81,
            },
            turn_id="turn-semantic-1",
        )

        self.assertEqual(read.source, "unassessed")
        self.assertEqual(read.dominant_emotion, "unassessed")
        self.assertEqual(read.signals, ["challenging"])
        self.assertEqual(read.posture_source, "cross_lingual_semantic_centroid")
        self.assertEqual(read.turn_id, "turn-semantic-1")
        fragment = engine.get_prompt_fragment("fred").casefold()
        self.assertIn("semantic communicative-posture estimate", fragment)
        self.assertNotIn("skeptical", fragment)

    def test_async_affect_appends_sourced_observation_without_overwriting_prior_turn(self):
        started = threading.Event()
        release = threading.Event()

        class _PositiveClassifier:
            def classify(self, _text):
                started.set()
                release.wait(timeout=2.0)
                return type("Classification", (), {
                    "valence": "positive", "confidence": 0.71,
                    "scope": "self", "scope_margin": 0.2,
                })()

        memory = type("Memory", (), {
            "_explicit_self_report": staticmethod(lambda _text: None),
        })()
        engine = EmpathyEngine(
            type("Organism", (), {"emotional_memory": memory})(), llm=None,
            multilingual_classifier_factory=_PositiveClassifier,
        )
        earlier = engine.read_user("fred", "First message with no stated mood.")
        self.assertTrue(started.wait(timeout=2.0))
        earlier_generation = engine._affect_generation["fred"]
        current = engine.read_user("fred", "Second message with no stated mood.")
        release.set()
        engine._affect_queue.join()

        model = engine.get_model("fred")
        self.assertGreater(engine._affect_generation["fred"], earlier_generation)
        self.assertEqual(model.session_valence, [1.0])
        self.assertEqual(len(model.session_valence_timestamps), 1)
        self.assertEqual(current.source, "multilingual_embedding")
        self.assertEqual(earlier.source, "unassessed")

    def test_unassessed_affect_does_not_mutate_relational_emotion_or_style(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = RelationalMemorySystem(str(Path(directory) / "relations.json"))
            before = memory.get_or_create("fred")
            before_score = before.relationship_score

            memory.record_exchange(
                "fred", "I wonder if this is fascinating.", "A reply.",
                valence=None, arousal=None, communication_posture=None,
            )

            relationship = memory.get_or_create("fred")
            self.assertEqual(relationship.emotional_arc, [])
            self.assertEqual(relationship.relationship_score, before_score)
            self.assertEqual(relationship.communication_prefs, {})

            memory.record_exchange(
                "fred", "No estoy de acuerdo; revisa los datos.", "A reply.",
                valence=None, arousal=None, communication_posture="challenging",
            )
            self.assertEqual(relationship.emotional_arc, [])
            self.assertGreater(relationship.communication_prefs["analytical"], 0.5)

    def test_active_empathy_does_not_default_an_unknown_turn_to_exploration(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = ActiveEmpathy(
                type("Organism", (), {})(), str(Path(directory) / "active.json"),
            )
            read = type("AffectRead", (), {
                "signals": [], "valence": "unassessed", "source": "unassessed",
                "dominant_emotion": "unassessed",
            })()

            intent = engine.generate_care("fred", read, None)

            self.assertEqual(intent.care_posture, "Use a respectful, attentive tone.")
            self.assertFalse(intent.is_proactive)
            self.assertNotIn("curiosity", intent.dominant_need.casefold())

    def test_active_empathy_guidance_does_not_claim_lumina_feels_or_infer_unspoken_need(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = ActiveEmpathy(
                type("Organism", (), {})(), str(Path(directory) / "active.json"),
            )
            read = type("AffectRead", (), {
                "signals": ["challenging"], "valence": "negative",
                "source": "multilingual_embedding", "dominant_emotion": "unassessed",
            })()
            intent = engine.generate_care("fred", read, None)
            engine._state.investments["fred"]["interactions"] = 12
            fragment = engine.prompt_fragment("fred").casefold()

        self.assertFalse(intent.is_proactive)
        self.assertIn("response-posture guidance", fragment)
        self.assertIn("not a measurement of lumina's current affect", fragment)
        self.assertIn("recorded interaction count: 12", fragment)
        self.assertNotIn("i sense something beneath", fragment)
        self.assertNotIn("my care for them", fragment)

    def test_newer_turn_is_not_overwritten_by_stale_multilingual_result(self):
        class _NeutralClassifier:
            def classify(self, _text):
                return type("Classification", (), {
                    "valence": "neutral", "confidence": 0.0,
                    "scope": "self", "scope_margin": 0.2,
                })()

        engine = EmpathyEngine(
            type("Organism", (), {})(), llm=None,
            multilingual_classifier_factory=_NeutralClassifier,
        )
        older = engine.read_user("fred", "First neutral turn.")
        older_generation = engine._affect_generation["fred"]
        newer = engine.read_user("fred", "Second neutral turn.")
        newer_generation = engine._affect_generation["fred"]
        engine._affect_queue.join()
        newer_state = (newer.valence, newer.source)

        engine._apply_multilingual_classification(
            "fred", older.source_text, older.timestamp, older_generation,
            type("Classification", (), {
                "valence": "negative", "confidence": 0.8,
                "scope": "self", "scope_margin": 0.2,
            })(),
        )

        self.assertGreater(newer_generation, older_generation)
        self.assertEqual((newer.valence, newer.source), newer_state)


if __name__ == "__main__":
    unittest.main()
