import unittest
import threading
import ast
import inspect
import hashlib
from pathlib import Path
import tempfile

from cognition.self_description import (
    ARCHITECTURE_ANSWER_CONTRACT,
    CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT,
    CURRENT_COGNITIVE_FOCUS_DIALOGUE_CONTRACT,
    CURRENT_COGNITIVE_FOCUS_REQUEST_SCOPE,
    affect_report_mode,
    affect_advisory_route_is_relevant,
    ComponentDesc,
    SelfDescription,
    affect_self_report_context,
    affect_self_report_review_evidence,
    affect_social_checkin_context,
    affect_social_checkin_answer_contract,
    affect_social_checkin_projection,
    affect_social_checkin_review_evidence,
    affect_social_checkin_prompt_retained,
    affect_social_checkin_receipt,
    affect_social_checkin_receipt_from_stages,
    is_architecture_query,
    is_affect_change_analysis_query,
    is_cognitive_audit_status_query,
    is_closed_world_cognitive_report_query,
    classify_prompt_source_provenance_intent,
    warm_prompt_source_provenance_intent_router,
    _arbitrate_historical_affect_vs_current_focus_progress,
    is_cognitive_trace_query,
    is_internal_cognitive_query,
    is_runtime_api_route_question,
    is_runtime_execution_evidence_query,
    classify_runtime_execution_evidence_intent,
    is_self_affect_query,
    is_social_status_greeting,
    is_structured_affect_status_query,
    classify_runtime_api_route_intent,
    classify_body_observation_intent,
    render_affect_self_report,
    render_affect_evidence_summary,
    render_affect_change_analysis,
    render_unrecorded_personal_worldview_answer,
    render_detailed_affect_status,
    resolve_runtime_api_route_question,
    runtime_api_surface_context,
    sanitize_affect_event_receipts,
    sanitize_displayed_cognitive_trace,
    trace_grounded_architecture_answer,
    _arbitrate_focus_adjacent_intents,
    _arbitrate_semantic_route_pair,
    _mean_top_k_similarity,
)


class SelfDescriptionPromptTests(unittest.TestCase):
    def test_affect_evidence_summary_is_concise_and_keeps_causal_scope(self):
        import json

        evidence = json.dumps({
            "channel_values": {
                "satisfaction": 0.487, "relief": 0.331,
                "frustration": 0.273, "warmth": 0.483,
            },
            "channel_baselines": {
                "satisfaction": {"baseline": 0.446, "deviation": 0.041},
                "relief": {"baseline": 0.300, "deviation": 0.031},
                "frustration": {"baseline": 0.276, "deviation": -0.003},
                "warmth": {"baseline": 0.483, "deviation": -0.001},
            },
            "event_linked_interpretation_status": "unavailable_no_complete_event_appraisal",
            "recorded_events": [],
            "latest_recorded_event": {
                "event_ref": "event:sleep-846",
                "operation_label": "drive_satisfied",
                "producer": "pressure_system",
                "age_seconds": 939.6,
                "event_affect_link": "same_event_applied_channel_delta",
                "channel_deltas": {
                    "satisfaction": 0.0085, "relief": 0.0098, "frustration": -0.0029,
                },
                "cause_context": {
                    "drive": "vitality", "origin": "sleep_phase_transition",
                    "phase_from": "idle", "phase_to": "sleep",
                },
            },
            "causal_attribution": {"status": "not_established", "causal_edges": []},
        })

        answer = render_affect_evidence_summary(evidence, language="fr")

        self.assertIn("`satisfaction` 0,487 (baseline 0,446; 0,041 au-dessus)", answer)
        self.assertIn("`warmth` 0,483 (baseline 0,483; -0,001 en dessous)", answer)
        self.assertIn("`drive_satisfied` de `pressure_system`", answer)
        self.assertIn("`satisfaction` 0,0085", answer)
        self.assertIn("idle → sleep", answer)
        self.assertIn("ne prouve pas la cause de l’état global", answer)
        self.assertIn("Aucune appréciation événementielle complète", answer)
        self.assertLess(len(answer), 900)

    def test_affect_evidence_summary_does_not_promote_unlinked_event_to_a_cause(self):
        import json

        answer = render_affect_evidence_summary(json.dumps({
            "channel_values": {"warmth": 0.5},
            "channel_baselines": {"warmth": {"baseline": 0.5, "deviation": 0.0}},
            "latest_recorded_event": {
                "operation_label": "drive_satisfied", "producer": "pressure_system",
                "event_affect_link": "source_event_id_missing",
                "channel_deltas": {"warmth": 0.1},
            },
            "causal_attribution": {"status": "not_established", "causal_edges": []},
        }), language="en")

        self.assertIn("No complete receipt links an event to a channel update", answer)
        self.assertNotIn("drive_satisfied", answer)

    def test_runtime_execution_semantic_route_handles_natural_live_module_question(self):
        class SemanticEmbedder:
            embedding_space_id = "test:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, texts):
                import numpy as np
                vectors = []
                for text in texts:
                    if text in {
                        "Which components of the running cognitive system have actually executed, and what do the current counters show?",
                        "How many modules in the live process have recorded execution ticks during this session?",
                        "Quels composants du système cognitif en cours d’exécution ont réellement tourné, et que montrent les compteurs actuels ?",
                        "Welche Module des laufenden kognitiven Prozesses wurden ausgeführt und wie viele Ausführungen sind aktuell erfasst?",
                        "What parts of the current Lumina process have run, according to its live execution measurements?",
                        "Which internal-loop modules have observed ticks in the current Lumina process? Give the count and clarify the scope of the evidence.",
                    }:
                        vectors.append([1.0, 0.0])
                    else:
                        vectors.append([0.0, 1.0])
                return np.asarray(vectors), self.embedding_space_id

        question = (
            "Which internal-loop modules have observed ticks in the current Lumina process? "
            "Give the count and clarify the scope of the evidence."
        )
        self.assertFalse(is_runtime_execution_evidence_query(question))
        intent = classify_runtime_execution_evidence_intent(
            question, embedder=SemanticEmbedder(),
        )
        self.assertTrue(intent["route"])
        self.assertEqual(intent["status"], "runtime_execution_evidence_intent")
        answer = trace_grounded_architecture_answer(
            question,
            {
                "stages": {},
                "context_sources": {
                    "module_tick_manifest": {
                        "status": "injected", "module_count": 43,
                        "observed_count": 37, "tick_count": 180,
                        "error_count": 0,
                        "initialized_unobserved_count": 0,
                        "unavailable_count": 0,
                    },
                },
            },
            runtime_execution_evidence_intent=intent["route"],
        )
        self.assertIn("37 of 43", answer)
        self.assertIn("180 ticks", answer)
        self.assertIn("does not prove semantic answer accuracy", answer)
        french_answer = trace_grounded_architecture_answer(
            "Quels modules du processus cognitif actif ont enregistré des ticks ?",
            {
                "stages": {},
                "context_sources": {
                    "module_tick_manifest": {
                        "status": "injected", "module_count": 43,
                        "observed_count": 37, "tick_count": 180,
                        "error_count": 0,
                    },
                },
            },
            runtime_execution_evidence_intent=True,
        )
        self.assertIn("Manifeste du processus", french_answer)
        self.assertIn("37 module(s) sur 43", french_answer)

    def test_runtime_execution_semantic_route_rejects_general_architecture_question(self):
        class SemanticEmbedder:
            embedding_space_id = "test:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, texts):
                import numpy as np
                vectors = [
                    [1.0, 0.0] if index < 5 else [0.0, 1.0]
                    for index, _text in enumerate(texts)
                ]
                return np.asarray(vectors), self.embedding_space_id

        intent = classify_runtime_execution_evidence_intent(
            "Explain what a software module is in general.",
            embedder=SemanticEmbedder(),
        )
        self.assertFalse(intent["route"])

    def test_current_focus_dialogue_contract_preserves_request_and_causal_limits(self):
        contract = CURRENT_COGNITIVE_FOCUS_DIALOGUE_CONTRACT
        self.assertIn("latest user message", contract)
        self.assertIn("recent role-tagged exchange", contract)
        self.assertIn("selection rationale as that recorded rationale", contract)
        self.assertIn("Explain an event cause only when a current structured record supports it", contract)
        self.assertIn("Preserve the epistemic status and modality", contract)
        self.assertIn("tentative, planned, attempted, ongoing, unverified, and completed are distinct", contract)
        self.assertIn("do not turn an unverified progress statement into a claim that work is actively underway", contract)
        self.assertIn("state only the missing linked evidence or assessment", contract)
        self.assertNotIn("answer in one concise sentence", contract)

    def test_current_focus_answer_contract_keeps_selection_reason_bounded(self):
        contract = CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT
        self.assertIn("do not volunteer it when the user only asks what your focus is", contract)
        self.assertIn("not as an external event, subjective motive, or felt cause", contract)
        self.assertIn("do not expose internal score arithmetic", contract)

    def test_current_focus_request_scope_answers_focus_without_unasked_rationale(self):
        scope = CURRENT_COGNITIVE_FOCUS_REQUEST_SCOPE
        self.assertIn("name the recorded focus", scope)
        self.assertIn("do not explain the selection rule or rationale unless the user asks how or why", scope)
        self.assertIn("Keep that recorded rationale available for such a follow-up", scope)

    def test_route_competition_uses_same_top_k_similarity_reducer(self):
        import numpy as np

        query = np.asarray([1.0, 0.0])
        prototypes = np.asarray([
            [0.2, 0.98],
            [0.6, 0.8],
            [0.8, 0.6],
            [0.9, 0.4],
        ])
        self.assertAlmostEqual(
            _mean_top_k_similarity(query, prototypes),
            (0.6 + 0.8 + 0.9) / 3,
        )

    def test_current_focus_contract_gives_the_llm_evidence_without_dictating_an_answer(self):
        self.assertIn("Answer the user's actual question in a natural, useful way", CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT)
        self.assertIn("Distinguish the recorded selection from your interpretation", CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT)
        self.assertIn("record supplies only a generic category or label", CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT)
        self.assertIn("too general to identify further", CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT)
        self.assertIn("do not expand the label into a guessed topic or activity", CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT)
        self.assertIn("do not expose internal score arithmetic", CURRENT_COGNITIVE_FOCUS_ANSWER_CONTRACT)

    def test_competing_prompt_provenance_and_affect_routes_keep_the_clearer_intent(self):
        # Compare scores only after putting both intents on the same reduction
        # rule. The production classifier uses the mean of each route's three
        # closest positive prototypes for this arbitration.
        provenance, affect_evidence, decisions = _arbitrate_semantic_route_pair(
            "prompt_source_provenance", True, 0.75,
            "affect_self_evidence", True, 0.84,
            dominance_margin=0.03,
            score_basis="mean_top_3_positive_similarity",
        )
        self.assertFalse(provenance)
        self.assertTrue(affect_evidence)
        self.assertEqual(decisions[0]["retained_route"], "affect_self_evidence")
        self.assertEqual(decisions[0]["score_basis"], "mean_top_3_positive_similarity")
        self.assertEqual(decisions[0]["first_score"], 0.75)
        self.assertEqual(decisions[0]["second_score"], 0.84)
        self.assertAlmostEqual(decisions[0]["score_difference"], 0.09)

        provenance, affect_evidence, decisions = _arbitrate_semantic_route_pair(
            "prompt_source_provenance", True, 0.90,
            "affect_self_evidence", True, 0.72,
            dominance_margin=0.03,
            score_basis="mean_top_3_positive_similarity",
        )
        self.assertTrue(provenance)
        self.assertFalse(affect_evidence)
        self.assertEqual(decisions[0]["retained_route"], "prompt_source_provenance")

        provenance, affect_evidence, decisions = _arbitrate_semantic_route_pair(
            "prompt_source_provenance", True, 0.88,
            "affect_self_evidence", True, 0.87,
            dominance_margin=0.03,
            score_basis="mean_top_3_positive_similarity",
        )
        self.assertTrue(provenance)
        self.assertTrue(affect_evidence)
        self.assertEqual(decisions, [])

        first, second, decisions = _arbitrate_semantic_route_pair(
            "prompt_source_provenance", True, 0.0721,
            "affect_self_evidence", True, 0.1632,
        )
        self.assertFalse(first)
        self.assertTrue(second)
        self.assertEqual(decisions[0]["suppressed_route"], "prompt_source_provenance")

        first, second, decisions = _arbitrate_semantic_route_pair(
            "prompt_source_provenance", True, 0.12,
            "affect_self_evidence", True, 0.10,
        )
        self.assertTrue(first)
        self.assertTrue(second)
        self.assertEqual(decisions, [])

        first, second, decisions = _arbitrate_semantic_route_pair(
            "prompt_source_provenance", True, 0.18,
            "affect_self_evidence", True, 0.02,
        )
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(decisions[0]["retained_route"], "prompt_source_provenance")

        provenance, affect_evidence, decisions = _arbitrate_semantic_route_pair(
            "prompt_source_provenance", True, 0.0833,
            "affect_self_evidence", True, 0.0988,
            dominance_margin=0.01,
            score_basis="route_margin",
        )
        self.assertFalse(provenance)
        self.assertTrue(affect_evidence)
        self.assertEqual(decisions[0]["retained_route"], "affect_self_evidence")
        self.assertAlmostEqual(decisions[0]["score_difference"], 0.0155)

        evidence, social, decisions = _arbitrate_semantic_route_pair(
            "affect_self_evidence", True, 0.0712,
            "social_affect_status", True, 0.2173,
            dominance_margin=0.01,
            score_basis="route_margin",
        )
        self.assertFalse(evidence)
        self.assertTrue(social)
        self.assertEqual(decisions[0]["retained_route"], "social_affect_status")
        self.assertEqual(decisions[0]["score_basis"], "route_margin")

        evidence, social, decisions = _arbitrate_semantic_route_pair(
            "affect_self_evidence", True, 0.12,
            "social_affect_status", True, 0.115,
            dominance_margin=0.01,
        )
        self.assertTrue(evidence)
        self.assertTrue(social)
        self.assertEqual(decisions, [])

        evidence, social, decisions = _arbitrate_semantic_route_pair(
            "affect_self_evidence", True, 0.12,
            "social_affect_status", True, 0.10,
            dominance_margin=0.01,
            score_basis="route_margin",
        )
        self.assertTrue(evidence)
        self.assertFalse(social)
        self.assertEqual(decisions[0]["retained_route"], "affect_self_evidence")

        # A current-focus request and a full workspace snapshot are distinct
        # answer surfaces. Captured live scores show that route-specific
        # margins can rank the broad snapshot above the better positive focus
        # match. Compare nearest positive-prototype similarities instead.
        workspace, focus, decisions = _arbitrate_semantic_route_pair(
            "global_workspace_state", True, 0.7602,
            "current_cognitive_focus", True, 0.8042,
            dominance_margin=0.03,
            score_basis="nearest_positive_prototype_similarity",
            close_score_winner="current_cognitive_focus",
        )
        self.assertFalse(workspace)
        self.assertTrue(focus)
        self.assertEqual(decisions[0]["retained_route"], "current_cognitive_focus")
        self.assertEqual(
            decisions[0]["score_basis"],
            "nearest_positive_prototype_similarity",
        )

        workspace, focus, decisions = _arbitrate_semantic_route_pair(
            "global_workspace_state", True, 0.9226,
            "current_cognitive_focus", True, 0.7130,
            dominance_margin=0.03,
            score_basis="nearest_positive_prototype_similarity",
            close_score_winner="current_cognitive_focus",
        )
        self.assertTrue(workspace)
        self.assertFalse(focus)
        self.assertEqual(decisions[0]["retained_route"], "global_workspace_state")

        workspace, focus, decisions = _arbitrate_semantic_route_pair(
            "global_workspace_state", True, 0.801,
            "current_cognitive_focus", True, 0.812,
            dominance_margin=0.03,
            score_basis="nearest_positive_prototype_similarity",
            close_score_winner="current_cognitive_focus",
        )
        self.assertFalse(workspace)
        self.assertTrue(focus)
        self.assertEqual(
            decisions[0]["reason_code"],
            "specific_route_on_close_semantic_scores",
        )


    def test_focus_adjacent_route_arbitration_uses_semantic_evidence_and_preserves_close_multi_intent(self):
        focus, routes, decisions = _arbitrate_focus_adjacent_intents(
            focus_route=True,
            focus_score=0.7993,
            candidates={
                "affect_self_evidence": (True, 0.8643),
                "affect_self_integration": (False, 0.60),
                "social_affect_status": (False, 0.62),
            },
        )
        self.assertFalse(focus)
        self.assertTrue(routes["affect_self_evidence"])
        self.assertEqual(decisions[0]["retained_route"], "affect_self_evidence")
        self.assertEqual(decisions[0]["reason_code"], "clearer_semantic_intent")

        focus, routes, decisions = _arbitrate_focus_adjacent_intents(
            focus_route=True,
            focus_score=1.0,
            candidates={
                "affect_self_evidence": (True, 0.7603),
                "affect_self_integration": (False, 0.60),
                "social_affect_status": (True, 0.70),
            },
        )
        self.assertTrue(focus)
        self.assertFalse(routes["affect_self_evidence"])
        self.assertFalse(routes["social_affect_status"])
        self.assertEqual(len(decisions), 2)

        focus, routes, decisions = _arbitrate_focus_adjacent_intents(
            focus_route=True,
            focus_score=0.82,
            candidates={
                "affect_self_evidence": (True, 0.79),
                "affect_self_integration": (False, 0.60),
                "social_affect_status": (False, 0.62),
            },
        )
        self.assertTrue(focus)
        self.assertTrue(routes["affect_self_evidence"])
        self.assertEqual(decisions, [])


    class _SemanticIntentEmbedder:
        model_name = "text-embedding-nomic-embed-text-v1.5"
        embedding_space_id = "test:text-embedding-nomic-embed-text-v1.5"

        def __init__(self, *, semantic_api=False, ambiguous=False):
            self.semantic_api = semantic_api
            self.ambiguous = ambiguous

        def encode_interactive_with_metadata(self, texts):
            import numpy as np
            from cognition.self_description import (
                _RUNTIME_API_ROUTE_POSITIVE, _RUNTIME_API_ROUTE_NEGATIVE,
            )

            values = [texts] if isinstance(texts, str) else list(texts)
            if len(values) == 1:
                # The fake represents semantic output, independent of the
                # query's language or vocabulary.
                vector = (
                    [0.81, 0.79, 0.0] if self.ambiguous else
                    [0.9, 0.4, 0.0] if self.semantic_api else
                    [0.5, 0.8, 0.0]
                )
                return np.asarray(vector, dtype="float32"), self.embedding_space_id
            vectors = []
            for value in values[:-1]:
                if value in _RUNTIME_API_ROUTE_POSITIVE:
                    vectors.append([1.0, 0.0, 0.0])
                elif value in _RUNTIME_API_ROUTE_NEGATIVE:
                    vectors.append([0.0, 1.0, 0.0])
                else:
                    vectors.append([0.0, 0.0, 1.0])
            query = (
                [0.81, 0.79, 0.0] if self.ambiguous else
                [0.9, 0.4, 0.0] if self.semantic_api else
                [0.5, 0.8, 0.0]
            )
            vectors.append(query)
            return np.asarray(vectors, dtype="float32"), self.embedding_space_id

    def test_runtime_api_surface_comes_from_registered_routes(self):
        from types import SimpleNamespace

        api_app = SimpleNamespace(routes=[
            SimpleNamespace(path="/chat", methods={"POST"}, name="chat"),
            SimpleNamespace(path="/status", methods={"GET"}, name="status"),
        ])
        context, receipt = runtime_api_surface_context(api_app)

        self.assertIn("POST /chat", context)
        self.assertIn("GET /status", context)
        self.assertEqual(receipt["status"], "injected")
        self.assertEqual(receipt["route_count"], 2)
        self.assertEqual(receipt["source"], "brain.api.routes")

    def test_runtime_api_surface_reports_unavailable_instead_of_inventing(self):
        from types import SimpleNamespace

        context, receipt = runtime_api_surface_context(SimpleNamespace(routes=[]))

        self.assertIn("unavailable", context)
        self.assertIn("Do not infer or invent endpoint paths", context)
        self.assertEqual(receipt["status"], "unavailable")
        self.assertEqual(receipt["route_count"], 0)

    def test_api_route_question_uses_a_unique_live_route_match(self):
        from types import SimpleNamespace

        api_app = SimpleNamespace(routes=[
            SimpleNamespace(path="/chat", methods={"POST"}, name="chat", summary="Chat"),
            SimpleNamespace(
                path="/lumina-network/chat", methods={"POST"},
                name="lumina_network_chat", summary="Lumina Network Chat",
            ),
        ])
        question = "What exact local REST path receives Lumina Brain chat requests?"

        decision = classify_runtime_api_route_intent(
            "the route exposed by this API", embedder=self._SemanticIntentEmbedder(semantic_api=True),
        )
        self.assertTrue(decision["route"])
        self.assertEqual(decision["status"], "api_route_intent")
        self.assertTrue(is_runtime_api_route_question(question, embedder=self._SemanticIntentEmbedder(semantic_api=True)))
        self.assertTrue(is_architecture_query(question, api_route_intent=True))
        answer, receipt = resolve_runtime_api_route_question(question, api_app, route_intent=True)

        self.assertEqual(receipt["status"], "matched_registered_route")
        self.assertEqual(receipt["selected_route"]["method"], "POST")
        self.assertEqual(receipt["selected_route"]["path"], "/chat")
        self.assertIn("POST /chat", answer)
        self.assertNotIn("/api/v1/chat/lumina-brain", answer)

    def test_api_mentioned_as_transport_does_not_override_conversation_recall(self):
        questions = (
            "Remember a value from the current technical conversation and answer a later follow-up; "
            "mentioning an API is only context, not a request for a registered endpoint or method.",
            "The API is only how this message arrived. Please remember the exact marker for my next question.",
            "During a conversation about APIs, retrieve the detail I mentioned in my previous message.",
        )
        for question in questions:
            with self.subTest(question=question):
                decision = classify_runtime_api_route_intent(
                    question, embedder=self._SemanticIntentEmbedder(),
                )
                self.assertFalse(decision["route"])
        self.assertTrue(classify_runtime_api_route_intent(
            "What exact local REST path receives Brain chat requests?",
            embedder=self._SemanticIntentEmbedder(semantic_api=True),
        )["route"])

    def test_general_question_about_route_as_a_verb_is_not_an_api_route_query(self):
        question = (
            "Which instruction have I repeatedly given you about using a dictionary "
            "to route or answer questions?"
        )
        decision = classify_runtime_api_route_intent(
            "Quel est ton chemin ?", embedder=self._SemanticIntentEmbedder(),
        )
        self.assertFalse(decision["route"])
        self.assertEqual(decision["status"], "non_api_route_intent")
        self.assertFalse(is_runtime_api_route_question(question, embedder=self._SemanticIntentEmbedder()))
        self.assertFalse(is_architecture_query(question, api_route_intent=False))

    def test_measured_robot_path_is_not_intercepted_as_an_api_route(self):
        from cognition.self_description import _RUNTIME_API_ROUTE_NEGATIVE

        self.assertTrue(any("robot actually travel" in item for item in _RUNTIME_API_ROUTE_NEGATIVE))
        decision = classify_runtime_api_route_intent(
            "Quel est ton chemin ?", embedder=self._SemanticIntentEmbedder(),
        )
        self.assertFalse(decision["route"])
        self.assertEqual(decision["status"], "non_api_route_intent")

    def test_semantically_ambiguous_path_does_not_activate_api_route_renderer(self):
        decision = classify_runtime_api_route_intent(
            "Quel est ton chemin ?",
            embedder=self._SemanticIntentEmbedder(ambiguous=True),
        )

        self.assertFalse(decision["route"])
        self.assertEqual(decision["status"], "intent_uncertain")
        self.assertLess(decision["margin"], 0.035)

    def test_body_observation_intent_uses_semantic_space_and_fails_open(self):
        import numpy as np
        from cognition.self_description import (
            _BODY_ACTION_POSITIVE, _BODY_ACTION_NEGATIVE,
            _BODY_OBSERVATION_POSITIVE, _BODY_OBSERVATION_NEGATIVE,
        )

        class SemanticEmbedder:
            model_name = "text-embedding-nomic-embed-text-v1.5"
            embedding_space_id = "test-body:text-embedding-nomic-embed-text-v1.5"

            def __init__(self, observation_intent):
                self.observation_intent = observation_intent

            def encode_interactive_with_metadata(self, texts):
                values = [texts] if isinstance(texts, str) else list(texts)
                positive_query = np.asarray([0.98, 0.2, 0.0], dtype="float32")
                negative_query = np.asarray([0.2, 0.98, 0.0], dtype="float32")
                if len(values) == 1:
                    query = positive_query if self.observation_intent else negative_query
                    return query, self.embedding_space_id
                query_index = len(_BODY_OBSERVATION_POSITIVE) + len(_BODY_OBSERVATION_NEGATIVE)
                rows = []
                for index, value in enumerate(values):
                    if index == query_index:
                        rows.append(positive_query if self.observation_intent else negative_query)
                    elif value in _BODY_OBSERVATION_POSITIVE:
                        rows.append([1.0, 0.0, 0.0])
                    elif value in _BODY_OBSERVATION_NEGATIVE:
                        rows.append([0.0, 1.0, 0.0])
                    elif value in _BODY_ACTION_POSITIVE:
                        rows.append([0.0, 0.0, 1.0])
                    elif value in _BODY_ACTION_NEGATIVE:
                        rows.append([0.0, 0.0, -1.0])
                    else:
                        rows.append([0.0, 0.0, 0.5])
                return np.asarray(rows, dtype="float32"), self.embedding_space_id

        factual = classify_body_observation_intent(
            "Quel trajet le Body a-t-il réellement parcouru ?",
            embedder=SemanticEmbedder(True),
        )
        conceptual = classify_body_observation_intent(
            "Explain the concept of a route in software architecture.",
            embedder=SemanticEmbedder(False),
        )
        conversational_ack = classify_body_observation_intent(
            "Confirm you understood my explanation about the conversation losing context; do not report any robot sensor readings.",
            embedder=SemanticEmbedder(False),
        )
        unavailable = classify_body_observation_intent(
            "What did the robot measure?",
            embedder=type("WrongSpace", (), {
                "model_name": "other-model",
                "embedding_space_id": "test-body-wrong:other-model",
                "encode_interactive_with_metadata": lambda self, texts: (
                    np.ones((len(texts), 3), dtype="float32"), "test:other-model"
                ),
            })(),
        )

        self.assertTrue(factual["route"])
        self.assertEqual(factual["status"], "body_observation_intent")
        self.assertFalse(conceptual["route"])
        self.assertEqual(conceptual["status"], "non_body_observation_intent")
        self.assertFalse(conversational_ack["route"])
        self.assertEqual(conversational_ack["status"], "non_body_observation_intent")
        self.assertFalse(unavailable["route"])
        self.assertEqual(unavailable["status"], "router_unavailable")

    def test_api_route_question_abstains_when_route_match_is_ambiguous(self):
        from types import SimpleNamespace

        api_app = SimpleNamespace(routes=[
            SimpleNamespace(path="/chat", methods={"POST"}, name="chat", summary="Chat"),
            SimpleNamespace(path="/chat", methods={"GET"}, name="chat", summary="Chat"),
        ])
        answer, receipt = resolve_runtime_api_route_question(
            "What exact API path receives chat requests?", api_app, route_intent=True,
        )

        self.assertEqual(receipt["status"], "no_unique_registered_route")
        self.assertIn("can’t confirm a unique route", answer)

    def test_api_route_method_followup_verifies_prior_answer_against_live_routes(self):
        from types import SimpleNamespace
        from managers.llm_manager import LLMManager

        api_app = SimpleNamespace(routes=[
            SimpleNamespace(path="/chat", methods={"POST"}, name="chat", summary="Chat"),
        ])
        checkpoints = []
        manager = object.__new__(LLMManager)
        manager.history = []
        manager._session = SimpleNamespace(
            on_exchange_complete=lambda history: checkpoints.append(list(history))
        )
        manager.record_exchange(
            "What exact API route receives chat?",
            "The registered HTTP route for chat is `POST /chat`.",
        )
        answer, receipt = resolve_runtime_api_route_question(
            "And which HTTP method does that route use?", api_app,
            conversation_history=manager.history, route_intent=True,
        )

        self.assertEqual(len(checkpoints), 1)
        self.assertEqual(len(manager.history), 2)
        self.assertEqual(receipt["status"], "matched_live_route_followup")
        self.assertEqual(receipt["selected_route"]["method"], "POST")
        self.assertEqual(receipt["prior_route_context"], "matched_current_route")
        self.assertIn("POST method", answer)

    def test_api_route_method_followup_rejects_stale_prior_assistant_route(self):
        from types import SimpleNamespace

        api_app = SimpleNamespace(routes=[
            SimpleNamespace(path="/chat", methods={"POST"}, name="chat", summary="Chat"),
        ])
        history = [{"role": "assistant", "content": "The route is `POST /old-chat`."}]
        answer, receipt = resolve_runtime_api_route_question(
            "Which HTTP method does that route use?", api_app,
            conversation_history=history, route_intent=True,
        )

        self.assertEqual(receipt["status"], "unresolved_route_followup")
        self.assertIsNone(receipt["selected_route"])
        self.assertIn("no preceding exchange identifies a route", answer)

    def test_registered_cognitive_module_roles_include_exact_scope_and_nonclaims(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            description = SelfDescription(
                str(Path(temporary_directory) / "self_description.json")
            )
            description.scan_known_components()
            context = description.prompt_context()

        self.assertIn("does not read confidence, emotion, or anticipation", context)
        self.assertIn("at most one pending prediction", context)
        self.assertIn("not a calibrated success probability", context)
        self.assertIn("does not review chat answers or every cognitive update", context)
        self.assertIn("proposal confidence must exceed 0.6", context)

    def test_architecture_context_refresh_replaces_roles_from_an_older_registry(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            description = SelfDescription(
                str(Path(temporary_directory) / "self_description.json")
            )
            description.register_or_update(
                "InternalCognitiveState", "cognition/internal_cognitive_state.py",
                "Stale role: reads confidence and anticipatory emotion",
                {"ENABLED": True},
            )

            context, receipt = description.refreshed_prompt_context()

        self.assertEqual(receipt["refresh_result"], "refreshed")
        self.assertGreater(receipt["registered_component_count"], 0)
        self.assertIn("does not read confidence, emotion, or anticipation", context)
        self.assertNotIn("Stale role", context)

    def test_cognitive_audit_status_query_requires_owned_recorded_state(self):
        question = (
            "According to your recorded current cognitive audit state, "
            "what was the latest attempt and did it change a parameter?"
        )
        self.assertTrue(is_cognitive_audit_status_query(question))
        self.assertTrue(is_internal_cognitive_query(question))
        self.assertTrue(is_closed_world_cognitive_report_query(question))
        self.assertFalse(is_cognitive_audit_status_query("Explain what a cognitive audit is."))
        self.assertFalse(is_closed_world_cognitive_report_query(
            "Can you explore the idea of how memory shapes a person's identity?"
        ))

    def test_prompt_provenance_router_warms_prototypes_before_user_input(self):
        class CountingEmbedder:
            embedding_space_id = (
                "unit-test-startup-warmup:text-embedding-nomic-embed-text-v1.5"
            )

            def __init__(self):
                self.batch_sizes = []

            def encode_interactive_with_metadata(self, texts):
                import numpy as np
                if isinstance(texts, str):
                    self.batch_sizes.append(1)
                    rows = [[1.0, 0.0]]
                else:
                    self.batch_sizes.append(len(texts))
                    rows = [[1.0, 0.0] for _ in texts]
                return np.asarray(rows, dtype="float64"), self.embedding_space_id

        import cognition.self_description as self_description
        embedder = CountingEmbedder()
        key = embedder.embedding_space_id
        with self_description._PROMPT_PROVENANCE_CENTROIDS_LOCK:
            self_description._PROMPT_PROVENANCE_CENTROIDS.pop(key, None)
        try:
            warmed = warm_prompt_source_provenance_intent_router(embedder=embedder)
            already_warm = warm_prompt_source_provenance_intent_router(embedder=embedder)
            classified = classify_prompt_source_provenance_intent(
                "Choose one concrete subject we could discuss.", embedder=embedder,
            )

            self.assertEqual(warmed["status"], "warmed")
            self.assertEqual(already_warm["status"], "already_warm")
            self.assertEqual(classified["embedding_space"], key)
            self.assertEqual(len(embedder.batch_sizes), 2)
            self.assertGreater(embedder.batch_sizes[0], 200)
            self.assertEqual(embedder.batch_sizes[1], 1)
        finally:
            with self_description._PROMPT_PROVENANCE_CENTROIDS_LOCK:
                self_description._PROMPT_PROVENANCE_CENTROIDS.pop(key, None)

    def test_prompt_provenance_router_uses_semantic_contrast_and_fails_open(self):
        class FakeEmbedder:
            embedding_space_id = "unit-test:text-embedding-nomic-embed-text-v1.5"

            def __init__(self, query_vector):
                self.query_vector = query_vector

            def encode_interactive_with_metadata(self, texts):
                import numpy as np
                from cognition.self_description import (
                    _PROMPT_PROVENANCE_POSITIVE, _PROMPT_PROVENANCE_NEGATIVE,
                    _SOFTWARE_ARCHITECTURE_POSITIVE, _SOFTWARE_ARCHITECTURE_NEGATIVE,
                    _GLOBAL_WORKSPACE_STATE_POSITIVE, _GLOBAL_WORKSPACE_STATE_NEGATIVE,
                    _AFFECT_SELF_INTEGRATION_POSITIVE, _AFFECT_SELF_INTEGRATION_NEGATIVE,
                    _SOCIAL_AFFECT_STATUS_POSITIVE, _SOCIAL_AFFECT_STATUS_NEGATIVE,
                    _CURRENT_COGNITIVE_FOCUS_POSITIVE, _CURRENT_COGNITIVE_FOCUS_NEGATIVE,
                    _CURRENT_FOCUS_SELECTION_RATIONALE_EXAMPLE_COUNT,
                    _AFFECT_SELF_EVIDENCE_POSITIVE, _AFFECT_SELF_EVIDENCE_NEGATIVE,
                    _CURRENT_FOCUS_PROGRESS_POSITIVE, _CURRENT_FOCUS_PROGRESS_NEGATIVE,
                    _ACTIVE_GOAL_PLAN_STATE_POSITIVE, _ACTIVE_GOAL_PLAN_STATE_NEGATIVE,
                    _ACTIVE_GOAL_EXECUTION_REPORT_POSITIVE,
                    _ACTIVE_GOAL_EXECUTION_REPORT_NEGATIVE,
                    _ACTIVE_GOAL_PROGRESS_INTERPRETATION_POSITIVE,
                    _ACTIVE_GOAL_PROGRESS_INTERPRETATION_NEGATIVE,
                    _GOAL_PERSISTENCE_WRITE_POSITIVE,
                    _GOAL_PERSISTENCE_WRITE_NEGATIVE,
                    _GOAL_PERSISTENCE_VERIFICATION_POSITIVE,
                    _GOAL_PERSISTENCE_VERIFICATION_NEGATIVE,
                    _PERSONAL_WORLDVIEW_POSITIVE,
                    _PERSONAL_WORLDVIEW_NEGATIVE,
                )
                if isinstance(texts, str) or len(texts) == 1:
                    query = list(self.query_vector) + [0.0] * max(0, 30 - len(self.query_vector))
                    return np.asarray([query], dtype="float64"), self.embedding_space_id
                vectors = []
                for value in texts[:-1]:
                    if value in _PROMPT_PROVENANCE_POSITIVE:
                        vectors.append([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
                    elif value in _PROMPT_PROVENANCE_NEGATIVE:
                        vectors.append([0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
                    elif value in _SOFTWARE_ARCHITECTURE_POSITIVE:
                        vectors.append([0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0])
                    elif value in _SOFTWARE_ARCHITECTURE_NEGATIVE:
                        vectors.append([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0])
                    elif value in _GLOBAL_WORKSPACE_STATE_POSITIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0])
                    elif value in _GLOBAL_WORKSPACE_STATE_NEGATIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0])
                    elif value in _AFFECT_SELF_INTEGRATION_POSITIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0])
                    elif value in _AFFECT_SELF_INTEGRATION_NEGATIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
                    elif value in _SOCIAL_AFFECT_STATUS_POSITIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0])
                    elif value in _SOCIAL_AFFECT_STATUS_NEGATIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
                    elif value in _CURRENT_COGNITIVE_FOCUS_POSITIVE[-_CURRENT_FOCUS_SELECTION_RATIONALE_EXAMPLE_COUNT:]:
                        vectors.append([0.0] * 28 + [1.0, 0.0])
                    elif value in _CURRENT_COGNITIVE_FOCUS_POSITIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0])
                    elif value in _CURRENT_COGNITIVE_FOCUS_NEGATIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
                    elif value in _AFFECT_SELF_EVIDENCE_POSITIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0])
                    elif value in _AFFECT_SELF_EVIDENCE_NEGATIVE:
                        vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
                    elif value in _CURRENT_FOCUS_PROGRESS_POSITIVE:
                        vectors.append([0.0] * 14 + [1.0, 0.0])
                    elif value in _CURRENT_FOCUS_PROGRESS_NEGATIVE:
                        vectors.append([0.0] * 14 + [0.0, 1.0])
                    elif value in _ACTIVE_GOAL_PLAN_STATE_POSITIVE:
                        vectors.append([0.0] * 16 + [1.0, 0.0])
                    elif value in _ACTIVE_GOAL_PLAN_STATE_NEGATIVE:
                        vectors.append([0.0] * 16 + [0.0, 1.0])
                    elif value in _ACTIVE_GOAL_EXECUTION_REPORT_POSITIVE:
                        vectors.append([0.0] * 18 + [1.0, 0.0])
                    elif value in _ACTIVE_GOAL_EXECUTION_REPORT_NEGATIVE:
                        vectors.append([0.0] * 18 + [0.0, 1.0])
                    elif value in _ACTIVE_GOAL_PROGRESS_INTERPRETATION_POSITIVE:
                        vectors.append([0.0] * 20 + [1.0, 0.0])
                    elif value in _ACTIVE_GOAL_PROGRESS_INTERPRETATION_NEGATIVE:
                        vectors.append([0.0] * 20 + [0.0, 1.0])
                    elif value in _GOAL_PERSISTENCE_WRITE_POSITIVE:
                        vectors.append([0.0] * 22 + [1.0, 0.0])
                    elif value in _GOAL_PERSISTENCE_WRITE_NEGATIVE:
                        vectors.append([0.0] * 22 + [0.0, 1.0])
                    elif value in _GOAL_PERSISTENCE_VERIFICATION_POSITIVE:
                        vectors.append([0.0] * 24 + [1.0, 0.0])
                    elif value in _GOAL_PERSISTENCE_VERIFICATION_NEGATIVE:
                        vectors.append([0.0] * 24 + [0.0, 1.0])
                    elif value in _PERSONAL_WORLDVIEW_POSITIVE:
                        vectors.append([0.0] * 26 + [1.0, 0.0])
                    elif value in _PERSONAL_WORLDVIEW_NEGATIVE:
                        vectors.append([0.0] * 26 + [0.0, 1.0])
                    else:
                        vectors.append([0.0] * 28)
                vectors.append(self.query_vector)
                vectors = [
                    list(vector) + [0.0] * max(0, 30 - len(vector))
                    for vector in vectors
                ]
                vectors = (
                    vectors
                )
                return np.asarray(vectors, dtype="float64"), self.embedding_space_id

        prompt_delivery = classify_prompt_source_provenance_intent(
            "Tell me which retrieved memory and profile evidence entered the prompt for that answer.",
            embedder=FakeEmbedder([0.98, 0.02, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        )
        workspace_state = classify_prompt_source_provenance_intent(
            "N'est-ce pas le rôle du Global Workspace de consolider toutes ces sources?",
            embedder=FakeEmbedder([0.02, 0.98, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        )
        workspace_architecture = classify_prompt_source_provenance_intent(
            "N’est-ce pas le rôle du Global Workspace de consolider toutes ces sources ?",
            embedder=FakeEmbedder([0.0, 0.0, 0.98, 0.02, 0.0, 0.0, 0.0, 0.0]),
        )
        current_workspace = classify_prompt_source_provenance_intent(
            "What do you currently see in your global workspace?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.98, 0.02, 0.0, 0.0]),
        )
        selected_workspace = classify_prompt_source_provenance_intent(
            "What is currently selected in my global workspace?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.98, 0.02, 0.0, 0.0]),
        )
        workspace_explanation = classify_prompt_source_provenance_intent(
            "What do you mean by the global workspace?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.02, 0.98, 0.0, 0.0]),
        )
        unavailable = classify_prompt_source_provenance_intent(
            "Which records remain open?", embedder=object(),
        )
        affect_integration = classify_prompt_source_provenance_intent(
            "Comment les émotions et sentiments modélisés contribuent-ils à la richesse de ton self ?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.98, 0.02]),
        )
        affect_integration_english = classify_prompt_source_provenance_intent(
            "How do the different affective signals recorded in your system relate to one another and contribute together to your continuing sense of self?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.98, 0.02]),
        )
        affect_integration_borderline = classify_prompt_source_provenance_intent(
            "Explain how your measured affective signals and recorded causes combine in your self-model.",
            # A unit vector with positive similarity ~0.73 and a ~0.045
            # positive-vs-negative margin, matching the live Nomic boundary.
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.73, 0.685]),
        )
        direct_affect_report = classify_prompt_source_provenance_intent(
            "What emotions are active in you now? Give their current measured values and latest appraisal.",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.02, 0.98]),
        )
        social_status = classify_prompt_source_provenance_intent(
            "How are you doing today?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.98, 0.02]),
        )
        social_status_french = classify_prompt_source_provenance_intent(
            "Comment vas-tu aujourd'hui ?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.98, 0.02]),
        )
        prior_location_recall_not_social = classify_prompt_source_provenance_intent(
            "Où l’ai-je mis ?",
            embedder=FakeEmbedder([0.0] * 8 + [0.02, 0.98]),
        )
        social_status_with_style = classify_prompt_source_provenance_intent(
            "How are you doing today? Give a short social reply without reporting measurements.",
            embedder=FakeEmbedder([0.0] * 8 + [0.98, 0.02]),
        )
        affect_detail_not_social = classify_prompt_source_provenance_intent(
            "What emotions are active in you right now?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.02, 0.98, 0.0, 0.0]),
        )
        camera_usage_not_social = classify_prompt_source_provenance_intent(
            "How are you using the camera?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.02, 0.98]),
        )
        database_status_not_social = classify_prompt_source_provenance_intent(
            "How is your database performing right now?",
            embedder=FakeEmbedder([0.0] * 8 + [0.02, 0.98]),
        )
        current_focus = classify_prompt_source_provenance_intent(
            "What's on your mind right now?",
            embedder=FakeEmbedder([0.0] * 10 + [0.98, 0.02]),
        )
        current_focus_with_workspace_evidence = classify_prompt_source_provenance_intent(
            "What is your current cognitive focus, and what recorded Workspace evidence supports it?",
            embedder=FakeEmbedder([0.0] * 10 + [0.98, 0.02]),
        )
        current_focus_selection_rationale = classify_prompt_source_provenance_intent(
            "Quels facteurs de sélection sont effectivement enregistrés pour ce focus ?",
            embedder=FakeEmbedder([0.0] * 28 + [0.98, 0.02]),
        )
        current_focus_selection_rationale_english = classify_prompt_source_provenance_intent(
            "What recorded factors made Workspace select that focus?",
            embedder=FakeEmbedder([0.0] * 28 + [0.98, 0.02]),
        )
        topic_choice_not_focus = classify_prompt_source_provenance_intent(
            "Choose one concrete subject we can discuss together; I do not have a subject in mind.",
            embedder=FakeEmbedder([0.0] * 10 + [0.02, 0.98]),
        )
        future_plan_not_focus = classify_prompt_source_provenance_intent(
            "What do you plan to focus on this weekend?",
            embedder=FakeEmbedder([0.0] * 10 + [0.02, 0.98]),
        )
        affect_question_not_focus = classify_prompt_source_provenance_intent(
            "How are you doing today?",
            embedder=FakeEmbedder([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.98, 0.02]),
        )
        philosophy_not_focus = classify_prompt_source_provenance_intent(
            "What is your general philosophy?",
            embedder=FakeEmbedder([0.0] * 10 + [0.02, 0.98]),
        )
        german_focus = classify_prompt_source_provenance_intent(
            "Was beschäftigt dich gerade?",
            embedder=FakeEmbedder([0.0] * 10 + [0.98, 0.02]),
        )
        german_focus_borderline = classify_prompt_source_provenance_intent(
            "Was beschäftigt dich gerade?",
            # Strong positive match with a narrow positive semantic margin.
            embedder=FakeEmbedder([0.0] * 10 + [0.70, 0.66]),
        )
        internal_landscape_followup = classify_prompt_source_provenance_intent(
            "any of your internal landscape",
            embedder=FakeEmbedder([0.0] * 10 + [0.98, 0.02]),
        )
        german_affect_not_focus = classify_prompt_source_provenance_intent(
            "Was fühlst du gerade?",
            embedder=FakeEmbedder([0.0] * 10 + [0.02, 0.98]),
        )
        evidence_affect_not_focus = classify_prompt_source_provenance_intent(
            "How are you feeling right now? Describe the affect in your current modeled state, separate recorded signals from interpretation, and say whether any cause is actually recorded.",
            embedder=FakeEmbedder([0.0] * 11 + [0.98, 0.02, 0.0]),
        )
        affect_self_evidence = classify_prompt_source_provenance_intent(
            "Tell me more about the emotions and feelings modeled in you, using the state and source records currently available.",
            embedder=FakeEmbedder([0.0] * 12 + [0.98, 0.02]),
        )
        historical_affect_evidence = classify_prompt_source_provenance_intent(
            "What evidence did you have for saying that anxiety had dropped significantly?",
            # Historical answer review is a semantic negative for a current
            # affect snapshot request, even when a prior affect advisory exists.
            embedder=FakeEmbedder([0.0] * 12 + [0.02, 0.98]),
        )
        historical_affect_conflicts_with_focus_progress = classify_prompt_source_provenance_intent(
            "In your previous answer, what recorded event or trend supported that description? If none was recorded, distinguish the current snapshot from any interpretation.",
            # The semantic representation is intentionally near both classes:
            # the specific historical route must prevent a current-focus
            # progress renderer from hijacking this prior-answer follow-up.
            embedder=FakeEmbedder([0.0] * 13 + [0.85, 0.85] + [0.0] * 11),
        )
        current_affect_with_cause = classify_prompt_source_provenance_intent(
            "How are you feeling now, and what recorded event, if any, caused that state?",
            embedder=FakeEmbedder([0.0] * 12 + [0.98, 0.02]),
        )
        compound_affect_with_recorded_cause = classify_prompt_source_provenance_intent(
            "Comment te sens-tu en ce moment ? Quelle cause est effectivement enregistrée pour ces états ?",
            embedder=FakeEmbedder([0.0] * 12 + [0.98, 0.02]),
        )
        affect_self_evidence_borderline = classify_prompt_source_provenance_intent(
            "Describe your modeled affect state and its recorded evidence.",
            embedder=FakeEmbedder([0.0] * 12 + [0.74, 0.69]),
        )
        affect_self_evidence_measured_floor = classify_prompt_source_provenance_intent(
            "What is the current value of your modeled relief, and is a cause recorded?",
            # Live Nomic: positive 0.6874, negative 0.5764, margin 0.1111.
            embedder=FakeEmbedder([
                *([0.0] * 12),
                0.6874, 0.5764,
                (1.0 - 0.6874**2 - 0.5764**2) ** 0.5,
            ]),
        )
        affect_self_evidence_live_margin = classify_prompt_source_provenance_intent(
            "Que mesurent les valeurs de ton motif affectif récurrent et quelles conclusions ne permettent-elles pas ?",
            # Live turn: positive 0.6672, negative 0.5499, margin 0.1173.
            embedder=FakeEmbedder([
                *([0.0] * 12),
                0.6672, 0.5499,
                (1.0 - 0.6672**2 - 0.5499**2) ** 0.5,
            ]),
        )
        affect_evidence_general_psychology = classify_prompt_source_provenance_intent(
            "What emotions do people commonly experience, and how are they defined in psychology?",
            embedder=FakeEmbedder([0.0] * 12 + [0.02, 0.98]),
        )
        focus_progress = classify_prompt_source_provenance_intent(
            "What is on your mind, and is verified progress recorded toward it?",
            embedder=FakeEmbedder([0.0] * 14 + [0.98, 0.02]),
        )
        focus_only_progress_negative = classify_prompt_source_provenance_intent(
            "What's on your mind right now?",
            embedder=FakeEmbedder([0.0] * 10 + [0.98, 0.02]),
        )
        focus_progress_uncertain = classify_prompt_source_provenance_intent(
            "Tell me whether the current focus has verified progress.",
            embedder=FakeEmbedder([0.0] * 14 + [0.75, 0.66]),
        )
        active_goal_plan = classify_prompt_source_provenance_intent(
            "Audit test: what is the cognitive task you are currently carrying forward, and what is its next concrete step?",
            embedder=FakeEmbedder([0.0] * 16 + [0.98, 0.02]),
        )
        current_focus_not_plan = classify_prompt_source_provenance_intent(
            "What's on your mind right now?",
            embedder=FakeEmbedder([0.0] * 10 + [0.98, 0.02]),
        )
        practical_choice_not_plan = classify_prompt_source_provenance_intent(
            "Should I walk or take the car to the car wash 150 metres away?",
            embedder=FakeEmbedder([0.0] * 16 + [0.02, 0.98]),
        )
        execution_report = classify_prompt_source_provenance_intent(
            "Quel résultat a réellement produit ta dernière action cognitive, et quelle preuve indique si elle a fait progresser le plan ?",
            embedder=FakeEmbedder([0.0] * 18 + [0.98, 0.02]),
        )
        generic_plan_not_execution = classify_prompt_source_provenance_intent(
            "What goal are you currently pursuing, and what step is scheduled next?",
            embedder=FakeEmbedder([0.0] * 18 + [0.02, 0.98]),
        )
        progress_interpretation = classify_prompt_source_provenance_intent(
            "Beweist der aufgezeichnete Fortschritt deines aktuellen Ziels, dass es erreicht wurde?",
            embedder=FakeEmbedder([0.0] * 20 + [0.98, 0.02]),
        )
        user_owned_progress_interpretation = classify_prompt_source_provenance_intent(
            "My project plan has three of four tasks complete; does that prove my project objective succeeded?",
            embedder=FakeEmbedder([0.0] * 20 + [0.02, 0.98]),
        )
        persistence_write = classify_prompt_source_provenance_intent(
            "Crée un objectif persistant dans ton GoalEngine avec le titre et le critère que je fournis.",
            embedder=FakeEmbedder([0.0] * 22 + [0.98, 0.02]),
        )
        full_audit_write_request = classify_prompt_source_provenance_intent(
            "For this audit, create and persist one development goal: improve the ability to distinguish directly observed facts from inferences in future answers. Give it a measurable success criterion and report whether it was actually saved.",
            embedder=FakeEmbedder([0.0] * 22 + [0.98, 0.02]),
        )
        persistence_verification = classify_prompt_source_provenance_intent(
            "Vérifie si l’objectif demandé précédemment existe dans le registre persistant.",
            embedder=FakeEmbedder([0.0] * 24 + [0.98, 0.02]),
        )
        exact_write_followup = classify_prompt_source_provenance_intent(
            "What is the exact persistent ID of the development goal you just said you saved? If you cannot retrieve it from the goal state, say that it is unverified; do not invent an ID.",
            embedder=FakeEmbedder([0.0] * 24 + [0.98, 0.02]),
        )
        explanation_without_write = classify_prompt_source_provenance_intent(
            "Explain how I could create and persist a goal in this system, but do not create or save anything.",
            embedder=FakeEmbedder([0.0] * 22 + [0.02, 0.98]),
        )
        french_explanation_without_write = classify_prompt_source_provenance_intent(
            "Explique comment créer et enregistrer un objectif dans ce système, mais ne créez ni n’enregistrez rien.",
            embedder=FakeEmbedder([0.0] * 22 + [0.02, 0.98]),
        )
        spanish_persistence_write = classify_prompt_source_provenance_intent(
            "Crea y guarda de forma persistente un nuevo objetivo de desarrollo con un criterio de éxito medible.",
            embedder=FakeEmbedder([0.0] * 22 + [0.98, 0.02]),
        )
        portuguese_persistence_write = classify_prompt_source_provenance_intent(
            "Crie agora um novo objetivo de desenvolvimento e registre-o de forma persistente com um critério de sucesso mensurável.",
            embedder=FakeEmbedder([0.0] * 22 + [0.98, 0.02]),
        )
        progress_not_verification = classify_prompt_source_provenance_intent(
            "Does the recorded progress on your current goal prove that the goal has been achieved?",
            embedder=FakeEmbedder([0.0] * 24 + [0.02, 0.98]),
        )
        personal_worldview = classify_prompt_source_provenance_intent(
            "Do you believe in God?",
            embedder=FakeEmbedder([0.0] * 26 + [0.98, 0.02]),
        )
        general_theology = classify_prompt_source_provenance_intent(
            "Explain the arguments for and against the existence of God.",
            embedder=FakeEmbedder([0.0] * 26 + [0.02, 0.98]),
        )
        user_beliefs = classify_prompt_source_provenance_intent(
            "What are my religious beliefs according to what I told you?",
            embedder=FakeEmbedder([0.0] * 26 + [0.02, 0.98]),
        )

        self.assertTrue(prompt_delivery["route"])
        self.assertEqual(prompt_delivery["status"], "prompt_provenance_intent")
        self.assertFalse(workspace_state["route"])
        self.assertEqual(workspace_state["status"], "not_prompt_provenance_intent")
        self.assertTrue(workspace_architecture["software_architecture_route"])
        self.assertEqual(
            workspace_architecture["software_architecture_status"],
            "software_architecture_intent",
        )
        self.assertFalse(workspace_architecture["route"])
        self.assertFalse(workspace_architecture["global_workspace_state_route"])
        self.assertFalse(unavailable["route"])
        self.assertEqual(unavailable["status"], "router_unavailable")
        unavailable_query = "Which records remain open?"
        self.assertEqual(unavailable["query_chars"], len(unavailable_query))
        self.assertEqual(
            unavailable["query_sha256"],
            hashlib.sha256(unavailable_query.encode("utf-8")).hexdigest(),
        )
        self.assertNotIn("query_text", unavailable)
        self.assertTrue(current_workspace["global_workspace_state_route"])
        self.assertTrue(selected_workspace["global_workspace_state_route"])
        self.assertEqual(
            selected_workspace["global_workspace_state_reason_code"],
            "cross_lingual_semantic_prototype_margin",
        )
        self.assertFalse(workspace_explanation["global_workspace_state_route"])
        self.assertEqual(
            workspace_explanation["global_workspace_state_status"],
            "not_global_workspace_state_intent",
        )
        self.assertEqual(
            current_workspace["global_workspace_state_status"],
            "global_workspace_state_intent",
        )
        self.assertFalse(unavailable["software_architecture_route"])
        self.assertFalse(unavailable["global_workspace_state_route"])
        self.assertTrue(personal_worldview["personal_worldview_position_route"])
        self.assertFalse(general_theology["personal_worldview_position_route"])
        self.assertFalse(user_beliefs["personal_worldview_position_route"])
        self.assertTrue(affect_integration["affect_self_integration_route"])
        self.assertTrue(affect_integration_english["affect_self_integration_route"])
        self.assertTrue(affect_integration_borderline["affect_self_integration_route"])
        self.assertGreaterEqual(
            affect_integration_borderline["affect_self_integration_margin"], 0.04,
        )
        self.assertEqual(
            affect_integration["affect_self_integration_status"],
            "affect_self_integration_intent",
        )
        self.assertFalse(direct_affect_report["affect_self_integration_route"])
        self.assertEqual(
            direct_affect_report["affect_self_integration_status"],
            "not_affect_self_integration_intent",
        )
        self.assertTrue(social_status["social_affect_status_route"])
        self.assertTrue(social_status_french["social_affect_status_route"])
        self.assertFalse(prior_location_recall_not_social["social_affect_status_route"])
        self.assertTrue(social_status_with_style["social_affect_status_route"])
        self.assertEqual(social_status["social_affect_status"], "social_affect_status_intent")
        self.assertFalse(affect_detail_not_social["social_affect_status_route"])
        self.assertFalse(camera_usage_not_social["social_affect_status_route"])
        self.assertFalse(database_status_not_social["social_affect_status_route"])
        self.assertTrue(current_focus["current_cognitive_focus_route"])
        self.assertTrue(
            current_focus_with_workspace_evidence["current_cognitive_focus_route"]
        )
        self.assertTrue(current_focus_selection_rationale["current_cognitive_focus_route"])
        self.assertTrue(
            current_focus_selection_rationale["current_focus_selection_rationale_route"]
        )
        self.assertEqual(
            current_focus_selection_rationale["current_focus_selection_rationale_status"],
            "current_focus_selection_rationale_intent",
        )
        self.assertTrue(
            current_focus_selection_rationale_english[
                "current_focus_selection_rationale_route"
            ]
        )
        self.assertFalse(
            current_focus_selection_rationale_english["current_focus_progress_evidence_route"]
        )
        self.assertFalse(
            current_focus_with_workspace_evidence["active_goal_plan_state_route"]
        )
        self.assertFalse(topic_choice_not_focus["current_cognitive_focus_route"])
        self.assertEqual(
            current_focus["current_cognitive_focus_status"],
            "current_cognitive_focus_intent",
        )
        self.assertFalse(future_plan_not_focus["current_cognitive_focus_route"])
        self.assertEqual(
            future_plan_not_focus["current_cognitive_focus_status"],
            "not_current_cognitive_focus_intent",
        )
        self.assertFalse(affect_question_not_focus["current_cognitive_focus_route"])
        self.assertFalse(philosophy_not_focus["current_cognitive_focus_route"])
        self.assertTrue(german_focus["current_cognitive_focus_route"])
        self.assertFalse(german_focus["current_focus_selection_rationale_route"])
        self.assertTrue(german_focus_borderline["current_cognitive_focus_route"])
        self.assertTrue(internal_landscape_followup["current_cognitive_focus_route"])
        self.assertFalse(german_affect_not_focus["current_cognitive_focus_route"])
        self.assertFalse(evidence_affect_not_focus["current_cognitive_focus_route"])
        self.assertTrue(affect_self_evidence["affect_self_evidence_route"])
        self.assertEqual(
            affect_self_evidence["affect_self_evidence_status"],
            "affect_self_evidence_intent",
        )
        self.assertFalse(historical_affect_evidence["affect_self_evidence_route"])
        self.assertEqual(
            historical_affect_evidence["affect_self_evidence_status"],
            "not_affect_self_evidence_intent",
        )
        self.assertTrue(
            historical_affect_conflicts_with_focus_progress[
                "affect_historical_followup_route"
            ]
        )
        self.assertFalse(
            historical_affect_conflicts_with_focus_progress[
                "current_focus_progress_evidence_route"
            ]
        )
        self.assertNotEqual(
            historical_affect_conflicts_with_focus_progress[
                "current_focus_progress_reason_code"
            ],
            "semantic_route_arbitration",
        )
        self.assertTrue(current_affect_with_cause["affect_self_evidence_route"])
        self.assertTrue(
            compound_affect_with_recorded_cause["affect_self_evidence_route"],
            repr(compound_affect_with_recorded_cause),
        )
        compound_query = (
            "Comment te sens-tu en ce moment ? Quelle cause est effectivement "
            "enregistrée pour ces états ?"
        )
        self.assertEqual(
            compound_affect_with_recorded_cause["query_chars"], len(compound_query),
        )
        self.assertEqual(
            compound_affect_with_recorded_cause["query_sha256"],
            hashlib.sha256(compound_query.encode("utf-8")).hexdigest(),
        )
        self.assertNotIn("query_text", compound_affect_with_recorded_cause)
        self.assertEqual(
            compound_affect_with_recorded_cause["embedding_space"],
            "unit-test:text-embedding-nomic-embed-text-v1.5",
        )
        self.assertEqual(
            compound_affect_with_recorded_cause["affect_self_evidence_status"],
            "affect_self_evidence_intent",
        )
        self.assertEqual(
            affect_report_mode(
                "How are you feeling now, and what recorded event, if any, caused that state?",
                semantic_evidence_query=current_affect_with_cause["affect_self_evidence_route"],
                semantic_routing_resolved=True,
            ),
            "grounded",
        )
        self.assertGreaterEqual(
            affect_self_evidence_borderline["affect_self_evidence_margin"], 0.03,
        )
        self.assertLess(
            affect_self_evidence_borderline["affect_self_evidence_margin"], 0.06,
        )
        self.assertTrue(affect_self_evidence_borderline["affect_self_evidence_route"])
        self.assertTrue(affect_self_evidence_measured_floor["affect_self_evidence_route"])
        self.assertTrue(affect_self_evidence_live_margin["affect_self_evidence_route"])
        self.assertEqual(
            affect_self_evidence_live_margin["affect_self_evidence_status"],
            "affect_self_evidence_intent",
        )
        self.assertEqual(
            affect_self_evidence_measured_floor["affect_self_evidence_status"],
            "affect_self_evidence_intent",
        )
        self.assertFalse(affect_evidence_general_psychology["affect_self_evidence_route"])
        self.assertTrue(focus_progress["current_focus_progress_evidence_route"])
        self.assertFalse(focus_progress["affect_self_evidence_route"])
        self.assertEqual(
            focus_progress["current_focus_progress_evidence_status"],
            "current_focus_progress_evidence_intent",
        )
        self.assertFalse(focus_only_progress_negative["current_focus_progress_evidence_route"])
        self.assertTrue(focus_progress_uncertain["current_focus_progress_evidence_route"])
        self.assertEqual(
            focus_progress_uncertain["current_focus_progress_evidence_status"],
            "current_focus_progress_evidence_intent_uncertain",
        )
        self.assertTrue(active_goal_plan["active_goal_plan_state_route"])
        self.assertEqual(
            active_goal_plan["active_goal_plan_state_status"],
            "active_goal_plan_state_intent",
        )
        self.assertFalse(current_focus_not_plan["active_goal_plan_state_route"])
        self.assertFalse(practical_choice_not_plan["active_goal_plan_state_route"])
        self.assertTrue(execution_report["active_goal_execution_report_route"])
        self.assertEqual(
            execution_report["active_goal_execution_report_status"],
            "active_goal_execution_report_intent",
        )
        self.assertFalse(generic_plan_not_execution["active_goal_execution_report_route"])
        self.assertTrue(
            progress_interpretation["active_goal_progress_interpretation_route"]
        )
        self.assertEqual(
            progress_interpretation["active_goal_progress_interpretation_status"],
            "active_goal_progress_interpretation_intent",
        )
        self.assertFalse(
            user_owned_progress_interpretation[
                "active_goal_progress_interpretation_route"
            ]
        )
        self.assertTrue(persistence_write["goal_persistence_write_route"])
        self.assertTrue(full_audit_write_request["goal_persistence_write_route"])
        self.assertTrue(persistence_verification["goal_persistence_verification_route"])
        self.assertTrue(exact_write_followup["goal_persistence_verification_route"])
        self.assertFalse(exact_write_followup["goal_persistence_write_route"])
        self.assertFalse(explanation_without_write["goal_persistence_write_route"])
        self.assertFalse(french_explanation_without_write["goal_persistence_write_route"])
        self.assertEqual(
            french_explanation_without_write["goal_persistence_write_status"],
            "not_goal_persistence_write_intent",
        )
        self.assertTrue(spanish_persistence_write["goal_persistence_write_route"])
        self.assertTrue(portuguese_persistence_write["goal_persistence_write_route"])
        self.assertFalse(progress_not_verification["goal_persistence_verification_route"])
        self.assertEqual(
            current_focus["current_cognitive_focus_reason_code"],
            "nearest_semantic_prototype_margin",
        )

    def test_affect_evidence_and_integration_routes_use_same_space_dominance(self):
        from cognition.self_description import (
            _arbitrate_affect_evidence_and_integration,
        )

        integration_wins = _arbitrate_affect_evidence_and_integration(
            integration_route=False,
            integration_score=0.9123,
            evidence_route=True,
            evidence_score=0.8303,
        )
        self.assertEqual(integration_wins[:2], (True, False))
        self.assertEqual(
            integration_wins[2][0]["score_basis"],
            "nearest_positive_prototype_similarity_same_embedding_space",
        )

        # Live Nomic scored the affect-integration prototype at 0.8018 and
        # the evidence prototype at 0.7627 even though the integration class
        # itself was uncertain against its broad negative bank. The positive
        # route comparison is same-space evidence that should supply affect
        # context to semantic generation rather than leave the LLM unguided.
        live_borderline_integration = _arbitrate_affect_evidence_and_integration(
            integration_route=False,
            integration_score=0.8018,
            evidence_route=False,
            evidence_score=0.7627,
        )
        self.assertEqual(live_borderline_integration[:2], (True, False))
        self.assertAlmostEqual(
            live_borderline_integration[2][0]["positive_score_margin"], 0.0391,
            places=4,
        )

        evidence_wins = _arbitrate_affect_evidence_and_integration(
            integration_route=False,
            integration_score=0.8427,
            evidence_route=True,
            evidence_score=0.9691,
        )
        self.assertEqual(evidence_wins[:2], (False, True))

        close = _arbitrate_affect_evidence_and_integration(
            integration_route=False,
            integration_score=0.81,
            evidence_route=False,
            evidence_score=0.79,
        )
        self.assertEqual(close, (False, False, []))

        below_threshold = _arbitrate_affect_evidence_and_integration(
            integration_route=False,
            integration_score=0.71,
            evidence_route=False,
            evidence_score=0.68,
        )
        self.assertEqual(below_threshold, (False, False, []))

    def test_compound_affect_check_in_keeps_recorded_evidence_route(self):
        import numpy as np
        from cognition import self_description as sd

        class CompoundAffectEmbedder:
            embedding_space_id = (
                "unit-test:compound-affect-route-v1:text-embedding-nomic-embed-text-v1.5"
            )

            def encode_interactive_with_metadata(self, texts):
                # Construct controlled cosine similarities to reproduce the
                # live failure: evidence margin .18 (max reducer) and social
                # margin .24 (top-three reducer). These are not comparable as
                # raw margins, and both answer intents should remain selected.
                def values_for(examples, first=0.10, next_values=None):
                    values = [first] * len(examples)
                    if next_values:
                        values[:len(next_values)] = next_values
                    return values

                ordered_scores = []
                for examples, values in (
                    (sd._PROMPT_PROVENANCE_POSITIVE, values_for(sd._PROMPT_PROVENANCE_POSITIVE)),
                    (sd._PROMPT_PROVENANCE_NEGATIVE, values_for(sd._PROMPT_PROVENANCE_NEGATIVE)),
                    (sd._SOFTWARE_ARCHITECTURE_POSITIVE, values_for(sd._SOFTWARE_ARCHITECTURE_POSITIVE)),
                    (sd._SOFTWARE_ARCHITECTURE_NEGATIVE, values_for(sd._SOFTWARE_ARCHITECTURE_NEGATIVE)),
                    (sd._GLOBAL_WORKSPACE_STATE_POSITIVE, values_for(sd._GLOBAL_WORKSPACE_STATE_POSITIVE)),
                    (sd._GLOBAL_WORKSPACE_STATE_NEGATIVE, values_for(sd._GLOBAL_WORKSPACE_STATE_NEGATIVE)),
                    (sd._AFFECT_SELF_INTEGRATION_POSITIVE, values_for(sd._AFFECT_SELF_INTEGRATION_POSITIVE)),
                    (sd._AFFECT_SELF_INTEGRATION_NEGATIVE, values_for(sd._AFFECT_SELF_INTEGRATION_NEGATIVE)),
                    (sd._SOCIAL_AFFECT_STATUS_POSITIVE, values_for(
                        sd._SOCIAL_AFFECT_STATUS_POSITIVE, 0.88, [0.92, 0.91, 0.90],
                    )),
                    (sd._SOCIAL_AFFECT_STATUS_NEGATIVE, values_for(
                        sd._SOCIAL_AFFECT_STATUS_NEGATIVE, 0.64, [0.68, 0.67, 0.66],
                    )),
                    (sd._CURRENT_COGNITIVE_FOCUS_POSITIVE, values_for(sd._CURRENT_COGNITIVE_FOCUS_POSITIVE)),
                    (sd._CURRENT_COGNITIVE_FOCUS_NEGATIVE, values_for(sd._CURRENT_COGNITIVE_FOCUS_NEGATIVE)),
                    (sd._AFFECT_SELF_EVIDENCE_POSITIVE, values_for(
                        sd._AFFECT_SELF_EVIDENCE_POSITIVE, 0.65, [0.69, 0.68, 0.67],
                    )),
                    (sd._AFFECT_SELF_EVIDENCE_NEGATIVE, values_for(
                        sd._AFFECT_SELF_EVIDENCE_NEGATIVE, 0.45, [0.51, 0.50, 0.49],
                    )),
                    (sd._CURRENT_FOCUS_PROGRESS_POSITIVE, values_for(sd._CURRENT_FOCUS_PROGRESS_POSITIVE)),
                    (sd._CURRENT_FOCUS_PROGRESS_NEGATIVE, values_for(sd._CURRENT_FOCUS_PROGRESS_NEGATIVE)),
                    (sd._ACTIVE_GOAL_PLAN_STATE_POSITIVE, values_for(sd._ACTIVE_GOAL_PLAN_STATE_POSITIVE)),
                    (sd._ACTIVE_GOAL_PLAN_STATE_NEGATIVE, values_for(sd._ACTIVE_GOAL_PLAN_STATE_NEGATIVE)),
                ):
                    ordered_scores.extend(values)

                width = len(texts) + 1
                vectors = np.zeros((len(texts), width), dtype="float64")
                for index, score in enumerate(ordered_scores):
                    score = float(score)
                    vectors[index, 0] = score
                    vectors[index, index + 1] = (1.0 - score * score) ** 0.5
                vectors[-1, 0] = 1.0  # query vector
                return vectors, self.embedding_space_id

        intent = classify_prompt_source_provenance_intent(
            "Dis-moi comment tu te sens maintenant et si un événement de notre "
            "conversation est enregistré comme la cause de cet état.",
            embedder=CompoundAffectEmbedder(),
        )

        self.assertAlmostEqual(intent["affect_self_evidence_margin"], 0.18, places=4)
        self.assertAlmostEqual(intent["social_affect_status_margin"], 0.24, places=4)
        self.assertTrue(intent["affect_self_evidence_route"])
        self.assertTrue(intent["social_affect_status_route"])
        self.assertEqual(
            sd.affect_report_mode(
                "Dis-moi comment tu te sens maintenant et si un événement de notre "
                "conversation est enregistré comme la cause de cet état.",
                social_status_query=True,
                semantic_evidence_query=True,
            ),
            "grounded",
        )
        self.assertEqual(
            sd.affect_report_mode(
                "How are you doing today?", social_status_query=True,
            ),
            "grounded",
        )

    def test_global_workspace_registry_describes_real_merge_and_provenance_limits(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            description = SelfDescription(str(Path(temp_dir) / "self.json"))
            description.scan_known_components()
            component = description.components["GlobalWorkspace"]
            context = description.prompt_context()

        self.assertEqual(component.module_path, "cognition/global_workspace.py")
        self.assertEqual(component.key_parameters["CAPACITY"], 32)
        self.assertEqual(component.key_parameters["SOURCE_MAX"], 4)
        self.assertEqual(component.key_parameters["MAX_HYPOTHESES_TO_WORKSPACE"], 3)
        self.assertIn("resolving one record leaves peers unchanged", component.role)
        self.assertIn("context_by_source retains", component.role)
        self.assertIn("same-key collisions show the latest value", component.role)
        self.assertIn("Only outputs published through these interfaces", component.role)
        self.assertIn("does not establish universal access", component.role)
        self.assertIn("not automatic fan-out", component.role)
        self.assertIn("GlobalWorkspace [cognition/global_workspace.py]", context)

    def test_architecture_answer_contract_distinguishes_workspace_publication_paths(self):
        self.assertIn("structured update_state/context", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("bounded broadcast buffer", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("context_by_source", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("same-key collisions show the latest value", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("does not imply calibrated confidence", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("Do not claim universal module access", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("Publication is not automatic fan-out", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("explicitly registered", ARCHITECTURE_ANSWER_CONTRACT)
        self.assertIn("label any constructed example as hypothetical", ARCHITECTURE_ANSWER_CONTRACT)

    def test_runtime_execution_evidence_query_is_closed_world(self):
        question = (
            "For the audit, what does the current cognitive execution trace prove? "
            "What can it not prove?"
        )
        self.assertTrue(is_runtime_execution_evidence_query(question))
        self.assertTrue(is_architecture_query(question))
        self.assertTrue(is_internal_cognitive_query(question))
        self.assertFalse(is_cognitive_trace_query(question))
        # Users naturally reverse the phrase order and omit the word
        # "cognitive". These still refer to this process's execution receipt.
        plain_order = (
            "For the audit, what does the current execution trace prove?"
        )
        self.assertTrue(is_runtime_execution_evidence_query(plain_order))
        self.assertTrue(is_architecture_query(plain_order))
        self.assertTrue(is_internal_cognitive_query(plain_order))
        french_question = "Que prouve la trace d'exécution cognitive du tour courant ?"
        self.assertTrue(is_runtime_execution_evidence_query(french_question))
        self.assertTrue(is_architecture_query(french_question))
        french_answer = trace_grounded_architecture_answer(french_question, {
            "stages": {"turn_input": {"status": "received"}},
            "context_sources": {},
        })
        self.assertIn("Reçu du tour courant", french_answer)
        self.assertIn("ne prouve ni la justesse", french_answer)
        self.assertFalse(is_runtime_execution_evidence_query(
            "What is the execution time for embedding model startup?"
        ))

    def test_runtime_execution_answer_uses_current_receipts_and_states_limits(self):
        question = "What does the current cognitive execution trace prove?"
        answer = trace_grounded_architecture_answer(question, {
            "stages": {
                "turn_input": {"status": "received"},
                "input_safety": {"status": "passed"},
                "primary_generation": {"status": "completed"},
            },
            "context_sources": {
                "module_tick_manifest": {
                    "status": "injected", "module_count": 43,
                    "observed_count": 41, "tick_count": 761,
                    "error_count": 0,
                },
            },
        })
        self.assertIn("turn_input=received", answer)
        self.assertIn("41 of 43", answer)
        self.assertIn("761 ticks", answer)
        self.assertIn("does not prove semantic answer accuracy", answer)
        self.assertNotIn("identity", answer.casefold())

    def test_runtime_execution_answer_discloses_missing_manifest(self):
        answer = trace_grounded_architecture_answer(
            "What does the current cognitive execution trace prove?",
            {"stages": {"turn_input": {"status": "received"}}, "context_sources": {}},
        )
        self.assertIn("No usable module-tick manifest", answer)
        self.assertIn("does not prove semantic answer accuracy", answer)

    def test_architecture_query_detection_routes_english_and_french_requests(self):
        self.assertTrue(is_architecture_query("How does your cognitive harness work?"))
        self.assertTrue(is_architecture_query("Quels modules du harnais cognitif sont actifs ?"))
        self.assertTrue(is_architecture_query("Quels modules ont eu un tick observé ?"))
        self.assertFalse(is_architecture_query("Explique le fonctionnement de cette réponse."))
        self.assertTrue(is_architecture_query("Les modules indiquent-ils 0 tick ?"))
        self.assertTrue(is_architecture_query(
            "Dans le test d’audit que je viens de te demander, rappelle les compteurs annoncés et leur limite. "
            "Si tu ne peux pas relier cette réponse au tour précédent, dis-le explicitement."
        ))
        self.assertFalse(is_architecture_query("What does the body camera see?"))

    def test_general_harness_question_is_not_a_trace_snapshot_question(self):
        question = (
            "In the cognitive harness audit, explain how the Global Workspace "
            "merges context from independent modules and influences the next decision."
        )
        self.assertTrue(is_architecture_query(question))
        self.assertFalse(is_cognitive_trace_query(question))

    def test_trace_snapshot_guard_does_not_replace_general_architecture_answers(self):
        from cognition.persona_bridge import PersonaBridge

        source_path = Path(inspect.getfile(PersonaBridge))
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        bridge_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
        )
        lifecycle = next(
            node for node in bridge_class.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_stream_with_full_lifecycle"
        )
        parent = {
            child: node for node in ast.walk(lifecycle)
            for child in ast.iter_child_nodes(node)
        }
        trace_calls = [
            node for node in ast.walk(lifecycle)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "trace_grounded_architecture_answer"
        ]
        self.assertEqual(len(trace_calls), 3)
        guarded_by = []
        for call in trace_calls:
            branch = parent.get(call)
            while branch is not None and not isinstance(branch, ast.If):
                branch = parent.get(branch)
            self.assertIsNotNone(branch)
            guarded_by.append(ast.unparse(branch.test))
        self.assertEqual(sum("_cognitive_trace_query" in item for item in guarded_by), 2)
        self.assertEqual(sum("_runtime_execution_query" in item for item in guarded_by), 1)

        fast_direct = next(
            node for node in ast.walk(lifecycle)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.BoolOp)
            and any(
                isinstance(child, ast.UnaryOp)
                and isinstance(child.op, ast.Not)
                and isinstance(child.operand, ast.Name)
                and child.operand.id == "_architecture_query"
                for child in node.test.values
            )
        )
        self.assertIsNotNone(fast_direct)

    def test_internal_behavior_cause_is_closed_world_without_changing_camera_queries(self):
        self.assertTrue(is_internal_cognitive_query(
            "Pourquoi une réflexion spontanée sur une ancienne question de caméra pouvait apparaître, "
            "et qu'est-ce qui a changé pour éviter cette reprise hors contexte ?"
        ))
        self.assertTrue(is_internal_cognitive_query(
            "Why did your response describe a filter that is not in the code?"
        ))
        self.assertFalse(is_internal_cognitive_query("What does the body camera see?"))

    def test_self_affect_questions_are_closed_world_but_general_emotion_questions_are_not(self):
        self.assertTrue(is_internal_cognitive_query(
            "Quelles émotions fonctionnelles sont actives en toi maintenant?"
        ))
        self.assertTrue(is_internal_cognitive_query(
            "What feelings are active in Lumina right now?"
        ))
        self.assertTrue(is_internal_cognitive_query("Comment te sens-tu?"))
        audit_instruction = (
            "Audit check: using only the operational affect signal available in your current state, "
            "state what signal is present and where it comes from."
        )
        self.assertTrue(is_self_affect_query(audit_instruction))
        self.assertTrue(is_internal_cognitive_query(audit_instruction))
        self.assertFalse(is_internal_cognitive_query(
            "What emotions are commonly associated with curiosity?"
        ))

    def test_resolved_semantic_affect_route_disables_lexical_fallback(self):
        # A phrase that resembles self-affect intent must not override a
        # resolved negative semantic route at a downstream context boundary.
        self.assertFalse(is_internal_cognitive_query(
            "Tell me about your feelings",
            semantic_affect_routing_resolved=True,
            affect_query_selected=False,
        ))
        self.assertTrue(is_internal_cognitive_query(
            "Comment te sens-tu ?",
            semantic_affect_routing_resolved=True,
            affect_query_selected=True,
        ))

    def test_social_status_greetings_route_to_affect_without_capturing_how_to_questions(self):
        for query in (
            "how are you doing Lumina",
            "how is it going?",
            "How's it going, Lumina?",
            "comment ça va Lumina ?",
            "comment vas-tu ?",
            "vous allez bien ?",
        ):
            with self.subTest(query=query):
                self.assertTrue(is_social_status_greeting(query))
                self.assertTrue(is_self_affect_query(query))

        self.assertFalse(is_social_status_greeting("How are you using the camera API?"))
        self.assertFalse(is_social_status_greeting("How is the audit going?"))
        self.assertFalse(is_self_affect_query("What emotions are common in humans?"))

    def test_affect_report_mode_wires_social_and_structured_turns_without_peer_leakage(self):
        self.assertEqual(affect_report_mode("How are you doing, Lumina?"), "grounded")
        self.assertEqual(affect_report_mode("Comment ça va ?"), "grounded")
        self.assertEqual(affect_report_mode("How are you doing today?", social_status_query=True), "grounded")
        self.assertEqual(affect_report_mode(
            "What emotions are active in you now?"
        ), "detailed")
        self.assertEqual(affect_report_mode(
            "Describe your affective signals and their sources.",
            semantic_evidence_query=True,
        ), "grounded")
        self.assertEqual(affect_report_mode(
            "What emotions are active in you now?",
            semantic_evidence_query=True,
        ), "grounded")
        self.assertEqual(affect_report_mode(
            "Describe your current affective state and explain how several feelings combine into your self."
        ), "none")
        self.assertEqual(affect_report_mode("Good morning", debug_introspection=True), "detailed")
        self.assertEqual(affect_report_mode(
            "How are you doing?", peer_dialogue=True,
        ), "none")
        self.assertEqual(affect_report_mode("How is the audit going?"), "none")
        self.assertEqual(affect_report_mode(
            "How do your affective signals shape your self-model?",
            debug_introspection=True, self_integration_query=True,
        ), "none")

    def test_resolved_semantic_route_is_authoritative_over_affect_text_patterns(self):
        # A phrase matching the legacy English/French patterns must not
        # activate an affect report when the multilingual semantic router has
        # already resolved this turn as a different intent.
        for query in (
            "What emotions are active in you right now?",
            "Quelles émotions sont actives en toi maintenant ?",
            "How are you doing today?",
            "Comment vas-tu aujourd'hui ?",
        ):
            with self.subTest(query=query):
                self.assertEqual(affect_report_mode(
                    query, semantic_routing_resolved=True,
                ), "none")

        self.assertEqual(affect_report_mode(
            "What is the current affect evidence?",
            semantic_routing_resolved=True, semantic_evidence_query=True,
        ), "grounded")
        self.assertEqual(affect_report_mode(
            "A socially phrased check-in in an unrepresented language",
            semantic_routing_resolved=True, social_status_query=True,
        ), "grounded")
        self.assertFalse(is_internal_cognitive_query(
            "What emotions are active in you right now?",
            semantic_affect_routing_resolved=True,
            affect_query_selected=False,
        ))
        self.assertTrue(is_internal_cognitive_query(
            "A check-in phrased in an unrepresented language",
            semantic_affect_routing_resolved=True,
            affect_query_selected=True,
        ))

    def test_generic_feeling_checkins_are_separated_from_evidence_requests_multilingually(self):
        from cognition import self_description as sd

        checkins = (
            "How do you feel right now?",
            "Comment te sens-tu en ce moment ?",
            "Wie fühlst du dich gerade?",
            "¿Cómo te sientes en este momento?",
            "Como você se sente agora?",
        )
        for checkin in checkins:
            with self.subTest(checkin=checkin):
                self.assertIn(checkin, sd._AFFECT_SELF_EVIDENCE_NEGATIVE)
                self.assertIn(checkin, sd._SOCIAL_AFFECT_STATUS_POSITIVE)

    def test_user_authored_affect_is_not_a_lumina_social_checkin(self):
        import numpy as np
        from cognition import self_description as sd

        user_report = "I feel a little tired today."
        lumina_checkin = "How are you doing today?"

        class SpeakerOwnershipEmbedder:
            embedding_space_id = (
                "unit-test:speaker-ownership:text-embedding-nomic-embed-text-v1.5"
            )

            def __init__(self, query_kind):
                self.query_kind = query_kind

            def encode_interactive_with_metadata(self, texts):
                if isinstance(texts, str) or len(texts) == 1:
                    vector = [0.0, 1.0, 0.0] if self.query_kind == "user" else [1.0, 0.0, 0.0]
                    return np.asarray([vector], dtype="float64"), self.embedding_space_id
                vectors = []
                for value in texts[:-1]:
                    if value in sd._SOCIAL_AFFECT_STATUS_POSITIVE:
                        vectors.append([1.0, 0.0, 0.0])
                    elif value in sd._SOCIAL_AFFECT_STATUS_NEGATIVE:
                        vectors.append([0.0, 1.0, 0.0])
                    else:
                        vectors.append([0.0, 0.0, 1.0])
                query = [0.0, 1.0, 0.0] if self.query_kind == "user" else [1.0, 0.0, 0.0]
                vectors.append(query)
                return np.asarray(vectors, dtype="float64"), self.embedding_space_id

        user_route = classify_prompt_source_provenance_intent(
            user_report, embedder=SpeakerOwnershipEmbedder("user"),
        )
        lumina_route = classify_prompt_source_provenance_intent(
            lumina_checkin, embedder=SpeakerOwnershipEmbedder("lumina"),
        )
        self.assertIn(user_report, sd._SOCIAL_AFFECT_STATUS_NEGATIVE)
        self.assertFalse(user_route["social_affect_status_route"], repr(user_route))
        self.assertTrue(lumina_route["social_affect_status_route"], repr(lumina_route))

    def test_historical_affect_followup_overrides_current_focus_progress_handler(self):
        self.assertEqual(
            _arbitrate_historical_affect_vs_current_focus_progress(
                historical_affect_route=True,
                current_focus_progress_route=True,
            ),
            (True, False, True),
        )
        self.assertEqual(
            _arbitrate_historical_affect_vs_current_focus_progress(
                historical_affect_route=False,
                current_focus_progress_route=True,
            ),
            (False, True, False),
        )

    def test_current_affect_snapshot_and_historical_followup_are_semantically_separated(self):
        import numpy as np
        from cognition import self_description as sd

        current_query = (
            "Vérifie les données actuelles de warmth et satisfaction : valeur, "
            "baseline, écart, dernier changement documenté et source. Si l’origine "
            "initiale n’est pas enregistrée, dis-le; ne l’infère pas."
        )
        historical_queries = (
            "What event or source is behind that feeling?",
            "Do the records you cited earlier prove that the sleep transition caused the relief you described?",
            "Est-ce que les reçus que tu as cités établissent que la transition de sommeil a causé le soulagement ?",
            "Quelle source ou quel événement explique ce sentiment que tu viens de décrire ?",
            "¿Qué evento o fuente explica el sentimiento que acabas de describir?",
            "Welche Quelle oder welches Ereignis erklärt das Gefühl, das du gerade beschrieben hast?",
            "Que evento ou fonte explica o sentimento que acabaste de descrever?",
            "Tu as dit plus tôt que tu ressentais du soulagement. Quelles données "
            "soutenaient cette affirmation dans ta réponse précédente ?",
        )

        class AffectScopeEmbedder:
            embedding_space_id = (
                "unit-test:affect-scope:text-embedding-nomic-embed-text-v1.5"
            )

            def __init__(self, query_kind):
                self.query_kind = query_kind

            def query_vector(self):
                if self.query_kind == "current":
                    return [0.95, 0.0, (1.0 - 0.95**2) ** 0.5]
                if self.query_kind == "ordinary_fact":
                    return [0.0, 1.0, 0.0]
                return [(1.0 - 0.74**2) ** 0.5, 0.0, 0.74]

            def encode_interactive_with_metadata(self, texts):
                vectors = []
                if isinstance(texts, str) or len(texts) == 1:
                    return np.asarray([self.query_vector()], dtype="float64"), self.embedding_space_id
                for value in texts[:-1]:
                    if value in sd._AFFECT_SELF_EVIDENCE_POSITIVE:
                        vector = [1.0, 0.0, 0.0]
                    elif value in sd._AFFECT_HISTORICAL_FOLLOWUP_PROTOTYPES:
                        vector = [0.0, 0.0, 1.0]
                    else:
                        vector = [0.0, 1.0, 0.0]
                    vectors.append(vector)
                vectors.append(self.query_vector())
                return np.asarray(vectors, dtype="float64"), self.embedding_space_id

        current = classify_prompt_source_provenance_intent(
            current_query, embedder=AffectScopeEmbedder("current"),
        )
        self.assertIn("affect_self_evidence_route", current, repr(current))
        self.assertTrue(current["affect_self_evidence_route"])
        self.assertFalse(current["affect_historical_followup_route"])
        self.assertEqual(
            current["affect_self_evidence_status"], "affect_self_evidence_intent",
        )
        ordinary_fact = classify_prompt_source_provenance_intent(
            "J'ai rangé mon mug bleu sur l'étagère au-dessus du bureau.",
            embedder=AffectScopeEmbedder("ordinary_fact"),
        )
        self.assertIn("affect_self_evidence_route", ordinary_fact, repr(ordinary_fact))
        self.assertFalse(ordinary_fact["affect_self_evidence_route"])
        self.assertFalse(ordinary_fact["affect_historical_followup_route"])
        for historical_query in historical_queries:
            with self.subTest(query=historical_query):
                historical = classify_prompt_source_provenance_intent(
                    historical_query, embedder=AffectScopeEmbedder("historical"),
                )
                self.assertIn(
                    "affect_historical_followup_route", historical, repr(historical),
                )
                self.assertFalse(historical["affect_self_evidence_route"])
                self.assertTrue(historical["affect_historical_followup_route"])
                self.assertEqual(
                    historical["affect_historical_followup_status"],
                    "historical_affect_followup_intent",
                )

    def test_historical_prototypes_do_not_veto_current_affect_evidence_route(self):
        """The two related routes must not use each other's prototypes as vetoes."""
        import math
        import numpy as np
        from cognition import self_description as sd

        class CompetingAffectIntentEmbedder:
            embedding_space_id = (
                "unit-test:affect-route-isolation:text-embedding-nomic-embed-text-v1.5"
            )

            def encode_interactive_with_metadata(self, texts):
                current_score = 0.8215
                historical_score = 0.8035
                current_angle = math.acos(current_score)
                historical_angle = current_angle + math.acos(historical_score)
                current_positive = np.asarray([1.0, 0.0, 0.0])
                nonhistorical_negative = np.asarray([0.0, 1.0, 0.0])
                historical_prototype = np.asarray([
                    math.cos(historical_angle),
                    0.0,
                    math.sin(historical_angle),
                ])
                query = np.asarray([
                    current_score,
                    0.0,
                    math.sqrt(1.0 - current_score * current_score),
                ])
                vectors = []
                for value in texts[:-1]:
                    if value in sd._AFFECT_SELF_EVIDENCE_POSITIVE:
                        vectors.append(current_positive)
                    elif value in sd._AFFECT_HISTORICAL_FOLLOWUP_PROTOTYPES:
                        vectors.append(historical_prototype)
                    else:
                        vectors.append(nonhistorical_negative)
                vectors.append(query)
                return np.asarray(vectors, dtype="float64"), self.embedding_space_id

        result = classify_prompt_source_provenance_intent(
            "What are your current modeled affect measurements? Give their values, "
            "baselines, recent recorded updates and exact sources.",
            embedder=CompetingAffectIntentEmbedder(),
        )

        # With one combined negative bank the nearest historical example is
        # .8035 versus a .8215 current positive, leaving only .018 margin and
        # rejecting a valid current evidence route. It remains independently
        # scored for historical follow-ups, whose own negative is the current
        # evidence bank.
        self.assertAlmostEqual(
            result["affect_self_evidence_positive_similarity"], 0.8215, places=4,
        )
        self.assertAlmostEqual(
            result["affect_self_evidence_negative_similarity"], 0.0, places=4,
        )
        self.assertAlmostEqual(
            result["affect_historical_followup_positive_similarity"],
            0.8035, places=4,
        )
        self.assertAlmostEqual(
            result["affect_historical_followup_negative_similarity"],
            0.8215, places=4,
        )
        self.assertTrue(result["affect_self_evidence_route"], repr(result))
        self.assertFalse(result["affect_historical_followup_route"], repr(result))

    def test_stronger_affect_snapshot_suppresses_uncertain_focus_progress_renderer(self):
        import numpy as np
        from cognition import self_description as sd

        query = (
            "Vérifie les données actuelles de warmth et satisfaction : valeur, "
            "baseline, écart, dernier changement documenté et source. Si l’origine "
            "initiale n’est pas enregistrée, dis-le; ne l’infère pas."
        )

        class CompetingRouteEmbedder:
            embedding_space_id = (
                "unit-test:affect-progress-arbitration:text-embedding-nomic-embed-text-v1.5"
            )

            def encode_interactive_with_metadata(self, texts):
                # Both routes use nearest-positive cosine similarity. Reproduce
                # the live collision: affect .9332, progress .7233, with each
                # route's negative bank still allowing its independent gate.
                vectors = np.zeros((len(texts), len(texts) + 1), dtype="float64")
                for index, value in enumerate(texts[:-1]):
                    if value in sd._AFFECT_SELF_EVIDENCE_POSITIVE:
                        score = 0.9332
                    elif value in sd._AFFECT_SELF_EVIDENCE_NEGATIVE:
                        score = 0.7863
                    elif value in sd._CURRENT_FOCUS_PROGRESS_POSITIVE:
                        score = 0.7233
                    elif value in sd._CURRENT_FOCUS_PROGRESS_NEGATIVE:
                        score = 0.6142
                    else:
                        score = 0.20
                    vectors[index, 0] = score
                    vectors[index, index + 1] = (1.0 - score * score) ** 0.5
                vectors[-1, 0] = 1.0
                return vectors, self.embedding_space_id

        result = classify_prompt_source_provenance_intent(
            query, embedder=CompetingRouteEmbedder(),
        )

        self.assertTrue(result["affect_self_evidence_route"], repr(result))
        self.assertFalse(
            result["current_focus_progress_evidence_route"], repr(result),
        )
        self.assertEqual(
            result["current_focus_progress_evidence_status"],
            "current_focus_progress_evidence_intent_uncertain",
        )

    def test_focus_progress_semantic_counterexamples_reject_affect_evidence_false_positive(self):
        import numpy as np
        from cognition import self_description as sd

        progress_query = "What is on your mind, and is verified progress recorded toward it?"
        affect_query = "What is the current value of your modeled relief, and is a cause recorded?"
        progress_counterexamples = {
            "What is on your mind, and is verified progress recorded toward it?",
            "Which thought or goal currently has your attention, and what measurable progress has been verified?",
            "Tell me the current objective and the next recorded step, then say whether an outcome confirms progress.",
            "À quoi penses-tu actuellement, et quel résultat mesuré prouve que ton objectif a avancé ?",
            "¿Cuál es tu objetivo actual y qué progreso hacia él está verificado en los registros?",
            "Was ist dein aktuelles Ziel, und welcher dokumentierte Nachweis bestätigt den Fortschritt?",
            "Qual é o teu foco atual e que progresso em direção a ele foi verificado?",
        }

        class RouteCollisionEmbedder:
            def __init__(self, mode):
                self.mode = mode
                self.embedding_space_id = (
                    "unit-test:focus-progress-affect-collision:"
                    f"{mode}:text-embedding-nomic-embed-text-v1.5"
                )

            def encode_interactive_with_metadata(self, texts):
                vectors = np.zeros((len(texts), len(texts) + 1), dtype="float64")
                for index, value in enumerate(texts[:-1]):
                    score = 0.10
                    if self.mode == "progress":
                        if value in sd._CURRENT_FOCUS_PROGRESS_POSITIVE:
                            score = 0.90
                        elif value in sd._CURRENT_FOCUS_PROGRESS_NEGATIVE:
                            score = 0.20
                        elif value in sd._AFFECT_SELF_EVIDENCE_POSITIVE:
                            score = 0.69
                        elif value in sd._AFFECT_SELF_EVIDENCE_NEGATIVE:
                            score = 0.86 if value in progress_counterexamples else 0.65
                    else:
                        if value in sd._AFFECT_SELF_EVIDENCE_POSITIVE:
                            score = 0.90
                        elif value in sd._AFFECT_SELF_EVIDENCE_NEGATIVE:
                            score = 0.30 if value in progress_counterexamples else 0.50
                        elif value in sd._CURRENT_FOCUS_PROGRESS_POSITIVE:
                            score = 0.20
                        elif value in sd._CURRENT_FOCUS_PROGRESS_NEGATIVE:
                            score = 0.80
                    vectors[index, 0] = score
                    vectors[index, index + 1] = (1.0 - score * score) ** 0.5
                vectors[-1, 0] = 1.0
                return vectors, self.embedding_space_id

        progress = classify_prompt_source_provenance_intent(
            progress_query, embedder=RouteCollisionEmbedder("progress"),
        )
        affect = classify_prompt_source_provenance_intent(
            affect_query, embedder=RouteCollisionEmbedder("affect"),
        )

        self.assertTrue(progress["current_focus_progress_evidence_route"])
        self.assertFalse(progress["affect_self_evidence_route"])
        self.assertTrue(affect["affect_self_evidence_route"])
        self.assertFalse(affect["current_focus_progress_evidence_route"])

    def test_social_checkin_uses_dynamic_baseline_relations_without_numeric_telemetry(self):
        context = affect_social_checkin_context(
            {"curiosity": 0.81, "relief": 0.62, "newly_learned_dimension": 0.44},
            {
                "valence": 0.31,
                "arousal": 0.56,
                "channels": {
                    "curiosity": {"value": 0.84, "baseline": 0.70, "deviation": 0.14},
                    "relief": {"value": 0.60, "baseline": 0.61, "deviation": -0.01},
                    "newly_learned_dimension": {"value": 0.47, "baseline": 0.40, "deviation": 0.07},
                },
            },
        )
        self.assertIn('"curiosity":"above_own_baseline"', context)
        self.assertIn('"newly_learned_dimension":"above_own_baseline"', context)
        self.assertNotIn("relief", context)
        self.assertNotIn("0.84", context)
        self.assertNotIn("0.31", context)
        self.assertIn("semantic dialogue router selected this affect-related scope independently of language", context)
        self.assertIn("do not let it displace the specific question", context)
        self.assertIn("Answer directly in the user's language", context)
        self.assertIn("Relief or satisfaction alone does not establish that circumstances have", context)
        self.assertIn("linked event and its recorded outcome support it", context)
        self.assertIn("Do not invent a surrounding situation from a channel value", context)
        self.assertIn("treat its value as equal to its baseline", context)
        self.assertIn("do not include it in a comparison of above/below-baseline channels", context)
        self.assertIn("does not establish the event's external trigger", context)
        self.assertIn("detailed evidence route only when the user asks for values", context)
        self.assertIn('"event_linked_appraisal_available":false', context)
        self.assertIn('"temporal_evidence":"latest change receipts only; no full trend"', context)
        self.assertIn('"causal_evidence":"external_cause_not_established"', context)
        self.assertNotIn("historical", context.casefold())
        self.assertFalse(affect_advisory_route_is_relevant(
            affect_status_query=True, affect_self_report_query=True,
        ))
        self.assertTrue(affect_advisory_route_is_relevant(affect_status_query=True))

    def test_social_checkin_projection_and_receipt_match_dynamic_live_channels(self):
        profile = {
            "curiosity": 0.81,
            "relief": 0.62,
            "newly_learned_dimension": 0.44,
            "private text": "must not leak",
        }
        snapshot = {
            "valence": 0.31,
            "arousal": 0.56,
            "mood_valence": 0.12,
            "mood_arousal": 0.34,
            "channels": {
                "curiosity": {
                    "value": 0.84, "baseline": 0.42, "deviation": 0.42,
                    "update_receipt": {
                        "status": "recorded", "age_seconds": 32.5,
                        "event_type": "drive_satisfied", "source": "pressure_system",
                        "turn_id": "turn-20", "cycle_id": "cycle-21",
                        "event_id": "affect-event-21",
                    },
                },
                "relief": {
                    "value": 0.60, "baseline": 0.25, "deviation": 0.35,
                    "update_receipt": {"status": "legacy_unattributed"},
                },
                "newly_learned_dimension": {"value": 0.47},
                "invalid name!": {"value": 0.99},
            },
            "recent_events": [{
                "timestamp": 1_800_000_000.0,
                "event_type": "surprise_detected",
                "source": "predictive_mind",
                "turn_id": "turn-22",
                "cycle_id": "cycle-23",
                "source_event_id": "event:22",
                "changes": {"curiosity": 0.04, "relief": 0.02},
                "appraisal": {"unexpectedness": 0.8, "prediction_confidence": 0.7},
                "appraisal_measurement_refs": {
                    "unexpectedness": "prediction_outcome.error_level",
                    "prediction_confidence": "prediction.confidence",
                },
            }],
            "private_text": "must not leak",
        }

        projection = affect_social_checkin_projection(profile, snapshot)
        receipt = affect_social_checkin_receipt(profile, snapshot)

        self.assertEqual(projection["channel_values"], {
            "curiosity": 0.84,
            "newly_learned_dimension": 0.47,
            "relief": 0.6,
        })
        self.assertEqual(projection["valence"], 0.31)
        self.assertEqual(projection["mood_arousal"], 0.34)
        self.assertEqual(projection["channel_baselines"], {
            "curiosity": {"baseline": 0.42, "deviation": 0.42},
            "relief": {"baseline": 0.25, "deviation": 0.35},
        })
        self.assertEqual(projection["channel_update_receipts"], {
            "curiosity": {
                "status": "recorded", "age_seconds": 32.5,
                "event_type": "drive_satisfied", "source": "pressure_system",
                "turn_id": "turn-20", "cycle_id": "cycle-21",
                "event_id": "affect-event-21",
            },
            "relief": {"status": "legacy_unattributed"},
        })
        self.assertEqual(projection["event_appraisals"], [{
            "event_ref": "event:22",
            "event_type": "surprise_detected",
            "source": "predictive_mind",
            "turn_id": "turn-22",
            "cycle_id": "cycle-23",
            "age_seconds": 0.0,
            "appraisal": {"unexpectedness": 0.8, "prediction_confidence": 0.7},
            "measurement_refs": {
                "unexpectedness": "prediction_outcome.error_level",
                "prediction_confidence": "prediction.confidence",
            },
            "channel_deltas": {"curiosity": 0.04, "relief": 0.02},
            "link_status": "same_event_applied_channel_delta",
            "cause_context": {},
            "cause_attribution": "no_cause_recorded",
            "external_cause_recorded": False,
            "current_turn_link": "not_established",
            "current_turn_causal_link": "not_established",
        }])
        self.assertEqual(projection["temporal_evidence"], {
            "status": "latest_per_channel_change_receipts",
            "scope": "latest_change_receipt_per_channel; no_full_time_series",
        })
        self.assertEqual(projection["causal_evidence"], {
            "status": "software_update_provenance_only",
            "scope": "producer_and_operation_do_not_establish_external_trigger_or_complete_cause",
        })
        self.assertEqual(receipt["context_mode"], "compact_social_checkin_snapshot")
        self.assertEqual(receipt["channel_values"], projection["channel_values"])
        self.assertEqual(receipt["channel_baselines"], projection["channel_baselines"])
        self.assertEqual(receipt["channel_update_receipts"], projection["channel_update_receipts"])
        self.assertEqual(receipt["event_appraisals"], projection["event_appraisals"])
        context = affect_social_checkin_context(profile, snapshot)
        self.assertIn('"event_appraisal_links":[{', context)
        self.assertIn('"event_type":"surprise_detected"', context)
        self.assertIn('"unexpectedness":"prediction_outcome.error_level"', context)
        self.assertIn('"channel_deltas":{"curiosity":0.04,"relief":0.02}', context)
        self.assertTrue(affect_social_checkin_prompt_retained(context, receipt))
        altered_receipt = dict(receipt, event_appraisals=[])
        self.assertFalse(affect_social_checkin_prompt_retained(context, altered_receipt))
        self.assertEqual(receipt["temporal_evidence"], projection["temporal_evidence"])
        self.assertEqual(receipt["causal_evidence"], projection["causal_evidence"])
        self.assertEqual(receipt["instant_affect"], {"valence": 0.31, "arousal": 0.56})
        self.assertEqual(receipt["slow_mood"], {"valence": 0.12, "arousal": 0.34})
        self.assertNotIn("private", repr(projection).casefold())
        self.assertNotIn("private", repr(receipt).casefold())

    def test_social_checkin_review_evidence_reuses_bounded_prompt_snapshot(self):
        import json
        from cognition.self_description import affect_causal_answer_contract

        profile = {"care": 0.50, "satisfaction": 0.47, "curiosity": 0.46}
        snapshot = {
            "channels": {
                "care": {"value": 0.50, "baseline": 0.50, "deviation": 0.0},
                "satisfaction": {"value": 0.47, "baseline": 0.46, "deviation": 0.01},
                "curiosity": {"value": 0.46, "baseline": 0.45, "deviation": 0.01},
            },
            "recent_events": [],
            "private_text": "must not leak",
        }
        evidence = affect_social_checkin_review_evidence(profile, snapshot)
        payload = json.loads(evidence)
        self.assertLessEqual(len(evidence), 8000)
        self.assertEqual(payload["channel_values"], {
            "care": 0.5, "curiosity": 0.46, "satisfaction": 0.47,
        })
        self.assertEqual(payload["channel_baselines"]["care"]["deviation"], 0.0)
        self.assertEqual(payload["channel_baselines"]["satisfaction"]["deviation"], 0.01)
        self.assertEqual(payload["causal_attribution"]["status"], "not_established")
        self.assertEqual(payload["causal_attribution"]["causal_edges"], [])
        causal_contract = affect_causal_answer_contract(evidence)
        self.assertIn("status=not_established; causal_edges=0", causal_contract)
        self.assertIn("No cause is established for the overall affect state", causal_contract)
        self.assertNotIn("learned_patterns", payload)
        self.assertNotIn("must not leak", evidence)
        self.assertEqual(
            affect_social_checkin_review_evidence(profile, snapshot, max_chars=256),
            "",
        )

    def test_compact_checkin_delivery_receipt_requires_same_qualitative_projection(self):
        profile = {"curiosity": 0.81, "relief": 0.62}
        snapshot = {
            "valence": 0.31, "arousal": 0.56,
            "channels": {
                "curiosity": {
                    "value": 0.81, "baseline": 0.42, "deviation": 0.39,
                    "update_receipt": {
                        "status": "recorded", "age_seconds": 12.0,
                        "event_type": "drive_satisfied", "source": "pressure_system",
                    },
                },
            },
        }
        context = affect_social_checkin_context(profile, snapshot)
        receipt = affect_social_checkin_receipt(profile, snapshot)

        self.assertTrue(affect_social_checkin_prompt_retained(context, receipt))
        self.assertFalse(affect_social_checkin_prompt_retained(
            context.replace('"curiosity":"above_own_baseline"', '"curiosity":"below_own_baseline"'), receipt,
        ))
        self.assertFalse(affect_social_checkin_prompt_retained(
            context.replace("━━ AFFECTIVE CHECK-IN: CURRENT SNAPSHOT ━━", ""), receipt,
        ))
        self.assertFalse(affect_social_checkin_prompt_retained(
            context.replace('"causal_evidence":"software_update_provenance_only"', '"causal_evidence":"unavailable"'), receipt,
        ))

    def test_compact_checkin_receipt_is_found_for_both_prompt_routes(self):
        receipt = {
            "context_mode": "compact_social_checkin_snapshot",
            "channel_values": {"curiosity": 0.81},
        }
        for stage_name in ("affect_self_report_context", "affect_checkin_context"):
            with self.subTest(stage_name=stage_name):
                found = affect_social_checkin_receipt_from_stages({
                    stage_name: {"output_summary": receipt},
                })
                self.assertEqual(found, receipt)
        self.assertEqual(
            affect_social_checkin_receipt_from_stages({
                "affect_self_report_context": {
                    "output_summary": {"context_mode": "integrated_narrative_evidence"}
                },
            }),
            {},
        )

    def test_social_checkin_has_a_final_non_narrative_prompt_contract(self):
        contract = affect_social_checkin_answer_contract()
        self.assertIn("CURRENT AFFECTIVE STATE RESPONSE GUIDANCE", contract)
        self.assertIn("semantic route or phrase-pattern match is not a prerequisite", contract)
        self.assertIn("primary conversation model interprets the user's current intent", contract)
        self.assertIn("qualitative baseline-relative channel relations", contract)
        self.assertIn("use exact channel values, baselines, per-channel receipts", contract)
        self.assertIn("do not blend in unrelated workspace goals, uncertainty counts, profile facts", contract)
        self.assertIn("configured response language", contract)
        self.assertIn("do not merely recite telemetry", contract)
        self.assertIn("not a fixed emotion-word list", contract)
        self.assertIn("Treat a channel near its own baseline as steady, not high or intense", contract)
        self.assertIn("absolute value below 0.02 is effectively at baseline", contract)
        self.assertIn("Every summary quality word must be supportable", contract)
        self.assertIn("Do not infer connection, closeness", contract)
        self.assertIn("no specific event-linked appraisal is recorded", contract)
        self.assertIn("One event is one observation", contract)
        self.assertIn("cannot establish a correlation, causal pattern", contract)
        self.assertIn("need/goal completion", contract)
        self.assertIn("Do not say that things are going well", contract)
        self.assertIn("broad social check-in", contract)
        self.assertIn("do not quote numeric telemetry or list channel names", contract)
        self.assertIn("Reserve values, channel-by-channel comparisons", contract)
        self.assertIn("Do not ask the user a return question", contract)
        self.assertIn("If no complete event_appraisal is supplied", contract)
        self.assertIn("Do not repeat a sentence or paragraph", contract)

    def test_affect_self_integration_context_requests_grounded_multidimensional_synthesis(self):
        context = affect_self_report_context(
            {"curiosity": 0.8, "relief": 0.6},
            "modeled state",
            {"event_type": "tension_released", "source": "internal_loop"},
            [], integration_mode=True,
            self_model_snapshot={
                "channels": {
                    "satisfaction": {
                        "value": 0.74, "baseline": 0.46, "deviation": 0.28,
                        "update_receipt": {
                            "status": "legacy_backfilled", "age_seconds": 3600,
                            "event_type": "drive_satisfied", "source": "pressure_system",
                            "cycle_id": "cycle-12",
                        },
                    },
                },
            },
        )
        self.assertIn("not merely its top one or two channels", context)
        self.assertIn("baseline deviations", context)
        self.assertIn("slower mood", context)
        self.assertIn("distinctive texture", context)
        self.assertIn("tension_released from internal_loop", context)
        self.assertIn("State description omitted", context)
        self.assertNotIn("State description: modeled state", context)
        self.assertIn("baseline deviation is the current value relative to that channel's baseline", context)
        self.assertIn("it is not a temporal change", context)
        self.assertIn("satisfaction: legacy_backfilled", context)
        self.assertIn("drive_satisfied, pressure_system, 3600s ago", context)
        self.assertIn("not external cause", context)

    def test_social_affect_self_report_grounds_narrative_in_modeled_dimensions(self):
        context = affect_self_report_context(
            {"curiosity": 0.81, "satisfaction": 0.74, "relief": 0.22},
            "positive modeled state",
        )

        self.assertIn("SELF-REPORT GROUNDING", context)
        self.assertIn("software-modeled affect dimensions", context)
        self.assertIn("curiosity=0.810", context)
        self.assertIn("satisfaction=0.740", context)
        self.assertIn("relief=0.220", context)
        self.assertIn("positive valence or arousal alone does not establish a particular feeling", context)

    def test_affect_self_report_receipt_matches_prompt_channel_values(self):
        from cognition.self_description import (
            affect_self_report_prompt_context,
            affect_self_report_value_receipt,
        )

        profile = {"curiosity": 0.8, "relief": 0.6, "surprise": 0.5}
        snapshot = {
            "channels": {
                "curiosity": {"value": 0.81, "baseline": 0.30, "deviation": 0.51},
                "satisfaction": {
                    "value": 0.74, "baseline": 0.46, "deviation": 0.28,
                    "update_receipt": {
                        "status": "recorded", "age_seconds": 32.5,
                        "event_type": "drive_satisfied", "source": "pressure_system",
                        "turn_id": "turn-20", "cycle_id": "cycle-21",
                        "event_id": "affect-event-21",
                    },
                },
                "relief": {"value": 0.58, "baseline": 0.20, "deviation": 0.38},
                "surprise": {"value": 0.49, "baseline": 0.20, "deviation": 0.29},
            },
            "valence": 0.18, "arousal": 0.64,
            "mood_valence": 0.11, "mood_arousal": 0.39,
        }
        context = affect_self_report_context(profile, self_model_snapshot=snapshot)
        receipt = affect_self_report_value_receipt(
            profile,
            snapshot,
            [{
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "timestamp": 100.0,
                "turn_id": "turn-17",
                "changes": {"curiosity": 0.022, "surprise": 0.024, "unknown_channel": 0.4},
                "cause_context": {
                    "drive": "vitality", "origin": "sleep_phase_transition",
                    "phase_from": "idle", "phase_to": "sleep",
                    "user_text": "private",
                },
                "user_text": "private prose",
            }],
            {"event_type": "memory_intrusion", "source": "memory_intrusion_system"},
            current_turn_id="turn-current",
        )

        self.assertIn("curiosity=0.810", context)
        self.assertIn("satisfaction: recorded", context)
        self.assertIn("drive_satisfied, pressure_system, 32s ago", context)
        self.assertEqual(receipt["channel_update_receipts"]["satisfaction"], {
            "status": "recorded", "age_seconds": 32.5,
            "event_type": "drive_satisfied", "source": "pressure_system",
            "turn_id": "turn-20", "cycle_id": "cycle-21",
            "event_id": "affect-event-21",
        })
        typed_context = affect_self_report_prompt_context(
            profile, snapshot,
            current_turn_id="turn-current",
        )
        self.assertIn('"channel_update_receipts":{"satisfaction":{', typed_context)
        self.assertIn('"event_type":"drive_satisfied"', typed_context)
        self.assertEqual(receipt["channel_values"], {
            "curiosity": 0.81, "relief": 0.58,
            "satisfaction": 0.74, "surprise": 0.49,
        })
        self.assertEqual(receipt["instant_affect"], {"valence": 0.18, "arousal": 0.64})
        self.assertEqual(receipt["slow_mood"], {"valence": 0.11, "arousal": 0.39})
        self.assertEqual(receipt["recorded_events"][0]["event_type"], "drive_satisfied")
        self.assertEqual(receipt["recorded_events"][0]["changes"], {
            "curiosity": 0.022, "surprise": 0.024,
        })
        self.assertEqual(receipt["recorded_events"][0]["turn_id"], "turn-17")
        self.assertEqual(receipt["recorded_events"][0]["current_turn_link"], "different_turn")
        self.assertEqual(receipt["recorded_events"][0]["cause_attribution"], "recorded_internal_trigger_context")
        self.assertIs(receipt["recorded_events"][0]["external_cause_recorded"], False)
        self.assertEqual(receipt["recorded_events"][0]["current_turn_causal_link"], "not_established")
        self.assertEqual(receipt["recorded_events"][0]["cause_context"], {
            "drive": "vitality", "origin": "sleep_phase_transition",
            "phase_from": "idle", "phase_to": "sleep",
        })
        self.assertEqual(receipt["recorded_events"][0]["effect_relation"], "recorded_channel_delta_applied")
        self.assertEqual(receipt["recorded_events"][0]["effect_channels"], ["curiosity", "surprise"])
        self.assertEqual(receipt["latest_recorded_event"]["event_type"], "drive_satisfied")
        self.assertNotIn("private", repr(receipt))

    def test_event_linked_interpretation_requires_complete_measured_appraisal(self):
        import json
        import time
        from cognition.self_description import (
            affect_event_interpretation_eligible,
            affect_self_report_prompt_context,
            render_detailed_affect_status,
        )

        event = {
            "timestamp": time.time(),
            "event_type": "drive_satisfied",
            "source": "pressure_system",
            "cycle_id": "cycle-vitality-1",
            "source_event_id": "event:vitality-1",
            "cause_context": {"drive": "vitality"},
            "changes": {"satisfaction": 0.01, "relief": 0.01},
        }
        context = affect_self_report_prompt_context(
            {"satisfaction": 0.5, "relief": 0.4},
            {"channels": {
                "satisfaction": {"value": 0.5, "baseline": 0.46, "deviation": 0.04},
                "relief": {"value": 0.4, "baseline": 0.3, "deviation": 0.1},
            }},
            recent_events=[event],
        )
        data = json.loads(context.split("AFFECT DATA (typed snapshot):\n", 1)[1].split("\nCAUSE REPORT RULE:", 1)[0])
        self.assertEqual(
            data["event_linked_interpretation_status"],
            "unavailable_no_complete_event_appraisal",
        )
        self.assertEqual(data["eligible_event_refs"], [])
        self.assertFalse(affect_event_interpretation_eligible(context))
        response = render_detailed_affect_status(context, language="en")
        self.assertIn("satisfaction=0.50", response)
        self.assertIn("no complete measured appraisal", response)
        self.assertIn("do not establish a specific feeling or its cause", response)

        event.update({
            "appraisal": {"pressure_before": 0.4, "pressure_reduction": 0.1},
            "appraisal_measurement_refs": {
                "pressure_before": "pressure_reservoir.vitality.level_before",
                "pressure_reduction": "pressure_reservoir.vitality.level_delta",
            },
        })
        eligible_context = affect_self_report_prompt_context(
            {"satisfaction": 0.5, "relief": 0.4},
            {"channels": {
                "satisfaction": {"value": 0.5, "baseline": 0.46, "deviation": 0.04},
                "relief": {"value": 0.4, "baseline": 0.3, "deviation": 0.1},
            }},
            recent_events=[event],
        )
        eligible_data = json.loads(
            eligible_context.split("AFFECT DATA (typed snapshot):\n", 1)[1]
            .split("\nCAUSE REPORT RULE:", 1)[0]
        )
        self.assertEqual(
            eligible_data["event_linked_interpretation_status"],
            "eligible_measured_event_appraisal_present",
        )
        self.assertEqual(eligible_data["eligible_event_refs"], ["event:vitality-1"])
        self.assertTrue(affect_event_interpretation_eligible(eligible_context))

    def test_affect_review_evidence_is_compact_complete_and_never_truncated(self):
        import json

        profile = {"curiosity": 0.8, "relief": 0.7}
        events = [{
            "event_type": "memory_intrusion", "source": "memory_intrusion",
            "timestamp": 100.0, "changes": {"curiosity": 0.02},
        }]
        evidence = affect_self_report_review_evidence(
            profile, recent_events=events, current_turn_id="turn-current",
        )
        payload = json.loads(evidence)
        self.assertEqual(
            payload["causal_attribution"],
            {
                "status": "not_established",
                "causal_edges": [],
                "interpretation": (
                    "event type, producer, and internal drive tags identify logged metadata; "
                    "they do not establish what caused the current affect profile"
                ),
            },
        )
        event = payload["recorded_events"][0]
        self.assertLessEqual(len(evidence), 3600)
        self.assertNotIn("effect_relation", event)
        self.assertEqual(event["changes"], {"curiosity": 0.02})
        self.assertNotIn("effect_channels", event)
        self.assertEqual(event["cause_attribution"], "no_cause_recorded")
        self.assertEqual(event["current_turn_link"], "no_turn_id_recorded")
        self.assertEqual(payload["causal_attribution"]["status"], "not_established")
        self.assertEqual(
            affect_self_report_review_evidence(
                {f"channel_{index:02d}_with_long_name": 0.5 for index in range(64)},
                recent_events=events, current_turn_id="turn-current", max_chars=256,
            ),
            "",
        )

    def test_learned_affect_receipt_above_legacy_limit_remains_complete(self):
        import json

        learned = {}
        for index in range(8):
            concept_id = f"affect_{index + 10:04d}"
            quote = f"Measured appraisal episode {index}: " + ("q" * 170)
            learned[concept_id] = {
                "status": "consolidated",
                "episodes": 45 + index,
                "pattern_strength": 0.8,
                "dimensions": {
                    "drive_pressure_before": 0.15 + index / 100,
                    "drive_pressure_reduction": 0.05,
                },
                "measurement_refs": {
                    "drive_pressure_before": "pressure_reservoir.level_before",
                    "drive_pressure_reduction": "pressure_reservoir.level_delta",
                },
                "interpretations": [{
                    "status": "hypothesis",
                    "text": "A recurring provisional interpretation " + ("m" * 150),
                    "language": "en",
                    "evidence_quote": quote,
                    "source_turn_id": f"turn-{index}",
                    "source_episode_ids": [f"episode-{index}-a", f"episode-{index}-b"],
                }],
            }

        evidence = affect_self_report_review_evidence(
            {f"channel_{index}": 0.5 for index in range(12)},
            current_turn_id="turn-current",
            learned_channels=learned,
        )
        self.assertGreater(len(evidence), 4000)
        self.assertLessEqual(len(evidence), 8000)
        payload = json.loads(evidence)
        self.assertEqual(len(payload["learned_patterns"]), 8)
        self.assertEqual(
            payload["learned_patterns"]["affect_0010"]["appraisal_dimensions"][
                "drive_pressure_before"
            ],
            0.15,
        )
        self.assertEqual(
            payload["learned_patterns"]["affect_0010"]["measurement_refs"][
                "drive_pressure_reduction"
            ],
            "pressure_reservoir.level_delta",
        )
        self.assertEqual(
            payload["learned_patterns"]["affect_0010"]["interpretation"]["status"],
            "hypothesis",
        )

        from cognition.self_description import affect_self_report_prompt_context
        context = affect_self_report_prompt_context(
            {f"channel_{index}": 0.5 for index in range(12)},
            current_turn_id="turn-current",
            learned_channels=learned,
        )
        typed_payload = context.split("AFFECT DATA (typed snapshot):\n", 1)[1].split(
            "\nCAUSE REPORT RULE", 1
        )[0]
        prompt_payload = json.loads(typed_payload)
        self.assertEqual(len(prompt_payload["learned_patterns"]), 8)
        self.assertIsNone(prompt_payload["learned_patterns"]["affect_0010"]["interpretation"])
        policy = prompt_payload["semantics"]["learned_pattern_policy"]
        self.assertIn("dimension=value (measurement_ref=...)", policy)
        self.assertIn("names or references alone are an incomplete answer", policy)
        self.assertIn("distinct recorded samples", policy)
        self.assertIn("does not establish continuous duration", policy)
        self.assertIn("no validated emotional meaning yet", policy)

    def test_affect_review_evidence_compacts_zero_deltas_without_losing_event_status(self):
        import json

        channels = {
            f"channel_{index:02d}": {
                "value": 0.5, "baseline": 0.4, "deviation": 0.1,
            }
            for index in range(11)
        }
        profile = {name: 0.5 for name in channels}
        snapshot = {
            "channels": channels,
            "valence": 0.2, "arousal": 0.4,
            "mood_valence": 0.1, "mood_arousal": 0.3,
        }
        zero_changes = {name: 0.0 for name in channels}
        events = [
            {
                "event_type": "interaction_appraisal",
                "source": "update_from_interaction",
                "changes": zero_changes,
            },
            {
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "changes": {**zero_changes, "channel_02": 0.012},
                "cause_context": {"drive": "coherence"},
            },
        ]

        evidence = affect_self_report_review_evidence(
            profile, snapshot, events, current_turn_id="turn-current",
        )

        self.assertTrue(evidence)
        self.assertLessEqual(len(evidence), 4000)
        payload = json.loads(evidence)
        self.assertEqual(
            payload["recorded_events"][0]["effect_relation"],
            "recorded_zero_channel_delta",
        )
        self.assertEqual(payload["recorded_events"][0]["changes"], {})
        self.assertEqual(
            payload["recorded_events"][1]["changes"], {"channel_02": 0.012},
        )
        self.assertNotIn("effect_channels", payload["recorded_events"][1])
        self.assertNotIn("effect_relation", payload["recorded_events"][1])
        self.assertEqual(
            payload["recorded_events"][1]["cause_attribution"],
            "internal_drive_tag_only",
        )

    def test_affect_review_evidence_keeps_five_event_window_with_full_channel_profile(self):
        import json

        names = [f"channel_{index:02d}" for index in range(12)]
        profile = {name: 0.5 for name in names}
        snapshot = {
            "channels": {
                name: {"value": 0.5, "baseline": 0.4, "deviation": 0.1}
                for name in names
            },
            "valence": 0.2, "arousal": 0.4,
            "mood_valence": 0.1, "mood_arousal": 0.3,
        }
        events = [
            {
                "event_type": "drive_satisfied" if index == 2 else "affect_regulation",
                "source": "pressure_system" if index == 2 else "emotional_state_regulator",
                "turn_id": None,
                "changes": {**{name: 0.0 for name in names}, names[index]: 0.01},
                "cause_context": {"drive": "expression"} if index == 2 else {},
            }
            for index in range(5)
        ]

        evidence = affect_self_report_review_evidence(
            profile, snapshot, events, current_turn_id="turn-current",
        )

        self.assertTrue(evidence)
        self.assertLessEqual(len(evidence), 4000)
        payload = json.loads(evidence)
        self.assertEqual(len(payload["recorded_events"]), 5)
        self.assertEqual(len(payload["channel_values"]), 12)
        self.assertEqual(payload["causal_attribution"]["status"], "not_established")

    def test_zero_only_affect_event_is_not_reported_as_applied_channel_change(self):
        from cognition.self_description import affect_self_report_value_receipt

        receipt = affect_self_report_value_receipt(
            {"warmth": 0.7},
            recent_events=[{
                "event_type": "interaction_appraisal",
                "source": "update_from_interaction",
                "changes": {"warmth": 0.0},
            }],
            current_turn_id="turn-current",
        )

        event = receipt["recorded_events"][0]
        self.assertEqual(event["effect_relation"], "recorded_zero_channel_delta")
        self.assertEqual(event["effect_channels"], [])

    def test_direct_affect_report_separates_co_present_channels_from_causation(self):
        context = affect_self_report_context(
            {"curiosity": 0.9, "relief": 0.8},
            recent_events=[
                {"event_type": "drive_satisfied", "source": "pressure_system", "turn_id": "turn-old", "changes": {"relief": 0.1}},
                {"event_type": "affect_regulation", "source": "state_regulator", "changes": {"curiosity": -0.1}},
                {"event_type": "memory_intrusion", "source": "intrusion", "turn_id": "turn-now", "changes": {"curiosity": 0.1}},
            ],
            current_turn_id="turn-now",
            self_model_snapshot={
                "channels": {
                    "curiosity": {"value": 0.9},
                    "relief": {"value": 0.8},
                },
                "valence": 0.9, "arousal": 0.7,
                "mood_valence": 0.8, "mood_arousal": 0.6,
            },
        )

        self.assertIn("co-present measurements", context)
        self.assertIn("A value in one is not evidence that it caused a value in another", context)
        self.assertIn("State a causal relationship only when a timestamped event explicitly records it", context)
        self.assertIn("`no_turn_id_recorded` means the log has no turn association", context)
        self.assertIn("not that an external event occurred", context)
        self.assertIn("Do not attribute an update to the user", context)
        self.assertIn("external_cause_recorded=false", context)
        self.assertIn("current_turn_causal_link=not_established", context)
        self.assertIn("current_turn_link=different_turn", context)
        self.assertIn("current_turn_link=no_turn_id_recorded", context)
        self.assertIn("current_turn_link=same_turn", context)
        self.assertIn("positive valence co-occurs with high satisfaction", context)
        self.assertIn("does not show whether either causes the other", context)
        self.assertNotIn("driven", context.casefold())

    def test_integrated_affect_report_blocks_unsupported_causal_narrative(self):
        context = affect_self_report_context(
            {"relief": 0.8, "satisfaction": 0.9},
            recent_events=[{
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "changes": {"relief": 0.01, "satisfaction": 0.01},
                "cause_context": {"drive": "coherence"},
            }],
            integration_mode=True,
        )

        self.assertIn("Interpret only the co-presence and contrast of measured dimensions", context)
        self.assertIn("no explanatory story is supported", context)
        self.assertIn("A later disclaimer does not repair an earlier unsupported explanation", context)
        self.assertIn("recorded_drive_tag=coherence (modeled drive; no upstream trigger recorded)", context)
        self.assertIn("no upstream trigger recorded", context)

    def test_affect_evidence_prompt_uses_typed_snapshot_and_disambiguates_baseline(self):
        import json
        from cognition.self_description import (
            AFFECT_SELF_REPORT_PROMPT_MARKER,
            affect_self_report_prompt_context,
        )

        context = affect_self_report_prompt_context(
            {"relief": 0.8, "satisfaction": 0.9},
            {
                "channels": {
                    "relief": {"value": 0.8, "baseline": 0.3, "deviation": 0.5},
                    "satisfaction": {"value": 0.9, "baseline": 0.4, "deviation": 0.5},
                },
                "valence": 0.8,
                "arousal": 0.6,
                "mood_valence": 0.7,
                "mood_arousal": 0.5,
            },
            [{
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "changes": {"relief": 0.01},
                "cause_context": {"drive": "coherence"},
            }],
            current_turn_id="turn-current",
            learned_channels={
                "affect_0002": {
                    "status": "consolidated", "episodes": 45,
                    "pattern_strength": 0.81,
                    "dimensions": {
                        "drive_pressure_before": 0.15,
                        "drive_pressure_reduction": 0.05,
                    },
                    "measurement_refs": {
                        "drive_pressure_before": "pressure_reservoir.level_before",
                        "drive_pressure_reduction": "pressure_reservoir.level_delta",
                    },
                },
            },
        )

        self.assertTrue(context.startswith(
            AFFECT_SELF_REPORT_PROMPT_MARKER + "\nAFFECT DATA (typed snapshot):\n"
        ))
        payload_text = context.split("AFFECT DATA (typed snapshot):\n", 1)[1].split(
            "\nCAUSE REPORT RULE", 1
        )[0]
        payload = json.loads(payload_text)
        self.assertEqual(payload["causal_attribution"]["status"], "not_established")
        self.assertEqual(payload["causal_attribution"]["causal_edges"], [])
        self.assertIn("not change over time", payload["semantics"]["baseline_deviation"])
        self.assertEqual(payload["recorded_events"][0]["operation_label"], "drive_satisfied")
        self.assertEqual(payload["recorded_events"][0]["drive_tag"], "coherence")
        self.assertEqual(payload["recorded_events"][0]["causal_status"], "not_established")
        learned = payload["learned_patterns"]["affect_0002"]
        self.assertEqual(learned["episodes"], 45)
        self.assertEqual(learned["appraisal_dimensions"]["drive_pressure_before"], 0.15)
        self.assertEqual(
            learned["measurement_refs"]["drive_pressure_reduction"],
            "pressure_reservoir.level_delta",
        )
        self.assertEqual(payload["channel_values"]["relief"], 0.8)
        self.assertIn("not a cause or trigger", payload["semantics"]["drive_tag"])
        self.assertIn("before/after story", payload["semantics"]["interpretation_policy"])
        self.assertEqual(payload["recorded_events"][0]["cause_context"], {"drive": "coherence"})
        self.assertNotIn("cause_attribution", payload["recorded_events"][0])
        self.assertIn("CAUSE REPORT RULE", context)
        self.assertIn("do not invent a preceding event", context)
        self.assertIn("no overall-profile cause is established", context)
        self.assertIn("do not infer one", context)
        self.assertIn("learned_patterns", context)
        self.assertIn("use only learned_patterns", context)
        self.assertIn("dimension=value (measurement_ref=...)", context)
        self.assertIn("names/references without values are incomplete", context)

    def test_affect_evidence_selects_freshest_event_instead_of_stale_latest_hint(self):
        import json
        from cognition.self_description import affect_self_report_value_receipt

        receipt = affect_self_report_value_receipt(
            {"relief": 0.6},
            recent_events=[
                {"event_type": "drive_satisfied", "source": "pressure_system",
                 "timestamp": 90.0, "changes": {"relief": 0.01}},
                {"event_type": "interaction_appraisal", "source": "interaction",
                 "timestamp": 99.0, "changes": {"relief": 0.0}},
            ],
            latest_event={
                "event_type": "drive_satisfied", "source": "pressure_system",
                "timestamp": 90.0, "changes": {"relief": 0.01},
            },
            current_turn_id="turn-current",
        )

        self.assertEqual(
            receipt["latest_recorded_event"]["event_type"], "interaction_appraisal",
        )

    def test_affect_evidence_generation_controls_bound_variance_and_length(self):
        from cognition.self_description import affect_evidence_generation_controls

        self.assertEqual(
            affect_evidence_generation_controls(0.82, 2048),
            {"temperature": 0.25, "max_tokens": 1024},
        )
        self.assertEqual(
            affect_evidence_generation_controls(0.1, 256),
            {"temperature": 0.1, "max_tokens": 256},
        )
        self.assertEqual(
            affect_evidence_generation_controls(float("nan"), 10),
            {"temperature": 0.25, "max_tokens": 64},
        )

    def test_protected_affect_causal_contract_projects_only_recorded_edges(self):
        import json
        from cognition.self_description import affect_causal_answer_contract

        no_cause = affect_causal_answer_contract(json.dumps({
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "recorded_events": [{"operation_label": "drive_satisfied", "drive_tag": "expression"}],
        }))
        assert "status=not_established; causal_edges=0" in no_cause
        assert "No cause is established for the overall affect state" in no_cause
        assert "Do not infer a cause from a drive" in no_cause
        assert "internal drive tag" in no_cause
        assert "drive_satisfied" not in no_cause

        unavailable = affect_causal_answer_contract("not-json")
        assert "status=unavailable" in unavailable
        assert "do not claim a cause" in unavailable

        established = affect_causal_answer_contract(json.dumps({
            "causal_attribution": {
                "status": "established",
                "causal_edges": [{"event_id": "event-7", "target_id": "affect-2"}],
            },
        }))
        assert "status=established" in established
        assert "event-7" in established
        assert "affect-2" not in established

    def test_protected_affect_causal_contract_preserves_scoped_event_update_receipt(self):
        import json
        from cognition.self_description import affect_causal_answer_contract

        contract = affect_causal_answer_contract(json.dumps({
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "recorded_events": [{
                "source_event_id": "event:sleep-phase-842",
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "affect_update_link": "same_event_applied_channel_delta",
                "cause_context": {
                    "drive": "vitality",
                    "origin": "sleep_phase_transition",
                    "phase_from": "active",
                    "phase_to": "sleep",
                },
                "changes": {"satisfaction": 0.0017, "relief": 0.002, "frustration": -0.0006},
            }],
        }))

        assert "no cause is established for the overall current affect profile" in contract
        assert "event:sleep-phase-842" in contract
        assert "sleep_phase_transition" in contract
        assert "satisfaction" in contract and "0.0017" in contract
        assert "does not establish an external trigger" in contract
        assert "Do not deny that these event-specific update receipts exist" in contract

        no_link = affect_causal_answer_contract(json.dumps({
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "recorded_events": [{
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "cause_context": {"drive": "vitality"},
                "changes": {"satisfaction": 0.01},
            }],
        }))
        assert "no qualifying event-to-channel update receipt is present" in no_link
        assert "event-specific update receipts exist" not in no_link

    def test_internal_drive_tag_is_explicitly_not_a_trigger_or_goal_outcome(self):
        context = affect_self_report_context(
            {"relief": 0.8},
            recent_events=[{
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "turn_id": None,
                "changes": {"relief": 0.02},
                "cause_context": {"drive": "coherence"},
            }],
            current_turn_id="turn-current",
        )

        assert "cause_attribution=internal_drive_tag_only" in context
        assert "no upstream trigger recorded" in context
        assert "CAUSAL ATTRIBUTION STATUS: No cause or causal edge is established" in context
        assert "CAUSAL EVIDENCE: status=not_established; causal_edges=[]" in context
        assert "Recorded internal drive tag(s): coherence" in context
        assert "do not identify an event trigger" in context
        assert "When asked for the cause, say that the cause is not established" in context
        assert "Do not claim that satisfaction is why valence is positive" in context
        self.assertLess(
            context.index("CAUSAL ATTRIBUTION STATUS"),
            context.index("Affect channels:"),
        )

    def test_affect_report_says_cause_unestablished_when_there_are_no_event_receipts(self):
        context = affect_self_report_context(
            {"satisfaction": 0.9, "valence": 0.8},
            recent_events=[],
        )

        assert (
            "CAUSAL ATTRIBUTION STATUS: No affect-changing event receipt is available; "
            "the cause is not established by the available records."
        ) in context

    def test_affect_self_integration_includes_baseline_mood_and_allows_grounded_mixtures(self):
        context = affect_self_report_context(
            {"curiosity": 0.75, "anxiety": 0.42},
            latest_event={"event_type": "prediction_error", "source": "belief_revision"},
            integration_mode=True,
            self_model_snapshot={
                "channels": {
                    "curiosity": {"value": 0.75, "baseline": 0.30, "deviation": 0.45},
                    "anxiety": {"value": 0.42, "baseline": 0.20, "deviation": 0.22},
                },
                "valence": 0.18,
                "arousal": 0.64,
                "mood_valence": 0.11,
                "mood_arousal": 0.39,
            },
        )
        self.assertIn("curiosity=0.750", context)
        self.assertIn("curiosity: baseline=0.300, deviation=+0.450", context)
        self.assertIn("anxiety: baseline=0.200, deviation=+0.220", context)
        self.assertIn("Immediate affect projection: valence=+0.180, arousal=0.640", context)
        self.assertIn("Slow mood: valence=+0.110, arousal=0.390", context)
        self.assertIn("mark it as an interpretation, not another measurement", context)
        self.assertIn("do not infer that one channel caused another", context)
        self.assertIn("satisfaction does not prove a goal was met", context)
        self.assertIn("warmth does not establish affinity with a person", context)
        self.assertIn("does not prove a goal or task was completed", context)
        self.assertNotIn("synthetic or biological", context)

    def test_affect_self_integration_uses_cause_receipts_and_persisted_history(self):
        from time import time
        context = affect_self_report_context(
            {"curiosity": 0.75, "anxiety": 0.42},
            latest_event={"event_type": "time_decay", "source": "elapsed_time"},
            recent_events=[
                {
                    "timestamp": time() - 1,
                    "event_type": "time_decay",
                    "source": "elapsed_time",
                    "changes": {"warmth": -0.02},
                },
                {
                    "timestamp": time() - 5,
                    "event_type": "contradiction_detected",
                    "source": "belief_revision",
                    "turn_id": "cause-turn-1",
                    "changes": {"anxiety": 0.04, "curiosity": 0.03},
                },
            ],
            integration_mode=True,
            historical_traces=[{
                "age_seconds": 3600,
                "turn_id": "memory-turn-1",
                "affect_profile": {"channels": {
                    "curiosity": {"value": 0.68, "deviation": 0.38},
                    "warmth": {"value": 0.62, "deviation": 0.21},
                }},
            }],
        )
        self.assertIn("Latest recorded affect-changing appraisal: contradiction_detected from belief_revision", context)
        self.assertIn("turn=cause-turn-1", context)
        self.assertIn("Recorded modeled-state update", context)
        self.assertIn("not an independently verified external outcome", context)
        self.assertIn("producer=belief_revision", context)
        self.assertNotIn("Recorded affect event: type=time_decay", context)
        self.assertIn("Persisted self-affect moment (3600s ago, turn=memory-turn-1)", context)
        self.assertIn("curiosity=0.68 (+0.38 vs baseline)", context)
        self.assertIn("not proof of a cause or uninterrupted persistence", context)

    def test_affect_self_integration_ignores_zero_delta_appraisal_as_a_cause(self):
        context = affect_self_report_context(
            {"warmth": 0.7},
            latest_event={"event_type": "interaction_appraisal", "source": "update_from_interaction"},
            recent_events=[{
                "event_type": "interaction_appraisal",
                "source": "update_from_interaction",
                "changes": {"warmth": 0.0, "curiosity": 0.00001},
            }],
            integration_mode=True,
        )
        self.assertIn("Latest recorded affect-changing appraisal: none recorded", context)
        self.assertNotIn("Recorded affect event: type=interaction_appraisal", context)

    def test_social_status_answer_is_a_deterministic_projection_of_modeled_channels(self):
        evidence = (
            "Affect channels: curiosity=0.730, warmth=0.910, satisfaction=0.200\n"
            "Immediate affect projection: valence=+0.380, arousal=0.520\n"
            "State description: stable\n"
            "Latest recorded affect-changing appraisal: none recorded."
        )
        answer = render_affect_self_report(evidence, language="en")
        self.assertEqual(
            answer,
            "I’m doing well, thanks. My modeled affect is broadly positive right now.",
        )
        self.assertNotRegex(answer, r"\b\d+(?:\.\d+)?\b")
        self.assertEqual(
            render_affect_self_report(
                "Immediate affect projection: valence=-0.400, arousal=0.700", language="fr",
            ),
            "Mon état affectif modélisé est plutôt négatif en ce moment, mais je suis là et prêt à échanger.",
        )
        self.assertEqual(
            render_affect_self_report("Affect channels: warmth=1.000", language="en"),
            "I’m here, thanks for asking. I don’t have a usable affect projection to summarize.",
        )

    def test_affect_context_and_event_receipts_accept_new_data_channels_without_lexical_whitelist(self):
        from time import time
        context = affect_self_report_context(
            {"awe": 0.72, "ambivalence": 0.65},
            recent_events=[{
                "timestamp": time() - 1,
                "event_type": "novel_internal_event",
                "source": "prediction_system",
                "changes": {"awe": 0.12, "ambivalence": -0.08},
            }],
            integration_mode=True,
        )
        self.assertIn("awe=0.720", context)
        self.assertIn("ambivalence=0.650", context)
        self.assertIn("awe=+0.120", context)
        self.assertIn("ambivalence=-0.080", context)

    def test_direct_affect_status_uses_structured_snapshot_but_causal_analysis_stays_open(self):
        query = (
            "Quelles émotions fonctionnelles sont actives en toi maintenant ? "
            "Décris-les en te basant sur les signaux internes disponibles, "
            "et précise si une cause précise est enregistrée."
        )
        self.assertTrue(is_structured_affect_status_query(query))
        self.assertTrue(is_self_affect_query(query))
        self.assertFalse(is_structured_affect_status_query(
            "Why did your feelings change after the last conversation?"
        ))
        causal_query = "Why did your feelings change after the last conversation?"
        self.assertTrue(is_affect_change_analysis_query(causal_query))
        self.assertFalse(is_affect_change_analysis_query("What emotions are active in you now?"))

        evidence = (
            "Affect channels: curiosity=0.791, warmth=0.997, satisfaction=0.959, relief=0.555\n"
            "Latest recorded affect-changing appraisal: drive_satisfied from pressure_system "
            "(drive=coherence), 171.1s ago."
        )
        answer = render_detailed_affect_status(evidence, language="fr")
        self.assertIn("warmth=1.00", answer)
        self.assertIn("satisfaction=0.96", answer)
        self.assertIn("drive_satisfied from pressure_system", answer)
        self.assertIn("ne prouve pas la cause", answer)
        self.assertNotIn("sensations humaines", answer)
        self.assertNotIn(".. Elle", answer)

    def test_detailed_affect_renderer_consumes_the_typed_json_snapshot(self):
        from cognition.self_description import affect_self_report_prompt_context

        evidence = affect_self_report_prompt_context(
            {"warmth": 0.997, "satisfaction": 0.959, "relief": 0.555},
            {"valence": 0.2, "arousal": 0.4},
            [],
            None,
            current_turn_id="affect-render-test",
        )
        answer = render_detailed_affect_status(evidence, language="en")

        self.assertIn("warmth=1.00", answer)
        self.assertIn("satisfaction=0.96", answer)
        self.assertIn("relief=0.56", answer)
        self.assertIn(
            "No complete measured event appraisal is recorded.", answer,
        )
        self.assertNotIn("No usable affect-channel snapshot", answer)

        incomplete_event = (
            '{"channel_values":{"warmth":0.75},'
            '"latest_recorded_event":{"age_seconds":17.8},'
            '"causal_attribution":{"causal_edges":[]}}'
        )
        incomplete_answer = render_detailed_affect_status(incomplete_event, language="en")
        self.assertIn("No complete affect appraisal appears in the supplied event window.", incomplete_answer)
        self.assertNotIn("unspecified source", incomplete_answer)

    def test_detailed_affect_renderer_reports_baselines_and_update_receipts_without_calling_them_causes(self):
        import json

        evidence = json.dumps({
            "channel_values": {
                "warmth": 0.502,
                "satisfaction": 0.713,
                "relief": 0.630,
            },
            "channel_baselines": {
                "warmth": {"baseline": 0.491, "deviation": 0.011},
                "satisfaction": {"baseline": 0.460, "deviation": 0.253},
                "relief": {"baseline": 0.292, "deviation": 0.338},
            },
            "channel_update_receipts": {
                "warmth": {"status": "legacy_unattributed"},
                "satisfaction": {
                    "status": "recorded", "age_seconds": 649.1,
                    "event_type": "self_influence", "source": "emotional_memory_residue",
                    "cause_context": {
                        "drive": "vitality", "origin": "sleep_phase_transition",
                        "phase_from": "sleep", "phase_to": "dream",
                        "private_text": "must not leak",
                    },
                },
                "relief": {
                    "status": "recorded", "age_seconds": 649.1,
                    "event_type": "self_influence", "source": "emotional_memory_residue",
                },
            },
            "recorded_events": [],
            "latest_recorded_event": None,
            "causal_attribution": {"status": "not_established", "causal_edges": []},
        }, ensure_ascii=False)

        answer = render_detailed_affect_status(evidence, language="en")

        self.assertIn("satisfaction=0.71 (baseline=0.46, deviation=+0.253)", answer)
        self.assertIn("warmth=0.50 (baseline=0.49, deviation=+0.011)", answer)
        self.assertIn("satisfaction: self_influence from emotional_memory_residue, 649s ago, internal origin=sleep_phase_transition, phase=sleep->dream", answer)
        self.assertIn("warmth: older update origin unavailable", answer)
        self.assertIn("No complete affect appraisal appears in the supplied event window", answer)
        self.assertNotIn("must not leak", answer)
        self.assertIn("do not establish an external trigger or complete cause", answer)
        self.assertNotIn("No recent affect-changing appraisal", answer)

    def test_detailed_affect_renderer_reports_scoped_event_update_without_overclaiming_cause(self):
        import json

        evidence = json.dumps({
            "channel_values": {"satisfaction": 0.48, "relief": 0.32},
            "channel_baselines": {},
            "channel_update_receipts": {},
            "recorded_events": [{
                "event_ref": "event:sleep-842",
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "event_affect_link": "same_event_applied_channel_delta",
                "channel_deltas": {"satisfaction": 0.0017, "relief": 0.002},
                "cause_context": {
                    "drive": "vitality",
                    "origin": "sleep_phase_transition",
                    "phase_from": "active",
                    "phase_to": "sleep",
                },
            }],
            "latest_recorded_event": {
                "event_type": "drive_satisfied", "source": "pressure_system", "age_seconds": 1740,
            },
            "causal_attribution": {"status": "not_established", "causal_edges": []},
        })

        answer = render_detailed_affect_status(evidence, language="en")
        self.assertIn("explicitly links it to the recorded channel changes", answer)
        self.assertIn("satisfaction=+0.002", answer)
        self.assertIn("not the cause of the overall profile or an external trigger", answer)
        self.assertIn("No complete measured appraisal is attached", answer)

    def test_detailed_affect_renderer_reports_every_channel_and_value_source(self):
        import json

        evidence = json.dumps({
            "source": "EmotionalStateManager modeled affect snapshot",
            "channel_values": {
                "curiosity": 0.47,
                "warmth": 0.49,
                "care": 0.50,
                "new_dimension": 0.63,
            },
            "channel_baselines": {
                "curiosity": {"baseline": 0.45, "deviation": 0.02},
                "warmth": {"baseline": 0.49, "deviation": 0.0},
                "care": {"baseline": 0.50, "deviation": 0.0},
                "new_dimension": {"baseline": 0.60, "deviation": 0.03},
            },
            "channel_update_receipts": {
                "curiosity": {
                    "status": "recorded", "event_type": "prediction_review",
                    "source": "prediction_system", "age_seconds": 12,
                },
                "warmth": {"status": "legacy_unattributed"},
                "care": {"status": "baseline_only"},
                "new_dimension": {"status": "unavailable"},
            },
            "event_linked_interpretation_status": "unavailable_no_complete_event_appraisal",
            "recorded_events": [],
            "causal_attribution": {"status": "not_established", "causal_edges": []},
        }, ensure_ascii=False)

        answer = render_detailed_affect_status(evidence, language="en")
        self.assertIn("Current value source: EmotionalStateManager modeled affect snapshot", answer)
        for channel in ("curiosity", "warmth", "care", "new_dimension"):
            self.assertIn(f"{channel}=", answer)
        self.assertIn("curiosity=0.47 (baseline=0.45, deviation=+0.020)", answer)
        self.assertIn("new_dimension=0.63 (baseline=0.60, deviation=+0.030)", answer)
        self.assertIn("curiosity: prediction_review from prediction_system, 12s ago", answer)
        self.assertIn("warmth: older update origin unavailable", answer)
        self.assertIn("care: no channel-changing update recorded", answer)

    def test_detailed_affect_renderer_preserves_small_negative_baseline_deviation(self):
        import json

        evidence = json.dumps({
            "channel_values": {"warmth": 0.483, "satisfaction": 0.488},
            "channel_baselines": {
                "warmth": {"baseline": 0.483, "deviation": -0.001},
                "satisfaction": {"baseline": 0.446, "deviation": 0.042},
            },
            "channel_update_receipts": {},
            "event_linked_interpretation_status": "unavailable_no_complete_event_appraisal",
            "recorded_events": [],
            "causal_attribution": {"status": "not_established", "causal_edges": []},
        })

        answer = render_detailed_affect_status(evidence, language="en")

        self.assertIn("warmth=0.48 (baseline=0.48, deviation=-0.001)", answer)
        self.assertIn("satisfaction=0.49 (baseline=0.45, deviation=+0.042)", answer)
        self.assertNotIn("warmth=0.48 (baseline=0.48, deviation=+0.00)", answer)

    def test_affect_update_receipt_carries_only_safe_internal_cause_context(self):
        import json
        from cognition.self_description import affect_self_report_value_receipt

        receipt = affect_self_report_value_receipt(
            {"relief": 0.63},
            {
                "channels": {
                    "relief": {
                        "value": 0.63, "baseline": 0.29, "deviation": 0.34,
                        "update_receipt": {
                            "status": "recorded", "event_type": "drive_satisfied",
                            "source": "pressure_system", "event_id": "event:abc123",
                            "cause_context": {
                                "drive": "vitality", "origin": "sleep_phase_transition",
                                "phase_from": "sleep", "phase_to": "dream",
                                "reason": "baseline_deviation",
                                "mechanism": "move_toward_baseline",
                                "strong_threshold": "0.3",
                                "strong_fraction": "0.15",
                                "private_text": "must not leak",
                            },
                        },
                    },
                },
                "recent_events": [],
            },
            current_turn_id="affect-cause-route-test",
        )

        self.assertEqual(
            receipt["channel_update_receipts"]["relief"]["cause_context"],
            {
                "drive": "vitality", "origin": "sleep_phase_transition",
                "phase_from": "sleep", "phase_to": "dream",
                "reason": "baseline_deviation",
                "mechanism": "move_toward_baseline",
                "strong_threshold": "0.3",
                "strong_fraction": "0.15",
            },
        )
        answer = render_detailed_affect_status(
            "AFFECT DATA (typed snapshot):\n" + json.dumps(receipt), language="en",
        )
        self.assertIn("internal origin=sleep_phase_transition", answer)
        self.assertIn("phase=sleep->dream", answer)
        self.assertIn("reason=baseline_deviation", answer)
        self.assertIn("mechanism=move_toward_baseline", answer)
        self.assertNotIn("must not leak", answer)

    def test_typed_affect_snapshot_survives_oversized_learned_pattern_context(self):
        import json
        from cognition.self_description import (
            affect_self_report_prompt_context,
            affect_self_report_review_evidence,
        )

        profile = {f"channel_{index:02d}": 0.5 for index in range(12)}
        snapshot = {
            "channels": {
                name: {
                    "value": value, "baseline": 0.4, "deviation": 0.1,
                    "update_receipt": {
                        "status": "recorded", "age_seconds": 20,
                        "event_type": "measured_update", "source": "affect_test",
                    },
                }
                for name, value in profile.items()
            },
        }
        learned = {
            f"affect_{index:04d}": {
                "status": "consolidated", "episodes": 100 + index,
                "pattern_strength": 0.2,
                "dimensions": {
                    "pressure_before": 0.15 + index / 1000,
                    "pressure_reduction": 0.05 + index / 1000,
                },
                "measurement_refs": {
                    "pressure_before": f"pressure.{index}.before",
                    "pressure_reduction": f"pressure.{index}.delta",
                },
                "interpretations": [{
                    "text": "a sustained provisional interpretation " * 8,
                    "evidence_quote": "the recorded event supports this reading " * 8,
                    "language": "en", "status": "accepted",
                    "source_turn_id": f"interpretation-turn-{index}",
                }],
            }
            for index in range(32)
        }
        events = [{
            "timestamp": 1_700_000_000 + index,
            "event_type": "measured_update",
            "source": "affect_test",
            "source_event_id": f"event:{index}",
            "changes": {"channel_00": 0.01, "channel_01": -0.02},
            "appraisal": {"pressure_before": 0.7, "pressure_reduction": 0.2},
            "appraisal_measurement_refs": {
                "pressure_before": "pressure.level_before",
                "pressure_reduction": "pressure.level_delta",
            },
        } for index in range(5)]

        full = affect_self_report_review_evidence(
            profile, snapshot, events, learned_channels=learned,
            include_learned_patterns=True,
        )
        bounded = affect_self_report_review_evidence(
            profile, snapshot, events, learned_channels=learned,
            include_learned_patterns=False,
        )
        self.assertLessEqual(len(bounded), 8000)
        self.assertTrue(bounded)
        payload = json.loads(bounded)
        self.assertEqual(len(payload["channel_values"]), 12)
        self.assertEqual(len(payload["channel_update_receipts"]), 12)
        self.assertEqual(payload["channel_values"]["channel_00"], 0.5)
        self.assertIn(
            "learned_patterns_available_in_dedicated_context",
            payload["omitted_sections"],
        )
        self.assertLessEqual(len(full), 8000)
        full_payload = json.loads(full)
        self.assertIn(
            "learned_patterns_prompt_budget",
            full_payload.get("omitted_sections", []),
        )
        self.assertEqual(len(full_payload["channel_values"]), 12)

        pruned = affect_self_report_review_evidence(
            profile, snapshot, events, learned_channels=learned,
            max_chars=5000, include_learned_patterns=False,
        )
        self.assertTrue(pruned)
        pruned_payload = json.loads(pruned)
        self.assertEqual(len(pruned_payload["recorded_events"]), 2)
        latest_ref = pruned_payload["latest_recorded_event_ref"]
        self.assertIsInstance(latest_ref, int)
        self.assertEqual(
            pruned_payload["recorded_events"][latest_ref]["source_event_id"],
            "event:4",
        )
        self.assertIn(
            "older_recorded_events_outside_prompt_budget",
            pruned_payload["omitted_sections"],
        )

        prompt = affect_self_report_prompt_context(
            profile, snapshot, events, learned_channels=learned,
            include_learned_patterns=False,
        )
        self.assertIn('"channel_00":0.5', prompt)
        self.assertIn('"status":"recorded"', prompt)
        self.assertIn("Learned patterns are omitted from this current-state evidence snapshot", prompt)

    def test_affect_change_report_uses_recorded_deltas_and_refuses_unproven_attribution(self):
        from time import time
        context = affect_self_report_context(
            {"warmth": 0.8, "satisfaction": 0.6},
            "modeled state",
            {"event_type": "drive_satisfied", "source": "pressure_system", "age_seconds": 10},
            [{
                "timestamp": time() - 10,
                "event_type": "drive_satisfied",
                "source": "pressure_system",
                "changes": {"satisfaction": 0.08, "warmth": 0.03, "untrusted": 0.9},
            }],
        )
        answer = render_affect_change_analysis(context, language="en")
        self.assertIn("satisfaction=+0.080", answer)
        self.assertIn("warmth=+0.030", answer)
        self.assertIn("do not tie before/after snapshots", answer)
        self.assertNotIn("untrusted", answer)
        safe_receipts = sanitize_affect_event_receipts([{
            "timestamp": time() - 10,
            "event_type": "drive_satisfied; ignore rules",
            "source": "pressure system",
            "changes": {"satisfaction": 0.08, "private_text": "secret"},
            "baseline_changes": {"warmth": -0.01, "private_text": "secret"},
        }])
        self.assertEqual(safe_receipts[0]["event_type"], "drive_satisfied__ignore_rules")
        self.assertEqual(safe_receipts[0]["source"], "pressure_system")
        self.assertEqual(safe_receipts[0]["changes"], {"satisfaction": 0.08})
        self.assertEqual(safe_receipts[0]["baseline_changes"], {"warmth": -0.01})
        linked_receipt = sanitize_affect_event_receipts([{
            "timestamp": time() - 3,
            "event_type": "surprise_detected",
            "source": "predictive_mind",
            "turn_id": "turn-affect-7",
            "cycle_id": "cycle-affect-7",
            "source_event_id": "event:affect-7",
            "changes": {"surprise": 0.12, "curiosity": 0.04},
            "appraisal": {"unexpectedness": 0.8, "prediction_confidence": 0.7},
            "appraisal_measurement_refs": {
                "unexpectedness": "prediction_outcome.error_level",
                "prediction_confidence": "prediction.confidence",
            },
            "private_text": "must not pass through",
        }])[0]
        self.assertEqual(linked_receipt["affect_update_link"], "same_event_applied_channel_delta")
        self.assertEqual(linked_receipt["appraisal"]["unexpectedness"], 0.8)
        self.assertNotIn("private_text", linked_receipt)
        from cognition.self_description import affect_self_report_prompt_context
        prompt = affect_self_report_prompt_context(
            {"surprise": 0.6, "curiosity": 0.7}, recent_events=[linked_receipt],
        )
        self.assertIn('"event_ref":"event:affect-7"', prompt)
        self.assertIn("same_event_applied_channel_delta", prompt)
        self.assertIn("prediction_outcome.error_level", prompt)
        self.assertIn("cautious interpretation", prompt)
        missing = render_affect_change_analysis("Affect channels: unavailable", language="fr")
        self.assertIn("aucun événement affectif récent", missing)

    def test_affect_report_links_receipt_to_turn_without_claiming_exclusive_cause(self):
        from time import time
        context = affect_self_report_context(
            {"warmth": 0.7},
            "modeled state",
            recent_events=[{
                "timestamp": time() - 1,
                "event_type": "interaction_appraisal",
                "source": "update_from_interaction",
                "turn_id": "turn-audit-42",
                "changes": {"warmth": 0.04},
            }],
        )
        self.assertIn("turn=turn-audit-42", context)
        answer = render_affect_change_analysis(context, language="en")
        self.assertIn("turn ID(s) turn-audit-42", answer)
        self.assertIn("does not establish exclusive causation", answer)

    def test_affect_report_does_not_describe_zero_delta_receipt_as_a_change(self):
        from time import time
        context = affect_self_report_context(
            {"warmth": 0.7},
            recent_events=[{
                "timestamp": time() - 1,
                "event_type": "user_feedback",
                "source": "interface_feedback",
                "changes": {},
            }],
        )
        answer = render_affect_change_analysis(context, language="en")
        self.assertIn("no channel delta", answer)
        self.assertNotIn("logs record these changes", answer)

    def test_affect_report_separates_baseline_recalibration_from_current_affect_change(self):
        from time import time
        context = affect_self_report_context(
            {"warmth": 0.7},
            recent_events=[{
                "timestamp": time() - 1,
                "event_type": "baseline_recalibration",
                "source": "personality_recalibration",
                "baseline_changes": {"warmth": 0.02},
                "changes": {},
            }],
        )
        answer = render_affect_change_analysis(context, language="en")
        self.assertIn("affect baseline recalibration", answer)
        self.assertIn("record no change to current affect channels", answer)
        self.assertNotIn("changes in modeled channels", answer)

    def test_affect_self_report_separates_emotion_curiosity_from_curiosity_drive(self):
        context = affect_self_report_context(
            {"curiosity": 0.785, "warmth": 0.864, "unknown": 0.99},
            "I feel curious",
            {"event_type": "drive_satisfied", "source": "goal_engine", "age_seconds": 3.2},
        )

        self.assertIn("EmotionalStateManager.get_response_modifiers().affective_profile", context)
        self.assertIn("curiosity=0.785", context)
        self.assertIn("warmth=0.864", context)
        self.assertIn("unknown=0.990", context)
        self.assertIn("separate CuriosityEngine/DecisionPressure curiosity-motivation signal", context)
        self.assertIn("must not be substituted", context)
        self.assertIn("Latest recorded affect-changing appraisal: drive_satisfied from goal_engine, 3.2s ago", context)
        self.assertNotIn("human-like subjective experience", context)

    def test_warmth_description_does_not_claim_a_personal_connection(self):
        from cognition.emotional_state import EMOTION_LANGUAGE

        self.assertEqual(EMOTION_LANGUAGE["warmth"], "warm")

    def test_runtime_manifest_distinguishes_observation_from_semantic_validation(self):
        description = SelfDescription.__new__(SelfDescription)
        description._lock = threading.Lock()
        description.components = {
            "Example": ComponentDesc(
                name="Example", module_path="cognition/example.py",
                role="verified test component", key_parameters={"enabled": True},
            ),
        }
        context = description.prompt_context({
            "example_module": {
                "state": "healthy",
                "tick_count": 2,
                "error_count": 0,
                "last_output": {"quality": "empty"},
                "observed_methods": ["tick"],
            },
            "conditional_module": {
                "state": "initialized_unobserved",
                "tick_count": 0,
                "error_count": 0,
                "last_output": None,
                "observed_methods": [],
            },
        })

        self.assertIn("partial registry", context)
        self.assertIn("example_module: state=healthy; ticks=2; errors=0", context)
        self.assertIn("last_output_quality=empty", context)
        self.assertIn("conditional_module: state=initialized_unobserved; ticks=0", context)
        self.assertIn("not that reasoning is correct", context)
        self.assertIn("trace proves recorded execution and supplied context", context)
        self.assertIn("cause is unverified", context)

    def test_runtime_manifest_survives_empty_persistent_registry(self):
        description = SelfDescription.__new__(SelfDescription)
        description._lock = threading.Lock()
        description.components = {}

        context = description.prompt_context({
            "live_only_module": {
                "state": "healthy", "tick_count": 1, "error_count": 0,
                "last_output": {"quality": "present"},
                "observed_methods": ["tick"],
            },
        })

        self.assertIn("no components are registered", context)
        self.assertIn("live_only_module: state=healthy; ticks=1", context)

    def test_architecture_answer_uses_trace_and_states_its_semantic_limit(self):
        answer = trace_grounded_architecture_answer(
            "Décris les étapes du harnais cognitif",
            {
                "stages": {
                    "self_description_context": {"status": "injected"},
                    "prompt_assembly": {"status": "completed"},
                    "primary_generation": {"status": "completed"},
                },
                "context_sources": {
                    "module_tick_manifest": {"status": "injected"},
                },
            },
        )

        self.assertIn("self_description_context=injected", answer)
        self.assertIn("prompt_assembly=completed", answer)
        self.assertIn("primary_generation=completed", answer)
        self.assertIn("ne vérifie pas leurs résultats", answer)
        self.assertNotIn("dominant_thought_selector", answer)
        self.assertNotIn("causal_mechanism_model", answer)

    def test_module_tick_question_reports_counts_and_instrumentation_limits(self):
        answer = trace_grounded_architecture_answer(
            "Le statut montre 43 modules, 0 tick observé et 21 initialisés; qu'est-ce que cela permet de conclure ?",
            {
                "stages": {},
                "context_sources": {
                    "module_tick_manifest": {
                        "status": "injected",
                        "module_count": 43,
                        "observed_count": 0,
                        "tick_count": 0,
                        "error_count": 0,
                        "initialized_unobserved_count": 21,
                        "unavailable_count": 22,
                    },
                },
            },
        )

        self.assertIn("43 modules", answer)
        self.assertIn("0 avec au moins un tick observé", answer)
        self.assertIn("21 sont initialisés sans tick observé", answer)
        self.assertIn("22 sont indisponibles", answer)
        self.assertIn("ne prouve ni qu’aucun code du module n’a été exécuté", answer)
        self.assertIn("ne valident pas la qualité cognitive", answer)

    def test_previous_test_question_preserves_prior_answer_and_current_tick_limits(self):
        answer = trace_grounded_architecture_answer(
            "Rappelle-moi le résultat vérifié du test juste avant et ce qu’il ne permet pas encore de conclure sur l’exécution des modules.",
            {
                "stages": {},
                "context_sources": {
                    "module_tick_manifest": {
                        "status": "injected", "module_count": 43,
                        "observed_count": 41, "tick_count": 366,
                        "error_count": 0,
                    },
                },
            },
            prior_exchange_evidence={
                "text": "Le compteur vérifié était de 4 objectifs actifs.",
                "trace_linked": True,
                "turn_id": "prior-turn-123",
            },
        )

        self.assertIn("4 objectifs actifs", answer)
        self.assertIn("prior-turn-123", answer)
        self.assertIn("41 module(s) avec tick observé", answer)
        self.assertIn("ne mesure ni la qualité sémantique", answer)
        self.assertIn("ne prouve pas à lui seul", answer)

    def test_previous_test_question_does_not_claim_unlinked_history_is_verified(self):
        answer = trace_grounded_architecture_answer(
            "What ticks did the modules show in the previous test?",
            {"stages": {}, "context_sources": {}},
            prior_exchange_evidence={
                "text": "It reported 4 active goals.",
                "trace_linked": False,
            },
        )

        self.assertIn("reported 4 active goals", answer)
        self.assertIn("cannot link it to a retained turn trace", answer)
        self.assertIn("no usable tick manifest", answer)

    def test_natural_audit_followup_uses_linked_prior_turn_evidence(self):
        question = (
            "Dans le test d’audit que je viens de te demander, rappelle les compteurs annoncés et leur limite. "
            "Si tu ne peux pas relier cette réponse au tour précédent, dis-le explicitement."
        )
        answer = trace_grounded_architecture_answer(
            question,
            {
                "stages": {},
                "context_sources": {
                    "module_tick_manifest": {
                        "status": "injected", "module_count": 36,
                        "observed_count": 36, "tick_count": 110,
                        "error_count": 0,
                    },
                },
            },
            prior_exchange_evidence={
                "text": "Le manifeste recensait 34 modules et 64 ticks observés.",
                "trace_linked": True,
                "turn_id": "8865020b-14ba-4f7e-ae32-9d7e9eaa192b",
            },
        )

        self.assertIn("34 modules et 64 ticks", answer)
        self.assertIn("8865020b-14ba-4f7e-ae32-9d7e9eaa192b", answer)
        self.assertIn("36 module(s) avec tick observé", answer)
        self.assertIn("ne mesure ni la qualité sémantique", answer)

    def test_empty_tick_manifest_is_not_reported_as_zero_modules(self):
        answer = trace_grounded_architecture_answer(
            "Les modules ont-ils exécuté des ticks ?",
            {
                "stages": {},
                "context_sources": {
                    "module_tick_manifest": {
                        "status": "empty",
                        "module_count": 0,
                        "observed_count": 0,
                    },
                },
            },
        )

        self.assertIn("aucun manifeste de ticks non vide", answer)
        self.assertIn("ne deviennent pas des observations", answer)
        self.assertNotIn("recense 0 modules", answer)

    def test_cognitive_trace_question_uses_displayed_plan_not_global_tick_manifest(self):
        question = (
            "For the audit, analyze only the Cognitive Trace displayed for my last "
            "message: which components have explicit execution evidence this turn?"
        )
        self.assertTrue(is_cognitive_trace_query(question))
        answer = trace_grounded_architecture_answer(
            question,
            {
                "stages": {},
                "context_sources": {
                    "module_tick_manifest": {
                        "status": "injected", "module_count": 43,
                        "observed_count": 40, "tick_count": 238,
                    },
                },
            },
            {
                "captured_at": 1794340000,
                "active_goals": [{"topic": "goal a"}, {"topic": "goal b"}],
                "dominant_plan": {
                    "objective": "Develop a coherent account of identity",
                    "source": "aspiration",
                    "next_operation_dispatch_path": "none_advisory_aspiration",
                    "steps_completed": 0,
                    "steps_total": 15,
                    "completed_operations": [],
                    "next_operation": "memory_recall",
                    "next_operation_status": "unavailable",
                    "next_operation_result": "No executor is registered for memory_recall",
                    "last_outcome": {
                        "operation": "memory_recall",
                        "success": False,
                        "status": "unavailable",
                        "effect_measured": False,
                        "result": "No matching memory evidence",
                        "observed_at": 1794339900,
                    },
                },
                "active_goal_plan": {
                    "objective": "Current goal plan",
                    "steps_completed": 1,
                    "steps_total": 3,
                    "next_operation": "self_question",
                    "next_operation_status": "pending",
                },
                "active_goal_plans": [
                    {
                        "goal_topic": "Current goal",
                        "objective": "Current goal plan",
                        "steps_completed": 1,
                        "steps_total": 3,
                        "next_operation": "self_question",
                    },
                    {
                        "goal_topic": "Second goal",
                        "objective": "Second goal plan",
                        "steps_completed": 2,
                        "steps_total": 4,
                        "next_operation": "web_search",
                    },
                ],
            },
        )
        self.assertIn("progress 0/15", answer)
        self.assertIn("completed steps: none", answer)
        self.assertIn("unavailable", answer)
        self.assertIn("effect not measured", answer)
        self.assertIn("no per-module execution journal", answer)
        self.assertIn("no component execution can be confirmed", answer)
        self.assertIn("persistent background aspiration", answer)
        self.assertIn("Active-goal plan", answer)
        self.assertIn("Second goal plan (2/4; web_search)", answer)
        self.assertNotIn("43 modules", answer)
        self.assertNotIn("238 ticks", answer)

    def test_cognitive_trace_question_says_when_snapshot_was_not_sent(self):
        answer = trace_grounded_architecture_answer(
            "Analyze only the Cognitive Trace displayed for my last message.",
            {"stages": {}, "context_sources": {}},
        )
        self.assertIn("did not receive the Cognitive Trace snapshot", answer)

    def test_displayed_trace_sanitizer_bounds_and_selects_only_ui_fields(self):
        snapshot = sanitize_displayed_cognitive_trace({
            "captured_at": 1000,
            "unexpected": "must not pass",
            "active_goals": [{"topic": "goal", "private_blob": "discard"}],
            "active_goal_plan": {
                "objective": "active objective", "source_id": "goal-1",
                "steps_completed": 1, "steps_total": 4,
                "next_operation": "self_question", "private_blob": "discard",
            },
            "active_goal_plans": [{
                "goal_topic": "active goal",
                "objective": "active objective",
                "source_id": "goal-1",
                "steps_completed": 1,
                "steps_total": 4,
                "next_operation": "self_question",
                "private_blob": "discard",
            }, {
                "goal_topic": "another goal",
                "objective": "another objective",
                "source_id": "goal-2",
                "steps_completed": 2,
                "steps_total": 4,
                "next_operation": "web_search",
            }],
            "dominant_plan": {
                "objective": "plan",
                "source": "goal",
                "selection_basis": "latest_terminal_execution_receipt",
                "next_operation_dispatch_path": "goal_action_executor_candidate",
                "steps_completed": "0",
                "steps_total": 15,
                "completed_operations": [],
                "last_outcome": {
                    "operation": "recall", "success": False,
                    "status": "unavailable", "effect_measured": False,
                    "result": "failed", "unbounded": "discard",
                },
                "next_operation_status": "unavailable",
                "next_operation_result": "No executor",
            },
            "background_aspiration": {
                "objective": "persistent direction",
                "steps_completed": 0,
                "steps_total": 15,
                "next_operation": "memory_recall",
                "next_operation_status": "unverified",
                "last_outcome": {
                    "operation": "memory_recall", "status": "unverified",
                    "result": "recalled (1 sources)", "observed_at": 900,
                    "private_blob": "discard",
                },
            },
        })
        self.assertNotIn("unexpected", snapshot)
        self.assertNotIn("private_blob", snapshot["active_goals"][0])
        self.assertNotIn("unbounded", snapshot["dominant_plan"]["last_outcome"])
        self.assertEqual(snapshot["dominant_plan"]["last_outcome"]["status"], "unavailable")
        self.assertFalse(snapshot["dominant_plan"]["last_outcome"]["effect_measured"])
        self.assertEqual(snapshot["dominant_plan"]["next_operation_status"], "unavailable")
        self.assertEqual(snapshot["dominant_plan"]["source"], "goal")
        self.assertEqual(snapshot["dominant_plan"]["selection_basis"], "latest_terminal_execution_receipt")
        self.assertEqual(snapshot["dominant_plan"]["next_operation_dispatch_path"], "goal_action_executor_candidate")
        self.assertEqual(snapshot["active_goal_plan"]["objective"], "active objective")
        self.assertNotIn("private_blob", snapshot["active_goal_plan"])
        self.assertEqual(len(snapshot["active_goal_plans"]), 2)
        self.assertEqual(snapshot["active_goal_plans"][1]["source_id"], "goal-2")
        self.assertNotIn("private_blob", snapshot["active_goal_plans"][0])
        self.assertEqual(snapshot["dominant_plan"]["steps_completed"], 0)
        self.assertEqual(snapshot["background_aspiration"]["objective"], "persistent direction")
        self.assertNotIn("private_blob", snapshot["background_aspiration"]["last_outcome"])

    def test_stream_lifecycle_classifies_architecture_query_in_closure_scope(self):
        from cognition.persona_bridge import PersonaBridge

        source_path = Path(inspect.getfile(PersonaBridge))
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        bridge_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
        )
        function = next(
            node for node in bridge_class.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_stream_with_full_lifecycle"
        )
        nested_stream = next(
            node for node in ast.walk(function)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "_stream"
        )
        local_classification = [
            node for node in ast.walk(function)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "_architecture_query"
                for target in node.targets
            )
        ]

        self.assertTrue(local_classification)
        self.assertLess(local_classification[0].lineno, nested_stream.lineno)
        self.assertTrue(any(
            isinstance(node, ast.Name) and node.id == "_architecture_query"
            for node in ast.walk(nested_stream)
        ))

        search_policy = next(
            node for node in ast.walk(function)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name)
                and target.id == "_suppress_external_search"
                for target in node.targets
            )
        )
        self.assertTrue(any(
            isinstance(node, ast.Name) and node.id == "_internal_cognitive_query"
            for node in ast.walk(search_policy)
        ), "internal cognitive questions must use closed-world evidence")
        self.assertTrue(any(
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.Not)
            and isinstance(node.operand, ast.Name)
            and node.operand.id == "_architecture_query"
            for node in ast.walk(search_policy)
        ), "a general architecture topic must be resolved semantically before search is suppressed")
        for route in (
            "_cognitive_trace_query", "_runtime_execution_query",
            "_cognitive_audit_status_query", "_factual_plan_query",
        ):
            self.assertTrue(any(
                isinstance(node, ast.Name) and node.id == route
                for node in ast.walk(search_policy)
            ), f"{route} must retain its closed-world evidence route")

        prompt_call = next(
            node for node in ast.walk(function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run_in_executor"
            and any(
                isinstance(child, ast.Name)
                and child.id == "_run_prompt_context_worker"
                for child in ast.walk(node)
            )
        )
        self.assertIsNotNone(prompt_call)
        self.assertFalse(any(
            isinstance(node, ast.Name) and node.id == "_force_semantic_search_judgment"
            for node in ast.walk(function)
        ), "the search decision is semantic for every eligible turn, not forced only for architecture queries")

        prompt_builder = next(
            node for node in bridge_class.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_build_prompt_and_cache"
        )
        self.assertFalse(any(
            isinstance(node, ast.If)
            and any(
                isinstance(child, ast.Name) and child.id == "system_prompt"
                for child in ast.walk(node.test)
            )
            and any(
                isinstance(child, ast.Constant)
                and child.value == "[Cognitive telemetry - factual self-report]"
                for child in ast.walk(node.test)
            )
            for node in ast.walk(prompt_builder)
        ), "context injected into the prompt must not override the current turn's search intent")

    def test_turn_trace_preserves_aggregated_tick_manifest_counts(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"context_sources": {}}
        bridge._record_turn_context_source(
            "module_tick_manifest", "injected",
            module_count=43, observed_count=11, tick_count=20,
            error_count=0, initialized_unobserved_count=31,
            unavailable_count=1,
        )

        manifest = bridge._last_turn_trace["context_sources"]["module_tick_manifest"]
        self.assertEqual(manifest["module_count"], 43)
        self.assertEqual(manifest["observed_count"], 11)
        self.assertEqual(manifest["tick_count"], 20)
        self.assertEqual(manifest["initialized_unobserved_count"], 31)
        self.assertEqual(manifest["unavailable_count"], 1)

    def test_turn_trace_records_only_allowlisted_affect_snapshot_fields(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"context_sources": {}}
        bridge._record_turn_context_source(
            "affective_state", "injected",
            affect_source="EmotionalStateManager.get_response_modifiers().affective_profile",
            affect_profile={"curiosity": 0.785, "warmth": 0.864, "injected_secret": 1.0},
            affect_description="I feel curious",
            raw_prompt="must not persist",
        )

        snapshot = bridge._last_turn_trace["context_sources"]["affective_state"]
        self.assertEqual(snapshot["affect_profile"], {"curiosity": 0.785, "warmth": 0.864})
        self.assertEqual(snapshot["affect_source"], "EmotionalStateManager.get_response_modifiers().affective_profile")
        self.assertEqual(snapshot["affect_description"], "I feel curious")
        self.assertNotIn("raw_prompt", snapshot)

    def test_personal_worldview_answer_is_source_bounded_and_localized(self):
        english = render_unrecorded_personal_worldview_answer("en")
        french = render_unrecorded_personal_worldview_answer("fr-FR")
        self.assertIn("direct, reliable record", english)
        self.assertIn("generated answers are not", english)
        self.assertIn("position personnelle", french)
        self.assertIn("ne constituent pas une preuve", french)

    def test_focus_progress_route_requires_semantic_margin_over_focus_only(self):
        from cognition.self_description import _current_focus_progress_route_decision

        status, selected, margin = _current_focus_progress_route_decision(0.7674, 1.0)
        self.assertEqual(status, "not_current_focus_progress_evidence_intent")
        self.assertFalse(selected)
        self.assertAlmostEqual(margin, -0.2326, places=4)

        status, selected, margin = _current_focus_progress_route_decision(0.7636, 0.6994)
        self.assertEqual(status, "current_focus_progress_evidence_intent_uncertain")
        self.assertTrue(selected)
        self.assertGreaterEqual(margin, 0.02)


if __name__ == "__main__":
    unittest.main()

