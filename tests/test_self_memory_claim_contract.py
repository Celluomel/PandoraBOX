from cognition.persona_bridge import _build_self_model_block


def _prompt(memory_count=12, session_visuals=0):
    return _build_self_model_block(
        interaction_count=3,
        life_stage="developing",
        age=1.0,
        memory_count=memory_count,
        latest_thought=None,
        observatory={},
        pressures={},
        capabilities={},
        aspirations=[],
        session_visuals=session_visuals,
    )


def test_memory_store_count_does_not_claim_historical_recall_without_retrieval():
    prompt = _prompt()

    assert "only a store-size count" in prompt
    assert "does not show that a record" in prompt
    assert "matching source in the current retrieved-memory context" in prompt
    assert "You genuinely remember past conversations" not in prompt
    assert "via FAISS vector search" not in prompt


def test_session_visual_count_does_not_claim_persistent_retrievability():
    prompt = _prompt(session_visuals=2)

    assert "This process has analyzed 2 visual scene(s)" in prompt
    assert "does not establish that a scene description was persisted" in prompt
    assert "say YES" not in prompt
