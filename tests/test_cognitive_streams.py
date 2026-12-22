"""Regression tests for pressure -> event bus -> cognitive reactions."""
import tempfile
import unittest
from pathlib import Path
import sys
from types import ModuleType
from types import SimpleNamespace as NS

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
