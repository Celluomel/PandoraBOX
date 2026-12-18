from managers.llm_manager import _provider_history_projection


def test_provider_history_excludes_persisted_audit_metadata():
    history = [
        {"role": "user", "content": "What happened?", "private": "ignored"},
        {
            "role": "assistant",
            "content": "I recall an event.",
            "cognitive_turn_id": "turn-7",
            "claim_provenance": {
                "claim_validation": "not_independently_assessed",
                "source_contexts": {"retrieved_memory": "not_included"},
            },
        },
        {"role": "tool", "content": "tool output"},
    ]

    assert _provider_history_projection(history) == [
        {"role": "user", "content": "What happened?"},
        {"role": "assistant", "content": "I recall an event."},
    ]
