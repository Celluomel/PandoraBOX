from types import SimpleNamespace
from unittest.mock import Mock

from cognition.ai_system import BackgroundWorker


def _worker(changes):
    worker = BackgroundWorker.__new__(BackgroundWorker)
    personality = SimpleNamespace(empathy=0.51)
    engine = SimpleNamespace(
        evolve=Mock(return_value=changes),
        _cycles=12,
    )
    emotional_state = SimpleNamespace(recalibrate_baselines=Mock())
    worker.ai_system = SimpleNamespace(
        evolution_engine=engine,
        personality=personality,
        emotional_state=emotional_state,
        persistence=SimpleNamespace(log_personality_change=Mock()),
    )
    return worker


def test_no_personality_change_does_not_recalibrate_affect_baselines():
    worker = _worker({})

    worker._run_evolution()

    worker.ai_system.emotional_state.recalibrate_baselines.assert_not_called()
    worker.ai_system.persistence.log_personality_change.assert_not_called()


def test_personality_change_recalibrates_once_with_evolution_receipt_id():
    worker = _worker({"empathy": 0.01})

    worker._run_evolution()

    worker.ai_system.emotional_state.recalibrate_baselines.assert_called_once_with(
        worker.ai_system.personality,
        source_event_id="personality_evolution:12",
    )
    worker.ai_system.persistence.log_personality_change.assert_called_once_with(
        "empathy", 0.50, 0.51, "evolution (delta=+0.0100)",
    )
