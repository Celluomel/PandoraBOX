from types import SimpleNamespace

import pytest

from cognition.autonomous_experimentation import (
    INCONCLUSIVE_DELTA,
    AutonomousExperimentationEngine,
    Experiment,
)


def _engine_with_belief():
    belief = SimpleNamespace(
        confidence=0.6,
        affirmations=2,
        violations=1,
        last_tested=123.0,
    )
    engine = AutonomousExperimentationEngine.__new__(AutonomousExperimentationEngine)
    engine._o = SimpleNamespace(ai_system=SimpleNamespace(
        self_concept=SimpleNamespace(_beliefs={"curiosity": belief}),
        memory_system=None,
    ), workspace=None)
    return engine, belief


def test_inconclusive_experiment_does_not_weaken_or_test_a_belief():
    engine, belief = _engine_with_belief()
    experiment = Experiment(
        hypothesis="curiosity claim",
        hypothesis_belief="curiosity",
        outcome="inconclusive",
        confidence_delta=-0.02,  # legacy persisted outcomes must also be neutral
    )

    engine._apply_experiment_result(experiment)

    assert INCONCLUSIVE_DELTA == 0.0
    assert belief.confidence == 0.6
    assert belief.affirmations == 2
    assert belief.violations == 1
    assert belief.last_tested == 123.0


@pytest.mark.parametrize(
    ("outcome", "delta", "affirmations", "violations"),
    [
        ("confirmed", 0.08, 3, 1),
        ("disconfirmed", -0.05, 2, 2),
    ],
)
def test_conclusive_experiments_still_update_the_matching_belief(
    outcome, delta, affirmations, violations,
):
    engine, belief = _engine_with_belief()

    engine._apply_experiment_result(Experiment(
        hypothesis="curiosity claim",
        hypothesis_belief="curiosity",
        outcome=outcome,
        confidence_delta=delta,
    ))

    assert belief.confidence == pytest.approx(0.6 + delta)
    assert belief.affirmations == affirmations
    assert belief.violations == violations
    assert belief.last_tested > 123.0


def test_insufficient_measurements_are_inconclusive_without_confidence_delta():
    engine = AutonomousExperimentationEngine.__new__(AutonomousExperimentationEngine)

    outcome, delta = engine._compute_outcome(Experiment(
        measurements=[190.0, 200.0],
        baseline=180.0,
        target_value=1.0,
    ))

    assert (outcome, delta) == ("inconclusive", 0.0)
