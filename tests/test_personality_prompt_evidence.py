import json

from cognition.ai_system import PersonalityState
from cognition.conversation_context import append_and_fit_final_system_scope
from cognition.persona_bridge import (
    PERSONALITY_EVIDENCE_INSTRUCTIONS,
    personality_evidence_prompt_block,
    personality_evidence_section_from_prompt,
    should_protect_personality_evidence,
)
from cognition.prompt_context_budget import fit_system_prompt_to_context
from cognition.self_concept import SelfConceptSystem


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
    assert "A stored self-concept belief, drive, or aspiration about connection records a modeled belief or direction" in block
    assert "not establish subjective emotion, bodily sensation, attachment, or a felt bond" in block
    assert PERSONALITY_EVIDENCE_INSTRUCTIONS in block


def test_uncertain_semantic_self_report_route_protects_personality_evidence():
    assert should_protect_personality_evidence({
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "self_report",
    })
    assert should_protect_personality_evidence(
        None, assistant_self_profile_query=True,
    )
    assert should_protect_personality_evidence(
        None, affect_self_report_query=True,
    )
    assert not should_protect_personality_evidence({
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "topic",
    })


def test_personality_evidence_survives_final_prompt_compaction():
    block = personality_evidence_prompt_block(
        "Modeled personality tendencies: curiosity and emotional empathy."
    )
    prompt = (
        "Identity and answer policy.\n"
        + ("early contextual material. " * 420)
        + "\n"
        + block
        + "\n━━ SELF-CONCEPT ━━\n"
        + ("late contextual material. " * 420)
    )
    ordinary_fitted, ordinary_receipt = fit_system_prompt_to_context(
        prompt,
        "What do you like about your personality, and why?",
        context_tokens=4096,
        output_tokens=512,
    )
    assert ordinary_receipt["status"] == "compacted"
    assert block not in ordinary_fitted

    protected_fitted, protected_receipt = fit_system_prompt_to_context(
        prompt,
        "What do you like about your personality, and why?",
        context_tokens=4096,
        output_tokens=512,
        protected_tail=block,
    )
    assert protected_receipt["protected_tail_preserved"] is True
    assert protected_fitted.endswith(block)
    assert personality_evidence_section_from_prompt(protected_fitted) == block

    final_prompt, final_receipt = append_and_fit_final_system_scope(
        protected_fitted,
        "The current user request controls this turn.",
        "What do you like about your personality, and why?",
        context_tokens=4096,
        output_tokens=512,
        protected_tail=block,
    )
    assert final_receipt["protected_tail_preserved"] is True
    assert block in final_prompt


def test_personality_bootstrap_migrates_only_inferred_empathy_statement(tmp_path):
    path = tmp_path / "self_concept.json"
    path.write_text(
        json.dumps({
            "beliefs": {
                "empathetic": {
                    "name": "empathetic",
                    "statement": "I care deeply about how others feel",
                    "confidence": 0.384,
                    "source": "inferred",
                },
                "user_empathy": {
                    "name": "user_empathy",
                    "statement": "I care deeply about how others feel",
                    "confidence": 0.8,
                    "source": "expressed",
                },
            }
        }),
        encoding="utf-8",
    )
    concept = SelfConceptSystem(path=str(path))

    concept.bootstrap_from_personality(PersonalityState(empathy_emotional=0.60))

    assert concept._beliefs["empathetic"].statement == (
        "I attend to others' expressed emotional cues and adapt my responses when useful"
    )
    assert concept._beliefs["empathetic"].source == "inferred"
    assert concept._beliefs["user_empathy"].statement == "I care deeply about how others feel"
    assert concept._beliefs["user_empathy"].source == "expressed"
