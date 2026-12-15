from cognition.persona_bridge import _dominant_thought_prompt_fragment


class _Selection:
    def to_prompt_block(self):
        return "focus=goal; score=0.92; runner_up=0.73; margin=0.19"


def test_current_focus_prompt_gets_subject_without_ranking_details():
    fragment = _dominant_thought_prompt_fragment(
        _Selection(),
        "  cognitive   harness  ",
        current_focus_query=True,
    )

    assert fragment == "Recorded current cognitive focus: cognitive harness."
    assert "score" not in fragment
    assert "runner_up" not in fragment
    assert "margin" not in fragment


def test_non_focus_prompt_keeps_the_existing_dominant_thought_context():
    fragment = _dominant_thought_prompt_fragment(
        _Selection(),
        "cognitive harness",
        current_focus_query=False,
    )

    assert fragment == "focus=goal; score=0.92; runner_up=0.73; margin=0.19"


def test_missing_focus_subject_does_not_invent_prompt_evidence():
    assert _dominant_thought_prompt_fragment(
        _Selection(),
        "   ",
        current_focus_query=True,
    ) == ""
