import json
import threading
from types import SimpleNamespace

import pytest

from cognition.autonomous_experimentation import (
    INCONCLUSIVE_DELTA,
    AutonomousExperimentationEngine,
    Experiment,
    ExperimentState,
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


def test_interaction_recording_cannot_mutate_an_evaluation_snapshot():
    engine, _ = _engine_with_belief()
    experiment = Experiment(
        id="race-test",
        metric="response_length",
        measurements=[10.0, 12.0, 14.0],
        interactions_run=3,
    )
    engine._lock = threading.RLock()
    engine._state = ExperimentState(active_experiment=experiment.__dict__.copy())
    engine._state.active_experiment["measurements"] = list(experiment.measurements)
    engine._save = lambda: None
    evaluating = threading.Event()
    resume = threading.Event()
    original_compute = engine._compute_outcome

    def blocked_compute(snapshot):
        evaluating.set()
        assert resume.wait(timeout=2)
        return original_compute(snapshot)

    engine._compute_outcome = blocked_compute
    worker = threading.Thread(target=engine._evaluate_active)
    worker.start()
    assert evaluating.wait(timeout=2)

    assert engine._state.active_experiment["outcome"] == "evaluating"
    engine.record_interaction("new user turn", "a longer response", context={})
    assert engine._state.active_experiment["interactions_run"] == 3
    assert engine._state.active_experiment["measurements"] == [10.0, 12.0, 14.0]

    resume.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert engine._state.active_experiment["outcome"] == "inconclusive"
    assert len(engine._state.experiment_log) == 1
    assert engine._state.experiment_log[0]["measurements"] == [10.0, 12.0, 14.0]


def test_load_restores_persistence_queue_and_recovers_interrupted_evaluation(tmp_path):
    path = tmp_path / "experiment-state.json"
    payload = {
        "active_experiment": {"id": "interrupted", "outcome": "evaluating"},
        "persistence_queue": [{
            "status": "pending",
            "evidence_status": "validated_randomized_controlled",
            "verify_measurements": [],
        }],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    engine = AutonomousExperimentationEngine.__new__(AutonomousExperimentationEngine)
    engine._path = path
    engine._state = ExperimentState()

    engine._load()

    assert engine._state.active_experiment["outcome"] == "pending"
    assert len(engine._state.persistence_queue) == 1
    assert engine._state.persistence_queue[0]["status"] == "pending"


def test_load_restores_global_interaction_counter_for_persistence_deadlines(tmp_path):
    path = tmp_path / "experiment-state.json"
    payload = {
        "interaction_count": 37,
        "persistence_queue": [{
            "status": "pending",
            "evidence_status": "validated_randomized_controlled",
            "metric": "response_length",
            "verify_measurements": [],
            "verify_at_count": 50,
            "confirmed_mean": 12.0,
            "hypothesis": "bounded test",
        }],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    engine = AutonomousExperimentationEngine.__new__(AutonomousExperimentationEngine)
    engine._path = path
    engine._state = ExperimentState()
    engine._lock = threading.RLock()
    engine._save = lambda: None

    engine._load()
    engine.record_interaction("user turn", "a short response", context={})

    assert engine._state.interaction_count == 38
    assert len(engine._state.persistence_queue[0]["verify_measurements"]) == 1
    assert engine._state.persistence_queue[0]["status"] == "pending"


def test_persistence_queue_updates_are_atomic_across_concurrent_turns():
    engine, _ = _engine_with_belief()
    queue_item = {
        "status": "pending",
        "evidence_status": "validated_randomized_controlled",
        "metric": "response_length",
        "verify_measurements": [1.0, 1.0, 1.0, 1.0],
        "verify_at_count": 50,
        "confirmed_mean": 10.0,
        "hypothesis": "bounded test",
        "hypothesis_belief": "curiosity",
    }
    engine._lock = threading.RLock()
    engine._state = ExperimentState(
        interaction_count=49,
        persistence_queue=[queue_item],
    )
    save_count = []
    belief_effects = []
    engine._save = lambda: save_count.append(True)
    engine._adjust_belief = lambda *args: belief_effects.append(args)

    workers = [
        threading.Thread(
            target=engine.record_interaction,
            args=("user turn", "x", {}),
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=2)
        assert not worker.is_alive()

    assert engine._state.interaction_count == 51
    assert queue_item["status"] == "observed_below_reference"
    assert len(queue_item["verify_measurements"]) == 5
    assert queue_item["followup_evidence_status"] == "observational_uncontrolled"
    assert belief_effects == []
    assert len(save_count) == 1


def test_no_persistence_queue_does_not_write_state_every_turn():
    engine, _ = _engine_with_belief()
    engine._lock = threading.RLock()
    engine._state = ExperimentState()
    saves = []
    engine._save = lambda: saves.append(True)

    engine.record_interaction("user turn", "response", {})

    assert engine._state.interaction_count == 1
    assert saves == []
