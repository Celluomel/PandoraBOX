import sys
import unittest
from unittest.mock import patch
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", package)

from cognition.memory_retrieval import (
    exact_filename_recall_result,
    explicit_recall_abstention_result,
    explicit_recall_source_result,
    explicit_recall_search_term_groups,
    filter_recall_query_records,
    filter_recall_lane_for_route,
    faiss_l2_relevance,
    is_explicit_memory_recall_query,
    rank_documents,
    recent_dialogue_last_question_source_result,
    recent_dialogue_semantic_recall_source_result,
    recent_dialogue_semantic_recall_candidates,
    prior_user_dialogue_messages,
    semantic_user_recall_candidates,
    semantic_user_recall_context,
    delegate_abstained_recall_when_durable_context_was_delivered,
    tokenize,
)
from cognition.profile_flow import (
    _DURABLE_MEMORY_DEFAULT_EXAMPLES,
    _DURABLE_MEMORY_OPTOUT_EXAMPLES,
    _RESPONSE_FORMAT_REVISION_EXAMPLES,
    _SEMANTIC_TURN_KIND_EXAMPLES,
    _is_semantic_response_revision_candidate,
    _is_last_user_question_recall_candidate,
    classify_exact_value_recall_targets,
    classify_dialogue_recall_scope,
    dialogue_recall_scope_history_limit,
    resolve_dialogue_recall_intent,
    classify_memory_profile_intents,
    resolve_durable_memory_scope,
    classify_memory_source_roles,
    recall_target_allows_verbatim_message_fallback,
    recall_target_supports_extractive_source,
    _last_question_recall_act_agrees,
    _semantic_retrieval_supports_history_route,
    _semantic_turn_kind_route,
    _resolve_memory_profile_centroid_route,
    update_behavioral_user_profile,
    warm_memory_profile_router,
)


def test_durable_candidates_delivered_to_prompt_override_pre_generation_abstention():
    fingerprint = "a" * 64
    result = delegate_abstained_recall_when_durable_context_was_delivered(
        {"status": "abstained_no_relevant_source", "answer": "I could not find a source."},
        {"status": "selected", "output_fingerprint": fingerprint},
        {"status": "completed", "consumes": [{
            "stage": "durable_memory_recall_context",
            "fingerprint": fingerprint,
        }]},
    )

    assert result == {
        "answer": "",
        "status": "delegated_to_primary_generation",
        "source_ref": f"durable-context:{fingerprint[:20]}",
        "source_type": "durable_user_memory_candidates",
        "relevance": None,
        "selection_method": "delivered_context_pending_primary_support",
    }


def test_durable_recall_abstention_stays_closed_without_causal_prompt_delivery():
    abstention = {"status": "abstained_no_relevant_source", "answer": "No source."}
    fingerprint = "b" * 64

    assert delegate_abstained_recall_when_durable_context_was_delivered(
        abstention,
        {"status": "selected", "output_fingerprint": fingerprint},
        {"status": "completed", "consumes": []},
    ) is abstention
    assert delegate_abstained_recall_when_durable_context_was_delivered(
        abstention,
        {"status": "selected", "output_fingerprint": "invalid"},
        {"status": "completed", "consumes": [{
            "stage": "durable_memory_recall_context", "fingerprint": fingerprint,
        }]},
    ) is abstention


def test_dialogue_recall_scope_uses_semantic_evidence_and_preserves_broad_window():
    import cognition.profile_flow as profile_flow

    class ScopeEmbedder:
        embedding_space_id = "test-dialogue-recall-scope:text-embedding-nomic-embed-text-v1.5"

        def encode_interactive_with_metadata(self, texts):
            vectors = []
            for text in texts:
                if text in profile_flow._CURRENT_EXCHANGE_RECALL_SCOPE_EXAMPLES:
                    vectors.append([1.0, 0.0])
                elif text in profile_flow._BROADER_HISTORY_RECALL_SCOPE_EXAMPLES:
                    vectors.append([0.0, 1.0])
                elif text in {
                    "What was my first request in this short exchange? Quote it exactly.",
            "What was the first request I made in this exchange? Quote it exactly.",
                    "Quelle était ma première demande dans ce bref échange ?",
                }:
                    vectors.append([0.98, 0.02])
                elif text == "What did I ask in our conversation last week?":
                    vectors.append([0.02, 0.98])
                elif text == "A question whose retrieval scope is unclear.":
                    vectors.append([0.0, 0.0])
                else:
                    vectors.append([0.7071, 0.7071])
            return vectors, self.embedding_space_id

    embedder = ScopeEmbedder()
    scope_key = embedder.embedding_space_id
    profile_flow._DIALOGUE_RECALL_SCOPE_CENTROIDS.pop(scope_key, None)
    try:
        local = classify_dialogue_recall_scope(
            "What was my first request in this short exchange? Quote it exactly.",
            embedder=embedder,
        )
        local_french = classify_dialogue_recall_scope(
            "Quelle était ma première demande dans ce bref échange ?",
            embedder=embedder,
        )
        broad = classify_dialogue_recall_scope(
            "What did I ask in our conversation last week?",
            embedder=embedder,
        )
        uncertain = classify_dialogue_recall_scope(
            "A question whose retrieval scope is unclear.",
            embedder=embedder,
        )

        assert local["scope"] == "current_exchange"
        assert local_french["scope"] == "current_exchange"
        assert broad["scope"] == "broader_history"
        assert uncertain["scope"] == "uncertain"
        assert dialogue_recall_scope_history_limit(local) == 20
        assert dialogue_recall_scope_history_limit(broad) == 48
        assert dialogue_recall_scope_history_limit(uncertain) == 48

        resolved_broad = resolve_dialogue_recall_intent(
            {
                "intent": "uncertain",
                "semantic_turn_kind": {"status": "classified", "kind": "retrieval"},
            },
            broad,
        )
        unresolved = resolve_dialogue_recall_intent(
            {"intent": "uncertain", "semantic_turn_kind": "retrieval"}, uncertain,
        )
        unrelated = resolve_dialogue_recall_intent(
            {"intent": "uncertain", "semantic_turn_kind": "social"}, broad,
        )
        assert resolved_broad["intent"] == "history_recall"
        assert resolved_broad["dialogue_recall_intent_promotion"]["scope"] == "broader_history"
        assert unresolved["intent"] == "uncertain"
        assert "dialogue_recall_intent_promotion" not in unrelated
    finally:
        profile_flow._DIALOGUE_RECALL_SCOPE_CENTROIDS.pop(scope_key, None)


def test_memory_profile_router_classifies_ephemeral_scope_semantically_across_languages():
    class SemanticEmbedder:
        model_name = "text-embedding-nomic-embed-text-v1.5"
        embedding_space_id = "test:memory-scope:text-embedding-nomic-embed-text-v1.5"

        def encode_interactive_with_metadata(self, texts):
            vectors = []
            for text in texts:
                normalized = " ".join(str(text).split())
                if normalized in _DURABLE_MEMORY_OPTOUT_EXAMPLES:
                    vectors.append([1.0, 0.0, 0.0])
                elif normalized in _DURABLE_MEMORY_DEFAULT_EXAMPLES:
                    vectors.append([0.0, 1.0, 0.0])
                else:
                    vectors.append([0.0, 0.0, 1.0])
            return vectors, self.embedding_space_id

    routed = classify_memory_profile_intents(
        [
            "Ne conserve cette information que pour la conversation en cours, sans la mémoriser durablement.",
            "Pour cet exercice, je vais te donner un identifiant fictif. Ne conserve cette information que pour la conversation en cours, sans la mémoriser durablement. Réponds simplement par noté.",
            "Keep this information only in the current conversation and do not remember it later.",
            "Ne le conserve pas durablement.",
            "Use this detail only in the current conversation; do not store it as a lasting memory or a personal profile fact.",
            "I would keep mint in its own pot.",
            "Please save this fact so you can recall it in a later conversation.",
            "Mémorise le nom pour les prochaines conversations.",
            "A simple unrelated question.",
        ],
        embedder=SemanticEmbedder(),
    )

    assert routed[0]["durable_memory_opt_out"] is True
    assert routed[0]["durable_memory_scope_status"] == "classified_ephemeral_only"
    assert routed[1]["durable_memory_opt_out"] is True
    assert routed[1]["durable_memory_scope_evidence"] == "sentence_segment"
    assert routed[2]["durable_memory_opt_out"] is True
    assert routed[3]["durable_memory_opt_out"] is True
    assert routed[4]["durable_memory_opt_out"] is True
    assert routed[5]["durable_memory_opt_out"] is False
    assert routed[6]["durable_memory_opt_out"] is False
    assert routed[7]["durable_memory_opt_in"] is True
    assert routed[8]["durable_memory_opt_out"] is False


def test_ephemeral_memory_scope_inherits_through_semantic_history_recall():
    source = {
        "durable_memory_opt_out": True,
        "durable_memory_scope_status": "classified_ephemeral_only",
    }
    current_recall = {
        "intent": "uncertain",
        "history_similarity": 0.718,
        "profile_similarity": 0.6462,
        "general_similarity": 0.6803,
        "semantic_turn_kind": {
            "status": "uncertain",
            "top_kind": "prior_answer_revision",
            "top_similarity": 0.7274,
        },
    }

    resolved = resolve_durable_memory_scope(
        current_recall, [source], ["The fictional code BRUME-71Q stays temporary."]
    )

    assert resolved["scope"] == "ephemeral_only"
    assert resolved["reason_code"] == "inherited_recent_ephemeral_history_recall"
    assert resolved["source_user_offset"] == -1
    assert len(resolved["source_user_input_sha256"]) == 64


def test_ephemeral_memory_scope_inherits_from_selected_adjacent_reply_relation():
    import hashlib

    prior_message = "The fictional audit marker stays in this conversation only."
    source = {
        "durable_memory_opt_out": True,
        "durable_memory_scope_status": "classified_ephemeral_only",
    }
    current_followup = {
        "intent": "uncertain",
        "history_similarity": 0.6897,
        "profile_similarity": 0.6214,
        "general_similarity": 0.6866,
        "semantic_turn_kind": {
            "status": "uncertain",
            "top_kind": "prior_answer_content_recall",
            "top_similarity": 0.7577,
        },
    }
    relation = {
        "status": "selected",
        "matched_role": "assistant_reply",
        "source_ref": hashlib.sha256(prior_message.encode()).hexdigest()[:20],
        "answer_source_ref": "prior-assistant-source-ref",
        "answer_similarity": 0.794,
        "relation_margin": 0.0122,
        "embedding_space": (
            "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"
        ),
    }

    resolved = resolve_durable_memory_scope(
        current_followup,
        [source],
        [prior_message],
        adjacent_dialogue_relation=relation,
    )

    assert resolved["scope"] == "ephemeral_only"
    assert resolved["reason_code"] == "inherited_recent_ephemeral_history_recall"
    assert resolved["source_user_offset"] == -1
    assert resolved["conversation_relation_status"] == "selected"
    assert resolved["conversation_relation_source_ref"] == relation["source_ref"]


def test_ephemeral_scope_follows_selected_assistant_antecedent_to_its_opted_out_source():
    import hashlib

    source_message = (
        "For this temporary exchange, amber means caution and teal means readiness. "
        "Please do not retain these details as lasting memory or profile facts."
    )
    source = {
        "durable_memory_opt_out": True,
        "durable_memory_scope_status": "classified_ephemeral_only",
    }
    antecedent = {
        "status": "selected",
        "source_kind": "active_dialogue",
        "source_ref": "assistant-answer-ref",
        "source_question_ref": hashlib.sha256(source_message.encode()).hexdigest()[:20],
        "similarity": 0.71,
        "margin": 0.08,
    }

    resolved = resolve_durable_memory_scope(
        {
            "intent": "uncertain",
            "semantic_turn_kind": {
                "status": "uncertain",
                "top_kind": "other",
                "top_similarity": 0.51,
            },
        },
        [source],
        [source_message],
        conversation_antecedent=antecedent,
    )

    assert resolved["scope"] == "ephemeral_only"
    assert resolved["conversation_antecedent_status"] == "matched_ephemeral_source"
    assert resolved["conversation_antecedent_source_ref"] == "assistant-answer-ref"
    assert resolved["source_user_input_sha256"] == hashlib.sha256(source_message.encode()).hexdigest()


def test_ephemeral_scope_follows_selected_user_source_when_acknowledgment_has_no_fact():
    import hashlib

    source_message = (
        "For this temporary exchange, the fictional lighthouse Vela signals amber "
        "for caution and blue for clear water. Use these details only in this chat; "
        "do not save them as lasting memory or profile facts."
    )
    source_ref = hashlib.sha256(" ".join(source_message.split()).encode()).hexdigest()[:20]

    resolved = resolve_durable_memory_scope(
        {
            "intent": "uncertain",
            "semantic_turn_kind": {"status": "uncertain", "kind": "uncertain"},
        },
        [{"durable_memory_opt_out": True}],
        [source_message],
        semantic_user_source={
            "status": "selected",
            "source_ref": source_ref,
            "similarity": 0.67,
            "margin": 0.08,
        },
    )

    assert resolved["scope"] == "ephemeral_only"
    assert resolved["reason_code"] == "inherited_recent_ephemeral_history_recall"
    assert resolved["semantic_user_source_status"] == "matched_ephemeral_source"
    assert resolved["semantic_user_source_ref"] == source_ref


def test_ephemeral_scope_rejects_selected_user_source_for_another_opt_out_message():
    import hashlib

    source_message = "The temporary fact is only for this conversation."
    unrelated_message = "A different earlier question about a separate subject."
    source_ref = hashlib.sha256(" ".join(unrelated_message.split()).encode()).hexdigest()[:20]

    resolved = resolve_durable_memory_scope(
        {"intent": "uncertain"},
        [{"durable_memory_opt_out": True}],
        [source_message],
        semantic_user_source={"status": "selected", "source_ref": source_ref},
    )

    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "current_turn_not_linked_to_ephemeral_history"


def test_ephemeral_scope_follows_ambiguous_source_candidate_when_exact_source_is_opted_out():
    import hashlib

    source_message = (
        "For this temporary exchange, the fictional beacon Nacre-82R uses violet "
        "for calm harbor and orange for restricted shallows. Use these details "
        "only in this chat; do not save them as lasting memory or profile facts."
    )
    source_ref = hashlib.sha256(" ".join(source_message.split()).encode()).hexdigest()[:20]

    resolved = resolve_durable_memory_scope(
        {"intent": "uncertain"},
        [{"durable_memory_opt_out": True}],
        [source_message],
        semantic_user_source={
            "status": "ambiguous",
            "source_ref": "",
            "supporting_candidates": [
                {"source_ref": "different-source-ref", "similarity": 0.681},
                {"source_ref": source_ref, "similarity": 0.664},
            ],
        },
    )

    assert resolved["scope"] == "ephemeral_only"
    assert resolved["reason_code"] == "inherited_recent_ephemeral_history_recall"
    assert resolved["semantic_user_source_status"] == "matched_ephemeral_candidate"
    assert resolved["semantic_user_source_ref"] == source_ref


def test_ephemeral_scope_does_not_follow_weak_ambiguous_source_candidate():
    import hashlib

    source_message = "The ephemeral detail should remain in this exchange only."
    source_ref = hashlib.sha256(" ".join(source_message.split()).encode()).hexdigest()[:20]
    resolved = resolve_durable_memory_scope(
        {"intent": "uncertain"},
        [{"durable_memory_opt_out": True}],
        [source_message],
        semantic_user_source={
            "status": "ambiguous",
            "supporting_candidates": [{"source_ref": source_ref, "similarity": 0.619}],
        },
    )

    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "current_turn_not_linked_to_ephemeral_history"


def test_ephemeral_scope_does_not_follow_antecedent_to_another_user_source():
    import hashlib

    source_message = "The ephemeral detail should remain in this exchange only."
    antecedent = {
        "status": "selected",
        "source_kind": "active_dialogue",
        "source_ref": "assistant-answer-ref",
        "source_question_ref": hashlib.sha256(b"a different source question").hexdigest()[:20],
        "similarity": 0.71,
        "margin": 0.08,
    }
    resolved = resolve_durable_memory_scope(
        {"intent": "uncertain"},
        [{"durable_memory_opt_out": True}],
        [source_message],
        conversation_antecedent=antecedent,
    )
    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "current_turn_not_linked_to_ephemeral_history"


def test_ephemeral_memory_scope_rejects_relation_for_different_prior_message():
    import hashlib

    current_followup = {
        "intent": "uncertain",
        "semantic_turn_kind": {
            "status": "uncertain",
            "top_kind": "prior_answer_content_recall",
            "top_similarity": 0.7577,
        },
    }
    relation = {
        "status": "selected",
        "matched_role": "assistant_reply",
        "source_ref": hashlib.sha256(b"a different prior message").hexdigest()[:20],
        "answer_source_ref": "prior-assistant-source-ref",
        "embedding_space": (
            "api:http://127.0.0.1:1234/v1:text-embedding-nomic-embed-text-v1.5"
        ),
    }

    resolved = resolve_durable_memory_scope(
        current_followup,
        [{"durable_memory_opt_out": True}],
        ["The fictional audit marker stays in this conversation only."],
        adjacent_dialogue_relation=relation,
    )

    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "current_turn_not_linked_to_ephemeral_history"


def test_ephemeral_memory_scope_does_not_inherit_topic_overlap_without_reply_relation():
    source = {"durable_memory_opt_out": True}
    current_followup = {
        "intent": "uncertain",
        "history_similarity": 0.69,
        "profile_similarity": 0.62,
        "general_similarity": 0.68,
        "semantic_turn_kind": {
            "status": "uncertain",
            "top_kind": "prior_answer_content_recall",
            "top_similarity": 0.7577,
        },
    }
    topic_only = {
        "status": "related_topic_only",
        "matched_role": "user_question",
        "source_ref": "prior-user-source-ref",
        "answer_source_ref": "prior-assistant-source-ref",
        "answer_similarity": 0.794,
        "relation_margin": 0.0122,
    }

    resolved = resolve_durable_memory_scope(
        current_followup,
        [source],
        adjacent_dialogue_relation=topic_only,
    )

    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "current_turn_not_linked_to_ephemeral_history"


def test_ephemeral_memory_scope_does_not_spread_to_unrelated_topic():
    source = {"durable_memory_opt_out": True}
    unrelated = {
        "intent": "uncertain",
        "history_similarity": 0.61,
        "profile_similarity": 0.62,
        "general_similarity": 0.68,
        "semantic_turn_kind": {
            "status": "classified", "kind": "independent_topic", "similarity": 0.74,
        },
    }

    resolved = resolve_durable_memory_scope(unrelated, [source])

    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "current_turn_not_linked_to_ephemeral_history"


def test_explicit_durable_memory_opt_in_overrides_inherited_ephemeral_scope():
    resolved = resolve_durable_memory_scope(
        {"durable_memory_opt_in": True},
        [{"durable_memory_opt_out": True}],
    )

    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "explicit_current_turn_opt_in"


def test_unrelated_intervening_user_turn_ends_inherited_ephemeral_scope():
    resolved = resolve_durable_memory_scope(
        {
            "intent": "history_recall",
            "history_similarity": 0.81,
            "profile_similarity": 0.60,
            "general_similarity": 0.62,
        },
        [
            {"durable_memory_opt_out": True},
            {
                "intent": "uncertain",
                "semantic_turn_kind": {
                    "status": "classified", "kind": "independent_topic", "similarity": 0.8,
                },
            },
        ],
    )

    assert resolved["scope"] == "durable"
    assert resolved["reason_code"] == "no_relevant_recent_ephemeral_source"


def test_behavioral_profile_does_not_persist_ephemeral_turns():
    calls = []

    class WorldModel:
        def update_from_interaction(self, **kwargs):
            calls.append(kwargs)

    receipt = update_behavioral_user_profile(
        WorldModel(), user_id="user-a", user_text="private temporary marker",
        response="acknowledged", emotion="neutral", human_interaction=True,
        durable_memory_allowed=False,
    )

    assert receipt["status"] == "skipped_by_scope"
    assert receipt["learning_scope"] == "ephemeral_only"
    assert receipt["persisted"] is False
    assert calls == []


def test_response_revision_uses_converging_instruction_and_revision_semantics():
    # Live trace for “Please reformulate your last sentence in simpler words”
    # measured 0.6221 revision similarity and a 0.0564 lead over the closest
    # revision competitor. Each score is uncalibrated, so both independent
    # semantic routes must agree.
    instruction = {"status": "classified", "kind": "instruction"}
    assert _is_semantic_response_revision_candidate(0.6221, 0.0564, instruction)
    assert not _is_semantic_response_revision_candidate(
        0.6221, 0.0564, {"status": "classified", "kind": "decision"},
    )
    assert not _is_semantic_response_revision_candidate(
        0.6221, 0.0399, instruction,
    )


def test_response_revision_prototypes_mean_rewrite_of_an_existing_answer():
    # A concise-answer instruction for the current question is a style request,
    # not a request to revise the previous assistant message. Keeping it out of
    # this semantic prototype prevents it from pulling standalone questions
    # into the prior-answer route.
    assert "In a short answer, answer the question I just asked." not in (
        _RESPONSE_FORMAT_REVISION_EXAMPLES
    )
    assert "Answer that same question briefly." not in _RESPONSE_FORMAT_REVISION_EXAMPLES
    assert "Respond briefly to the question I asked in the previous turn." not in (
        _RESPONSE_FORMAT_REVISION_EXAMPLES
    )
    assert "Say the same thing more simply, without adding anything." not in (
        _SEMANTIC_TURN_KIND_EXAMPLES["prior_answer_revision"]
    )
    assert "Restate the answer you just gave in a shorter form." in (
        _RESPONSE_FORMAT_REVISION_EXAMPLES
    )


def test_response_revision_uses_two_near_threshold_semantic_signals():
    ambiguous_follow_up = {
        "status": "uncertain",
        "kind": "uncertain",
        "top_kind": "follow_up",
        "top_similarity": 0.6661,
        "margin": 0.0288,
    }
    assert _is_semantic_response_revision_candidate(
        0.6684, 0.0292, ambiguous_follow_up,
    )
    assert not _is_semantic_response_revision_candidate(
        0.6684, 0.0249, ambiguous_follow_up,
    )
    assert not _is_semantic_response_revision_candidate(
        0.6684, 0.0292, {
            **ambiguous_follow_up, "top_kind": "topic",
        },
    )


def test_prior_answer_revision_act_is_separate_from_content_recall():
    revision = _semantic_turn_kind_route({
        "prior_answer_revision": 0.79,
        "prior_answer_content_recall": 0.73,
        "follow_up": 0.62,
    })
    recall = _semantic_turn_kind_route({
        "prior_answer_content_recall": 0.82,
        "prior_answer_revision": 0.64,
        "follow_up": 0.61,
    })

    assert revision["status"] == "classified"
    assert revision["kind"] == "prior_answer_revision"
    assert _is_semantic_response_revision_candidate(
        0.6749, 0.015, revision,
    )
    assert recall["status"] == "classified"
    assert recall["kind"] == "prior_answer_content_recall"
    assert not _is_semantic_response_revision_candidate(
        0.797, 0.1256, recall,
    )


def test_choice_rationale_is_classified_as_cross_lingual_follow_up():
    examples = _SEMANTIC_TURN_KIND_EXAMPLES["follow_up"]
    assert "Why did you choose that subject rather than the other one?" in examples
    assert "Qu’est-ce qui a motivé ton choix de ce sujet ?" in examples
    assert "Warum hast du dieses Thema ausgewählt?" in examples

    # Current Nomic v1.5 scores for "Why did you choose that subject?"
    # after adding the multilingual rationale prototypes. These scores cross
    # the production similarity and margin gates and were previously an
    # uncertain delegated-choice result (0.6843 vs follow-up 0.6788).
    route = _semantic_turn_kind_route({
        "follow_up": 0.7416,
        "delegated_choice": 0.6843,
        "retrieval": 0.6660,
    }, embedding_space="nomic_v1.5")
    assert route["status"] == "classified"
    assert route["kind"] == "follow_up"
    assert route["margin"] == 0.0573


class _SemanticSourceMatchEmbedder:
    embedding_space_id = "test-source-match:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        import numpy as np
        rows = []
        for text in texts:
            value = str(text).casefold()
            if "théière" in value or "imaginary teapot" in value:
                rows.append([0.0, 1.0])
            elif (
                "ambre-loutre-47" in value or "color words" in value
                or "marqueur synthétique" in value
                or "quelles explications" in value
                or "blue notebook" in value or "qualification did i attach" in value
            ):
                rows.append([1.0, 0.0])
            elif "merci pour cette synthèse" in value:
                rows.append([0.0, 1.0])
            elif "concern about memory recall" in value or "memory recall and how my user profile" in value:
                rows.append([1.0, 0.0])
            elif "plusieurs explications restent possibles" in value:
                rows.append([1.0, 0.0])
            else:
                rows.append([0.0, 1.0])
        return [np.asarray(row, dtype=float).tolist() for row in rows], self.embedding_space_id


class _RecallTargetIntentEmbedder:
    embedding_space_id = "test-recall-target:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        import numpy as np
        from cognition.profile_flow import (
            _EXACT_VALUE_RECALL_TARGET_EXAMPLES,
            _GENERAL_HISTORY_RECALL_TARGET_EXAMPLES,
        )
        vectors = []
        for text in texts:
            if text in _EXACT_VALUE_RECALL_TARGET_EXAMPLES:
                vectors.append([1.0, 0.0])
            elif text in _GENERAL_HISTORY_RECALL_TARGET_EXAMPLES:
                vectors.append([0.0, 1.0])
            elif any(marker in text.casefold() for marker in (
                "precise token", "marqueur exact", "fictional-named-value-recall-control",
            )):
                vectors.append([0.9, 0.1])
            elif "what concern" in text.casefold() or "quelle préoccupation" in text.casefold():
                vectors.append([0.1, 0.9])
            else:
                vectors.append([0.7, 0.7])
        return np.asarray(vectors, dtype=float).tolist(), self.embedding_space_id


class _MemoryProfileRouterEmbedder:
    """Deterministic semantic-router fixture; production uses Nomic vectors."""

    model_name = "test-memory-profile-router"
    embedding_space_id = "test-memory-profile-router:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        from cognition.profile_flow import (
            _GENERAL_MEMORY_PROFILE_EXAMPLES,
            _CURRENT_OBSERVATION_QUERY_EXAMPLES,
            _HISTORY_RECALL_EXAMPLES,
            _LAST_USER_QUESTION_EXAMPLES,
            _OTHER_HISTORY_RECALL_EXAMPLES,
            _NO_EXPLICIT_UNCERTAINTY_EXAMPLES,
            _NO_CONTINUING_COMMITMENT_EXAMPLES,
            _PROFILE_LOOKUP_EXAMPLES,
            _PROFILE_FACT_SCOPE_EXAMPLES,
            _CONTINUING_COMMITMENT_EXAMPLES,
            _USER_UNCERTAINTY_EXAMPLES,
            _COMMUNICATIVE_POSTURE_EXAMPLES,
            _RESPONSE_FORMAT_REVISION_EXAMPLES,
            _RESPONSE_ACKNOWLEDGMENT_EXAMPLES,
            _FUTURE_RESPONSE_STYLE_EXAMPLES,
            _SEMANTIC_TURN_KIND_EXAMPLES,
            _PROFILE_SUBJECT_USER_EXAMPLES,
            _PROFILE_SUBJECT_ASSISTANT_EXAMPLES,
            _PROFILE_BROAD_QUERY_EXAMPLES,
            _PROFILE_SPECIFIC_QUERY_EXAMPLES,
        )

        if isinstance(texts, str):
            texts = [texts]
        prototype_count = (
            len(_PROFILE_LOOKUP_EXAMPLES)
            + len(_HISTORY_RECALL_EXAMPLES)
            + len(_GENERAL_MEMORY_PROFILE_EXAMPLES)
            + len(_LAST_USER_QUESTION_EXAMPLES)
            + len(_OTHER_HISTORY_RECALL_EXAMPLES)
        )
        category_count = sum(len(items) for items in _PROFILE_FACT_SCOPE_EXAMPLES.values())
        uncertainty_positive_start = prototype_count + category_count
        uncertainty_negative_start = uncertainty_positive_start + len(_USER_UNCERTAINTY_EXAMPLES)
        commitment_positive_start = uncertainty_negative_start + len(_NO_EXPLICIT_UNCERTAINTY_EXAMPLES)
        commitment_negative_start = commitment_positive_start + len(_CONTINUING_COMMITMENT_EXAMPLES)
        posture_start = commitment_negative_start + len(_NO_CONTINUING_COMMITMENT_EXAMPLES)
        posture_example_count = sum(
            len(examples) for examples in _COMMUNICATIVE_POSTURE_EXAMPLES.values()
        )
        response_revision_start = posture_start + posture_example_count
        response_ack_start = response_revision_start + len(_RESPONSE_FORMAT_REVISION_EXAMPLES)
        future_style_start = response_ack_start + len(_RESPONSE_ACKNOWLEDGMENT_EXAMPLES)
        semantic_kind_start = future_style_start + len(_FUTURE_RESPONSE_STYLE_EXAMPLES)
        semantic_kind_count = sum(len(items) for items in _SEMANTIC_TURN_KIND_EXAMPLES.values())
        semantic_axis_start = 9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES) + 3
        semantic_kind_axis = {
            kind: semantic_axis_start + offset
            for offset, kind in enumerate(_SEMANTIC_TURN_KIND_EXAMPLES)
        }
        current_observation_axis = semantic_axis_start + len(semantic_kind_axis)
        profile_subject_user_start = semantic_kind_start + semantic_kind_count
        profile_subject_assistant_start = (
            profile_subject_user_start + len(_PROFILE_SUBJECT_USER_EXAMPLES)
        )
        profile_broad_start = (
            profile_subject_assistant_start + len(_PROFILE_SUBJECT_ASSISTANT_EXAMPLES)
        )
        profile_specific_start = profile_broad_start + len(_PROFILE_BROAD_QUERY_EXAMPLES)
        current_observation_start = (
            profile_specific_start + len(_PROFILE_SPECIFIC_QUERY_EXAMPLES)
        )
        query_start = current_observation_start + len(_CURRENT_OBSERVATION_QUERY_EXAMPLES)
        batch_has_prototypes = len(texts) > query_start
        vectors = []
        for index, text in enumerate(texts):
            if not batch_has_prototypes:
                if "semantic-topic-control" in text.casefold():
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[semantic_kind_axis["topic"]] = 1.0
                    vectors.append(row)
                elif "semantic-instruction-control" in text.casefold():
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[semantic_kind_axis["instruction"]] = 1.0
                    vectors.append(row)
                elif "semantic-delegated-choice-control" in text.casefold():
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[semantic_kind_axis["delegated_choice"]] = 1.0
                    vectors.append(row)
                elif any(marker in text.casefold() for marker in (
                    "peux tu me donner les données actuelles du body",
                    "tell me the current sensor readings",
                    "je voudrais connaître les dernières mesures des capteurs",
                )):
                    row = [0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES))
                    seeking_index = list(_COMMUNICATIVE_POSTURE_EXAMPLES).index("seeking_answer")
                    row[9 + seeking_index] = 1.0
                    vectors.append(row)
                elif "unverified-history-act" in text.casefold():
                    vectors.append([0.0, 0.95, 0.312] + [0.0] * (semantic_axis_start + len(semantic_kind_axis) - 3))
                elif "body-last-question-conflict-control" in text.casefold():
                    row = [0.0] * (current_observation_axis + 1)
                    row[1] = 0.1
                    row[2] = 0.1
                    row[7] = 1.0
                    row[current_observation_axis] = 1.0
                    vectors.append(row)
                elif "current-body-data-control" in text.casefold():
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[1] = 1.3
                    row[2] = 0.5
                    row[semantic_kind_axis["topic"]] = 1.2
                    row.extend([0.0])
                    row[current_observation_axis] = 1.2
                    vectors.append(row)
                elif "believe in god" in text.casefold():
                    vectors.append([0.0] * 10 + [1.0] + [0.0] * (len(_COMMUNICATIVE_POSTURE_EXAMPLES) - 2))
                elif any(marker in text.casefold() for marker in (
                    "i am committed", "keep pursuing this goal", "je m'engage",
                    "poursuivre ce projet", "quiero continuar este proyecto",
                    "ich möchte dieses vorhaben",
                )):
                    vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
                elif any(marker in text.casefold() for marker in (
                    "what uncertainties are you tracking", "quelles incertitudes",
                    "what goals are currently active", "quels objectifs sont actuellement actifs",
                    "explain how the system stores", "one-time question",
                )):
                    vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
                elif any(marker in text.casefold() for marker in (
                    "i am uncertain", "i do not know which", "cannot distinguish",
                    "je doute", "je ne sais pas encore", "no estoy seguro", "ich bin unsicher",
                )):
                    vectors.append([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
                elif "subtype-only-last-question" in text.casefold():
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[7] = 1.0
                    row[semantic_kind_axis["retrieval"]] = 1.0
                    vectors.append(row)
                elif "response-format-revision-query" in text.casefold():
                    vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [1.0, 0.0, 0.0])
                elif "response-acknowledgment-query" in text.casefold():
                    vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 1.0, 0.0])
                elif "future-response-style-query" in text.casefold():
                    vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 0.0, 1.0])
                elif any(marker in text.casefold() for marker in (
                    "avoid assuming", "not assume", "assumptions to avoid",
                )):
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[1] = 1.0
                    row[8] = 0.5
                    row[semantic_kind_axis["retrieval"]] = 1.0
                    vectors.append(row)
                elif any(marker in text.casefold() for marker in (
                    "last question", "most recent question", "dernière question",
                    "última pregunta", "letzte frage",
                )):
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[1] = 0.3
                    row[7] = 1.4
                    row[semantic_kind_axis["retrieval"]] = 1.0
                    vectors.append(row)
                elif "response-format-revision-query" in text.casefold():
                    vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [1.0, 0.0, 0.0])
                elif "response-acknowledgment-query" in text.casefold():
                    vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 1.0, 0.0])
                elif "future-response-style-query" in text.casefold():
                    vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 0.0, 1.0])
                elif any(marker in text.casefold() for marker in (
                    "previous conversations", "conversation précédente",
                )):
                    row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                    row[1] = 1.0
                    row[8] = 0.5
                    row[semantic_kind_axis["retrieval"]] = 1.0
                    vectors.append(row)
                elif "explicitly stored" in text.casefold():
                    vectors.append([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
                elif "stance:challenging" in text.casefold():
                    vectors.append([0.0] * 12 + [1.0] + [0.0] * (len(_COMMUNICATIVE_POSTURE_EXAMPLES) - 4))
                else:
                    vectors.append([0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
                expected_query_width = current_observation_axis + 1
                vectors[-1].extend([0.0] * max(0, expected_query_width - len(vectors[-1])))
                continue
            if index < len(_PROFILE_LOOKUP_EXAMPLES):
                vectors.append([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            elif index < len(_PROFILE_LOOKUP_EXAMPLES) + len(_HISTORY_RECALL_EXAMPLES):
                vectors.append([0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            elif index < len(_PROFILE_LOOKUP_EXAMPLES) + len(_HISTORY_RECALL_EXAMPLES) + len(_GENERAL_MEMORY_PROFILE_EXAMPLES):
                vectors.append([0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            elif index < len(_PROFILE_LOOKUP_EXAMPLES) + len(_HISTORY_RECALL_EXAMPLES) + len(_GENERAL_MEMORY_PROFILE_EXAMPLES) + len(_LAST_USER_QUESTION_EXAMPLES):
                vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0])
            elif index < prototype_count:
                vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
            elif current_observation_start <= index < query_start:
                row = [0.0] * (current_observation_axis + 1)
                row[current_observation_axis] = 1.0
                vectors.append(row)
            elif index < uncertainty_positive_start:
                vectors.append([0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            elif index < uncertainty_negative_start:
                vectors.append([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            elif index < commitment_positive_start:
                vectors.append([0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0])
            elif index < commitment_negative_start:
                vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0])
            elif index < posture_start:
                vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0])
            elif index < response_revision_start:
                offset = posture_start
                for posture_index, examples in enumerate(_COMMUNICATIVE_POSTURE_EXAMPLES.values()):
                    end = offset + len(examples)
                    if index < end:
                        row = [0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES))
                        row[9 + posture_index] = 1.0
                        vectors.append(row)
                        break
                    offset = end
            elif index < response_ack_start:
                vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [1.0, 0.0, 0.0])
            elif index < future_style_start:
                vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 1.0, 0.0])
            elif index < semantic_kind_start:
                vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 0.0, 1.0])
            elif index < query_start:
                row = [0.0] * (current_observation_axis + 1)
                if index < profile_subject_user_start:
                    offset = semantic_kind_start
                    for kind, examples in _SEMANTIC_TURN_KIND_EXAMPLES.items():
                        end = offset + len(examples)
                        if index < end:
                            row[semantic_kind_axis[kind]] = 1.0
                            break
                        offset = end
                elif index < profile_subject_assistant_start:
                    row[0] = 1.0
                elif index < profile_broad_start:
                    row[1] = 1.0
                elif index < profile_specific_start:
                    row[2] = 1.0
                else:
                    row[current_observation_axis] = 1.0
                vectors.append(row)
            elif "fictional-named-value-recall-control" in text.casefold():
                # The utterance asks for a user-supplied earlier name.
                # History and retrieval evidence agree while profile and
                # current-observation routes remain weak.
                row = [0.0] * (current_observation_axis + 1)
                row[1] = 1.0
                row[2] = 0.15
                row[semantic_kind_axis["retrieval"]] = 1.0
                vectors.append(row)
            elif "semantic-topic-control" in text.casefold():
                row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                row[semantic_kind_axis["topic"]] = 1.0
                vectors.append(row)
            elif "semantic-instruction-control" in text.casefold():
                row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                row[semantic_kind_axis["instruction"]] = 1.0
                vectors.append(row)
            elif "semantic-delegated-choice-control" in text.casefold():
                row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                row[semantic_kind_axis["delegated_choice"]] = 1.0
                vectors.append(row)
            elif any(marker in text.casefold() for marker in (
                "peux tu me donner les données actuelles du body",
                "tell me the current sensor readings",
                "je voudrais connaître les dernières mesures des capteurs",
            )):
                row = [0.0] * (current_observation_axis + 1)
                seeking_index = list(_COMMUNICATIVE_POSTURE_EXAMPLES).index("seeking_answer")
                row[9 + seeking_index] = 1.0
                vectors.append(row)
            elif "social-history-conflict" in text.casefold():
                row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                row[1] = 2 ** -0.5  # history-recall centroid
                row[semantic_kind_axis["social"]] = 2 ** -0.5
                vectors.append(row)
            elif "unverified-history-act" in text.casefold():
                # History centroid wins, while the independent speech-act
                # classifier has no evidence strong enough to choose a kind.
                vectors.append([0.0, 0.95, 0.312] + [0.0] * (semantic_axis_start + len(semantic_kind_axis) - 3))
            elif "current-body-data-control" in text.casefold():
                # A current sensor question is close to the history centroid,
                # but its present-observation scope competes with history recall.
                row = [0.0] * (current_observation_axis + 1)
                row[1] = 1.3
                row[2] = 0.5
                row[semantic_kind_axis["topic"]] = 1.2
                row[current_observation_axis] = 1.2
                vectors.append(row)
            elif "body-last-question-conflict-control" in text.casefold():
                # The last-question subtype can otherwise bypass the broad
                # history/current-observation comparison. Model that false
                # positive while keeping its subtype match strong.
                row = [0.0] * (current_observation_axis + 1)
                row[1] = 0.1
                row[2] = 0.1
                row[7] = 1.0
                row[current_observation_axis] = 1.0
                vectors.append(row)
            elif "immediate-last-question-control" in text.casefold():
                row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                row[7] = 1.0  # specific immediate-question target
                row[semantic_kind_axis["retrieval"]] = 1.0
                vectors.append(row)
            elif "acknowledgment-current-topic-control" in text.casefold():
                row = [0.0] * (current_observation_axis + 1)
                row[1] = 0.1
                row[2] = 0.1
                row[7] = 1.0  # misleading target similarity
                row[semantic_kind_axis["instruction"]] = 1.0
                vectors.append(row)
            elif "believe in god" in text.casefold():
                vectors.append([0.0] * 10 + [1.0] + [0.0] * (len(_COMMUNICATIVE_POSTURE_EXAMPLES) - 2))
            elif "near-history-centroid" in text.casefold():
                vectors.append([0.0, 0.714, 0.700, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
            elif "near-general-centroid" in text.casefold():
                vectors.append([0.0, 0.700, 0.714, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
            elif "response-format-revision-query" in text.casefold():
                vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [1.0, 0.0, 0.0])
            elif "response-acknowledgment-query" in text.casefold():
                vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 1.0, 0.0])
            elif "future-response-style-query" in text.casefold():
                vectors.append([0.0] * (9 + len(_COMMUNICATIVE_POSTURE_EXAMPLES)) + [0.0, 0.0, 1.0])
            elif "subtype-only-last-question" in text.casefold():
                row = [0.0] * (current_observation_axis + 1)
                row[7] = 1.0
                row[semantic_kind_axis["retrieval"]] = 1.0
                vectors.append(row)
            elif any(marker in text.casefold() for marker in (
                "i am committed", "keep pursuing this goal", "je m'engage",
                "poursuivre ce projet", "quiero continuar este proyecto",
                "ich möchte dieses vorhaben",
            )):
                vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
            elif any(marker in text.casefold() for marker in (
                "what uncertainties are you tracking", "quelles incertitudes",
                "what goals are currently active", "quels objectifs sont actuellement actifs",
                "explain how the system stores", "one-time question",
            )):
                vectors.append([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
            elif any(marker in text.casefold() for marker in (
                "i am uncertain", "i do not know which", "cannot distinguish",
                "je doute", "je ne sais pas encore", "no estoy seguro", "ich bin unsicher",
            )):
                vectors.append([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
            elif any(marker in text.casefold() for marker in (
                "last question", "most recent question", "dernière question",
                "última pregunta", "letzte frage",
            )):
                row = [0.0] * (current_observation_axis + 1)
                row[1] = 0.1
                row[7] = 1.0
                row[semantic_kind_axis["retrieval"]] = 1.0
                vectors.append(row)
            elif any(marker in text.casefold() for marker in (
                "avoid assuming", "not assume", "assumptions to avoid",
            )):
                row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                row[1] = 1.0
                row[semantic_kind_axis["retrieval"]] = 1.0
                vectors.append(row)
            elif any(marker in text.casefold() for marker in (
                "previous conversations", "conversation précédente",
            )):
                row = [0.0] * (semantic_axis_start + len(semantic_kind_axis))
                row[1] = 1.0
                row[semantic_kind_axis["retrieval"]] = 1.0
                vectors.append(row)
            elif "explicitly stored" in text.casefold():
                vectors.append([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
            elif "stance:challenging" in text.casefold():
                vectors.append([0.0] * 12 + [1.0] + [0.0] * (len(_COMMUNICATIVE_POSTURE_EXAMPLES) - 4))
            else:
                vectors.append([0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] + [0.0] * len(_COMMUNICATIVE_POSTURE_EXAMPLES))
        width = max((len(vector) for vector in vectors), default=0)
        vectors = [vector + [0.0] * (width - len(vector)) for vector in vectors]
        return vectors, self.embedding_space_id


class _ExactRecallEmbedder:
    """Deterministic fixture for the exact-value semantic source gate."""

    def encode_interactive_with_metadata(self, texts):
        query_mismatch = "projector" in str(texts[0]).casefold()
        vectors = [[0.0, 1.0] if query_mismatch else [1.0, 0.0]]
        vectors.extend([[1.0, 0.0] for _ in texts[1:]])
        return vectors, "test:text-embedding-nomic-embed-text-v1.5"


class _MemorySourceRoleEmbedder:
    """Independent deterministic fixture for source speech-act semantics."""

    model_name = "test-memory-source-role"
    embedding_space_id = "test-memory-source-role:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        from cognition.profile_flow import (
            _HISTORICAL_RECALL_REQUEST_EXAMPLES,
            _USER_SOURCE_STATEMENT_EXAMPLES,
        )

        if isinstance(texts, str):
            texts = [texts]
        source_count = len(_USER_SOURCE_STATEMENT_EXAMPLES)
        request_count = len(_HISTORICAL_RECALL_REQUEST_EXAMPLES)
        vectors = []
        for index, text in enumerate(texts):
            if index < source_count:
                vectors.append([1.0, 0.0])
            elif index < source_count + request_count:
                vectors.append([0.0, 1.0])
            elif "uncertain role" in text.casefold():
                vectors.append([0.707, 0.707])
            elif "borderline source" in text.casefold():
                vectors.append([0.715, 0.697])
            elif "borderline uncertain" in text.casefold():
                vectors.append([0.712, 0.702])
            elif "source statement" in text.casefold():
                vectors.append([1.0, 0.0])
            elif "made-up audit token" in text.casefold():
                vectors.append([1.0, 0.0])
            else:
                vectors.append([0.0, 1.0])
        return vectors, self.embedding_space_id


class MemoryRetrievalQualityTests(unittest.TestCase):
    def test_memory_profile_router_warmup_is_idempotent_and_nonconversational(self):
        import cognition.profile_flow as profile_flow

        embedder = type("WarmEmbedder", (), {
            "embedding_space_id": "test-router-warmup:text-embedding-nomic-embed-text-v1.5",
        })()
        key = embedder.embedding_space_id
        profile_flow._MEMORY_PROFILE_ROUTER_CENTROIDS.pop(key, None)

        def fake_classify(text, *, embedder):
            self.assertEqual(
                text,
                "Semantic router initialization probe; no user or history content.",
            )
            with profile_flow._MEMORY_PROFILE_ROUTER_LOCK:
                profile_flow._MEMORY_PROFILE_ROUTER_CENTROIDS[key] = ("test-centroids",)
            return {
                "status": "intent_uncertain",
                "embedding_work": {
                    "cache_hit_inputs": 0,
                    "cache_miss_inputs": 381,
                    "endpoint_requests": 12,
                    "endpoint_inputs": 381,
                },
            }

        try:
            with patch.object(profile_flow, "classify_memory_profile_intent", side_effect=fake_classify) as classify:
                warmed = warm_memory_profile_router(embedder=embedder)
                already_warm = warm_memory_profile_router(embedder=embedder)

            self.assertEqual(warmed["status"], "warmed")
            self.assertEqual(warmed["embedding_work"]["endpoint_inputs"], 381)
            self.assertEqual(already_warm["status"], "already_warm")
            self.assertEqual(classify.call_count, 1)
        finally:
            profile_flow._MEMORY_PROFILE_ROUTER_CENTROIDS.pop(key, None)

    DOCUMENTS = [
        "The Arduino Q development board was considered for PandoraBOX's future physical body and embodiment, with a movable camera and LiDAR.",
        "The car wash is 150 metres from Fred's home; walking would leave the vehicle behind, so he needs to drive it there.",
        "LM Studio loaded Gemma as a vision model that accepts image inputs for camera analysis.",
        "The face recognition camera has known people including Nino, Theodore, Fred, and Marion.",
        "Coqui is the selected text to speech provider, and its voice file must be selected in voice settings.",
        "Flux and PandoraBOX exchange messages through the network dialogue session.",
        "A cake needs to be placed in a preheated oven to bake properly.",
        "The cognitive dashboard shows planning, memory, and affect telemetry for the organism.",
        "Fred doit conduire sa voiture jusqu'au lavage auto ; à pied, il laisserait le véhicule chez lui.",
        "LM Studio a chargé Gemma, un modèle de vision capable de traiter les images.",
        "Le fournisseur Coqui doit utiliser le fichier de voix sélectionné dans les paramètres audio.",
    ]

    CASES = [
        ("Which development board was considered for PandoraBOX's physical embodiment?", 0),
        ("Why must Fred drive rather than walk to clean the vehicle?", 1),
        ("What computer vision model was loaded in LM Studio?", 2),
        ("Which familiar person does the face tracker know named Nino?", 3),
        ("Which speech provider needs its voice file selected?", 4),
        ("How do Flux and PandoraBOX exchange messages?", 5),
        ("Pourquoi Fred doit-il conduire sa voiture au lavage auto ?", 8),
        ("Quel modèle de vision est chargé dans LM Studio ?", 9),
        ("Quel fournisseur vocal utilise le fichier de voix sélectionné ?", 10),
    ]

    def test_bilingual_retrieval_benchmark_recall_and_rank(self):
        reciprocal_ranks = []
        recall_at_three = 0
        for query, expected_index in self.CASES:
            ranked = rank_documents(query, self.DOCUMENTS, limit=3)
            indices = [index for index, _ in ranked]
            if expected_index in indices:
                recall_at_three += 1
                reciprocal_ranks.append(1.0 / (indices.index(expected_index) + 1))
            else:
                reciprocal_ranks.append(0.0)

        self.assertEqual(recall_at_three, len(self.CASES))
        self.assertGreaterEqual(sum(reciprocal_ranks) / len(reciprocal_ranks), 0.8)

    def test_french_accents_are_normalized_and_empty_queries_return_nothing(self):
        self.assertEqual(tokenize("Épuisé, déjà, à côté"), ["epuise", "deja", "cote"])
        self.assertEqual(rank_documents("le et ou", self.DOCUMENTS), [])

    def test_explicit_recall_sql_terms_are_bounded_and_keep_accent_variants(self):
        groups = explicit_recall_search_term_groups(
            "Quelle valeur du capteur était indiquée précédemment ?"
        )
        self.assertLessEqual(len(groups), 12)
        self.assertIn(("capteur",), groups)
        self.assertIn(("précédemment", "precedemment"), groups)

    def test_normalized_faiss_squared_l2_maps_to_cosine_relevance(self):
        # For unit vectors, d² = 2 - 2*cosine. These values are the exact
        # geometric mapping, not an arbitrary threshold for accepting recall.
        self.assertEqual(faiss_l2_relevance(0.0), 1.0)
        self.assertEqual(faiss_l2_relevance(1.0), 0.5)
        self.assertEqual(faiss_l2_relevance(2.0), 0.0)
        self.assertEqual(faiss_l2_relevance(3.0), 0.0)
        self.assertEqual(faiss_l2_relevance(float("inf")), 0.0)

    def test_semantic_historical_intent_selects_a_strong_user_source_verbatim(self):
        query = (
            "From earlier conversations, what concern did I raise about memory recall "
            "and how my user profile is built?"
        )
        result = explicit_recall_source_result(query, [{
            "id": "source-1", "memory_type": "user_message", "relevance": 0.91,
            "text": "User message: I have a concern about memory recall and how my user profile is built from exchanges.",
        }], explicit_intent=True, embedder=_SemanticSourceMatchEmbedder())

        self.assertEqual(result["status"], "supported_verbatim_source")
        self.assertEqual(result["relevance"], 0.91)
        self.assertIn("I have a concern about memory recall", result["answer"])

    def test_semantic_recall_candidates_preserve_faiss_rank_and_user_provenance(self):
        query = "From earlier conversations, what concern did I raise about memory recall and my profile?"
        def classify_fixture_sources(texts):
            return [
                {"role": "historical_retrieval_request", "status": "classified"}
                if "From earlier conversations" in text else
                {"role": "user_source_statement", "status": "classified"}
                for text in texts
            ]

        def classify_fixture_intents(texts):
            return [
                {"intent": "history_recall", "status": "history_recall"}
                if "From earlier conversations" in text else
                {"intent": "uncertain", "status": "intent_uncertain"}
                for text in texts
            ]

        candidates = semantic_user_recall_candidates([
            {"id": "assistant", "memory_type": "assistant_message", "relevance": 0.99,
             "text": "An assistant answer about memory."},
            {"id": "prior-recall", "memory_type": "user_message", "relevance": 0.99,
             "text": "User message: From earlier conversations, what concern did I raise about memory recall?"},
            {"id": "source", "memory_type": "user_message", "relevance": 0.91,
             "text": "User message: I worry about whether memory recall works and how my profile learns from exchanges."},
            {"id": "current", "memory_type": "user_message", "relevance": 1.0,
             "text": f"User message: {query}"},
        ], query, source_role_classifier=classify_fixture_sources,
            profile_intent_classifier=classify_fixture_intents)

        self.assertEqual([item["id"] for item in candidates], ["source"])
        answer = explicit_recall_source_result(
            query, candidates, explicit_intent=True,
            embedder=_SemanticSourceMatchEmbedder(),
        )
        self.assertEqual(answer["status"], "supported_verbatim_source")
        self.assertEqual(answer["source_type"], "user_message")
        self.assertIn("I worry about whether memory recall works", answer["answer"])

    def test_semantic_recall_keeps_persisted_user_candidate_when_routers_unavailable(self):
        query = "What exact name did I give the fictional lighthouse project?"
        source = {
            "id": 14521,
            "faiss_id": 14521,
            "memory_type": "user_message",
            "relevance": 0.88,
            "text": (
                "User message: For a synthetic cognitive audit probe only, I am naming "
                "an imaginary lighthouse project Willow-Pier-852. This is a made-up "
                "test fact, not a real project."
            ),
        }

        def unavailable(texts):
            return [{
                "status": "router_unavailable",
                "reason_code": "URLError",
                "role": "uncertain",
                "intent": "uncertain",
            } for _ in texts]

        candidates = semantic_user_recall_candidates(
            [source], query,
            source_role_classifier=unavailable,
            profile_intent_classifier=unavailable,
        )

        self.assertEqual([item["id"] for item in candidates], [14521])
        self.assertEqual(
            candidates[0]["_semantic_recall_admission"]["status"],
            "unverified_router_unavailable",
        )
        context = semantic_user_recall_context(candidates)
        self.assertEqual(len(context), 1)
        self.assertEqual(context[0]["admission_status"], "unverified_router_unavailable")
        self.assertEqual(context[0]["source_type"], "durable_user_memory_candidate")
        self.assertNotIn("answer", context[0])

    def test_semantic_recall_unavailable_router_does_not_override_confident_negative(self):
        query = "What exact name did I give the fictional lighthouse project?"
        prior_request = {
            "id": "prior-request",
            "memory_type": "user_message",
            "relevance": 0.99,
            "text": "User message: What exact name did I give you earlier?",
        }

        candidates = semantic_user_recall_candidates(
            [prior_request], query,
            source_role_classifier=lambda texts: [{
                "status": "router_unavailable",
                "reason_code": "URLError",
                "role": "uncertain",
            } for _ in texts],
            profile_intent_classifier=lambda texts: [{
                "status": "history_recall",
                "intent": "history_recall",
            } for _ in texts],
        )

        self.assertEqual(candidates, [])

    def test_semantic_recall_keeps_source_role_disagreement_as_unverified_candidate(self):
        query = "What exact name did I give the fictional lighthouse project?"
        source = {
            "id": 14521,
            "memory_type": "user_message",
            "relevance": 0.88,
            "text": (
                "User message: For a synthetic cognitive audit probe only, I am naming "
                "an imaginary lighthouse project Willow-Pier-852. This is a made-up "
                "test fact, not a real project."
            ),
        }

        candidates = semantic_user_recall_candidates(
            [source], query,
            source_role_classifier=lambda texts: [{
                "status": "classified",
                "role": "historical_retrieval_request",
                "source_similarity": 0.7006,
                "request_similarity": 0.7171,
                "margin": -0.0165,
            } for _ in texts],
            profile_intent_classifier=lambda texts: [{
                "status": "intent_uncertain",
                "intent": "uncertain",
            } for _ in texts],
        )

        self.assertEqual([item["id"] for item in candidates], [14521])
        self.assertEqual(
            candidates[0]["_semantic_recall_admission"]["status"],
            "unverified_semantic_disagreement",
        )
        context = semantic_user_recall_context(candidates)
        self.assertEqual(context[0]["admission_status"], "unverified_semantic_disagreement")
        self.assertNotIn("answer", context[0])

    def test_conflicting_history_intent_cannot_veto_uncertain_user_source(self):
        query = "What exact name did I give the fictional lighthouse project?"
        source = {
            "id": 14522,
            "memory_type": "user_message",
            "relevance": 0.88,
            "text": (
                "User message: For this synthetic audit, I named the imaginary "
                "lighthouse project Willow-Pier-852."
            ),
        }

        candidates = semantic_user_recall_candidates(
            [source], query,
            source_role_classifier=lambda texts: [{
                "status": "uncertain",
                "role": "uncertain",
                "source_similarity": 0.701,
                "request_similarity": 0.717,
                "margin": -0.016,
            } for _ in texts],
            profile_intent_classifier=lambda texts: [{
                "status": "history_recall",
                "intent": "history_recall",
            } for _ in texts],
        )

        self.assertEqual([item["id"] for item in candidates], [14522])
        self.assertEqual(
            candidates[0]["_semantic_recall_admission"]["status"],
            "unverified_semantic_disagreement",
        )
        result = explicit_recall_source_result(
            query, candidates, explicit_intent=True,
            semantic_recall_target={"status": "classified", "kind": "exact_value"},
            embedder=_SemanticSourceMatchEmbedder(),
        )
        self.assertEqual(result["status"], "supported_exact_value")
        self.assertEqual(result["answer"], "Willow-Pier-852")

    def test_semantic_recall_lane_does_not_apply_lexical_prefilter(self):
        query = (
            "Quelles explications ai-je laissées ouvertes dans mon message utilisateur "
            "où je doutais que le rappel mémoire de la dernière étape ait retrouvé la bonne source ? "
            "Réponds uniquement avec cette source utilisateur, ou indique que tu ne la retrouves pas."
        )
        source = {
            "id": 10096,
            "memory_type": "user_message",
            "relevance": 0.91,
            "text": (
                "User message: Je doute que le rappel mémoire de la dernière étape ait retrouvé "
                "la bonne source. Plusieurs explications restent possibles : l’index peut avoir "
                "renvoyé un souvenir inadéquat, le routage peut avoir sélectionné le mauvais "
                "contexte, ou l’introspection peut avoir mal interprété le souvenir."
            ),
        }

        self.assertEqual(filter_recall_lane_for_route([source], query, semantic_recall=True), [source])
        self.assertEqual(filter_recall_lane_for_route([source], query, semantic_recall=False), [])

        candidates = semantic_user_recall_candidates(
            [source], query,
            source_role_classifier=lambda texts: [{
                "status": "classified",
                "role": "user_source_statement",
            } for _ in texts],
            profile_intent_classifier=lambda texts: [{
                "status": "intent_uncertain",
                "intent": "uncertain",
            } for _ in texts],
        )
        result = explicit_recall_source_result(
            query, candidates, explicit_intent=True,
            embedder=_SemanticSourceMatchEmbedder(),
        )
        self.assertEqual(result["status"], "supported_verbatim_source")
        self.assertIn("Plusieurs explications restent possibles", result["answer"])

    def test_semantic_recall_rejects_high_faiss_rank_without_query_source_match(self):
        query = "Quel était le marqueur synthétique que je viens de te demander de retenir ?"
        unrelated = {
            "id": "unrelated", "memory_type": "user_message", "relevance": 0.99,
            "text": "User message: Merci pour cette synthèse, continuons l’audit.",
        }
        marker = {
            "id": "marker", "memory_type": "user_message", "relevance": 0.75,
            "text": "User message: Pour le test de rappel immédiat, retiens le marqueur synthétique ambre-loutre-47 pour ma prochaine question.",
        }
        scorer = _SemanticSourceMatchEmbedder()
        self.assertIsNone(explicit_recall_source_result(
            query, [unrelated], explicit_intent=True, embedder=scorer,
        ))
        selected = explicit_recall_source_result(
            query, [unrelated, marker], explicit_intent=True, embedder=scorer,
        )
        self.assertIn("ambre-loutre-47", selected["answer"])
        self.assertEqual(selected["selection_method"], "nomic_query_source_similarity")

    def test_exact_value_recall_candidate_keeps_source_without_discourse_qualifier(self):
        query = (
            "What exact marker did I ask you to remember earlier? "
            "Reply with only the marker or say unavailable."
        )
        source = {
            "id": "marker-source",
            "memory_type": "user_message",
            "relevance": 0.535,
            "text": (
                "User message: Please remember this exact marker for our "
                "conversation: EMBER-VALE-5821."
            ),
        }
        unrelated = {
            "id": "marker-neighbor",
            "memory_type": "user_message",
            "relevance": 0.99,
            "text": "User message: A marker can help organize a test conversation.",
        }

        candidates = filter_recall_query_records(
            [unrelated, source], query=query,
        )
        self.assertEqual([item["id"] for item in candidates], ["marker-source"])
        result = explicit_recall_source_result(
            query, candidates, explicit_intent=True,
            embedder=_ExactRecallEmbedder(),
        )
        self.assertEqual(result["status"], "supported_exact_value")
        self.assertEqual(result["answer"], "EMBER-VALE-5821")

    def test_semantic_exact_name_target_rejects_high_similarity_wrong_project(self):
        query = "What exact name did I give the fictional underwater archive station project?"
        semantic_target = {"status": "classified", "kind": "exact_value"}

        class ProjectNameSourceEmbedder:
            embedding_space_id = "test:semantic-project-name:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, texts):
                vectors = [[1.0, 0.0]]
                vectors.extend(
                    [[0.72, 0.694] if "lighthouse" in str(text).casefold()
                     else [0.80, 0.60]
                     for text in texts[1:]]
                )
                return vectors, self.embedding_space_id

        wrong_project = {
            "id": "wrong-project", "memory_type": "user_message", "relevance": 0.99,
            "text": "User message: I named the fictional lighthouse project Willow-Pier-852.",
        }
        matching_project = {
            "id": "matching-project", "memory_type": "user_message", "relevance": 0.71,
            "text": "User message: I named the fictional underwater archive station project TIDAL-ARCHIVE-47.",
        }
        self.assertIsNone(explicit_recall_source_result(
            query, [wrong_project], explicit_intent=True,
            embedder=ProjectNameSourceEmbedder(),
            semantic_recall_target=semantic_target,
        ))
        selected = explicit_recall_source_result(
            query, [wrong_project, matching_project], explicit_intent=True,
            embedder=ProjectNameSourceEmbedder(),
            semantic_recall_target=semantic_target,
        )
        self.assertIsNotNone(selected)
        self.assertEqual(selected["status"], "supported_exact_value")
        self.assertEqual(selected["answer"], "TIDAL-ARCHIVE-47")

    def test_exact_value_prefilter_then_semantic_rank_rejects_nearby_wrong_value(self):
        query = "What exact marker did I ask you to remember earlier?"
        expected = {
            "id": "expected-source",
            "memory_type": "user_message",
            "relevance": 0.58,
            "text": "User message: Please remember the exact marker for this audit: QZ-7P-amber-larch.",
        }
        nearby_wrong_value = {
            "id": "nearby-source",
            "memory_type": "user_message",
            "relevance": 0.99,
            "text": "User message: Please remember the exact marker for the workshop: LM-4R-copper-birch.",
        }

        class RankedSourceEmbedder:
            embedding_space_id = "test:exact-recall-nearby-source:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, texts):
                vectors = [[1.0, 0.0]]
                vectors.extend(
                    [[1.0, 0.0] if "QZ-7P-amber-larch" in str(text) else [0.8, 0.6]
                     for text in texts[1:]]
                )
                return vectors, self.embedding_space_id

        candidates = filter_recall_query_records(
            [nearby_wrong_value, expected], query=query,
        )
        self.assertEqual(
            {item["id"] for item in candidates},
            {"nearby-source", "expected-source"},
        )
        result = explicit_recall_source_result(
            query, candidates, explicit_intent=True,
            embedder=RankedSourceEmbedder(),
        )
        self.assertEqual(result["status"], "supported_exact_value")
        self.assertEqual(result["answer"], "QZ-7P-amber-larch")

    def test_recent_semantic_recall_selects_relevant_user_turn_and_abstains_without_match(self):
        history = [
            {"role": "user", "content": "Pour le test de rappel immédiat, retiens le marqueur synthétique ambre-loutre-47 pour ma prochaine question."},
            {"role": "assistant", "content": "Je l’ai retenu."},
            {"role": "user", "content": "Quel était le marqueur synthétique que je viens de te demander de retenir ?"},
        ]
        selected = recent_dialogue_semantic_recall_source_result(
            history[-1]["content"], history, embedder=_SemanticSourceMatchEmbedder(),
            profile_intent_classifier=lambda texts: [
                {"status": "intent_uncertain", "intent": "uncertain"}
                for _ in texts
            ],
            exact_value_recall=True,
        )
        self.assertIsNotNone(selected)
        self.assertEqual(selected["status"], "supported_exact_value")
        self.assertEqual(selected["answer"], "ambre-loutre-47")
        self.assertEqual(selected["target_shape"], "exact_value")
        absent = recent_dialogue_semantic_recall_source_result(
            "Quel est le numéro de série exact de la théière imaginaire que j'aurais mentionnée ?",
            history,
            embedder=_SemanticSourceMatchEmbedder(),
            profile_intent_classifier=lambda texts: [
                {"status": "intent_uncertain", "intent": "uncertain"}
                for _ in texts
            ],
            exact_value_recall=True,
        )
        self.assertIsNone(absent)

    def test_recent_semantic_recall_excludes_uncertain_but_semantically_retrieval_sources(self):
        query = "In an earlier audit conversation, what kind of filter did I tell you not to use?"
        history = [
            {"role": "user", "content": "In an earlier audit conversation, what kind of filter did I tell you not to use?"},
            {"role": "assistant", "content": "The answer is unknown."},
            {"role": "user", "content": "I told you not to use a dictionary filter for semantic routing."},
        ]

        class FilterSourceEmbedder:
            embedding_space_id = "test-filter-source:text-embedding-nomic-embed-text-v1.5"

            def encode_interactive_with_metadata(self, texts):
                return [[1.0, 0.0] for _ in texts], self.embedding_space_id

        def classify_sources(texts):
            return [
                {
                    "status": "intent_uncertain",
                    "intent": "uncertain",
                    "semantic_turn_kind": {
                        "status": "classified", "kind": "retrieval",
                    },
                }
                if "what kind of filter" in text.casefold() else
                {
                    "status": "intent_uncertain",
                    "intent": "uncertain",
                    "semantic_turn_kind": {
                        "status": "classified", "kind": "instruction",
                    },
                }
                for text in texts
            ]

        selected = recent_dialogue_semantic_recall_source_result(
            query, history, max_messages=48, embedder=FilterSourceEmbedder(),
            profile_intent_classifier=classify_sources,
        )
        self.assertIsNotNone(selected)
        self.assertIn("dictionary filter", selected["answer"])

    def test_recent_semantic_exact_value_recall_does_not_return_ambiguous_source_verbatim(self):
        query = "What exact marker did I ask you to remember?"
        history = [{
            "role": "user",
            "content": "For the test, remember marker amber-kite-842 and backup code cobalt-19.",
        }]

        selected = recent_dialogue_semantic_recall_source_result(
            query,
            history,
            embedder=_SemanticSourceMatchEmbedder(),
            profile_intent_classifier=lambda texts: [
                {"status": "intent_uncertain", "intent": "uncertain"}
                for _ in texts
            ],
            exact_value_recall=True,
        )

        # A broad whole-message answer would conceal that the requested
        # value could not be uniquely projected from this otherwise relevant
        # user-authored source.
        self.assertIsNone(selected)

    def test_recent_semantic_recall_keeps_source_after_multiple_follow_up_turns(self):
        source = (
            "For this memory continuity test, I left the blue notebook beside the door. "
            "Treat that only as something I said here, not as a verified fact about the world."
        )
        query = "What did I say about the blue notebook, and what qualification did I attach?"
        history = [{"role": "user", "content": source}]
        for index in range(6):
            history.extend([
                {"role": "assistant", "content": f"Follow-up reply {index} about the test."},
                {"role": "user", "content": f"Follow-up question {index} about conversation continuity."},
            ])
        history.append({"role": "user", "content": query})

        selected = recent_dialogue_semantic_recall_source_result(
            query,
            history,
            max_messages=48,
            embedder=_SemanticSourceMatchEmbedder(),
            profile_intent_classifier=lambda texts: [
                {"status": "intent_uncertain", "intent": "uncertain"}
                for _ in texts
            ],
        )

        self.assertIsNotNone(selected)
        self.assertIn("blue notebook beside the door", selected["answer"])
        self.assertIn("not as a verified fact", selected["answer"])

    def test_ambiguous_recall_candidates_keep_older_user_source_and_exclude_assistant(self):
        source = (
            "For this memory continuity test, I left the blue notebook beside the door. "
            "Treat that only as something I said here, not as a verified fact about the world."
        )
        query = "What was the example detail I gave earlier, and what qualification did I attach?"
        history = [{"role": "user", "content": source}]
        for index in range(6):
            history.extend([
                {"role": "assistant", "content": f"Assistant invented detail {index}."},
                {"role": "user", "content": f"Follow-up question {index} about conversation continuity."},
            ])
        history.append({"role": "user", "content": query})

        candidates = recent_dialogue_semantic_recall_candidates(
            query, history, max_messages=48, max_candidates=8,
            embedder=_SemanticSourceMatchEmbedder(),
        )

        self.assertTrue(candidates)
        self.assertEqual(len(candidates), 7)
        self.assertIn(source, [item["content"] for item in candidates])
        self.assertEqual(
            [item["conversation_order"] for item in candidates],
            sorted(item["conversation_order"] for item in candidates),
        )
        self.assertTrue(all("Assistant invented detail" not in item["content"] for item in candidates))
        self.assertEqual(candidates[0]["score_semantics"],
                         "uncalibrated Nomic cosine similarity; not a probability")

    def test_recent_exact_value_recall_ignores_retrieval_questions_and_non_value_neighbors(self):
        query = "Quel était le marqueur synthétique de ce test ?"
        history = [
            {"role": "user", "content": "Pour le test, retiens le marqueur synthétique cobalt-otter-81."},
            {"role": "assistant", "content": "Je le retiens."},
            {"role": "user", "content": "Merci pour cette synthèse, continuons l’audit."},
            {"role": "assistant", "content": "D’accord."},
            {"role": "user", "content": "Quel était le numéro de série de la théière imaginaire ?"},
        ]

        def classify(texts):
            return [
                {"status": "history_recall", "intent": "history_recall"}
                if "numéro de série" in text else
                {"status": "intent_uncertain", "intent": "uncertain"}
                for text in texts
            ]

        selected = recent_dialogue_semantic_recall_source_result(
            query, history, embedder=_SemanticSourceMatchEmbedder(),
            profile_intent_classifier=classify,
            exact_value_recall=True,
        )
        self.assertIsNotNone(selected)
        self.assertIn("cobalt-otter-81", selected["answer"])

        absent = recent_dialogue_semantic_recall_source_result(
            "Quel est le numéro de série exact d’un moulin à vent imaginaire ?",
            history, embedder=_SemanticSourceMatchEmbedder(),
            profile_intent_classifier=classify,
            exact_value_recall=True,
        )
        self.assertIsNone(absent)

    def test_recall_target_shape_uses_cached_cross_lingual_semantic_centroids(self):
        embedder = _RecallTargetIntentEmbedder()
        values = classify_exact_value_recall_targets([
            "Quel marqueur exact t’ai-je demandé de retenir ?",
            "What concern did I raise about memory recall?",
            "fictional-named-value-recall-control",
            "Explain this topic.",
        ], embedder=embedder)
        self.assertEqual([item["kind"] for item in values], [
            "exact_value", "general_history", "exact_value", "uncertain",
        ])
        self.assertEqual(values[0]["status"], "classified")
        self.assertIn("uncalibrated Nomic", values[0]["score_semantics"])

    def test_uncertain_recall_target_does_not_authorize_extractive_message_answer(self):
        self.assertTrue(recall_target_supports_extractive_source({
            "status": "classified", "kind": "exact_value",
        }))
        self.assertFalse(recall_target_supports_extractive_source({
            "status": "classified", "kind": "general_history",
        }))
        self.assertFalse(recall_target_allows_verbatim_message_fallback({
            "status": "classified", "kind": "exact_value",
        }))
        self.assertFalse(recall_target_allows_verbatim_message_fallback({
            "status": "classified", "kind": "general_history",
        }))
        self.assertFalse(recall_target_allows_verbatim_message_fallback({
            "status": "classified", "kind": "exact_value",
        }))
        self.assertFalse(recall_target_supports_extractive_source({
            "status": "uncertain", "kind": "uncertain",
        }))
        self.assertFalse(recall_target_supports_extractive_source({
            "status": "router_unavailable", "kind": "uncertain",
        }))
        self.assertFalse(recall_target_supports_extractive_source(None))

    def test_general_historical_recall_context_is_evidence_not_a_selected_answer(self):
        sources = [
            {
                "id": "nearby-prohibition", "memory_type": "user_message",
                "relevance": 0.81,
                "text": "User message: Remember COGNITIVE-QUEUE-ORCHID-731; do not add it to my profile.",
            },
            {
                "id": "actual-instruction", "memory_type": "episodic",
                "relevance": 0.72,
                "text": "User message: You must not use a dictionary filter, I repeat.",
            },
        ]

        context = semantic_user_recall_context(sources)

        self.assertEqual(len(context), 2)
        self.assertEqual(context[0]["source_type"], "durable_user_memory_candidate")
        self.assertEqual(context[0]["content"], sources[0]["text"].removeprefix("User message: "))
        self.assertIn("retrieval relevance", context[0]["score_semantics"])
        self.assertNotIn("answer", context[0])
        self.assertNotIn("status", context[0])
        self.assertEqual(len({item["source_ref"] for item in context}), 2)

    def test_history_route_requires_converging_retrieval_and_history_evidence(self):
        candidate = {
            "status": "uncertain", "top_kind": "retrieval",
            "top_similarity": 0.614, "margin": 0.026,
        }
        self.assertTrue(_semantic_retrieval_supports_history_route(
            "uncertain", candidate, 0.605, 0.492, 0.536,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", {**candidate, "top_similarity": 0.59}, 0.605, 0.492, 0.536,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", {**candidate, "margin": 0.0099}, 0.605, 0.492, 0.536,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", {**candidate, "top_kind": "instruction"}, 0.605, 0.492, 0.536,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", candidate, 0.59, 0.492, 0.536,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", candidate, 0.605, 0.592, 0.536,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "classified", candidate, 0.605, 0.492, 0.536,
        ))

    def test_near_tied_location_retrieval_needs_independent_history_lead(self):
        # Live Nomic scores for "Où ai-je posé mon mug bleu ?" had a retrieval
        # act margin of 0.0155. The history, general, profile and current-
        # observation centroids independently corroborated historical recall.
        candidate = {
            "status": "uncertain", "top_kind": "retrieval",
            "top_similarity": 0.6938, "margin": 0.0155,
        }
        self.assertTrue(_semantic_retrieval_supports_history_route(
            "uncertain", candidate,
            history_score=0.6852,
            general_score=0.6166,
            current_observation_score=0.6441,
            profile_score=0.6178,
        ))
        # The speech-act candidate alone is insufficient if any independent
        # semantic interpretation has a competing lead.
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", candidate,
            history_score=0.6852,
            general_score=0.6166,
            current_observation_score=0.68,
            profile_score=0.6178,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", candidate,
            history_score=0.6852,
            general_score=0.6166,
            current_observation_score=0.6441,
            profile_score=0.65,
        ))

    def test_user_fact_statement_does_not_enter_history_recall_route(self):
        candidate = {
            "status": "uncertain", "top_kind": "retrieval",
            "top_similarity": 0.6974, "margin": 0.0109,
        }
        common = dict(
            history_score=0.6974,
            general_score=0.55,
            current_observation_score=0.52,
            profile_score=0.54,
        )
        # Live Nomic v1.5 scored the declarative source sentence at 0.7495
        # against user-statement evidence, versus 0.6974 for retrieval.
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", candidate,
            user_statement_score=0.7495,
            **common,
        ))
        # A question asking where the item was placed remains recall-eligible
        # when retrieval evidence leads the user-statement centroid.
        self.assertTrue(_semantic_retrieval_supports_history_route(
            "uncertain", candidate,
            user_statement_score=0.6824,
            **common,
        ))
        # A weak statement resemblance cannot veto an independently supported
        # recall candidate.
        self.assertTrue(_semantic_retrieval_supports_history_route(
            "uncertain", candidate,
            user_statement_score=0.69,
            **common,
        ))

    def test_history_route_does_not_override_a_competing_profile_meaning(self):
        retrieval = {"status": "classified", "kind": "retrieval"}
        # Live scores for "Why did you choose that topic?" showed history and
        # profile centroids tied within 0.001. Retrieval alone must not turn
        # that assistant-directed follow-up into deterministic memory recall.
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", retrieval,
            history_score=0.7092,
            general_score=0.6238,
            current_observation_score=0.5703,
            profile_score=0.7084,
        ))
        # A clearly leading history centroid retains the normal memory route.
        self.assertTrue(_semantic_retrieval_supports_history_route(
            "uncertain", retrieval,
            history_score=0.71,
            general_score=0.60,
            current_observation_score=0.58,
            profile_score=0.62,
        ))

    def test_autobiographical_event_retrieval_is_a_semantic_history_act(self):
        assert _semantic_retrieval_supports_history_route(
            "uncertain",
            {
                "status": "classified",
                "kind": "autobiographical_retrieval",
                "top_similarity": 0.71,
                "margin": 0.04,
            },
            history_score=0.68,
            general_score=0.52,
            current_observation_score=0.55,
        )

        assert not _semantic_retrieval_supports_history_route(
            "uncertain",
            {"status": "classified", "kind": "self_report"},
            history_score=0.68,
            general_score=0.52,
            current_observation_score=0.55,
        )

    def test_semantic_recall_retains_conflict_for_strict_source_adjudication(self):
        query = "What exact audit token did I give you for the short-term recall test?"
        source = {
            "id": "source-fact",
            "memory_type": "user_message",
            "relevance": 0.93,
            "text": (
                "User message: For this short-term recall test only, "
                "the exact audit token is QZ-7P-amber-larch."
            ),
        }
        prior_request = {
            "id": "prior-request",
            "memory_type": "user_message",
            "relevance": 0.99,
            "text": (
                "User message: Which exact audit token did I give you for "
                "the short-term recall test?"
            ),
        }

        def classify_roles(texts):
            return [{"role": "uncertain", "status": "uncertain"} for _ in texts]

        def classify_intents(texts):
            return [
                {"intent": "history_recall", "status": "history_recall"}
                if "Which exact audit token" in text else
                {"intent": "uncertain", "status": "intent_uncertain"}
                for text in texts
            ]

        candidates = semantic_user_recall_candidates(
            [prior_request, source], query,
            source_role_classifier=classify_roles,
            profile_intent_classifier=classify_intents,
        )
        self.assertEqual(
            [item["id"] for item in candidates],
            ["prior-request", "source-fact"],
        )
        self.assertEqual(
            candidates[0]["_semantic_recall_admission"]["status"],
            "unverified_semantic_disagreement",
        )
        result = explicit_recall_source_result(
            query, candidates, explicit_intent=True,
            embedder=_ExactRecallEmbedder(),
        )
        self.assertEqual(result["status"], "supported_exact_value")
        self.assertEqual(result["answer"], "QZ-7P-amber-larch")

        low_rank_but_semantically_supported = dict(source, relevance=0.45)
        low_rank_result = explicit_recall_source_result(
            query, [low_rank_but_semantically_supported], explicit_intent=True,
            embedder=_ExactRecallEmbedder(),
        )
        self.assertEqual(low_rank_result["status"], "supported_exact_value")

        semantically_close_competitor = {
            "id": "nearby-fact",
            "memory_type": "user_message",
            "relevance": 0.94,
            "text": (
                "User message: For this short-term dialogue recall test only, "
                "the exact audit token is LM-4R-copper-birch."
            ),
        }
        repeated_phrase_result = explicit_recall_source_result(
            query, [semantically_close_competitor, source], explicit_intent=True,
            embedder=_ExactRecallEmbedder(),
        )
        self.assertEqual(repeated_phrase_result["status"], "supported_exact_value")
        self.assertEqual(repeated_phrase_result["answer"], "QZ-7P-amber-larch")
        self.assertIn("QZ-7P-amber-larch", repeated_phrase_result["answer"])

        equally_focused_competitor = dict(
            semantically_close_competitor,
            text=(
                "User message: For this short-term recall test only, "
                "the exact audit token is LM-4R-copper-birch."
            ),
        )
        self.assertIsNone(explicit_recall_source_result(
            query, [equally_focused_competitor, source], explicit_intent=True,
            embedder=_ExactRecallEmbedder(),
        ))

        wrong_context_query = (
            "What exact audit token did I give you for the unplugged projector test?"
        )
        self.assertIsNone(explicit_recall_source_result(
            wrong_context_query, [source], explicit_intent=True,
            embedder=_ExactRecallEmbedder(),
        ))

    def test_source_role_router_distinguishes_statement_request_and_uncertainty(self):
        embedder = _MemorySourceRoleEmbedder()
        embedder.embedding_space_id = (
            "test-memory-source-role:isolated:text-embedding-nomic-embed-text-v1.5"
        )
        results = classify_memory_source_roles([
            "source statement: I doubt the previous memory result found the right source.",
            "historical request: What concern did I raise in the earlier conversation?",
            "uncertain role between a statement and a retrieval request",
            "borderline source with a small positive semantic margin",
            "borderline uncertain with a margin below the decision boundary",
        ], embedder=embedder)

        self.assertEqual(
            [result["role"] for result in results],
            [
                "user_source_statement", "historical_retrieval_request", "uncertain",
                "user_source_statement", "uncertain",
            ],
        )
        self.assertEqual(results[0]["score_semantics"],
                         "uncalibrated Nomic v1.5 cosine similarity; not a probability")

    def test_source_role_router_accepts_neutral_recall_exercise_fact_but_not_question(self):
        embedder = _MemorySourceRoleEmbedder()
        embedder.embedding_space_id = (
            "test-memory-source-role:neutral-fact:text-embedding-nomic-embed-text-v1.5"
        )
        statement, recall_question = classify_memory_source_roles([
            "For this recall test, my made-up audit token is a synthetic value.",
            "What exact synthetic audit marker did I give you earlier in this conversation?",
        ], embedder=embedder)

        self.assertEqual(statement["role"], "user_source_statement")
        self.assertEqual(recall_question["role"], "historical_retrieval_request")

    def test_semantic_memory_profile_router_batches_source_questions(self):
        results = classify_memory_profile_intents([
            "From our previous conversations, what concern did I raise about your memory recall and how my user profile is built? Answer only from accessible conversation or memory evidence; if no supporting history is available, say so.",
            "I have a concern about whether memory recall works and how my user profile is built from exchanges.",
            "What facts are explicitly stored in my profile?",
        ], embedder=_MemoryProfileRouterEmbedder())

        self.assertEqual(len(results), 3)
        self.assertEqual(results[0]["intent"], "history_recall")
        self.assertEqual(results[1]["intent"], "uncertain")
        self.assertEqual(results[2]["intent"], "profile_lookup")

    def test_semantic_history_target_distinguishes_last_question_from_last_message(self):
        embedder = _MemoryProfileRouterEmbedder()
        embedder.embedding_space_id = (
            "test-memory-profile-router:semantic-history-targets:"
            "text-embedding-nomic-embed-text-v1.5"
        )
        results = classify_memory_profile_intents([
            "What was my last question?",
            "From previous conversations, what concern did I raise about memory recall?",
            "now a more profound question, do you believe in god",
        ], embedder=embedder)

        self.assertEqual(results[0]["intent"], "history_recall")
        self.assertTrue(results[0]["last_user_question_recall"])
        self.assertEqual(results[1]["intent"], "history_recall")
        self.assertFalse(results[1]["last_user_question_recall"])
        self.assertEqual(results[2]["communicative_posture"]["stance"], "seeking_answer")

    def test_semantic_target_distinguishes_prior_instruction_from_last_question(self):
        embedder = _MemoryProfileRouterEmbedder()
        embedder.embedding_space_id = (
            "test-memory-profile-router:prior-instruction-v-last-question:"
            "text-embedding-nomic-embed-text-v1.5"
        )
        results = classify_memory_profile_intents([
            "What did I ask you to avoid assuming?",
            "What was the last question I asked you?",
            "What instruction did I give you about assumptions to avoid?",
        ], embedder=embedder)

        self.assertTrue(all(result["intent"] == "history_recall" for result in results))
        self.assertFalse(results[0]["last_user_question_recall"])
        self.assertTrue(results[1]["last_user_question_recall"])
        self.assertFalse(results[2]["last_user_question_recall"])

    def test_long_transcript_routes_unpunctuated_question_to_exact_last_question_source(self):
        history = [
            {"role": "user", "content": "How are you doing today Lumina?"},
            {"role": "assistant", "content": "I’m doing well, thanks."},
            {"role": "user", "content": "what's on your mind ?"},
            {"role": "assistant", "content": "A network of considerations."},
            {"role": "user", "content": "any of your internal landscape"},
            {"role": "assistant", "content": "A blend of resolution and anticipation."},
            {"role": "user", "content": "tell me more about your emotions"},
            {"role": "assistant", "content": "I feel balanced and curious."},
            {"role": "user", "content": "now a more profound question, do you believe in god"},
            {"role": "assistant", "content": "I believe in God as an organizing principle."},
            {"role": "user", "content": "in a short answer"},
            {"role": "assistant", "content": "Just tell me what you need and I'll keep it brief."},
        ]
        user_messages = [item["content"] for item in history if item["role"] == "user"]
        routed = classify_memory_profile_intents(
            ["what was my last question", *user_messages],
            embedder=_MemoryProfileRouterEmbedder(),
        )
        candidates = {
            text for text, intent in zip(user_messages, routed[1:])
            if (intent.get("communicative_posture") or {}).get("status") == "classified"
            and (intent.get("communicative_posture") or {}).get("stance") == "seeking_answer"
        }
        self.assertIn("now a more profound question, do you believe in god", candidates)
        self.assertNotIn("in a short answer", candidates)

        result = recent_dialogue_last_question_source_result(
            history,
            "what was my last question",
            semantically_question_candidates=candidates,
        )

        self.assertEqual(result["answer"], "“now a more profound question, do you believe in god”")
        self.assertEqual(result["source_type"], "recent_user_question")

    def test_last_question_recall_excludes_current_turn_before_trailing_assistant_slot(self):
        history = [
            {"role": "user", "content": "Which topic are we auditing today?"},
            {"role": "assistant", "content": "We are auditing conversational continuity."},
            {"role": "user", "content": "What was my last question?"},
            {"role": "assistant", "content": ""},
        ]

        result = recent_dialogue_last_question_source_result(
            history,
            "What was my last question?",
            semantically_question_candidates={
                "Which topic are we auditing today?",
                "What was my last question?",
            },
        )

        self.assertEqual(
            result["answer"], "“Which topic are we auditing today?”",
        )
        self.assertEqual(result["source_type"], "recent_user_question")

    def test_unpunctuated_current_data_question_can_be_latest_history_source(self):
        for text in (
            "peux tu me donner les données actuelles du Body",
            "tell me the current sensor readings",
            "Je voudrais connaître les dernières mesures des capteurs",
        ):
            with self.subTest(text=text):
                routed = classify_memory_profile_intents(
                    [text], embedder=_MemoryProfileRouterEmbedder(),
                )
                posture = routed[0]["communicative_posture"]
                self.assertEqual(posture["status"], "classified")
                self.assertEqual(posture["stance"], "seeking_answer")
                candidates = {
                    source_text for source_text, result in zip([text], routed)
                    if result.get("communicative_posture", {}).get("status") == "classified"
                    and result["communicative_posture"].get("stance") == "seeking_answer"
                }

                history = [
                    {"role": "user", "content": "How are you doing today, Lumina?"},
                    {"role": "assistant", "content": "I’m doing well."},
                    {"role": "user", "content": text},
                    {"role": "assistant", "content": "I can report the current measurements."},
                ]
                result = recent_dialogue_last_question_source_result(
                    history,
                    "what was my last question",
                    semantically_question_candidates=candidates,
                )

                self.assertEqual(result["answer"], f'“{text}”')
                self.assertEqual(result["source_type"], "recent_user_question")

    def test_specific_last_question_semantic_target_can_route_when_broad_history_is_uncertain(self):
        result = classify_memory_profile_intents(
            ["subtype-only-last-question"], embedder=_MemoryProfileRouterEmbedder(),
        )[0]

        self.assertLess(result["history_similarity"], 0.63)
        self.assertTrue(result["last_user_question_recall"])
        self.assertEqual(result["intent"], "history_recall")
        self.assertEqual(result["reason_code"], "semantic_last_user_question_target")

    def test_response_revision_route_distinguishes_rewrite_acknowledgment_and_future_style(self):
        revision, acknowledgment, future_style = classify_memory_profile_intents([
            "response-format-revision-query",
            "response-acknowledgment-query",
            "future-response-style-query",
        ], embedder=_MemoryProfileRouterEmbedder())

        self.assertTrue(revision["response_format_revision"])
        self.assertEqual(
            revision["response_format_revision_reason"],
            "semantic_previous_answer_revision",
        )
        self.assertGreaterEqual(revision["response_format_revision_margin"], 0.04)
        self.assertFalse(acknowledgment["response_format_revision"])
        self.assertFalse(future_style["response_format_revision"])

    def test_history_router_abstains_when_general_intent_is_nearly_tied(self):
        embedder = _MemoryProfileRouterEmbedder()
        embedder.embedding_space_id = (
            "test-memory-profile-router:near-margin:text-embedding-nomic-embed-text-v1.5"
        )
        history, general = classify_memory_profile_intents([
            "near-history-centroid",
            "near-general-centroid",
        ], embedder=embedder)

        self.assertEqual(history["intent"], "uncertain")
        self.assertGreaterEqual(
            history["history_similarity"] - history["general_similarity"], 0.005,
        )
        self.assertLess(
            history["history_similarity"] - history["general_similarity"], 0.05,
        )
        self.assertEqual(general["intent"], "uncertain")

    def test_semantic_uncertainty_router_is_independent_of_memory_recall_route(self):
        results = classify_memory_profile_intents([
            "Je ne sais pas encore laquelle de ces sources est correcte, les éléments ne permettent pas de trancher.",
            "Quels éléments ai-je mentionnés dans notre conversation précédente ?",
        ], embedder=_MemoryProfileRouterEmbedder())

        self.assertTrue(results[0]["uncertainty_signal_candidate"])
        self.assertFalse(results[1]["uncertainty_signal_candidate"])
        self.assertEqual(results[1]["intent"], "history_recall")

    def test_continuing_commitment_router_distinguishes_commitment_from_question(self):
        results = classify_memory_profile_intents([
            "I am committed to continuing this project across future conversations; keep this as an ongoing objective.",
            "What uncertainties are you tracking in the Global Workspace?",
            "Je m'engage à continuer ce travail et à revenir sur cet objectif dans nos prochaines conversations.",
        ], embedder=_MemoryProfileRouterEmbedder())

        self.assertTrue(results[0]["continuing_commitment_candidate"])
        self.assertFalse(results[1]["continuing_commitment_candidate"])
        self.assertTrue(results[2]["continuing_commitment_candidate"])
        self.assertEqual(
            results[1]["commitment_router_reason"],
            "below_commitment_signal_threshold",
        )

    def test_communicative_posture_is_semantic_and_scores_are_uncalibrated(self):
        results = classify_memory_profile_intents(
            ["stance:challenging", "near-general-centroid"],
            embedder=_MemoryProfileRouterEmbedder(),
        )
        result = results[0]["communicative_posture"]

        self.assertEqual(result["status"], "classified")
        self.assertEqual(result["stance"], "challenging")
        self.assertEqual(result["source"], "cross_lingual_semantic_centroid")
        self.assertIn("not a probability", result["score_semantics"])
        self.assertEqual(results[1]["communicative_posture"]["status"], "uncertain")

    def test_semantic_turn_kind_requires_cross_lingual_centroid_confidence_and_margin(self):
        topic = _semantic_turn_kind_route(
            {"topic": 0.79, "instruction": 0.61},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        ambiguous = _semantic_turn_kind_route(
            {"topic": 0.64, "instruction": 0.6201},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        topic_near_boundary = _semantic_turn_kind_route(
            {"topic": 0.6261, "follow_up": 0.6025, "social": 0.55},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        retrieval_near_boundary = _semantic_turn_kind_route(
            {"retrieval": 0.7187, "topic": 0.6913, "instruction": 0.60},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        retrieval_too_close = _semantic_turn_kind_route(
        {"retrieval": 0.7187, "topic": 0.6990, "instruction": 0.60},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        follow_up = _semantic_turn_kind_route(
            {"follow_up": 0.78, "topic": 0.67, "social": 0.55},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        selection = _semantic_turn_kind_route(
            {"selection": 0.78, "topic": 0.67, "social": 0.55},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        selection_near_boundary = _semantic_turn_kind_route(
            {"selection": 0.7072, "retrieval": 0.6822, "topic": 0.60},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        independent_topic = _semantic_turn_kind_route(
            {"independent_topic": 0.78, "topic": 0.67, "follow_up": 0.55},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        delegated_choice = _semantic_turn_kind_route(
            {"delegated_choice": 0.78, "self_report": 0.67, "topic": 0.55},
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )
        prior_answer_recall = _semantic_turn_kind_route(
            {
                "prior_answer_content_recall": 0.72,
                "follow_up": 0.69,
                "topic": 0.58,
            },
            embedding_space="api:text-embedding-nomic-embed-text-v1.5",
        )

        self.assertEqual(topic["status"], "classified")
        self.assertEqual(topic["kind"], "topic")
        self.assertEqual(topic["minimum_margin"], 0.02)
        self.assertEqual(topic_near_boundary["status"], "classified")
        self.assertEqual(topic_near_boundary["kind"], "topic")
        self.assertEqual(topic_near_boundary["margin"], 0.0236)
        self.assertIn("not a probability", topic["score_semantics"])
        self.assertEqual(ambiguous["status"], "uncertain")
        self.assertEqual(ambiguous["kind"], "uncertain")
        self.assertEqual(retrieval_near_boundary["status"], "classified")
        self.assertEqual(retrieval_near_boundary["kind"], "retrieval")
        self.assertEqual(retrieval_near_boundary["minimum_margin"], 0.02)
        self.assertEqual(retrieval_too_close["status"], "uncertain")
        self.assertEqual(follow_up["status"], "classified")
        self.assertEqual(follow_up["kind"], "follow_up")
        self.assertEqual(selection["status"], "classified")
        self.assertEqual(selection["kind"], "selection")
        self.assertEqual(selection_near_boundary["status"], "classified")
        self.assertEqual(selection_near_boundary["kind"], "selection")
        self.assertEqual(selection_near_boundary["minimum_margin"], 0.02)
        self.assertEqual(independent_topic["status"], "classified")
        self.assertEqual(independent_topic["kind"], "independent_topic")
        self.assertEqual(delegated_choice["status"], "classified")
        self.assertEqual(delegated_choice["kind"], "delegated_choice")
        self.assertEqual(delegated_choice["minimum_margin"], 0.02)
        self.assertEqual(prior_answer_recall["status"], "classified")
        self.assertEqual(prior_answer_recall["kind"], "prior_answer_content_recall")
        self.assertEqual(prior_answer_recall["minimum_margin"], 0.02)

    def test_last_question_target_needs_retrieval_as_the_leading_semantic_act(self):
        self.assertTrue(_last_question_recall_act_agrees(
            True,
            {"status": "classified", "kind": "retrieval", "top_kind": "retrieval"},
        ))
        self.assertFalse(_last_question_recall_act_agrees(
            True,
            {"status": "uncertain", "kind": "uncertain", "top_kind": "retrieval"},
        ))
        self.assertFalse(_last_question_recall_act_agrees(
            True,
            {"status": "uncertain", "kind": "uncertain", "top_kind": "instruction"},
        ))
        self.assertFalse(_last_question_recall_act_agrees(
            False,
            {"status": "classified", "kind": "retrieval", "top_kind": "retrieval"},
        ))

    def test_last_question_candidate_accepts_retrieval_supported_near_boundary_margin(self):
        self.assertTrue(_is_last_user_question_recall_candidate(0.765, 0.0189))
        self.assertFalse(_is_last_user_question_recall_candidate(0.765, 0.0149))
        self.assertFalse(_is_last_user_question_recall_candidate(0.699, 0.03))
        self.assertFalse(_is_last_user_question_recall_candidate(float("nan"), 0.03))

    def test_semantic_turn_kind_is_computed_in_the_existing_nomic_batch(self):
        topic, instruction, delegated_choice = classify_memory_profile_intents([
            "semantic-topic-control",
            "semantic-instruction-control",
            "semantic-delegated-choice-control",
        ], embedder=_MemoryProfileRouterEmbedder())

        self.assertEqual(topic["semantic_turn_kind"]["kind"], "topic")
        self.assertEqual(topic["semantic_turn_kind"]["status"], "classified")
        self.assertEqual(instruction["semantic_turn_kind"]["kind"], "instruction")
        self.assertEqual(instruction["semantic_turn_kind"]["status"], "classified")
        self.assertEqual(
            delegated_choice["semantic_turn_kind"]["kind"], "delegated_choice"
        )
        self.assertEqual(delegated_choice["semantic_turn_kind"]["status"], "classified")

    def test_memory_route_yields_to_conflicting_classified_social_turn_kind(self):
        embedder = _MemoryProfileRouterEmbedder()
        embedder.embedding_space_id = (
            "test-memory-profile-router:social-history-conflict:"
            "text-embedding-nomic-embed-text-v1.5"
        )
        result = classify_memory_profile_intents(
            ["social-history-conflict"], embedder=embedder,
        )[0]

        self.assertEqual(result["intent_candidate"], "history_recall")
        self.assertEqual(result["semantic_turn_kind"]["kind"], "social")
        self.assertEqual(result["semantic_turn_kind"]["status"], "classified")
        self.assertEqual(result["intent"], "uncertain")
        self.assertEqual(result["status"], "intent_uncertain")
        self.assertEqual(
            result["intent_resolution_reason"],
            "rejected_conflicting_semantic_turn_kind",
        )
        self.assertFalse(result["last_user_question_recall"])

    def test_history_centroid_alone_cannot_authorize_verbatim_recall(self):
        result = classify_memory_profile_intents(
            ["unverified-history-act"], embedder=_MemoryProfileRouterEmbedder(),
        )[0]

        self.assertEqual(result["intent_candidate"], "history_recall")
        self.assertEqual(result["semantic_turn_kind"]["status"], "uncertain")
        self.assertEqual(result["intent"], "uncertain")
        self.assertEqual(result["status"], "intent_uncertain")
        self.assertEqual(
            result["intent_resolution_reason"],
            "history_recall_requires_classified_retrieval_act",
        )

    def test_near_tied_semantic_retrieval_does_not_override_current_request(self):
        turn_kind = _semantic_turn_kind_route({
            "independent_topic": 0.631,
            "retrieval": 0.6232,
            "follow_up": 0.601,
        })

        self.assertEqual(turn_kind["status"], "uncertain")
        self.assertEqual(turn_kind["top_kind"], "independent_topic")
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.6458,
            general_score=0.5708,
            current_observation_score=0.50,
            profile_score=0.5749,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "history_recall", turn_kind,
            history_score=0.6458,
            general_score=0.5708,
            current_observation_score=0.50,
            profile_score=0.5749,
        ))

    def test_near_tied_retrieval_at_lower_similarity_still_needs_all_history_margins(self):
        turn_kind = _semantic_turn_kind_route({
            "follow_up": 0.587,
            "retrieval": 0.5852,
            "topic": 0.5697,
        })

        self.assertEqual(turn_kind["status"], "uncertain")
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.5893,
            general_score=0.5156,
            current_observation_score=0.5063,
            profile_score=0.5483,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.5893,
            general_score=0.5156,
            current_observation_score=0.5063,
            profile_score=0.5683,
        ))

    def test_corroborated_retrieval_candidate_clears_near_profile_margin(self):
        # Live recall turn c9727701: retrieval .6472 (uncertain, margin .0112),
        # history .6576, general .5959, and profile .6199. The old .04
        # profile/history threshold rejected this corroborated candidate by
        # .0023 even though retrieval led the act centroid and history led
        # general. Preserve the independent current-observation and
        # declarative-user-statement controls.
        turn_kind = {
            "status": "uncertain",
            "kind": "uncertain",
            "top_kind": "retrieval",
            "top_similarity": 0.6472,
            "margin": 0.0112,
        }
        self.assertTrue(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.6576,
            general_score=0.5959,
            current_observation_score=0.61,
            profile_score=0.6199,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.6576,
            general_score=0.5959,
            current_observation_score=0.65,
            profile_score=0.6199,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.6576,
            general_score=0.5959,
            current_observation_score=0.61,
            profile_score=0.6199,
            user_statement_score=0.70,
        ))

    def test_near_tie_does_not_override_weak_history_or_competing_live_data(self):
        turn_kind = _semantic_turn_kind_route({
            "independent_topic": 0.631,
            "retrieval": 0.6232,
            "follow_up": 0.601,
        })

        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.60,
            general_score=0.59,
            current_observation_score=0.58,
            profile_score=0.55,
        ))
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", turn_kind,
            history_score=0.72,
            general_score=0.61,
            current_observation_score=0.715,
            profile_score=0.60,
        ))
        too_far = _semantic_turn_kind_route({
            "independent_topic": 0.68,
            "retrieval": 0.6232,
            "follow_up": 0.60,
        })
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "uncertain", too_far,
            history_score=0.72,
            general_score=0.61,
            current_observation_score=0.55,
            profile_score=0.60,
        ))

    def test_live_near_tied_retrieval_evidence_cannot_force_memory_only_answer(self):
        # Live turn e677959f had a history centroid of .7429 but the semantic
        # retrieval act was uncertain with only .0043 margin. It was routed as
        # explicit memory recall and returned an empty-source refusal instead
        # of answering the current request to offer two topics.
        uncertain = {
            "status": "uncertain",
            "top_kind": "retrieval",
            "top_similarity": 0.7397,
            "margin": 0.0043,
            "scores": {"retrieval": 0.7397, "follow_up": 0.7354},
        }
        self.assertFalse(_semantic_retrieval_supports_history_route(
            "history_recall", uncertain,
            history_score=0.7429,
            general_score=0.6911,
            current_observation_score=0.0,
            profile_score=0.6526,
        ))

    def test_current_sensor_question_cannot_be_routed_to_historical_quote(self):
        result = classify_memory_profile_intents(
            ["current-body-data-control"], embedder=_MemoryProfileRouterEmbedder(),
        )[0]

        self.assertNotEqual(result["intent_candidate"], "history_recall")
        self.assertIn(
            result["semantic_turn_kind"]["kind"], {"topic", "uncertain"},
        )
        self.assertEqual(result["intent"], "uncertain")
        self.assertEqual(result["status"], "intent_uncertain")
        self.assertEqual(
            result["intent_resolution_reason"],
            "memory_profile_centroid_thresholds",
        )

    def test_history_route_yields_to_stronger_current_observation_scope(self):
        status, intent, reason = _resolve_memory_profile_centroid_route(
            profile_score=0.60,
            history_score=0.78,
            general_score=0.68,
            current_observation_score=0.775,
        )

        self.assertEqual(status, "intent_uncertain")
        self.assertEqual(intent, "uncertain")
        self.assertEqual(reason, "history_recall_competes_with_current_observation")

    def test_memory_recall_route_remains_available_for_unambiguous_recall(self):
        result = classify_memory_profile_intents(
            ["From previous conversations, what concern did I raise about memory recall?"],
            embedder=_MemoryProfileRouterEmbedder(),
        )[0]

        self.assertEqual(result["intent"], "history_recall")

    def test_exact_named_value_recall_uses_semantic_history_and_retrieval_evidence(self):
        embedder = _MemoryProfileRouterEmbedder()
        embedder.embedding_space_id = (
            "test-memory-profile-router:fictional-named-value-recall:"
            "text-embedding-nomic-embed-text-v1.5"
        )
        result = classify_memory_profile_intents(
            ["fictional-named-value-recall-control"], embedder=embedder,
        )[0]

        self.assertEqual(result["intent"], "history_recall")
        self.assertEqual(result["intent_resolution_reason"], "semantic_retrieval_act_and_history_centroid")
        self.assertEqual(result["semantic_turn_kind"]["kind"], "retrieval")

    def test_immediate_previous_question_uses_specific_semantic_target(self):
        embedder = _MemoryProfileRouterEmbedder()
        embedder.embedding_space_id = (
            "test-memory-profile-router:immediate-last-question:"
            "text-embedding-nomic-embed-text-v1.5"
        )
        result = classify_memory_profile_intents(
            ["immediate-last-question-control"], embedder=embedder,
        )[0]

        self.assertTrue(result["last_user_question_recall"])
        self.assertEqual(result["intent"], "history_recall")
        self.assertEqual(result["reason_code"], "semantic_last_user_question_target")

    def test_acknowledgment_instruction_cannot_be_overridden_by_last_question_similarity(self):
        result = classify_memory_profile_intents(
            ["acknowledgment-current-topic-control"],
            embedder=_MemoryProfileRouterEmbedder(),
        )[0]

        self.assertTrue(result["last_user_question_recall_candidate"])
        self.assertFalse(result["last_user_question_recall"])
        self.assertEqual(result["semantic_turn_kind"]["status"], "classified")
        self.assertEqual(result["semantic_turn_kind"]["kind"], "instruction")
        self.assertEqual(result["intent"], "uncertain")
        self.assertEqual(
            result["intent_resolution_reason"],
            "rejected_conflicting_semantic_turn_kind",
        )

    def test_last_question_subtype_yields_to_competing_current_observation(self):
        result = classify_memory_profile_intents(
            ["body-last-question-conflict-control"],
            embedder=_MemoryProfileRouterEmbedder(),
        )[0]

        self.assertTrue(result["last_user_question_recall_candidate"])
        self.assertFalse(result["last_user_question_recall"])
        self.assertEqual(result["intent_candidate"], "uncertain")
        self.assertEqual(result["intent"], "uncertain")
        self.assertEqual(result["status"], "intent_uncertain")
        self.assertEqual(
            result["intent_resolution_reason"],
            "last_question_recall_competes_with_current_observation",
        )

    def test_semantic_historical_intent_abstains_without_a_clear_retrieved_source(self):
        query = "From earlier conversations, what concern did I raise about memory recall?"
        result = explicit_recall_abstention_result(query, [{
            "id": "weak-source", "memory_type": "user_message", "relevance": 0.63,
            "text": "User message: I asked about an unrelated software setting.",
        }], explicit_intent=True)

        self.assertEqual(result["status"], "abstained_no_relevant_source")
        self.assertIsNone(result["source_ref"])
        self.assertIn("couldn't find", result["answer"])

    def test_dialogue_recall_fallback_keeps_prior_user_sources_and_excludes_current_turn(self):
        history = [
            {"role": "user", "content": "Preserve cultural differences; do not assume one universal emotion vocabulary."},
            {"role": "assistant", "content": "I will keep that distinction in mind."},
            {"role": "user", "content": "How should that shape your self-description?"},
            {"role": "assistant", "content": "I can distinguish modeled state from human experience."},
            {"role": "user", "content": "What did I ask you to avoid assuming?"},
        ]

        sources = prior_user_dialogue_messages(
            history, "What did I ask you to avoid assuming?",
        )

        self.assertEqual(len(sources), 2)
        self.assertTrue(all(item["role"] == "user" for item in sources))
        self.assertIn("Preserve cultural differences", sources[0]["content"])
        self.assertNotIn("What did I ask", " ".join(item["content"] for item in sources))
        self.assertEqual(prior_user_dialogue_messages(history, "", max_messages=0), [])

    def test_exact_filename_recall_extracts_user_authored_source_not_answer_guess(self):
        result = exact_filename_recall_result(
            "What do you remember about the markdown status file I asked you to create "
            "for the cognitive harness audit? Give only its filename.",
            [
                {
                    "id": 21,
                    "memory_type": "episodic",
                    "text": (
                        "Conversation — User: /C:/work/docs/COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md "
                        "| Lumina: I think the file was markdown_status_audit.md"
                    ),
                    "relevance": 0.88,
                },
            ],
        )

        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["answer"], "`COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md`")
        self.assertEqual(result["source_type"], "episodic")

    def test_exact_filename_recall_abstains_when_only_assistant_claim_has_filename(self):
        result = exact_filename_recall_result(
            "What do you remember about the markdown status file I asked you to create "
            "for the cognitive harness audit? Give only its filename.",
            [
                {
                    "id": 22,
                    "memory_type": "episodic",
                    "text": (
                        "Conversation — User: Did we discuss the cognitive harness audit? "
                        "| Lumina: The file was markdown_status_audit.md"
                    ),
                    "relevance": 0.99,
                },
            ],
        )

        self.assertEqual(result["status"], "abstained_no_source")
        self.assertIsNone(result["source_ref"])

    def test_exact_filename_recall_supports_french_request_and_ignores_non_recall(self):
        source = {
            "id": 23,
            "memory_type": "user_message",
            "text": "User message: /C:/work/docs/rapport-audit.md",
            "relevance": 0.91,
        }
        result = exact_filename_recall_result(
            "Tu te rappelles du nom du fichier demandé pour l'audit ?", [source],
        )

        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["answer"], "`rapport-audit.md`")
        self.assertIsNone(exact_filename_recall_result("What filename is this?", [source]))

    def test_direct_filename_lookup_uses_grounded_recall_without_remember_wording(self):
        query = (
            "Quel est le nom du fichier Markdown qui contient le statut de l’audit cognitif ? "
            "Réponds uniquement par le nom du fichier."
        )
        self.assertTrue(is_explicit_memory_recall_query(query))
        result = exact_filename_recall_result(query, [{
            "id": 24,
            "memory_type": "user_message",
            "text": "User message: /docs/COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md",
            "relevance": 0.89,
        }])
        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["answer"], "`COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md`")

    def test_filename_lookup_phrase_is_not_inferred_from_bare_filename_reference(self):
        self.assertFalse(is_explicit_memory_recall_query("What filename is this?"))

    def test_markdown_filename_question_is_routed_to_grounded_recall(self):
        query = (
            "What is the Markdown filename containing the cognitive audit status? "
            "Answer only with the filename."
        )
        self.assertTrue(is_explicit_memory_recall_query(query))
        result = exact_filename_recall_result(query, [{
            "id": 25,
            "memory_type": "user_message",
            "text": "User message: docs/COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md",
            "relevance": 0.89,
        }])
        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["answer"], "`COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md`")

    def test_filename_recall_does_not_promote_prose_fragment_to_filename(self):
        query = "What is the filename containing the answer.my phrase in my note?"
        result = exact_filename_recall_result(query, [{
            "id": 26,
            "memory_type": "user_message",
            "text": "User message: In my note, the phrase answer.my is prose, not a file.",
            "relevance": 0.86,
        }])
        self.assertEqual(result["status"], "abstained_no_source")
        self.assertIsNone(result["source_ref"])


def test_retrieval_family_margin_does_not_confuse_autobiographical_and_general_recall():
    result = _semantic_turn_kind_route({
        "autobiographical_retrieval": 0.6860,
        "retrieval": 0.6678,
        "self_report": 0.6588,
        "topic": 0.6015,
    })

    assert result["status"] == "classified"
    assert result["kind"] == "autobiographical_retrieval"
    assert result["margin_basis"] == "retrieval_family"
    assert result["runner_up_kind"] == "self_report"
    assert result["margin"] == 0.0272


if __name__ == "__main__":
    unittest.main()
