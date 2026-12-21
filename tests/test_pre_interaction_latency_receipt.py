import threading
from types import SimpleNamespace
from unittest.mock import Mock

from cognition.cognitive_organism import CognitiveOrganism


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
