"""Regression tests for goal preservation in practical decisions."""
import ast
from pathlib import Path
import sys
import time
from types import ModuleType
import unittest
from unittest.mock import patch

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules["cognition"] = package

from cognition.goal_means_reasoning import (
    analysis_prompt, goal_means_contract, guarded_response, is_analysis_followup,
    parse_analysis, classify_goal_means_intent, _GOAL_MEANS_ROUTER_CACHE,
    corroborate_goal_means_route,
    goal_means_scope_skip_status,
    _GOAL_MEANS_POSITIVE_EXAMPLES, _GOAL_MEANS_NEGATIVE_EXAMPLES,
    _ABSTRACT_REASONING_POSITIVE_EXAMPLES, _ABSTRACT_REASONING_NEGATIVE_EXAMPLES,
)
from cognition.abstract_reasoning_engine import AbstractReasoningEngine, ReasoningResult


class GoalMeansReasoningTests(unittest.TestCase):
    def test_classified_decision_corroborates_only_positive_goal_means_boundary(self):
        decision = {
            "status": "classified", "kind": "decision",
            "source": "cross_lingual_semantic_centroid",
            "top_similarity": 0.7542, "margin": 0.1606,
            "embedding_space": "nomic_v1.5",
        }
        boundary = {
            "status": "semantic_non_action_or_low_evidence", "route": "skip",
            "positive_similarity": 0.6204, "negative_similarity": 0.5598,
            "margin": 0.0606,
            "embedding_space": "nomic_v1.5",
            "abstract_reasoning": {"route": "skip"},
        }
        routed = corroborate_goal_means_route(boundary, decision)
        assert routed["route"] == "analyze"
        assert routed["status"] == "semantic_action_candidate_corroborated"
        assert routed["base_route"] == "skip"
        assert routed["route_corroboration"]["semantic_turn_kind"] == "decision"
        assert routed["route_corroboration"]["embedding_space_matched"] is True

    def test_decision_corroboration_does_not_promote_weak_or_abstract_routes(self):
        decision = {
            "status": "classified", "kind": "decision",
            "source": "cross_lingual_semantic_centroid",
            "top_similarity": 0.7542, "margin": 0.1606,
            "embedding_space": "nomic_v1.5",
        }
        weak = {
            "status": "semantic_non_action_or_low_evidence", "route": "skip",
            "positive_similarity": 0.55, "margin": 0.10,
            "embedding_space": "nomic_v1.5",
            "abstract_reasoning": {"route": "skip"},
        }
        abstract = {
            "status": "semantic_non_action_or_low_evidence", "route": "skip",
            "positive_similarity": 0.6204, "margin": 0.0606,
            "embedding_space": "nomic_v1.5",
            "abstract_reasoning": {"route": "analyze"},
        }
        assert corroborate_goal_means_route(weak, decision)["route"] == "skip"
        assert corroborate_goal_means_route(abstract, decision)["route"] == "skip"
        assert corroborate_goal_means_route(
            {**weak, "positive_similarity": 0.62},
            {**decision, "source": "unverified"},
        )["route"] == "skip"
        near_boundary = {
            **weak,
            "positive_similarity": 0.6204,
            "margin": 0.0606,
        }
        assert corroborate_goal_means_route(
            {**near_boundary, "embedding_space": "quality-space-a"},
            {**decision, "embedding_space": "quality-space-b"},
        )["route"] == "skip"
        assert corroborate_goal_means_route(
            {key: value for key, value in near_boundary.items() if key != "embedding_space"},
            {key: value for key, value in decision.items() if key != "embedding_space"},
        )["route"] == "skip"

    def test_source_backed_focus_and_workspace_routes_skip_goal_means(self):
        assert goal_means_scope_skip_status(current_focus=True) == (
            "skipped_current_focus_report_scope"
        )
        assert goal_means_scope_skip_status(focus_progress=True) == (
            "skipped_focus_progress_report_scope"
        )
        assert goal_means_scope_skip_status(workspace_state=True) == (
            "skipped_workspace_state_report_scope"
        )
        assert goal_means_scope_skip_status(active_goal_plan_state=True) == (
            "skipped_active_goal_plan_report_scope"
        )
        assert goal_means_scope_skip_status() == ""

    def test_delegated_conversation_choice_skips_practical_action_analysis(self):
        semantic_kind = {"status": "classified", "kind": "delegated_choice"}
        assert goal_means_scope_skip_status(
            semantic_turn_kind=semantic_kind,
            has_recent_dialogue=False,
        ) == "skipped_delegated_conversational_choice_scope"
        assert goal_means_scope_skip_status(
            semantic_turn_kind=semantic_kind,
            has_recent_dialogue=True,
        ) == "skipped_delegated_conversational_choice_scope"

    def test_contextually_resolved_dialogue_selection_skips_action_analysis_without_adjacent_relation(self):
        # A previous offer was resolved through contextual selection, although
        # the separate adjacent-relation classifier did not select a relation.
        # Goal-Means must not reinterpret that dialogue act as a physical plan.
        assert goal_means_scope_skip_status(
            semantic_turn_kind={"status": "classified", "kind": "selection"},
            has_recent_dialogue=True,
            adjacent_dialogue_relation_selected=False,
            dialogue_selection_turn=True,
        ) == "skipped_dialogue_selection_scope"

        # The same semantic label without a contextual dialogue receipt remains
        # eligible for the real-world decision analyzer.
        assert goal_means_scope_skip_status(
            semantic_turn_kind={"status": "classified", "kind": "selection"},
            has_recent_dialogue=True,
            adjacent_dialogue_relation_selected=False,
        ) == ""

    def test_prior_answer_operations_do_not_enter_real_world_goal_means(self):
        for semantic_kind in (
            {"status": "classified", "kind": "prior_answer_revision"},
            {"status": "classified", "kind": "prior_answer_content_recall"},
        ):
            assert goal_means_scope_skip_status(
                semantic_turn_kind=semantic_kind,
                has_recent_dialogue=True,
            ) == "skipped_dialogue_content_operation_scope"

        # A low-margin but semantically action-oriented turn still reaches the
        # real-world decision analysis, as in the 150 m car-wash scenario.
        assert goal_means_scope_skip_status(
            semantic_turn_kind={
                "status": "uncertain", "kind": "uncertain",
                "top_kind": "decision", "top_similarity": 0.7458,
            },
            has_recent_dialogue=True,
        ) == ""
    def test_goal_means_yields_to_semantic_follow_up_when_exchange_exists(self):
        # A near-tie is explicitly uncertain, but follow_up is still the
        # leading semantic act. It must not be sent to a concrete-action
        # analyzer that has no authority over the adjacent conversation.
        uncertain_follow_up = {
            "status": "uncertain", "kind": "uncertain", "top_kind": "follow_up",
            "scores": {"follow_up": 0.7326, "retrieval": 0.7322, "decision": 0.7000},
        }
        assert goal_means_scope_skip_status(
            semantic_turn_kind=uncertain_follow_up, has_recent_dialogue=True,
        ) == "skipped_dialogue_follow_up_scope"

        classified_follow_up = {"status": "classified", "kind": "follow_up"}
        assert goal_means_scope_skip_status(
            semantic_turn_kind=classified_follow_up, has_recent_dialogue=True,
        ) == "skipped_dialogue_follow_up_scope"

        # A genuine action decision keeps the Goal-Means safety analysis, even
        # when dialogue history exists; an uncertain non-follow-up also keeps
        # the established conservative route.
        decision = {"status": "classified", "kind": "decision"}
        uncertain_decision = {
            "status": "uncertain", "kind": "uncertain", "top_kind": "decision",
            "scores": {"decision": 0.71, "topic": 0.69},
        }
        assert goal_means_scope_skip_status(
            semantic_turn_kind=decision, has_recent_dialogue=True,
        ) == ""
        assert goal_means_scope_skip_status(
            semantic_turn_kind=uncertain_decision, has_recent_dialogue=True,
        ) == ""
        assert goal_means_scope_skip_status(
            semantic_turn_kind=classified_follow_up, has_recent_dialogue=False,
        ) == ""

        independent_topic = {"status": "classified", "kind": "independent_topic"}
        assert goal_means_scope_skip_status(
            semantic_turn_kind=independent_topic, has_recent_dialogue=True,
        ) == "skipped_independent_conversational_topic_scope"
        assert goal_means_scope_skip_status(
            semantic_turn_kind=independent_topic,
            has_recent_dialogue=False,
        ) == ""
        # A nearby exchange alone cannot disable practical decision analysis.
        assert goal_means_scope_skip_status(
            semantic_turn_kind=independent_topic,
            has_recent_dialogue=True,
            adjacent_dialogue_relation_selected=False,
        ) == "skipped_independent_conversational_topic_scope"
        assert goal_means_scope_skip_status(
            semantic_turn_kind=decision,
            has_recent_dialogue=True,
            adjacent_dialogue_relation_selected=True,
        ) == ""

    def test_goal_means_yields_to_semantic_continuing_commitment_only_with_dialogue(self):
        assert goal_means_scope_skip_status(
            semantic_turn_kind={"status": "uncertain", "top_kind": "instruction"},
            has_recent_dialogue=True,
            continuing_commitment_candidate=True,
        ) == "skipped_continuing_commitment_dialogue_scope"

        # A fresh action decision must keep the existing practical validator.
        assert goal_means_scope_skip_status(
            semantic_turn_kind={"status": "uncertain", "top_kind": "decision"},
            has_recent_dialogue=True,
            continuing_commitment_candidate=False,
        ) == ""
        assert goal_means_scope_skip_status(
            semantic_turn_kind={"status": "uncertain", "top_kind": "instruction"},
            has_recent_dialogue=False,
            continuing_commitment_candidate=True,
        ) == ""

    def test_semantic_router_uses_vector_margin_and_routes_uncertainty_to_analysis(self):
        class FakeEmbedder:
            embedding_space_id = "test-semantic-space"

            def __init__(self):
                self.encoded_batches = []

            def encode_interactive_with_metadata(self, texts):
                if isinstance(texts, str):
                    texts = [texts]
                    single = True
                else:
                    single = False
                self.encoded_batches.append(list(texts))
                rows = []
                for text in texts:
                    if text in _GOAL_MEANS_POSITIVE_EXAMPLES:
                        rows.append([1.0, 0.0, 0.0, 0.0])
                    elif text in _GOAL_MEANS_NEGATIVE_EXAMPLES:
                        rows.append([0.0, 1.0, 0.0, 0.0])
                    elif text in _ABSTRACT_REASONING_POSITIVE_EXAMPLES:
                        rows.append([0.0, 0.0, 1.0, 0.0])
                    elif text in _ABSTRACT_REASONING_NEGATIVE_EXAMPLES:
                        rows.append([0.0, 0.0, 0.0, 1.0])
                    elif text == "action-like":
                        rows.append([0.8, 0.2, 0.0, 0.0])
                    elif text == "boundary":
                        rows.append([0.710, 0.704, 0.0, 0.0])
                    elif text == "abstract-like":
                        rows.append([0.0, 0.0, 0.8, 0.2])
                    else:
                        rows.append([0.2, 0.98, 0.0, 0.0])
                values = np.asarray(rows, dtype="float64")
                return (values[0] if single else values), self.embedding_space_id

        _GOAL_MEANS_ROUTER_CACHE.clear()
        positive = classify_goal_means_intent("action-like", embedder=FakeEmbedder())
        boundary = classify_goal_means_intent("boundary", embedder=FakeEmbedder())
        factual = classify_goal_means_intent("factual", embedder=FakeEmbedder())

        self.assertEqual(positive["status"], "semantic_action_candidate")
        self.assertEqual(positive["route"], "analyze")
        self.assertEqual(boundary["status"], "semantic_boundary_uncertain")
        self.assertEqual(boundary["route"], "analyze")
        self.assertEqual(factual["status"], "semantic_non_action_or_low_evidence")
        self.assertEqual(factual["route"], "skip")
        self.assertIn("not a probability", positive["score_semantics"])

    def test_goal_and_abstract_routes_share_one_semantic_query_embedding(self):
        class FakeEmbedder:
            embedding_space_id = "test-shared-semantic-space"

            def __init__(self):
                self.calls = []

            def encode_interactive_with_metadata(self, texts):
                self.calls.append(list(texts) if not isinstance(texts, str) else [texts])
                if isinstance(texts, str):
                    texts = [texts]
                    single = True
                else:
                    single = False
                rows = []
                for text in texts:
                    if text in _GOAL_MEANS_POSITIVE_EXAMPLES:
                        rows.append([1, 0, 0, 0])
                    elif text in _GOAL_MEANS_NEGATIVE_EXAMPLES:
                        rows.append([0, 1, 0, 0])
                    elif text in _ABSTRACT_REASONING_POSITIVE_EXAMPLES:
                        rows.append([0, 0, 1, 0])
                    elif text in _ABSTRACT_REASONING_NEGATIVE_EXAMPLES:
                        rows.append([0, 0, 0, 1])
                    elif text == "factual":
                        rows.append([0, 1, 0, 0])
                    else:
                        rows.append([0, 0, 0.8, 0.2])
                vectors = np.asarray(rows, dtype="float64")
                return (vectors[0] if single else vectors), self.embedding_space_id

        _GOAL_MEANS_ROUTER_CACHE.clear()
        embedder = FakeEmbedder()
        result = classify_goal_means_intent("abstract-like", embedder=embedder)

        assert len(embedder.calls) == 1
        assert "abstract-like" in embedder.calls[0]
        assert result["abstract_reasoning"]["route"] == "analyze"
        assert result["abstract_reasoning"]["status"] == "semantic_abstract_candidate"
        assert "not a probability" in result["abstract_reasoning"]["score_semantics"]

        non_abstract = classify_goal_means_intent("factual", embedder=embedder)
        assert non_abstract["abstract_reasoning"]["route"] == "skip"
        assert len(embedder.calls) == 2
        assert embedder.calls[1] == ["factual"]

    def test_unavailable_semantic_router_does_not_force_auxiliary_analysis(self):
        class UnavailableEmbedder:
            embedding_space_id = "unavailable-space"

            def encode_interactive_with_metadata(self, _texts):
                raise TimeoutError("embedding service unavailable")

        _GOAL_MEANS_ROUTER_CACHE.clear()
        result = classify_goal_means_intent(
            "Should I go by car or on foot?", embedder=UnavailableEmbedder(),
        )

        assert result["status"] == "router_unavailable"
        assert result["route"] == "skip"
        assert result["reason_code"] == "TimeoutError"
        assert "in-band Goal-Means contract" in result["score_semantics"]
        assert result["abstract_reasoning"]["route"] == "skip"

    def test_abstract_reasoning_semantic_gate_skips_non_abstract_and_unavailable(self):
        engine = AbstractReasoningEngine(None, None)
        assert engine._score_abstractness(
            "Quelle est la mesure ?",
            semantic_gate={"route": "skip", "positive_similarity": 0.95},
        ) == 0.0
        assert engine._score_abstractness(
            "A conceptual question",
            semantic_gate={"route": "skip", "reason_code": "QualityEndpointBackoff"},
        ) == 0.0

    def test_semantic_protocol_is_injected_independent_of_wording(self):
        question = (
            "je dois aller laver ma voiture et le lavage auto se trouve a 150 "
            "metres dois'je prendre ma voiture"
        )
        contract = goal_means_contract(question)
        self.assertIn("advice, choose an action, or plan", contract)
        self.assertIn("factual questions, research requests", contract)
        self.assertIn("advice, choose an action, or plan", goal_means_contract("Parlons de musique."))

    def test_deferred_selector_uses_semantic_applicability_field(self):
        self.assertIn("do not use keyword lists, phrase matching", analysis_prompt("J'ai faim."))
        not_applicable = parse_analysis('{"applicable": false, "primary_goal": "", "options": []}')
        self.assertIsNotNone(not_applicable)
        self.assertFalse(not_applicable.applicable)

    def test_contract_orders_goal_and_prerequisites_before_preferences(self):
        contract = goal_means_contract("Should I take route A or route B?")
        self.assertIn("preserve the user's actual outcome", contract)
        self.assertIn("must be present", contract)
        self.assertIn("Reject an option", contract)
        self.assertIn("Treat unknown conditions as unknown", contract)
        self.assertIn(
            'decision-maker is named "Fred"',
            analysis_prompt("Dois-je y aller ?", agent_name="Fred"),
        )

    def test_structured_analysis_exposes_feasibility_to_final_generation(self):
        raw = '''```json
        {
          "primary_goal": "deliver the package",
          "required_conditions": ["the package must reach the destination"],
          "options": [
            {"name": "leave it at home", "agent_at_execution_location": true, "patient_at_execution_location": false, "required_resources_available": true, "feasible": true, "reason": "the package does not move"},
            {"name": "carry it", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "feasible": false, "reason": "the package reaches the destination"}
          ],
          "recommended_option": "carry it",
          "decisive_reason": "the package must move"
        }
        ```'''
        analysis = parse_analysis(raw)
        fragment = analysis.prompt_fragment()
        self.assertIn("Primary intended outcome: deliver the package", fragment)
        self.assertIn("Option leave it at home: INFEASIBLE", fragment)
        self.assertIn("Recommendation: carry it", fragment)
        self.assertIn("Decisive reason: the package reaches the destination", fragment)
        self.assertIn("logical AND of all four fields", analysis_prompt("Should I go?"))
        self.assertIn("neutral action phrases from the user's perspective", analysis_prompt("Should I go?"))
        self.assertIn('never as Lumina\'s or the user\'s first-', analysis_prompt("Should I go?"))

    def test_guard_replaces_a_recommendation_that_reverses_feasibility(self):
        raw = '''{
          "primary_goal": "réparer le vélo",
          "options": [
            {"name": "à pied", "agent_at_execution_location": true, "patient_at_execution_location": false, "required_resources_available": true, "reason": "Le vélo resterait sur place."},
            {"name": "avec le vélo", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "reason": "Le vélo arrive à l'atelier."}
          ],
          "recommended_option": "à pied"
        }'''
        analysis = parse_analysis(raw)
        response, replaced = guarded_response(
            "Je vous recommande d'y aller à pied car il fait beau.",
            analysis,
            "Je dois réparer mon vélo chez le réparateur, est-ce que j'y vais à pied ou avec le vélo ?",
        )
        self.assertTrue(replaced)
        self.assertIn("avec le vélo", response)
        self.assertNotIn("il fait beau", response)

    def test_agent_physical_limit_can_make_an_option_infeasible(self):
        analysis = parse_analysis('''{
          "primary_goal": "intercepter un objet",
          "options": [{
            "name": "courir jusqu'au point d'impact",
            "agent_at_execution_location": true,
            "patient_at_execution_location": true,
            "required_resources_available": true,
            "agent_capability_sufficient": false,
            "feasible": true,
            "reason": "la performance requise dépasse les limites humaines"
          }]
        }''')
        self.assertFalse(analysis.options[0].feasible)

    def test_material_continuity_repairs_ambiguous_travel_analysis(self):
        analysis = parse_analysis('''{
          "primary_goal": "réparer le microscope",
          "semantic_roles": {
            "agent": "Fred",
            "action": "réparer",
            "patient_or_theme": "le microscope",
            "execution_location": "l'atelier"
          },
          "options": [
            {"name": "à pied", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "feasible": true, "reason": "trajet agréable"},
            {"name": "avec le microscope", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "feasible": true, "reason": "trajet possible"}
          ],
          "recommended_option": "ask for clarification"
        }''')
        self.assertEqual("avec le microscope", analysis.unique_feasible_option().name)
        self.assertFalse(analysis.options[0].moves_patient_or_theme)
        self.assertFalse(analysis.options[0].patient_at_execution_location)
        self.assertTrue(analysis.options[1].moves_patient_or_theme)
        self.assertIn("présence de le microscope", analysis.options[1].reason)

    def test_explicit_patient_motion_controls_feasibility(self):
        analysis = parse_analysis('''{
          "primary_goal": "inspect the machine at the lab",
          "semantic_roles": {"action": "inspect", "patient_or_theme": "machine", "execution_location": "lab"},
          "patient_must_move_to_execution_location": true,
          "options": [
            {"name": "go alone", "moves_patient_or_theme": false, "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "agent_capability_sufficient": true},
            {"name": "transport the machine", "moves_patient_or_theme": true, "agent_at_execution_location": true, "patient_at_execution_location": false, "required_resources_available": true, "agent_capability_sufficient": true}
          ]
        }''')
        self.assertFalse(analysis.options[0].feasible)
        self.assertTrue(analysis.options[1].feasible)
        self.assertEqual("transport the machine", analysis.recommended_option)

    def test_guard_replaces_even_a_valid_recommendation_with_unsupported_reason(self):
        raw = '''{
          "primary_goal": "deliver the parcel",
          "options": [
            {"name": "leave it", "agent_at_execution_location": true, "patient_at_execution_location": false, "required_resources_available": true, "reason": "parcel stays behind"},
            {"name": "carry it", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "reason": "parcel arrives"}
          ],
          "recommended_option": "carry it"
        }'''
        analysis = parse_analysis(raw)
        candidate = "I recommend carry it because the parcel must arrive."
        response, replaced = guarded_response(candidate, analysis, "Should I leave it or carry it?")
        self.assertTrue(replaced)
        self.assertIn("I recommend **carry it**", response)
        self.assertIn("parcel arrives", response)
        self.assertNotIn("because the parcel must arrive", response)

    def test_guard_replaces_correct_option_with_wrong_causal_explanation(self):
        raw = '''{
          "primary_goal": "laver la voiture au lavage",
          "options": [
            {"name": "à pied", "agent_at_execution_location": true, "patient_at_execution_location": false, "required_resources_available": true, "reason": "la voiture resterait à la maison"},
            {"name": "en voiture", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "reason": "la voiture doit être présente au lavage"}
          ]
        }'''
        analysis = parse_analysis(raw)
        response, replaced = guarded_response(
            "Je recommande d'y aller en voiture car 150 mètres, c'est trop loin à pied.",
            analysis,
            "Je dois laver ma voiture à 150 mètres, dois-je prendre ma voiture ?",
        )
        self.assertTrue(replaced)
        self.assertIn("en voiture", response)
        self.assertIn("présente au lavage", response)
        self.assertNotIn("150 mètres", response)

    def test_guard_uses_structured_reason_when_model_adds_contrasting_reasoning(self):
        raw = '''{
          "primary_goal": "deliver the parcel",
          "options": [
            {"name": "leave it", "agent_at_execution_location": true, "patient_at_execution_location": false, "required_resources_available": true, "reason": "parcel stays behind"},
            {"name": "carry it", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "reason": "parcel arrives"}
          ]
        }'''
        analysis = parse_analysis(raw)
        candidate = "I recommend carry it. Leaving it would be easier, but the parcel would stay behind."
        response, replaced = guarded_response(candidate, analysis, "Should I leave it or carry it?")
        self.assertTrue(replaced)
        self.assertIn("I recommend **carry it**", response)
        self.assertIn("parcel arrives", response)

    def test_followup_recognizes_option_confirmation_and_causal_correction(self):
        raw = '''{
          "primary_goal": "laver la voiture",
          "options": [
            {"name": "à pied", "agent_at_execution_location": true, "patient_at_execution_location": false, "required_resources_available": true, "reason": "la voiture reste ailleurs"},
            {"name": "en voiture", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "reason": "la voiture arrive au lavage"}
          ]
        }'''
        analysis = parse_analysis(raw)
        self.assertTrue(is_analysis_followup("la voiture", analysis))
        self.assertTrue(is_analysis_followup(
            "si je n'amène pas la voiture je ne peux pas la laver", analysis
        ))
        self.assertFalse(is_analysis_followup("parlons maintenant de musique", analysis))

        response, replaced = guarded_response(
            "Et si nous explorions tout de même la marche ?",
            analysis,
            "si je n'amène pas la voiture je ne peux pas la laver",
            continuation=True,
        )
        self.assertTrue(replaced)
        self.assertTrue(response.startswith("Exactement."))

    def test_french_option_is_normalized_to_an_infinitive_phrase(self):
        analysis = parse_analysis('''{
          "primary_goal": "laver la voiture",
          "options": [
            {"name": "y vais en voiture", "agent_at_execution_location": true, "patient_at_execution_location": true, "required_resources_available": true, "reason": "la voiture arrive"}
          ]
        }''')
        self.assertEqual(analysis.recommended_option, "y aller en voiture")

    def test_contract_is_injected_immediately_before_generation(self):
        tree = ast.parse((ROOT / "cognition/persona_bridge.py").read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_stream_with_full_lifecycle"
        )
        source = ast.get_source_segment(
            (ROOT / "cognition/persona_bridge.py").read_text(encoding="utf-8"), method
        )
        self.assertIn("goal_means_contract(effective_input)", source)
        self.assertIn("classify_goal_means_intent", source)
        self.assertIn("goal_means_scope_skip_status(", source)
        self.assertIn("current_focus=_current_cognitive_focus_query", source)
        self.assertIn("focus_progress=_current_focus_progress_evidence_query", source)
        self.assertIn("workspace_state=_global_workspace_state_query", source)
        self.assertIn("has_recent_dialogue=bool(_history_messages)", source)
        self.assertIn("dialogue_selection_turn=bool(", source)
        self.assertIn("_dialogue_selection_turn or _contextual_selection_active", source)
        self.assertIn("continuing_commitment_candidate=_user_commitment_candidate", source)
        self.assertIn("_goal_means_scope_skip_status", source)
        self.assertIn('"skipped_source_backed_report_scope"', source)
        self.assertIn("goal_means_pre_response_analysis", source)
        self.assertIn('getattr(_analysis_manager, "generate_bare_result", None)', source)
        self.assertIn("_allow_interactive_turn=True", source)
        self.assertIn('_audit_origin="cognition.goal_means_reasoning.pre_response"', source)
        self.assertNotIn("is_practical_decision", source)
        self.assertNotIn("Lead with the feasible recommendation", source)
        self.assertIn("guarded_response", source)
        self.assertIn("_validate_before_display", source)
        self.assertLess(source.index("goal_means_contract(effective_input)"), source.index("def _stream():"))
        self.assertLess(source.index("classify_goal_means_intent"), source.index("def _stream():"))
        self.assertLess(
            source.index('_deterministic_response = ""'),
            source.index("classify_goal_means_intent"),
        )
        self.assertIn("_goal_means_gate_response", source)

        bridge_source = (ROOT / "cognition/persona_bridge.py").read_text(encoding="utf-8")
        tree = ast.parse(bridge_source)
        deferred = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "run_deferred_goal_means_analysis"
        )
        deferred_source = ast.get_source_segment(bridge_source, deferred)
        self.assertIn("analysis_prompt(user_text", deferred_source)
        self.assertIn("generate_bare_result", deferred_source)
        self.assertIn("parse_analysis", deferred_source)

    def test_goal_means_does_not_schedule_a_second_provider_call_after_delivery(self):
        source = (ROOT / "cognition/persona_bridge.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        stream = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_stream_with_full_lifecycle"
        )
        stream_source = ast.get_source_segment(source, stream)
        stage = stream_source[stream_source.index('"goal_means_post_response"'):]
        self.assertIn("covered_by_foreground_protocol", stage)
        self.assertNotIn("run_deferred_goal_means_analysis", stage)

    def test_blocking_fallback_keeps_quantitative_guard(self):
        source = (ROOT / "cognition/persona_bridge.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_get_response_stream_impl"
        )
        method_source = ast.get_source_segment(source, method)
        fallback_call = method_source.index("self._system.get_response")
        guard_call = method_source.index("guard_quantitative_response", fallback_call)
        fake_stream = method_source.index("# Fake-stream word by word")
        self.assertLess(fallback_call, guard_call)
        self.assertLess(guard_call, fake_stream)

    def test_physically_impossible_turn_bypasses_llm_but_keeps_history(self):
        source = (ROOT / "cognition/persona_bridge.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_stream_with_full_lifecycle"
        )
        method_source = ast.get_source_segment(source, method)
        deterministic_branch = method_source.index("if _deterministic_response:")
        provider_call = method_source.index("for token in self._llm_stream_fn")
        self.assertLess(deterministic_branch, provider_call)
        self.assertIn("_record_exchange(effective_input, _deterministic_response)", method_source)
        self.assertIn("physically infeasible turn resolved without LLM", method_source)

    def test_llm_reload_rewires_goal_means_analysis_manager(self):
        source = (ROOT / "core/state.py").read_text(encoding="utf-8")
        self.assertIn("self.persona._external_llm_fn = new_bare", source)

    def test_previous_reasoning_is_preserved_but_marked_as_continuity(self):
        engine = AbstractReasoningEngine(None, None)
        previous = ReasoningResult(
            user_id="fred",
            core_concept="identity",
            prompt_fragment="prior insight",
        )
        engine._cache["fred"] = previous
        engine._last_input["fred"] = "what is identity"
        engine._last_run["fred"] = time.time()

        with patch.object(engine, "_score_abstractness", return_value=0.1):
            self.assertIsNone(engine.reason("fred", "a concrete follow-up"))

        fragment = engine.get_reasoning_fragment("fred")
        self.assertIn("prior insight", fragment)
        self.assertIn("continuity only", fragment)
        self.assertIn("must not replace or override", fragment)


if __name__ == "__main__":
    unittest.main()
