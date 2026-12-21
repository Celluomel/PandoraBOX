import sys
import threading
import types
import unittest
import ast
from unittest.mock import Mock, patch
from pathlib import Path


class StreamingPredictiveContextTests(unittest.TestCase):
    def test_streaming_prompt_builder_receives_semantic_turn_kind_explicitly(self):
        source = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        lifecycle = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_stream_with_full_lifecycle"
        )
        builder = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "_build_prompt_and_cache"
        )
        executor_call = next(
            node for node in ast.walk(lifecycle)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run_in_executor"
            and any(
                isinstance(arg, ast.Call)
                and isinstance(arg.func, ast.Name)
                and arg.func.id == "partial"
                for arg in node.args
            )
        )
        prompt_call = next(
            arg for arg in executor_call.args
            if isinstance(arg, ast.Call)
            and isinstance(arg.func, ast.Name)
            and arg.func.id == "partial"
        )
        self.assertIsInstance(executor_call.args[0], ast.Call)
        self.assertIsInstance(executor_call.args[0].func, ast.Name)
        self.assertEqual(executor_call.args[0].func.id, "_get_foreground_chat_executor")
        self.assertIsInstance(prompt_call.args[0], ast.Attribute)
        self.assertEqual(prompt_call.args[0].attr, "run")
        self.assertIsInstance(prompt_call.args[1], ast.Name)
        self.assertEqual(prompt_call.args[1].id, "_run_prompt_context_worker")
        semantic_keyword = next(
            keyword for keyword in prompt_call.keywords
            if keyword.arg == "semantic_turn_kind"
        )
        self.assertIsInstance(semantic_keyword.value, ast.Call)
        self.assertIsInstance(semantic_keyword.value.func, ast.Attribute)
        self.assertEqual(semantic_keyword.value.func.attr, "get")
        self.assertEqual(semantic_keyword.value.args[0].value, "semantic_turn_kind")
        self.assertIn("_memory_profile_intent", {
            node.id for node in ast.walk(semantic_keyword.value)
            if isinstance(node, ast.Name)
        })
        history_keyword = next(
            keyword for keyword in prompt_call.keywords
            if keyword.arg == "conversation_history"
        )
        self.assertIsInstance(history_keyword.value, ast.Name)
        self.assertEqual(history_keyword.value.id, "conversation_history")

        self.assertIn("semantic_turn_kind", {
            arg.arg for arg in builder.args.args + builder.args.kwonlyargs
        })
        self.assertIn("conversation_history", {
            arg.arg for arg in builder.args.args + builder.args.kwonlyargs
        })
        predictor_call = next(
            node for node in ast.walk(builder)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_prepare_predictive_context"
        )
        predictor_keyword = next(
            keyword for keyword in predictor_call.keywords
            if keyword.arg == "semantic_turn_kind"
        )
        self.assertIsInstance(predictor_keyword.value, ast.Name)
        self.assertEqual(predictor_keyword.value.id, "semantic_turn_kind")

    def test_buffered_validation_preserves_provider_finish_but_hides_architecture_reasoning(self):
        from cognition.persona_bridge import PersonaBridge

        tokens = [
            {"type": "reasoning", "text": "internal chain"},
            "visible answer",
            {"type": "finish", "reason": "stop"},
        ]

        events = PersonaBridge._provider_events_for_turn(
            tokens, include_reasoning=False,
        )

        self.assertEqual(events, [{"type": "finish", "reason": "stop"}])

    def test_memory_retrieval_trace_can_link_query_to_turn_input(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"turn_id": "turn-memory", "stages": {
            "turn_input": {
                "status": "received", "output_fingerprint": "user-query-ref",
            },
        }}

        bridge._record_turn_stage(
            "memory_retrieval", "completed", output={"backend": "faiss"},
            consumes=("turn_input",), turn_id="turn-memory",
        )

        stage = bridge._last_turn_trace["stages"]["memory_retrieval"]
        self.assertEqual(
            stage["consumes"],
            [{"stage": "turn_input", "fingerprint": "user-query-ref"}],
        )

    def test_first_streaming_turn_initializes_models_before_slow_cycle_threshold(self):
        from cognition.cognitive_organism import CognitiveOrganism
        from core.internal_loop import InternalThoughtLoop

        pcm = Mock()
        pcm.classify.return_value = "reasoning"
        pcm.read_state.return_value = [0.1, 0.2]
        wsdm = Mock()
        organism = types.SimpleNamespace(
            ai_system=types.SimpleNamespace(_interaction_count=0),
        )
        loop = InternalThoughtLoop.__new__(InternalThoughtLoop)
        loop._organism = organism
        loop._predictive_models_lock = threading.Lock()
        loop._consequence_model = None
        loop._world_self_dynamics = None
        organism._loop = loop

        prospective = types.ModuleType("cognition.prospective_deliberation")
        prospective.deliberate = Mock(return_value=types.SimpleNamespace(advisory=""))
        original = sys.modules.get("cognition.prospective_deliberation")
        sys.modules["cognition.prospective_deliberation"] = prospective
        try:
            with patch(
                "cognition.predictive_consequence_model.PredictiveConsequenceModel",
                return_value=pcm,
            ) as make_pcm, patch(
                "cognition.world_self_dynamics_model.WorldSelfDynamicsModel",
                return_value=wsdm,
            ) as make_wsdm:
                result = CognitiveOrganism.prepare_response_context(
                    organism, "first peer turn", user_id="lumina_peer_master",
                    turn_id="turn-first",
                )
        finally:
            if original is None:
                sys.modules.pop("cognition.prospective_deliberation", None)
            else:
                sys.modules["cognition.prospective_deliberation"] = original

        make_pcm.assert_called_once_with(organism)
        make_wsdm.assert_called_once_with(organism, organism.ai_system)
        self.assertEqual(result["pcm_status"], "prepared")
        self.assertEqual(result["wsdm_status"], "prepared")
        self.assertEqual(result["prospective_status"], "completed")

    def test_cognitive_organism_prepares_pcm_wsdm_and_prospective_stages(self):
        from cognition.cognitive_organism import CognitiveOrganism

        pcm = Mock()
        pcm.classify.return_value = "reasoning"
        pcm.read_state.return_value = [0.7, 0.8, 0.6]
        pcm.predict_and_advise.return_value = "Consider the uncertainty."
        wsdm = Mock()
        wsdm.narrative_summary.return_value = "Prior reasoning outcomes are mixed."
        organism = CognitiveOrganism.__new__(CognitiveOrganism)
        organism._loop = types.SimpleNamespace(
            _consequence_model=pcm,
            _world_self_dynamics=wsdm,
        )
        organism.ai_system = types.SimpleNamespace(_interaction_count=12)
        prospective = types.ModuleType("cognition.prospective_deliberation")
        prospective.deliberate = Mock(return_value=types.SimpleNamespace(
            advisory="Compare alternatives before answering.",
        ))

        original = sys.modules.get("cognition.prospective_deliberation")
        sys.modules["cognition.prospective_deliberation"] = prospective
        try:
            result = organism.prepare_response_context(
                "Which option is more reliable?", user_id="lumina_peer_flux",
                turn_id="turn-123",
                semantic_turn_kind={
                    "status": "classified", "kind": "decision",
                    "source": "cross_lingual_semantic_centroid",
                },
            )
        finally:
            if original is None:
                sys.modules.pop("cognition.prospective_deliberation", None)
            else:
                sys.modules["cognition.prospective_deliberation"] = original

        pcm.record_action.assert_called_once_with(
            "reasoning", [0.7, 0.8, 0.6], interaction_n=12,
            turn_id="turn-123",
        )
        pcm.predict_and_advise.assert_called_once_with(
            "Which option is more reliable?", [0.7, 0.8, 0.6],
            turn_id="turn-123",
            semantic_turn_kind={
                "status": "classified", "kind": "decision",
                "source": "cross_lingual_semantic_centroid",
            },
        )
        wsdm.record_context.assert_called_once_with(
            action_type="reasoning",
            user_id="lumina_peer_flux",
            interaction_n=12,
            turn_id="turn-123",
        )
        prospective.deliberate.assert_called_once_with(
            pcm, wsdm, "reasoning", [0.7, 0.8, 0.6],
            user_id="lumina_peer_flux",
        )
        self.assertEqual(result["pcm_status"], "prepared")
        self.assertEqual(result["wsdm_status"], "prepared")
        self.assertEqual(result["prospective_status"], "completed")
        self.assertEqual(
            result["prospective_advisory"],
            "Compare alternatives before answering.",
        )
        self.assertIn("Consider the uncertainty.", result["pcm_advisory"])
        self.assertIn("Compare alternatives", result["pcm_advisory"])
        self.assertEqual(result["wsdm_narrative"], "Prior reasoning outcomes are mixed.")

    def test_uncertain_semantic_turn_does_not_create_predictive_transition(self):
        from cognition.cognitive_organism import CognitiveOrganism

        pcm = Mock()
        pcm.classify.return_value = None
        wsdm = Mock()
        organism = CognitiveOrganism.__new__(CognitiveOrganism)
        organism._loop = types.SimpleNamespace(
            _consequence_model=pcm,
            _world_self_dynamics=wsdm,
        )
        organism.ai_system = types.SimpleNamespace(_interaction_count=1)

        result = organism.prepare_response_context(
            "données actuelles du Body", turn_id="body-turn",
            semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
        )

        self.assertEqual(result["pcm_status"], "skipped_unclassified_turn")
        self.assertEqual(result["wsdm_status"], "skipped_unclassified_turn")
        self.assertEqual(result["prospective_status"], "skipped_unclassified_turn")
        pcm.record_action.assert_not_called()
        pcm.predict_and_advise.assert_not_called()
        wsdm.record_context.assert_not_called()

    def test_current_observation_skips_predictive_models_by_scope(self):
        from cognition.cognitive_organism import CognitiveOrganism

        pcm = Mock()
        wsdm = Mock()
        organism = CognitiveOrganism.__new__(CognitiveOrganism)
        organism._loop = types.SimpleNamespace(
            _consequence_model=pcm,
            _world_self_dynamics=wsdm,
        )
        organism.ai_system = types.SimpleNamespace(_interaction_count=4)

        result = organism.prepare_response_context(
            "Quelles sont les données actuelles de l’IMU ?", turn_id="imu-turn",
            semantic_turn_kind={
                "status": "classified", "kind": "current_observation",
                "source": "body_observation_intent_route",
            },
        )

        self.assertEqual(result["pcm_status"], "skipped_current_observation_scope")
        self.assertEqual(result["wsdm_status"], "skipped_current_observation_scope")
        self.assertEqual(result["prospective_status"], "skipped_current_observation_scope")
        pcm.classify.assert_not_called()
        pcm.record_action.assert_not_called()
        wsdm.record_context.assert_not_called()

    def test_persona_bridge_traces_pre_llm_predictive_modules(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"turn_id": "turn-123", "stages": {
            "turn_input": {
                "status": "received", "output_fingerprint": "turn-input-ref",
            },
            "cognitive_prompt_context": {
                "status": "completed", "output_fingerprint": "prompt-context-ref",
            },
        }}
        bridge._organism = types.SimpleNamespace(prepare_response_context=Mock(return_value={
            "pcm_status": "prepared",
            "pcm_advisory": "Use cautious inference.",
            "wsdm_status": "prepared",
            "wsdm_narrative": "Recent outcomes vary.",
            "prospective_status": "not_applicable",
            "prospective_advisory": "",
        }))

        context = bridge._prepare_predictive_context(
            "peer turn", "lumina_peer_flux", turn_id="turn-123",
            semantic_turn_kind={
                "status": "classified", "kind": "topic",
                "source": "cross_lingual_semantic_centroid",
                "embedding_space": "nomic_v1.5",
            },
        )

        self.assertIn("Use cautious inference.", context)
        self.assertIn("Recent outcomes vary.", context)
        bridge._organism.prepare_response_context.assert_called_once_with(
            "peer turn", user_id="lumina_peer_flux", turn_id="turn-123",
            semantic_turn_kind={
                "status": "classified", "kind": "topic",
                "source": "cross_lingual_semantic_centroid",
                "embedding_space": "nomic_v1.5",
            },
        )
        self.assertEqual(
            bridge._last_turn_trace["stages"]["predictive_consequence_model"]["status"],
            "prepared",
        )
        self.assertEqual(
            bridge._last_turn_trace["stages"]["world_self_dynamics_model"]["status"],
            "prepared",
        )
        self.assertEqual(
            bridge._last_turn_trace["stages"]["prospective_deliberation"]["status"],
            "not_applicable",
        )
        for name in (
            "predictive_consequence_model",
            "world_self_dynamics_model",
            "prospective_deliberation",
        ):
            self.assertIsNotNone(
                bridge._last_turn_trace["stages"][name]["output_fingerprint"]
            )
        self.assertEqual(
            bridge._last_turn_trace["stages"]["prospective_deliberation"]["consumes"],
            [
                {
                    "stage": "predictive_consequence_model",
                    "fingerprint": bridge._last_turn_trace["stages"]["predictive_consequence_model"]["output_fingerprint"],
                },
                {
                    "stage": "world_self_dynamics_model",
                    "fingerprint": bridge._last_turn_trace["stages"]["world_self_dynamics_model"]["output_fingerprint"],
                },
            ],
        )
        for name in ("predictive_consequence_model", "world_self_dynamics_model"):
            self.assertEqual(
                bridge._last_turn_trace["stages"][name]["consumes"],
                [{"stage": "turn_input", "fingerprint": "turn-input-ref"}],
            )

    def test_persona_bridge_links_persisted_wsdm_outcome_to_same_turn(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"turn_id": "turn-wsdm", "stages": {
            "world_self_dynamics_model": {
                "status": "prepared", "output_fingerprint": "wsdm-input-ref",
            },
        }}

        failed = bridge._record_world_self_dynamics_outcome({
            "status": "persisted", "persisted": True, "turn_id": "turn-wsdm",
        }, "turn-wsdm")

        self.assertFalse(failed)
        stage = bridge._last_turn_trace["stages"]["world_self_dynamics_outcome"]
        self.assertEqual(stage["status"], "completed")
        self.assertEqual(stage["consumes"][0]["stage"], "world_self_dynamics_model")
        self.assertEqual(stage["consumes"][0]["fingerprint"], "wsdm-input-ref")

    def test_missing_wsdm_transition_is_expected_after_explicit_scope_skip(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"turn_id": "observation-turn", "stages": {
            "world_self_dynamics_model": {
                "status": "skipped_current_observation_scope",
                "output_fingerprint": "wsdm-skip-ref",
            },
        }}

        failed = bridge._record_world_self_dynamics_outcome({
            "status": "no_matching_pending_turn", "persisted": False,
            "turn_id": "observation-turn",
        }, "observation-turn")

        self.assertFalse(failed)
        stage = bridge._last_turn_trace["stages"]["world_self_dynamics_outcome"]
        self.assertEqual(stage["status"], "skipped_no_prediction_for_turn")
        self.assertEqual(stage["consumes"][0]["fingerprint"], "wsdm-skip-ref")

    def test_missing_wsdm_transition_fails_if_prediction_was_prepared(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"turn_id": "decision-turn", "stages": {
            "world_self_dynamics_model": {
                "status": "prepared", "output_fingerprint": "wsdm-prediction-ref",
            },
        }}

        failed = bridge._record_world_self_dynamics_outcome({
            "status": "no_matching_pending_turn", "persisted": False,
            "turn_id": "decision-turn",
        }, "decision-turn")

        self.assertTrue(failed)
        stage = bridge._last_turn_trace["stages"]["world_self_dynamics_outcome"]
        self.assertEqual(stage["status"], "failed")
        self.assertEqual(stage["consumes"][0]["fingerprint"], "wsdm-prediction-ref")

    def test_missing_predictive_modules_are_traced_as_skipped(self):
        from cognition.persona_bridge import PersonaBridge

        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._last_turn_trace = {"stages": {}}
        bridge._organism = None

        self.assertEqual(bridge._prepare_predictive_context("turn", "fred"), "")
        for stage in (
            "predictive_consequence_model",
            "world_self_dynamics_model",
            "prospective_deliberation",
        ):
            self.assertEqual(bridge._last_turn_trace["stages"][stage]["status"], "skipped_unavailable")


if __name__ == "__main__":
    unittest.main()
