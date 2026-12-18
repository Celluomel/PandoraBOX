from cognition.turn_context_evidence import audit_safe_turn_summary


def test_prior_assistant_claim_provenance_receipt_is_auditable_and_redacted():
    result = audit_safe_turn_summary({
        "type": "prior_assistant_claim_provenance_receipt",
        "status": "recorded",
        "source_turn_id": "turn-9",
        "claim_validation": "not_independently_assessed",
        "source_context_count": 2,
        "source_contexts_are_claim_evidence": False,
        "private_answer": "Mira left at 13:17",
    })

    assert result == {
        "type": "prior_assistant_claim_provenance_receipt",
        "quality": "present",
        "status": "recorded",
        "source_turn_id": "turn-9",
        "claim_validation": "not_independently_assessed",
        "source_context_count": 2,
        "source_contexts_are_claim_evidence": False,
    }
