import ast
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.state import AppState
from core.internal_loop import InternalThoughtLoop
from cognition.persona_bridge import (
    PersonaBridge,
    _prompt_assembly_dependencies,
    _research_candidate_grounding_instruction,
    _research_result_grounding_instruction,
)
from cognition.turn_context_evidence import audit_safe_turn_summary


class _Task:
    def __init__(self, done=False):
        self._done = done

    def done(self):
        return self._done


class _CallbackTask:
    def __init__(self):
        self.callback = None

    def add_done_callback(self, callback):
        self.callback = callback


class BrainWorkflowStatusTests(unittest.TestCase):
    def test_empty_external_search_requires_honest_recency_abstention(self):
        instruction = _research_result_grounding_instruction(
            True, "no_results", sources_required=True,
        )
        self.assertIn("no usable source", instruction)
        self.assertIn("from pretrained knowledge", instruction)
        self.assertIn("or invent details", instruction)
        self.assertEqual(_research_result_grounding_instruction(True, "results_injected"), "")
        self.assertEqual(_research_result_grounding_instruction(False, "no_results"), "")

    def test_advisory_empty_search_does_not_veto_conversation(self):
        instruction = _research_result_grounding_instruction(True, "no_results")
        self.assertIn("do not substitute pretrained knowledge", instruction)
        self.assertIn("not a response veto", instruction)
        self.assertIn("conversational, contextual, or stable-knowledge response", instruction)

    def test_required_research_distinguishes_current_sources_from_prior_assistant_claims(self):
        instruction = _research_candidate_grounding_instruction(True)
        self.assertIn("earlier assistant answers", instruction)
        self.assertIn("exact candidate titles, identifiers and URLs", instruction)
        self.assertIn("Respect the user's current facts and instructions", instruction)
        self.assertEqual(_research_candidate_grounding_instruction(False), "")

    def test_external_research_context_is_a_prompt_dependency_only_when_injected(self):
        injected = _prompt_assembly_dependencies({
            "external_research_context": {
                "status": "injected",
                "output_fingerprint": "abc",
                "output_quality": "present",
            },
        })
        empty = _prompt_assembly_dependencies({
            "external_research_context": {
                "status": "empty",
                "output_fingerprint": "def",
                "output_quality": "present",
            },
        })
        self.assertIn("external_research_context", injected)
        self.assertNotIn("external_research_context", empty)

    def test_research_audit_receipts_expose_only_bounded_decision_and_causal_status(self):
        decision = audit_safe_turn_summary({
            "type": "research_decision_receipt", "mode": "always",
            "category": "required", "sources_required": True,
            "search_recommended": True, "semantic_judge_called": True,
            "semantic_turn_kind_status": "classified",
            "semantic_turn_kind": "topic",
            "source_requirement_corroborated": True,
            "reason": "semantic_judge", "private_user_text": "do not expose",
        })
        research = audit_safe_turn_summary({
            "type": "external_research_receipt", "mode": "always",
            "attempted": True, "status": "no_results", "source_count": 0,
            "provider_count": 3, "query": "private query",
            "source_context_injected": True,
            "source_context_characters": 2400,
            "source_context_sha256": "b" * 64,
        })
        research_context = audit_safe_turn_summary({
            "type": "external_research_context_receipt",
            "status": "results_injected", "attempted": True,
            "source_context_injected": True,
            "source_context_characters": 2400,
            "source_context_sha256": "b" * 64,
            "context_characters": 2600,
            "context_sha256": "c" * 64,
            "private_snippet": "do not serialize",
        })
        delivery = audit_safe_turn_summary({
            "type": "external_research_prompt_delivery_receipt",
            "source_context_retained": True,
            "source_contract_retained": True,
            "protected_tail_preserved": True,
            "source_context_characters": 2144,
            "source_context_sha256": "d" * 64,
            "private_source_text": "do not serialize",
        })
        selected = audit_safe_turn_summary({
            "type": "deterministic_response_selection",
            "source_stage": "research_unavailable_response",
            "response_sha256": "a" * 64,
            "response": "private response text",
        })
        semantic_route = audit_safe_turn_summary({
            "route": "skip", "status": "semantic_non_action_or_low_evidence",
            "positive_similarity": 0.59, "negative_similarity": 0.64,
            "margin": -0.05, "embedding_space": "nomic_v1.5",
            "abstract_reasoning": {
                "route": "analyze", "status": "semantic_abstract_candidate",
                "positive_similarity": 0.71, "negative_similarity": 0.66,
                "margin": 0.05,
            },
            "private_user_text": "do not expose",
        })
        self.assertEqual(decision["category"], "required")
        self.assertTrue(decision["sources_required"])
        self.assertTrue(decision["source_requirement_corroborated"])
        self.assertEqual(decision["semantic_turn_kind"], "topic")
        self.assertNotIn("private_user_text", decision)
        uncorroborated_decision = audit_safe_turn_summary({
            "type": "research_decision_receipt", "mode": "always",
            "category": "required", "sources_required": True,
            "semantic_turn_kind_status": "uncertain",
            "semantic_turn_kind": "uncertain",
            "source_requirement_corroborated": False,
            "reason": "required_without_semantic_act_corroboration",
        })
        self.assertFalse(uncorroborated_decision["sources_required"])
        self.assertFalse(uncorroborated_decision["source_requirement_corroborated"])
        decision_error = audit_safe_turn_summary({
            "type": "research_decision_receipt", "mode": "always",
            "category": "advisory", "sources_required": False,
            "semantic_judge_called": True,
            "semantic_turn_kind_status": "uncertain",
            "semantic_turn_kind": "uncertain",
            "source_requirement_corroborated": False,
            "reason": "decision_path_error", "error_type": "RuntimeError",
            "exception_message": "private user material must not leak",
        })
        not_attempted = audit_safe_turn_summary({
            "type": "external_research_receipt", "mode": "always",
            "attempted": False, "status": "not_evaluated",
        })
        self.assertEqual(decision_error["reason"], "decision_path_error")
        self.assertEqual(decision_error["error_type"], "RuntimeError")
        self.assertNotIn("exception_message", decision_error)
        self.assertEqual(not_attempted["status"], "not_evaluated")
        self.assertFalse(not_attempted["attempted"])
        self.assertEqual(research["status"], "no_results")
        self.assertTrue(research["source_context_injected"])
        self.assertEqual(research["source_context_characters"], 2400)
        self.assertEqual(research["source_context_sha256"], "b" * 64)
        self.assertNotIn("query", research)
        self.assertEqual(research_context["status"], "results_injected")
        self.assertEqual(research_context["source_context_sha256"], "b" * 64)
        self.assertEqual(research_context["context_sha256"], "c" * 64)
        self.assertNotIn("private_snippet", research_context)
        self.assertTrue(delivery["source_context_retained"])
        self.assertTrue(delivery["source_contract_retained"])
        self.assertTrue(delivery["protected_tail_preserved"])
        self.assertEqual(delivery["source_context_sha256"], "d" * 64)
        self.assertNotIn("private_source_text", delivery)
        self.assertEqual(selected["source_stage"], "research_unavailable_response")
        self.assertEqual(selected["response_sha256"], "a" * 64)
        self.assertNotIn("response", selected)
        self.assertEqual(semantic_route["route"], "skip")
        self.assertEqual(semantic_route["abstract_reasoning_route"], "analyze")
        self.assertEqual(semantic_route["abstract_margin"], 0.05)
        self.assertNotIn("private_user_text", semantic_route)

    def test_prompt_source_route_arbitration_receipt_is_bounded(self):
        receipt = audit_safe_turn_summary({
            "type": "prompt_source_route_arbitration_receipt",
            "selected_route": "required_research",
            "suppressed_route": "prompt_source_provenance",
            "research_status": "results_injected",
            "source_count": 4,
            "private_query": "do not serialize",
        })

        self.assertEqual(receipt["selected_route"], "required_research")
        self.assertEqual(receipt["suppressed_route"], "prompt_source_provenance")
        self.assertEqual(receipt["research_status"], "results_injected")
        self.assertEqual(receipt["source_count"], 4)
        self.assertNotIn("private_query", receipt)

    def test_search_activity_question_uses_receipt_instead_of_searching_web_again(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        captured = {}

        def classifier(prompt, system, **kwargs):
            captured["prompt"] = prompt
            captured["system"] = system
            return "NO"

        bridge._external_llm_fn = classifier
        should_search = bridge._llm_should_search(
            "quels sont les dates de tes recherches arXiv",
            activity_receipts=[{
                "completed_at": "2026-11-22T10:00:00+00:00",
                "query": "recherches récentes sur Angelman",
                "trace": {
                    "providers_attempted": ["rss", "stealth"],
                    "feeds_attempted": [{"name": "arXiv-Biology"}],
                },
                "sources": [],
            }],
        )

        self.assertFalse(should_search)
        self.assertIn("2026-11-22T10:00:00+00:00", captured["prompt"])
        self.assertIn("arXiv-Biology", captured["prompt"])
        self.assertIn("Do not search the web to discover", captured["system"])

    def test_continuity_and_present_intention_are_context_not_research(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        captured = {}

        def classifier(prompt, system, **kwargs):
            captured["system"] = system
            return "NO"

        bridge._external_llm_fn = classifier
        self.assertFalse(bridge._llm_should_search(
            "I am checking whether you can keep context across turns; please answer briefly."
        ))
        self.assertIn("continuity checks", captured["system"])
        self.assertIn("information already present in dialogue", captured["system"])

    def _state(self):
        state = AppState.__new__(AppState)
        loop = SimpleNamespace(
            _thread=threading.current_thread(),
            _running=True,
            _slow_cycle_count=12,
            _last_fast_cycle_at=100.0,
            _fast_cycle_error_count=1,
            _last_slow_cycle_at=90.0,
            _slow_cycle_error_count=2,
            _last_slow_cycle_error_type="ValueError",
            _tte=object(),
            _cde=None,
            _dts=object(),
            _phase1=object(),
            _phase2=None,
            _long_horizon_planner=None,
        )
        organism = SimpleNamespace(
            _loop=loop,
            workspace=object(),
            energy=object(),
            attention=object(),
            curiosity=object(),
            goal_ecology=object(),
            arbitration=object(),
            meta_cognition=object(),
            semantic_memory=None,
        )
        persona = SimpleNamespace(
            _organism=organism,
            _chat_stage="idle",
            is_ready=True,
            get_last_turn_trace=lambda: {"status": "completed"},
            get_goal_means_status=lambda: {},
        )
        state.ready = True
        state.initializing = False
        state.llm = object()
        state.persona = persona
        state.memory = object()
        state.vision = None
        state._vision_attached_to_cognition = False
        state.orchestrator = SimpleNamespace(
            _running=True,
            _task=_Task(done=False),
            _cycle_count=31,
            _last_activity="user_message",
            _last_cycle_at=110.0,
            _cycle_error_count=3,
            _last_cycle_error_type="RuntimeError",
        )
        return state

    def test_status_distinguishes_initialized_modules_from_loop_execution_health(self):
        status = self._state().brain_workflow_status()["components"]

        organism = status["cognitive_organism"]
        self.assertTrue(organism["initialized_modules"]["energy"])
        self.assertFalse(organism["initialized_modules"]["semantic_memory"])

        loop = status["internal_thought_loop"]
        self.assertTrue(loop["thread_alive"])
        self.assertEqual(loop["slow_cycles"], 12)
        self.assertEqual(loop["slow_cycle_errors"], 2)
        self.assertEqual(loop["last_slow_cycle_error_type"], "ValueError")
        self.assertTrue(loop["initialized_modules"]["tte"])
        self.assertFalse(loop["initialized_modules"]["cde"])
        self.assertFalse(loop["initialized_modules"]["long_horizon_planner"])

    def test_status_does_not_call_orchestrator_running_without_live_task(self):
        state = self._state()
        state.orchestrator._task = _Task(done=True)
        status = state.brain_workflow_status()["components"]["autonomous_orchestrator"]

        self.assertFalse(status["running"])
        self.assertTrue(status["requested_running"])
        self.assertFalse(status["task_alive"])
        self.assertEqual(status["cycles"], 31)
        self.assertEqual(status["cycle_errors"], 3)
        self.assertEqual(status["last_cycle_error_type"], "RuntimeError")

    def test_status_requires_both_requested_state_and_live_task(self):
        state = self._state()
        state.orchestrator._running = False
        status = state.brain_workflow_status()["components"]["autonomous_orchestrator"]

        self.assertFalse(status["running"])
        self.assertFalse(status["requested_running"])
        self.assertTrue(status["task_alive"])

    def test_internal_loop_records_slow_cycle_success_and_exception(self):
        loop = InternalThoughtLoop.__new__(InternalThoughtLoop)
        loop._lock = threading.Lock()
        loop._last_slow_cycle_at = 0.0
        loop._slow_cycle_error_count = 0
        loop._last_slow_cycle_error_type = ""
        loop._slow_cycle_impl = Mock(side_effect=ValueError("cycle failed"))

        with self.assertRaises(ValueError):
            loop._slow_cycle()
        self.assertEqual(loop._slow_cycle_error_count, 1)
        self.assertEqual(loop._last_slow_cycle_error_type, "ValueError")
        self.assertEqual(loop._last_slow_cycle_at, 0.0)

        loop._slow_cycle_impl = Mock(return_value=None)
        loop._slow_cycle()
        self.assertGreater(loop._last_slow_cycle_at, 0.0)
        self.assertEqual(loop._slow_cycle_error_count, 1)

    def test_internal_loop_syncs_dream_mode_from_sleep_phase(self):
        loop = InternalThoughtLoop.__new__(InternalThoughtLoop)
        economy = SimpleNamespace(set_dream_mode=Mock())
        loop._ensure_resource_economy = Mock(return_value=economy)

        loop._sync_dream_mode(SimpleNamespace(value="dream"))
        loop._sync_dream_mode(SimpleNamespace(value="sleep"))

        self.assertEqual(
            [call.args[0] for call in economy.set_dream_mode.call_args_list],
            [True, False],
        )

    def test_accepted_human_turn_is_queued_but_blank_input_is_not(self):
        state = AppState.__new__(AppState)
        state.orchestrator = SimpleNamespace(notify_user_message=Mock())

        self.assertFalse(state.notify_user_turn("   ", "fred"))
        state.orchestrator.notify_user_message.assert_not_called()

        self.assertTrue(state.notify_user_turn("  hello Brain  ", "fred"))
        state.orchestrator.notify_user_message.assert_called_once_with("hello Brain", "fred")

    def test_all_human_chat_entrypoints_feed_the_orchestrator(self):
        root = Path(__file__).resolve().parents[1]
        required = {
            "pages/main_page.py": "handle_send",
            "core/interface_api.py": "chat",
            "brain.py": "chat",
        }
        for relative_path, function_name in required.items():
            with self.subTest(path=relative_path):
                module = ast.parse((root / relative_path).read_text(encoding="utf-8"))
                functions = [
                    node for node in ast.walk(module)
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == function_name
                ]
                self.assertTrue(functions, f"{relative_path} is missing {function_name}()")
                self.assertTrue(
                    any(
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "notify_user_turn"
                        for function in functions
                        for call in ast.walk(function)
                    ),
                    f"{relative_path}:{function_name} does not feed the cognitive orchestrator",
                )
                self.assertTrue(
                    any(
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "schedule_deferred_cognitive_stages"
                        for function in functions
                        for call in ast.walk(function)
                    ),
                    f"{relative_path}:{function_name} skips deferred post-turn cognition",
                )

    def test_deferred_post_turn_stages_skip_redundant_goal_means_provider_call(self):
        persona = SimpleNamespace(
            get_last_turn_trace=Mock(return_value={
                "turn_id": "turn-123", "cognitive_scope_id": "scope-123",
            }),
            record_deferred_turn_stage=Mock(),
            run_deferred_analysis=Mock(return_value="completed"),
            run_deferred_goal_means_analysis=Mock(return_value={"status": "not_applicable"}),
        )
        state = AppState.__new__(AppState)
        state.persona = persona
        state._deferred_cognitive_tasks = set()
        task = _CallbackTask()
        captured = {}

        def fake_to_thread(callback):
            captured["callback"] = callback
            return object()

        with patch("core.state.asyncio.to_thread", new=Mock(side_effect=fake_to_thread)):
            with patch("core.state.asyncio.create_task", new=Mock(return_value=task)) as create_task:
                scheduled = state.schedule_deferred_cognitive_stages(
                    "practical user request", "completed answer", "fred", 7,
                )

        self.assertTrue(scheduled)
        create_task.assert_called_once()
        self.assertIn(task, state._deferred_cognitive_tasks)
        self.assertTrue(callable(task.callback))
        captured["callback"]()
        persona.run_deferred_analysis.assert_called_once_with(
            "practical user request", "completed answer", "fred", 7,
        )
        persona.run_deferred_goal_means_analysis.assert_not_called()
        persona.record_deferred_turn_stage.assert_any_call(
            "turn-123", "continuity_analysis_post_response", "scheduled", "",
        )
        persona.record_deferred_turn_stage.assert_any_call(
            "turn-123", "continuity_analysis_post_response", "completed", "",
        )
        self.assertFalse(any(
            call.args[1] == "goal_means_post_response"
            for call in persona.record_deferred_turn_stage.call_args_list
        ))

    def test_deferred_continuity_error_type_is_recorded_without_message(self):
        persona = SimpleNamespace(
            get_last_turn_trace=Mock(return_value={"turn_id": "turn-safe"}),
            record_deferred_turn_stage=Mock(),
            run_deferred_analysis=Mock(return_value={
                "status": "failed", "error_type": "ProviderTimeout",
            }),
        )
        state = AppState.__new__(AppState)
        state.persona = persona
        state._deferred_cognitive_tasks = set()
        task = _CallbackTask()
        captured = {}

        def fake_to_thread(callback):
            captured["callback"] = callback
            return object()

        with patch("core.state.asyncio.to_thread", new=Mock(side_effect=fake_to_thread)):
            with patch("core.state.asyncio.create_task", new=Mock(return_value=task)):
                self.assertTrue(state.schedule_deferred_cognitive_stages(
                    "question", "answer", "fred", 1,
                ))

        captured["callback"]()
        persona.record_deferred_turn_stage.assert_any_call(
            "turn-safe", "continuity_analysis_post_response", "failed", "",
            error_type="ProviderTimeout",
        )

    def test_advisory_semantic_review_runs_only_after_response_scheduler(self):
        persona = SimpleNamespace(
            get_last_turn_trace=Mock(return_value={"turn_id": "turn-review", "cognitive_scope_id": "fred"}),
            record_deferred_turn_stage=Mock(),
            run_deferred_semantic_validation=Mock(return_value={"status": "completed"}),
        )
        state = AppState.__new__(AppState)
        state.persona = persona
        state._deferred_cognitive_tasks = set()
        task = _CallbackTask()
        captured = {}

        def fake_to_thread(callback):
            captured["callback"] = callback
            return object()

        with patch("core.state.asyncio.to_thread", new=Mock(side_effect=fake_to_thread)):
            with patch("core.state.asyncio.create_task", new=Mock(return_value=task)):
                scheduled = state.schedule_deferred_cognitive_stages(
                    "How do your modeled affect signals fit together?", "The modeled signals coexist.",
                    "fred", 12, turn_id="turn-review", semantic_validation=True,
                    semantic_validation_context="scoped evidence",
                    semantic_validation_evidence_scope="affect_self_integration",
                )

        self.assertTrue(scheduled)
        persona.run_deferred_semantic_validation.assert_not_called()
        captured["callback"]()
        persona.run_deferred_semantic_validation.assert_called_once_with(
            "How do your modeled affect signals fit together?", "The modeled signals coexist.",
            "fred", turn_id="turn-review", reflection_epoch=12,
            evidence_context="scoped evidence",
            evidence_scope="affect_self_integration",
        )

    def test_deferred_stage_updates_its_original_turn_after_a_new_turn_starts(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._turn_sequence = 0
        bridge._last_turn_trace = {}
        bridge._turn_trace_history = []
        bridge._turn_stage_health = {}

        original_turn_id = bridge._start_turn_trace("fred")
        bridge._record_turn_context_source(
            "body_runtime", "injected", observation_count=3, fresh_count=2,
            stale_count=1, oldest_age_seconds=16.25,
            turn_id=original_turn_id,
            raw_observation={"secret": "must not be retained"},
        )
        bridge._record_turn_stage(
            "provider", "failed", "provider exception echoed confidential prompt text",
        )
        bridge._finish_turn_trace("completed")
        current_turn_id = bridge._start_turn_trace("fred")

        bridge.record_deferred_turn_stage(
            original_turn_id, "continuity_analysis_post_response", "completed",
        )
        trace = bridge.get_last_turn_trace()

        self.assertEqual(trace["turn_id"], current_turn_id)
        prior = next(item for item in trace["recent_turns"] if item["turn_id"] == original_turn_id)
        self.assertEqual(
            prior["stages"]["continuity_analysis_post_response"]["status"], "completed",
        )
        self.assertNotIn("detail", prior["stages"]["continuity_analysis_post_response"])
        self.assertEqual(prior["context_sources"]["body_runtime"]["observation_count"], 3)
        self.assertNotIn("raw_observation", prior["context_sources"]["body_runtime"])
        self.assertNotIn("detail", prior["stages"]["provider"])

    def test_context_source_is_attributed_to_its_turn_when_turns_overlap(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._turn_sequence = 0
        bridge._last_turn_trace = {}
        bridge._turn_trace_history = []
        bridge._turn_stage_health = {}

        first_turn_id = bridge._start_turn_trace("fred")
        second_turn_id = bridge._start_turn_trace("fred")
        bridge._record_turn_context_source(
            "memory", "injected", turn_id=first_turn_id, record_count=2,
        )
        bridge._record_turn_context_source(
            "brain_pc_camera", "fresh", turn_id=second_turn_id, active=True,
        )
        bridge._finish_turn_trace("completed", first_turn_id)

        trace = bridge.get_last_turn_trace()
        prior = next(
            item for item in trace["recent_turns"]
            if item["turn_id"] == first_turn_id
        )
        self.assertEqual(trace["turn_id"], second_turn_id)
        self.assertEqual(prior["context_sources"]["memory"]["record_count"], 2)
        self.assertNotIn("brain_pc_camera", prior["context_sources"])
        self.assertEqual(prior["status"], "completed")
        self.assertEqual(trace["status"], "running")
        self.assertTrue(trace["context_sources"]["brain_pc_camera"]["active"])

    def test_global_workspace_turn_source_keeps_only_causal_metadata(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.Lock()
        bridge._turn_sequence = 0
        bridge._last_turn_trace = {}
        bridge._turn_trace_history = []
        bridge._turn_stage_health = {}
        turn_id = bridge._start_turn_trace("fred")

        bridge._record_turn_context_source(
            "global_workspace_state", "injected", turn_id=turn_id,
            source_cycle=12016, age_cycles=0,
            source_evidence_ref="cycle-winner-ref", focus_type="goal",
            focus_score=0.63, focus_ref="opaque-focus-ref",
            context_included=True, focus_text="private topic must be dropped",
        )

        evidence = bridge.get_last_turn_trace()["context_sources"]["global_workspace_state"]
        self.assertEqual(evidence["source_cycle"], 12016)
        self.assertEqual(evidence["source_evidence_ref"], "cycle-winner-ref")
        self.assertEqual(evidence["focus_type"], "goal")
        self.assertEqual(evidence["focus_score"], 0.63)
        self.assertTrue(evidence["context_included"])
        self.assertNotIn("focus_text", evidence)


if __name__ == "__main__":
    unittest.main()
