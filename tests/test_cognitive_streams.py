"""Regression tests for pressure -> event bus -> cognitive reactions."""
import os
import tempfile
import unittest
from pathlib import Path
from contextlib import nullcontext
import sys
from types import ModuleType
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

# Import the two lightweight modules without executing cognition/__init__.py,
# which eagerly imports optional numerical runtime dependencies.
ROOT = Path(__file__).resolve().parents[1]
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", package)
core_package = ModuleType("core")
core_package.__path__ = [str(ROOT / "core")]
sys.modules.setdefault("core", core_package)

from core.cognitive_event_bus import (
    CognitiveEventBus,
    CURIOSITY_PEAKED,
    DRIVE_SATISFIED,
    TENSION_RELEASED,
    wire_cognitive_bus,
)
from cognition.pressure_system import CRITICAL_THRESHOLD, PressureSystem
from core.sleep_cycle import Phase, SleepCycleManager


class _Curiosity:
    def __init__(self):
        self.calls = []

    def stimulate(self, *args, **kwargs):
        self.calls.append((args, kwargs))


class _Workspace:
    def __init__(self):
        self.events = []

    def broadcast(self, **payload):
        self.events.append(payload)


class CognitiveStreamTests(unittest.TestCase):
    def test_entering_dream_phase_queues_and_runs_one_dream_task(self):
        now = 10_000.0
        worker = NS(_run_task=Mock(return_value=True))
        pressure = NS(
            pressure=lambda _name: 0.0,
            record_rest_cycle=Mock(),
            satiate=Mock(),
        )
        organism = NS(
            energy=NS(level=lambda: 80.0),
            pressure=pressure,
            ai_system=NS(background_worker=worker),
        )
        with tempfile.TemporaryDirectory() as folder:
            manager = SleepCycleManager(
                organism, str(Path(folder) / "sleep.json")
            )
            manager._state.phase = Phase.SLEEP.value
            manager._state.phase_entered_at = now - 301.0
            manager._state.last_user_activity = now - 901.0

            with patch("core.sleep_cycle.time.time", return_value=now):
                self.assertEqual(manager.tick(), Phase.DREAM)
                self.assertEqual(manager.summary()["dream_task_status"], "queued")
                with patch(
                    "core.llm_scheduler.llm_scheduler.is_busy", return_value=False
                ), patch(
                    "core.llm_scheduler.llm_scheduler.sync_slot",
                    return_value=nullcontext(True),
                ):
                    self.assertEqual(manager.run_pending(), ["dream_cycle"])

                self.assertEqual(manager.summary()["dream_task_status"], "queued")
                manager.record_dream_task_status("running")
                manager.record_dream_task_status("completed", 3)
                self.assertEqual(manager.summary()["dream_task_status"], "completed")
                self.assertEqual(manager.summary()["dream_task_result_count"], 3)
                self.assertEqual(manager.run_pending(), [])
                manager.tick()

        worker._run_task.assert_called_once_with("dream_cycle")

    def test_dream_phase_persists_until_duration_or_critical_vitality(self):
        now = 20_000.0
        worker = NS(_run_task=Mock(return_value=True))
        pressure = NS(
            pressure=lambda _name: 0.0,
            record_rest_cycle=Mock(),
            satiate=Mock(),
        )
        organism = NS(
            energy=NS(level=lambda: 80.0),
            pressure=pressure,
            ai_system=NS(background_worker=worker),
        )
        with tempfile.TemporaryDirectory() as folder:
            manager = SleepCycleManager(
                organism, str(Path(folder) / "sleep.json")
            )
            manager._state.phase = Phase.DREAM.value
            manager._state.phase_entered_at = now - 500.0
            manager._state.dream_started_at = now - 500.0
            manager._state.last_user_activity = now - 900.0
            with patch("core.sleep_cycle.time.time", return_value=now):
                self.assertEqual(manager.tick(), Phase.DREAM)

            pressure.pressure = lambda _name: 0.9
            with patch("core.sleep_cycle.time.time", return_value=now + 1):
                self.assertEqual(manager.tick(), Phase.SLEEP)

            pressure.pressure = lambda _name: 0.0
            manager._state.phase = Phase.DREAM.value
            manager._state.phase_entered_at = now
            manager._state.dream_started_at = now
            with patch("core.sleep_cycle.time.time", return_value=now + 600.0):
                self.assertEqual(manager.tick(), Phase.IDLE)

    def test_restarted_dream_phase_requeues_a_lost_pending_task(self):
        now = 30_000.0
        worker = NS(_run_task=Mock(return_value=True))
        pressure = NS(
            pressure=lambda _name: 0.0,
            record_rest_cycle=Mock(),
            satiate=Mock(),
        )
        organism = NS(
            energy=NS(level=lambda: 80.0),
            pressure=pressure,
            ai_system=NS(background_worker=worker),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sleep.json"
            path.write_text(
                '{"phase":"dream","phase_entered_at":29900.0,'
                '"last_user_activity":28000.0,"dream_started_at":29900.0,'
                '"last_dream_task_phase_entered_at":29900.0,'
                '"last_dream_task_status":"queued"}',
                encoding="utf-8",
            )
            with patch("core.sleep_cycle.time.time", return_value=now):
                manager = SleepCycleManager(organism, str(path))
                self.assertEqual(manager.tick(), Phase.DREAM)
                self.assertEqual(manager._state.dream_started_at, now)
                self.assertEqual(manager.summary()["dream_task_status"], "queued")
                with patch(
                    "core.llm_scheduler.llm_scheduler.is_busy", return_value=False
                ), patch(
                    "core.llm_scheduler.llm_scheduler.sync_slot",
                    return_value=nullcontext(True),
                ):
                    self.assertEqual(manager.run_pending(), ["dream_cycle"])
                with patch(
                    "core.sleep_cycle.time.time", return_value=now + 500.0
                ):
                    self.assertEqual(manager.tick(), Phase.DREAM)
                with patch(
                    "core.sleep_cycle.time.time", return_value=now + 700.0
                ):
                    self.assertEqual(manager.tick(), Phase.IDLE)

        worker._run_task.assert_called_once_with("dream_cycle")

    def test_restarted_expired_dream_rebases_before_retrying_old_failed_task(self):
        now = 40_000.0
        worker = NS(_run_task=Mock(return_value=True))
        pressure = NS(
            pressure=lambda _name: 0.0,
            record_rest_cycle=Mock(),
            satiate=Mock(),
        )
        organism = NS(
            energy=NS(level=lambda: 80.0),
            pressure=pressure,
            ai_system=NS(background_worker=worker),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sleep.json"
            path.write_text(
                '{"phase":"dream","phase_entered_at":1000.0,'
                '"last_user_activity":0.0,"dream_started_at":1000.0,'
                '"last_dream_task_phase_entered_at":1000.0,'
                '"last_dream_task_status":"failed",'
                '"last_dream_task_process_id":1}',
                encoding="utf-8",
            )
            with patch("core.sleep_cycle.time.time", return_value=now):
                manager = SleepCycleManager(organism, str(path))
                self.assertEqual(manager._state.dream_started_at, now)
                self.assertEqual(manager.tick(), Phase.DREAM)
                self.assertEqual(manager.summary()["dream_task_status"], "queued")
                with patch(
                    "core.llm_scheduler.llm_scheduler.is_busy", return_value=False
                ), patch(
                    "core.llm_scheduler.llm_scheduler.sync_slot",
                    return_value=nullcontext(True),
                ):
                    self.assertEqual(manager.run_pending(), ["dream_cycle"])

        worker._run_task.assert_called_once_with("dream_cycle")

    def test_terminal_dream_failure_is_not_requeued_each_slow_tick(self):
        now = 50_000.0
        worker = NS(_run_task=Mock(return_value=True))
        pressure = NS(
            pressure=lambda _name: 0.0,
            record_rest_cycle=Mock(),
            satiate=Mock(),
        )
        organism = NS(
            energy=NS(level=lambda: 80.0),
            pressure=pressure,
            ai_system=NS(background_worker=worker),
        )
        with tempfile.TemporaryDirectory() as folder:
            manager = SleepCycleManager(
                organism, str(Path(folder) / "sleep.json")
            )
            manager._state.phase = Phase.DREAM.value
            manager._state.phase_entered_at = now
            manager._state.dream_started_at = now
            manager._state.last_dream_task_phase_entered_at = now
            manager._state.last_dream_task_process_id = os.getpid()
            manager._state.last_dream_task_status = "failed"
            with patch("core.sleep_cycle.time.time", return_value=now + 1):
                self.assertEqual(manager.tick(), Phase.DREAM)
            self.assertEqual(manager.summary()["dream_task_status"], "failed")
            self.assertEqual(manager.summary()["queued_tasks"], [])
        worker._run_task.assert_not_called()

    def test_sleep_phase_satiation_records_internal_transition_context(self):
        class Pressure:
            def __init__(self):
                self.calls = []

            def satiate(self, *args, **kwargs):
                self.calls.append((args, kwargs))

        with tempfile.TemporaryDirectory() as folder:
            pressure = Pressure()
            manager = SleepCycleManager(
                NS(pressure=pressure), str(Path(folder) / "sleep.json")
            )
            manager._state.phase = Phase.IDLE.value
            manager._transition_to(Phase.SLEEP)

        self.assertEqual(len(pressure.calls), 1)
        args, kwargs = pressure.calls[0]
        self.assertEqual(args, ("vitality", 0.20))
        self.assertEqual(kwargs["cycle_id"], "sleep:1")
        self.assertEqual(kwargs["cause_context"], {
            "origin": "sleep_phase_transition",
            "phase_from": "idle",
            "phase_to": "sleep",
        })

    def test_critical_pressure_reaches_curiosity_and_workspace(self):
        curiosity = _Curiosity()
        workspace = _Workspace()
        bus = CognitiveEventBus()
        organism = NS(event_bus=bus, curiosity=curiosity, workspace=workspace)
        wire_cognitive_bus(organism, bus)

        with tempfile.TemporaryDirectory() as folder:
            pressure = PressureSystem(organism, str(Path(folder) / "pressure.json"))
            pressure.reservoirs["epistemic"].level = CRITICAL_THRESHOLD
            pressure._emit_critical_events(cycle_id=41)

        events = bus.recent(10)
        curiosity_events = [e for e in events if e.event_type == CURIOSITY_PEAKED]
        self.assertTrue(curiosity_events)
        self.assertEqual(curiosity_events[0].payload["cycle_id"], "41")
        self.assertTrue(curiosity.calls)
        self.assertTrue(any(e["source"] == "event_bus.curiosity_peak"
                            for e in workspace.events))

    def test_satiation_emits_satisfaction_and_release(self):
        bus = CognitiveEventBus()
        workspace = _Workspace()
        organism = NS(event_bus=bus, workspace=workspace)
        wire_cognitive_bus(organism, bus)

        with tempfile.TemporaryDirectory() as folder:
            pressure = PressureSystem(organism, str(Path(folder) / "pressure.json"))
            before = pressure.reservoirs["social"].level
            after = pressure.satiate("social", 0.10)

        self.assertLess(after, before)
        event_types = [event.event_type for event in bus.recent(10)]
        self.assertIn(DRIVE_SATISFIED, event_types)
        self.assertIn(TENSION_RELEASED, event_types)
        self.assertTrue(any(e["source"] == "event_bus.recovery"
                            for e in workspace.events))

    def test_satiation_preserves_turn_and_cycle_causality(self):
        bus = CognitiveEventBus()
        organism = NS(event_bus=bus, workspace=_Workspace())
        wire_cognitive_bus(organism, bus)

        with tempfile.TemporaryDirectory() as folder:
            pressure = PressureSystem(organism, str(Path(folder) / "pressure.json"))
            pressure.satiate(
                "social", 0.10, turn_id="turn-causal-1", cycle_id=42
            )

        events = bus.recent(10)
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(event.payload["turn_id"], "turn-causal-1")
            self.assertEqual(event.payload["cycle_id"], "42")

        receipts = [
            event for event in bus.recent(10)
            if event.event_type in (DRIVE_SATISFIED, TENSION_RELEASED)
        ]
        self.assertEqual({event.event_type for event in receipts}, {
            DRIVE_SATISFIED, TENSION_RELEASED,
        })


if __name__ == "__main__":
    unittest.main()
