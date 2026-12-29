from cognition.ai_system import PersonalityState
from cognition.persona_bridge import (
    PERSONALITY_EVIDENCE_INSTRUCTIONS,
    personality_evidence_prompt_block,
)


def test_personality_summary_labels_traits_as_modeled_tendencies():
    personality = PersonalityState(
        empathy=0.82,
        empathy_emotional=0.80,
        curiosity=0.66,
    )

    summary = personality.get_personality_summary()

    assert summary.startswith(
        "Modeled personality tendencies (not proof of subjective experience): "
    )
    assert "expressed emotional cues" in summary
    assert "strongly disposed to let others' expressed emotions shape your response" in summary
    assert "does not establish a felt or bodily experience" in summary
    assert "viscerally" not in summary
    assert "their distress affects you" not in summary


def test_emotional_empathy_descriptions_do_not_claim_subjective_feeling_at_default():
    summary = PersonalityState(empathy_emotional=0.50).get_personality_summary()

    assert "notice emotional cues" in summary
    assert "feel others' emotional states" not in summary
    assert "something you feel alongside the person" not in summary


def test_main_personality_prompt_block_distinguishes_disposition_from_feeling():
    block = personality_evidence_prompt_block(
        "Modeled personality tendencies: empathy and social engagement."
    )

    assert block.startswith("━━ YOUR PERSONALITY RIGHT NOW ━━")
    assert "empathy and social engagement" in block
    assert "Do not infer felt connection" in block
    assert "current affect channel or validated event-appraisal" in block
    assert "explicit relational evidence" in block
    assert "not establish subjective emotion, bodily sensation, attachment, or a felt bond" in block
    assert PERSONALITY_EVIDENCE_INSTRUCTIONS in block
