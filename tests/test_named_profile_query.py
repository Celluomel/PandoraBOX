from cognition.profile_flow import (
    _GENERAL_MEMORY_PROFILE_EXAMPLES,
    _HISTORY_RECALL_EXAMPLES,
    _PROFILE_FACT_SCOPE_EXAMPLES,
    _PROFILE_LOOKUP_EXAMPLES,
    _PROFILE_SUBJECT_USER_EXAMPLES,
    _PROFILE_SUBJECT_ASSISTANT_EXAMPLES,
    _PROFILE_BROAD_QUERY_EXAMPLES,
    _PROFILE_SPECIFIC_QUERY_EXAMPLES,
    _SEMANTIC_TURN_KIND_EXAMPLES,
    classify_profile_fact_scope,
    classify_memory_profile_intent,
    classify_memory_profile_intents,
    is_assistant_self_profile_query,
    _resolve_memory_profile_centroid_route,
    _semantic_retrieval_supports_history_route,
    is_explicit_named_profile_query,
    render_explicit_profile_facts,
)
from cognition.turn_context_evidence import audit_safe_turn_summary


def test_live_memory_recall_margin_routes_french_request_even_without_source():
    # Captured from Nomic v1.5 after adding natural retrieval examples: the
    # positive query and source-absent query both route by speech act; source
    # availability is decided downstream by retrieval.
    assert _resolve_memory_profile_centroid_route(
        0.6249, 0.6999, 0.5705,
    ) == ("history_recall", "history_recall", "memory_profile_centroid_thresholds")
    assert _resolve_memory_profile_centroid_route(
        0.6220, 0.6841, 0.6154,
    ) == ("history_recall", "history_recall", "memory_profile_centroid_thresholds")


def test_memory_recall_margin_keeps_general_profile_question_out_of_recall():
    # Live general-concept control scores general above history, so the
    # threshold change must not turn a conceptual question into retrieval.
    assert _resolve_memory_profile_centroid_route(
        0.6632, 0.6936, 0.7409,
    ) == ("intent_uncertain", "uncertain", "memory_profile_centroid_thresholds")
    assert _resolve_memory_profile_centroid_route(
        0.70, 0.62, 0.55,
    )[1] == "profile_lookup"


def test_confident_semantic_retrieval_act_resolves_history_margin_boundary():
    retrieval = {"status": "classified", "kind": "retrieval"}
    # Live Nomic scores for the exact source-absent French prompt: the history
    # centroid leads the general centroid; the independent retrieval-act
    # centroid resolves the close history/profile competition.
    assert _semantic_retrieval_supports_history_route(
        "uncertain", retrieval, 0.7450, 0.6997,
    )
    # Live scores from the failed "what did I repeatedly tell you" turn:
    # an independently classified retrieval act plus a positive 0.0254 lead
    # is enough to resolve the otherwise uncertain history intent.
    assert _semantic_retrieval_supports_history_route(
        "uncertain", retrieval, 0.6442, 0.6188,
    )
    # A previous instruction may resemble a profile preference, but an
    # independent retrieval-act classification should still retrieve dialogue.
    assert _semantic_retrieval_supports_history_route(
        "uncertain", retrieval, 0.6319, 0.6007,
    )
    assert _semantic_retrieval_supports_history_route(
        "uncertain", retrieval, 0.6148, 0.5448,
    )
    assert not _semantic_retrieval_supports_history_route(
        "uncertain", retrieval, 0.6442, 0.6500,
    )
    assert not _semantic_retrieval_supports_history_route(
        "uncertain", retrieval, 0.598, 0.5448,
    )
    assert not _semantic_retrieval_supports_history_route(
        "uncertain", retrieval, 0.74, 0.73, 0.80,
    )
    # A conceptual profile question is not a retrieval act and general intent
    # leads historical recall, so it stays out of the memory route.
    assert not _semantic_retrieval_supports_history_route(
        "uncertain", {"status": "uncertain", "kind": "uncertain"},
        0.7098, 0.7409,
    )


class _ProfileIntentEmbedder:
    model_name = "test-profile-intent"
    embedding_space_id = "test:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        if isinstance(texts, str):
            texts = [texts]
        rows = []
        for text in texts:
            normalized = text.casefold()
            if text in _HISTORY_RECALL_EXAMPLES or text in _SEMANTIC_TURN_KIND_EXAMPLES["retrieval"]:
                rows.append([0.0, 1.0, 0.0, 0.0])
            elif "explicitly stored in the named user profile" in normalized or \
                    "facts explicitly recorded in the user profile" in normalized or \
                    "profile facts that were explicitly saved" in normalized or \
                    "named user profile" in normalized or \
                    "explicitement enregistrées dans le profil utilisateur" in normalized or \
                    "faits sauvegardés dans mon profil" in normalized:
                rows.append([1.0, 0.0, 1.0, 0.0])
            elif any(marker in normalized for marker in (
                "earlier conversation", "previous conversations", "past conversations",
                "conversation memory", "conversations précédentes", "auparavant dans nos échanges",
                "previously say", "earlier statement", "préoccupation avais-je exprimée",
                "précédemment sur le rappel", "rappelle-moi ce que j'avais dit",
                "three color words", "mots de couleur", "mémoriser",
                "numéro exact", "detail i asked you to remember",
            )):
                rows.append([0.0, 1.0, 0.0, 0.0])
            elif "explain conceptually how a user profile" in normalized or \
                    "describe the general process" in normalized or \
                    "comment un profil utilisateur peut-il se construire" in normalized or \
                    "memory recall works and how the user profile is built" in normalized or \
                    "memory retrieval reflect what i say in conversation" in normalized or \
                    "profil se construit à partir de nos échanges" in normalized:
                rows.append([0.6, 0.6, 0.0, 0.0])
            elif "explain how user profiles are built" in normalized:
                # This is a topical question, not a retrieval act. Keep its
                # fixture embedding outside the history/retrieval direction.
                rows.append([0.0, 0.0, 0.0, 1.0])
            elif "what do you like about your own personality" in normalized:
                rows.append([1.0, 0.0, -1.0, 0.0])
            else:
                rows.append([0.8, 0.2, 0.0, 0.0])
        return rows, self.embedding_space_id


class _ProfileScopeEmbedder:
    embedding_space_id = "test:profile-scope:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        import numpy as np
        category_vectors = {
            category: np.eye(4)[index]
            for index, category in enumerate(_PROFILE_FACT_SCOPE_EXAMPLES)
        }
        category_examples = {
            example: category_vectors[category]
            for category, examples in _PROFILE_FACT_SCOPE_EXAMPLES.items()
            for example in examples
        }
        from cognition.profile_flow import _PROFILE_COMMUNICATION_PREFERENCE_EXAMPLES
        rows = []
        for text in texts:
            if text in category_examples:
                row = category_examples[text]
            elif text in _PROFILE_COMMUNICATION_PREFERENCE_EXAMPLES:
                row = category_vectors["preference"]
            elif text in _PROFILE_LOOKUP_EXAMPLES:
                row = np.array([1.0, 0.0, 0.0, 0.0])
            elif text in _HISTORY_RECALL_EXAMPLES:
                row = np.array([0.0, 1.0, 0.0, 0.0])
            elif text in _GENERAL_MEMORY_PROFILE_EXAMPLES:
                row = np.array([0.0, 0.0, 1.0, 0.0])
            elif "preference scope" in text.casefold():
                row = category_vectors["preference"]
            else:
                row = np.array([0.5, 0.5, 0.5, 0.5])
            rows.append(row.tolist())
        return rows, self.embedding_space_id


def test_explicit_profile_read_queries_are_routed_but_profile_writes_are_not():
    embedder = _ProfileIntentEmbedder()
    assert is_explicit_named_profile_query(
        "Facts explicitly recorded in the user profile: what preference is saved?",
        embedder=embedder,
    )
    assert is_explicit_named_profile_query(
        "According to facts explicitly recorded in the user profile, what preferences are recorded?",
        embedder=embedder,
    )
    assert is_explicit_named_profile_query(
        "What preferences are stored in my named user profile?",
        embedder=embedder,
    )
    assert not is_explicit_named_profile_query(
        "From our previous conversations, what concern did I raise about memory recall and how my user profile is built?",
        embedder=embedder,
    )
    assert not is_explicit_named_profile_query(
        "Explain how user profiles are built from conversation exchanges.",
        embedder=embedder,
    )
    # Personal questions about the assistant are not authority to inject the
    # interlocutor's named profile, even when subject classification is
    # uncertain. The normal conversation path must remain self-scoped.
    assert not is_explicit_named_profile_query(
        "Do you believe in God?", embedder=embedder,
    )
    assert not is_explicit_named_profile_query(
        "What do you like about your own personality?", embedder=embedder,
    )


def test_history_recall_intent_wins_over_profile_subject_in_prior_conversation_question():
    result = classify_memory_profile_intent(
        "From our previous conversations, what concern did I raise about memory recall and how my user profile is built?",
        embedder=_ProfileIntentEmbedder(),
    )

    assert result["intent"] == "history_recall"
    assert result["margin"] <= -0.04
    assert result["reason_code"] == "cross_lingual_semantic_centroid_margin"


def test_general_profile_concept_question_is_not_intercepted_as_history_recall():
    result = classify_memory_profile_intent(
        "Explain how user profiles are built from conversation exchanges.",
        embedder=_ProfileIntentEmbedder(),
    )

    assert result["intent"] == "uncertain"


def test_profile_answer_uses_only_supplied_provenance_backed_facts():
    rendered = render_explicit_profile_facts(
        [
            {"category": "preference", "value": "concise updates in French"},
            {"category": "interest", "value": "robotics"},
        ],
        "Profile scope query",
        requested_categories=["preference"],
    )

    assert rendered["status"] == "rendered_from_provenance_backed_profile"
    assert rendered["fact_count"] == 1
    assert rendered["categories"] == ["preference"]
    assert "concise updates in French" in rendered["answer"]
    assert "robotics" not in rendered["answer"]


def test_profile_fact_scope_is_semantic_and_uncertainty_includes_all():
    selected = classify_profile_fact_scope(
        "Preference scope query", embedder=_ProfileScopeEmbedder(),
    )
    uncertain = classify_profile_fact_scope(
        "Uncertain scope query", embedder=_ProfileScopeEmbedder(),
    )

    assert selected["scope"] == "preference"
    assert selected["status"] == "classified"
    assert uncertain["scope"] == "all"
    assert uncertain["status"] == "uncertain_includes_all"


def test_communication_style_queries_resolve_to_preference_scope_across_languages():
    for query in (
        "What communication style have I asked you to use?",
        "Quelles préférences de communication t’ai-je demandé de respecter dans tes réponses ?",
        "¿Qué preferencias de comunicación te he pedido que sigas en tus respuestas?",
    ):
        result = classify_profile_fact_scope(query, embedder=_ProfileScopeEmbedder())
        assert result["scope"] == "preference"
        assert result["status"] == "classified"


def test_profile_renderer_includes_all_categories_when_scope_is_uncertain():
    rendered = render_explicit_profile_facts(
        [
            {"category": "preference", "value": "short answers"},
            {"category": "interest", "value": "robotics"},
        ],
        "Uncertain profile query",
    )

    assert rendered["fact_count"] == 2
    assert rendered["categories"] == ["interest", "preference"]
    assert "robotics" in rendered["answer"]


def test_empty_profile_answer_does_not_fall_back_to_behavioral_inference():
    rendered = render_explicit_profile_facts(
        [], "What preference is stored in my profile?"
    )

    assert rendered["status"] == "empty"
    assert rendered["fact_count"] == 0
    assert "no explicit user-sourced fact" in rendered["answer"]


class _ProfileSubjectAndShapeEmbedder:
    embedding_space_id = "test:profile-subject-shape:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        import numpy as np
        from cognition.profile_flow import (
            _HISTORY_RECALL_EXAMPLES, _GENERAL_MEMORY_PROFILE_EXAMPLES,
            _LAST_USER_QUESTION_EXAMPLES, _OTHER_HISTORY_RECALL_EXAMPLES,
            _PROFILE_FACT_SCOPE_EXAMPLES, _USER_UNCERTAINTY_EXAMPLES,
            _NO_EXPLICIT_UNCERTAINTY_EXAMPLES, _CONTINUING_COMMITMENT_EXAMPLES,
            _NO_CONTINUING_COMMITMENT_EXAMPLES, _COMMUNICATIVE_POSTURE_EXAMPLES,
            _RESPONSE_FORMAT_REVISION_EXAMPLES, _RESPONSE_ACKNOWLEDGMENT_EXAMPLES,
            _FUTURE_RESPONSE_STYLE_EXAMPLES, _SEMANTIC_TURN_KIND_EXAMPLES,
        )
        rows = [np.zeros(4) for _ in texts]
        offset = 0

        def assign(examples, vector):
            nonlocal offset
            for _ in examples:
                rows[offset] = np.asarray(vector, dtype=float)
                offset += 1

        if len(texts) > 100:  # prototype build; cached calls contain only query rows
            # Natural profile queries carry overlapping profile, subject and
            # specific-fact signals; keep those signals geometrically compatible.
            assign(_PROFILE_LOOKUP_EXAMPLES, [1, 0, 1, 1])
            assign(_HISTORY_RECALL_EXAMPLES, [0, 1, 0, 0])
            assign(_GENERAL_MEMORY_PROFILE_EXAMPLES, [.5, .5, 0, 0])
            assign(_LAST_USER_QUESTION_EXAMPLES, [0, 1, 0, 0])
            assign(_OTHER_HISTORY_RECALL_EXAMPLES, [0, 1, 0, 0])
            for examples in _PROFILE_FACT_SCOPE_EXAMPLES.values():
                assign(examples, [0, 0, 0, 0])
            for examples in (
                _USER_UNCERTAINTY_EXAMPLES, _NO_EXPLICIT_UNCERTAINTY_EXAMPLES,
                _CONTINUING_COMMITMENT_EXAMPLES, _NO_CONTINUING_COMMITMENT_EXAMPLES,
            ):
                assign(examples, [0, 0, 0, 0])
            for examples in _COMMUNICATIVE_POSTURE_EXAMPLES.values():
                assign(examples, [0, 0, 0, 0])
            for examples in (
                _RESPONSE_FORMAT_REVISION_EXAMPLES, _RESPONSE_ACKNOWLEDGMENT_EXAMPLES,
                _FUTURE_RESPONSE_STYLE_EXAMPLES,
            ):
                assign(examples, [0, 0, 0, 0])
            for examples in _SEMANTIC_TURN_KIND_EXAMPLES.values():
                assign(examples, [0, 0, 0, 0])
            assign(_PROFILE_SUBJECT_USER_EXAMPLES, [0, 0, 1, 1])
            assign(_PROFILE_SUBJECT_ASSISTANT_EXAMPLES, [0, 0, -1, -.2])
            assign(_PROFILE_BROAD_QUERY_EXAMPLES, [0, 0, 0, 1])
            assign(_PROFILE_SPECIFIC_QUERY_EXAMPLES, [0, 0, 1, 1])
        # The router caches centroids and later calls the embedder with only
        # the user query; recognize sentinels in either batch shape.
        for query_index, text in enumerate(texts):
            if text == "USER_PROFILE_QUERY":
                rows[query_index] = np.asarray([2.0, 0.0, 2.0, 2.0])
            elif text == "COMMUNICATION_PREFERENCE_QUERY":
                rows[query_index] = np.asarray([2.0, 0.0, 2.0, 2.0])
            elif text == "ASSISTANT_PERSONALITY_QUERY":
                rows[query_index] = np.asarray([2.0, 0.0, -2.0, -2.0])
            elif text == "BROAD_PROFILE_SHAPE_QUERY":
                rows[query_index] = np.asarray([0.0, 0.0, 0.0, 1.0])
            elif text == "SPECIFIC_PROFILE_SHAPE_QUERY":
                rows[query_index] = np.asarray([0.0, 0.0, 1.0, 1.0])
        return [row.tolist() for row in rows], self.embedding_space_id


def test_profile_route_resolves_who_the_profile_question_is_about():
    user, assistant, broad, specific = classify_memory_profile_intents(
        [
            "USER_PROFILE_QUERY", "ASSISTANT_PERSONALITY_QUERY",
            "BROAD_PROFILE_SHAPE_QUERY", "SPECIFIC_PROFILE_SHAPE_QUERY",
        ],
        embedder=_ProfileSubjectAndShapeEmbedder(),
    )

    assert user["intent"] == "profile_lookup"
    assert user["profile_subject"]["subject"] == "user"
    assert assistant["profile_subject"]["subject"] == "assistant"
    assert assistant["intent"] == "uncertain"
    assert is_assistant_self_profile_query(assistant)
    assert not is_assistant_self_profile_query(user)
    assert not is_explicit_named_profile_query(
        "ASSISTANT_PERSONALITY_QUERY", embedder=_ProfileSubjectAndShapeEmbedder(),
    )
    assert broad["profile_query_shape"]["shape"] == "broad_summary"
    assert specific["profile_query_shape"]["shape"] == "specific_fact"


def test_communication_preference_recall_routes_to_user_profile_not_assistant_self():
    result = classify_memory_profile_intent(
        "COMMUNICATION_PREFERENCE_QUERY", embedder=_ProfileSubjectAndShapeEmbedder(),
    )

    assert result["intent"] == "profile_lookup"
    assert result["profile_subject"]["subject"] == "user"
    assert is_explicit_named_profile_query(
        "COMMUNICATION_PREFERENCE_QUERY", intent_result=result,
    )
    assert result["profile_query_shape"]["shape"] == "specific_fact"


def test_unclassified_or_user_subject_does_not_suppress_profile_context():
    assert not is_assistant_self_profile_query({
        "profile_subject": {"subject": "assistant", "status": "uncertain"},
    })
    assert not is_assistant_self_profile_query({
        "profile_subject": {"subject": "user", "status": "classified"},
    })
    assert not is_assistant_self_profile_query(None)


class _ProfileFactMatchEmbedder:
    embedding_space_id = "test:profile-fact-match:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        import numpy as np
        query_is_match = texts[0] in {
            "saved language preference",
            "What communication style have I asked you to use?",
        }
        rows = [[1.0, 0.0] if query_is_match else [0.0, -1.0]]
        rows.extend(
            [1.0, 0.0] if "concise reports in French" in text else [0.0, 1.0]
            for text in texts[1:]
        )
        return np.asarray(rows, dtype=float).tolist(), self.embedding_space_id


def test_specific_profile_question_requires_a_semantically_matching_sourced_fact():
    class _AmbiguousEmbedder:
        embedding_space_id = "test:ambiguous:text-embedding-nomic-embed-text-v1.5"

        def encode_interactive_with_metadata(self, texts):
            return [[1.0, 0.0] for _ in texts], self.embedding_space_id

    class _UnavailableEmbedder:
        def encode_interactive_with_metadata(self, texts):
            raise RuntimeError("embedding service unavailable")

    facts = [
        {"category": "preference", "value": "concise reports in French", "source_sha256": "a"},
        {"category": "interest", "value": "robotics", "source_sha256": "b"},
    ]
    matched = render_explicit_profile_facts(
        facts, "saved language preference", query_shape="specific_fact",
        embedder=_ProfileFactMatchEmbedder(),
    )
    unmatched = render_explicit_profile_facts(
        facts, "favorite fictional planet", query_shape="specific_fact",
        embedder=_ProfileFactMatchEmbedder(),
    )
    uncertain_shape = render_explicit_profile_facts(
        facts, "saved language preference", query_shape="uncertain",
        embedder=_ProfileFactMatchEmbedder(),
    )
    communication_style = render_explicit_profile_facts(
        facts[:1], "What communication style have I asked you to use?",
        query_shape="specific_fact", embedder=_ProfileFactMatchEmbedder(),
    )
    ambiguous_preferences = render_explicit_profile_facts(
        [
            {"category": "preference", "value": "concise status reports in French", "source_sha256": "a"},
            {"category": "preference", "value": "a short answer", "source_sha256": "c"},
        ],
        "What communication style have I asked you to use?",
        requested_categories=["preference"],
        query_shape="specific_fact", embedder=_AmbiguousEmbedder(),
        response_language="en",
    )
    forced_french = render_explicit_profile_facts(
        facts[:1], "What communication style have I asked you to use?",
        query_shape="specific_fact", embedder=_ProfileFactMatchEmbedder(),
        response_language="fr",
    )
    unavailable = render_explicit_profile_facts(
        facts, "What communication style have I asked you to use?",
        query_shape="specific_fact", embedder=_UnavailableEmbedder(),
    )

    assert matched["match_status"] == "matched_provenanced_fact"
    assert matched["fact_count"] == 1
    assert matched["selected_refs"] == ["a"]
    assert unmatched["match_status"] == "ambiguous_provenanced_candidates"
    assert unmatched["status"] == "clarification_required"
    assert unmatched["fact_count"] == 0
    assert unmatched["candidate_count"] == 2
    assert "favorite fictional planet" not in unmatched["answer"]
    assert "concise reports in French" not in unmatched["answer"]
    assert unmatched["selected_refs"] == []
    assert uncertain_shape["match_status"] == "matched_provenanced_fact"
    assert uncertain_shape["fact_count"] == 1
    assert uncertain_shape["selected_refs"] == ["a"]
    assert communication_style["match_status"] == "matched_provenanced_fact"
    assert communication_style["selected_refs"] == ["a"]
    assert ambiguous_preferences["match_status"] == "ambiguous_provenanced_candidates"
    assert ambiguous_preferences["status"] == "clarification_required"
    assert ambiguous_preferences["fact_count"] == 0
    assert ambiguous_preferences["candidate_count"] == 2
    assert "narrow down" in ambiguous_preferences["answer"]
    assert "concise status reports in French" not in ambiguous_preferences["answer"]
    assert "a short answer" not in ambiguous_preferences["answer"]
    assert "empathetic" not in ambiguous_preferences["answer"]
    assert ambiguous_preferences["selected_refs"] == []
    assert forced_french["answer"].startswith("Dans le profil utilisateur nommé")
    assert "préférence" in forced_french["answer"]
    assert unavailable["status"] == "clarification_required"
    assert unavailable["match_status"].startswith("fact_match_unavailable:")
    assert unavailable["fact_count"] == 0
    assert "concise reports in French" not in unavailable["answer"]


def test_profile_audit_receipts_expose_route_and_match_without_profile_values():
    intent = audit_safe_turn_summary({
        "type": "memory_profile_intent_receipt",
        "intent": "profile_lookup",
        "profile_subject": {
            "subject": "assistant", "status": "classified",
            "user_similarity": 0.61, "assistant_similarity": 0.82,
            "margin": -0.21, "private_text": "must not be retained",
        },
        "profile_query_shape": {
            "shape": "specific_fact", "status": "classified",
            "broad_similarity": 0.61, "specific_similarity": 0.80,
            "margin": 0.19,
        },
        "profile_fact_scope": {
            "scope": "preference", "status": "classified",
            "top_similarity": 0.79, "margin": 0.08,
            "scores": {"preference": 0.79, "interest": 0.71, "private_text": "omit"},
            "score_semantics": "uncalibrated Nomic cosine similarity; not a probability",
            "query": "private user text",
        },
    })
    selection = audit_safe_turn_summary({
        "type": "named_profile_fact_selection_receipt",
        "query_shape": "specific_fact",
        "match_status": "matched_provenanced_fact",
        "fact_count": 1,
        "selected_fact_count": 1,
        "source_ref_count": 1,
        "profile_fact_scope": {
            "scope": "preference", "status": "classified",
            "scores": {"preference": 0.79},
        },
        "match_similarity": 0.77,
        "match_margin": 0.15,
        "fact_refs": ["private-source-reference"],
        "answer": "private profile value",
    })

    assert intent["profile_subject"] == "assistant"
    assert intent["profile_query_shape"] == "specific_fact"
    assert intent["profile_fact_scope"]["scope"] == "preference"
    assert intent["profile_fact_scope"]["scores"] == {"preference": 0.79, "interest": 0.71}
    assert selection["match_status"] == "matched_provenanced_fact"
    assert selection["profile_fact_scope"]["scope"] == "preference"
    assert selection["selected_fact_count"] == 1
    assert "private_text" not in str(intent)
    assert "private user text" not in str(intent)
    assert "private_text" not in str(intent)
    assert "private-source-reference" not in str(selection)
    assert "private profile value" not in str(selection)
