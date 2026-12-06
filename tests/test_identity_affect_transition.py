import threading

from cognition.cognitive_organism import CognitiveOrganism


def _organism(previous):
    organism = CognitiveOrganism.__new__(CognitiveOrganism)
    organism._identity_coherence_lock = threading.Lock()
    organism._last_identity_coherence = previous
    return organism


def test_identity_affirmation_emits_once_while_coherence_stays_high():
    organism = _organism(0.84)

    assert organism._observe_identity_coherence(0.87) is False
    assert organism._observe_identity_coherence(0.91) is False
    assert organism._observe_identity_coherence(0.86) is False


def test_identity_affirmation_emits_on_transition_and_recovery():
    organism = _organism(0.79)

    assert organism._observe_identity_coherence(0.81) is True
    assert organism._observe_identity_coherence(0.84) is False
    assert organism._observe_identity_coherence(0.80) is False
    assert organism._observe_identity_coherence(0.82) is True


def test_first_measured_high_coherence_is_a_single_transition():
    organism = _organism(None)

    assert organism._observe_identity_coherence(0.90) is True
    assert organism._observe_identity_coherence(0.90) is False


def test_non_finite_coherence_does_not_change_transition_state():
    organism = _organism(0.75)

    assert organism._observe_identity_coherence(float("nan")) is False
    assert organism._observe_identity_coherence(0.82) is True
