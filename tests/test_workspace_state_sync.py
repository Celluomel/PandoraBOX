from types import SimpleNamespace

from cognition.global_workspace import GlobalWorkspace, workspace_focus_label
from cognition.workspace_state_sync import sync_workspace_state
from cognition.cognitive_organism import (
    _global_workspace_prompt_fragment,
    _workspace_focus_prompt_freshness,
    _workspace_prompt_context_projection,
)
from cognition.workspace_competition import WorkspaceCompetition
from cognition.persona_bridge import _workspace_focus_state_provenance


def test_workspace_focus_uses_readable_topic_before_internal_candidate_name():
    assert workspace_focus_label({
        "name": "30ae2b0a",
        "topic": "knowledge integration",
        "label": "Goal: knowledge integration",
    }) == "knowledge integration"
    assert workspace_focus_label({
        "name": "internal_slug",
        "label": "Readable selected thought",
    }) == "Readable selected thought"


def test_prompt_snapshot_copies_prompt_fields_and_skips_unrequested_uncertainty_ledger():
    workspace = GlobalWorkspace()
    workspace.merge_context("test_source", {"nested": {"value": ["original"]}})
    workspace._state.uncertainty_sources = [{
        "uncertainty_id": "test-uncertainty",
        "source_type": "test",
        "source_module": "test_workspace",
        "question": "test uncertainty",
        "status": "open",
        "salience": 0.4,
    }]

    prompt_state, timing = workspace.get_prompt_snapshot(include_uncertainties=False)
    assert prompt_state.context_by_source["test_source"]["nested"]["value"] == ["original"]
    assert prompt_state.uncertainty_sources == []
    assert timing["uncertainty_records_copied"] == 0
    assert timing["lock_wait_ms"] >= 0.0
    assert timing["copy_ms"] >= 0.0

    prompt_state.context_by_source["test_source"]["nested"]["value"].append("local")
    assert workspace.get_state().context_by_source["test_source"]["nested"]["value"] == ["original"]

    full_prompt_state, full_timing = workspace.get_prompt_snapshot(include_uncertainties=True)
    assert len(full_prompt_state.uncertainty_sources) == 1
    assert full_timing["uncertainty_records_copied"] == 1


def test_workspace_competition_publishes_topic_not_internal_goal_id_as_focus():
    workspace = GlobalWorkspace()
    competition = WorkspaceCompetition(global_workspace=workspace)

    competition.compete(
        goals=[{
            "id": "30ae2b0a",
            "name": "30ae2b0a",
            "topic": "knowledge integration",
            "priority": 0.95,
            "energy": 1.0,
            "status": "active",
        }],
        thoughts=[], tensions={}, pressure={}, context={},
    )

    assert workspace.get_state().focus == "knowledge integration"


def test_tension_focus_keeps_score_components_and_competition_selection_typed():
    workspace = GlobalWorkspace()
    competition = WorkspaceCompetition(global_workspace=workspace)

    first = competition.compete(
        goals=[], thoughts=[], tensions={"goal_pressure": 0.73},
        pressure={"identity_stress": 0.0}, context={},
    )
    first_winner = first["winner"]
    assert first_winner["score_components"] == {
        "base_signal": {"name": "tension", "value": 0.73},
        "modifiers": [{"name": "identity_boost", "value": 0.0}],
        "uncapped_score": 0.73,
        "score_cap": 1.0,
        "score_before_persistence": 0.73,
        "persistence": {"applied": False, "multiplier": 1.0, "cycle": 0, "limit": 3},
        "final_score": 0.73,
    }
    assert first_winner["selection_evidence"] == {
        "policy": "maximum_candidate_score",
        "winner_score": 0.73,
        "runner_up_score": None,
        "winning_margin": 1.0,
        "candidate_count": 1,
    }
    published = workspace.get_state().active_hypotheses[0]
    assert published["score_components"] == first_winner["score_components"]
    assert published["selection_evidence"] == first_winner["selection_evidence"]

    second = competition.compete(
        goals=[], thoughts=[], tensions={"goal_pressure": 0.73},
        pressure={"identity_stress": 0.0}, context={},
    )
    components = second["winner"]["score_components"]
    assert components["persistence"] == {
        "applied": True, "multiplier": 1.15, "cycle": 1, "limit": 3,
    }
    assert components["final_score"] == 0.73 * 1.15


def test_thought_focus_publishes_all_score_inputs_without_flattening_them():
    result = WorkspaceCompetition().compete(
        goals=[],
        thoughts=[{
            "id": "thought-gap", "priority": 0.79,
            "actionability": 0.5, "content": "gap",
        }],
        tensions={}, pressure={"curiosity_drive": 0.48}, context={},
    )
    candidate = result["winner"]
    components = candidate["score_components"]
    assert components["base_signal"] == {"name": "priority", "value": 0.79}
    assert {item["name"] for item in components["modifiers"]} == {
        "curiosity_boost", "actionability_boost", "attention_boost",
    }
    assert components["modifiers"][0]["value"] == 0.12
    assert components["pre_penalty_score"] == sum(
        [components["base_signal"]["value"]]
        + [item["value"] for item in components["modifiers"]]
    )
    assert components["unscaled_score"] == (
        components["pre_penalty_score"]
        - components["stagnation_penalty"]
        + components["tie_break_noise"]
    )
    assert candidate["score"] == min(
        components["score_cap"],
        components["unscaled_score"] * components["score_scale"],
    )
    assert components["final_score"] == candidate["score"]


def test_focus_provenance_survives_more_than_the_bounded_activity_log():
    workspace = GlobalWorkspace()
    workspace.update_state("workspace_competition", focus="social_drive")
    focus_timestamp = workspace.get_state().field_provenance["focus"]["timestamp"]

    for index in range(75):
        workspace.update_state("high_frequency_module", confidence=index / 100)

    snapshot = workspace.get_state().to_dict()
    # The public snapshot intentionally trims this diagnostic log to ten rows;
    # either way, the older focus writer is no longer available there.
    assert len(snapshot["updated_by"]) == 10
    assert all("focus" not in item["fields"] for item in snapshot["updated_by"])
    assert snapshot["field_provenance"]["focus"] == {
        "source": "workspace_competition",
        "timestamp": focus_timestamp,
    }
    assert _workspace_focus_state_provenance(snapshot, now=focus_timestamp + 2) == {
        "state_focus_source": "workspace_competition",
        "state_focus_updated_at": focus_timestamp,
        "state_focus_age_seconds": 2.0,
    }


def test_workspace_sync_preserves_context_from_independent_modules():
    workspace = GlobalWorkspace()
    organism = SimpleNamespace(
        world_model=SimpleNamespace(
            summary=lambda: {"source": "real_sensor", "objects": ["chair"]}
        ),
        narrative_identity=None,
        ai_system=SimpleNamespace(goal_engine=None),
        skill_registry=None,
    )
    internal_loop = SimpleNamespace(
        _counterfactual_sim=None,
        _consequence_model=None,
        _introspective_observer=SimpleNamespace(
            status=lambda: {"state": "reflecting"}
        ),
    )

    sync_workspace_state(workspace, organism=organism, internal_loop=internal_loop)

    state = workspace.get_state()
    assert state.context["world_model"] == {
        "source": "real_sensor",
        "objects": ["chair"],
    }
    assert state.context["introspection"] == {"state": "reflecting"}
    assert [entry["source"] for entry in state.updated_by] == [
        "world_model",
        "introspective_observer",
    ]


def test_global_workspace_focus_alone_is_included_in_prompt_fragment():
    state = GlobalWorkspace().get_state()
    state.focus = "cognitive harness audit"
    state.active_hypotheses = []
    state.executive_policy = {}

    fragment = _global_workspace_prompt_fragment(state)

    assert fragment.startswith("[Global workspace] focus: cognitive harness audit")
    assert "0 independent uncertainty source records" in fragment


def test_global_workspace_prompt_omits_empty_state():
    fragment = _global_workspace_prompt_fragment(GlobalWorkspace().get_state())
    assert "0 independent uncertainty source records" in fragment


def test_published_winner_overrides_lagging_workspace_snapshot_focus():
    state = GlobalWorkspace().get_state()

    fragment = _global_workspace_prompt_fragment(
        state, published_focus="selected cognitive goal",
    )

    assert fragment.startswith("[Global workspace] focus: selected cognitive goal")


def test_workspace_prompt_focus_requires_a_fresh_cycle_stamped_winner():
    organism = SimpleNamespace(
        _v32_workspace_winner={
            "type": "goal", "topic": "current goal", "score": 0.8,
        },
        _v32_workspace_winner_cycle=8,
        _loop=SimpleNamespace(_slow_cycle_count=9),
    )

    assert _workspace_focus_prompt_freshness(organism) == (
        True, "winner_fresh", 1,
    )

    organism._loop._slow_cycle_count = 10
    assert _workspace_focus_prompt_freshness(organism) == (
        False, "winner_stale", 2,
    )


def test_workspace_prompt_focus_suppresses_unstamped_and_explicit_empty_winners():
    unstamped = SimpleNamespace(
        _v32_workspace_winner={"type": "goal", "topic": "old goal"},
        _loop=SimpleNamespace(_slow_cycle_count=5),
    )
    assert _workspace_focus_prompt_freshness(unstamped) == (
        False, "winner_cycle_provenance_missing", None,
    )

    empty = SimpleNamespace(
        _v32_workspace_winner={"type": "no_winner", "topic": ""},
        _v32_workspace_winner_cycle=5,
        _loop=SimpleNamespace(_slow_cycle_count=5),
    )
    assert _workspace_focus_prompt_freshness(empty) == (
        False, "explicit_no_winner", None,
    )


def test_workspace_prompt_focus_accepts_fresh_attributed_snapshot_without_winner():
    workspace = GlobalWorkspace()
    workspace.update_state("workspace_competition", focus="current workspace topic")
    organism = SimpleNamespace(workspace=workspace)

    assert _workspace_focus_prompt_freshness(organism) == (
        True, "snapshot_focus_fresh", None,
    )


def test_suppressing_stale_focus_keeps_independent_workspace_context_available():
    state = GlobalWorkspace().get_state()
    state.focus = "stale internal goal"
    state.context_by_source = {
        "introspective_observer": {"introspection": {"state": "reflecting"}},
    }

    fragment = _global_workspace_prompt_fragment(state, include_focus=False)

    assert "stale internal goal" not in fragment
    assert "introspective_observer" in fragment
    assert "reflecting" in fragment


def test_workspace_context_projection_keeps_fresh_fields_and_reports_stale_siblings():
    snapshot = {
        "context_by_source": {
            "world_model": {
                "objects": ["chair"],
                "old_summary": "last known scene",
                "legacy_unstamped": "cannot claim current",
            },
        },
        "context_field_provenance_by_source": {
            "world_model": {
                "objects": 970.0,
                "old_summary": 600.0,
            },
        },
    }

    fresh, suppressed = _workspace_prompt_context_projection(
        snapshot, now=1000.0, max_age_seconds=300.0,
    )

    assert fresh == {"world_model": {"objects": ["chair"]}}
    assert suppressed == [
        {
            "source": "world_model", "field": "legacy_unstamped",
            "reason": "missing_timestamp", "age_seconds": None,
        },
        {
            "source": "world_model", "field": "old_summary",
            "reason": "stale", "age_seconds": 400.0,
        },
    ]
    fragment = _global_workspace_prompt_fragment(
        SimpleNamespace(uncertainty_sources=[]),
        include_focus=False,
        context_by_source=fresh,
    )
    assert "chair" in fragment
    assert "last known scene" not in fragment
    assert "cannot claim current" not in fragment
