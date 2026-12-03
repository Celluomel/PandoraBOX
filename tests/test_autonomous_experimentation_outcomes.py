from types import SimpleNamespace

import pytest

from cognition.autonomous_experimentation import (
    INCONCLUSIVE_DELTA,
    AutonomousExperimentationEngine,
    Experiment,
)
from cognition.cognitive_immune_system import CognitiveImmuneSystem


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
    "outcome", ["confirmed", "disconfirmed"],
)
def test_uncontrolled_outcome_labels_do_not_update_a_belief(outcome):
    engine, belief = _engine_with_belief()

    engine._apply_experiment_result(Experiment(
        hypothesis="curiosity claim",
        hypothesis_belief="curiosity",
        outcome=outcome,
            confidence_delta=0.08 if outcome == "confirmed" else -0.05,
    ))

    assert belief.confidence == 0.6
    assert belief.affirmations == 2
    assert belief.violations == 1
    assert belief.last_tested == 123.0


def test_sufficient_before_after_data_remains_observational():
    engine = AutonomousExperimentationEngine.__new__(AutonomousExperimentationEngine)
    experiment = Experiment(
        measurements=[220.0, 225.0, 230.0],
        baseline=180.0,
        target_value=1.0,
    )

    outcome, delta = engine._compute_outcome(experiment)

    assert outcome == "inconclusive"
    assert delta == 0.0
    assert experiment.observed_effect == pytest.approx((225.0 - 180.0) / 180.0)
    assert experiment.evidence_status == "uncontrolled_before_after"
    assert experiment.outcome_reason == "uncontrolled_baseline_cannot_support_causal_claim"


@pytest.mark.parametrize(
    ("outcome", "delta", "affirmations", "violations"),
    [
        ("confirmed", 0.08, 3, 1),
        ("disconfirmed", -0.05, 2, 2),
    ],
)
def test_only_validated_controlled_evidence_updates_beliefs(
    outcome, delta, affirmations, violations,
):
    engine, belief = _engine_with_belief()
    experiment = Experiment(
        hypothesis="controlled claim",
        hypothesis_belief="curiosity",
        evidence_status="validated_randomized_controlled",
        outcome=outcome,
        confidence_delta=delta,
    )

    engine._apply_experiment_result(experiment)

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


def test_immune_confirmation_rate_ignores_legacy_uncontrolled_outcomes():
    engine = CognitiveImmuneSystem.__new__(CognitiveImmuneSystem)
    engine._organism = SimpleNamespace(_loop=SimpleNamespace(
        _auto_experiment=SimpleNamespace(_state=SimpleNamespace(experiment_log=[
            {"outcome": "confirmed"},
            {"outcome": "confirmed", "evidence_status": "uncontrolled_before_after"},
        ]))
    ))

    assert engine._measure_experiment_confirmation_rate() is None
