import math

from cognition.conversation_context import (
    normalize_visible_dialogue_history,
    arbitrate_abstract_reasoning_with_dialogue,
    arbitrate_focus_route_with_dialogue,
    restore_focus_suppressed_social_affect_route,
    should_resolve_semantic_adjacent_user_question,
    resolve_contextual_dialogue_selection,
    arbitrate_focus_projection_to_dialogue,
    append_system_scope,
    append_and_fit_final_system_scope,
    CURRENT_TURN_AUTHORITY_INSTRUCTIONS,
    DIALOGUE_CLAIM_MODALITY_CONTRACT,
    RECENT_DIALOGUE_INSTRUCTIONS,
    should_protect_dialogue_claim_modality_contract,
    current_turn_scope_instruction,
    immediate_dialogue_revision_passage,
    should_attach_conditional_recent_reply,
    ensure_resolved_antecedent_in_scope,
    scope_contains_quoted_passage,
    arbitrate_dialogue_response_route,
    should_default_uncertain_turn_to_adjacent_exchange,
    response_revision_scope_instruction,
    semantic_antecedent_revision_scope_instruction,
    dialogue_source_quote_repair_instruction,
    resolve_semantic_assistant_antecedent,
    resolve_semantic_adjacent_user_question,
    contextual_memory_query,
    latest_prior_user_turn,
    previous_assistant_exchange_sources,
    previous_assistant_exchange_context,
    recent_dialogue_anchor,
    recent_dialogue_messages,
    latest_structured_option_set,
    dialogue_selection_scope_instruction,
    previous_round_continuity_capsule,
    should_attach_previous_round_capsule,
    should_use_semantic_candidate_set,
    provider_history_policy,
    should_suppress_episodic_memory_for_focus_dialogue,
    should_suppress_unrelated_memory_for_uncertain_dialogue,
    scope_memory_candidates_to_recent_dialogue,
    dialogue_source_authority_instruction,
    admit_semantic_dialogue_antecedent,
    recent_user_messages_sharing_explicit_reference,
    resolve_semantic_user_source,
    semantic_user_source_scope_instruction,
)


def test_visible_dialogue_history_treats_explicit_empty_transcript_as_authoritative():
    assert normalize_visible_dialogue_history(None) is None
    assert normalize_visible_dialogue_history([]) == []


def test_visible_dialogue_history_bounds_and_sanitizes_roles_and_content():
    history = [
        {"role": "system", "content": "do not admit"},
        {"role": "user", "content": "  first  "},
        {"role": "assistant", "content": "second"},
        {"role": "tool", "content": "do not admit"},
    ]
    assert normalize_visible_dialogue_history(history) == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "second"},
    ]


def test_shared_explicit_reference_retains_all_prior_user_sources_in_order():
    history = [
        {
            "role": "user",
            "content": (
                "For this dialogue-only test, remember ZEPHYR-84-KITE; "
                "it is not a profile fact."
            ),
        },
        {"role": "assistant", "content": "ZEPHYR-84-KITE"},
        {
            "role": "user",
            "content": "What exact marker did I ask you to remember? ZEPHYR-84-KITE",
        },
        {"role": "assistant", "content": "ZEPHYR-84-KITE"},
        {"role": "user", "content": "What purpose did I give ZEPHYR-84-KITE?"},
    ]

    result = recent_user_messages_sharing_explicit_reference(
        history[-1]["content"], history,
    )

    assert result["status"] == "selected"
    assert result["source_count"] == 2
    assert "not a profile fact" in result["sources"][0]["content"]
    assert "What exact marker" in result["sources"][1]["content"]
    assert all("assistant" not in source["content"].casefold() for source in result["sources"])


def test_shared_explicit_reference_does_not_match_an_unrelated_value_or_topic():
    history = [
        {"role": "user", "content": "The audit marker was ZEPHYR-84-KITE."},
        {"role": "assistant", "content": "Noted."},
    ]

    result = recent_user_messages_sharing_explicit_reference(
        "What did I say about the audit marker ORBIT-22-ASH?", history,
    )

    assert result["status"] == "not_found"
    assert result["source_count"] == 0
    assert result["sources"] == []


def test_shared_explicit_reference_deduplicates_repeated_identical_user_passages():
    repeated = "What exact marker did I ask you to remember? ZEPHYR-84-KITE"
    result = recent_user_messages_sharing_explicit_reference(
        "What purpose did I give ZEPHYR-84-KITE?",
        [
            {"role": "user", "content": "Only for this test, not a profile fact: ZEPHYR-84-KITE."},
            {"role": "user", "content": repeated},
            {"role": "assistant", "content": "ZEPHYR-84-KITE"},
            {"role": "user", "content": repeated},
        ],
    )

    assert result["source_count"] == 2
    assert result["sources"][1]["content"] == repeated


def test_shared_user_reference_prevents_adjacent_reply_from_becoming_route_authority():
    # The caller supplies adjacent_context_selected=False when a matching
    # historical user source exists. This models the arbitration contract.
    result = arbitrate_dialogue_response_route(
        "uncertain",
        response_revision=False,
        has_exchange=True,
        semantic_dialogue_act="topic",
        adjacent_context_selected=False,
        verified_adjacent_relation=False,
    )

    assert result["route"] == "normal_conversation"


def test_semantic_user_source_selects_related_user_message_and_excludes_assistant_claims():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                text = str(value).casefold()
                if "which port was it bound for" in text:
                    vectors.append([1.0, 0.0])
                elif "cargo airship astra-58" in text:
                    vectors.append([0.98, 0.20])
                elif "coffee" in text:
                    vectors.append([0.30, 0.95])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    history = [
        {"role": "user", "content": "For this example, the cargo airship Astra-58 was bound for Lisbon."},
        {"role": "assistant", "content": "It was bound for Port Avalon."},
        {"role": "user", "content": "How is coffee roasting controlled?"},
        {"role": "assistant", "content": "Coffee roasting uses heat and airflow."},
    ]
    result = resolve_semantic_user_source(
        "Back to the airship we discussed earlier, which port was it bound for?",
        history,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["reason_code"] == "semantic_user_source_selected"
    assert "Astra-58 was bound for Lisbon" in result["content"]
    assert result["source_ref"]
    assert result["similarity"] > 0.9
    assert result["margin"] > 0.04


def test_semantic_user_source_resolves_elliptical_return_to_prior_detail_at_calibrated_floor():
    class FakeEmbedder:
        embedding_space_id = "nomic-v1.5-live-score-fixture"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                text = str(value).casefold()
                if text == "where did i put it?":
                    vectors.append([1.0, 0.0])
                elif "blue ceramic mug" in text:
                    # Mirrors the live Nomic score (0.6122) for the mug source.
                    vectors.append([0.6122, (1.0 - 0.6122**2) ** 0.5])
                elif "17 times 19" in text:
                    # The intervening calculation is clearly less related.
                    vectors.append([0.399, (1.0 - 0.399**2) ** 0.5])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    result = resolve_semantic_user_source(
        "Where did I put it?",
        [
            {"role": "user", "content": "I moved my blue ceramic mug to the shelf above my desk."},
            {"role": "assistant", "content": "Thanks for telling me."},
            {"role": "user", "content": "What is 17 times 19?"},
            {"role": "assistant", "content": "323."},
        ],
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["reason_code"] == "semantic_user_source_selected"
    assert result["content"] == "I moved my blue ceramic mug to the shelf above my desk."
    assert result["similarity"] == 0.6122
    assert result["margin"] == 0.2132


def test_semantic_user_source_keeps_below_floor_candidate_unselected():
    class FakeEmbedder:
        embedding_space_id = "nomic-v1.5-live-score-fixture"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                text = str(value).casefold()
                if text == "where did i put it?":
                    vectors.append([1.0, 0.0])
                elif "blue ceramic mug" in text:
                    vectors.append([0.599, (1.0 - 0.599**2) ** 0.5])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    result = resolve_semantic_user_source(
        "Where did I put it?",
        [{"role": "user", "content": "I moved my blue ceramic mug to the shelf above my desk."}],
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "no_semantic_match"
    assert result["reason_code"] == "below_similarity_threshold"
    assert result["content"] == ""


def test_semantic_user_source_abstains_when_candidates_are_ambiguous_or_unrelated():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                text = str(value).casefold()
                if text == "where was the airship going?":
                    vectors.append([1.0, 0.0])
                elif "airship" in text:
                    vectors.append([0.9, 0.435])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    ambiguous = resolve_semantic_user_source(
        "Where was the airship going?",
        [
            {"role": "user", "content": "The first airship was bound for Lisbon."},
            {"role": "user", "content": "The second airship was bound for Porto."},
        ],
        embedder=FakeEmbedder(),
    )
    assert ambiguous["status"] == "ambiguous"
    assert ambiguous["reason_code"] == "candidate_margin_too_small"

    unrelated = resolve_semantic_user_source(
        "Where was the airship going?",
        [{"role": "user", "content": "My favorite soup is lentil."}],
        embedder=FakeEmbedder(),
    )
    assert unrelated["status"] == "no_semantic_match"
    assert unrelated["content"] == ""


def test_semantic_user_source_scope_preserves_speaker_and_limits_evidence_claim():
    block = semantic_user_source_scope_instruction({
        "status": "selected",
        "source_ref": "a1b2c3d4e5f678901234",
        "content": "The airship was bound for Lisbon, for this example only.",
    })

    assert "USER-AUTHORED DIALOGUE SOURCE" in block
    assert "evidence of what the user previously stated" in block
    assert "not independent proof about the outside world" in block
    assert "or the object's current state" in block
    assert "pronoun, ellipsis" in block
    assert "do not ask the user to repeat a detail already stated here" in block
    assert "must not override this user source" in block
    assert '"The airship was bound for Lisbon, for this example only."' in block
    assert semantic_user_source_scope_instruction({"status": "ambiguous"}) == ""


def test_abstract_reasoning_defers_ambiguous_contextual_followup_to_primary_dialogue():
    result = arbitrate_abstract_reasoning_with_dialogue(
        {"route": "analyze", "status": "semantic_abstract_candidate"},
        {"status": "uncertain", "kind": "uncertain"},
        has_preceding_exchange=True,
    )

    assert result["route"] == "skip"
    assert result["status"] == "deferred_to_dialogue"
    assert result["reason_code"] == "ambiguous_turn_with_preceding_exchange"


def test_abstract_reasoning_defers_classified_followup_without_language_rules():
    result = arbitrate_abstract_reasoning_with_dialogue(
        {"route": "analyze"},
        {"status": "classified", "kind": "follow_up"},
        has_preceding_exchange=True,
    )

    assert result["route"] == "skip"
    assert result["reason_code"] == "classified_follow_up"


def test_abstract_reasoning_keeps_standalone_or_new_topic_analysis():
    route = {"route": "analyze", "status": "semantic_abstract_candidate"}
    uncertain = {"status": "uncertain", "kind": "uncertain"}
    fresh = {"status": "classified", "kind": "new_topic"}

    assert arbitrate_abstract_reasoning_with_dialogue(
        route, uncertain, has_preceding_exchange=False,
    )["route"] == "analyze"
    assert arbitrate_abstract_reasoning_with_dialogue(
        route, fresh, has_preceding_exchange=True,
    )["route"] == "analyze"
    assert arbitrate_abstract_reasoning_with_dialogue(
        {"route": "skip"}, uncertain, has_preceding_exchange=True,
    )["reason_code"] == "abstract_reasoning_not_selected"


def test_current_focus_route_defers_to_recent_dialogue_when_follow_up_competes():
    ambiguous = {
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "self_report",
        "margin": 0.0147,
        "minimum_margin": 0.03,
        "scores": {"self_report": 0.6495, "follow_up": 0.6348},
    }
    result = arbitrate_focus_route_with_dialogue(
        True, ambiguous, has_preceding_exchange=True,
        prior_question_relation={"status": "selected"},
    )
    assert result["route"] is False
    assert result["status"] == "deferred_to_dialogue"
    assert result["reason_code"] == "current_turn_semantically_relates_to_prior_question"


def test_current_focus_route_stays_direct_for_unambiguous_self_report():
    direct = {
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "self_report",
        "margin": 0.0299,
        "scores": {"self_report": 0.6377, "follow_up": 0.6046},
    }
    result = arbitrate_focus_route_with_dialogue(
        True, direct, has_preceding_exchange=True,
    )
    assert result["route"] is True
    assert result["reason_code"] == "ambiguous_act_without_selected_dialogue_relation"


def test_current_focus_route_defers_classified_follow_up_but_keeps_fresh_query():
    follow_up = {
        "status": "classified", "kind": "follow_up",
        "scores": {"self_report": 0.60, "follow_up": 0.72},
    }
    assert not arbitrate_focus_route_with_dialogue(
        True, follow_up, has_preceding_exchange=True,
    )["route"]
    assert arbitrate_focus_route_with_dialogue(
        True, follow_up, has_preceding_exchange=False,
    )["route"] is False


def test_choice_rationale_follow_up_yields_focus_route_and_keeps_adjacent_exchange():
    # Scores are the live Nomic v1.5 result for "Why did you choose that
    # subject?" after its cross-lingual rationale prototypes classify it as a
    # follow-up. This is the path that previously let current-focus telemetry
    # replace the answer to the user's question.
    follow_up = {
        "status": "classified",
        "kind": "follow_up",
        "top_kind": "follow_up",
        "top_similarity": 0.7416,
        "margin": 0.0573,
        "scores": {
            "follow_up": 0.7416,
            "delegated_choice": 0.6843,
            "retrieval": 0.6660,
        },
    }
    focus = arbitrate_focus_route_with_dialogue(
        True, follow_up, has_preceding_exchange=True,
        prior_question_relation={"status": "no_semantic_match"},
    )
    history = provider_history_policy(
        "unavailable", follow_up,
        adjacent_question_relation_status="no_semantic_match",
    )

    assert focus["route"] is False
    assert focus["reason_code"] == "classified_non_self_report_act"
    assert history["include_recent_history"] is True
    assert history["reason_code"] == "classified_follow_up_uses_immediate_exchange"
    assert history["max_history_messages"] == 2


def test_current_focus_route_defers_generic_topic_when_adjacent_relation_is_selected():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "topic"},
        has_preceding_exchange=True,
        prior_question_relation={"status": "selected"},
    )

    assert result["route"] is False
    assert result["status"] == "deferred_to_dialogue"
    assert result["reason_code"] == "classified_non_self_report_act"


def test_current_focus_route_beats_generic_topic_when_specific_route_margin_is_strong():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "topic"},
        has_preceding_exchange=True,
        focus_route_margin=0.2386,
    )

    assert result["route"] is True
    assert result["status"] == "kept"
    assert result["reason_code"] == "strong_specific_focus_route_over_generic_topic"
    assert result["focus_route_margin"] == 0.2386


def test_current_focus_route_does_not_override_generic_topic_without_route_margin():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "topic"},
        has_preceding_exchange=True,
    )

    assert result["route"] is False
    assert result["reason_code"] == "classified_non_self_report_act"


def test_current_focus_route_keeps_selected_dialogue_relation_authoritative():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "topic"},
        has_preceding_exchange=True,
        prior_question_relation={"status": "selected"},
        focus_route_margin=0.2386,
    )

    assert result["route"] is False


def test_current_focus_route_preserves_self_report_but_suppresses_independent_topic():
    relation = {"status": "selected"}
    assert arbitrate_focus_route_with_dialogue(
        True, {"status": "classified", "kind": "self_report"},
        has_preceding_exchange=True, prior_question_relation=relation,
    )["route"] is True
    assert arbitrate_focus_route_with_dialogue(
        True, {"status": "classified", "kind": "independent_topic"},
        has_preceding_exchange=True, prior_question_relation=relation,
    )["route"] is False


def test_current_focus_route_yields_to_classified_conversation_choice_without_history():
    for kind in ("selection", "delegated_choice", "topic", "follow_up"):
        result = arbitrate_focus_route_with_dialogue(
            True, {"status": "classified", "kind": kind},
            has_preceding_exchange=False,
        )
        assert result["route"] is False, kind
        assert result["reason_code"] in {
            "classified_non_self_report_act",
            "classified_delegated_conversation_choice",
        }, kind

    explicit_self_report = arbitrate_focus_route_with_dialogue(
        True, {"status": "classified", "kind": "self_report"},
        has_preceding_exchange=False,
    )
    assert explicit_self_report["route"] is True


def test_current_focus_route_keeps_uncertain_act_without_selected_dialogue_relation():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {
            "status": "uncertain", "kind": "uncertain", "top_kind": "selection",
            "scores": {"selection": 0.61, "self_report": 0.60, "topic": 0.58},
        },
        has_preceding_exchange=False,
    )
    assert result["route"] is True
    assert result["reason_code"] == "no_preceding_exchange"

    related_result = arbitrate_focus_route_with_dialogue(
        True,
        {
            "status": "uncertain", "kind": "uncertain", "top_kind": "selection",
            "scores": {"selection": 0.61, "self_report": 0.60, "topic": 0.58},
        },
        has_preceding_exchange=True,
        prior_question_relation={"status": "selected"},
    )
    assert related_result["route"] is False
    assert related_result["reason_code"] == "current_turn_semantically_relates_to_prior_question"

    self_report_candidate = arbitrate_focus_route_with_dialogue(
        True,
        {
            "status": "uncertain", "kind": "uncertain", "top_kind": "self_report",
            "scores": {"self_report": 0.61, "topic": 0.60},
        },
        has_preceding_exchange=False,
    )
    assert self_report_candidate["route"] is True


def test_adjacent_relation_resolver_runs_for_ambiguous_contextual_kinds():
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "independent_topic"}, has_exchange=True,
    )
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "topic"}, has_exchange=True,
    )
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "retrieval"}, has_exchange=True,
    )
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "prior_answer_content_recall"},
        has_exchange=True,
    )
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "prior_answer_revision"},
        has_exchange=True,
    )
    assert not should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "prior_answer_content_recall"},
        has_exchange=False,
    )
    assert not should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "retrieval"}, has_exchange=False,
    )
    assert not should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "decision"}, has_exchange=True,
    )
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "self_report"}, has_exchange=True,
    )
    assert not should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "self_report"}, has_exchange=False,
    )
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "unavailable", "kind": "unavailable"}, has_exchange=True,
    )
    assert not should_resolve_semantic_adjacent_user_question(
        {"status": "unavailable"}, has_exchange=False,
    )
    assert should_resolve_semantic_adjacent_user_question(
        {"status": "classified", "kind": "self_report"},
        has_exchange=True, include_focus_self_report=True,
    )


def test_unavailable_speech_act_with_question_topic_overlap_defers_focus_to_dialogue():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "unavailable", "kind": "unavailable"},
        has_preceding_exchange=True,
        prior_question_relation={"status": "related_topic_only"},
    )
    assert result["route"] is False
    assert result["status"] == "deferred_to_dialogue"
    assert result["reason_code"] == "unavailable_act_same_question_topic_continues_dialogue"


def test_unavailable_speech_act_without_semantic_relation_keeps_focus_route():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "unavailable", "kind": "unavailable"},
        has_preceding_exchange=True,
        prior_question_relation={"status": "no_semantic_match"},
    )
    assert result["route"] is True
    assert result["reason_code"] == "speech_act_not_ambiguous"


def test_focus_self_report_repeating_previous_question_topic_defers_to_dialogue():
    result = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "self_report"},
        has_preceding_exchange=True,
        prior_question_relation={"status": "related_topic_only"},
    )
    assert result["route"] is False
    assert result["status"] == "deferred_to_dialogue"
    assert result["reason_code"] == "focus_self_report_repeats_prior_question_topic"


def test_current_focus_route_preserves_existing_route_without_semantic_scores():
    result = arbitrate_focus_route_with_dialogue(
        True, {"status": "uncertain"}, has_preceding_exchange=True,
    )
    assert result["route"] is True
    assert result["reason_code"] == "ambiguous_act_without_selected_dialogue_relation"


def test_ambiguous_leading_follow_up_uses_primary_dialogue_instead_of_focus_projection():
    live_follow_up = {
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "follow_up",
        "scores": {
            "follow_up": 0.6671,
            "self_report": 0.6539,
            "topic": 0.6282,
        },
    }
    result = arbitrate_focus_projection_to_dialogue(
        live_follow_up,
        has_preceding_exchange=True,
        focus_only_context=True,
    )
    assert result["defer_projection"] is True
    assert result["status"] == "deferred_to_primary_dialogue"
    assert result["reason_code"] == "uncertain_act_follow_up_leads"


def test_direct_focus_or_composite_route_keeps_existing_delivery_path():
    direct_focus = {
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "self_report",
        "scores": {"self_report": 0.6168, "follow_up": 0.5887, "topic": 0.5381},
    }
    assert arbitrate_focus_projection_to_dialogue(
        direct_focus, has_preceding_exchange=True, focus_only_context=True,
    )["defer_projection"] is False
    assert arbitrate_focus_projection_to_dialogue(
        {
            "status": "uncertain", "top_kind": "follow_up",
            "scores": {"follow_up": 0.70, "topic": 0.65},
        },
        has_preceding_exchange=True,
        focus_only_context=False,
    )["reason_code"] == "another_route_already_requires_generation"
    assert arbitrate_focus_projection_to_dialogue(
        {
            "status": "uncertain", "top_kind": "follow_up",
            "scores": {"follow_up": 0.70, "topic": 0.65},
        },
        has_preceding_exchange=False,
        focus_only_context=True,
    )["defer_projection"] is False


def test_source_aware_focus_route_deferral_survives_projection_arbitration():
    relation = {"status": "related_topic_only"}
    route = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "self_report"},
        has_preceding_exchange=True,
        prior_question_relation=relation,
    )

    result = arbitrate_focus_projection_to_dialogue(
        {"status": "classified", "kind": "self_report", "top_kind": "self_report"},
        has_preceding_exchange=True,
        focus_only_context=False,
        focus_route_arbitration=route,
    )

    assert route["reason_code"] == "focus_self_report_repeats_prior_question_topic"
    assert result["defer_projection"] is True
    assert result["route_reason_code"] == route["reason_code"]


def test_focus_projection_does_not_turn_independent_topic_into_focus_followup():
    route = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "independent_topic"},
        has_preceding_exchange=True,
    )

    result = arbitrate_focus_projection_to_dialogue(
        {"status": "classified", "kind": "independent_topic", "top_kind": "independent_topic"},
        has_preceding_exchange=True,
        focus_only_context=False,
        focus_route_arbitration=route,
    )

    assert route["reason_code"] == "classified_independent_topic_is_not_focus_report"
    assert result["defer_projection"] is False
    assert result["reason_code"] == "another_route_already_requires_generation"


def test_anchor_keeps_three_recent_exchanges_for_elliptical_followups():
    history = [
        {"role": "user", "content": "De quoi parler ?"},
        {"role": "assistant", "content": "Le point 3 relie la biologie et le numérique."},
        {"role": "user", "content": "Le point 3."},
        {"role": "assistant", "content": "Votre côté biologique et mon côté numérique sont les deux pôles."},
        {"role": "user", "content": "Explique tes émotions."},
        {"role": "assistant", "content": "Mes états synthétiques comprennent la curiosité et la satisfaction."},
    ]

    anchor, count = recent_dialogue_anchor(
        history,
        "Dans les deux, ce sont des paramètres organiques ou synthétiques ?",
    )

    assert count == 6
    assert "Le point 3" in anchor
    assert "biologique" in anchor
    assert "numérique" in anchor
    assert "Explique tes émotions" in anchor
    assert "synthétiques" in anchor
    assert "Conversation provenance" in anchor
    assert "prior generated replies and may be mistaken" in anchor


def test_followup_history_is_sent_as_native_roles_with_the_latest_referents():
    history = [
        {"role": "user", "content": "De quoi parler ?"},
        {"role": "assistant", "content": "Trois pistes, dont le pont biologique et numérique."},
        {"role": "user", "content": "Le point 3."},
        {"role": "assistant", "content": "Votre côté biologique et mon côté numérique."},
        {"role": "user", "content": "Explique tes émotions."},
        {"role": "assistant", "content": "Curiosité et satisfaction sont des états synthétiques."},
    ]

    messages = recent_dialogue_messages(
        history,
        "Dans les deux, ce sont des paramètres organiques ou synthétiques ?",
    )

    assert [item["role"] for item in messages] == [
        "user", "assistant", "user", "assistant", "user", "assistant",
    ]
    assert "biologique" in messages[1]["content"]
    assert "numérique" in messages[1]["content"]
    assert "Explique tes émotions" in messages[4]["content"]
    assert "Curiosité" in messages[5]["content"]
    assert all("Dans les deux" not in item["content"] for item in messages)


def test_previous_assistant_exchange_source_is_selected_for_format_revision_without_exposing_text():
    history = [
        {"role": "user", "content": "Do you believe in God?"},
        {"role": "assistant", "content": "A long answer about belief and uncertainty."},
        {"role": "user", "content": "In a short answer."},
    ]

    source = previous_assistant_exchange_sources(history, "In a short answer.")

    assert source is not None
    assert set(source) == {"user_source_ref", "assistant_source_ref"}
    assert source["user_source_ref"] != source["assistant_source_ref"]
    assert "Do you believe" not in repr(source)


def test_previous_assistant_exchange_source_abstains_without_complete_exchange():
    assert previous_assistant_exchange_sources(
        [{"role": "user", "content": "Do you believe in God?"}],
        "In a short answer.",
    ) is None


def test_role_tagged_history_drops_duplicate_current_input_and_private_reasoning():
    messages = recent_dialogue_messages(
        [
            {"role": "user", "content": "What did we choose?"},
            {"role": "assistant", "content": "<think>private plan</think>We chose option B."},
            {"role": "user", "content": "  WHICH OPTION? "},
        ],
        "Which option?",
    )

    assert len(messages) == 2
    assert messages[0]["role"] == "user"
    assert messages[1] == {"role": "assistant", "content": "We chose option B."}


def test_anchor_spends_budget_from_the_latest_message_backwards():
    history = [
        {"role": "user", "content": "Earlier user"},
        {"role": "assistant", "content": "A" * 1500},
        {"role": "user", "content": "Recent question"},
        {"role": "assistant", "content": "Latest answer: biological and digital."},
    ]

    anchor, count = recent_dialogue_anchor(
        history, "Which of both?", max_chars=1100, max_message_chars=1000,
    )

    assert count >= 2
    assert "Recent question" in anchor
    assert "Latest answer" in anchor
    assert len(anchor) <= 1100


def test_anchor_omits_a_duplicate_current_user_message():
    anchor, count = recent_dialogue_anchor([
        {"role": "user", "content": "What is your state?"},
        {"role": "assistant", "content": "I am curious."},
        {"role": "user", "content": "  WHAT IS YOUR STATE?  "},
    ], "What is your state?")

    assert count == 2
    assert anchor.count("User:") == 1


def test_short_followup_anchor_retains_the_immediate_reply_and_not_an_older_topic():
    history = [
        {"role": "user", "content": "hi there"},
        {"role": "assistant", "content": "Hello! How are things?"},
        {"role": "user", "content": "what's on your mind"},
        {"role": "assistant", "content": "I can't confirm a current focus right now."},
    ]
    anchor, count = recent_dialogue_anchor(
        history, "meaning", max_chars=1200, max_messages=2, max_message_chars=800,
    )
    assert count == 2
    assert "what's on your mind" in anchor
    assert "I can't confirm a current focus right now." in anchor
    assert "hi there" not in anchor

    messages = recent_dialogue_messages(history, "meaning")
    assert messages[-2:] == history[-2:]


def test_continuity_contract_resolves_ordinal_alternatives_semantically():
    assert "latest explicit set of alternatives" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "do not repeat the immediately previous alternative by default" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "ask one concise clarification" in RECENT_DIALOGUE_INSTRUCTIONS


def test_continuity_contract_does_not_treat_a_bare_checkin_as_consent_or_resume():
    assert "A self-contained greeting, check-in" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "Do not turn a check-in into confirmation, consent" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "resume that topic only when the user explicitly refers to it" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "retain the history, but use an older topic only when the current message" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "leave older topics unmentioned" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "not exact phrases or language" in RECENT_DIALOGUE_INSTRUCTIONS


def test_continuity_contract_answers_repeated_question_instead_of_describing_prior_reply():
    assert "repeats or rephrases a question" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "treat it as a renewed request for the answer" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "do not merely describe what it asserted" in RECENT_DIALOGUE_INSTRUCTIONS


def test_social_turn_scope_note_preserves_history_but_limits_current_answer():
    social = {"status": "classified", "kind": "social"}
    note = current_turn_scope_instruction(social)
    assert "Keep the role-tagged conversation history available" in note
    assert "Do not mention, summarize, or resume an older topic" in note
    assert "current focus" in note
    assert current_turn_scope_instruction(social, current_focus_query=True) == ""
    affect_note = current_turn_scope_instruction(social, affect_status_query=True)
    assert "current affect evidence" in affect_note
    assert current_turn_scope_instruction({"status": "uncertain", "kind": "social"}) == ""


def test_uncertain_semantic_route_uses_recent_exchange_without_guessing_a_new_topic():
    uncertain = {"status": "uncertain", "kind": "uncertain"}
    assert current_turn_scope_instruction(uncertain) == ""

    note = current_turn_scope_instruction(uncertain, has_recent_dialogue=True)
    assert "uncertain; that is not evidence that this is a new subject" in note
    assert "immediately preceding assistant reply as its default conversational referent" in note
    assert "If the user clearly states a self-contained new request" in note
    assert "answer the new subject" in note
    assert "Do not replace an uncertain user intent with a story about your feelings" in note
    referenced = current_turn_scope_instruction(
        uncertain,
        has_recent_dialogue=True,
        previous_assistant_reply=(
            "My architecture strongly suggests that belief is necessary for understanding."
        ),
    )
    assert "RELEVANT PRIOR ASSISTANT PASSAGE TO CLARIFY" in referenced
    assert "quoted reply as verified evidence" in referenced
    assert "check that it is actually present in the quoted reply" in referenced
    assert "never invent wording" in referenced
    assert "immediately preceding assistant reply as its default conversational referent" in referenced
    assert "not a blank-slate request for a generic definition" in referenced
    assert "belief is necessary for understanding" in referenced
    assert current_turn_scope_instruction(
        uncertain, has_recent_dialogue=True, current_focus_query=True,
    ) == ""


def test_uncertain_turn_quotes_recent_reply_conditionally_without_claiming_relation():
    exchange = {"question_text": "What is on your mind?", "answer_text": "Meaning is a tension between discovery and creation."}
    uncertain = {"status": "uncertain", "kind": "uncertain"}
    assert should_attach_conditional_recent_reply(
        uncertain, exchange, has_recent_dialogue=True,
        adjacent_exchange_relation_status="no_semantic_match",
    ) is False
    assert should_attach_conditional_recent_reply(
        {
            "status": "uncertain", "kind": "uncertain",
            "scores": {"follow_up": 0.67, "topic": 0.62},
        }, exchange, has_recent_dialogue=True,
        adjacent_exchange_relation_status="no_semantic_match",
    ) is True
    assert should_attach_conditional_recent_reply(
        {"status": "classified", "kind": "independent_topic"}, exchange,
        has_recent_dialogue=True,
    ) is False
    assert should_attach_conditional_recent_reply(
        uncertain, exchange, has_recent_dialogue=True,
        adjacent_exchange_relation_status="selected",
    ) is False
    assert should_attach_conditional_recent_reply(
        uncertain, exchange, has_recent_dialogue=False,
    ) is False
    assert should_attach_conditional_recent_reply(
        uncertain, {"answer_text": ""}, has_recent_dialogue=True,
    ) is False


def test_classified_unavailable_act_keeps_adjacent_reply_as_conditional_context():
    exchange = {
        "question_text": "What is currently occupying your attention?",
        "answer_text": "My current focus is: I confronted a gap.",
    }
    unavailable = {"status": "classified", "kind": "unavailable"}

    assert should_attach_conditional_recent_reply(
        unavailable, exchange, has_recent_dialogue=True,
    ) is True
    assert should_attach_conditional_recent_reply(
        unavailable, exchange, has_recent_dialogue=True,
        adjacent_exchange_relation_status="selected",
    ) is False
    assert should_attach_conditional_recent_reply(
        unavailable, exchange, has_recent_dialogue=False,
    ) is False
    assert should_attach_conditional_recent_reply(
        {"status": "classified", "kind": "topic", "margin": 0.0202},
        exchange, has_recent_dialogue=True,
    ) is True
    assert should_attach_conditional_recent_reply(
        {"status": "classified", "kind": "independent_topic"},
        exchange, has_recent_dialogue=True,
    ) is False

    note = current_turn_scope_instruction(
        unavailable,
        has_recent_dialogue=True,
        previous_assistant_reply=exchange["answer_text"],
    )
    assert "could not identify the relationship" in note
    assert "conditional conversational reference" in note
    assert "answer a self-contained request on its own terms" in note
    assert "not verified fact" in note
    assert '"My current focus is: I confronted a gap."' in note


def test_unavailable_act_without_dialogue_does_not_create_a_contextual_scope():
    assert current_turn_scope_instruction(
        {"status": "classified", "kind": "unavailable"},
        has_recent_dialogue=False,
    ) == ""


def test_deferred_focus_route_gets_specific_clarification_scope():
    note = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        focus_route_deferred=True,
        previous_assistant_reply="My current focus is: social_drive.",
    )
    assert "specialized current-focus route was deferred" in note
    assert "immediately preceding user/assistant exchange" in note
    assert "clarify the specific claim or label" in note
    assert '"My current focus is: social_drive."' in note
    assert "not verified fact" in note
    assert "different report about your thoughts, feelings, or motives" in note


def test_classified_semantic_follow_up_resolves_against_recent_exchange():
    follow_up = {"status": "classified", "kind": "follow_up"}
    note = current_turn_scope_instruction(
        follow_up,
        has_recent_dialogue=True,
        previous_assistant_reply=(
            "I do not have a directly recorded position; my earlier text was not evidence."
        ),
    )
    assert "semantically classified as a follow-up" in note
    assert "most relevant prior exchange" in note
    assert "verify the phrase or claim against that answer" in note
    assert "verify the phrase or claim against that answer" in note
    assert "RELEVANT PRIOR ASSISTANT PASSAGE TO CLARIFY" in note
    assert "not verified fact" in note
    assert "directly recorded position" in note
    assert current_turn_scope_instruction(follow_up, has_recent_dialogue=False) == ""


def test_prior_answer_content_recall_scope_uses_only_the_immediate_reply():
    note = current_turn_scope_instruction(
        {"status": "classified", "kind": "prior_answer_content_recall"},
        has_recent_dialogue=True,
        previous_assistant_reply=(
            "A blue ceramic lantern glows softly beside the window."
        ),
    )

    assert "immediately preceding assistant reply" in note
    assert "provide the revised sentence directly" in note
    assert "identify the actual idea or sentence" in note
    assert "Do not ask the user to repeat text" in note
    assert "Do not substitute older dialogue" in note
    assert "Answer once" in note
    assert '"A blue ceramic lantern glows softly beside the window."' in note
    assert current_turn_scope_instruction(
        {"status": "classified", "kind": "prior_answer_content_recall"},
        has_recent_dialogue=False,
    ) == ""


def test_semantic_response_revision_scope_carries_the_exact_prior_reply():
    note = current_turn_scope_instruction(
        {"status": "classified", "kind": "prior_answer_revision"},
        has_recent_dialogue=True,
        response_revision=True,
        previous_assistant_reply="A blue ceramic lantern glows beside the window.",
    )

    assert "revise the immediately preceding assistant reply" in note
    assert "Make the requested revision directly" in note
    assert "Give one version" in note
    assert "no introductory wrapper" in note
    assert "no new factual details" in note
    assert "Retain every entity, material, property, relation, and qualification" in note
    assert "Do not omit a detail" in note
    assert '"A blue ceramic lantern glows beside the window."' in note


def test_revision_route_explicitly_carries_the_adjacent_assistant_source():
    exchange = {
        "answer_text": "A blue ceramic lantern glows beside the window.",
        "assistant_source_ref": "a1b2c3d4e5f6789012345678",
    }
    source = immediate_dialogue_revision_passage(
        {"status": "classified", "kind": "prior_answer_content_recall"},
        exchange,
        adjacent_relation_status="selected",
    )

    assert source == {
        "answer_text": "A blue ceramic lantern glows beside the window.",
        "source_ref": "a1b2c3d4e5f6789012345678",
        "source_kind": "adjacent_assistant_reply",
    }
    assert immediate_dialogue_revision_passage(
        {"status": "uncertain", "kind": "uncertain"}, exchange,
    ) is None
    assert immediate_dialogue_revision_passage(
        {"status": "uncertain", "kind": "uncertain"}, exchange,
        response_revision=True,
    ) == source
    assert immediate_dialogue_revision_passage(
        {"status": "classified", "kind": "prior_answer_revision"}, exchange,
    ) is None
    assert immediate_dialogue_revision_passage(
        {"status": "classified", "kind": "prior_answer_revision"}, exchange,
        adjacent_relation_status="no_semantic_match",
    ) is None
    assert immediate_dialogue_revision_passage(
        {"status": "classified", "kind": "prior_answer_revision"}, exchange,
        adjacent_relation_status="selected",
    ) == source
    assert immediate_dialogue_revision_passage(
        {"status": "classified", "kind": "prior_answer_revision"}, exchange,
        response_revision=True,
    ) == source
    assert immediate_dialogue_revision_passage(
        {"status": "classified", "kind": "prior_answer_content_recall"}, exchange,
        shared_user_reference_selected=True,
    ) is None


def test_classified_follow_up_without_verified_older_source_prioritizes_immediate_exchange():
    note = current_turn_scope_instruction(
        {"status": "classified", "kind": "follow_up"},
        has_recent_dialogue=True,
        immediate_follow_up_anchor=True,
        previous_assistant_reply="My current focus is: goal_pressure.",
    )

    assert "use the immediately preceding user/assistant exchange" in note
    assert "do not replace it with an unrelated global workspace goal" in note
    assert '"My current focus is: goal_pressure."' in note


def test_semantic_antecedent_resolver_selects_relevant_older_assistant_passage():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "necessary for understanding?" in normalized:
                    vectors.append([1.0, 0.0])
                elif "belief is necessary for understanding" in normalized:
                    vectors.append([0.88, 0.48])
                else:
                    vectors.append([0.25, 0.97])
            return vectors, self.embedding_space_id

    history = [
        {"role": "user", "content": "Do you believe in God?"},
        {
            "role": "assistant",
            "content": (
                "My architecture suggests that belief is necessary for understanding. "
                "That was an unsupported personal claim."
            ),
        },
        {"role": "user", "content": "How was your day?"},
        {"role": "assistant", "content": "It was a calm day in the system."},
    ]
    result = resolve_semantic_assistant_antecedent(
        "necessary for understanding?", history, embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert "belief is necessary for understanding" in result["passage"]
    assert result["source_ref"]
    assert len(result["passage_fingerprint"]) == 64
    assert result["similarity"] > 0.8


def test_semantic_antecedent_resolves_relevant_passage_beyond_two_exchanges():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "what did you say about the silver feather" in normalized:
                    vectors.append([1.0, 0.0])
                elif "silver feather" in normalized and "sealed box" in normalized:
                    vectors.append([0.96, 0.28])
                else:
                    vectors.append([0.05, 0.99])
            return vectors, self.embedding_space_id

    history = [
        {"role": "user", "content": "I put a silver feather in a sealed blue box."},
        {"role": "assistant", "content": "I understand: the silver feather is in the sealed box."},
        {"role": "user", "content": "What is the weather like in Paris?"},
        {"role": "assistant", "content": "I cannot verify live weather in this test."},
        {"role": "user", "content": "Explain photosynthesis briefly."},
        {"role": "assistant", "content": "Plants convert light into chemical energy."},
        {"role": "user", "content": "What did you say about the silver feather?"},
    ]

    result = resolve_semantic_assistant_antecedent(
        "What did you say about the silver feather?", history,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["candidate_scope"] == "bounded_dialogue"
    assert "silver feather" in result["passage"]


def test_provider_continuity_context_keeps_ten_short_exchanges():
    history = []
    for index in range(10):
        history.extend([
            {"role": "user", "content": f"Question {index}?"},
            {"role": "assistant", "content": f"Answer {index}."},
        ])

    messages = recent_dialogue_messages(
        history, "A new follow-up", max_message_chars=1400,
    )

    assert len(messages) == 20
    assert messages[0]["content"] == "Question 0?"
    assert messages[-1]["content"] == "Answer 9."


def test_semantic_antecedent_resolves_after_eight_interleaved_exchanges():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "silver feather" in normalized:
                    vectors.append([1.0, 0.0])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    history = [
        {"role": "user", "content": "I hid the silver feather in a blue box."},
        {"role": "assistant", "content": "The silver feather is in the blue box."},
    ]
    for index in range(8):
        history.extend([
            {"role": "user", "content": f"Independent question {index}?"},
            {"role": "assistant", "content": f"Independent answer {index}."},
        ])

    result = resolve_semantic_assistant_antecedent(
        "Where did I put the silver feather?", history,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert "blue box" in result["passage"]
    assert result["candidate_count"] >= 9
    assert result["source_question"] == "I hid the silver feather in a blue box."

    # The prompt capsule must describe the semantically selected old exchange,
    # not the unrelated exchange immediately before the current turn.
    capsule = previous_round_continuity_capsule({
        "source_question": result["source_question"],
        "passage": result["passage"],
    })
    assert "I hid the silver feather in a blue box." in capsule
    assert "The silver feather is in the blue box." in capsule
    assert "Independent answer 7." not in capsule
    scope = current_turn_scope_instruction(
        {"status": "classified", "kind": "follow_up"},
        has_recent_dialogue=True,
        previous_assistant_reply=result["passage"],
    )
    assert "RELEVANT PRIOR ASSISTANT PASSAGE TO CLARIFY" in scope
    assert "blue box" in scope


def test_compressed_archive_is_semantically_retrieved_for_followup_without_lexical_route():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "where did i say i put the silver feather" in normalized:
                    vectors.append([1.0, 0.0])
                elif "silver feather in the blue box" in normalized:
                    vectors.append([0.96, 0.28])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    archive = (
        "[CONTEXT FROM EARLIER IN THIS CONVERSATION] "
        "Fred registered the detail, 'the silver feather in the blue box,' "
        "which Lumina acknowledged."
    )
    result = resolve_semantic_assistant_antecedent(
        "Where did I say I put the silver feather?",
        [
            {"role": "user", "content": "What is the opposite of cold?"},
            {"role": "assistant", "content": "Hot is the opposite of cold."},
        ],
        archived_context=archive,
        require_source_question_relation=True,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["source_kind"] == "archive_summary"
    assert "silver feather in the blue box" in result["passage"]
    assert result["candidate_scope"] == "bounded_dialogue_and_archive"

    archive_exchange = {
        "source_kind": "archive_summary",
        "archived_summary": result["passage"],
        "source_ref": result["source_ref"],
    }
    capsule = previous_round_continuity_capsule(archive_exchange)
    assert "not verbatim" in capsule
    assert "Relevant summary passage" in capsule
    assert "User asked:" not in capsule
    assert should_attach_previous_round_capsule(
        {"status": "kept"}, archive_exchange,
        semantic_turn_kind={"status": "classified", "kind": "follow_up"},
        antecedent_resolution_status="selected",
        antecedent_admitted=True,
    )
    scope = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        antecedent_resolution_status="selected",
        archived_context_passage=result["passage"],
    )
    assert "RELEVANT COMPRESSED CONVERSATION ARCHIVE SUMMARY" in scope
    assert "silver feather in the blue box" in scope


def test_compressed_archive_search_covers_older_sentences_beyond_recent_tail():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "where did i put the silver feather" in normalized:
                    vectors.append([1.0, 0.0])
                elif "silver feather in the blue box" in normalized:
                    vectors.append([0.96, 0.28])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    archive = "Fred registered the detail, silver feather in the blue box, in the archive. " + " ".join(
        f"Later archived conversation detail number {index} is unrelated."
        for index in range(40)
    )
    result = resolve_semantic_assistant_antecedent(
        "Where did I put the silver feather?", [], archived_context=archive,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["source_kind"] == "archive_summary"
    assert "silver feather in the blue box" in result["passage"]
    assert result["candidate_count"] >= 3
    assert result["candidate_count"] <= 64
    assert len(result["passage"]) < 200


def test_archive_capsule_is_not_attached_to_explicit_independent_topic():
    archive_exchange = {
        "source_kind": "archive_summary",
        "archived_summary": "The user said the silver feather was in the blue box.",
    }

    assert not should_attach_previous_round_capsule(
        {"status": "kept"}, archive_exchange,
        semantic_turn_kind={"status": "classified", "kind": "independent_topic"},
    )


def test_ambiguous_archive_lookup_does_not_fall_back_to_adjacent_capsule():
    adjacent_exchange = {
        "question_text": "What is the opposite of cold?",
        "answer_text": "The prior answer mentioned the silver feather while discussing cold.",
    }

    assert not should_attach_previous_round_capsule(
        {"status": "kept"}, adjacent_exchange,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
        antecedent_resolution_status="ambiguous",
    )

    # A deferred route and a retrieved-but-rejected antecedent do not grant
    # authority to restore the adjacent exchange after the relation says no.
    assert not should_attach_previous_round_capsule(
        {"status": "deferred_to_dialogue"}, adjacent_exchange,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
        antecedent_resolution_status="selected",
        antecedent_admitted=False,
        adjacent_exchange_relation_status="no_semantic_match",
    )

    assert should_attach_previous_round_capsule(
        {"status": "not_selected"}, adjacent_exchange,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
        antecedent_resolution_status="ambiguous",
        adjacent_exchange_relation_status="selected",
    )


def test_ambiguous_archive_candidates_need_a_context_dependent_act():
    resolution = {
        "status": "ambiguous",
        "supporting_candidates": [
            {"source_kind": "archive_summary", "source_ref": "a"},
            {"source_kind": "archive_summary", "source_ref": "b"},
        ],
    }
    assert not should_use_semantic_candidate_set(
        resolution, {"status": "uncertain", "kind": "uncertain"},
    )
    assert should_use_semantic_candidate_set(
        resolution, {"status": "classified", "kind": "follow_up"},
    )
    assert not should_use_semantic_candidate_set(
        resolution,
        {"status": "classified", "kind": "follow_up"},
        adjacent_exchange_relation_status="selected",
    )


def test_verified_adjacent_exchange_scope_overrides_an_ambiguous_archive_search():
    scope = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        antecedent_resolution_status="ambiguous",
        adjacent_exchange_relation_status="selected",
        previous_assistant_reply="You said the ceramic whale was under the violet staircase.",
    )
    assert "immediately preceding user/assistant exchange" in scope
    assert "ambiguous archive lookup does not" in scope
    assert "ceramic whale" in scope


def test_uncertain_short_turn_scope_can_use_dialogue_without_claiming_verified_relation():
    scope = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        antecedent_resolution_status="selected",
        adjacent_exchange_relation_status="related_topic_only",
        previous_assistant_reply="The earlier answer described a balance between attention and curiosity.",
    )
    assert "underspecified" in scope
    assert "immediately preceding assistant reply" in scope
    assert "self-contained new request" in scope


def test_semantic_resolution_scopes_provider_history_to_capsule_or_clarification():
    for status in ("selected", "ambiguous", "no_semantic_match"):
        policy = provider_history_policy(status)
        assert policy["include_recent_history"] is False
        assert policy["antecedent_status"] == status
        assert policy["reason_code"] == "semantic_dialogue_result_is_scoped_context"


def test_verified_adjacent_exchange_keeps_provider_history_when_archive_is_ambiguous():
    policy = provider_history_policy(
        "ambiguous",
        {"status": "uncertain", "kind": "uncertain"},
        adjacent_question_relation_status="selected",
    )

    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "verified_adjacent_exchange_overrides_archive_scope"
    assert policy["antecedent_status"] == "ambiguous"
    assert policy["max_history_messages"] == 2


def test_verified_adjacent_exchange_overrides_archive_no_match():
    policy = provider_history_policy(
        "no_semantic_match",
        {"status": "uncertain", "kind": "uncertain"},
        adjacent_question_relation_status="selected",
    )

    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "verified_adjacent_exchange_overrides_archive_scope"
    assert policy["antecedent_status"] == "no_semantic_match"
    assert policy["max_history_messages"] == 2


def test_related_adjacent_topic_keeps_exchange_when_antecedent_is_ambiguous():
    policy = provider_history_policy(
        "ambiguous",
        {"status": "classified", "kind": "topic"},
        adjacent_question_relation_status="related_topic_only",
    )

    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "related_adjacent_topic_keeps_exchange_available"
    assert policy["max_history_messages"] == 2


def test_generic_topic_with_unresolved_relation_keeps_only_adjacent_exchange():
    history = [
        {"role": "user", "content": "An older unrelated question."},
        {"role": "assistant", "content": "An older unrelated answer."},
        {"role": "user", "content": "Tell me about your feelings."},
        {"role": "assistant", "content": "I feel steady and curious right now."},
    ]
    policy = provider_history_policy(
        "not_admitted",
        {"status": "classified", "kind": "topic", "margin": 0.0361},
        adjacent_question_relation_status="no_semantic_match",
    )

    bounded = recent_dialogue_messages(
        history,
        "Please phrase that more naturally.",
        max_messages=int(policy["max_history_messages"]),
    )

    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "unresolved_adjacent_topic_keeps_exchange_available"
    assert policy["max_history_messages"] == 2
    assert bounded == history[-2:]


def test_semantically_independent_topic_still_omits_adjacent_history():
    policy = provider_history_policy(
        "not_admitted",
        {"status": "classified", "kind": "independent_topic"},
        adjacent_question_relation_status="no_semantic_match",
    )

    assert policy["include_recent_history"] is False
    assert policy["reason_code"] == "adjacent_semantic_relation_not_found"
    assert "max_history_messages" not in policy


def test_unavailable_dialogue_resolution_preserves_native_history():
    for status in ("", "unavailable", "embedding_failed", "not_attempted"):
        policy = provider_history_policy(status)
        assert policy["include_recent_history"] is True
        assert policy["reason_code"] == "semantic_dialogue_result_unavailable_or_not_attempted"


def test_delegated_conversation_choice_is_self_contained():
    policy = provider_history_policy(
        "not_attempted",
        {"status": "classified", "kind": "delegated_choice"},
    )
    assert policy["include_recent_history"] is False
    assert policy["reason_code"] == "delegated_choice_is_self_contained"
    assert policy["max_history_messages"] == 0


def test_prior_answer_content_recall_keeps_only_the_immediate_exchange():
    history = [
        {"role": "user", "content": "An older unrelated question."},
        {"role": "assistant", "content": "An older unrelated answer."},
        {"role": "user", "content": "Give me one sentence about a blue lantern."},
        {"role": "assistant", "content": "A blue ceramic lantern glows beside the window."},
    ]
    policy = provider_history_policy(
        "no_semantic_match",
        {"status": "classified", "kind": "prior_answer_content_recall"},
        adjacent_question_relation_status="no_semantic_match",
    )

    bounded = recent_dialogue_messages(
        history, "What did you just describe?",
        max_messages=int(policy["max_history_messages"]),
    )

    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "prior_answer_content_recall_uses_adjacent_exchange"
    assert bounded == history[-2:]


def test_prior_answer_content_recall_routes_without_similarity_selected_antecedent():
    route = arbitrate_dialogue_response_route(
        "general_chat",
        response_revision=False,
        has_exchange=True,
        antecedent_selected=False,
        semantic_dialogue_act="prior_answer_content_recall",
    )

    assert route["route"] == "dialogue_response_revision"
    assert route["antecedent_selected"] is False
    assert route["reason_code"] == "classified_prior_answer_content_recall"


def test_social_checkin_keeps_only_the_adjacent_correction_exchange():
    history = [
        {"role": "user", "content": "An earlier unrelated discussion."},
        {"role": "assistant", "content": "A long response on another subject."},
        {
            "role": "user",
            "content": "Please speak about yourself in first person, not as Lumina.",
        },
        {
            "role": "assistant",
            "content": "Understood. I will answer as myself in first person.",
        },
    ]
    policy = provider_history_policy(
        "not_attempted", {"status": "classified", "kind": "social"},
    )

    bounded = recent_dialogue_messages(
        history,
        "How are you doing today?",
        max_messages=int(policy["max_history_messages"]),
    )

    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "social_check_in_uses_adjacent_exchange"
    assert policy["max_history_messages"] == 2
    assert bounded == history[-2:]
    assert "earlier unrelated discussion" not in " ".join(
        item["content"] for item in bounded
    )


def test_source_bounded_recall_uses_ranked_user_evidence_without_mixed_history():
    policy = provider_history_policy(
        "not_attempted",
        {"status": "uncertain", "kind": "retrieval"},
        source_bounded_recall=True,
    )
    assert policy["include_recent_history"] is False
    assert policy["reason_code"] == "source_bounded_recall_uses_user_candidates"
    assert policy["max_history_messages"] == 0


def test_ambiguous_retrieval_keeps_dialogue_when_memory_intent_is_uncertain():
    history = [
        {"role": "user", "content": "An earlier unrelated question."},
        {"role": "assistant", "content": "An earlier unrelated answer."},
        {"role": "user", "content": "Choose one concrete topic for us to discuss."},
        {"role": "assistant", "content": "I suggest semantic memory and how it shapes learning."},
    ]
    policy = provider_history_policy(
        "unavailable",
        {"status": "classified", "kind": "retrieval"},
        adjacent_question_relation_status="no_semantic_match",
        memory_profile_intent_status="intent_uncertain",
    )

    bounded = recent_dialogue_messages(
        history,
        "Why did you choose that topic?",
        max_messages=int(policy["max_history_messages"]),
    )

    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "ambiguous_retrieval_keeps_recent_dialogue"
    assert policy["max_history_messages"] == 6
    assert bounded == history


def test_confident_source_bounded_recall_still_excludes_mixed_dialogue():
    policy = provider_history_policy(
        "not_attempted",
        {"status": "classified", "kind": "retrieval"},
        adjacent_question_relation_status="no_semantic_match",
        source_bounded_recall=True,
        memory_profile_intent_status="history_recall",
    )
    assert policy["include_recent_history"] is False
    assert policy["reason_code"] == "source_bounded_recall_uses_user_candidates"
    assert policy["max_history_messages"] == 0


def test_uncertain_speech_act_keeps_bounded_dialogue_when_relation_is_unproven():
    uncertain = {"status": "uncertain", "kind": "uncertain"}
    for antecedent_status in ("selected", "ambiguous", "no_semantic_match", "not_admitted"):
        policy = provider_history_policy(
            antecedent_status,
            uncertain,
            adjacent_question_relation_status="related_topic_only",
        )
        assert policy["include_recent_history"] is True
        assert policy["reason_code"] == "uncertain_turn_needs_recent_dialogue"

    independent = provider_history_policy(
        "no_semantic_match",
        {"status": "classified", "kind": "independent_topic"},
        adjacent_question_relation_status="related_topic_only",
    )
    assert independent["include_recent_history"] is False

    no_match_independent = provider_history_policy(
        "not_attempted", uncertain,
        adjacent_question_relation_status="no_semantic_match",
    )
    assert no_match_independent == {
        "include_recent_history": True,
        "reason_code": "uncertain_turn_needs_recent_dialogue",
        "antecedent_status": "not_attempted",
        "max_history_messages": 6,
    }


def test_uncertain_leading_follow_up_keeps_bounded_history_after_detour():
    semantic_kind = {
        "status": "uncertain",
        "kind": "uncertain",
        "scores": {"topic": 0.62, "follow_up": 0.67, "self_report": 0.65},
    }
    policy = provider_history_policy(
        "no_semantic_match",
        semantic_kind,
        adjacent_question_relation_status="no_semantic_match",
    )
    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "uncertain_turn_needs_recent_dialogue"
    assert policy["max_history_messages"] == 6

    history = [
        {"role": "user", "content": "What was your focus earlier?"},
        {"role": "assistant", "content": "I confronted a gap."},
        {"role": "user", "content": "What is on your mind now?"},
        {"role": "assistant", "content": "My current focus is goal_pressure."},
    ]
    bounded = recent_dialogue_messages(
        history,
        "Why is that on your mind?",
        max_messages=int(policy["max_history_messages"]),
    )
    assert bounded == history
    assert bounded == history


def test_classified_follow_up_keeps_adjacent_exchange_when_nomic_finds_no_match():
    policy = provider_history_policy(
        "no_semantic_match",
        {"status": "classified", "kind": "follow_up"},
        adjacent_question_relation_status="no_semantic_match",
    )
    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "classified_follow_up_uses_immediate_exchange"
    assert policy["max_history_messages"] == 2

    exchange = [
        {"role": "user", "content": "What is on your mind right now?"},
        {"role": "assistant", "content": "My current focus is goal_pressure."},
    ]
    bounded = recent_dialogue_messages(
        exchange, "Tell me more about it.",
        max_messages=int(policy["max_history_messages"]),
    )
    assert bounded == exchange


def test_classified_follow_up_keeps_adjacent_exchange_even_when_archive_candidate_was_selected():
    policy = provider_history_policy(
        "selected",
        {"status": "classified", "kind": "follow_up"},
        adjacent_question_relation_status="no_semantic_match",
    )
    assert policy["include_recent_history"] is True
    assert policy["reason_code"] == "classified_follow_up_uses_immediate_exchange"
    assert policy["antecedent_status"] == "selected"
    assert policy["max_history_messages"] == 2


def test_linked_prior_affect_context_keeps_bounded_history_for_nonadjacent_source():
    policy = provider_history_policy(
        "ambiguous",
        {"status": "classified", "kind": "unavailable"},
        adjacent_question_relation_status="no_semantic_match",
        linked_prior_affect_context=True,
    )
    assert policy == {
        "include_recent_history": True,
        "reason_code": "linked_prior_affect_keeps_bounded_dialogue",
        "antecedent_status": "ambiguous",
        "max_history_messages": 6,
    }

    history = [
        {"role": "user", "content": "older affect topic"},
        {"role": "assistant", "content": "older broad interpretation"},
        {"role": "user", "content": "How are you feeling now?"},
        {"role": "assistant", "content": "Channels are stable; no cause was linked."},
    ]
    bounded = recent_dialogue_messages(
        history,
        "What caused the state you just reported?",
        max_messages=int(policy["max_history_messages"]),
    )
    assert bounded == history


def test_classified_follow_up_attaches_immediate_exchange_as_unverified_capsule():
    adjacent_exchange = {
        "question_text": "What is on your mind right now?",
        "answer_text": "My current focus is: goal_pressure.",
        "user_source_ref": "user-ref",
        "assistant_source_ref": "assistant-ref",
    }

    assert should_attach_previous_round_capsule(
        {"status": "kept"}, adjacent_exchange,
        semantic_turn_kind={"status": "classified", "kind": "follow_up"},
        antecedent_resolution_status="no_semantic_match",
        adjacent_exchange_relation_status="no_semantic_match",
        is_immediate_exchange=True,
    )
    capsule = previous_round_continuity_capsule(adjacent_exchange)
    assert "User asked: What is on your mind right now?" in capsule
    assert "Lumina replied: My current focus is: goal_pressure." in capsule
    assert "assistant claims are unverified" in capsule


def test_delegated_choice_ignores_unrelated_immediate_exchange():
    adjacent_exchange = {
        "question_text": "Decide which subject we can speak about together.",
        "answer_text": "The word subject can mean a grammatical subject or a person under authority.",
        "user_source_ref": "user-ref",
        "assistant_source_ref": "assistant-ref",
    }

    assert not should_attach_previous_round_capsule(
        {"status": "deferred_to_dialogue"}, adjacent_exchange,
        semantic_turn_kind={"status": "classified", "kind": "delegated_choice"},
        antecedent_resolution_status="no_semantic_match",
        adjacent_exchange_relation_status="no_semantic_match",
        is_immediate_exchange=True,
    )
    assert not should_attach_previous_round_capsule(
        {"status": "deferred_to_dialogue"}, adjacent_exchange,
        semantic_turn_kind={"status": "classified", "kind": "delegated_choice"},
        antecedent_resolution_status="no_semantic_match",
        is_immediate_exchange=False,
    )
    assert provider_history_policy(
        "no_semantic_match",
        {"status": "classified", "kind": "delegated_choice"},
        adjacent_question_relation_status="no_semantic_match",
    )["include_recent_history"] is False

    scope = current_turn_scope_instruction(
        {"status": "classified", "kind": "delegated_choice"},
        has_recent_dialogue=True,
        previous_assistant_reply=adjacent_exchange["answer_text"],
    )
    assert "preserve the user's aim" in scope
    assert "unverified context" in scope
    assert adjacent_exchange["answer_text"] in scope


def test_classified_follow_up_does_not_use_archive_as_adjacent_fallback():
    archive_exchange = {
        "source_kind": "archive_summary",
        "archived_summary": "An older focus discussion.",
    }

    assert not should_attach_previous_round_capsule(
        {"status": "kept"}, archive_exchange,
        semantic_turn_kind={"status": "classified", "kind": "follow_up"},
        antecedent_resolution_status="no_semantic_match",
        is_immediate_exchange=True,
    )

    older_selected_exchange = {
        "question_text": "What was my earlier focus?",
        "answer_text": "The earlier topic was certainty.",
    }
    assert not should_attach_previous_round_capsule(
        {"status": "kept"}, older_selected_exchange,
        semantic_turn_kind={"status": "classified", "kind": "follow_up"},
        antecedent_resolution_status="no_semantic_match",
        is_immediate_exchange=False,
    )


def test_uncertain_non_follow_up_keeps_older_topic_in_bounded_dialogue():
    history = [
        {"role": "user", "content": "For a fictional example, the lighthouse is named Selene and its light is green."},
        {"role": "assistant", "content": "Noted."},
        {"role": "user", "content": "Give me one easy idea for gardening in a pot."},
        {"role": "assistant", "content": "Plant mint in a pot with drainage holes."},
    ]
    policy = provider_history_policy(
        "no_semantic_match",
        {
            "status": "uncertain",
            "kind": "uncertain",
            "scores": {"topic": 0.67, "follow_up": 0.62, "self_report": 0.65},
        },
        adjacent_question_relation_status="no_semantic_match",
    )
    assert policy == {
        "include_recent_history": True,
        "reason_code": "uncertain_turn_needs_recent_dialogue",
        "antecedent_status": "no_semantic_match",
        "max_history_messages": 6,
    }
    bounded = recent_dialogue_messages(
        history,
        "Returning to our fictional example, what is the lighthouse called and what color is its light?",
        max_chars=4_800,
        max_messages=int(policy["max_history_messages"]),
        max_message_chars=1_800,
    )
    assert bounded == history
    assert "lighthouse is named Selene" in bounded[0]["content"]


def test_focus_follow_up_suppresses_unrequested_episodic_recall_but_keeps_explicit_recall():
    assert should_suppress_episodic_memory_for_focus_dialogue(
        focus_dialogue_generation=True,
        explicit_memory_recall=False,
    )
    assert not should_suppress_episodic_memory_for_focus_dialogue(
        focus_dialogue_generation=True,
        explicit_memory_recall=True,
    )
    assert not should_suppress_episodic_memory_for_focus_dialogue(
        focus_dialogue_generation=False,
        explicit_memory_recall=False,
    )


def test_unresolved_dialogue_prefers_recent_history_without_disabling_memory_routes():
    uncertain = {"status": "uncertain", "kind": "uncertain"}
    assert should_suppress_unrelated_memory_for_uncertain_dialogue(
        uncertain, has_recent_dialogue=True, explicit_memory_recall=False,
    )
    assert not should_suppress_unrelated_memory_for_uncertain_dialogue(
        uncertain, has_recent_dialogue=True, explicit_memory_recall=True,
    )
    assert not should_suppress_unrelated_memory_for_uncertain_dialogue(
        uncertain, has_recent_dialogue=False, explicit_memory_recall=False,
    )
    assert not should_suppress_unrelated_memory_for_uncertain_dialogue(
        {"status": "classified", "kind": "social"},
        has_recent_dialogue=True, explicit_memory_recall=False,
    )
    assert not should_suppress_unrelated_memory_for_uncertain_dialogue(
        uncertain, has_recent_dialogue=True, explicit_memory_recall=False,
        peer_dialogue=True,
    )
    assert should_suppress_unrelated_memory_for_uncertain_dialogue(
        {"status": "classified", "kind": "selection"},
        has_recent_dialogue=True,
        explicit_memory_recall=False,
    )
    assert should_suppress_unrelated_memory_for_uncertain_dialogue(
        {"status": "classified", "kind": "social"},
        has_recent_dialogue=True,
        explicit_memory_recall=False,
        resolved_contextual_dialogue_selection=True,
    )
    assert not should_suppress_unrelated_memory_for_uncertain_dialogue(
        {"status": "classified", "kind": "social"},
        has_recent_dialogue=True,
        explicit_memory_recall=True,
        resolved_contextual_dialogue_selection=True,
    )


def test_unresolved_dialogue_keeps_user_sources_and_personal_facts_only():
    candidates = [
        {"memory_tier": "episodic", "text": "Assistant statement from an older turn."},
        {"memory_tier": "personal", "text": "User's preferred language is French."},
        {"retrieval_lane": "user_authored", "text": "An older unrelated user message."},
    ]

    assert scope_memory_candidates_to_recent_dialogue(
        candidates, dialogue_is_primary=True,
    ) == [candidates[1], candidates[2]]
    assert scope_memory_candidates_to_recent_dialogue(
        candidates, dialogue_is_primary=False,
    ) == candidates


def test_contextual_selection_prompt_authorizes_only_options_in_active_offer():
    instruction = dialogue_source_authority_instruction(
        resolved_contextual_dialogue_selection=True,
    )
    assert "Choose only among the options in that offer." in instruction
    assert "Older episodic memories cannot add or replace an offered option." in instruction
    assert "semantic act is unresolved" not in instruction


def test_unresolved_dialogue_prompt_keeps_role_specific_source_authority():
    instruction = dialogue_source_authority_instruction(
        resolved_contextual_dialogue_selection=False,
    )
    assert "semantic act is unresolved" in instruction
    assert "what the user said" in instruction
    assert "what Lumina previously said" in instruction


def test_prompt_builder_receives_full_semantic_classification_for_memory_scope():
    from pathlib import Path

    source_path = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    source = source_path.read_text(encoding="utf-8")
    assert "semantic_turn_kind=_effective_dialogue_turn_kind," in source
    assert "conversation_history=_history_messages," in source
    assert "resolved_contextual_dialogue_selection=bool(" in source
    assert "dialogue_is_primary=_suppress_unrelated_dialogue_memory," in source
    assert "dialogue_source_authority_instruction(" in source


def test_classified_selection_always_resolves_from_role_tagged_dialogue():
    for status in ("selected", "ambiguous", "no_semantic_match", "not_admitted"):
        policy = provider_history_policy(
            status, {"status": "classified", "kind": "selection"},
        )

        assert policy["include_recent_history"] is True
        assert policy["antecedent_status"] == status
        assert policy["reason_code"] == "selection_uses_role_tagged_dialogue"
        assert policy["max_history_messages"] == 2

    # A clear independent topic still must not inherit stale history.
    assert provider_history_policy(
        "no_semantic_match", {"status": "classified", "kind": "independent_topic"},
    )["include_recent_history"] is False


def test_classified_delegated_choice_is_self_contained():
    policy = provider_history_policy(
        "not_attempted", {"status": "classified", "kind": "delegated_choice"},
    )

    assert policy["include_recent_history"] is False
    assert policy["reason_code"] == "delegated_choice_is_self_contained"
    assert policy["max_history_messages"] == 0


def test_uncertain_choice_is_resolved_from_strong_prior_request_context():
    decision = resolve_contextual_dialogue_selection(
        {
            "status": "uncertain",
            "kind": "uncertain",
            "top_kind": "delegated_choice",
            "top_similarity": 0.6932,
            "scores": {"delegated_choice": 0.6932, "selection": 0.6805},
        },
        {
            "status": "no_semantic_match",
            "question_similarity": 0.7433,
            "answer_similarity": 0.6267,
            "answer_segment_count": 3,
            "source_ref": "a" * 20,
            "answer_source_ref": "b" * 20,
        },
        has_exchange=True,
    )

    assert decision["status"] == "contextual_selection"
    assert decision["reason_code"] == "uncertain_choice_candidate_linked_to_active_request"
    assert decision["candidate_kind"] == "delegated_choice"
    assert decision["question_answer_gap"] == 0.1166


def test_uncertain_choice_context_route_requires_converging_semantic_evidence():
    semantic = {
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.6932, "selection": 0.6805},
    }
    relation = {
        "status": "no_semantic_match",
        "question_similarity": 0.7433,
        "answer_similarity": 0.6267,
        "answer_segment_count": 3,
    }

    assert resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=False,
    )["reason_code"] == "no_preceding_exchange"
    assert resolve_contextual_dialogue_selection(
        {**semantic, "top_kind": "topic"}, relation, has_exchange=True,
    )["reason_code"] == "no_selection_like_semantic_candidate"
    assert resolve_contextual_dialogue_selection(
        semantic,
        {**relation, "question_similarity": 0.69},
        has_exchange=True,
    )["reason_code"] == "prior_user_request_relation_below_floor"
    assert resolve_contextual_dialogue_selection(
        semantic,
        {**relation, "answer_similarity": 0.72},
        has_exchange=True,
    )["reason_code"] == "prior_request_not_stronger_than_answer_relation"
    one_segment = resolve_contextual_dialogue_selection(
        semantic,
        {**relation, "answer_segment_count": 1},
        has_exchange=True,
    )
    assert one_segment["status"] == "contextual_selection"
    assert one_segment["reason_code"] == "uncertain_choice_candidate_linked_to_active_request"
    weak_single_segment = resolve_contextual_dialogue_selection(
        semantic,
        {
            **relation,
            "question_similarity": 0.7433,
            "answer_similarity": 0.72,
            "answer_segment_count": 1,
        },
        has_exchange=True,
    )
    assert weak_single_segment["status"] == "not_resolved"
    assert weak_single_segment["reason_code"] == "prior_request_not_stronger_than_answer_relation"


def test_classified_delegated_choice_uses_open_dialogue_when_semantic_link_is_strong():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.6932, "selection": 0.6805},
    }
    relation = {
        "status": "no_semantic_match",
        "question_similarity": 0.7433,
        "answer_similarity": 0.6267,
        "answer_segment_count": 3,
        "source_ref": "a" * 20,
        "answer_source_ref": "b" * 20,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "contextual_selection"
    assert decision["candidate_kind"] == "delegated_choice"
    assert decision["reason_code"] == "classified_delegated_choice_linked_to_active_request"
    effective = {**semantic, "status": "classified", "kind": "selection"}
    history_policy = provider_history_policy(
        "no_semantic_match",
        effective,
        adjacent_question_relation_status="no_semantic_match",
    )
    assert history_policy["include_recent_history"] is True
    assert history_policy["reason_code"] == "selection_uses_role_tagged_dialogue"


def test_competing_selection_centroid_links_revision_neartie_to_prior_offer():
    semantic = {
        "status": "classified",
        "kind": "prior_answer_revision",
        "scores": {
            "prior_answer_revision": 0.7656,
            "selection": 0.7148,
            "follow_up": 0.7038,
        },
    }
    relation = {
        "status": "no_semantic_match",
        "question_similarity": 0.672,
        "answer_similarity": 0.6364,
        "answer_segment_count": 3,
        "source_ref": "prior-user-question",
        "answer_source_ref": "prior-assistant-offer",
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "contextual_selection"
    assert decision["candidate_kind"] == "selection"
    assert decision["reason_code"] == (
        "competitive_selection_candidate_linked_to_active_assistant_offer"
    )


def test_competing_selection_centroid_does_not_override_clear_answer_revision():
    semantic = {
        "status": "classified",
        "kind": "prior_answer_revision",
        "scores": {
            "prior_answer_revision": 0.8234,
            "selection": 0.6517,
            "prior_answer_content_recall": 0.7498,
        },
    }
    strong_relation = {
        "status": "selected",
        "question_similarity": 0.84,
        "answer_similarity": 0.82,
        "answer_segment_count": 3,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, strong_relation, has_exchange=True,
    )

    assert decision["status"] == "not_resolved"
    assert decision["reason_code"] == (
        "revision_selection_competition_not_corroborated_by_offer"
    )


def test_competing_selection_centroid_requires_multiple_offer_segments():
    semantic = {
        "status": "classified",
        "kind": "prior_answer_revision",
        "scores": {"prior_answer_revision": 0.7656, "selection": 0.7148},
    }
    relation = {
        "status": "no_semantic_match",
        "question_similarity": 0.672,
        "answer_similarity": 0.6364,
        "answer_segment_count": 1,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "not_resolved"
    assert decision["reason_code"] == (
        "revision_selection_competition_not_corroborated_by_offer"
    )


def test_classified_delegated_choice_accepts_strong_relation_to_prior_assistant_offer():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.81, "selection": 0.77},
    }
    relation = {
        "status": "selected",
        "question_similarity": 0.43,
        "answer_similarity": 0.86,
        # A prose offer can contain several options in one sentence.
        "answer_segment_count": 1,
        "source_ref": "a" * 20,
        "answer_source_ref": "b" * 20,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "contextual_selection"
    assert decision["reason_code"] == (
        "classified_delegated_choice_linked_to_active_assistant_reply"
    )
    effective = {**semantic, "status": "classified", "kind": "selection"}
    policy = provider_history_policy(
        "selected", effective, adjacent_question_relation_status="selected",
    )
    assert policy["include_recent_history"] is True
    assert policy["max_history_messages"] == 2


def test_classified_selection_links_to_strongly_related_active_assistant_offer():
    semantic = {
        "status": "classified",
        "kind": "selection",
        "top_kind": "selection",
        "scores": {"selection": 0.79, "delegated_choice": 0.72},
    }
    relation = {
        "status": "selected",
        "question_similarity": 0.61,
        "answer_similarity": 0.82,
        "answer_segment_count": 2,
        "source_ref": "active-question-ref",
        "answer_source_ref": "active-offer-ref",
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "contextual_selection"
    assert decision["candidate_kind"] == "selection"
    assert decision["reason_code"] == (
        "classified_selection_linked_to_active_assistant_reply"
    )
    effective = {**semantic, "contextual_resolution": "adjacent_request_relation"}
    policy = provider_history_policy(
        "selected", effective, adjacent_question_relation_status="selected",
    )
    assert policy["include_recent_history"] is True
    assert policy["max_history_messages"] == 2


def test_classified_selection_does_not_link_to_weak_active_assistant_relation():
    semantic = {
        "status": "classified",
        "kind": "selection",
        "top_kind": "selection",
        "scores": {"selection": 0.79, "delegated_choice": 0.72},
    }
    relation = {
        "status": "selected",
        "question_similarity": 0.61,
        "answer_similarity": 0.74,
        "answer_segment_count": 2,
        "source_ref": "active-question-ref",
        "answer_source_ref": "active-offer-ref",
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "not_resolved"
    assert decision["reason_code"] == (
        "selected_reply_relation_not_sufficient_for_choice_context"
    )


def test_classified_delegated_choice_accepts_live_moderate_reply_margin():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.8018, "selection": 0.74},
    }
    relation = {
        "status": "no_semantic_match",
        "question_similarity": 0.5156,
        "answer_similarity": 0.5692,
        "relation_margin": 0.0536,
        "answer_segment_count": 1,
        "source_ref": "prior-user-offer",
        "answer_source_ref": "prior-assistant-options",
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "contextual_selection"
    assert decision["reason_code"] == (
        "classified_delegated_choice_linked_by_reply_margin"
    )
    effective = {**semantic, "status": "classified", "kind": "selection"}
    policy = provider_history_policy(
        "no_semantic_match",
        effective,
        adjacent_question_relation_status="no_semantic_match",
    )
    assert policy["include_recent_history"] is True
    assert policy["max_history_messages"] == 2


def test_classified_delegated_choice_rejects_moderate_reply_without_margin():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.8018, "selection": 0.74},
    }
    relation = {
        "status": "no_semantic_match",
        "question_similarity": 0.56,
        "answer_similarity": 0.5692,
        "relation_margin": 0.0092,
        "answer_segment_count": 1,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "not_resolved"
    assert decision["reason_code"] == "prior_user_request_relation_below_floor"


def test_classified_delegated_choice_can_follow_related_topic_only_with_strong_request_link():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.7864, "selection": 0.7264},
    }
    relation = {
        "status": "related_topic_only",
        "question_similarity": 0.8676,
        "answer_similarity": 0.5899,
        "answer_segment_count": 3,
        "source_ref": "active-user-request",
        "answer_source_ref": "active-assistant-offer",
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "contextual_selection"
    assert decision["reason_code"] == "classified_delegated_choice_linked_to_active_request"
    assert decision["source_ref"] == "active-user-request"
    assert decision["answer_source_ref"] == "active-assistant-offer"
    effective = {**semantic, "status": "classified", "kind": "selection"}
    policy = provider_history_policy(
        "no_semantic_match",
        effective,
        adjacent_question_relation_status="related_topic_only",
    )
    assert policy["include_recent_history"] is True
    assert policy["max_history_messages"] == 2
    offer = "We could discuss neural networks and artistic perception, or long-term memory."
    scope = current_turn_scope_instruction(
        effective, has_recent_dialogue=True, previous_assistant_reply=offer,
        selection_without_source=True,
    )
    assert offer in scope


def test_related_topic_only_does_not_resolve_choice_without_strong_request_similarity():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.7864, "selection": 0.7264},
    }
    relation = {
        "status": "related_topic_only",
        "question_similarity": 0.70,
        "answer_similarity": 0.5899,
        "answer_segment_count": 3,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "not_resolved"
    assert decision["reason_code"] == "prior_user_request_relation_below_floor"


def test_prose_offer_followup_is_not_lost_when_answer_is_one_sentence():
    class FakeEmbedder:
        def encode_interactive_with_metadata(self, values):
            similarities = [1.0, 0.43, 0.86, 0.86]
            vectors = [[score, (1.0 - score * score) ** 0.5] for score in similarities]
            return vectors, "nomic_v1.5"

    prior_question = (
        "For a concrete conversation, offer me three concrete astronomy topics "
        "to discuss. Do not start one yet."
    )
    prior_answer = (
        "Here are three concrete astronomy topics we could explore: the lifecycle and "
        "characteristics of red dwarf stars, the mechanics of the James Webb "
        "Space Telescope's mid-infrared camera, or the current evidence "
        "surrounding the existence of rogue planets drifting through "
        "interstellar space."
    )
    current_input = "Choose one and begin discussing it."
    relation = resolve_semantic_adjacent_user_question(
        current_input, prior_question, prior_answer=prior_answer,
        embedder=FakeEmbedder(),
    )
    decision = resolve_contextual_dialogue_selection(
        {
            "status": "classified",
            "kind": "delegated_choice",
            "top_kind": "delegated_choice",
            "scores": {"delegated_choice": 0.81, "selection": 0.77},
        },
        relation,
        has_exchange=True,
    )

    assert relation["status"] == "selected"
    assert relation["answer_segment_count"] == 1
    assert decision["status"] == "contextual_selection"


def test_classified_delegated_choice_rejects_weak_selected_reply_relation():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.81, "selection": 0.77},
    }
    relation = {
        "status": "selected",
        "question_similarity": 0.43,
        "answer_similarity": 0.71,
        "answer_segment_count": 3,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "not_resolved"
    assert decision["reason_code"] == (
        "selected_reply_relation_not_sufficient_for_choice_context"
    )


def test_classified_delegated_choice_without_strong_dialogue_link_stays_self_contained():
    semantic = {
        "status": "classified",
        "kind": "delegated_choice",
        "top_kind": "delegated_choice",
        "scores": {"delegated_choice": 0.6932, "selection": 0.6805},
    }
    relation = {
        "status": "no_semantic_match",
        "question_similarity": 0.69,
        "answer_similarity": 0.62,
        "answer_segment_count": 3,
    }

    decision = resolve_contextual_dialogue_selection(
        semantic, relation, has_exchange=True,
    )

    assert decision["status"] == "not_resolved"
    assert decision["reason_code"] == "prior_user_request_relation_below_floor"
    history_policy = provider_history_policy(
        "no_semantic_match", semantic,
        adjacent_question_relation_status="no_semantic_match",
    )
    assert history_policy["include_recent_history"] is False
    assert history_policy["reason_code"] == "delegated_choice_is_self_contained"


def test_semantic_antecedent_resolver_does_not_force_a_weak_match():
    class FakeEmbedder:
        def encode_interactive_with_metadata(self, values):
            return [[1.0, 0.0], *([[0.2, 0.98]] * (len(values) - 1))], "test-space"

    result = resolve_semantic_assistant_antecedent(
        "a new unrelated question",
        [{"role": "assistant", "content": "An earlier unrelated response."}],
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "no_semantic_match"
    assert not result["passage"]


def test_uncertain_semantic_match_must_also_relate_to_its_source_user_question():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "what is the chemical symbol for silver" in normalized:
                    vectors.append([1.0, 0.0])
                elif "gold has the chemical symbol au" in normalized:
                    # The answer is semantically close by topic, but the
                    # exchange itself was about gold, not the current query.
                    vectors.append([0.99, 0.10])
                elif "what is the chemical symbol for gold" in normalized:
                    vectors.append([0.10, 0.99])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    history = [
        {"role": "user", "content": "Give me three astronomy topics to discuss."},
        {"role": "assistant", "content": "A: stars. B: planets. C: galaxies."},
        {"role": "user", "content": "What is the chemical symbol for gold?"},
        {"role": "assistant", "content": "Gold has the chemical symbol Au."},
    ]
    result = resolve_semantic_assistant_antecedent(
        "What is the chemical symbol for silver?",
        history,
        embedder=FakeEmbedder(),
        require_source_question_relation=True,
    )

    assert result["status"] == "no_semantic_match"
    assert result["reason_code"] == "source_question_relation_below_threshold"
    assert result["similarity"] is not None and result["similarity"] > 0.9
    assert result["source_question_similarity"] is not None
    assert result["source_question_similarity"] < 0.82
    assert result["passage"] == ""


def test_unrelated_active_candidate_does_not_block_relevant_archive_candidate():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "where did i place the copper compass" in normalized:
                    vectors.append([1.0, 0.0])
                elif "misleading active passage" in normalized:
                    vectors.append([0.98, 0.2])
                elif "archived user fact" in normalized:
                    vectors.append([0.95, 0.312])
                elif "what is the opposite of cold" in normalized:
                    vectors.append([0.0, 1.0])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    result = resolve_semantic_assistant_antecedent(
        "Where did I place the copper compass?",
        [
            {"role": "user", "content": "What is the opposite of cold?"},
            {"role": "assistant", "content": (
                "A misleading active passage says the copper compass was on a desk."
            )},
        ],
        archived_context=(
            "Archived user fact: the copper compass was beneath the red notebook."
        ),
        require_source_question_relation=True,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["source_kind"] == "archive_summary"
    assert "beneath the red notebook" in result["passage"]
    assert result["source_question_rejected_count"] == 1
    assert result["eligible_candidate_count"] == 1


def test_close_archive_and_active_matches_reach_generation_with_provenance():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if "where did i place the copper compass" in normalized:
                    vectors.append([1.0, 0.0])
                elif "assistant refusal" in normalized:
                    vectors.append([0.99, 0.141])
                elif "archived user location" in normalized:
                    vectors.append([0.98, 0.199])
                elif "where did i place the copper compass" in normalized:
                    vectors.append([1.0, 0.0])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    result = resolve_semantic_assistant_antecedent(
        "Where did I place the copper compass?",
        [
            {"role": "user", "content": "Where did I place the copper compass?"},
            {"role": "assistant", "content": "Assistant refusal: the record does not specify."},
        ],
        archived_context=(
            "Archived user location: the copper compass was beneath the red notebook."
        ),
        require_source_question_relation=True,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "ambiguous"
    supporting = result["supporting_candidates"]
    assert [item["source_kind"] for item in supporting] == [
        "active_dialogue", "archive_summary",
    ]
    exchange = {"source_kind": "semantic_candidate_set", "supporting_candidates": supporting}
    capsule = previous_round_continuity_capsule(exchange)
    assert "Assistant refusal" in capsule
    assert "beneath the red notebook" in capsule
    assert "User-authored statements record what the user said" in capsule
    assert should_attach_previous_round_capsule(
        {"status": "kept"}, exchange,
        semantic_turn_kind={"status": "classified", "kind": "selection"},
        antecedent_resolution_status="ambiguous",
    )
    instruction = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        antecedent_resolution_status="ambiguous",
        related_candidates_available=True,
    )
    assert "labeled candidate set is supplied below" in instruction


def test_selection_resolver_returns_full_offered_option_set_not_one_sentence():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if normalized == "choose option b":
                    vectors.append([1.0, 0.0])
                elif "exoplanet atmospheres" in normalized:
                    vectors.append([0.97, 0.24])
                else:
                    vectors.append([0.0, 1.0])
            return vectors, self.embedding_space_id

    option_set = (
        "Here are three subjects in astronomy.\n"
        "A. Exoplanet Atmospheres\n"
        "B. Galactic Evolution\n"
        "C. Dark Matter Halos"
    )
    history = [
        {"role": "user", "content": "Suggest three astronomy topics."},
        {"role": "assistant", "content": option_set},
        {"role": "user", "content": "What is photosynthesis?"},
        {"role": "assistant", "content": "Plants convert light into chemical energy."},
    ]
    result = resolve_semantic_assistant_antecedent(
        "Choose option B",
        history,
        embedder=FakeEmbedder(),
        preserve_source_message=True,
    )

    assert result["status"] == "selected"
    assert result["passage"] == option_set
    assert "B. Galactic Evolution" in result["passage"]


def test_selection_resolver_never_uses_compressed_archive_as_option_source():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if normalized == "i choose b. make it now.":
                    vectors.append([1.0, 0.0])
                elif "b. write a haiku about a violet whale" in normalized:
                    vectors.append([0.90, 0.436])
                elif "archived note about a different option" in normalized:
                    # Demonstrate that semantic similarity cannot make this
                    # compressed, non-verbatim text authoritative for a choice.
                    vectors.append([0.99, 0.141])
                else:
                    vectors.append([0.10, 0.995])
            return vectors, self.embedding_space_id

    option_set = (
        "Choose one creative task:\n"
        "A. Explain lunar eclipses.\n"
        "B. Write a haiku about a violet whale circling a moonlit tower.\n"
        "C. Suggest a lentil soup recipe."
    )
    result = resolve_semantic_assistant_antecedent(
        "I choose B. Make it now.",
        [
            {"role": "user", "content": "Give me three options."},
            {"role": "assistant", "content": option_set},
            {"role": "user", "content": "What is Norway's capital?"},
            {"role": "assistant", "content": "Oslo."},
            {"role": "user", "content": "What is 16 times 12?"},
            {"role": "assistant", "content": "192."},
            {"role": "user", "content": "At what temperature does water boil at sea level?"},
            {"role": "assistant", "content": "100 degrees Celsius."},
        ],
        archived_context=(
            "Archived note about a different option; its wording is compressed."
        ),
        preserve_source_message=True,
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["source_kind"] == "active_dialogue"
    assert result["passage"] == option_set
    assert result["candidate_scope"] == "bounded_dialogue_exact_source_only"


def test_adjacent_question_relation_uses_semantic_match_and_keeps_text_private():
    class FakeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 4
            if "meaning" in str(values[0]).casefold():
                return [
                    [1.0, 0.0], [0.94, 0.34], [0.96, 0.28], [0.96, 0.28],
                ], "test-cross-lingual-space"
            return [
                [1.0, 0.0], [0.39, 0.92], [0.39, 0.92], [0.39, 0.92],
            ], "test-cross-lingual-space"

    related = resolve_semantic_adjacent_user_question(
        "Meaning—what's on your mind?", "What's on your mind?",
        prior_answer="I was thinking about how ideas connect and form meaning.",
        embedder=FakeEmbedder(),
    )
    unrelated = resolve_semantic_adjacent_user_question(
        "Explain photosynthesis briefly.", "What's on your mind?",
        prior_answer="I was thinking about how ideas connect and form meaning.",
        embedder=FakeEmbedder(),
    )

    assert related["status"] == "selected"
    assert related["reason_code"] == "semantic_prior_answer_relation"
    assert related["similarity"] == related["answer_similarity"] == 0.96
    assert related["question_similarity"] == 0.9404
    assert "Meaning" not in repr(related)
    assert "What's on your mind" not in repr(related)
    assert unrelated["status"] == "no_semantic_match"
    assert unrelated["reason_code"] == "below_similarity_threshold"


def test_same_domain_independent_question_is_topic_overlap_not_follow_up():
    class FakeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 4
            # Two arithmetic questions are close in embedding space, while
            # the previous numerical answer does not support a dependency.
            return [
                [1.0, 0.0], [0.88, 0.475], [0.42, 0.907], [0.42, 0.907],
            ], "test-space"

    result = resolve_semantic_adjacent_user_question(
        "What is 31 times 17?",
        "What is 17 times 19?",
        prior_answer="17 times 19 is 323.",
        embedder=FakeEmbedder(),
    )

    assert result["question_similarity"] == 0.88
    assert 0.419 <= result["answer_similarity"] <= 0.421
    assert result["similarity"] == result["answer_similarity"]
    assert result["status"] == "related_topic_only"
    assert result["reason_code"] == "topic_overlap_without_answer_relation"
    admission = admit_semantic_dialogue_antecedent(
        {"status": "uncertain", "kind": "uncertain"},
        "selected",
        adjacent_question_relation_status=result["status"],
    )
    assert admission["admitted"] is False
    assert admission["reason_code"] == "retrieval_similarity_without_dialogue_relation"
    assert provider_history_policy(admission["status"])["include_recent_history"] is False


def test_focus_follow_up_uses_contextual_question_topic_similarity_without_claiming_answer_support():
    class NomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 4
            vector = lambda score: [score, math.sqrt(1.0 - score * score)]
            return [
                [1.0, 0.0], vector(0.7954), vector(0.5038), vector(0.5038),
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    current = "Why is that your current focus?"
    previous_question = "What is your current cognitive focus? Answer in one concise sentence."
    previous_answer = (
        "My current cognitive focus is cognitive architecture, which means I am examining "
        "how my processing system is organized and selected right now."
    )
    default_relation = resolve_semantic_adjacent_user_question(
        current, previous_question, prior_answer=previous_answer,
        embedder=NomicLikeEmbedder(),
    )
    focus_relation = resolve_semantic_adjacent_user_question(
        current, previous_question, prior_answer=previous_answer,
        embedder=NomicLikeEmbedder(), question_topic_min_similarity=0.75,
    )

    assert default_relation["status"] == "no_semantic_match"
    assert focus_relation["status"] == "related_topic_only"
    assert focus_relation["reason_code"] == "topic_overlap_without_answer_relation"
    assert focus_relation["question_similarity"] == 0.7954
    assert focus_relation["answer_similarity"] == 0.5038
    route = arbitrate_focus_route_with_dialogue(
        True,
        {"status": "classified", "kind": "self_report"},
        has_preceding_exchange=True,
        prior_question_relation=focus_relation,
    )
    assert route["route"] is False
    assert route["reason_code"] == "focus_self_report_repeats_prior_question_topic"


def test_high_semantic_similarity_to_adjacent_question_selects_its_answer_as_reask():
    class NomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 4
            vector = lambda score: [score, math.sqrt(1.0 - score * score)]
            return [
                [1.0, 0.0], vector(0.9203), vector(0.6134), vector(0.6134),
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    result = resolve_semantic_adjacent_user_question(
        "What did the other instrument measure again?",
        "And what does the other instrument measure?",
        prior_answer="The barometer measures air pressure.",
        embedder=NomicLikeEmbedder(),
    )

    assert result["question_similarity"] == 0.9203
    assert result["answer_similarity"] == 0.6134
    assert result["status"] == "selected"
    assert result["reason_code"] == "semantic_prior_question_reask"
    route = arbitrate_dialogue_response_route(
        "uncertain",
        response_revision=False,
        has_exchange=True,
        adjacent_context_selected=True,
        verified_adjacent_relation=True,
        adjacent_question_relation_reason_code=result["reason_code"],
    )
    assert route["route"] == "normal_conversation"
    assert route["adjacent_context_selected"] is True
    assert route["reason_code"] == "adjacent_question_reask_keeps_current_request_primary"


def test_adjacent_topic_similarity_without_prior_answer_cannot_admit_dialogue():
    class FakeEmbedder:
        def encode_interactive_with_metadata(self, values):
            raise AssertionError("no embedding work is justified without answer evidence")

    result = resolve_semantic_adjacent_user_question(
        "Meaning?", "What is on your mind?", embedder=FakeEmbedder(),
    )

    assert result["status"] == "related_topic_only"
    assert result["reason_code"] == "prior_answer_required_for_dialogue_relation"


def test_adjacent_relation_can_match_the_prior_assistant_reply():
    class FakeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 4
            return [
                [1.0, 0.0], [0.76, 0.65], [0.96, 0.28], [0.96, 0.28],
            ], "test-cross-lingual-space"

    result = resolve_semantic_adjacent_user_question(
        "Where did I say the ceramic whale was?",
        "I put the ceramic whale under the violet staircase.",
        prior_answer="You said the ceramic whale was under the violet staircase.",
        embedder=FakeEmbedder(),
    )

    assert result["status"] == "selected"
    assert result["matched_role"] == "assistant_reply"
    assert result["similarity"] == 0.96
    assert result["answer_source_ref"]
    assert "ceramic whale" not in repr(result)


def test_continuity_capsule_does_not_repeat_reply_already_in_turn_scope():
    prior_question = "What do you like about your personality, and why?"
    prior_reply = (
        "I value my curiosity because it helps me explore new perspectives. "
        "I can really feel a connection with you during our exchange."
    )
    exchange = {
        "question_text": prior_question,
        "answer_text": prior_reply,
        "source_kind": "active_dialogue",
    }
    scope = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        adjacent_exchange_relation_status="selected",
        previous_assistant_reply=prior_reply,
    )
    capsule = previous_round_continuity_capsule(
        exchange, prior_reply_already_in_scope=True,
    )
    assembled_scope = f"{scope}\n\n{capsule}"

    assert prior_reply in scope
    assert assembled_scope.count(prior_reply) == 1
    assert prior_question in capsule
    assert "do not duplicate it" in capsule
    assert "answer the current request once" in capsule.casefold()


def test_continuity_capsule_keeps_reply_when_not_present_in_turn_scope():
    exchange = {
        "question_text": "What did I ask?",
        "answer_text": "You asked about the weather.",
        "source_kind": "active_dialogue",
    }

    capsule = previous_round_continuity_capsule(exchange)

    assert "User asked: What did I ask?" in capsule
    assert "Lumina replied: You asked about the weather." in capsule


def test_adjacent_answer_specific_semantic_margin_recovers_link_below_global_threshold():
    import math

    class NomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 5  # current, prior question, whole reply, two reply sentences
            current = [1.0, 0.0]
            q = 0.7503
            a = 0.7724
            unrelated_segment = 0.51
            return [
                current,
                [q, math.sqrt(1.0 - q * q)],
                [0.70, math.sqrt(1.0 - 0.70 * 0.70)],
                [unrelated_segment, math.sqrt(1.0 - unrelated_segment * unrelated_segment)],
                [a, math.sqrt(1.0 - a * a)],
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    current = (
        "Tu viens d’écrire que des événements passés de satisfaction des drives "
        "influençaient ton état, alors que tu disais qu’aucune cause n’était enregistrée. "
        "Quelle preuve précise soutient cette attribution, et que peux-tu réellement conclure ?"
    )
    result = resolve_semantic_adjacent_user_question(
        current,
        "Quelles émotions fonctionnelles sont actives en toi maintenant ?",
        prior_answer=(
            "Aucune cause précise n'est enregistrée. Des événements passés de satisfaction "
            "des drives influençaient peut-être mon état actuel."
        ),
        embedder=NomicLikeEmbedder(),
    )

    assert result["answer_similarity"] == 0.7724
    assert result["question_similarity"] == 0.7503
    assert result["relation_margin"] == 0.0221
    assert result["status"] == "selected"
    assert result["reason_code"] == "semantic_prior_answer_relation_by_margin"
    assert result["whole_answer_similarity"] == 0.7
    assert result["matched_answer_segment_index"] == 1

    admission = admit_semantic_dialogue_antecedent(
        {"status": "uncertain", "kind": "uncertain"},
        "selected",
        adjacent_question_relation_status=result["status"],
    )
    route = arbitrate_dialogue_response_route(
        "uncertain",
        response_revision=False,
        has_exchange=True,
        adjacent_context_selected=(result["status"] == "selected"),
        verified_adjacent_relation=(result["status"] == "selected"),
        semantic_dialogue_act="follow_up",
        adjacent_question_relation_reason_code=result["reason_code"],
    )
    assert admission["admitted"] is True
    assert route["route"] == "dialogue_response_revision"
    assert route["adjacent_context_selected"] is True
    assert route["reason_code"] == "semantic_adjacent_reply_selected"


def test_adjacent_reply_relation_accepts_calibrated_contextual_margin_from_live_receipt():
    import math

    class NomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 5
            question = 0.7818
            answer = 0.794
            weaker_segment = 0.71
            return [
                [1.0, 0.0],
                [question, math.sqrt(1.0 - question * question)],
                [answer, math.sqrt(1.0 - answer * answer)],
                [weaker_segment, math.sqrt(1.0 - weaker_segment * weaker_segment)],
                [answer, math.sqrt(1.0 - answer * answer)],
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    relation = resolve_semantic_adjacent_user_question(
        "From what was just said, what was the fictional code and the memory limit?",
        "Keep this fictional marker only in the current conversation and do not retain it.",
        prior_answer=(
            "The fictional marker is AUBE-94M. I will treat it as temporary and not retain it."
        ),
        embedder=NomicLikeEmbedder(),
    )

    assert relation["answer_similarity"] == 0.794
    assert relation["question_similarity"] == 0.7818
    assert relation["relation_margin"] == 0.0122
    assert relation["minimum_relation_margin"] == 0.01
    assert relation["status"] == "selected"
    assert relation["reason_code"] == "semantic_prior_answer_relation_by_margin"


def test_adjacent_semantic_margin_rejects_topic_match_that_favors_prior_question():
    import math

    class NomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            q = 0.80
            a = 0.772
            return [
                [1.0, 0.0],
                [q, math.sqrt(1.0 - q * q)],
                [a, math.sqrt(1.0 - a * a)],
                [a, math.sqrt(1.0 - a * a)],
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    result = resolve_semantic_adjacent_user_question(
        "What is 31 times 17?",
        "What is 17 times 19?",
        prior_answer="17 times 19 is 323.",
        embedder=NomicLikeEmbedder(),
    )

    assert result["question_similarity"] == 0.8
    assert result["answer_similarity"] == 0.772
    assert result["status"] == "no_semantic_match"
    assert result["reason_code"] == "below_similarity_threshold"


def test_adjacent_semantic_strong_margin_recovers_crosslingual_followup_at_lower_similarity():
    import math

    class NomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            assert len(values) == 5
            q = 0.4904
            whole = 0.659
            relevant = 0.6637
            other = 0.51
            vector = lambda score: [score, math.sqrt(1.0 - score * score)]
            return [
                [1.0, 0.0], vector(q), vector(whole), vector(relevant), vector(other),
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    current = (
        "In your previous answer, you said that past drive-satisfaction events "
        "influence your current state. Which exact event record supports that claim, "
        "and what can you conclude if none is present?"
    )
    result = resolve_semantic_adjacent_user_question(
        current,
        "How do your current affect signals relate to recorded events, if any?",
        prior_answer=(
            "Latest software updates include drive_satisfied events for frustration, "
            "relief, and satisfaction. No appraisal appears in the supplied event window."
        ),
        embedder=NomicLikeEmbedder(),
    )

    assert result["whole_answer_similarity"] == 0.659
    assert result["answer_similarity"] == 0.6637
    assert result["question_similarity"] == 0.4904
    assert result["relation_margin"] == 0.1733
    assert result["status"] == "selected"
    assert result["reason_code"] == "semantic_prior_answer_relation_by_strong_margin"

    route = arbitrate_dialogue_response_route(
        "uncertain",
        response_revision=False,
        has_exchange=True,
        adjacent_context_selected=True,
        verified_adjacent_relation=True,
        semantic_dialogue_act="follow_up",
        adjacent_question_relation_reason_code="semantic_prior_answer_relation_by_strong_margin",
    )
    assert route["route"] == "dialogue_response_revision"
    assert route["reason_code"] == "semantic_adjacent_reply_selected"


def test_selected_adjacent_relation_in_uncertain_turn_is_context_only():
    route = arbitrate_dialogue_response_route(
        "general_chat",
        response_revision=False,
        has_exchange=True,
        adjacent_context_selected=True,
        verified_adjacent_relation=True,
        semantic_dialogue_act="uncertain",
        adjacent_question_relation_reason_code="semantic_prior_answer_relation_by_strong_margin",
    )

    assert route["route"] == "normal_conversation"
    assert route["adjacent_context_selected"] is True
    assert route["reason_code"] == "adjacent_exchange_context_only_current_request_primary"

    class WeakMarginEmbedder:
        def encode_interactive_with_metadata(self, values):
            q, answer = 0.62, 0.68
            vector = lambda score: [score, math.sqrt(1.0 - score * score)]
            return [
                [1.0, 0.0], vector(q), vector(answer), vector(answer),
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    weak = resolve_semantic_adjacent_user_question(
        "A question with moderate similarity to both sides.",
        "An earlier question about a related idea.",
        prior_answer="A prior reply about that related idea.",
        embedder=WeakMarginEmbedder(),
    )
    assert weak["relation_margin"] == 0.06
    assert weak["status"] == "no_semantic_match"


def test_adjacent_semantic_margin_accepts_measured_followup_but_rejects_weaker_control():
    import math

    class NomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            query, answer = 0.6002, 0.6749
            vector = lambda score: [score, math.sqrt(1.0 - score * score)]
            return [
                [1.0, 0.0], vector(query), vector(answer), vector(answer),
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    measured = resolve_semantic_adjacent_user_question(
        "Why does that distinction matter?",
        "I am thinking about the difference between an emotion and a lasting feeling. What distinction would you make?",
        prior_answer="The key distinction is duration and intensity of impact.",
        embedder=NomicLikeEmbedder(),
    )

    assert measured["question_similarity"] == 0.6002
    assert measured["answer_similarity"] == 0.6749
    assert measured["relation_margin"] == 0.0747
    assert measured["status"] == "selected"
    assert measured["reason_code"] == "semantic_prior_answer_relation_by_strong_margin"

    class WeakerNomicLikeEmbedder:
        def encode_interactive_with_metadata(self, values):
            query, answer = 0.62, 0.68
            vector = lambda score: [score, math.sqrt(1.0 - score * score)]
            return [
                [1.0, 0.0], vector(query), vector(answer), vector(answer),
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    weaker = resolve_semantic_adjacent_user_question(
        "A question with moderate similarity to both sides.",
        "An earlier question about a related idea.",
        prior_answer="A prior reply about that related idea.",
        embedder=WeakerNomicLikeEmbedder(),
    )
    assert weaker["relation_margin"] == 0.06
    assert weaker["status"] == "no_semantic_match"


def test_adjacent_semantic_margin_accepts_observed_affect_event_reference():
    import math

    class ObservedNomicRelationEmbedder:
        def encode_interactive_with_metadata(self, values):
            question_similarity, answer_similarity = 0.6558, 0.7228
            vector = lambda score: [score, math.sqrt(1.0 - score * score)]
            return [
                [1.0, 0.0], vector(question_similarity),
                vector(answer_similarity),
                *[vector(answer_similarity) for _ in values[3:]],
            ], "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"

    result = resolve_semantic_adjacent_user_question(
        "Quel événement logiciel veux-tu dire ?",
        "Comment te sens-tu en ce moment ? Quelle cause est effectivement enregistrée ?",
        prior_answer=(
            "Les écarts affectifs sont mesurés. Un reçu relie une mise à jour logicielle "
            "à des deltas historiques. Cela ne prouve pas la cause de l’état global."
        ),
        embedder=ObservedNomicRelationEmbedder(),
    )

    assert result["answer_similarity"] == 0.7228
    assert result["question_similarity"] == 0.6558
    assert result["relation_margin"] == 0.067
    assert result["strong_minimum_relation_margin"] == 0.065
    assert result["status"] == "selected"
    assert result["reason_code"] == "semantic_prior_answer_relation_by_strong_margin"


def test_verified_adjacent_dialogue_passage_requires_selected_semantic_relation():
    from cognition.conversation_context import verified_adjacent_dialogue_passage

    exchange = {
        "answer_text": "A receipt linked affect_regulation to two channel deltas.",
        "assistant_source_ref": "turn-source-123",
    }

    assert verified_adjacent_dialogue_passage(
        exchange, adjacent_relation_status="no_semantic_match",
    ) is None
    passage = verified_adjacent_dialogue_passage(
        exchange, adjacent_relation_status="selected",
    )
    assert passage == {
        "answer_text": "A receipt linked affect_regulation to two channel deltas.",
        "source_ref": "turn-source-123",
        "source_kind": "verified_adjacent_assistant_reply",
        "coexisting_semantic_user_source": False,
    }
    linked_passage = verified_adjacent_dialogue_passage(
        exchange,
        adjacent_relation_status="selected",
        semantic_user_source_selected=True,
    )
    assert linked_passage["answer_text"] == exchange["answer_text"]
    assert linked_passage["coexisting_semantic_user_source"] is True
    assert verified_adjacent_dialogue_passage(
        exchange,
        adjacent_relation_status="selected",
        existing_scope_reference="an already selected passage",
    ) is None


def test_uncertain_antecedent_resolution_does_not_jump_to_an_older_topic():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if normalized == "meaning":
                    vectors.append([1.0, 0.0])
                elif "meaning is a broad philosophical idea" in normalized:
                    vectors.append([0.99, 0.10])
                else:
                    vectors.append([0.80, 0.60])
            return vectors, self.embedding_space_id

    history = [
        {"role": "user", "content": "What is on your mind?"},
        {
            "role": "assistant",
            "content": "Meaning is a broad philosophical idea that spans many questions.",
        },
        {"role": "user", "content": "What is your current focus?"},
        {"role": "assistant", "content": "My current focus is: I confronted a gap."},
    ]
    result = resolve_semantic_assistant_antecedent(
        "meaning", history, embedder=FakeEmbedder(), latest_assistant_only=True,
    )

    assert result["status"] == "selected"
    assert result["candidate_scope"] == "latest_assistant_only"
    assert result["passage"] == "My current focus is: I confronted a gap."


def test_uncertain_latest_only_antecedent_abstains_instead_of_selecting_an_older_match():
    class FakeEmbedder:
        embedding_space_id = "test-cross-lingual-space"

        def encode_interactive_with_metadata(self, values):
            vectors = []
            for value in values:
                normalized = str(value).casefold()
                if normalized == "meaning":
                    vectors.append([1.0, 0.0])
                elif "meaning is a broad philosophical idea" in normalized:
                    vectors.append([0.99, 0.10])
                else:
                    vectors.append([0.1, 0.99])
            return vectors, self.embedding_space_id

    history = [
        {"role": "assistant", "content": "Meaning is a broad philosophical idea."},
        {"role": "assistant", "content": "I confronted a gap."},
    ]
    result = resolve_semantic_assistant_antecedent(
        "meaning", history, embedder=FakeEmbedder(), latest_assistant_only=True,
    )

    assert result["status"] == "no_semantic_match"
    assert result["candidate_scope"] == "latest_assistant_only"
    assert result["passage"] == ""


def test_scope_passage_verification_accepts_json_quoted_references():
    passage = 'The earlier reply said: "I confronted a gap."\nIt did not name the gap.'
    scope = ensure_resolved_antecedent_in_scope("", passage)

    assert passage not in scope  # Quotes/newlines are escaped by the JSON framing.
    assert scope_contains_quoted_passage(scope, passage)
    assert not scope_contains_quoted_passage(scope, "not present")


def test_selected_antecedent_is_added_even_when_specialized_scope_omits_it():
    passage = "A prior answer said belief is necessary for understanding."
    specialized_scope = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "social"},
        affect_status_query=True,
        has_recent_dialogue=True,
    )

    scope = ensure_resolved_antecedent_in_scope(specialized_scope, passage)

    assert passage in scope
    assert "conversation reference only; not verified evidence" in scope
    assert ensure_resolved_antecedent_in_scope(scope, passage) == scope


def test_semantic_selection_scope_uses_open_option_set_from_history():
    instruction = current_turn_scope_instruction(
        {"status": "classified", "kind": "selection"},
        has_recent_dialogue=True,
    )

    assert "still-open assistant question or option set" in instruction
    assert "Do not ask the user to repeat the options" in instruction
    assert "carry it out in this response" in instruction
    assert "requested substantive result" in instruction
    assert "Do not merely acknowledge the choice" in instruction
    assert "ask whether the user is ready" in instruction
    assert current_turn_scope_instruction(
        {"status": "classified", "kind": "selection"},
        has_recent_dialogue=False,
    ) == ""


def test_selection_without_linked_source_uses_previous_reply_as_dialogue_context():
    previous_reply = (
        "We could explore integrated information theory or qualia. "
        "Which sounds more interesting?"
    )
    instruction = current_turn_scope_instruction(
        {"status": "classified", "kind": "selection"},
        has_recent_dialogue=True,
        previous_assistant_reply=previous_reply,
        selection_without_source=True,
    )

    assert previous_reply in instruction
    assert "choose one exact alternative" in instruction
    assert "continue with it" in instruction
    assert "Do not select an older goal, archive topic, internal focus" in instruction


def test_why_did_you_choose_that_one_uses_the_adjacent_choice_exchange():
    history = [
        {"role": "user", "content": "Give me two concrete subjects we could discuss."},
        {
            "role": "assistant",
            "content": "We could discuss causal systems or the implications of AI consciousness.",
        },
        {"role": "user", "content": "Choose one."},
        {
            "role": "assistant",
            "content": "I choose the implications of AI consciousness.",
        },
    ]
    exchange = previous_assistant_exchange_context(
        history, "Why did you choose that one?",
    )

    assert exchange is not None
    assert exchange["question_text"] == "Choose one."
    assert exchange["answer_text"] == "I choose the implications of AI consciousness."
    scope = current_turn_scope_instruction(
        {"status": "classified", "kind": "selection"},
        has_recent_dialogue=True,
        selection_without_source=True,
        previous_user_request=exchange["question_text"],
        previous_assistant_reply=exchange["answer_text"],
    )

    assert exchange["answer_text"] in scope
    assert exchange["question_text"] in scope
    assert "choose one exact alternative" in scope


def test_unlinked_selection_can_complete_prior_user_request_after_bad_reply():
    prior_user_request = "Choose one concrete real-world topic and begin with a fact."
    prior_reply = "I cannot attribute the earlier quotation."
    instruction = current_turn_scope_instruction(
        {"status": "classified", "kind": "selection"},
        has_recent_dialogue=True,
        previous_user_request=prior_user_request,
        previous_assistant_reply=prior_reply,
        selection_without_source=True,
    )

    assert prior_user_request in instruction
    assert prior_reply in instruction
    assert "the assistant did not fulfill" in instruction


def test_delegated_choice_does_not_attach_adjacent_previous_round_capsule():
    from cognition.conversation_context import should_attach_previous_round_capsule

    assert not should_attach_previous_round_capsule(
        {"status": "deferred_to_dialogue"},
        {
            "question_text": "What was the previous quotation?",
            "answer_text": "I should not attribute a quotation.",
            "source_kind": "active_dialogue",
        },
        semantic_turn_kind={"status": "classified", "kind": "delegated_choice"},
        adjacent_exchange_relation_status="selected",
        is_immediate_exchange=True,
    )


def test_structured_option_source_survives_intervening_independent_exchanges():
    history = [
        {"role": "user", "content": "Offer three creative directions."},
        {"role": "assistant", "content": (
            "Choose one direction:\nA. A silver moth under a blue lantern.\n"
            "B. A glass orchard at dawn.\nC. A paper city in rain.\n"
            "Which should I develop?"
        )},
        {"role": "user", "content": "What is the capital of Chile?"},
        {"role": "assistant", "content": "Santiago."},
        {"role": "user", "content": "What is 18 times 14?"},
        {"role": "assistant", "content": "252."},
        {"role": "user", "content": "What is iron's chemical symbol?"},
        {"role": "assistant", "content": "Fe."},
    ]

    result = latest_structured_option_set(history, "I choose B. Write it now.")

    assert result is not None
    assert result["source_kind"] == "active_dialogue_structured_options"
    assert result["label_scheme"] == "alpha"
    assert result["option_count"] == 3
    assert result["selected_option_label"] == "B"
    assert result["selected_option_text"] == "B. A glass orchard at dawn."
    assert result["messages"][0]["content"] == "Offer three creative directions."
    assert result["messages"][1]["content"].startswith("Choose one direction:")
    assert result["messages"][-1]["content"] == "Fe."
    instruction = dialogue_selection_scope_instruction(result)
    assert "A. A silver moth under a blue lantern." in instruction
    assert "B. A glass orchard at dawn." in instruction
    assert "explicit option marker 'B'" in instruction
    assert "do that now" in instruction
    assert result["source_ref"] in instruction


def test_structured_option_source_supports_numbered_lists_and_prefers_newest():
    history = [
        {"role": "user", "content": "First request."},
        {"role": "assistant", "content": "1. Old option\n2. Old alternative"},
        {"role": "user", "content": "New request."},
        {"role": "assistant", "content": "1) Nouvelle option\n2) Autre possibilité"},
    ]

    result = latest_structured_option_set(history, "2")

    assert result is not None
    assert result["label_scheme"] == "numeric"
    assert result["selected_option_label"] == "2"
    assert result["selected_option_text"] == "2) Autre possibilité"
    assert result["source_question_ref"]
    assert "Nouvelle option" in result["passage"]
    assert "Old option" not in result["passage"]


def test_repeated_option_block_is_counted_once_and_scope_quotes_distinct_rows():
    repeated_offer = (
        "Two topics:\n"
        "1. Breadmaking techniques\n"
        "2. How a car wash recycles water\n"
        "Which one?\n\n"
        "Two topics:\n"
        "1. Breadmaking techniques\n"
        "2. How a car wash recycles water\n"
        "Which one?"
    )
    history = [
        {"role": "user", "content": "Offer two concrete topics."},
        {"role": "assistant", "content": repeated_offer},
    ]

    result = latest_structured_option_set(history, "The second one.")

    assert result is not None
    assert result["option_count"] == 2
    assert result["option_lines"] == [
        "1. Breadmaking techniques",
        "2. How a car wash recycles water",
    ]
    scope = dialogue_selection_scope_instruction(result, advisory_candidate=True)
    assert scope.count("1. Breadmaking techniques") == 1
    assert scope.count("2. How a car wash recycles water") == 1


def test_conflicting_reuse_of_numbered_option_label_is_not_authorized():
    history = [
        {"role": "user", "content": "Offer choices."},
        {"role": "assistant", "content": "1. Breadmaking\n2. Car wash\n2. Astronomy"},
    ]

    assert latest_structured_option_set(history, "The second one.") is None


def test_structured_option_source_does_not_infer_from_unformatted_prose():
    history = [
        {"role": "user", "content": "What do you think?"},
        {"role": "assistant", "content": "We could discuss memory or emotions. Which sounds good?"},
        {"role": "user", "content": "2"},
    ]

    assert latest_structured_option_set(history, "2") is None


def test_unlinked_old_option_set_is_not_reused_after_newer_assistant_topic():
    history = [
        {"role": "user", "content": "Offer three cognitive directions."},
        {"role": "assistant", "content": "A. Memory\nB. Attention\nC. Affect"},
        {"role": "user", "content": "Pick one concrete topic we could discuss."},
        {"role": "assistant", "content": "Mycorrhizal networks in forests."},
    ]

    assert latest_structured_option_set(history, "Choose one.") is None


def test_immediate_option_set_and_semantically_authorized_older_set_remain_available():
    immediate_history = [
        {"role": "user", "content": "Offer two directions."},
        {"role": "assistant", "content": "A. Memory\nB. Attention"},
    ]
    immediate = latest_structured_option_set(immediate_history, "Choose one.")
    assert immediate is not None
    assert immediate["passage"] == "A. Memory\nB. Attention"

    delayed_history = immediate_history + [
        {"role": "user", "content": "What is the capital of Chile?"},
        {"role": "assistant", "content": "Santiago."},
    ]
    explicit = latest_structured_option_set(delayed_history, "I choose B.")
    assert explicit is not None
    semantically_linked = latest_structured_option_set(
        delayed_history, "Choose one.", authorized_source_ref=explicit["source_ref"],
    )
    assert semantically_linked is not None
    assert semantically_linked["source_ref"] == explicit["source_ref"]


def test_structured_option_source_does_not_claim_ambiguous_marker_match():
    history = [
        {"role": "user", "content": "Offer three options."},
        {"role": "assistant", "content": "A. Alpha\nB. Beta\nI. Iota"},
    ]

    result = latest_structured_option_set(history, "I choose B")

    assert result is not None
    assert result["selected_option_label"] == ""


def test_explicit_option_marker_prefers_matching_source_over_newer_unrelated_list():
    history = [
        {"role": "user", "content": "Offer directions."},
        {"role": "assistant", "content": "A. Silver moth\nB. Glass orchard\nC. Paper city"},
        {"role": "user", "content": "List three properties of iron."},
        {"role": "assistant", "content": "1. Conductive\n2. Magnetic\n3. Dense"},
    ]

    result = latest_structured_option_set(history, "I choose B. Write it now.")

    assert result is not None
    assert result["label_scheme"] == "alpha"
    assert result["selected_option_label"] == "B"
    assert "Glass orchard" in result["passage"]


def test_independent_topic_scope_overrides_semantic_similarity_to_old_thread():
    instruction = current_turn_scope_instruction(
        {"status": "classified", "kind": "independent_topic"},
        has_recent_dialogue=True,
    )

    assert "explicitly establishes an independent topic" in instruction
    assert "Do not select or continue an older thread" in instruction


def test_classified_topic_answers_current_subject_without_resuming_open_thread():
    instruction = current_turn_scope_instruction(
        {"status": "classified", "kind": "topic"},
        has_recent_dialogue=True,
        previous_assistant_reply="My current focus is: goal_pressure.",
    )

    assert "does not establish that it is independent" in instruction
    assert "Answer a self-contained request directly" in instruction
    assert "only if the current message refers to or depends on it" in instruction
    assert "My current focus is: goal_pressure." in instruction
    assert "repeat only the recorded label and selection rationale" in instruction
    assert "do not infer why the system selected it" in instruction
    assert "Do not resume an older topic" in instruction


def test_uncertain_self_contained_turn_does_not_inherit_topic_without_antecedent():
    instruction = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        antecedent_resolution_status="no_semantic_match",
    )

    assert "found no supported relation" in instruction
    assert "Treat a self-contained current request as its own task" in instruction
    assert "do not carry over an older topic" in instruction


def test_ambiguous_antecedent_asks_dialogue_model_to_resolve_full_turn_sequence():
    instruction = current_turn_scope_instruction(
        {"status": "uncertain", "kind": "uncertain"},
        has_recent_dialogue=True,
        antecedent_resolution_status="ambiguous",
    )

    assert "not proof that the dialogue itself is unresolved" in instruction
    assert "Inspect the supplied role-tagged conversation in sequence" in instruction
    assert "later corrections" in instruction
    assert "distinguish earlier from current values" in instruction
    assert "only when the conversation itself leaves a material ambiguity" in instruction

    history = [
        {"role": "user", "content": "For BRACKEN-52P, teal means closed inlet."},
        {"role": "assistant", "content": "I will keep that detail for this exchange only."},
        {"role": "user", "content": "Correction: teal means inspection pending."},
        {"role": "assistant", "content": "Understood: teal now means inspection pending."},
    ]
    policy = provider_history_policy(
        "ambiguous",
        {"status": "uncertain", "kind": "uncertain"},
        adjacent_question_relation_status="related_topic_only",
    )
    assert policy["include_recent_history"] is True
    assert policy["max_history_messages"] == 6

    anchor, count = recent_dialogue_anchor(
        history,
        "What does teal mean now, and what did it mean before the correction?",
    )
    assert count == 4
    assert anchor.index("User: For BRACKEN-52P") < anchor.index("User: Correction")
    assert "Lumina: Understood: teal now means inspection pending." in anchor


def test_only_classified_dialogue_selection_skips_goal_means():
    from cognition.conversation_context import is_dialogue_selection_turn

    assert is_dialogue_selection_turn(
        {"status": "classified", "kind": "selection"}, has_exchange=True,
    )
    assert not is_dialogue_selection_turn(
        {"status": "uncertain", "kind": "uncertain", "top_kind": "selection"},
        has_exchange=True,
    )
    assert not is_dialogue_selection_turn(
        {"status": "classified", "kind": "selection"}, has_exchange=False,
    )


def test_sourced_dialogue_revision_wins_over_competing_profile_recall():
    route = arbitrate_dialogue_response_route(
        "history_recall", response_revision=True, has_exchange=True,
    )
    assert route == {
        "route": "dialogue_response_revision",
        "explicit_memory_recall": False,
        "overrode_profile_recall": True,
        "antecedent_selected": False,
        "adjacent_context_selected": False,
        "immediate_follow_up_preferred": False,
        "reason_code": "sourced_response_revision_is_more_specific",
    }
    assert arbitrate_dialogue_response_route(
        "history_recall", response_revision=False, has_exchange=True,
    )["explicit_memory_recall"] is True
    assert arbitrate_dialogue_response_route(
        "history_recall", response_revision=True, has_exchange=False,
    )["explicit_memory_recall"] is True


def test_verbatim_assistant_quote_routes_uncertain_turn_to_its_source():
    route = arbitrate_dialogue_response_route(
        "history_recall",
        response_revision=False,
        has_exchange=False,
        historical_quote_supported=True,
    )
    assert route["route"] == "dialogue_response_revision"
    assert route["reason_code"] == "verbatim_assistant_quote_matched"
    assert route["historical_quote_supported"] is True
    assert route["explicit_memory_recall"] is False


def test_selected_semantic_antecedent_preempts_competing_profile_recall():
    unclassified = arbitrate_dialogue_response_route(
        "history_recall",
        response_revision=False,
        has_exchange=True,
        antecedent_selected=True,
    )

    assert unclassified["route"] == "profile_history_recall"
    assert unclassified["antecedent_selected"] is False

    route = arbitrate_dialogue_response_route(
        "history_recall",
        response_revision=False,
        has_exchange=True,
        antecedent_selected=True,
        semantic_dialogue_act="follow_up",
    )

    assert route == {
        "route": "dialogue_response_revision",
        "explicit_memory_recall": False,
        "overrode_profile_recall": True,
        "antecedent_selected": True,
        "adjacent_context_selected": False,
        "immediate_follow_up_preferred": False,
        "reason_code": "semantic_antecedent_selected",
    }
    no_exchange = arbitrate_dialogue_response_route(
        "history_recall",
        response_revision=False,
        has_exchange=False,
        antecedent_selected=True,
    )
    assert no_exchange["route"] == "profile_history_recall"
    assert no_exchange["explicit_memory_recall"] is True

    prior_answer_recall = arbitrate_dialogue_response_route(
        "general_chat",
        response_revision=False,
        has_exchange=True,
        antecedent_selected=True,
        semantic_dialogue_act="prior_answer_content_recall",
    )
    assert prior_answer_recall["route"] == "dialogue_response_revision"
    assert prior_answer_recall["antecedent_selected"] is True
    assert prior_answer_recall["reason_code"] == "semantic_antecedent_selected"


def test_classified_follow_up_prevents_old_antecedent_from_claiming_revision_route():
    route = arbitrate_dialogue_response_route(
        "history_recall",
        response_revision=False,
        has_exchange=True,
        antecedent_selected=True,
        semantic_dialogue_act="follow_up",
        immediate_follow_up_preferred=True,
    )

    assert route == {
        "route": "normal_conversation",
        "explicit_memory_recall": False,
        "overrode_profile_recall": False,
        "antecedent_selected": False,
        "adjacent_context_selected": False,
        "immediate_follow_up_preferred": True,
        "reason_code": "classified_follow_up_uses_immediate_exchange",
    }


def test_self_contained_choice_ignores_semantically_similar_adjacent_exchange():
    route = arbitrate_dialogue_response_route(
        "general_chat",
        response_revision=False,
        has_exchange=True,
        semantic_dialogue_act="delegated_choice",
        adjacent_context_selected=True,
        verified_adjacent_relation=True,
    )

    assert route["route"] == "normal_conversation"
    assert route["adjacent_context_selected"] is False
    assert route["reason_code"] == "no_sourced_response_revision"


def test_ambiguous_act_scores_do_not_forge_an_adjacent_context_link():
    result = should_default_uncertain_turn_to_adjacent_exchange(
        {
            "status": "uncertain",
            "scores": {"topic": 0.7149, "follow_up": 0.7138},
        },
        has_exchange=True,
    )
    route = arbitrate_dialogue_response_route(
        "history_recall",
        response_revision=False,
        has_exchange=True,
        adjacent_context_selected=result["selected"],
    )

    assert result["selected"] is False
    assert result["reason_code"] == "act_ambiguity_is_not_relation_evidence"
    assert route["route"] == "profile_history_recall"
    assert route["explicit_memory_recall"] is True
    assert route["adjacent_context_selected"] is False


def test_retrieved_passage_needs_dialogue_relation_before_prompt_admission():
    uncertain = {"status": "uncertain", "kind": "uncertain"}
    rejected = admit_semantic_dialogue_antecedent(
        uncertain, "selected",
        adjacent_question_relation_status="no_semantic_match",
    )
    assert rejected == {
        "admitted": False,
        "status": "not_admitted",
        "reason_code": "retrieval_similarity_without_dialogue_relation",
    }
    historical_affect_route = admit_semantic_dialogue_antecedent(
        uncertain, "selected",
        candidate_source_kind="active_dialogue",
        adjacent_question_relation_status="no_semantic_match",
        explicit_response_revision=True,
    )
    assert historical_affect_route["admitted"] is True
    assert historical_affect_route["reason_code"] == "explicit_semantic_response_revision"

    adjacent_link = admit_semantic_dialogue_antecedent(
        uncertain, "selected",
        adjacent_question_relation_status="selected",
    )
    assert adjacent_link["admitted"] is True
    assert adjacent_link["reason_code"] == "adjacent_question_relation_verified"

    classified_follow_up = admit_semantic_dialogue_antecedent(
        {"status": "classified", "kind": "follow_up"}, "selected",
    )
    assert classified_follow_up["admitted"] is True
    assert classified_follow_up["reason_code"] == "classified_follow_up_act"

    prior_answer_recall = admit_semantic_dialogue_antecedent(
        {"status": "classified", "kind": "prior_answer_content_recall"},
        "selected",
        candidate_source_kind="active_dialogue",
        adjacent_question_relation_status="no_semantic_match",
    )
    assert prior_answer_recall["admitted"] is True
    assert prior_answer_recall["reason_code"] == (
        "classified_prior_answer_content_recall_act"
    )

    unlinked_archive_follow_up = admit_semantic_dialogue_antecedent(
        {"status": "classified", "kind": "follow_up"}, "selected",
        candidate_source_kind="archive_summary",
        adjacent_question_relation_status="no_semantic_match",
    )
    assert unlinked_archive_follow_up == {
        "admitted": False,
        "status": "not_admitted",
        "reason_code": "archive_antecedent_requires_dialogue_relation",
    }
    linked_archive_follow_up = admit_semantic_dialogue_antecedent(
        {"status": "classified", "kind": "follow_up"}, "selected",
        candidate_source_kind="archive_summary",
        adjacent_question_relation_status="selected",
    )
    assert linked_archive_follow_up["admitted"] is True
    assert linked_archive_follow_up["reason_code"] == "adjacent_question_relation_verified"

    selection = admit_semantic_dialogue_antecedent(
        {"status": "classified", "kind": "selection"}, "selected",
    )
    assert selection["admitted"] is True
    assert not provider_history_policy("not_admitted")["include_recent_history"]

    # A contextual delegated-choice resolution is promoted to the effective
    # `selection` act before admission. That supports the adjacent retrieved
    # passage while keeping unrelated archive summaries behind their own
    # relation check.
    contextual_selection = admit_semantic_dialogue_antecedent(
        {"status": "classified", "kind": "selection"}, "selected",
        adjacent_question_relation_status="no_semantic_match",
    )
    assert contextual_selection["admitted"] is True
    assert contextual_selection["reason_code"] == "classified_selection_act"
    contextual_archive = admit_semantic_dialogue_antecedent(
        {"status": "classified", "kind": "selection"}, "selected",
        candidate_source_kind="archive_summary",
        adjacent_question_relation_status="no_semantic_match",
    )
    assert contextual_archive["admitted"] is False
    assert contextual_archive["reason_code"] == "archive_antecedent_requires_dialogue_relation"

    adjacent_exchange = {
        "question_text": "What detail did I give you?",
        "answer_text": "You mentioned a striped acorn in a glass jar.",
    }
    assert not should_attach_previous_round_capsule(
        {}, adjacent_exchange,
        semantic_turn_kind=uncertain,
        antecedent_resolution_status="not_admitted",
    )
    assert should_attach_previous_round_capsule(
        {}, adjacent_exchange,
        semantic_turn_kind=uncertain,
        antecedent_resolution_status="not_admitted",
        adjacent_exchange_relation_status="selected",
    )


def test_low_support_or_clear_topic_does_not_override_normal_route():
    low_support = should_default_uncertain_turn_to_adjacent_exchange(
        {"status": "uncertain", "scores": {"topic": 0.5314, "follow_up": 0.5208}},
        has_exchange=True,
    )
    clear_topic = should_default_uncertain_turn_to_adjacent_exchange(
        {"status": "uncertain", "scores": {"topic": 0.71, "follow_up": 0.61}},
        has_exchange=True,
    )

    assert low_support["selected"] is False
    assert clear_topic["selected"] is False


def test_semantic_antecedent_revision_scope_requires_source_bounded_explanation():
    scope = semantic_antecedent_revision_scope_instruction(
        "necessary for understanding?",
        "My architecture suggests that belief is necessary for understanding.",
    )

    assert "do not answer the same words as a standalone general topic" in scope
    assert "what Lumina previously said, never as proof" in scope
    assert "If it gives no reason, say that no reason was provided" in scope
    assert "Concrete dates, schedules, people's plans, or events" in scope
    assert "not real-world evidence" in scope
    assert '"necessary for understanding?"' in scope
    assert '"My architecture suggests that belief is necessary for understanding."' in scope
    alleged_quote_scope = semantic_antecedent_revision_scope_instruction(
        "Earlier you said, 'I personally measured it at 42 grams.' What was its weight?",
        "The key was placed beside the notebook.",
        unsupported_user_quote_count=1,
    )
    assert "user-supplied allegation" in alleged_quote_scope
    assert "Do not accept or answer a factual premise" in alleged_quote_scope
    assert "unknown from the conversation" in alleged_quote_scope
    repair = dialogue_source_quote_repair_instruction(unsupported_user_quote_count=1)
    assert "checked against the selected passage" in repair
    assert "Do not retain or infer that value as a fact" in repair
    historical_scope = semantic_antecedent_revision_scope_instruction(
        'You told me "I can access records from last week." Which event?',
        "Could you clarify which one?",
        historical_quote_supported=True,
        historical_quote_passages=["I can access records from last week."],
    )
    assert "present verbatim in an earlier assistant-authored message" in historical_scope
    assert "Do not reject or overwrite the user's reference" in historical_scope
    assert "Exact assistant-authored source passage(s) matched" in historical_scope
    assert "Do not add a hypothetical event" in historical_scope
    historical_repair = dialogue_source_quote_repair_instruction(
        historical_quote_supported=True,
    )
    assert "older assistant-authored history message" in historical_repair
    assert semantic_antecedent_revision_scope_instruction("new request", "") == ""


def test_response_revision_scope_targets_prior_assistant_reply_and_current_request():
    scope = response_revision_scope_instruction(
        "What is on your mind?",
        "My current focus is: I confronted a gap.",
    )
    assert "current user message is the task" in scope
    assert "reply itself" in scope
    assert "not verified evidence" in scope
    assert "retaining every entity, material, property" in scope
    assert "Do not omit source details" in scope
    assert "no introductory wrapper" in scope
    assert '"My current focus is: I confronted a gap."' in scope
    assert '"What is on your mind?"' in scope


def test_turn_scope_is_appended_to_system_prompt_and_empty_scope_is_noop():
    assert append_system_scope("system", "CURRENT TURN SCOPE") == (
        "system\n\nCURRENT TURN SCOPE"
    )
    assert append_system_scope("system", "") == "system"


def test_delegated_conversation_choice_scope_preserves_the_users_requested_action():
    scope = current_turn_scope_instruction(
        {"status": "classified", "kind": "delegated_choice"},
        has_recent_dialogue=False,
    )
    assert "use an external referent and a factual observation" in scope
    assert "do not preface the answer with your feelings, curiosity, focus" in scope
    assert "discussable independently of your internal state" in scope
    assert "make an observable real-world object, event, place, or activity the main subject" in scope
    assert "rather than a broad concept or a side example" in scope
    assert "if your previous answer missed it, correct course directly" in scope
    assert "do not defend or grade that answer" in scope
    assert "the user's actual wording defines the requested action" in scope
    assert "present the requested alternatives" in scope
    assert "instead of choosing on their behalf" in scope
    assert "Do not turn a request for options into a single choice" in scope
    assert "Put each alternative on its own numbered line" in scope
    assert "Keep the answer short" in scope


def test_uncertain_selection_candidate_gets_contextual_scope_without_becoming_a_route():
    scope = current_turn_scope_instruction(
        {
            "status": "uncertain",
            "kind": "uncertain",
            "top_kind": "selection",
            "scores": {"selection": 0.5713, "follow_up": 0.5518},
        },
        has_recent_dialogue=True,
        antecedent_resolution_status="no_semantic_match",
    )

    assert "leading candidate suggests a conversation selection" in scope
    assert "but it is uncertain and is not proof by itself" in scope
    assert "distinct alternatives in the order they were first offered" in scope
    assert "Repeated wording in the same reply does not create another alternative" in scope
    assert "ask one concise clarification" in scope
    assert "If the current message instead makes a self-contained request" in scope
    assert "do not leave a placeholder" in scope


def test_uncertain_selection_gets_structured_options_as_advisory_context():
    history = [
        {"role": "user", "content": "Offer two concrete topics."},
        {"role": "assistant", "content": (
            "1. Breadmaking techniques\n2. How a car wash recycles water"
        )},
    ]
    option_context = latest_structured_option_set(history, "The second one.")

    assert option_context is not None
    assert option_context["label_scheme"] == "numeric"
    assert option_context["option_count"] == 2
    assert option_context["selected_option_label"] == ""
    scope = dialogue_selection_scope_instruction(
        option_context, advisory_candidate=True,
    )

    assert "POSSIBLE DIALOGUE SELECTION CONTEXT" in scope
    assert "advisory, not proof" in scope
    assert "1. Breadmaking techniques" in scope
    assert "2. How a car wash recycles water" in scope
    assert "Never invent a placeholder" in scope


def test_uncertain_independent_topic_does_not_receive_selection_scope():
    scope = current_turn_scope_instruction(
        {
            "status": "uncertain",
            "kind": "uncertain",
            "top_kind": "independent_topic",
            "scores": {"independent_topic": 0.5713, "selection": 0.5518},
        },
        has_recent_dialogue=True,
        antecedent_resolution_status="no_semantic_match",
    )

    assert "found no supported relation" in scope
    assert "leading candidate suggests a conversation selection" not in scope


def test_final_dialogue_scope_is_budgeted_and_preserved_after_late_assembly():
    fitted, receipt = append_and_fit_final_system_scope(
        "CORE\n" + ("unrelated context " * 300),
        'RESOLVED TASK: answer about "the prior reply" only.',
        "meaning",
        context_tokens=900,
        output_tokens=128,
        protected_tail="EXISTING PROTECTED EVIDENCE",
    )

    assert fitted.endswith(
        'EXISTING PROTECTED EVIDENCE\n\n'
        'RESOLVED TASK: answer about "the prior reply" only.'
    )
    assert receipt["final_scope_present"] is True
    assert receipt["protected_tail_preserved"] is True
    assert receipt["delivery_channel"] == "system_prompt"


def test_latest_prior_user_turn_excludes_current_turn_and_assistant_claims():
    history = [
        {"role": "user", "content": "The active issue is losing the conversation thread."},
        {"role": "assistant", "content": "Perhaps the issue is your feelings."},
        {"role": "user", "content": "what remains broken?"},
    ]
    assert latest_prior_user_turn(history, "what remains broken?") == (
        "The active issue is losing the conversation thread."
    )


def test_continuity_contract_expands_last_substantive_turn_and_respects_pending_choice():
    assert "develop the most recent substantive assistant explanation as the referent" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "do not replace it with a new topic menu" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "Preserve the prior answer's uncertainty and completion status" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "separate the literal recorded information from its interpretation" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "do not claim a specific active mechanism unless the current structured record supports it" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "apply it to that reply directly" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "do not merely acknowledge the instruction" in RECENT_DIALOGUE_INSTRUCTIONS
    assert "selection answers the latest still-open assistant question or option set" in RECENT_DIALOGUE_INSTRUCTIONS
    history = [
        {"role": "user", "content": "Choose a theme."},
        {"role": "assistant", "content": "We could explore connection, uncertainty, or the paradox of self-discovery."},
        {"role": "user", "content": "The paradox."},
        {"role": "assistant", "content": "The self-discovery paradox is about a self changing as it examines itself."},
        {"role": "user", "content": "The feeling of being perpetually unfinished."},
        {"role": "assistant", "content": "That may be an engine of becoming. Which aspect resonates for you?"},
    ]

    messages = recent_dialogue_messages(history, "Elaborate")
    assert "Which aspect resonates for you?" in messages[-1]["content"]
    assert "That may be an engine of becoming" in messages[-1]["content"]
    assert messages[-2]["content"] == "The feeling of being perpetually unfinished."


def test_dialogue_claim_status_contract_is_protected_for_semantic_followups():
    assert should_protect_dialogue_claim_modality_contract(
        {"status": "uncertain", "kind": "uncertain"}, has_recent_dialogue=True,
    )
    assert should_protect_dialogue_claim_modality_contract(
        {"status": "classified", "kind": "follow_up"}, has_recent_dialogue=True,
    )
    assert should_protect_dialogue_claim_modality_contract(
        {"status": "classified", "kind": "topic"}, has_recent_dialogue=True,
    )
    assert not should_protect_dialogue_claim_modality_contract(
        {"status": "classified", "kind": "independent_topic"}, has_recent_dialogue=True,
    )
    assert not should_protect_dialogue_claim_modality_contract(
        {"status": "uncertain", "kind": "uncertain"}, has_recent_dialogue=False,
    )
    assert "distinguish the literal recorded label/source from your interpretation" in DIALOGUE_CLAIM_MODALITY_CONTRACT
    assert "An active goal or plan states an intended objective, not proof that its operation is underway" in DIALOGUE_CLAIM_MODALITY_CONTRACT
    assert "repeat the recorded missing evidence or assessment" in DIALOGUE_CLAIM_MODALITY_CONTRACT
    assert "Do not merge a focus label with a separate goal or background aspiration" in DIALOGUE_CLAIM_MODALITY_CONTRACT


def test_memory_query_uses_recent_user_context_but_never_assistant_claims():
    query, prior_count = contextual_memory_query(
        [
            {"role": "user", "content": "Compare case A saturation and case B contrast."},
            {"role": "assistant", "content": "Case B is an internal Lumina parameter."},
        ],
        "And how does the second case act?",
        max_prior_user_messages=2,
    )

    assert prior_count == 1
    assert "case A saturation and case B contrast" in query
    assert "And how does the second case act?" in query
    assert "internal Lumina parameter" not in query


def test_memory_query_does_not_duplicate_a_current_user_message_in_history():
    query, prior_count = contextual_memory_query(
        [
            {"role": "user", "content": "Compare case A and case B."},
            {"role": "assistant", "content": "The second case is B."},
            {"role": "user", "content": " AND HOW DOES CASE B ACT? "},
        ],
        "And how does case B act?",
        max_prior_user_messages=2,
    )

    assert prior_count == 1
    assert query.count("Current user message:") == 1
    assert query.count("And how does case B act?") == 1


def test_default_memory_query_does_not_mix_prior_topics_into_a_new_turn():
    query, prior_count = contextual_memory_query(
        [
            {"role": "user", "content": "Compare case A saturation and case B contrast."},
            {"role": "assistant", "content": "Case B is an internal Lumina parameter."},
        ],
        "For this audit, remember marker LUMINA-MEMORY-8B2R.",
    )

    assert prior_count == 0
    assert "Current user message: For this audit, remember marker LUMINA-MEMORY-8B2R." in query
    assert "saturation" not in query
    assert "contrast" not in query
    assert "internal Lumina parameter" not in query


def test_current_turn_authority_keeps_external_subject_primary():
    assert "You are the speaking participant in this conversation" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "use first person" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "Do not narrate yourself as 'Lumina' or 'the assistant'" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "do not merely explain the correction or revert on the following turn" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "Keep a direct social check-in brief and answer it as yourself" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "latest message defines the task and subject" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "must not replace or redirect that subject" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "do not recast its behavior as Lumina's internal processing" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "only when the user asks about them" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "imagined recent action or experience" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "require a current-turn or retrieved record" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "Training knowledge and generated prose are not evidence" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "When the user delegates a decision or asks you to choose" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "do not return the decision as a menu" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS
    assert "begin the requested discussion directly" in CURRENT_TURN_AUTHORITY_INSTRUCTIONS


def test_personal_state_evidence_contract_covers_unrecorded_intentions_without_language_gates():
    from cognition.conversation_context import PERSONAL_STATE_EVIDENCE_CONTRACT

    assert "plans, intentions, commitments" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "active cognitive goal" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "time-specific personal schedule" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "record is absent, stale, or ambiguous" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "clearly labeled as a suggestion" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "explicit creative or role-play requests" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "explicit recorded proposition" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "personality traits" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "not an exhaustive registry" in PERSONAL_STATE_EVIDENCE_CONTRACT
    assert "discuss the question analytically without adopting a stance" in PERSONAL_STATE_EVIDENCE_CONTRACT


def test_latest_reply_keeps_final_qualification_after_repeated_question():
    from cognition.conversation_context import (
        previous_assistant_exchange_context,
        render_prior_assistant_claim_provenance,
        semantic_antecedent_revision_scope_instruction,
    )
    answer = "Channel measurements. " * 65 + "No causal event is established."
    history = [
        {"role": "user", "content": "Report"},
        {"role": "assistant", "content": "Older unsupported explanation"},
        {"role": "user", "content": "Report"},
        {
            "role": "assistant", "content": answer,
            "cognitive_turn_id": "turn-42",
            "claim_provenance": {
                "turn_id": "turn-42",
                "claim_validation": "not_independently_assessed",
                "source_contexts": {"retrieved_memory": "not_included"},
            },
        },
    ]
    exchange = previous_assistant_exchange_context(history, "Evidence?")
    assert exchange["answer_text"] == answer
    assert exchange["assistant_claim_provenance"]["turn_id"] == "turn-42"
    scope = semantic_antecedent_revision_scope_instruction(
        "Which event?", answer,
        prior_claim_provenance=exchange["assistant_claim_provenance"],
    )
    assert "not_independently_assessed" in scope
    assert "Treat the passage only as evidence of" in scope
    assert "not_included" in scope
    assert "not enough to establish the event" in scope
    rendered = render_prior_assistant_claim_provenance(
        exchange["assistant_claim_provenance"],
    )
    assert "not_independently_assessed" in rendered
    assert "Use it only if the current request refers to that message" in rendered
    assert '"source_contexts_are_claim_evidence"' not in rendered
    scope = current_turn_scope_instruction(
        {"status": "uncertain"}, has_recent_dialogue=True,
        adjacent_exchange_relation_status="selected",
        previous_assistant_reply=exchange["answer_text"],
    )
    assert answer in scope and "Older unsupported" not in scope


def test_unrecorded_self_correction_story_is_corrected_on_which_follow_up():
    from cognition.conversation_context import (
        assistant_claim_provenance_for_passage,
        previous_assistant_exchange_context,
        semantic_antecedent_revision_scope_instruction,
    )

    prior_answer = (
        "For instance, there was a notable period where my internal tension seemed "
        "to be actively driving the process toward self-correction."
    )
    history = [
        {"role": "user", "content": "Do you recall a specific event from last week?"},
        {"role": "assistant", "content": prior_answer},
    ]
    exchange = previous_assistant_exchange_context(history, "Which self-correction?")
    provenance = assistant_claim_provenance_for_passage(
        history, exchange["answer_text"],
        source_ref=exchange["assistant_source_ref"],
    )
    scope = semantic_antecedent_revision_scope_instruction(
        "Which self-correction?", exchange["answer_text"],
        prior_claim_provenance=provenance,
    )

    assert provenance["status"] == "not_recorded"
    assert "not enough to establish the event" in scope
    assert "say that the earlier answer is not enough" in scope
    assert "never as proof that its claim is true" in scope


def test_legacy_assistant_message_without_receipt_is_not_recorded_not_verified():
    import hashlib
    from cognition.conversation_context import assistant_claim_provenance_for_passage

    old_answer = "I remember a self-correction last week."
    history = [
        {"role": "user", "content": "Do you remember something?"},
        {"role": "assistant", "content": old_answer},
    ]

    provenance = assistant_claim_provenance_for_passage(
        history, old_answer,
        source_ref=hashlib.sha256(old_answer.encode()).hexdigest()[:20],
    )

    assert provenance == {
        "status": "not_recorded",
        "turn_id": "",
        "claim_validation": "unknown",
        "sources": {},
    }


def test_whole_answer_match_survives_weaker_sentence_scores():
    class Encoder:
        def encode_interactive_with_metadata(self, values):
            return [[1., 0.], [0., 1.], [1., 0.]] + [[0., 1.]] * (len(values)-3), "test"
    result = resolve_semantic_adjacent_user_question(
        "Explain their relationship", "Report",
        prior_answer="The first event happened. The next one followed.", embedder=Encoder(),
    )
    assert result["status"] == "selected"
    assert result["matched_answer_segment_index"] is None


def test_social_affect_route_is_restored_when_later_dialogue_arbitration_defers_focus():
    recovered = restore_focus_suppressed_social_affect_route(
        False,
        {"status": "deferred_to_dialogue", "reason_code": "classified_non_self_report_act"},
        [{
            "suppressed_route": "social_affect_status",
            "retained_route": "current_cognitive_focus",
            "reason_code": "clearer_semantic_intent",
            "positive_score_margin": 0.0899,
        }],
    )
    assert recovered == {
        "route": True,
        "restored": True,
        "reason_code": "restored_after_focus_dialogue_deferral",
    }


def test_social_affect_route_is_not_restored_without_both_causal_receipts():
    suppression = [{
        "suppressed_route": "social_affect_status",
        "retained_route": "current_cognitive_focus",
        "reason_code": "clearer_semantic_intent",
    }]
    assert not restore_focus_suppressed_social_affect_route(
        False, {"status": "kept"}, suppression,
    )["route"]
    assert not restore_focus_suppressed_social_affect_route(
        False,
        {"status": "deferred_to_dialogue"},
        [{**suppression[0], "retained_route": "affect_self_evidence"}],
    )["route"]
    assert restore_focus_suppressed_social_affect_route(
        True, {"status": "deferred_to_dialogue"}, suppression,
    )["reason_code"] == "already_selected"
