import threading
import time
from unittest.mock import Mock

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


def test_background_inference_can_wait_bounded_for_interactive_turn_to_finish():
    manager = LLMManager.__new__(LLMManager)
    manager.text_model = "test-model"
    manager.provider = Mock()
    manager.provider.generate_background_result.return_value = {
        "text": "{}", "status": "ok",
    }
    manager._chat_active = threading.Event()
    manager._provider_lock = threading.Lock()
    manager._provider_idle = threading.Event()
    manager._provider_idle.set()
    manager._chat_inactive = threading.Event()
    manager._chat_inactive.set()
    manager._background_cancel_lock = threading.Lock()
    manager._active_background_cancel_event = None
    manager.wait_for_background_idle = Mock(return_value=True)
    manager._acquire_provider = Mock(return_value=True)
    manager._release_provider = Mock()

    result = manager.generate_bare_result(
        "dream", _background_idle_wait_seconds=1.5,
    )

    assert result["status"] == "ok"
    manager.wait_for_background_idle.assert_called_once_with(timeout=1.5)
    manager.provider.generate_background_result.assert_called_once()
    manager._acquire_provider.assert_called_once_with(blocking=False)
    manager._release_provider.assert_called_once_with()


def test_background_idle_wait_timeout_defers_without_calling_provider():
    manager = LLMManager.__new__(LLMManager)
    manager.text_model = "test-model"
    manager.provider = Mock()
    manager._chat_active = threading.Event()
    manager._chat_active.set()
    manager.wait_for_background_idle = Mock(return_value=False)

    result = manager.generate_bare_result(
        "dream", _background_idle_wait_seconds=50,
    )

    assert result == {
        "text": "",
        "status": "deferred",
        "reason": "interactive turn active",
        "provider_call_count": 0,
    }
    manager.wait_for_background_idle.assert_called_once_with(timeout=30.0)
    manager.provider.generate_background_result.assert_not_called()
