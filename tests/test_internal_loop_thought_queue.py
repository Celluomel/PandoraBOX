"""The chat path must not wait on a full cognitive slow-cycle lock."""

from __future__ import annotations

import threading

from core.internal_loop import InternalThoughtLoop


def _bare_loop() -> InternalThoughtLoop:
    loop = object.__new__(InternalThoughtLoop)
    loop._pending_thoughts = []
    loop._pending_thoughts_lock = threading.Lock()
    loop._lock = threading.Lock()
    return loop


def test_prompt_queue_is_independent_from_slow_cycle_lock() -> None:
    loop = _bare_loop()
    loop._lock.acquire()
    try:
        loop._queue_thought("background thought")
        assert loop.pop_pending_thoughts() == ["background thought"]
    finally:
        loop._lock.release()


def test_pending_thought_queue_keeps_deduplication_and_bound() -> None:
    loop = _bare_loop()
    loop._queue_thought("same")
    loop._queue_thought("same")
    for index in range(12):
        loop._queue_thought(f"thought-{index}")

    pending = loop.pop_pending_thoughts()
    assert len(pending) == 10
    assert pending[0] == "thought-2"
    assert pending[-1] == "thought-11"
    assert loop.pop_pending_thoughts() == []
