"""Provider audit events must separate chat calls from inherited background work."""

import importlib.util
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

from core.turn_execution_context import current_turn_id
from managers.llm_manager import (
    LLMManager, current_llm_call_cycle_id, current_llm_call_execution_id,
    current_llm_call_operation, current_llm_call_origin, current_llm_call_role,
)


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "llm_call_audit_under_test", ROOT / "scripts" / "audit_llm_calls.py",
)
audit = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = audit
SPEC.loader.exec_module(audit)


class _Provider:
    model = "test-model"


def _event(role: str, origin: str = "", turn_id: str = "turn-7"):
    turn_token = current_turn_id.set(turn_id)
    role_token = current_llm_call_role.set(role)
    origin_token = current_llm_call_origin.set(origin)
    try:
        return audit._call_metadata(_Provider(), "generate_background_result", ("prompt",), {})
    finally:
        current_llm_call_origin.reset(origin_token)
        current_llm_call_role.reset(role_token)
        current_turn_id.reset(turn_token)


def test_inherited_turn_context_does_not_classify_background_inference_as_chat():
    event = _event("background", "cognition.simple_thought_evaluator._generate_hypothesis_result")

    assert event["execution"] == "background"
    assert event["turn_id"] is None
    assert event["turn_call_number"] is None
    assert event["causal_parent_turn_id"] == "turn-7"
    assert event["caller"] == "cognition.simple_thought_evaluator._generate_hypothesis_result"
    assert event["caller_file"] == "cognition/simple_thought_evaluator.py"


def test_explicit_foreground_role_keeps_turn_correlation():
    event = _event("foreground_primary", "cognition.persona_bridge._stream")

    assert event["execution"] == "foreground_primary"
    assert event["turn_id"] == "turn-7"
    assert event["causal_parent_turn_id"] is None
    assert event["caller"] == "cognition.persona_bridge._stream"


def test_vision_audit_uses_requested_model_and_marks_provider_failure(monkeypatch):
    events = []

    class VisionProvider:
        model = "chat-model"

        def generate_with_vision(self, *_args, **_kwargs):
            return {
                "text": "Error: LM Studio status 400",
                "success": False,
                "status_code": 400,
            }

    monkeypatch.setattr(audit, "_write_event", events.append)
    audit._patch_provider_method(VisionProvider, "generate_with_vision")
    result = VisionProvider().generate_with_vision(
        "scene prompt", "private-image-payload", "qwen/qwen3-vl-4b",
    )

    assert result["success"] is False
    assert len(events) == 1
    assert events[0]["model"] == "qwen/qwen3-vl-4b"
    assert events[0]["status"] == "failed"
    assert events[0]["provider_success"] is False
    assert events[0]["provider_status_code"] == 400


def test_stream_audit_detects_repeated_paragraph_without_recording_text(monkeypatch):
    events = []

    class StreamingProvider:
        model = "test-model"

        def _generate_messages_stream(self, *_args, **_kwargs):
            yield "A repeated answer.\n\n"
            yield "A repeated answer."
            yield {"type": "finish", "reason": "stop"}

    monkeypatch.setattr(audit, "_write_event", events.append)
    audit._patch_provider_method(StreamingProvider, "_generate_messages_stream")
    output = list(StreamingProvider()._generate_messages_stream("private prompt"))

    assert output[:2] == ["A repeated answer.\n\n", "A repeated answer."]
    assert len(events) == 1
    assert events[0]["visible_chunk_count"] == 2
    assert events[0]["visible_duplicate_paragraph_count"] == 1
    assert events[0]["visible_chars"] == len("A repeated answer.\n\nA repeated answer.")
    serialized = str(events[0])
    assert "A repeated answer." not in serialized


def test_manager_marks_bare_calls_background_even_with_inherited_turn_id():
    observed = []

    class Provider:
        model = "test-model"

        def generate_background_result(self, *_args, **_kwargs):
            observed.append((current_llm_call_role.get(), current_llm_call_origin.get()))
            return {"text": "thought", "status": "ok"}

    manager = LLMManager(Provider())
    turn_token = current_turn_id.set("turn-parent")
    try:
        result = manager.generate_bare_result("background thought")
    finally:
        current_turn_id.reset(turn_token)

    assert result["status"] == "ok"
    assert result["provider_call_count"] == 1
    assert observed == [("background", "test_llm_call_audit_attribution.test_manager_marks_bare_calls_background_even_with_inherited_turn_id")]
    assert current_llm_call_role.get() == ""
    assert current_llm_call_origin.get() == ""


def test_bare_result_counts_failed_native_attempt_and_fallback():
    class Provider:
        model = "test-model"

        def generate_background_result(self, *_args, **_kwargs):
            raise RuntimeError("native endpoint unavailable")

        def _generate_messages(self, *_args, **_kwargs):
            raise TimeoutError("fallback timed out")

    result = LLMManager(Provider()).generate_bare_result("background thought")

    assert result["status"] == "error"
    assert result["reason"] == "TimeoutError"
    assert result["provider_call_count"] == 2


def test_interactive_analysis_has_explicit_auxiliary_role_and_origin():
    observed = []

    class Provider:
        model = "test-model"

        def _generate_messages(self, *_args, **_kwargs):
            observed.append((current_llm_call_role.get(), current_llm_call_origin.get()))
            return "analysis"

    manager = LLMManager(Provider())
    result = manager.generate_interactive_analysis("inspect this")

    assert result == "analysis"
    assert observed == [("foreground_auxiliary", "test_llm_call_audit_attribution.test_interactive_analysis_has_explicit_auxiliary_role_and_origin")]
    assert current_llm_call_role.get() == ""
    assert current_llm_call_origin.get() == ""


def test_audit_executor_wrapper_preserves_turn_and_submission_provenance():
    loop_type = asyncio.BaseEventLoop
    original = loop_type.run_in_executor
    original_submit = ThreadPoolExecutor.submit
    audit._install_executor_provenance()
    observed = []

    def provider_probe():
        observed.append((
            current_turn_id.get(),
            audit._executor_submission_origin.get(),
        ))

    async def run_probe():
        token = current_turn_id.set("turn-executor-parent")
        try:
            await asyncio.get_running_loop().run_in_executor(None, provider_probe)
        finally:
            current_turn_id.reset(token)

    try:
        asyncio.run(run_probe())
    finally:
        loop_type.run_in_executor = original
        ThreadPoolExecutor.submit = original_submit

    assert observed == [(
        "turn-executor-parent",
        "test_llm_call_audit_attribution.run_probe",
    )]


def test_direct_threadpool_submission_records_application_origin():
    original_submit = ThreadPoolExecutor.submit
    audit._install_executor_provenance()
    origin_token = current_llm_call_origin.set("concurrent.futures.thread.run")
    role_token = current_llm_call_role.set("foreground_auxiliary")
    turn_token = current_turn_id.set("turn-direct-executor")

    def provider_probe():
        return audit._call_metadata(
            _Provider(), "generate_background_result", ("prompt",), {},
        )

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            event = executor.submit(provider_probe).result(timeout=2)
    finally:
        ThreadPoolExecutor.submit = original_submit
        current_turn_id.reset(turn_token)
        current_llm_call_role.reset(role_token)
        current_llm_call_origin.reset(origin_token)

    assert event["caller"] == "test_llm_call_audit_attribution.test_direct_threadpool_submission_records_application_origin"
    assert event["executor_submission_origin"] == event["caller"]
    assert event["caller_file"].endswith("test_llm_call_audit_attribution.py")
    assert event["turn_id"] == "turn-direct-executor"


def test_provider_event_uses_executor_submission_for_generic_worker_origin():
    token = audit._executor_submission_origin.set("cognition.persona_bridge._stream")
    try:
        event = _event(
            "background", "concurrent.futures.thread.run", "turn-dispatched",
        )
    finally:
        audit._executor_submission_origin.reset(token)

    assert event["caller"] == "cognition.persona_bridge._stream"
    assert event["caller_file"] == "cognition/persona_bridge.py"
    assert event["executor_submission_origin"] == "cognition.persona_bridge._stream"
    assert event["causal_parent_turn_id"] == "turn-dispatched"


def test_provider_event_keeps_goal_execution_and_cycle_provenance():
    execution_token = current_llm_call_execution_id.set("action-42")
    cycle_token = current_llm_call_cycle_id.set("91")
    operation_token = current_llm_call_operation.set("gae_self_question")
    role_token = current_llm_call_role.set("background")
    origin_token = current_llm_call_origin.set(
        "cognition.goal_action_executor._action_self_question"
    )
    try:
        event = audit._call_metadata(
            _Provider(), "generate_background_result", ("grounded prompt",), {},
        )
    finally:
        current_llm_call_origin.reset(origin_token)
        current_llm_call_role.reset(role_token)
        current_llm_call_operation.reset(operation_token)
        current_llm_call_cycle_id.reset(cycle_token)
        current_llm_call_execution_id.reset(execution_token)

    assert event["caller"] == "cognition.goal_action_executor._action_self_question"
    assert event["execution"] == "background"
    assert event["cognitive_execution_id"] == "action-42"
    assert event["cognitive_cycle_id"] == "91"
    assert event["cognitive_operation"] == "gae_self_question"
    assert event["turn_id"] is None


def test_background_manager_preserves_explicit_cognitive_context_in_worker():
    observed = []

    class Provider:
        model = "test-model"

        def generate_background_result(self, *_args, **_kwargs):
            observed.append(audit._call_metadata(
                self, "generate_background_result", ("prompt",), {},
            ))
            return {"text": "grounded insight", "status": "ok"}

    manager = LLMManager(Provider())

    async def run():
        role_token = current_llm_call_role.set("background")
        origin_token = current_llm_call_origin.set(
            "cognition.goal_action_executor._generate_background_llm"
        )
        execution_token = current_llm_call_execution_id.set("action-async-8")
        cycle_token = current_llm_call_cycle_id.set("203")
        operation_token = current_llm_call_operation.set("gae_self_question")
        try:
            return await asyncio.to_thread(
                manager.generate_bare_result, "grounded prompt",
            )
        finally:
            current_llm_call_operation.reset(operation_token)
            current_llm_call_cycle_id.reset(cycle_token)
            current_llm_call_execution_id.reset(execution_token)
            current_llm_call_origin.reset(origin_token)
            current_llm_call_role.reset(role_token)

    result = asyncio.run(run())

    assert result["status"] == "ok"
    assert len(observed) == 1
    event = observed[0]
    assert event["caller"] == "cognition.goal_action_executor._generate_background_llm"
    assert event["cognitive_execution_id"] == "action-async-8"
    assert event["cognitive_cycle_id"] == "203"
    assert event["cognitive_operation"] == "gae_self_question"


def test_goal_action_background_call_receipt_has_execution_and_cycle_ids():
    from cognition.goal_action_executor import GoalActionExecutor

    observed = []

    class Provider:
        model = "test-model"

        def generate_background_result(self, *_args, **_kwargs):
            observed.append(audit._call_metadata(
                self, "generate_background_result", ("prompt",), {},
            ))
            return {"text": "A grounded hypothesis.", "status": "ok"}

    result = asyncio.run(GoalActionExecutor(object())._generate_background_llm(
        LLMManager(Provider()),
        "grounded prompt",
        caller="gae_self_question",
        max_tokens=80,
        temperature=0.5,
        execution_id="action-live-path-5",
        cycle_id=44,
    ))

    assert result["status"] == "ok"
    assert len(observed) == 1
    event = observed[0]
    assert event["caller"] == "cognition.goal_action_executor._generate_background_llm"
    assert event["cognitive_execution_id"] == "action-live-path-5"
    assert event["cognitive_cycle_id"] == "44"
    assert event["cognitive_operation"] == "gae_self_question"
