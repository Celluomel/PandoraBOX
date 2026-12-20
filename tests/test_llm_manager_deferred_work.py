import threading
import time

from managers.llm_manager import LLMManager


def _manager_for_idle_wait():
    manager = LLMManager.__new__(LLMManager)
    manager._provider_lock = threading.Lock()
    manager._provider_idle = threading.Event()
    manager._provider_idle.set()
    manager._chat_active = threading.Event()
    manager._chat_inactive = threading.Event()
    manager._chat_inactive.set()
    manager._background_cancel_lock = threading.Lock()
    manager._active_background_cancel_event = None
    return manager


def test_wait_for_background_idle_tracks_interactive_turn_reservation():
    manager = _manager_for_idle_wait()
    manager.begin_interactive_turn()
    result = []
    waiter = threading.Thread(
        target=lambda: result.append(manager.wait_for_background_idle(timeout=2.0)),
        daemon=True,
    )

    waiter.start()
    time.sleep(0.03)
    assert waiter.is_alive()
    manager.end_interactive_turn()
    waiter.join(timeout=1.0)

    assert not waiter.is_alive()
    assert result == [True]


def test_wait_for_background_idle_tracks_provider_lock_release():
    manager = _manager_for_idle_wait()
    assert manager._acquire_provider(blocking=False)
    result = []
    waiter = threading.Thread(
        target=lambda: result.append(manager.wait_for_background_idle(timeout=2.0)),
        daemon=True,
    )

    waiter.start()
    time.sleep(0.03)
    assert waiter.is_alive()
    manager._release_provider()
    waiter.join(timeout=1.0)

    assert not waiter.is_alive()
    assert result == [True]
