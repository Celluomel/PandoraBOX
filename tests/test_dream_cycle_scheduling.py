from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from cognition.ai_system import BackgroundWorker, EnhancedAISystem, LifeEventDreamSystem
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
    }


def test_background_worker_persists_partial_stage_outcome():
    outcome = {
        "status": "partial",
        "failed_stages": ["life_event_dream"],
        "stages": {
            "life_event_dream": {"status": "failed", "error_type": "RuntimeError"},
            "dream_synthesis": {"status": "completed", "result_count": 1},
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
                    "private_text": "must not persist",
                },
                "dream_synthesis": {"status": "completed", "result_count": 1},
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
        "stages": {
            "life_event_dream": {"status": "failed", "error_type": "RuntimeError"},
            "dream_synthesis": {"status": "completed", "result_count": 1},
        },
    }
