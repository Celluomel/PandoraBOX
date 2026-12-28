import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

from cognition.cognitive_organism import CognitiveOrganism
from cognition.persona_bridge import (
    _await_foreground_chat_work,
    _get_foreground_chat_executor,
    _run_prompt_context_worker,
    _run_foreground_chat_work,
)
from cognition.turn_context_evidence import audit_safe_turn_summary


def _organism_for_pre_interaction(*, loop_lock_held=False):
    loop_lock = threading.Lock()
    if loop_lock_held:
        loop_lock.acquire()

    organism = object.__new__(CognitiveOrganism)
    organism.energy = SimpleNamespace(regenerate=Mock())
    organism.sleep_cycle = SimpleNamespace(mark_user_active=Mock())
    organism._self_influence = SimpleNamespace(
        apply=Mock(return_value=SimpleNamespace(influence_strength=0.0))
    )
    organism._last_influence_result = None
    organism.emotional_memory = SimpleNamespace(on_user_arrival=Mock())
    organism._current_user_id = "fred"
    organism.predictive_mind = SimpleNamespace(predict=Mock())
    organism._read_emotion_state = Mock(return_value={})
    organism._loop = SimpleNamespace(
        _lock=loop_lock,
        _slow_cycle_count=17,
        pop_pending_thoughts=Mock(return_value=[]),
    )
    return organism, loop_lock


def test_pre_interaction_returns_per_operation_latency_and_loop_provenance():
    organism, loop_lock = _organism_for_pre_interaction()
    try:
        receipt = CognitiveOrganism._pre_interaction(
            organism, "do you see me?", turn_id="latency-turn"
        )
    finally:
        if loop_lock.locked():
            loop_lock.release()

    assert receipt["internal_loop_cycle_at_entry"] == 17
    assert receipt["internal_loop_lock_held_at_entry"] is False
    assert receipt["pending_thought_count"] == 0
    assert set(receipt["durations_ms"]) == {
        "energy_regenerate",
        "sleep_cycle_user_active",
        "self_model_influence",
        "emotional_memory_user_arrival",
        "predictive_mind",
        "pending_thought_queue",
    }
    assert all(value >= 0 for value in receipt["durations_ms"].values())


def test_pre_interaction_reports_cycle_lock_occupancy_without_waiting_on_it():
    organism, loop_lock = _organism_for_pre_interaction(loop_lock_held=True)
    try:
        receipt = CognitiveOrganism._pre_interaction(
            organism, "what do you see?", turn_id="lock-observation-turn"
        )
    finally:
        loop_lock.release()

    assert receipt["internal_loop_lock_held_at_entry"] is True
    organism._loop.pop_pending_thoughts.assert_called_once_with()


def test_prompt_worker_records_executor_wait_and_preserves_build_result():
    bridge = SimpleNamespace(
        _record_turn_stage=Mock(),
        _build_prompt_and_cache=Mock(return_value=("prompt", {}, {}, None, None, {}, "", "")),
    )
    scheduled_at = time.perf_counter() - 0.025

    result = _run_prompt_context_worker(
        bridge, scheduled_at, "foreground-turn", "question", "fred", False
    )

    assert result[0] == "prompt"
    bridge._record_turn_stage.assert_called_once()
    args, kwargs = bridge._record_turn_stage.call_args
    assert args[:2] == ("prompt_context_worker_dispatch", "started")
    assert kwargs["turn_id"] == "foreground-turn"
    assert kwargs["output"]["queue_wait_ms"] >= 20
    assert kwargs["output"]["thread_name"]
    bridge._build_prompt_and_cache.assert_called_once_with("question", "fred", False)


def test_foreground_chat_worker_runs_while_default_executor_is_occupied():
    async def exercise_isolated_executor():
        loop = asyncio.get_running_loop()
        default_worker_started = threading.Event()
        release_default_worker = threading.Event()
        default_task = loop.run_in_executor(
            None,
            lambda: (default_worker_started.set(), release_default_worker.wait(2.0)),
        )
        try:
            assert await loop.run_in_executor(
                _get_foreground_chat_executor(), default_worker_started.wait, 1.0
            )
            bridge = SimpleNamespace(
                _record_turn_stage=Mock(),
                _build_prompt_and_cache=Mock(return_value=("prompt",)),
            )
            result = await loop.run_in_executor(
                _get_foreground_chat_executor(),
                _run_prompt_context_worker,
                bridge,
                time.perf_counter(),
                "priority-turn",
                "question",
                "fred",
            )
            assert result == ("prompt",)
            assert bridge._record_turn_stage.call_args.kwargs["output"]["thread_name"].startswith(
                "lumina-foreground-chat"
            )
        finally:
            release_default_worker.set()
            await default_task

    asyncio.run(exercise_isolated_executor())


def test_foreground_preflight_uses_reserved_pool_and_records_queue_and_runtime():
    async def exercise_isolated_preflight():
        loop = asyncio.get_running_loop()
        default_worker_started = threading.Event()
        release_default_worker = threading.Event()
        default_task = loop.run_in_executor(
            None,
            lambda: (default_worker_started.set(), release_default_worker.wait(2.0)),
        )
        try:
            assert await loop.run_in_executor(
                _get_foreground_chat_executor(), default_worker_started.wait, 1.0
            )
            bridge = SimpleNamespace(_record_turn_stage=Mock())

            def route_with_its_own_turn_id(question, *, turn_id):
                return f"{turn_id}:{question}"

            result = await _await_foreground_chat_work(
                bridge, "preflight-priority-turn", "semantic_intent",
                route_with_its_own_turn_id, "status", turn_id="inner-turn",
            )
            assert result == "inner-turn:status"
            calls = bridge._record_turn_stage.call_args_list
            assert len(calls) == 3
            assert calls[0].args[:2] == (
                "foreground_preflight_semantic_intent", "queued",
            )
            assert calls[1].args[:2] == (
                "foreground_preflight_semantic_intent", "running",
            )
            assert calls[2].args[:2] == (
                "foreground_preflight_semantic_intent", "completed",
            )
            evidence = calls[2].kwargs["output"]
            assert evidence["thread_name"].startswith("lumina-foreground-chat")
            assert evidence["queue_wait_ms"] >= 0
            assert evidence["duration_ms"] >= 0
            assert calls[2].kwargs["duration_ms"] == evidence["duration_ms"]
            assert calls[2].kwargs["turn_id"] == "preflight-priority-turn"
        finally:
            release_default_worker.set()
            await default_task

    asyncio.run(exercise_isolated_preflight())


def test_foreground_chat_worker_records_duration_on_failed_stage_event():
    bridge = SimpleNamespace(_record_turn_stage=Mock())

    def failed_route():
        raise ValueError("private route detail")

    try:
        _run_foreground_chat_work(
            bridge, time.perf_counter(), "failed-preflight-turn", "semantic_intent",
            failed_route, (), {},
        )
    except ValueError:
        pass
    else:
        raise AssertionError("the preflight failure should propagate")

    calls = bridge._record_turn_stage.call_args_list
    assert len(calls) == 2
    assert calls[-1].args[:2] == (
        "foreground_preflight_semantic_intent", "failed",
    )
    evidence = calls[-1].kwargs["output"]
    assert evidence["duration_ms"] >= 0
    assert calls[-1].kwargs["duration_ms"] == evidence["duration_ms"]
    assert calls[-1].kwargs["error_type"] == "ValueError"
    assert "private route detail" not in repr(evidence)


def test_latency_summaries_expose_only_bounded_numeric_dispatch_evidence():
    dispatch = audit_safe_turn_summary({
        "type": "foreground_worker_dispatch_receipt",
        "operation": "semantic_intent",
        "queue_wait_ms": 4.25,
        "duration_ms": 9.5,
        "thread_name": "lumina-foreground-chat_0",
        "private_text": "must not be exposed",
    })
    organism = audit_safe_turn_summary({
        "type": "organism_pre_interaction_timing",
        "duration_ms": 8.5,
        "durations_ms": {"self_model_influence": 2.0, "bad/name": -1},
        "internal_loop_cycle_at_entry": 17,
        "internal_loop_lock_held_at_entry": True,
        "pending_thought_count": 2,
        "private_text": "must not be exposed",
    })

    assert dispatch == {
        "type": "foreground_worker_dispatch_receipt",
        "quality": "present",
        "operation": "semantic_intent",
        "thread_name": "lumina-foreground-chat_0",
        "queue_wait_ms": 4.25,
        "duration_ms": 9.5,
    }
    assert organism["duration_ms"] == 8.5
    assert organism["durations_ms"] == {"self_model_influence": 2.0}
    assert organism["internal_loop_cycle_at_entry"] == 17
    assert organism["internal_loop_lock_held_at_entry"] is True
    assert "private_text" not in organism
