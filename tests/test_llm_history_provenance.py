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


def test_cancelled_provider_stream_does_not_persist_partial_assistant_history():
    from managers.llm_manager import LLMManager

    class Provider:
        model = "test-model"

        def generate_with_history_stream(self, *_args, **_kwargs):
            yield "partial answer"
            yield " that never completed"

    manager = LLMManager(Provider())
    stream = manager.generate_stream("question")
    assert next(stream) == "partial answer"
    stream.close()

    assert manager.history == []
