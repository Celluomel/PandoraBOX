import json
import queue
import threading
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from cognition.ai_system import (
    BackgroundWorker, DreamType, EnhancedAISystem, ExternalLLMAdapter,
    LifeEventDreamSystem,
)
from core.sleep_cycle import SleepCycleManager


def _system_for_background_queue(*, sleep_cycle=None):
    system = EnhancedAISystem.__new__(EnhancedAISystem)
    system._interaction_count = 40
    system.config = SimpleNamespace(
        dream_system_frequency=40,
        surmoi_evaluation_frequency=20,
    )
    system.background_worker = SimpleNamespace(
        submit=Mock(),
        _execute=Mock(return_value={"status": "completed", "result_count": 0}),
        _run_task=Mock(return_value=True),
    )
    system._organism = SimpleNamespace(sleep_cycle=sleep_cycle)
    system.emotional_state = SimpleNamespace(needs_regulation=lambda: False)
    return system


def test_periodic_dream_and_learning_use_organism_sleep_scheduler():
    sleep_cycle = SimpleNamespace(schedule=Mock(return_value=True))
    system = _system_for_background_queue(sleep_cycle=sleep_cycle)

    system._queue_background_tasks()

    scheduled_names = [call.args[0] for call in sleep_cycle.schedule.call_args_list]
    assert scheduled_names == ["dream_cycle", "learning_cycle"]
    submitted_names = [call.args[0] for call in system.background_worker.submit.call_args_list]
    assert "dream_cycle" not in submitted_names
    assert "learning_cycle" not in submitted_names
    assert "save_state" in submitted_names

    callbacks = {call.args[0]: call.args[1] for call in sleep_cycle.schedule.call_args_list}
    callbacks["dream_cycle"]()
    callbacks["learning_cycle"]()
    system.background_worker._run_task.assert_any_call("dream_cycle")
    system.background_worker._run_task.assert_any_call("learning_cycle")
    system.background_worker._execute.assert_not_called()


def test_periodic_heavy_cycles_are_not_submitted_without_sleep_scheduler():
    system = _system_for_background_queue(sleep_cycle=None)

    system._queue_background_tasks()

    submitted_names = [call.args[0] for call in system.background_worker.submit.call_args_list]
    assert "dream_cycle" not in submitted_names
    assert "learning_cycle" not in submitted_names
    assert "save_state" in submitted_names


def test_long_gap_dream_uses_sleep_scheduler_instead_of_worker_queue():
    sleep_cycle = SimpleNamespace(schedule=Mock(return_value=True))
    system = _system_for_background_queue(sleep_cycle=sleep_cycle)
    system._last_conversation_time = 100.0
    system._current_session_start = None
    system.emotional_state.update_from_time_gap = Mock(return_value="gap note")

    with patch("cognition.ai_system.time.time", return_value=100.0 + 9 * 3600):
        result = system._handle_time_gap("fred")

    assert result == "gap note"
    assert sleep_cycle.schedule.call_count == 1
    assert sleep_cycle.schedule.call_args.args[0] == "dream_cycle"
    callback = sleep_cycle.schedule.call_args.args[1]
    callback()
    system.background_worker._run_task.assert_called_once_with("dream_cycle")
    system.background_worker.submit.assert_not_called()


def test_background_worker_defers_dream_if_user_activity_ended_the_phase():
    sleep_cycle = SimpleNamespace(
        can_run_task=Mock(return_value=False),
        record_dream_task_status=Mock(),
    )
    ai_system = SimpleNamespace(
        _organism=SimpleNamespace(sleep_cycle=sleep_cycle),
        dream_system=SimpleNamespace(run_dream_cycle=Mock()),
    )
    worker = BackgroundWorker.__new__(BackgroundWorker)
    worker.ai_system = ai_system
    worker._run_evolution = Mock()

    result = worker._execute("dream_cycle")

    assert result == {
        "status": "deferred",
        "reason_code": "phase_changed_before_execution",
    }
    sleep_cycle.record_dream_task_status.assert_called_once_with("deferred")
    ai_system.dream_system.run_dream_cycle.assert_not_called()
    worker._run_evolution.assert_not_called()


def test_background_worker_records_completed_dream_output_count():
    sleep_cycle = SimpleNamespace(
        can_run_task=Mock(return_value=True),
        record_dream_task_status=Mock(),
    )
    ai_system = SimpleNamespace(
        _organism=SimpleNamespace(sleep_cycle=sleep_cycle),
        dream_system=SimpleNamespace(
            run_dream_cycle=Mock(return_value=["insight one", "insight two"])
        ),
    )
    worker = BackgroundWorker.__new__(BackgroundWorker)
    worker.ai_system = ai_system
    worker._run_evolution = Mock()

    result = worker._execute("dream_cycle")

    assert result == {
        "status": "completed",
        "result_count": 2,
        "failed_stages": [],
    }
    assert sleep_cycle.record_dream_task_status.call_args_list[0].args == ("running",)
    assert sleep_cycle.record_dream_task_status.call_args_list[1].args == ("completed", 2)
    worker._run_evolution.assert_called_once_with()


def test_background_worker_preserves_cycle_context_for_provider_calls():
    from managers.llm_manager import (
        LLMManager, current_llm_call_cycle_id, current_llm_call_execution_id,
        current_llm_call_operation, current_llm_call_origin, current_llm_call_role,
    )

    observed = []

    class Provider:
        model = "test-model"

        def generate_background_result(self, *_args, **_kwargs):
            observed.append((
                current_llm_call_role.get(),
                current_llm_call_origin.get(),
                current_llm_call_execution_id.get(),
                current_llm_call_cycle_id.get(),
                current_llm_call_operation.get(),
            ))
            return {"text": "background result", "status": "ok"}

    worker = BackgroundWorker.__new__(BackgroundWorker)
    worker.ai_system = SimpleNamespace()
    worker._queue = queue.Queue()
    worker._state_lock = threading.Lock()
    worker._task_sequence = 0
    worker._stopping = False
    manager = LLMManager(Provider())
    worker._execute = lambda task_name: manager.generate_bare_result(task_name)
    worker._thread = threading.Thread(target=worker._run, daemon=True)
    worker._thread.start()

    tokens = (
        (current_llm_call_role, current_llm_call_role.set("background")),
        (current_llm_call_origin, current_llm_call_origin.set("core.internal_loop")),
        (current_llm_call_execution_id,
         current_llm_call_execution_id.set("internal-cycle:test:41")),
        (current_llm_call_cycle_id, current_llm_call_cycle_id.set("41")),
        (current_llm_call_operation,
         current_llm_call_operation.set("internal_slow_cycle")),
    )
    try:
        assert worker.submit("dream_cycle") is True
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)

    assert worker.submit("standalone_learning") is True
    assert worker.shutdown(timeout=2.0) is True

    assert observed[0] == (
        "background", "core.internal_loop", "internal-cycle:test:41", "41",
        "background_task:dream_cycle",
    )
    assert observed[1][0] == "background"
    assert observed[1][1] == "cognition.ai_system.BackgroundWorker.submit"
    assert observed[1][2].startswith("background-task:")
    assert observed[1][3] == ""
    assert observed[1][4] == "background_task:standalone_learning"


def test_external_llm_adapter_keeps_inherited_provenance_when_defaults_are_empty():
    from managers.llm_manager import (
        LLMManager, current_llm_call_cycle_id, current_llm_call_execution_id,
        current_llm_call_operation, current_llm_call_origin, current_llm_call_role,
    )

    observed = []

    class Provider:
        model = "test-model"

        def generate_background_result(self, *_args, **_kwargs):
            observed.append((
                current_llm_call_role.get(),
                current_llm_call_origin.get(),
                current_llm_call_execution_id.get(),
                current_llm_call_cycle_id.get(),
                current_llm_call_operation.get(),
            ))
            return {"text": "grounded background answer", "status": "ok"}

    manager = LLMManager(Provider())
    adapter = ExternalLLMAdapter(manager.generate_bare, "test-model")
    tokens = (
        (current_llm_call_role, current_llm_call_role.set("background")),
        (current_llm_call_origin, current_llm_call_origin.set("core.internal_loop")),
        (current_llm_call_execution_id,
         current_llm_call_execution_id.set("internal-cycle:test:52")),
        (current_llm_call_cycle_id, current_llm_call_cycle_id.set("52")),
        (current_llm_call_operation,
         current_llm_call_operation.set("background_task:dream_cycle")),
    )
    try:
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "dream"},
        ]
        assert adapter.get_response(messages) == "grounded background answer"
        result = adapter.get_response_result(messages)
        assert result["text"] == "grounded background answer"
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)

    assert observed == [
        (
            "background", "core.internal_loop", "internal-cycle:test:52", "52",
            "background_task:dream_cycle",
        ),
        (
            "background", "core.internal_loop", "internal-cycle:test:52", "52",
            "background_task:dream_cycle",
        ),
    ]


def test_dream_cycle_receipt_preserves_internal_failure_as_partial():
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system._organism = SimpleNamespace()
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(side_effect=RuntimeError("private error details"))

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {
            "insights": ["one grounded insight"]
        }
        insights = dream_system.run_dream_cycle()

    assert insights == ["one grounded insight"]
    receipt = dream_system.last_run_receipt
    assert receipt["status"] == "partial"
    assert receipt["failed_stages"] == ["life_event_dream"]
    assert receipt["stages"]["life_event_dream"] == {
        "status": "failed",
        "error_type": "RuntimeError",
    }
    assert receipt["stages"]["semantic_consolidation"]["status"] == "skipped"
    assert receipt["stages"]["dream_synthesis"] == {
        "status": "completed",
        "result_count": 1,
        "resolved_count": 0,
        "principle_count": 0,
        "activation_count": 0,
        "narrative_present": False,
        "effect_status": "unreported",
        "effect_count": 0,
        "memory_writes_returned_success": 0,
        "resolved_question_candidates": 0,
        "question_evidence_status": "unreported",
        "principle_candidates_unintegrated": 0,
    }
    assert "dream_synthesis_effects" in receipt["incomplete_stages"]


def test_background_worker_persists_partial_stage_outcome():
    outcome = {
        "status": "partial",
        "failed_stages": ["life_event_dream"],
        "stages": {
            "life_event_dream": {"status": "failed", "error_type": "RuntimeError"},
            "dream_synthesis": {
                "status": "completed", "result_count": 1,
                "effect_status": "effect_call_returned", "effect_count": 1,
                "memory_writes_returned_success": 1,
            },
        },
    }
    sleep_cycle = SimpleNamespace(
        can_run_task=Mock(return_value=True),
        record_dream_task_status=Mock(),
    )
    dream_system = SimpleNamespace(
        run_dream_cycle=Mock(return_value=["insight"]),
        last_run_receipt=outcome,
    )
    ai_system = SimpleNamespace(
        _organism=SimpleNamespace(sleep_cycle=sleep_cycle),
        dream_system=dream_system,
    )
    worker = BackgroundWorker.__new__(BackgroundWorker)
    worker.ai_system = ai_system
    worker._run_evolution = Mock()

    result = worker._execute("dream_cycle")

    assert result == {
        "status": "partial",
        "result_count": 1,
        "failed_stages": ["life_event_dream"],
    }
    assert sleep_cycle.record_dream_task_status.call_args_list[1].args == (
        "partial", 1
    )
    assert sleep_cycle.record_dream_task_status.call_args_list[1].kwargs["outcome"] is outcome


def test_dream_stage_receipt_survives_sleep_cycle_state_reload(tmp_path):
    state_path = tmp_path / "sleep-cycle.json"
    organism = SimpleNamespace()
    manager = SleepCycleManager(organism, str(state_path))
    manager.record_dream_task_status(
        "partial",
        1,
        outcome={
            "status": "partial",
            "failed_stages": ["life_event_dream"],
            "stages": {
                "life_event_dream": {
                    "status": "failed",
                    "error_type": "RuntimeError",
                    "memory_writes_readback_verified": 1,
                    "evolution_status": "deferred_unverified",
                    "private_text": "must not persist",
                },
                "dream_synthesis": {
                    "status": "completed", "result_count": 1,
                    "effect_status": "effect_call_returned", "effect_count": 1,
                    "memory_writes_returned_success": 1,
                    "resolved_question_candidates": 2,
                    "question_evidence_status": "candidate_only_no_evidence_ref",
                    "principle_candidates_unintegrated": 1,
                },
                "semantic_consolidation": {
                    "status": "completed", "effect_status": "readback_change_observed",
                    "spread": 1, "relation_count_before": 2,
                    "relation_count_after": 3, "reported_mutations": 1,
                },
            },
        },
    )

    reloaded = SleepCycleManager(organism, str(state_path))
    summary = reloaded.summary()

    assert summary["dream_task_status"] == "partial"
    assert summary["dream_task_result_count"] == 1
    assert summary["dream_task_outcome"] == {
        "status": "partial",
        "failed_stages": ["life_event_dream"],
        "incomplete_stages": [],
        "stages": {
            "life_event_dream": {
                "status": "failed", "error_type": "RuntimeError",
                "memory_writes_readback_verified": 1,
                "evolution_status": "deferred_unverified",
            },
            "dream_synthesis": {
                "status": "completed", "result_count": 1,
                "effect_status": "effect_call_returned", "effect_count": 1,
                "memory_writes_returned_success": 1,
                "resolved_question_candidates": 2,
                "question_evidence_status": "candidate_only_no_evidence_ref",
                "principle_candidates_unintegrated": 1,
            },
            "semantic_consolidation": {
                "status": "completed", "effect_status": "readback_change_observed",
                "spread": 1, "relation_count_before": 2,
                "relation_count_after": 3, "reported_mutations": 1,
            },
        },
    }


def test_dream_synthesis_empty_provider_response_is_failed_not_empty_success():
    from cognition.dream_synthesis import DreamSynthesisEngine

    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace())
    engine._harvest_context = Mock(return_value={})
    engine._build_prompt = Mock(return_value="dream prompt")
    engine._llm_call = Mock(return_value="")
    engine._last_llm_status = "provider_empty_response"
    engine._apply = Mock()
    engine._apply.return_value = {
        "status": "no_outputs", "effect_count": 0,
        "memory_writes_returned_success": 0,
    }

    result = engine.synthesise()

    assert result == {
        "_dream_status": "failed",
        "reason_code": "provider_empty_response",
    }
    assert engine.last_run_receipt == {
        "status": "failed",
        "reason_code": "provider_empty_response",
    }
    engine._apply.assert_not_called()


def test_dream_synthesis_preserves_sanitized_provider_deferral_reason():
    from cognition.dream_synthesis import DreamSynthesisEngine

    llm = Mock()
    llm.get_response_result.return_value = {
        "text": "",
        "status": "deferred",
        "reason": "interactive turn active",
    }
    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace(llm=llm))

    assert engine._llm_call("dream prompt") == ""
    assert engine._last_llm_status == "deferred_interactive_turn"

    llm.get_response_result.return_value = {
        "text": "",
        "status": "deferred",
        "reason": "provider busy",
    }
    engine._harvest_context = Mock(return_value={})
    engine._build_prompt = Mock(return_value="dream prompt")
    result = engine.synthesise()

    assert result == {
        "_dream_status": "failed",
        "reason_code": "deferred_provider_busy",
    }
    assert engine.last_run_receipt["reason_code"] == "deferred_provider_busy"


def test_dream_llm_call_uses_native_background_path_and_local_json_validation():
    from cognition.dream_synthesis import DreamSynthesisEngine

    llm = Mock()
    llm.get_response_result.return_value = {"text": "{}", "status": "ok"}
    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace(llm=llm))

    assert engine._llm_call("dream prompt") == "{}"

    kwargs = llm.get_response_result.call_args.kwargs
    assert kwargs["max_tokens"] >= 512
    assert kwargs["_background_idle_wait_seconds"] == 20.0
    assert "json_schema" not in kwargs
    assert "_stream_structured_output" not in kwargs
    assert "_retry_structured_on_length" not in kwargs


def test_dream_external_adapter_uses_lmstudio_native_reasoning_off_endpoint():
    from cognition.ai_system import ExternalLLMAdapter
    from cognition.dream_synthesis import DreamSynthesisEngine
    from managers.llm_manager import LLMManager, LMStudioProvider

    raw = (
        '{"narrative":"A bounded synthesis.","insights":[],'
        '"resolved_questions":[],"new_principles":[],'
        '"open_question_activations":{},"integration_success":0.5}'
    )
    response = Mock(status_code=200)
    response.json.return_value = {
        "output": [{"type": "message", "content": raw}],
        "stats": {"total_output_tokens": 120},
        "stop_reason": "stop",
    }
    provider = LMStudioProvider(
        model="qwen", base_url="http://127.0.0.1:1234/v1",
    )
    adapter = ExternalLLMAdapter(LLMManager(provider).generate_bare, "qwen")
    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace(llm=adapter))

    with patch("managers.llm_manager.requests.post", return_value=response) as post:
        assert engine._llm_call("dream prompt") == raw

    assert post.call_args.args[0] == "http://127.0.0.1:1234/api/v1/chat"
    payload = post.call_args.kwargs["json"]
    assert payload["reasoning"] == "off"
    assert payload["max_output_tokens"] == engine.MAX_TOKENS
    assert "response_format" not in payload
    assert engine._parse(raw, {})["_parse_status"] == "completed"


def test_dream_receipt_preserves_native_output_truncation_reason():
    from cognition.ai_system import ExternalLLMAdapter
    from cognition.dream_synthesis import DreamSynthesisEngine
    from managers.llm_manager import LLMManager, LMStudioProvider

    response = Mock(status_code=200)
    response.json.return_value = {
        "output": [{"type": "message", "content": '{"narrative":"unfinished'}],
        "stats": {"total_output_tokens": 1024},
        "stop_reason": "length",
    }
    provider = LMStudioProvider(
        model="qwen", base_url="http://127.0.0.1:1234/v1",
    )
    adapter = ExternalLLMAdapter(LLMManager(provider).generate_bare, "qwen")
    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace(llm=adapter))
    engine._harvest_context = Mock(return_value={})
    engine._build_prompt = Mock(return_value="dream prompt")
    engine._apply = Mock()

    with patch("managers.llm_manager.requests.post", return_value=response) as post:
        result = engine.synthesise()

    assert result == {
        "_dream_status": "failed",
        "reason_code": "provider_output_truncated",
    }
    assert engine.last_run_receipt["reason_code"] == "provider_output_truncated"
    assert engine._last_llm_status == "truncated"
    assert post.call_args.kwargs["json"]["reasoning"] == "off"
    assert post.call_args.kwargs["json"]["max_output_tokens"] == 1024
    engine._apply.assert_not_called()


def test_dream_parser_enforces_local_schema_limits_before_apply():
    from cognition.dream_synthesis import DreamSynthesisEngine

    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace())
    valid = {
        "narrative": "A short synthesis.",
        "insights": [],
        "resolved_questions": [],
        "new_principles": [],
        "open_question_activations": {},
        "integration_success": 0.5,
    }
    assert engine._parse(json.dumps(valid), {})["_parse_status"] == "completed"

    for extra, reason_code in (
        ({**valid, "unrequested_field": "must fail"}, "provider_output_unexpected_keys"),
        ({**valid, "insights": ["i"] * 4}, "provider_output_insights_limit"),
        ({**valid, "resolved_questions": ["q"] * 4}, "provider_output_resolved_questions_limit"),
        ({**valid, "new_principles": ["p"] * 3}, "provider_output_new_principles_limit"),
        ({**valid, "open_question_activations": {str(i): 0.5 for i in range(4)}}, "provider_output_constraint_violation"),
        ({**valid, "narrative": "n" * 401}, "provider_output_constraint_violation"),
        ({**valid, "integration_success": 1.7}, "provider_output_constraint_violation"),
        ({**valid, "open_question_activations": {"question": "high"}}, "provider_output_field_type_mismatch"),
    ):
        parsed = engine._parse(json.dumps(extra), {})
        assert parsed["_parse_status"] == "failed"
        assert parsed["_reason_code"] == reason_code


def test_standalone_enhanced_llm_maps_dream_schema_to_ollama_format():
    from cognition.ai_system import EnhancedLLM

    llm = EnhancedLLM.__new__(EnhancedLLM)
    llm.config = SimpleNamespace(
        model_name="test-model", max_retries=1, retry_delay=0,
    )
    llm.client = Mock()
    llm.client.chat.return_value = {"message": {"content": "{}"}}
    llm._repetition_boost = 0.0
    llm._record_response = Mock()
    schema = {
        "name": "dream_synthesis",
        "strict": True,
        "schema": {"type": "object", "required": ["narrative"]},
    }

    result = llm.get_response(
        [{"role": "user", "content": "dream"}], json_schema=schema,
    )

    assert result == "{}"
    assert llm.client.chat.call_args.kwargs["format"] == schema["schema"]


def test_dream_synthesis_malformed_or_non_object_json_is_failed_without_apply():
    from cognition.dream_synthesis import DreamSynthesisEngine

    cases = (
        ("not json", "provider_output_invalid_json"),
        ("[]", "provider_output_not_object"),
        ('{"insights":"one insight"}', "provider_output_missing_keys"),
        ('{"integration_success":1.7}', "provider_output_missing_keys"),
        ('{}', "provider_output_missing_keys"),
        (
            '{"narrative":"","insights":"bad", "resolved_questions":[],'
            '"new_principles":[],"open_question_activations":{},'
            '"integration_success":0.5}',
            "provider_output_insights_type",
        ),
    )
    for raw, reason_code in cases:
        engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace())
        engine._harvest_context = Mock(return_value={})
        engine._build_prompt = Mock(return_value="dream prompt")
        engine._llm_call = Mock(return_value=raw)
        engine._apply = Mock()

        result = engine.synthesise()

        assert result == {
            "_dream_status": "failed",
            "reason_code": reason_code,
        }
        assert engine.last_run_receipt["status"] == "failed"
        engine._apply.assert_not_called()


def test_dream_synthesis_valid_empty_json_is_completed_with_zero_outputs():
    from cognition.dream_synthesis import DreamSynthesisEngine

    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace())
    engine._harvest_context = Mock(return_value={})
    engine._build_prompt = Mock(return_value="dream prompt")
    engine._llm_call = Mock(return_value=(
        '{"narrative":"","insights":[],"resolved_questions":[],'
        '"new_principles":[],"open_question_activations":{},'
        '"integration_success":0.5}'
    ))
    engine._apply = Mock()
    engine._apply.return_value = {
        "status": "no_outputs", "effect_count": 0,
        "memory_writes_returned_success": 0,
    }

    result = engine.synthesise()

    assert result == {
        "narrative": "",
        "insights": [],
        "resolved_questions": [],
        "new_principles": [],
        "open_question_activations": {},
        "integration_success": 0.5,
    }
    assert engine.last_run_receipt == {
        "status": "completed",
        "result_count": 0,
        "resolved_count": 0,
        "principle_count": 0,
        "activation_count": 0,
        "narrative_present": False,
        "effect_status": "no_outputs",
        "effects": {
            "status": "no_outputs", "effect_count": 0,
            "memory_writes_returned_success": 0,
        },
    }
    engine._apply.assert_called_once()


def test_dream_apply_receipt_reports_memory_write_acknowledgement_and_failure():
    from cognition.dream_synthesis import DreamSynthesisEngine

    memory = SimpleNamespace(add_memory=Mock(side_effect=[True, False]))
    organism = SimpleNamespace(
        thought_stream=SimpleNamespace(_open_questions=[]),
        narrative_identity=None,
        workspace=None,
        _loop=None,
    )
    engine = DreamSynthesisEngine(organism, SimpleNamespace(memory_system=memory))
    receipt = engine._apply({
        "narrative": "A short synthesis",
        "insights": ["One insight"],
        "resolved_questions": [],
        "new_principles": [],
        "open_question_activations": {},
        "integration_success": 0.5,
    }, {})

    assert receipt["memory_writes_attempted"] == 2
    assert receipt["memory_writes_returned_success"] == 1
    assert receipt["memory_writes_returned_failure"] == 1
    assert receipt["status"] == "partial_effect"


def test_dream_apply_reports_no_outputs_without_claiming_effects():
    from cognition.dream_synthesis import DreamSynthesisEngine

    engine = DreamSynthesisEngine(SimpleNamespace(), SimpleNamespace())
    receipt = engine._apply({
        "narrative": "", "insights": [], "resolved_questions": [],
        "new_principles": [], "open_question_activations": {},
    }, {})

    assert receipt["status"] == "no_outputs"
    assert receipt["output_count"] == 0
    assert receipt["effect_count"] == 0


def test_dream_cycle_marks_unreported_synthesis_effects_incomplete():
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system._organism = SimpleNamespace()
    dream_system.ai_system = SimpleNamespace()
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(return_value=(False, None))

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {"insights": []}
        engine_type.return_value.last_run_receipt = {
            "status": "completed", "result_count": 0,
            "effect_status": "no_outputs", "effects": {"effect_count": 0},
        }
        assert dream_system.run_dream_cycle() == []

    receipt = dream_system.last_run_receipt
    assert receipt["status"] == "partial"
    assert receipt["incomplete_stages"] == ["semantic_consolidation", "dream_synthesis_effects"]
    assert receipt["stages"]["dream_synthesis"]["effect_status"] == "no_outputs"


def test_synthesis_failure_is_preserved_in_aggregate_receipt():
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system._organism = SimpleNamespace()
    dream_system.ai_system = SimpleNamespace()
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(return_value=(False, None))

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {
            "_dream_status": "failed",
            "reason_code": "llm_scheduler_busy",
        }
        assert dream_system.run_dream_cycle() == []

    receipt = dream_system.last_run_receipt
    assert receipt["status"] == "partial"
    assert receipt["failed_stages"] == ["dream_synthesis"]
    assert receipt["stages"]["dream_synthesis"] == {
        "status": "failed",
        "reason_code": "llm_scheduler_busy",
    }


def test_life_event_empty_provider_response_is_failed_and_has_no_downstream_write():
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system._organism = SimpleNamespace()
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(return_value=(True, DreamType.CONFLICT_RESOLUTION))
    dream_system._create_context = Mock(return_value={})
    dream_system._process_dream = Mock(return_value={
        "status": "failed",
        "reason_code": "provider_empty_response",
    })
    dream_system._store_results = Mock()
    dream_system._apply_to_evolution = Mock()

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {
            "narrative": "", "insights": [], "resolved_questions": [],
            "new_principles": [], "open_question_activations": {},
        }
        assert dream_system.run_dream_cycle() == []

    assert dream_system.last_run_receipt["status"] == "partial"
    assert dream_system.last_run_receipt["failed_stages"] == ["life_event_dream"]
    assert dream_system.last_run_receipt["stages"]["life_event_dream"] == {
        "status": "failed",
        "reason_code": "provider_empty_response",
    }
    dream_system._store_results.assert_not_called()
    dream_system._apply_to_evolution.assert_not_called()


def test_life_event_invalid_provider_structure_is_not_stored():
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system._organism = SimpleNamespace()
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(return_value=(True, DreamType.CONFLICT_RESOLUTION))
    dream_system._create_context = Mock(return_value={"memories": []})
    dream_system.ai_system = SimpleNamespace(
        current_age=1.0,
        life_stage="test",
        emotional_state=SimpleNamespace(get_state_description=lambda: "neutral"),
        personality=SimpleNamespace(get_personality_summary=lambda: "test"),
    )
    dream_system.llm = SimpleNamespace(
        get_response=lambda *_args, **_kwargs: '{"key_insights":"bad shape"}'
    )
    dream_system._store_results = Mock()
    dream_system._apply_to_evolution = Mock()

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {
            "narrative": "", "insights": [], "resolved_questions": [],
            "new_principles": [], "open_question_activations": {},
            "integration_success": 0.5,
        }
        assert dream_system.run_dream_cycle() == []

    receipt = dream_system.last_run_receipt
    assert receipt["stages"]["life_event_dream"] == {
        "status": "failed",
        "reason_code": "provider_output_invalid_structure",
    }
    dream_system._store_results.assert_not_called()
    dream_system._apply_to_evolution.assert_not_called()


def test_skipped_semantic_consolidation_makes_cycle_partial():
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system._organism = SimpleNamespace()
    dream_system.ai_system = SimpleNamespace()
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(return_value=(True, DreamType.CONFLICT_RESOLUTION))
    dream_system._create_context = Mock(return_value={})
    dream_system._process_dream = Mock(return_value={
        "status": "completed",
        "dream_type": DreamType.CONFLICT_RESOLUTION,
        "insights": [],
        "new_principles": [],
        "integration_success": 0.5,
    })
    dream_system._store_results = Mock()
    dream_system._apply_to_evolution = Mock()

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {
            "narrative": "", "insights": [], "resolved_questions": [],
            "new_principles": [], "open_question_activations": {},
        }
        assert dream_system.run_dream_cycle() == []

    assert dream_system.last_run_receipt["status"] == "partial"
    assert dream_system.last_run_receipt["failed_stages"] == []
    assert dream_system.last_run_receipt["incomplete_stages"] == [
        "semantic_consolidation", "dream_synthesis_effects",
        "life_event_dream_effects", "life_event_dream_evolution",
    ]


def test_dream_consolidation_resolves_organism_and_reads_back_semantic_effect(tmp_path):
    from cognition.semantic_memory import SemanticMemory

    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    aspiration = SimpleNamespace(
        on_dream_cycle=Mock(), sync_from_self_model=Mock()
    )
    semantic_memory = SemanticMemory(str(tmp_path / "semantic-memory.db"))
    assert semantic_memory.upsert_relation("alpha", "beta", "linked", 0.3)
    assert semantic_memory.upsert_relation("beta", "gamma", "linked", 0.3)
    relations_before = semantic_memory.relation_count()
    organism = SimpleNamespace(
        semantic_memory=semantic_memory,
        aspirational_self=aspiration,
        self_model=object(),
    )
    dream_system.ai_system = SimpleNamespace(
        _organism=organism, memory_system=object()
    )
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(return_value=(False, None))

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {"insights": []}
        dream_system.run_dream_cycle()

    aspiration.on_dream_cycle.assert_called_once_with()
    aspiration.sync_from_self_model.assert_called_once_with(organism.self_model)
    stage = dream_system.last_run_receipt["stages"]["semantic_consolidation"]
    assert stage["status"] == "completed"
    assert stage["effect_status"] == "readback_change_observed"
    assert stage["relation_count_before"] == relations_before
    assert stage["relation_count_after"] == relations_before + 1
    assert stage["spread"] == 1
    assert any(
        relation.target == "gamma" and relation.rel_type.startswith("inferred_")
        for relation in semantic_memory.get_related("alpha")
    )


def test_life_event_dream_stores_insights_as_unvalidated_hypotheses():
    memory = SimpleNamespace(add_memory=Mock(return_value=True))
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system.memory_system = memory

    receipt = dream_system._store_results({
        "dream_type": DreamType.PATTERN_DISCOVERY,
        "narrative": "A pattern emerged.",
        "insights": ["A may connect to B."],
        "new_principles": ["Check the connection against evidence."],
    })

    assert receipt == {
        "status": "partial",
        "effect_status": "write_acknowledged_readback_unverified",
        "memory_writes_attempted": 3,
        "memory_writes_returned_success": 3,
        "memory_writes_returned_failure": 0,
        "memory_writes_readback_verified": 0,
        "memory_writes_readback_unavailable": 3,
        "memory_writes_readback_mismatch": 0,
        "candidate_hypothesis_count": 2,
    }
    calls = memory.add_memory.call_args_list
    assert calls[0].args[2] == "dream"
    assert calls[0].kwargs["memory_tier"] == "event"
    for call in calls[1:]:
        assert call.args[2] == "hypothesis"
        assert call.args[3:5] == ("Neutral", "Low")
        assert call.kwargs["memory_tier"] == "cognitive"
        assert "unvalidated" in call.args[0]


def test_life_event_dream_receipt_distinguishes_failed_memory_write():
    memory = SimpleNamespace(add_memory=Mock(return_value=False))
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system.memory_system = memory

    receipt = dream_system._store_results({
        "dream_type": DreamType.CONFLICT_RESOLUTION,
        "narrative": "A narrative.",
        "insights": [],
        "new_principles": [],
    })

    assert receipt["effect_status"] == "no_write_acknowledgement"
    assert receipt["memory_writes_attempted"] == 1
    assert receipt["memory_writes_returned_success"] == 0
    assert receipt["memory_writes_returned_failure"] == 1


def test_life_event_dream_requires_independent_memory_readback():
    rows = []

    class Memory:
        persistence = None

        def __init__(self):
            self.persistence = SimpleNamespace(get_all_memories=self.read_latest)

        def add_memory(self, text, impact, memory_type, valence, arousal, *, memory_tier):
            rows.append({"text": text, "memory_type": memory_type, "memory_tier": memory_tier})
            return True

        def read_latest(self, *, tier, memory_type, limit):
            assert limit == 1
            return [
                row for row in reversed(rows)
                if row["memory_tier"] == tier and row["memory_type"] == memory_type
            ][:1]

    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system.memory_system = Memory()

    receipt = dream_system._store_results({
        "dream_type": DreamType.PATTERN_DISCOVERY,
        "narrative": "A pattern emerged.",
        "insights": ["A may connect to B."],
        "new_principles": [],
    })

    assert receipt["effect_status"] == "readback_verified"
    assert receipt["memory_writes_returned_success"] == 2
    assert receipt["memory_writes_readback_verified"] == 2
    assert receipt["memory_writes_readback_mismatch"] == 0


def test_llm_self_rated_dream_success_does_not_change_affect_or_personality():
    evolution = SimpleNamespace(queue_experience=Mock())
    affect = SimpleNamespace(
        update_from_interaction=Mock(), adjust_baselines=Mock()
    )
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system.ai_system = SimpleNamespace(
        evolution_engine=evolution, emotional_state=affect
    )

    receipt = dream_system._apply_to_evolution({
        "dream_type": DreamType.EMOTIONAL_REGULATION,
        "integration_success": 0.99,
        "insights": ["An unverified insight."],
        "new_principles": ["An unverified principle."],
    })

    assert receipt == {
        "status": "deferred_unverified",
        "reason_code": "independent_dream_outcome_unavailable",
        "personality_effects": 0,
        "affect_effects": 0,
    }
    evolution.queue_experience.assert_not_called()
    affect.update_from_interaction.assert_not_called()
    affect.adjust_baselines.assert_not_called()


def test_dream_synthesis_does_not_reuse_global_grounding_or_invent_question_evidence():
    from cognition.dream_synthesis import DreamSynthesisEngine

    add_memory = Mock(return_value=True)
    recent_grounding = Mock(return_value=1.0)
    add_evidence = Mock(return_value=True)
    record_chapter = Mock()
    organism = SimpleNamespace(
        _loop=SimpleNamespace(
            _autonomous_reflection=SimpleNamespace(
                _epistemic=SimpleNamespace(_recent_grounding_rate=recent_grounding)
            )
        ),
        thought_stream=SimpleNamespace(
            _open_questions=[SimpleNamespace(
                linked_concept="source-linked question", add_evidence=add_evidence
            )]
        ),
        narrative_identity=SimpleNamespace(record_chapter=record_chapter),
    )
    engine = DreamSynthesisEngine(
        organism, SimpleNamespace(memory_system=SimpleNamespace(add_memory=add_memory))
    )

    receipt = engine._apply({
        "narrative": "A dream narrative.",
        "insights": ["An insight."],
        "resolved_questions": ["source-linked question has an answer"],
        "new_principles": ["A new principle."],
        "open_question_activations": {},
        "integration_success": 1.0,
    }, {})

    recent_grounding.assert_not_called()
    add_evidence.assert_not_called()
    record_chapter.assert_not_called()
    assert receipt["resolved_question_candidates"] == 1
    assert receipt["question_evidence_status"] == "candidate_only_no_evidence_ref"
    assert receipt["question_evidence_updates"] == 0
    assert receipt["principle_candidates_unintegrated"] == 1
    assert any(
        "Dream candidate resolution (unverified)" in call.args[0]
        and call.args[2] == "hypothesis"
        for call in add_memory.call_args_list
    )


def test_dream_cycle_reports_unverified_question_candidates_as_incomplete():
    dream_system = LifeEventDreamSystem.__new__(LifeEventDreamSystem)
    dream_system._organism = SimpleNamespace()
    dream_system.ai_system = SimpleNamespace()
    dream_system.dream_history = []
    dream_system.last_dream_time = None
    dream_system._should_dream = Mock(return_value=(False, None))

    with patch("cognition.dream_synthesis.DreamSynthesisEngine") as engine_type:
        engine_type.return_value.synthesise.return_value = {"insights": []}
        engine_type.return_value.last_run_receipt = {
            "status": "completed",
            "result_count": 0,
            "effect_status": "effect_call_returned",
            "effects": {
                "effect_count": 1,
                "resolved_question_candidates": 1,
                "question_evidence_status": "candidate_only_no_evidence_ref",
                "principle_candidates_unintegrated": 0,
            },
        }
        dream_system.run_dream_cycle()

    assert dream_system.last_run_receipt["status"] == "partial"
    assert "dream_synthesis_unverified_candidates" in (
        dream_system.last_run_receipt["incomplete_stages"]
    )
