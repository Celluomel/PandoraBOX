from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import patch

from cognition.cognitive_organism import (
    CognitiveOrganism, _add_owner_scoped_memory_intrusion_context,
)
from cognition.prompt_context_budget import PromptContextBudget
from cognition.narrative_identity import NarrativeIdentity
from cognition.predictive_mind import PredictiveMind


def test_global_predictive_metrics_ignore_user_profile_order_and_values():
    profiles_a = {
        "alice": SimpleNamespace(
            interaction_count=20, _recent_new_topics=20, _topic_quality=0.1
        ),
        "bob": SimpleNamespace(
            interaction_count=20, _recent_new_topics=0, _topic_quality=0.95
        ),
    }
    profiles_b = dict(reversed(list(profiles_a.items())))

    first = PredictiveMind(SimpleNamespace(world_model=SimpleNamespace(user_profiles=profiles_a)))
    second = PredictiveMind(SimpleNamespace(world_model=SimpleNamespace(user_profiles=profiles_b)))
    first._total_predictions = second._total_predictions = 10

    metrics_a = first.stability_metrics()
    metrics_b = second.stability_metrics()

    assert metrics_a == metrics_b
    assert metrics_a["novelty_rate"] == 0.15
    assert metrics_a["topic_quality"] is None
    assert metrics_a["topic_quality_status"] == "unavailable_global_metric_not_defined"


def test_predictive_mind_retires_ephemeral_turn_without_persisting_topics():
    predictive = PredictiveMind(SimpleNamespace())
    predictive._last_prediction = object()
    predictive._last_response_text = "temporary response marker"

    with patch.object(predictive, "_update_topic_registry") as update_topics:
        assert predictive.evaluate(
            {"user_text": "temporary user marker"}, record_topic=False,
        ) is None

    update_topics.assert_not_called()
    assert predictive._last_prediction is None
    assert predictive._last_response_text == ""


def test_cognitive_post_turn_scope_suppresses_content_writers_but_keeps_abstract_state():
    calls = {name: [] for name in (
        "wsdm", "semantic", "world_profile", "correction", "identity",
        "communication", "empathy", "experience", "skills", "affect",
    )}

    class SemanticExtractor:
        def extract_async(self, **kwargs):
            calls["semantic"].append(kwargs)

    class WorldSelfDynamics:
        def record_outcome(self, **kwargs):
            calls["wsdm"].append(kwargs)

    class WorldModel:
        def update_from_interaction(self, **kwargs):
            calls["world_profile"].append(kwargs)

    class Energy:
        def mode(self):
            return "normal"

        def drain(self, _activity):
            pass

        def level(self):
            return 0.8

    organism = object.__new__(CognitiveOrganism)
    organism.energy = Energy()
    organism._loop = SimpleNamespace(
        _world_self_dynamics=WorldSelfDynamics(),
        _slow_cycle_count=3,
        _consequence_model=None,
        _auto_experiment=None,
    )
    organism.ai_system = SimpleNamespace(
        emotional_state=SimpleNamespace(get_current_values=lambda: {}),
        self_concept=None,
        _interaction_count=0,
    )
    organism._current_user_id = "user-a"
    organism._semantic_extractor = SemanticExtractor()
    organism.workspace = SimpleNamespace(broadcast=lambda **_kwargs: None)
    organism.event_bus = SimpleNamespace(emit=lambda *_args, **_kwargs: None)
    organism.meta_cognition = SimpleNamespace(
        post_response_eval=lambda **_kwargs: SimpleNamespace(suggested_improvement=None),
    )
    organism.meta_interrupt = SimpleNamespace(record_response=lambda **_kwargs: None)
    organism.homeostasis = SimpleNamespace(last_report=lambda: None)
    organism.predictive_mind = PredictiveMind(organism)
    organism.predictive_mind._last_prediction = object()
    organism._self_correction = SimpleNamespace(
        observe=lambda **kwargs: calls["correction"].append(kwargs),
    )
    organism._cognitive_restructuring = SimpleNamespace(observe_turn=lambda *_args: None)
    organism.identity_grounding = SimpleNamespace(
        record_interaction_evidence=lambda **kwargs: calls["identity"].append(kwargs),
    )
    organism.world_model = WorldModel()
    organism.cognitive_validator = SimpleNamespace(
        validate=lambda _response: SimpleNamespace(overall_score=0.9, misaligned=False),
    )
    organism.narrative_identity = SimpleNamespace(check_auto_milestones=lambda _count: None)
    organism.observatory = None
    organism.arch_monitor = SimpleNamespace(check=lambda: None)
    organism.comm_calibrator = SimpleNamespace(
        score_response=lambda *args: calls["communication"].append(args),
    )
    organism.active_empathy = SimpleNamespace(
        record_exchange=lambda *args: calls["empathy"].append(args),
    )
    organism.experiential_learning = SimpleNamespace(
        integrate=lambda **kwargs: calls["experience"].append(kwargs),
    )
    organism.societal_awareness = SimpleNamespace(
        _pending_ripple=None, record_outcome=lambda *_args: None,
    )
    organism.ethical_engine = SimpleNamespace(_pending_dilemma=None)
    organism.last_experience = None
    organism._self_revision = SimpleNamespace(revise=lambda *_args: [])
    organism.emotional_memory = SimpleNamespace(
        record_from_interaction=lambda **kwargs: calls["affect"].append(kwargs),
    )
    organism.curiosity = SimpleNamespace(_state=None)
    organism.preference_engine = SimpleNamespace()
    organism.skill_registry = SimpleNamespace(
        observe_user_followup=lambda *_args: calls["skills"].append("followup"),
        observe_interaction=lambda **kwargs: calls["skills"].append(kwargs),
    )
    organism.pressure = SimpleNamespace(
        record_interaction=lambda **kwargs: {"status": "recorded", **kwargs},
    )
    organism._interaction_count = 0

    with patch("cognition.workspace_bias.get_workspace_bias", return_value=SimpleNamespace(
        check_override=lambda *_args, **_kwargs: {"checked": False},
    )):
        receipt = organism._post_interaction(
            "temporary private marker", "Acknowledged.", {"emo_values": {}},
            SimpleNamespace(), turn_id="ephemeral-organism-turn",
            user_id="user-a", durable_memory_allowed=False,
        )

    assert calls["wsdm"] == []
    assert calls["semantic"] == []
    assert calls["world_profile"] == []
    assert calls["correction"] == []
    assert calls["identity"] == []
    assert calls["communication"] == []
    assert calls["empathy"] == []
    assert calls["experience"] == []
    assert calls["skills"] == []
    assert calls["affect"] == [{
        "user_input": "temporary private marker",
        "ai_response": "Acknowledged.",
        "user_id": "user-a",
        "turn_id": "ephemeral-organism-turn",
        "durable_memory_allowed": False,
    }]
    assert receipt["durable_memory_scope"]["scope"] == "ephemeral_only"
    assert receipt["durable_memory_scope"]["suppressed"] is True
    assert "semantic_topic_learning" in receipt["durable_memory_scope"]["suppressed_writers"]


def test_narrative_identity_does_not_turn_user_profile_stats_into_global_milestones(tmp_path):
    profiles = {
        "first": SimpleNamespace(
            topic_entries={str(i): object() for i in range(300)},
            relational=SimpleNamespace(bond_strength=0.99),
        ),
        "second": SimpleNamespace(
            topic_entries={}, relational=SimpleNamespace(bond_strength=0.0)
        ),
    }
    organism = SimpleNamespace(world_model=SimpleNamespace(user_profiles=profiles))
    identity = NarrativeIdentity(organism, path=str(tmp_path / "identity.json"))

    identity.check_auto_milestones(interaction_count=0)

    names = {milestone["name"] for milestone in identity.milestones}
    assert not any(name.startswith("world_model_") for name in names)
    assert "deep_relationship" not in names


def test_narrative_identity_keeps_global_interaction_milestones(tmp_path):
    identity = NarrativeIdentity(SimpleNamespace(), path=str(tmp_path / "identity.json"))

    identity.check_auto_milestones(interaction_count=10)

    names = {milestone["name"] for milestone in identity.milestones}
    assert {"interaction_1", "interaction_10"} <= names


def test_post_interaction_does_not_store_user_text_in_global_narrative():
    organism = Mock()
    organism.ai_system._interaction_count = 4
    organism.narrative_identity = Mock()
    organism._loop = SimpleNamespace(
        _world_self_dynamics=None,
        _resource_economy=None,
        _consequence_model=None,
        _auto_experiment=None,
    )
    organism.energy.mode.return_value = "normal"
    organism.energy.level.return_value = 0.7
    organism.ai_system.emotional_state.overall_arousal = 0.3
    organism.meta_cognition.post_response_eval.return_value = None
    organism.homeostasis.last_report.return_value = None
    organism.workspace = object()
    organism._semantic_extractor = Mock()

    CognitiveOrganism._post_interaction(
        organism,
        user_input="Our private topic should stay in its profile and never become Lumina's global identity.",
        response="A response long enough to resemble a significant exchange and test the global narrative write path.",
        cycle_data={"emo_values": {}},
        decision=None,
        turn_id="profile-isolation-turn",
    )

    organism.narrative_identity.record_chapter.assert_not_called()
    organism.narrative_identity.check_auto_milestones.assert_called_once_with(4)


def test_contextual_chapters_do_not_enter_global_identity_or_arc(tmp_path):
    identity = NarrativeIdentity(SimpleNamespace(), path=str(tmp_path / "identity.json"))
    identity.record_chapter(
        "User topic", "private-profile phrase that must not enter the global prompt"
    )
    identity._current_arc = "The private-profile phrase is the current global arc."

    assert identity.global_chapters() == []
    assert "private-profile" not in identity.prompt_fragment()
    assert "private-profile" not in identity.self_description()

    from cognition.narrative_arc_writer import NarrativeArcWriter

    assert NarrativeArcWriter().synthesise_arc(identity) == ""


def test_explicit_global_chapter_is_available_for_identity_context(tmp_path):
    identity = NarrativeIdentity(SimpleNamespace(), path=str(tmp_path / "identity.json"))
    identity.record_chapter(
        "Internal milestone", "A verified internal transition.",
        significance=0.9, scope="global_internal",
    )

    assert [chapter.title for chapter in identity.global_chapters()] == ["Internal milestone"]
    assert "Internal milestone" in identity.self_description()


def test_response_consumes_only_owner_scoped_memory_intrusion(monkeypatch):
    import cognition.recursive_deliberation as recursive_deliberation

    monkeypatch.setattr(recursive_deliberation, "deliberate", lambda *_args: None)
    candidate = SimpleNamespace(
        content="A private remembered event.",
        source_ref="memory-42",
        source_event_id="event-42",
        owner_user_id="fred",
    )
    consumed_users = []
    captured = {}
    organism = object.__new__(CognitiveOrganism)
    organism._pre_interaction = lambda *_args, **_kwargs: None
    organism._update_cycle = lambda _text: {"tensions": None, "h_report": None}
    organism._arbitrate = lambda *_args: SimpleNamespace(temperature=0.2)
    organism._loop = SimpleNamespace(_attention_engine=None)
    organism.memory_intrusion = SimpleNamespace(
        consume_for_user=lambda user_id: (consumed_users.append(user_id) or [candidate])
    )
    organism._build_prompt_additions = lambda cycle_data, *_args: (
        captured.update(cycle_data) or "prompt"
    )
    organism._call_ai_system = lambda **_kwargs: "answer"
    organism._post_interaction = lambda *_args, **_kwargs: None

    response = CognitiveOrganism.respond(organism, "hello", user_id="fred")

    assert response == "answer"
    assert consumed_users == ["fred"]
    assert captured["memory_intrusions"] == [{
        "content": "A private remembered event.",
        "source_ref": "memory-42",
        "source_event_id": "event-42",
        "owner_user_id": "fred",
    }]


def test_prompt_budget_admits_only_current_users_intrusion_as_historical():
    budget = PromptContextBudget()
    _add_owner_scoped_memory_intrusion_context(budget, [
        {"owner_user_id": "fred", "content": "Fred's remembered project detail."},
        {"owner_user_id": "other", "content": "Another user's private detail."},
    ], "fred")

    fragment = budget.assemble()

    assert "historical context, not live verification" in fragment
    assert "Fred's remembered project detail." in fragment
    assert "Another user's private detail." not in fragment


def test_post_interaction_does_not_store_user_text_in_global_narrative():
    organism = Mock()
    organism.ai_system._interaction_count = 4
    organism.narrative_identity = Mock()
    organism._loop = SimpleNamespace(
        _world_self_dynamics=None,
        _resource_economy=None,
        _consequence_model=None,
        _auto_experiment=None,
    )
    organism.energy.mode.return_value = "normal"
    organism.energy.level.return_value = 0.7
    organism.ai_system.emotional_state.overall_arousal = 0.3
    organism.meta_cognition.post_response_eval.return_value = None
    organism.homeostasis.last_report.return_value = None
    organism.workspace = object()
    organism._semantic_extractor = Mock()

    CognitiveOrganism._post_interaction(
        organism,
        user_input="Our private topic should stay in its profile and never become Lumina's global identity.",
        response="A response long enough to resemble a significant exchange and test the global narrative write path.",
        cycle_data={"emo_values": {}},
        decision=None,
        turn_id="profile-isolation-turn",
    )

    organism.narrative_identity.record_chapter.assert_not_called()
    organism.narrative_identity.check_auto_milestones.assert_called_once_with(4)

