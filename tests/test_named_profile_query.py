from cognition.profile_flow import (
    _GENERAL_MEMORY_PROFILE_EXAMPLES,
    _HISTORY_RECALL_EXAMPLES,
    _PROFILE_FACT_SCOPE_EXAMPLES,
    _PROFILE_LOOKUP_EXAMPLES,
    _PROFILE_SUBJECT_USER_EXAMPLES,
    _PROFILE_SUBJECT_ASSISTANT_EXAMPLES,
    _PROFILE_BROAD_QUERY_EXAMPLES,
    _PROFILE_SPECIFIC_QUERY_EXAMPLES,
    classify_profile_fact_scope,
    classify_memory_profile_intent,
    classify_memory_profile_intents,
    is_explicit_named_profile_query,
    render_explicit_profile_facts,
)
from cognition.turn_context_evidence import audit_safe_turn_summary


class _ProfileIntentEmbedder:
    model_name = "test-profile-intent"
    embedding_space_id = "test:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        if isinstance(texts, str):
            texts = [texts]
        rows = []
        for text in texts:
            normalized = text.casefold()
            if "explicitly stored in the named user profile" in normalized or \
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
                rows.append([0.6, 0.6, 0.0, 0.0])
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
        rows = []
        for text in texts:
            if text in category_examples:
                row = category_examples[text]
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

        assign(_PROFILE_LOOKUP_EXAMPLES, [1, 0, 0, 0])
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
        assign(_PROFILE_SUBJECT_USER_EXAMPLES, [0, 0, 1, 0])
        assign(_PROFILE_SUBJECT_ASSISTANT_EXAMPLES, [0, 0, -1, 0])
        assign(_PROFILE_BROAD_QUERY_EXAMPLES, [0, 0, 0, 1])
        assign(_PROFILE_SPECIFIC_QUERY_EXAMPLES, [0, 0, 0, -1])
        for query_index, text in enumerate(texts[offset:]):
            if text == "USER_PROFILE_QUERY":
                rows[offset + query_index] = np.asarray([2.0, 0.0, 2.0, 1.0])
            elif text == "ASSISTANT_PERSONALITY_QUERY":
                rows[offset + query_index] = np.asarray([2.0, 0.0, -2.0, -1.0])
            elif text == "BROAD_PROFILE_SHAPE_QUERY":
                rows[offset + query_index] = np.asarray([0.0, 0.0, 0.0, 1.0])
            elif text == "SPECIFIC_PROFILE_SHAPE_QUERY":
                rows[offset + query_index] = np.asarray([0.0, 0.0, 0.0, -1.0])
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
    assert not is_explicit_named_profile_query(
        "ASSISTANT_PERSONALITY_QUERY", embedder=_ProfileSubjectAndShapeEmbedder(),
    )
    assert broad["profile_query_shape"]["shape"] == "broad_summary"
    assert specific["profile_query_shape"]["shape"] == "specific_fact"


class _ProfileFactMatchEmbedder:
    embedding_space_id = "test:profile-fact-match:text-embedding-nomic-embed-text-v1.5"

    def encode_interactive_with_metadata(self, texts):
        import numpy as np
        if texts[0] == "saved language preference":
            rows = [[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]]
        else:
            rows = [[0.0, -1.0], [1.0, 0.0], [0.0, 1.0]]
        return np.asarray(rows[:len(texts)], dtype=float).tolist(), self.embedding_space_id


def test_specific_profile_question_requires_a_semantically_matching_sourced_fact():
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

    assert matched["match_status"] == "matched_provenanced_fact"
    assert matched["fact_count"] == 1
    assert matched["selected_refs"] == ["a"]
    assert unmatched["match_status"] == "no_confident_provenanced_fact_match"
    assert unmatched["fact_count"] == 0
    assert unmatched["selected_refs"] == []
    assert uncertain_shape["match_status"] == "matched_provenanced_fact"
    assert uncertain_shape["fact_count"] == 1
    assert uncertain_shape["selected_refs"] == ["a"]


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
    })
    selection = audit_safe_turn_summary({
        "type": "named_profile_fact_selection_receipt",
        "query_shape": "specific_fact",
        "match_status": "matched_provenanced_fact",
        "fact_count": 1,
        "selected_fact_count": 1,
        "source_ref_count": 1,
        "match_similarity": 0.77,
        "match_margin": 0.15,
        "fact_refs": ["private-source-reference"],
        "answer": "private profile value",
    })

    assert intent["profile_subject"] == "assistant"
    assert intent["profile_query_shape"] == "specific_fact"
    assert selection["match_status"] == "matched_provenanced_fact"
    assert selection["selected_fact_count"] == 1
    assert "private_text" not in str(intent)
    assert "private-source-reference" not in str(selection)
    assert "private profile value" not in str(selection)
