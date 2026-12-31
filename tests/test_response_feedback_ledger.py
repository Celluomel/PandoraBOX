import time

from core.response_feedback_ledger import DeliveredResponseLedger, canonical_visible_response


def test_feedback_claim_requires_exact_visible_delivered_response():
    ledger = DeliveredResponseLedger()
    assert ledger.register("ui-message-1", "fred", "turn-1", "Hello Fred.")

    assert ledger.claim("ui-message-1", "fred", "Hello Fred.") == (
        True, "claimed", "turn-1"
    )
    ledger.finish("ui-message-1", "fred", consumed=True)

    assert ledger.claim("ui-message-1", "fred", "Hello Fred.") == (
        False, "feedback_already_recorded", "turn-1"
    )
    assert ledger.claim("ui-message-1", "fred", "Different response") == (
        False, "feedback_already_recorded", "turn-1"
    )


def test_feedback_is_scoped_to_user_and_releases_failed_claim():
    ledger = DeliveredResponseLedger()
    ledger.register("ui-message-2", "fred", "turn-2", "A precise answer.")

    assert ledger.claim("ui-message-2", "other-user", "A precise answer.") == (
        False, "response_not_found_or_expired", ""
    )
    assert ledger.claim("ui-message-2", "fred", "Edited answer") == (
        False, "response_text_does_not_match_delivery", "turn-2"
    )
    assert ledger.claim("ui-message-2", "fred", "A precise answer.")[0]
    ledger.finish("ui-message-2", "fred", consumed=False)
    assert ledger.claim("ui-message-2", "fred", "A precise answer.")[0]


def test_feedback_target_expires_and_duplicate_registration_is_rejected():
    ledger = DeliveredResponseLedger(ttl_seconds=60)
    assert ledger.register("ui-message-3", "fred", "turn-3", "Answer")
    assert not ledger.register("ui-message-3", "fred", "turn-4", "Another answer")
    ledger._targets[("fred", "ui-message-3")].expires_at = time.time() - 1
    assert ledger.claim("ui-message-3", "fred", "Answer") == (
        False, "response_not_found_or_expired", ""
    )


def test_feedback_identity_survives_restart_without_persisting_response_text(tmp_path):
    path = tmp_path / "delivered_feedback.json"
    ledger = DeliveredResponseLedger(persistence_path=path)
    assert ledger.register("ui-message-4", "fred", "turn-4", "Delivered answer.")
    stored = path.read_text(encoding="utf-8")
    assert "Delivered answer." not in stored

    restarted = DeliveredResponseLedger(persistence_path=path)
    assert restarted.claim("ui-message-4", "fred", "Delivered answer.") == (
        True, "claimed", "turn-4"
    )
    restarted.finish("ui-message-4", "fred", consumed=True)
    after_second_restart = DeliveredResponseLedger(persistence_path=path)
    assert after_second_restart.claim(
        "ui-message-4", "fred", "Delivered answer."
    ) == (False, "feedback_already_recorded", "turn-4")


def test_interrupted_in_progress_feedback_fails_closed_after_restart(tmp_path):
    path = tmp_path / "delivered_feedback.json"
    ledger = DeliveredResponseLedger(persistence_path=path)
    assert ledger.register("ui-message-5", "fred", "turn-5", "One rating only.")
    assert ledger.claim("ui-message-5", "fred", "One rating only.") == (
        True, "claimed", "turn-5"
    )

    # Simulate a process crash after claim persistence but before the caller can
    # persist whether all cognitive effects completed.
    restarted = DeliveredResponseLedger(persistence_path=path)
    assert restarted.claim("ui-message-5", "fred", "One rating only.") == (
        False, "feedback_already_recorded", "turn-5"
    )


def test_canonical_response_matches_frontend_hidden_reasoning_cleanup():
    assert canonical_visible_response(r"\<think>private trace</think>Answer.") == "Answer."
    assert canonical_visible_response("Same answer.Same answer.") == "Same answer."
