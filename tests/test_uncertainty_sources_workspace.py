import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import cognition.intention_reasoner as intention_reasoner_module

from cognition.global_workspace import GlobalWorkspace
from cognition.semantic_extractor import SemanticExtractor
from cognition.intention_reasoner import IntentionReasoner
from cognition.cognitive_organism import (
    _global_workspace_uncertainty_fragment,
    _global_workspace_prompt_fragment,
    _workspace_context_contribution_receipt,
    _workspace_state_for_prompt,
    _compress_workspace_source_refs,
    _common_workspace_text_prefix,
)
from cognition.persona_bridge import (
    _render_global_workspace_snapshot,
    _workspace_prompt_uncertainty_receipt,
    _should_include_workspace_uncertainty_context,
)
from cognition.turn_context_evidence import audit_safe_turn_summary
from cognition.prompt_context_budget import CATEGORY_BUDGETS, PromptContextBudget
from core.cognitive_event_bus import (
    CognitiveEventBus,
    CONTRADICTION_DETECTED,
    SURPRISE_DETECTED,
    wire_cognitive_bus,
)


class _Memory:
    def upsert_concept(self, *_args, **_kwargs):
        return 1

    def record_observation(self, *_args, **_kwargs):
        return True

    def upsert_relation(self, *_args, **_kwargs):
        return True


def test_global_workspace_keeps_independent_uncertainty_sources_and_resolves_one():
    workspace = GlobalWorkspace()
    user = workspace.record_uncertainty(
        source_type="user_exchange:competing_explanations",
        source_module="semantic_extractor",
        source_ref="turn-1",
        turn_id="turn-1",
        question="Which explanation accounts for the mismatch?",
        evidence="I am unsure which explanation is right.",
        salience=0.7,
    )
    prediction = workspace.record_uncertainty(
        source_type="prediction_error",
        source_module="predictive_mind",
        source_ref="event-1",
        question="Why did the prediction differ?",
        evidence="observed outcome differed",
        salience=0.8,
    )

    assert user["recorded"] and prediction["recorded"]
    assert workspace.get_state().uncertainty == 0.8
    assert workspace.resolve_uncertainty(user["uncertainty_id"], "evidence-1")["resolved"]
    state = workspace.get_state()
    assert len(state.uncertainty_sources) == 2
    statuses = {item["source_type"]: item["status"] for item in state.uncertainty_sources}
    assert statuses == {
        "user_exchange:competing_explanations": "resolved",
        "prediction_error": "open",
    }
    assert state.uncertainty == 0.8


def test_resolution_without_receipt_reference_keeps_source_open_and_persisted(tmp_path):
    ledger_path = tmp_path / "workspace.json"
    workspace = GlobalWorkspace(uncertainty_path=ledger_path)
    source = workspace.record_uncertainty(
        source_type="user_exchange:open_question",
        source_module="semantic_extractor",
        source_ref="turn-no-resolution-receipt",
        turn_id="turn-no-resolution-receipt",
        question="Which explanation is supported by evidence?",
        evidence="The user explicitly reports uncertainty.",
        salience=0.7,
    )

    result = workspace.resolve_uncertainty(source["uncertainty_id"], "  ")

    assert result == {
        "status": "rejected_missing_resolution_ref",
        "resolved": False,
        "uncertainty_id": source["uncertainty_id"],
    }
    current = workspace.get_state().uncertainty_sources[0]
    persisted = json.loads(ledger_path.read_text(encoding="utf-8"))["uncertainty_sources"][0]
    assert current["status"] == "open"
    assert persisted["status"] == "open"
    assert "resolution_ref" not in current
    assert "resolution_ref" not in persisted


def test_reasoning_episode_and_outcome_keep_workspace_uncertainty_lineage(tmp_path):
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "workspace.json")
    organism = SimpleNamespace(workspace=workspace, _loop=None)
    reasoner = IntentionReasoner(
        organism, path=str(tmp_path / "reasoning.json"),
    )
    goal = SimpleNamespace(
        id="goal-lineage", topic="compare unresolved explanations",
        origin="user_exchange", priority=0.7,
        source_turn_id="turn-source-1", source_cycle_id=12,
    )

    episode = reasoner.deliberate(
        goal, ["memory_recall", "self_question"], planning_cycle_id=33,
    )
    records = workspace.get_state().uncertainty_sources
    ids = {item["uncertainty_id"] for item in records}
    assert len(records) == len(episode.uncertainties)
    assert {item["uncertainty_id"] for item in episode.uncertainty_sources} == ids
    assert all(item["status"] == "recorded" for item in episode.uncertainty_sources)
    assert all(item["persistence_status"] == "persisted" for item in episode.uncertainty_sources)
    assert all(item["status"] == "open" for item in records)
    assert all(item["turn_id"] == "turn-source-1" for item in records)
    assert all(item["cycle_id"] == 33 for item in records)
    assert episode.planning_cycle_id == 33
    assert episode.goal_source_cycle_id == 12
    assert episode.source_turn_id == "turn-source-1"
    assert episode.operation_selection["planning_cycle_id"] == 33
    assert episode.operation_selection["goal_source_cycle_id"] == 12

    reasoner.record_outcome(
        episode.id, "memory_recall", True, "execution finished; effect unmeasured",
        execution_id="exec-lineage-1", cycle_id=13,
        output_ref="recall-output-1", consumed_output_ref="question-input-1",
    )
    reasoner.record_outcome(
        episode.id, "user_question", False, "topic on cooldown",
        execution_id="exec-lineage-2", cycle_id=14,
    )
    reasoner.update_decision(
        episode.id,
        "user_question failed once; retry remains pending",
        [*episode.uncertainties, "user_question has failed once and remains pending retry"],
        "outcome_unverified",
        execution_id="exec-lineage-2", cycle_id=14,
    )
    reloaded = IntentionReasoner(organism, path=str(tmp_path / "reasoning.json"))
    restored = reloaded.get(episode.id)
    outcome = restored.outcomes[0]
    assert set(outcome["uncertainty_ids"]) == ids
    assert outcome["execution_id"] == "exec-lineage-1"
    assert outcome["cycle_id"] == 13
    assert outcome["output_ref"] == "recall-output-1"
    assert outcome["consumed_output_ref"] == "question-input-1"
    failed_outcome = restored.outcomes[-1]
    assert len(failed_outcome["uncertainty_ids"]) == len(ids) + 1
    updated_records = workspace.get_state().uncertainty_sources
    new_record = next(
        item for item in updated_records
        if item["evidence"] == "user_question has failed once and remains pending retry"
    )
    assert new_record["cycle_id"] == 14
    assert new_record["source_ref"].startswith(f"{episode.id}:decision:exec-lineage-2:")
    assert new_record["uncertainty_id"] in failed_outcome["uncertainty_ids"]
    assert all(item["status"] == "open" for item in updated_records)
    assert any(item.get("claim") == new_record["evidence"] for item in restored.uncertainty_sources)
    reasoner.update_decision(
        episode.id,
        "user_question failed once; retry remains pending",
        [*episode.uncertainties, "user_question has failed once and remains pending retry"],
        "outcome_unverified",
        execution_id="exec-lineage-2", cycle_id=14,
    )
    assert len(workspace.get_state().uncertainty_sources) == len(updated_records)


def test_reasoner_uses_live_internal_cycle_without_fabricating_user_turn(tmp_path):
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "workspace.json")
    loop = SimpleNamespace(_slow_cycle_count=71)
    organism = SimpleNamespace(workspace=workspace, _loop=loop)
    reasoner = IntentionReasoner(organism, path=str(tmp_path / "reasoning.json"))
    goal = SimpleNamespace(
        id="goal-autonomous", topic="compare unresolved explanations",
        origin="resolve_uncertainty", priority=0.7,
        source_turn_id="", source_cycle_id=12,
    )

    episode = reasoner.deliberate(goal, ["memory_recall", "self_question"])

    assert episode.planning_cycle_id == 71
    assert episode.goal_source_cycle_id == 12
    assert episode.source_turn_id == ""
    assert episode.uncertainty_sources
    assert all(
        record["cycle_id"] == 71 and record["turn_id"] is None
        for record in workspace.get_state().uncertainty_sources
    )


def test_reasoner_does_not_mislabel_goal_origin_as_deliberation_cycle(tmp_path):
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "workspace.json")
    organism = SimpleNamespace(workspace=workspace, _loop=None)
    reasoner = IntentionReasoner(organism, path=str(tmp_path / "reasoning.json"))
    goal = SimpleNamespace(
        id="goal-no-runtime-cycle", topic="compare unresolved explanations",
        origin="resolve_uncertainty", priority=0.7,
        source_turn_id="turn-origin", source_cycle_id=12,
    )

    episode = reasoner.deliberate(goal, ["memory_recall", "self_question"])

    assert episode.planning_cycle_id is None
    assert episode.goal_source_cycle_id == 12
    assert all(
        record["cycle_id"] is None and record["turn_id"] == "turn-origin"
        for record in workspace.get_state().uncertainty_sources
    )


def test_pruned_reasoning_episodes_remain_retrievable_with_uncertainty_provenance(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(intention_reasoner_module, "MAX_EPISODES", 2)
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "workspace.json")
    organism = SimpleNamespace(workspace=workspace, _loop=None)
    episode_path = tmp_path / "reasoning.json"
    reasoner = IntentionReasoner(organism, path=str(episode_path))
    episodes = []

    for index in range(3):
        episode = reasoner.deliberate(
            SimpleNamespace(
                id=f"goal-{index}", topic=f"retain source lineage {index}",
                origin="user_exchange", priority=0.6,
            ),
            ["memory_recall"],
        )
        episodes.append(episode)
        with reasoner._lock:
            episode.updated_at = float(index + 1)
            reasoner._save_locked()

    active = json.loads(episode_path.read_text(encoding="utf-8"))["episodes"]
    archive_path = tmp_path / "reasoning_archive.jsonl"
    assert len(active) == 2
    assert archive_path.is_file()
    archive_entries = [
        json.loads(line)
        for line in archive_path.read_text(encoding="utf-8").splitlines()
    ]
    archived = next(item for item in archive_entries if item["episode_id"] == episodes[0].id)
    assert archived["episode"]["uncertainty_sources"]

    restarted = IntentionReasoner(organism, path=str(episode_path))
    recovered = restarted.get_archived(episodes[0].id)
    assert recovered is not None
    assert recovered.id == episodes[0].id
    assert recovered.uncertainty_sources == episodes[0].uncertainty_sources
    refs = {item["source_ref"] for item in workspace.get_state().uncertainty_sources}
    assert all(item["source_ref"] in refs for item in recovered.uncertainty_sources)
    assert len([
        item for item in archive_entries if item["episode_id"] == episodes[0].id
    ]) == 1


def test_workspace_uncertainty_prompt_scope_uses_semantic_intents_and_excludes_peers():
    assert not _should_include_workspace_uncertainty_context(
        uncertainty_query=False, workspace_state_query=False,
    )
    assert _should_include_workspace_uncertainty_context(
        uncertainty_query=True, workspace_state_query=False,
    )
    assert _should_include_workspace_uncertainty_context(
        uncertainty_query=False, workspace_state_query=True,
    )
    assert not _should_include_workspace_uncertainty_context(
        uncertainty_query=True, workspace_state_query=True, peer_name="Flux",
    )


def test_legacy_reasoning_episode_recovers_exact_uncertainty_refs(tmp_path):
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "workspace.json")
    organism = SimpleNamespace(workspace=workspace, _loop=None)
    path = tmp_path / "reasoning.json"
    reasoner = IntentionReasoner(organism, path=str(path))
    episode = reasoner.deliberate(
        SimpleNamespace(
            id="legacy-lineage", topic="retain independent evidence",
            origin="user_exchange", priority=0.5,
        ),
        ["memory_recall"],
    )

    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["episodes"][episode.id].pop("uncertainty_sources")
    path.write_text(json.dumps(payload), encoding="utf-8")
    migrated = IntentionReasoner(organism, path=str(path)).get(episode.id)

    expected = {
        item["uncertainty_id"] for item in workspace.get_state().uncertainty_sources
    }
    assert {item["uncertainty_id"] for item in migrated.uncertainty_sources} == expected
    assert all(item["source_status"] == "open" for item in migrated.uncertainty_sources)
    assert all(item["status"] == "linked_existing" for item in migrated.uncertainty_sources)
    # Provenance recovery is not a resolution operation.
    assert all(item["status"] == "open" for item in workspace.get_state().uncertainty_sources)


def test_uncertainty_sources_survive_restart_and_resolution_is_source_scoped(tmp_path):
    ledger_path = tmp_path / "workspace-uncertainties.json"
    first = GlobalWorkspace(uncertainty_path=ledger_path)
    user = first.record_uncertainty(
        source_type="user_exchange:open_question", source_module="semantic_extractor",
        source_ref="turn-user-1", turn_id="turn-user-1",
        question="Which of these sources is correct?", evidence="Two sources remain possible.",
        salience=0.7,
    )
    prediction = first.record_uncertainty(
        source_type="prediction_error", source_module="predictive_mind",
        source_ref="cycle-18", turn_id="turn-prediction-1", cycle_id=18,
        question="Why did the predicted result differ?", evidence="Observed result differed.",
        salience=0.8,
    )

    assert user["persistence_status"] == "persisted"
    assert prediction["persistence_status"] == "persisted"
    restarted = GlobalWorkspace(uncertainty_path=ledger_path)
    restored = restarted.get_state().uncertainty_sources
    assert {item["uncertainty_id"] for item in restored} == {
        user["uncertainty_id"], prediction["uncertainty_id"],
    }
    assert all(item["status"] == "open" for item in restored)
    assert {item["source_module"] for item in restored} == {
        "semantic_extractor", "predictive_mind",
    }

    resolution = restarted.resolve_uncertainty(
        user["uncertainty_id"], "resolution:turn-review",
    )
    assert resolution["resolved"] is True
    assert resolution["persistence_status"] == "persisted"
    after_restart = GlobalWorkspace(uncertainty_path=ledger_path).get_state()
    status_by_id = {item["uncertainty_id"]: item["status"] for item in after_restart.uncertainty_sources}
    assert status_by_id == {
        user["uncertainty_id"]: "resolved",
        prediction["uncertainty_id"]: "open",
    }


def test_workspace_does_not_resolve_source_when_ledger_write_fails():
    workspace = GlobalWorkspace()
    source = workspace.record_uncertainty(
        source_type="user_exchange:open_question", source_module="semantic_extractor",
        source_ref="turn-user-2", turn_id="turn-user-2",
        question="Which source remains open?", salience=0.6,
    )
    workspace._uncertainty_path = Path("unused-ledger.json")
    workspace._persist_uncertainty_sources_locked = lambda: "persistence_failed"

    resolution = workspace.resolve_uncertainty(source["uncertainty_id"], "resolution-attempt")

    assert resolution["status"] == "persistence_failed"
    assert resolution["resolved"] is False
    assert workspace.get_state().uncertainty_sources[0]["status"] == "open"


def test_semantic_extractor_records_user_uncertainty_only_with_verbatim_evidence():
    user_text = "Je ne suis pas certain que l'index mémoire restitue la bonne source."
    parsed = {
        "turn_kind": "topic",
        "goal_signal": "none",
        "goal_signal_evidence": "",
        "uncertainty_signal": {
            "present": True,
            "issue": "Whether memory retrieval returned the correct source",
            "evidence": "Je ne suis pas certain que l'index mémoire restitue la bonne source.",
            "kind": "user_stated_doubt",
            "salience": 0.76,
        },
        "concepts": [{"name": "index mémoire", "evidence": "index mémoire"}],
        "relations": [],
        "profile_claims": [],
        "dominant_topic": "index mémoire",
        "cognitive_load": 0.2,
    }
    workspace = GlobalWorkspace()
    extractor = SemanticExtractor(_Memory(), llm_fn=lambda _prompt: json.dumps(parsed))

    receipt = extractor._extract(
        user_text, "", None, workspace,
        observation_role="user_topic", turn_id="turn-user-uncertainty", cycle_id=44,
    )

    assert receipt["uncertainty_source_receipt"]["recorded"] is True
    record = workspace.get_state().uncertainty_sources[0]
    assert record["turn_id"] == "turn-user-uncertainty"
    assert record["cycle_id"] == 44
    assert receipt["cycle_id"] == 44
    assert record["source_type"] == "user_exchange:user_stated_doubt"
    assert record["evidence"] in user_text

    parsed["uncertainty_signal"]["evidence"] = "assistant invented evidence"
    ungrounded = SemanticExtractor._ground_uncertainty_signal(
        parsed["uncertainty_signal"], user_text,
    )
    assert ungrounded == {}


def test_retrieval_hint_does_not_suppress_semantically_routed_user_uncertainty():
    user_text = "Je ne sais pas quelle source est correcte; plusieurs restent possibles."
    parsed = {
        "turn_kind": "topic",
        "goal_signal": "none",
        "goal_signal_evidence": "",
        "uncertainty_signal": {
            "present": True,
            "issue": "Which of the possible sources is correct",
            "evidence": user_text,
            "kind": "user_stated_doubt",
            "salience": 0.72,
        },
        "concepts": [],
        "relations": [],
        "profile_claims": [],
        "dominant_topic": "",
        "cognitive_load": 0.2,
    }
    workspace = GlobalWorkspace()
    extractor = SemanticExtractor(_Memory(), llm_fn=lambda _prompt: json.dumps(parsed))

    receipt = extractor._extract(
        user_text, "", None, workspace, observation_role="user_topic",
        turn_id="turn-retrieval-uncertainty", turn_kind_hint="retrieval",
        uncertainty_candidate=True,
    )

    assert receipt["turn_kind"] == "retrieval"
    assert receipt["classification_source"] == (
        "upstream_turn_contract_plus_uncertainty_extraction"
    )
    assert receipt["learning_status"] == "skipped_non_topic_turn"
    assert receipt["workspace_status"] == "uncertainty_recorded"
    assert receipt["uncertainty_source_receipt"]["recorded"] is True
    assert workspace.get_state().uncertainty_sources[0]["turn_id"] == (
        "turn-retrieval-uncertainty"
    )


def test_semantic_extractor_async_queue_preserves_source_cycle_id():
    user_text = "I remain uncertain which explanation matches the evidence."
    parsed = {
        "turn_kind": "topic", "goal_signal": "none", "goal_signal_evidence": "",
        "uncertainty_signal": {
            "present": True, "issue": "Which explanation matches the evidence",
            "evidence": user_text, "kind": "user_stated_doubt", "salience": 0.7,
        },
        "concepts": [], "relations": [], "profile_claims": [],
        "dominant_topic": "", "cognitive_load": 0.2,
    }
    workspace = GlobalWorkspace()
    extractor = SemanticExtractor(_Memory(), llm_fn=lambda _prompt: json.dumps(parsed))

    receipt = extractor.extract_async(
        user_text, "", workspace=workspace, turn_id="turn-async-uncertainty",
        cycle_id=76,
    ).result(timeout=5)

    assert receipt["status"] == "completed"
    assert receipt["cycle_id"] == 76
    source = workspace.get_state().uncertainty_sources[0]
    assert source["turn_id"] == "turn-async-uncertainty"
    assert source["cycle_id"] == 76


def test_peer_turn_never_becomes_user_uncertainty_source():
    workspace = GlobalWorkspace()
    extractor = SemanticExtractor(
        _Memory(), llm_fn=lambda _prompt: (_ for _ in ()).throw(
            AssertionError("peer turn should not trigger user uncertainty extraction")
        ),
    )

    receipt = extractor._extract(
        "uncertainty-like peer input", "", None, workspace,
        observation_role="peer_topic", turn_id="peer-turn",
        turn_kind_hint="retrieval", uncertainty_candidate=True,
    )

    assert receipt["classification_source"] == "upstream_turn_contract"
    assert receipt["uncertainty_source_receipt"]["status"] == "not_candidate"
    assert workspace.get_state().uncertainty_sources == []


def test_event_bus_routes_conflict_and_prediction_error_as_distinct_sources():
    workspace = GlobalWorkspace()
    bus = CognitiveEventBus()
    wire_cognitive_bus(SimpleNamespace(workspace=workspace), bus)
    conflict, _ = bus.emit_with_receipt(
        CONTRADICTION_DETECTED,
        {"topic": "belief", "claimed_belief": "claim A", "actual_behavior": "evidence B",
         "contradiction_id": "contradiction-1", "turn_id": "turn-2", "cycle_id": 45,
         "pressure": 0.6},
        source="belief_reviser",
    )
    surprise, _ = bus.emit_with_receipt(
        SURPRISE_DETECTED,
        {"domain": "retrieval", "error_level": 0.4, "turn_id": "turn-3", "cycle_id": 12,
         "evidence": "expected X, observed Y"},
        source="predictive_mind",
    )

    assert conflict.payload["uncertainty_workspace_receipt"]["recorded"] is True
    conflict_source = workspace.get_state().uncertainty_sources[0]
    assert conflict_source["cycle_id"] == 45
    assert surprise.payload["uncertainty_workspace_receipt"]["recorded"] is True
    records = workspace.get_state().uncertainty_sources
    assert {item["source_type"] for item in records} == {
        "belief_conflict", "prediction_error",
    }
    assert {item["source_module"] for item in records} == {
        "belief_reviser", "predictive_mind",
    }
    assert {item["turn_id"] for item in records if item["turn_id"]} == {"turn-2", "turn-3"}
    assert [item["cycle_id"] for item in records if item["cycle_id"]] == [45, 12]


def test_workspace_prompt_surfaces_open_uncertainty_without_flattening_source():
    state = GlobalWorkspace().get_state()
    state.uncertainty_sources = [
        {"status": "open", "source_type": "user_exchange:open_question",
         "source_module": "semantic_extractor", "source_ref": "turn-3",
         "question": "Which source supports this claim?", "salience": 0.7},
        {"status": "open", "source_type": "belief_conflict",
         "source_module": "belief_reviser", "source_ref": "contradiction-4",
         "question": "Do these beliefs conflict?", "salience": 0.8},
        {"status": "open", "source_type": "prediction_error",
         "source_module": "predictive_mind", "source_ref": "event-5",
         "question": "Why did the observed outcome differ?", "salience": 0.6},
        {"status": "open", "source_type": "decision_reasoning_limit",
         "source_module": "intention_reasoner", "source_ref": "episode-6",
         "question": "Which action is feasible?", "salience": 0.5},
        {"status": "open", "source_type": "user_exchange:clarification",
         "source_module": "semantic_extractor", "source_ref": "turn-7",
         "question": "Which of the cited origins is still unverified?", "salience": 0.9},
    ]

    fragment = _global_workspace_prompt_fragment(state)

    assert "user_exchange:open_question" in fragment
    assert "belief_conflict" in fragment
    assert "prediction_error" in fragment and "decision_reasoning_limit" in fragment
    assert "user_exchange:clarification" in fragment
    assert all(ref in fragment for ref in (
        "turn-3", "contradiction-4", "event-5", "episode-6", "turn-7",
    ))
    assert "5 records, 5 questions, 5 origins" in fragment
    assert "user_exchange:open_question/semantic_extractor" in fragment
    assert "preserve refs and keep all sources open" in fragment


def test_workspace_prompt_explicitly_reports_zero_open_uncertainty_sources():
    workspace = GlobalWorkspace()
    state = workspace.get_state()
    fragment = _global_workspace_uncertainty_fragment(state)
    full_prompt = _global_workspace_prompt_fragment(state)
    organism = SimpleNamespace(workspace=workspace)
    receipt = _workspace_prompt_uncertainty_receipt(organism, full_prompt)

    assert "0 independent uncertainty source records" in fragment
    assert "do not invent an internal source" in fragment
    assert "do not invent an internal source" in fragment
    assert "state that no open source is registered" in fragment
    assert "[Open uncertainty synthesis]" in full_prompt
    assert receipt["open_uncertainty_source_count"] == 0
    assert receipt["uncertainty_synthesis_included"] is True
    assert receipt["uncertainty_source_refs"] == []
    assert receipt["uncertainty_source_fingerprint"] == ""


def test_workspace_prompt_reinjects_source_scoped_investigation_for_later_turns(tmp_path):
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    source = workspace.record_uncertainty(
        source_type="user_exchange:clarification",
        source_module="semantic_extractor",
        source_ref="turn-question-9",
        turn_id="turn-question-9",
        cycle_id=44,
        question="Which observation supports the current estimate?",
        evidence="The answer needs a source-addressed observation.",
        salience=0.9,
    )
    attempt = workspace.record_uncertainty_investigation(
        source["uncertainty_id"], {
            "attempt_id": "resolution:turn-9-attempt-1",
            "outcome": "candidate_resolution",
            "confidence": 0.82,
            "evidence_refs": ["memory:observation-12"],
            "supporting_evidence_refs": ["memory:observation-12"],
            "conclusion": "The estimate is supported by the observation recorded for this turn.",
            "slow_cycle": 47,
        },
    )
    assert attempt["recorded"] is True

    state = workspace.get_state()
    prompt = _global_workspace_uncertainty_fragment(state)
    prompt_receipt = _workspace_prompt_uncertainty_receipt(
        SimpleNamespace(workspace=workspace), prompt,
    )
    safe_receipt = audit_safe_turn_summary({
        "type": "global_workspace_prompt_receipt", **prompt_receipt,
    })

    assert len(prompt) <= 936
    assert source["uncertainty_id"] in prompt
    assert "resolution:turn-9-attempt-1" in prompt
    assert "candidate_resolution" in prompt
    assert "candidate only, source remains open" in prompt
    assert "memory:observation-12" in prompt
    assert state.uncertainty_sources[0]["status"] == "open"
    assert prompt_receipt["uncertainty_investigations_included"] is True
    assert prompt_receipt["uncertainty_investigation_source_ids"] == [source["uncertainty_id"]]
    assert prompt_receipt["uncertainty_investigation_attempt_ids"] == ["resolution:turn-9-attempt-1"]
    assert len(prompt_receipt["uncertainty_investigation_fingerprint"]) == 64
    assert safe_receipt["uncertainty_investigation_attempt_ids"] == ["resolution:turn-9-attempt-1"]
    assert safe_receipt["uncertainty_investigation_fingerprint"] == prompt_receipt["uncertainty_investigation_fingerprint"]


def test_global_workspace_snapshot_reports_recent_attempt_without_resolving_source(tmp_path):
    workspace = GlobalWorkspace(uncertainty_path=tmp_path / "ledger.json")
    source = workspace.record_uncertainty(
        source_type="user_exchange:doubt", source_module="semantic_extractor",
        source_ref="turn-snapshot-5", turn_id="turn-snapshot-5",
        question="Which source remains unverified?", salience=0.8,
    )
    workspace.record_uncertainty_investigation(source["uncertainty_id"], {
        "attempt_id": "resolution:snapshot-attempt-5",
        "outcome": "insufficient",
        "confidence": 0.2,
        "evidence_refs": ["memory:candidate-5"],
        "conclusion": "The candidate does not yet settle the question.",
        "slow_cycle": 52,
    })

    snapshot = workspace.audit_snapshot()
    attempts = snapshot["uncertainty_ledger"]["latest_investigations"]
    rendered = _render_global_workspace_snapshot(snapshot, french=False)
    snapshot_receipt = audit_safe_turn_summary({
        "type": "global_workspace_state_snapshot_receipt",
        "capture_status": "captured",
        "uncertainty_investigations_included": True,
        "uncertainty_investigation_source_ids": [item["uncertainty_id"] for item in attempts],
        "uncertainty_investigation_attempt_ids": [item["attempt_id"] for item in attempts],
        "uncertainty_investigation_outcomes": [item["outcome"] for item in attempts],
        "uncertainty_investigation_fingerprint": "a" * 64,
    })

    assert attempts[0]["uncertainty_id"] == source["uncertainty_id"]
    assert attempts[0]["attempt_id"] == "resolution:snapshot-attempt-5"
    assert attempts[0]["resolution_status"] == "candidate_unverified_source_open"
    assert "resolution:snapshot-attempt-5" in rendered
    assert "unverified candidates; sources remain open" in rendered
    assert snapshot_receipt["uncertainty_investigations_included"] is True
    assert snapshot_receipt["uncertainty_investigation_source_ids"] == [source["uncertainty_id"]]
    assert snapshot_receipt["uncertainty_investigation_attempt_ids"] == ["resolution:snapshot-attempt-5"]
    assert snapshot_receipt["uncertainty_investigation_outcomes"] == ["insufficient"]
    assert snapshot_receipt["uncertainty_investigation_fingerprint"] == "a" * 64
    assert snapshot["uncertainty_ledger"]["open_count"] == 1
    assert workspace.get_state().uncertainty_sources[0]["status"] == "open"


def test_large_workspace_uncertainty_receipt_hashes_full_snapshot_with_bounded_refs():
    workspace = GlobalWorkspace()
    for index in range(1181):
        workspace.record_uncertainty(
            source_type=(
                "decision_reasoning_limit" if index < 1146 else "user_exchange:doubt"
            ),
            source_module=("intention_reasoner" if index < 1146 else "semantic_extractor"),
            source_ref=f"source-episode-{index}",
            turn_id=f"turn-{index}" if index >= 1146 else "",
            cycle_id=index,
            question=f"Open question {index}",
            evidence="independently retained evidence",
            salience=0.6,
        )

    prompt = _global_workspace_uncertainty_fragment(workspace.get_state())
    receipt = _workspace_prompt_uncertainty_receipt(
        SimpleNamespace(workspace=workspace), prompt,
    )
    safe = audit_safe_turn_summary({
        "type": "global_workspace_prompt_receipt", **receipt,
    })
    records = workspace.get_state().uncertainty_sources
    canonical = sorted(
        (
            item["uncertainty_id"], item["source_ref"], item["source_module"],
            item["source_type"], item["turn_id"] or "",
        )
        for item in records if item["status"] == "open"
    )
    expected_fingerprint = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    assert receipt["open_uncertainty_source_count"] == 1181
    assert receipt["uncertainty_synthesis_included"] is True
    assert len(receipt["uncertainty_source_refs"]) == 64
    assert receipt["uncertainty_source_refs_truncated"] is True
    assert receipt["uncertainty_source_fingerprint"] == expected_fingerprint
    assert safe["uncertainty_source_fingerprint"] == expected_fingerprint
    assert safe["uncertainty_source_refs_truncated"] is True
    assert len(safe["uncertainty_source_refs"]) == 64
    assert len(workspace.get_state().uncertainty_sources) == 1181
    assert all(item["status"] == "open" for item in workspace.get_state().uncertainty_sources)


def test_workspace_uncertainty_receipt_omits_refs_when_not_included_in_prompt():
    workspace = GlobalWorkspace()
    source = workspace.record_uncertainty(
        source_type="user_exchange:doubt", source_module="semantic_extractor",
        source_ref="source-hidden-from-this-turn", turn_id="turn-hidden",
        question="Which interpretation is right?", evidence="two plausible readings",
    )
    receipt = _workspace_prompt_uncertainty_receipt(
        SimpleNamespace(workspace=workspace), "ordinary chat context",
    )

    assert receipt["open_uncertainty_source_count"] == 1
    assert receipt["uncertainty_synthesis_included"] is False
    assert receipt["uncertainty_source_refs"] == []
    assert receipt["uncertainty_source_refs_truncated"] is False
    assert receipt["uncertainty_source_fingerprint"] == ""
    assert source["uncertainty_id"] in {
        item["uncertainty_id"] for item in workspace.get_state().uncertainty_sources
    }


def test_workspace_prompt_exposes_context_contributions_with_each_origin():
    workspace = GlobalWorkspace()
    workspace.update_state("vision", context={"nearest_object": {"label": "chair"}})
    workspace.update_state("radar", context={"nearest_object": {"range_m": 1.8}})

    fragment = _global_workspace_prompt_fragment(workspace.get_state())

    assert "Workspace contributions by source" in fragment
    assert '"source":"vision"' in fragment
    assert '"source":"radar"' in fragment
    assert 'label=\\"chair\\"' in fragment
    assert "range_m=1.8" in fragment
    receipt = _workspace_prompt_uncertainty_receipt(
        SimpleNamespace(workspace=workspace), fragment,
    )
    assert receipt["context_source_names"] == ["radar", "vision"]
    assert receipt["context_source_fields"] == {
        "radar": ["nearest_object"],
        "vision": ["nearest_object"],
    }
    assert receipt["context_contributions_included"] is True
    assert receipt["context_fields_included"] is True


def test_large_workspace_context_is_compacted_but_keeps_all_sources_and_fields():
    workspace = GlobalWorkspace()
    workspace.update_state(
        "body_perception",
        context={
            "observations": [
                {"sample": f"fresh sensor record {index} " + ("x" * 180)}
                for index in range(500)
            ],
            "frame_id": "frame-current-42",
        },
    )
    workspace.update_state(
        "world_model",
        context={"nearest_object": {"label": "chair", "range_m": 1.8}},
    )
    state = workspace.get_state()
    fragment = _global_workspace_prompt_fragment(state)
    budget = PromptContextBudget(path="unused-test-workspace-context.json")
    budget.add("global_workspace_context", "global_workspace", fragment)
    assembled = budget.assemble()
    selection = budget.selection_receipt(
        "global_workspace_context", "global_workspace",
    )
    receipt = _workspace_context_contribution_receipt(
        state.context_by_source, assembled, selection, fragment,
    )

    assert len(fragment) <= 220 * 4 - 24
    assert '"source":"body_perception"' in fragment
    assert '"source":"world_model"' in fragment
    assert '"observations"' in fragment and '"frame_id"' in fragment
    assert '"nearest_object"' in fragment
    assert "list[500;" in fragment
    assert "x" * 180 not in fragment
    assert selection["selected"] is True
    assert receipt["context_contributions_included"] is True
    assert receipt["context_fields_included"] is True


def test_workspace_context_receipt_uses_the_exact_assembled_prompt_snapshot():
    source_map = {
        "vision": {"nearest_object": {"label": "chair"}},
        "radar": {"nearest_object": {"range_m": 1.8}},
    }
    expected = _global_workspace_prompt_fragment(
        SimpleNamespace(
            focus="scene", active_hypotheses=[], executive_policy={},
            context_by_source=source_map,
        ),
        include_uncertainties=False,
    )
    included = _workspace_context_contribution_receipt(
        source_map, expected,
        {"selected": True, "reason": "selected", "tokens": 25},
        expected,
    )
    omitted = _workspace_context_contribution_receipt(
        source_map, "[Global workspace] focus: vision",
        {"selected": True, "reason": "truncated", "tokens": 1},
    )

    assert included["context_contributions_included"] is True
    assert included["context_fields_included"] is True
    assert included["context_source_names"] == ["radar", "vision"]
    assert included["context_source_fields"] == {
        "radar": ["nearest_object"], "vision": ["nearest_object"],
    }
    assert omitted["status"] == "omitted_by_prompt_budget"
    assert omitted["context_contributions_included"] is False


def test_global_workspace_audit_snapshot_keeps_three_surfaces_separate():
    workspace = GlobalWorkspace()
    workspace.update_state(
        "vision",
        focus="inspect_scene",
        context={"nearest_object": {"label": "chair"}},
    )
    workspace.broadcast("radar", "person target at 1.8 m", priority=0.8)
    workspace.record_uncertainty(
        source_type="user_exchange:query_about_ongoing_state",
        source_module="dialogue",
        question="Is the person target currently confirmed?",
        uncertainty_id="uncertainty:test-state-snapshot",
    )

    snapshot = workspace.audit_snapshot(recent_limit=3)
    assert snapshot["structured_state"]["focus"] == "inspect_scene"
    assert snapshot["structured_state"]["context_source_fields"] == {
        "vision": ["nearest_object"],
    }
    assert snapshot["broadcast_buffer"]["source_names"] == ["radar"]
    assert snapshot["broadcast_buffer"]["item_count"] == 1
    assert snapshot["uncertainty_ledger"]["open_count"] == 1
    assert snapshot["uncertainty_ledger"]["records"][0]["uncertainty_id"] == (
        "uncertainty:test-state-snapshot"
    )
    prompt_receipt = _workspace_prompt_uncertainty_receipt(
        SimpleNamespace(workspace=workspace), "[Open uncertainty synthesis]"
    )
    assert snapshot["uncertainty_ledger"]["source_fingerprint"] == (
        prompt_receipt["uncertainty_source_fingerprint"]
    )

    answer = _render_global_workspace_snapshot(snapshot, french=False)
    assert "Structured contributions by source/field: vision: nearest_object" in answer
    assert "Broadcast buffer: 1/32 items; sources=radar" in answer
    assert "Uncertainty ledger: 1 open, 0 resolved" in answer
    assert "Focus is attentional selection; it does not resolve other entries." in answer

    receipt = audit_safe_turn_summary({
        "type": "global_workspace_state_snapshot_receipt",
        "capture_status": "captured",
        "focus_present": True,
        "intention_present": False,
        "context_source_names": ["vision"],
        "broadcast_item_count": 1,
        "broadcast_capacity": 32,
        "broadcast_source_names": ["radar"],
        "recent_broadcast_count": 1,
        "uncertainty_total_count": 1,
        "uncertainty_open_count": 1,
        "uncertainty_resolved_count": 0,
        "uncertainty_source_fingerprint": snapshot["uncertainty_ledger"]["source_fingerprint"],
        "snapshot_fingerprint": "a" * 64,
        "untrusted_text": "must not survive sanitization",
    })
    assert receipt["broadcast_source_names"] == ["radar"]
    assert receipt["uncertainty_source_fingerprint"] == snapshot["uncertainty_ledger"]["source_fingerprint"]
    assert "untrusted_text" not in receipt


def test_prompt_uses_current_workspace_sources_not_stale_slow_cycle_snapshot():
    workspace = GlobalWorkspace()
    record = workspace.record_uncertainty(
        source_type="user_exchange:open_question",
        source_module="semantic_extractor",
        source_ref="turn-current",
        turn_id="turn-current",
        question="Which source remains unresolved?",
        evidence="Several possible sources remain open.",
        salience=0.7,
    )
    stale_snapshot = GlobalWorkspace().get_state()
    organism = SimpleNamespace(workspace=workspace, _v32_workspace_state=stale_snapshot)

    selected = _workspace_state_for_prompt(organism)
    fragment = _global_workspace_prompt_fragment(selected)

    assert selected.uncertainty_sources[0]["uncertainty_id"] == record["uncertainty_id"]
    assert "Which source remains unresolved?" in fragment
    assert "refs=turn-current" in fragment
    assert "Several possible sources remain open." not in fragment


def test_prior_exchange_scope_omits_only_live_workspace_focus_and_keeps_source_context():
    state = SimpleNamespace(
        focus="new live focus",
        active_hypotheses=[{"name": "new live focus", "prompt_hint": "current hint"}],
        executive_policy={"urgency": 0.8},
        context_by_source={"body.sensor": {"range_status": "fresh"}},
        uncertainty_sources=[],
    )

    fragment = _global_workspace_prompt_fragment(state, include_focus=False)

    assert "new live focus" not in fragment
    assert "current hint" not in fragment
    assert "executive policy" not in fragment
    assert "[Workspace contributions by source; preserve distinct origins;" in fragment
    assert "body.sensor" in fragment
    assert "range_status" in fragment


def test_prompt_receipt_attributes_all_open_origins_from_canonical_workspace():
    workspace = GlobalWorkspace()
    user = workspace.record_uncertainty(
        source_type="user_exchange:competing_explanations",
        source_module="semantic_extractor", source_ref="turn-user", turn_id="turn-user",
        question="Which explanation accounts for the mismatch?",
        evidence="private user quote", salience=0.7,
    )
    prediction = workspace.record_uncertainty(
        source_type="prediction_error", source_module="predictive_mind",
        source_ref="cycle-12", turn_id="turn-trigger", cycle_id=12,
        question="Why did the predicted outcome differ?",
        evidence="private prediction evidence", salience=0.8,
    )
    organism = SimpleNamespace(
        workspace=workspace,
        _v32_workspace_state=GlobalWorkspace().get_state(),
    )
    state = _workspace_state_for_prompt(organism)
    prompt = _global_workspace_prompt_fragment(state)

    receipt = _workspace_prompt_uncertainty_receipt(organism, prompt)
    assert receipt["open_uncertainty_source_count"] == 2
    assert receipt["uncertainty_synthesis_included"] is True
    assert set(receipt["uncertainty_source_refs"]) == {
        user["uncertainty_id"], prediction["uncertainty_id"],
    }
    assert receipt["uncertainty_source_turn_ids"] == ["turn-trigger", "turn-user"]
    assert receipt["uncertainty_source_types"] == [
        "prediction_error", "user_exchange:competing_explanations",
    ]
    assert len(receipt["uncertainty_source_fingerprint"]) == 64
    assert receipt["uncertainty_source_refs_truncated"] is False
    assert "private user quote" not in prompt
    assert "private prediction evidence" not in prompt

    workspace.resolve_uncertainty(user["uncertainty_id"], "resolution:turn-review")
    remaining = _workspace_prompt_uncertainty_receipt(
        organism, _global_workspace_prompt_fragment(_workspace_state_for_prompt(organism)),
    )
    assert remaining["open_uncertainty_source_count"] == 1
    assert remaining["uncertainty_source_refs"] == [prediction["uncertainty_id"]]


def test_uncertainty_synthesis_has_reserved_prompt_budget_ahead_of_pressure_blocks():
    workspace = GlobalWorkspace()
    workspace.record_uncertainty(
        source_type="user_exchange:competing_explanations",
        source_module="semantic_extractor", source_ref="turn-user", turn_id="turn-user",
        question="Which explanation accounts for the mismatch?",
        evidence="private evidence", salience=0.7,
    )
    state = workspace.get_state()
    uncertainty = _global_workspace_uncertainty_fragment(state)
    budget = PromptContextBudget(path="unused-test-budget.json")
    budget.add("cognitive_pressure", "energy", "e" * 84)  # 21 estimated tokens
    budget.add("cognitive_pressure", "arbitration", "a" * 204)  # 51 tokens
    budget.add("global_workspace_context", "global_workspace", "w" * 820)  # 205 tokens
    budget.add("epistemic_context", "global_workspace_uncertainty", uncertainty)

    assembled = budget.assemble()
    uncertainty_selection = budget.selection_receipt(
        "epistemic_context", "global_workspace_uncertainty",
    )
    workspace_selection = budget.selection_receipt(
        "global_workspace_context", "global_workspace",
    )

    assert uncertainty_selection["selected"] is True
    assert uncertainty in assembled
    assert workspace_selection["selected"] is True


def test_workspace_synthesis_groups_repeated_questions_without_dropping_source_refs():
    workspace = GlobalWorkspace()
    for episode in ("episode-a", "episode-b", "episode-c"):
        for index, limitation in enumerate(("measurement missing", "priors unvalidated", "score uncalibrated")):
            workspace.record_uncertainty(
                source_type="decision_reasoning_limit",
                source_module="intention_reasoner",
                source_ref=f"{episode}:uncertainty:{index}",
                question=f"Which sequence advances {episode}?",
                evidence=limitation,
                salience=0.65,
            )
    workspace.record_uncertainty(
        source_type="user_exchange:open_question",
        source_module="semantic_extractor", source_ref="turn-user",
        turn_id="turn-user", question="What remains unresolved?", salience=0.9,
    )
    fragment = _global_workspace_uncertainty_fragment(workspace.get_state())
    budget = PromptContextBudget(path="unused-test-grouped-budget.json")
    budget.add("epistemic_context", "global_workspace_uncertainty", fragment)
    budget.assemble()
    selection = budget.selection_receipt("epistemic_context", "global_workspace_uncertainty")

    assert "10 records, 4 questions, 2 origins" in fragment
    assert "decision_reasoning_limit/intention_reasoner×9" in fragment
    assert 'shared question prefix="Which sequence advances episode-"' in fragment
    assert "a? [refs=episode-a:uncertainty:{0,1,2}]" in fragment
    assert "b? [refs=episode-b:uncertainty:{0,1,2}]" in fragment
    assert "c? [refs=episode-c:uncertainty:{0,1,2}]" in fragment
    assert "turn-user" in fragment
    assert selection["selected"] is True


def test_large_workspace_uncertainty_compacts_without_resolving_or_hiding_origins():
    workspace = GlobalWorkspace()
    topics = (
        "relational understanding", "cognitive architecture", "reasoning coherence",
        "knowledge integration", "capability development", "memory continuity",
        "semantic grounding",
    )
    for episode, topic in enumerate(topics):
        for index in range(3):
            workspace.record_uncertainty(
                source_type="decision_reasoning_limit",
                source_module="intention_reasoner",
                source_ref=f"reason-{hashlib.sha256(f'{episode}/{index}'.encode()).hexdigest()[:24]}",
                question=f"Which sequence is most likely to make grounded progress on: {topic}?",
                evidence=f"open limitation {index}",
                salience=0.65,
            )
    workspace.record_uncertainty(
        source_type="user_exchange:query_about_ongoing_state",
        source_module="semantic_extractor",
        source_ref="turn-user-source",
        turn_id="turn-user-source",
        question="What uncertainties are being tracked?",
        salience=0.9,
    )

    state = workspace.get_state()
    fragment = _global_workspace_uncertainty_fragment(state)
    budget = PromptContextBudget(path="unused-test-large-uncertainty.json")
    budget.add("self_evidence", "grounded_identity", "i" * (76 * 4))
    budget.add("epistemic_context", "global_workspace_uncertainty", fragment)
    # Mirror the live turn's current selection pressure. Lower-priority
    # context may yield, but both the focus and the source synthesis must fit.
    budget.add("self_state", "self_model", "s" * (169 * 4))
    budget.add("self_correction", "self_correction", "c" * (77 * 4))
    budget.add("identity", "identity", "n" * (181 * 4))
    budget.add("cognitive_pressure", "energy_and_arbitration", "p" * (72 * 4))
    budget.add("global_workspace_context", "global_workspace", "w" * (46 * 4))
    budget.add("attention", "attention", "a" * (77 * 4))
    budget.add("memory_active", "inner_monologue", "m" * (87 * 4))
    budget.add("skills", "skill_registry", "k" * (52 * 4))
    budget.assemble()

    uncertainty_receipt = budget.selection_receipt(
        "epistemic_context", "global_workspace_uncertainty",
    )
    focus_receipt = budget.selection_receipt("global_workspace_context", "global_workspace")
    all_refs = {item["source_ref"] for item in state.uncertainty_sources if item["status"] == "open"}

    assert len(state.uncertainty_sources) == 22
    assert "22 independent records, 8 questions, 2 origins" in fragment
    assert "decision_reasoning_limit/intention_reasoner×21" in fragment
    assert "user_exchange:query_about_ongoing_state/semantic_extractor×1" in fragment
    assert "cognitive architecture" in fragment
    assert "all remain open" in fragment
    assert "Exact refs remain in the canonical ledger and turn receipt" in fragment
    assert all(
        item["source_ref"] not in fragment
        for item in state.uncertainty_sources
        if item["source_type"] == "decision_reasoning_limit"
    )
    assert "turn-user-source" in all_refs
    assert uncertainty_receipt["selected"] is True
    assert uncertainty_receipt["reason"] == "budget_ok"
    assert focus_receipt["selected"] is True
    assert budget._total_used <= 900


def test_live_scale_uncertainty_origin_inventory_fits_reserved_prompt_category():
    workspace = GlobalWorkspace()
    origins = [
        ("belief_conflict", "liberty_contradiction", 2),
        ("decision_reasoning_limit", "intention_reasoner", 540),
        ("user_exchange:conceptual differentiation", "semantic_extractor", 2),
        ("user_exchange:conceptual_conflict", "semantic_extractor", 1),
        ("user_exchange:dichotomous choice required for resolution", "semantic_extractor", 1),
        ("user_exchange:elaboration_query", "semantic_extractor", 1),
        ("user_exchange:existential/philosophical uncertainty", "semantic_extractor", 2),
        ("user_exchange:existential/theological uncertainty", "semantic_extractor", 4),
        ("user_exchange:informational_query", "semantic_extractor", 1),
        ("user_exchange:methodological query", "semantic_extractor", 1),
        ("user_exchange:Methodological Questioning", "semantic_extractor", 1),
        ("user_exchange:methodological uncertainty", "semantic_extractor", 3),
        ("user_exchange:query about internal state", "semantic_extractor", 1),
        ("user_exchange:query_about_ongoing_state", "semantic_extractor", 1),
        ("user_exchange:question about belief state", "semantic_extractor", 1),
        ("user_exchange:relational uncertainty", "semantic_extractor", 1),
        ("user_exchange:user_exchange", "semantic_extractor", 5),
    ]
    for source_type, module, count in origins:
        for index in range(count):
            workspace.record_uncertainty(
                source_type=source_type,
                source_module=module,
                source_ref=f"{module}:{source_type}:{index}",
                question=(
                    f"Question variant {index % 10} for {source_type}"
                    if module == "intention_reasoner"
                    else f"Current issue: {source_type}"
                ),
                salience=0.6,
            )

    state = workspace.get_state()
    fragment = _global_workspace_uncertainty_fragment(state)
    budget = PromptContextBudget(path="unused-test-live-scale-uncertainty.json")
    # Approximate the measured live turn's coexisting prompt categories.
    budget.add("self_evidence", "grounded_identity", "i" * (75 * 4))
    budget.add("user_model", "behavioral_user_model", "u" * (45 * 4))
    budget.add("identity", "identity", "n" * (187 * 4))
    budget.add("global_workspace_context", "global_workspace", "w" * (140 * 4))
    budget.add("cognitive_pressure", "energy", "e" * (21 * 4))
    budget.add("cognitive_pressure", "arbitration", "a" * (44 * 4))
    budget.add("cognitive_pressure", "motivational_field", "m" * (16 * 4))
    budget.add("attention", "attention", "a" * (23 * 4))
    budget.add("attention", "curiosity", "c" * (43 * 4))
    budget.add("memory_active", "inner_monologue", "m" * (69 * 4))
    budget.add("skills", "skill_registry", "k" * (52 * 4))
    budget.add("meta_systems", "meta_directive", "d" * (36 * 4))
    budget.add("epistemic_context", "global_workspace_uncertainty", fragment)
    assembled = budget.assemble()
    selection = budget.selection_receipt(
        "epistemic_context", "global_workspace_uncertainty",
    )
    workspace_selection = budget.selection_receipt(
        "global_workspace_context", "global_workspace",
    )

    assert len(state.uncertainty_sources) == 568
    assert len(fragment) // 4 <= CATEGORY_BUDGETS["epistemic_context"][0]
    assert "intention_reasoner:decision_reasoning_limit×540" in fragment
    assert "semantic_extractor:user_exchange:{" in fragment
    assert "conceptual differentiation×2" in fragment
    assert "dichotomous choice required for resolution×1" in fragment
    assert "liberty_contradiction:belief_conflict×2" in fragment
    assert "all open" in fragment
    assert fragment.startswith("[Open uncertainty ")
    receipt = _workspace_prompt_uncertainty_receipt(
        SimpleNamespace(workspace=workspace), fragment,
    )
    assert receipt["uncertainty_synthesis_included"] is True
    assert selection["selected"] is True
    assert workspace_selection["selected"] is True
    assert budget._total_used <= 900
    assert fragment in assembled
    assert len(state.uncertainty_sources) == sum(
        item[2] for item in origins
    )


def test_workspace_uncertainty_synthesis_survives_full_prompt_budget_pressure():
    workspace = GlobalWorkspace()
    for episode in ("episode-a", "episode-b", "episode-c"):
        for index, limitation in enumerate(("measurement missing", "priors unvalidated", "score uncalibrated")):
            workspace.record_uncertainty(
                source_type="decision_reasoning_limit",
                source_module="intention_reasoner",
                source_ref=f"{episode}:uncertainty:{index}",
                question=f"Which sequence is most likely to make grounded progress on: {episode}?",
                evidence=limitation,
                salience=0.65,
            )
    workspace.record_uncertainty(
        source_type="user_exchange:open_question",
        source_module="semantic_extractor", source_ref="turn-user",
        turn_id="turn-user", question="What remains unresolved?", salience=0.9,
    )
    fragment = _global_workspace_uncertainty_fragment(workspace.get_state())
    budget = PromptContextBudget(path="unused-test-full-budget.json")
    # Mirror the real assembly priorities: higher-priority factual context,
    # the reserved uncertainty slot, then other cognitive context competing
    # for the hard total cap.
    budget.add("factual_telemetry", "factual_context", "x" * (480 * 4))
    budget.add("epistemic_context", "global_workspace_uncertainty", fragment)
    budget.add("self_evidence", "grounded_identity", "x" * (120 * 4))
    budget.add("self_correction", "self_correction", "x" * (120 * 4))
    budget.add("self_state", "self_model", "x" * (180 * 4))
    budget.assemble()

    receipt = budget.selection_receipt("epistemic_context", "global_workspace_uncertainty")
    assert receipt["selected"] is True
    assert receipt["reason"] == "budget_ok"
    assert "10 records, 4 questions, 2 origins" in fragment


def test_workspace_reference_prefix_compression_is_lossless():
    refs = [f"reason-abc123:uncertainty:{i}" for i in range(3)]
    compact = _compress_workspace_source_refs(refs)
    assert compact == "refs=reason-abc123:uncertainty:{0,1,2}"
    prefix, suffixes = compact.removeprefix("refs=").split("{", 1)
    expanded = [prefix + suffix for suffix in suffixes.rstrip("}").split(",")]
    assert expanded == refs


def test_workspace_question_prefix_compression_is_exact_and_language_agnostic():
    questions = [
        "Welche Quelle ist fuer den Plan: Erinnerung?",
        "Welche Quelle ist fuer den Plan: Absicht?",
    ]
    prefix = _common_workspace_text_prefix(questions)
    assert prefix == "Welche Quelle ist fuer den Plan: "
    assert [prefix + value[len(prefix):] for value in questions] == questions


def test_intention_reasoning_limits_enter_workspace_as_separate_evidence(tmp_path):
    workspace = GlobalWorkspace()
    organism = SimpleNamespace(workspace=workspace, _loop=None)
    reasoner = IntentionReasoner(organism, path=str(tmp_path / "episodes.json"))
    goal = SimpleNamespace(
        id="goal-a", topic="memory grounding", origin="user_semantic_commitment",
        priority=0.8, source_turn_id="turn-goal", created_cycle=17,
    )

    episode = reasoner.deliberate(goal, ["memory_recall", "self_question"])

    records = workspace.get_state().uncertainty_sources
    assert len(records) == len(episode.uncertainties)
    assert all(item["source_type"] == "decision_reasoning_limit" for item in records)
    assert all(item["turn_id"] == "turn-goal" and item["cycle_id"] is None for item in records)
    assert episode.goal_source_cycle_id == 17
    assert len({item["source_ref"] for item in records}) == len(records)
