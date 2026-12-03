from cognition.dominant_thought_selector import (
    DominantThoughtSelector,
    SelectorContext,
)
from cognition.thought_thread_engine import ThoughtThread, ThoughtThreadStatus


def _thread(index, *, status=ThoughtThreadStatus.ACTIVE, priority=0.5, risk=0.0):
    return ThoughtThread(
        id=f"thread-{index}",
        topic=f"topic-{index}",
        goal="test selection lifecycle",
        current_state={"goal_priority": priority},
        curiosity=0.3,
        energy_cost=10.0,
        safety_risk=risk,
        status=status,
    )


def _context(threads):
    return SelectorContext(
        threads=threads,
        pressures={"goal": 0.4},
        curiosity_level=0.3,
        energy=80.0,
    )


def test_selection_leaves_only_the_current_dominant_engaged():
    threads = [_thread(i) for i in range(5)]
    previously_engaged = _thread(5, status=ThoughtThreadStatus.ENGAGED)
    threads.append(previously_engaged)

    result = DominantThoughtSelector().select(_context(threads))

    assert result.dominant is threads[0]
    assert [thread for thread in threads if thread.status == ThoughtThreadStatus.ENGAGED] == [
        result.dominant
    ]
    assert previously_engaged.status == ThoughtThreadStatus.ACTIVE


def test_no_eligible_thread_clears_previous_engagement():
    previously_engaged = _thread(
        1, status=ThoughtThreadStatus.ENGAGED, risk=0.95,
    )

    result = DominantThoughtSelector().select(_context([previously_engaged]))

    assert result.dominant is None
    assert previously_engaged.status == ThoughtThreadStatus.ACTIVE


def test_below_threshold_result_clears_previous_engagement():
    previously_engaged = _thread(
        1, status=ThoughtThreadStatus.ENGAGED, priority=0.0,
    )
    previously_engaged.curiosity = 0.0
    previously_engaged.energy_cost = 80.0

    result = DominantThoughtSelector().select(_context([previously_engaged]))

    assert result.dominant is None
    assert previously_engaged.status == ThoughtThreadStatus.ACTIVE
