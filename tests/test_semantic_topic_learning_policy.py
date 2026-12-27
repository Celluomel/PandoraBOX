import ast
from types import SimpleNamespace
import json
import hashlib
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from cognition.cognitive_organism import CognitiveOrganism
from cognition.persona_bridge import (
    _resolve_semantic_extractor_llm_fn,
    _should_run_affect_semantic_learning,
    _semantic_turn_kind_for_route,
)
from cognition.semantic_extractor import (
    SemanticExtractor,
    _SemanticParseResult,
    _decode_semantic_extraction_object,
)
from cognition.persona_bridge import PersonaBridge
from managers.user_manager import UserManager
from cognition.world_model import WorldModel


def _organism_stub():
    organism = Mock()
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
    return organism


def test_semantic_extractor_prefers_external_history_free_llm():
    configured = lambda prompt: f"configured:{prompt}"
    fallback = lambda prompt: f"fallback:{prompt}"

    assert _resolve_semantic_extractor_llm_fn(
        SimpleNamespace(_simple_llm_fn=configured), fallback,
    ) is fallback
    assert _resolve_semantic_extractor_llm_fn(
        SimpleNamespace(), fallback,
    ) is fallback
    assert _resolve_semantic_extractor_llm_fn(
        SimpleNamespace(_simple_llm_fn=configured), None,
    ) is configured
    assert _resolve_semantic_extractor_llm_fn(SimpleNamespace(), None) is None


def test_semantic_learning_only_expands_output_budget_for_affect_schema():
    class Manager:
        def __init__(self):
            self.budgets = []

        def generate_bare_result(self, prompt, **kwargs):
            self.budgets.append(kwargs["max_tokens"])
            return {"status": "ok", "text": "{}"}

        def generate_bare(self, prompt):
            return "unused legacy response"

    manager = Manager()
    learn = _resolve_semantic_extractor_llm_fn(SimpleNamespace(), manager.generate_bare)
    learn("ordinary topic extraction")
    learn('schema contains "affect_interpretations" and provenance fields')
    assert manager.budgets == [400, 640]


def test_semantic_extraction_decoder_accepts_contract_json_inside_provider_wrapper():
    payload = {"turn_kind": "social", "concepts": [], "dominant_topic": ""}
    wrapped = "Result follows:\n```json\n" + json.dumps(payload) + "\n```\nDone."

    assert _decode_semantic_extraction_object(wrapped) == payload
    assert _decode_semantic_extraction_object(json.dumps(payload)) == payload


def test_semantic_extraction_decoder_rejects_truncated_or_unrelated_json():
    import pytest

    with pytest.raises(json.JSONDecodeError):
        _decode_semantic_extraction_object('{"turn_kind":"social","concepts":[')
    with pytest.raises(json.JSONDecodeError):
        _decode_semantic_extraction_object('note {"unrelated": true} end')


def test_semantic_learning_forwards_current_turn_to_provider_audit():
    from core.turn_execution_context import current_turn_id, set_current_turn_id

    class Manager:
        def __init__(self):
            self.kwargs = None

        def generate_bare(self, prompt):
            return "unused"

        def generate_bare_result(self, prompt, **kwargs):
            self.kwargs = kwargs
            return {"status": "ok", "text": "{}"}

    manager = Manager()
    learn = _resolve_semantic_extractor_llm_fn(
        SimpleNamespace(), manager.generate_bare,
    )
    token = set_current_turn_id("turn-semantic-parent")
    try:
        learn("extract a grounded topic")
    finally:
        current_turn_id.reset(token)

    assert manager.kwargs["audit_turn_id"] == "turn-semantic-parent"
    assert manager.kwargs["_audit_origin"] == "cognition.semantic_extractor._parse"


def test_semantic_learning_prompt_contains_user_input_but_not_assistant_response():
    prompts = []
    extractor = SemanticExtractor(
        semantic_memory=Mock(),
        llm_fn=lambda prompt: prompts.append(prompt) or '{"turn_kind":"topic"}',
    )

    extractor._parse(
        "Explain the cognitive memory architecture.",
        "ASSISTANT_ONLY_SECRET: Lumina claims Fred prefers topic X.",
    )

    assert len(prompts) == 1
    assert "Explain the cognitive memory architecture." in prompts[0]
    assert "ASSISTANT_ONLY_SECRET" not in prompts[0]
    assert "Lumina claims Fred prefers topic X" not in prompts[0]
    assert "under 300 output tokens" in prompts[0]
    assert "A request to explain, investigate, or discuss a subject is topic" in prompts[0]
    assert "operational command" in prompts[0]
    assert '"concepts":[{"name":"","evidence":"exact quote"}]' in prompts[0]


def test_semantic_parse_failure_is_degraded_and_never_reported_as_completed_learning():
    memory = Mock()

    def truncated_provider(_prompt):
        raise RuntimeError("semantic learning provider failed: output_token_limit_reached")

    extractor = SemanticExtractor(semantic_memory=memory, llm_fn=truncated_provider)
    receipt = extractor._extract(
        "Repeat these three tokens exactly: cobalt, amber, ivory.",
        "Cobalt, amber, ivory.",
        None,
        Mock(),
        "user_topic",
        "truncated-semantic-turn",
        None,
        "",
    )

    assert receipt["status"] == "degraded"
    assert receipt["parse_status"] == "failed"
    assert receipt["parse_error_type"] == "RuntimeError"
    assert receipt["learning_status"] == "skipped_semantic_parse_failure"
    assert receipt["concepts_parsed"] == 0
    assert receipt["persistence_status"] == "not_needed"
    memory.upsert_concept.assert_not_called()
    memory.record_observation.assert_not_called()


def test_upstream_topic_act_keeps_grounded_topic_when_model_labels_request_as_instruction():
    message = "Explain why causal evidence matters."
    payload = {
        "turn_kind": "instruction",
        "goal_signal": "topic_only",
        "concepts": [{"name": "causal evidence", "evidence": "causal evidence"}],
        "relations": [],
        "profile_claims": [],
        "dominant_topic": "causal evidence",
        "cognitive_load": 0.3,
    }
    extractor = SemanticExtractor(
        semantic_memory=Mock(), llm_fn=lambda _prompt: json.dumps(payload),
    )

    parsed = extractor._parse(message, "An explanation.", turn_kind_hint="topic")

    assert parsed[2] == "causal evidence"
    assert parsed[4] == "topic"
    assert parsed.extraction_status == "completed"


def test_profile_claim_extraction_is_multilingual_and_requires_verbatim_evidence():
    message = "Ich bevorzuge kurze Antworten."
    payload = {
        "turn_kind": "topic",
        "goal_signal": "none",
        "concepts": [{"name": "kurze Antworten", "evidence": "kurze Antworten"}],
        "relations": [],
        "profile_claims": [
            {
                "category": "preference",
                "value": "kurze Antworten",
                "evidence": message,
                "assertion": "explicit_first_person",
                "durability": "durable",
            },
            {
                "category": "interest",
                "value": "Quantenphysik",
                "evidence": "Ich interessiere mich für Quantenphysik.",
                "assertion": "explicit_first_person",
                "durability": "durable",
            },
            {
                "category": "characteristic",
                "value": "müde",
                "evidence": "Ich bin müde.",
                "assertion": "explicit_first_person",
                "durability": "durable",
            },
        ],
        "dominant_topic": "kurze Antworten",
        "cognitive_load": 0.1,
    }
    extractor = SemanticExtractor(
        semantic_memory=Mock(), llm_fn=lambda _prompt: json.dumps(payload),
    )

    parsed = extractor._parse_with_profile(message, "assistant response is excluded")

    assert parsed[7] == [{
        "category": "preference",
        "value": "kurze Antworten",
        "evidence": message,
        "assertion": "explicit_first_person",
        "durability": "durable",
    }]


def test_semantic_profile_callback_persists_only_grounded_claim_with_turn_provenance():
    message = "Je préfère des réponses concises."
    claim = {
        "category": "preference",
        "value": "des réponses concises",
        "evidence": message,
        "assertion": "explicit_first_person",
        "durability": "durable",
    }
    payload = {
        "turn_kind": "topic",
        "goal_signal": "none",
        "concepts": [{"name": "réponses concises", "evidence": "réponses concises"}],
        "relations": [],
        "profile_claims": [claim],
        "dominant_topic": "réponses concises",
        "cognitive_load": 0.1,
    }
    with TemporaryDirectory() as directory:
        manager = UserManager(Path(directory) / "users.json")
        profile = manager.create("Fred")
        extractor = SemanticExtractor(
            semantic_memory=Mock(), llm_fn=lambda _prompt: json.dumps(payload),
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._record_turn_stage = Mock()
        extraction_receipts = []

        def persist_profile_claim(receipt):
            extraction_receipts.append(receipt)
            return bridge._record_semantic_topic_extraction(
                receipt,
                "turn-profile-1",
                user_id=profile.id,
                source_message=message,
                learn_profile=True,
            )

        with patch("managers.user_manager.user_manager", manager):
            profile_future = extractor.extract_async(
                message, "The assistant text is not profile evidence.",
                observation_role="user_topic",
                turn_id="turn-profile-1",
                completion_callback=persist_profile_claim,
                turn_kind_hint="topic",
                profile_claim_candidate_hint=True,
            )
            profile_receipt = profile_future.result(timeout=3)
        reloaded = UserManager(Path(directory) / "users.json")

    persisted = reloaded.get(profile.id)
    extraction_receipt = extraction_receipts[0]
    assert extraction_receipt["profile_claims_status"] == "grounded_candidates"
    assert extraction_receipt["profile_claim_candidate_authorized"] is True
    assert profile_receipt["human_profile_learning"]["status"] == "updated"
    assert profile_receipt["human_profile_learning"]["persisted"] is True
    assert persisted.preferences == ["des réponses concises"]
    fact_key = next(iter(persisted.profile_fact_provenance["preference"]))
    assert persisted.profile_fact_provenance["preference"][fact_key][0]["turn_id"] == "turn-profile-1"
    assert bridge._record_turn_stage.call_args_list[0].args[:2] == (
        "semantic_topic_extraction", "completed",
    )
    assert bridge._record_turn_stage.call_args_list[1].args[:2] == (
        "human_profile_learning", "updated",
    )
    assert bridge._record_turn_stage.call_args_list[1].kwargs["consumes"] == (
        "turn_input", "semantic_topic_extraction",
    )


def test_semantic_profile_learning_skips_guest_missing_turn_and_opt_out():
    claim = {
        "category": "interest", "value": "la botanique",
        "evidence": "Je m'intéresse à la botanique.",
        "assertion": "explicit_first_person", "durability": "durable",
    }
    with TemporaryDirectory() as directory:
        manager = UserManager(Path(directory) / "users.json")
        profile = manager.create("Fred")
        missing_turn = manager.learn_from_evidence_claims(
            profile.id, [claim], source_message=claim["evidence"], return_receipt=True,
        )
        invalid = manager.learn_from_evidence_claims(
            profile.id, [claim], source_message="Maybe Fred likes botany.",
            source_turn_id="turn-invalid", return_receipt=True,
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._record_turn_stage = Mock()
        with patch("managers.user_manager.user_manager", manager):
            bridge._record_semantic_topic_extraction(
                {
                    "status": "completed", "turn_id": "turn-other",
                    "source_message_sha256": "not-the-message",
                    "profile_claims_status": "grounded_candidates",
                    "profile_claim_candidate_authorized": True,
                    "profile_claims": [claim],
                },
                "turn-opt-out", user_id=profile.id,
                source_message=claim["evidence"], learn_profile=False,
            )
            bridge._record_semantic_topic_extraction(
                {
                    "status": "completed", "turn_id": "turn-other",
                    "source_message_sha256": "not-the-message",
                    "profile_claims_status": "grounded_candidates",
                    "profile_claim_candidate_authorized": True,
                    "profile_claims": [claim],
                },
                "turn-opt-out", user_id=profile.id,
                source_message=claim["evidence"], learn_profile=True,
            )
            unauthorized = bridge._record_semantic_topic_extraction(
                {
                    "status": "completed", "turn_id": "turn-unauthorized",
                    "source_message_sha256": hashlib.sha256(
                        claim["evidence"].encode("utf-8")
                    ).hexdigest(),
                    "profile_claims_status": "grounded_candidates",
                    "profile_claims": [claim],
                },
                "turn-unauthorized", user_id=profile.id,
                source_message=claim["evidence"], learn_profile=True,
            )

    assert missing_turn["status"] == "skipped_missing_source_provenance"
    assert invalid["status"] == "no_grounded_profile_claim"
    assert profile.interests == []
    assert unauthorized["human_profile_learning"]["status"] == (
        "skipped_upstream_classification"
    )
    recorded_profile_statuses = [
        call.args[:2]
        for call in bridge._record_turn_stage.call_args_list
        if call.args and call.args[0] == "human_profile_learning"
    ]
    assert ("human_profile_learning", "source_provenance_mismatch") in recorded_profile_statuses
    assert ("human_profile_learning", "skipped_upstream_classification") in recorded_profile_statuses


def test_feedback_turn_profile_candidate_runs_grounded_extraction_and_persists():
    message = "Je préfère les réponses concises."
    claim = {
        "category": "preference",
        "value": "les réponses concises",
        "evidence": message,
        "assertion": "explicit_first_person",
        "durability": "durable",
    }
    payload = {
        "turn_kind": "topic",
        "goal_signal": "none",
        "concepts": [],
        "relations": [],
        "profile_claims": [claim],
        "dominant_topic": "",
        "cognitive_load": 0.1,
    }
    with TemporaryDirectory() as directory:
        manager = UserManager(Path(directory) / "users.json")
        profile = manager.create("Fred")
        extractor = SemanticExtractor(
            semantic_memory=Mock(), llm_fn=lambda _prompt: json.dumps(payload),
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._record_turn_stage = Mock()
        extraction_receipts = []

        def persist_profile_claim(receipt):
            extraction_receipts.append(receipt)
            return bridge._record_semantic_topic_extraction(
                receipt, "feedback-profile-turn", user_id=profile.id,
                source_message=message, learn_profile=True,
            )

        with patch("managers.user_manager.user_manager", manager):
            future = extractor.extract_async(
                message, "Understood.", observation_role="user_topic",
                turn_id="feedback-profile-turn",
                completion_callback=persist_profile_claim,
                turn_kind_hint="feedback",
                profile_claim_candidate_hint=True,
            )
            result = future.result(timeout=3)
        reloaded = UserManager(Path(directory) / "users.json")

    persisted = reloaded.get(profile.id)
    assert extraction_receipts[0]["classification_source"] == (
        "upstream_turn_contract_plus_profile_claim_extraction"
    )
    assert extraction_receipts[0]["turn_kind"] == "feedback"
    assert extraction_receipts[0]["profile_claims_status"] == "grounded_candidates"
    assert extraction_receipts[0]["profile_claim_candidate_authorized"] is True
    assert result["human_profile_learning"]["status"] == "updated"
    assert result["human_profile_learning"]["persisted"] is True
    assert persisted.preferences == ["les réponses concises"]
    fact_key = next(iter(persisted.profile_fact_provenance["preference"]))
    assert persisted.profile_fact_provenance["preference"][fact_key][0]["turn_id"] == (
        "feedback-profile-turn"
    )


def test_affect_parse_cannot_persist_profile_claim_without_profile_candidate_authority():
    message = "Comment te sens-tu en ce moment ? Quelle cause est effectivement enregistrée pour ces états ?"
    claim = {
        "category": "interest", "value": "cause", "evidence": message,
        "assertion": "explicit_first_person", "durability": "durable",
    }
    payload = {
        "turn_kind": "self_report", "goal_signal": "none", "concepts": [],
        "relations": [], "profile_claims": [claim], "dominant_topic": "",
        "cognitive_load": 0.1,
    }
    with TemporaryDirectory() as directory:
        manager = UserManager(Path(directory) / "users.json")
        profile = manager.create("Fred")
        extractor = SemanticExtractor(
            semantic_memory=Mock(), llm_fn=lambda _prompt: json.dumps(payload),
        )
        extractor._affect_interpretation_candidates = lambda: {
            "consolidated": {}, "uninterpreted": {"affect": {}},
            "pending": {}, "revisable": {}, "event_uninterpreted": {},
            "event_pending": {}, "event_revisable": {},
        }
        extractor._parse = lambda *_args, **_kwargs: _SemanticParseResult(
            ([], [], "", 0.1, "self_report", "none", ""),
            profile_claims=[claim],
        )
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._record_turn_stage = Mock()
        extraction_receipts = []

        def persist_profile_claim(receipt):
            extraction_receipts.append(receipt)
            return bridge._record_semantic_topic_extraction(
                receipt, "affect-followup-turn", user_id=profile.id,
                source_message=message, learn_profile=True,
            )

        with patch("managers.user_manager.user_manager", manager):
            future = extractor.extract_async(
                message, "A grounded affect response.",
                observation_role="user_topic", turn_id="affect-followup-turn",
                completion_callback=persist_profile_claim,
                turn_kind_hint="self_report",
                profile_claim_candidate_hint=False,
            )
            result = future.result(timeout=3)
        persisted = UserManager(Path(directory) / "users.json").get(profile.id)

    assert extraction_receipts[0]["profile_claims"] == []
    assert extraction_receipts[0]["parse_status"] == "completed"
    assert extraction_receipts[0]["profile_claims_status"] == "not_attempted"
    assert extraction_receipts[0]["profile_claim_candidate_authorized"] is False
    assert result["human_profile_learning"]["status"] == "skipped_upstream_classification"
    assert persisted.interests == []


def test_topic_turn_can_learn_an_explicit_profile_claim_without_an_extra_llm_call():
    message = "Ich bevorzuge kurze Antworten."
    claim = {
        "category": "preference", "value": "kurze Antworten", "evidence": message,
        "assertion": "explicit_first_person", "durability": "durable",
    }
    payload = {
        "turn_kind": "topic", "goal_signal": "none", "concepts": [],
        "relations": [], "profile_claims": [claim], "dominant_topic": "",
        "cognitive_load": 0.1,
    }
    calls = []
    extractor = SemanticExtractor(
        semantic_memory=Mock(),
        llm_fn=lambda prompt: (calls.append(prompt) or json.dumps(payload)),
    )

    receipt = extractor.extract_async(
        message, "Understood.", turn_id="topic-profile-turn",
        turn_kind_hint="topic", profile_claim_candidate_hint=True,
    ).result(timeout=3)

    assert len(calls) == 1
    assert receipt["profile_claims_status"] == "grounded_candidates"
    assert receipt["profile_claim_candidate_authorized"] is True
    assert receipt["profile_claims"] == [claim]


def test_semantic_extractor_future_resolves_to_profile_callback_receipt():
    payload = {
        "turn_kind": "topic",
        "goal_signal": "none",
        "concepts": [],
        "relations": [],
        "profile_claims": [],
        "dominant_topic": "",
        "cognitive_load": 0.1,
    }
    extractor = SemanticExtractor(
        semantic_memory=Mock(), llm_fn=lambda _prompt: json.dumps(payload),
    )
    future = extractor.extract_async(
        "A substantive question about memory.", "Answer.",
        turn_id="turn-profile-future",
        turn_kind_hint="topic",
        completion_callback=lambda _receipt: {
            "status": "no_grounded_profile_claim",
            "persisted": False,
        },
    )

    result = future.result(timeout=3)

    assert result["status"] == "no_grounded_profile_claim"
    assert result["persisted"] is False


def test_semantic_worker_resolves_unexpected_failure_and_processes_next_turn():
    extractor = SemanticExtractor(semantic_memory=Mock())
    calls = 0

    def fail_once_then_succeed(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("unexpected parser boundary failure")
        return {
            "type": "semantic_extraction_receipt",
            "status": "completed",
            "turn_id": str(args[5]),
            "source_message_sha256": "ok",
            "profile_claims": [],
            "profile_claims_status": "no_grounded_claim",
        }

    extractor._extract = fail_once_then_succeed
    failed = extractor.extract_async(
        "first turn", "answer", turn_id="turn-worker-failure",
    )
    failure_receipt = failed.result(timeout=3)

    recovered = extractor.extract_async(
        "second turn", "answer", turn_id="turn-worker-recovery",
    )
    recovered_receipt = recovered.result(timeout=3)

    assert failure_receipt["status"] == "failed"
    assert failure_receipt["learning_status"] == "worker_exception"
    assert failure_receipt["turn_id"] == "turn-worker-failure"
    assert failure_receipt["profile_claims_status"] == "unavailable"
    assert recovered_receipt["status"] == "completed"
    assert recovered_receipt["turn_id"] == "turn-worker-recovery"


def test_semantic_learning_marks_provider_contention_for_queue_retry():
    class Manager:
        def __init__(self):
            self.calls = 0

        def generate_bare(self, prompt):
            return "legacy path must not run"

        def generate_bare_result(self, prompt, **kwargs):
            self.calls += 1
            assert kwargs["_audit_origin"] == "cognition.semantic_extractor._parse"
            if self.calls == 1:
                return {
                    "status": "deferred",
                    "reason": "interactive turn active",
                    "provider_call_count": 0,
                }
            return {"status": "ok", "text": '{"turn_kind":"topic"}'}

        def wait_for_background_idle(self):
            return True

    manager = Manager()
    learning_fn = _resolve_semantic_extractor_llm_fn(
        SimpleNamespace(), manager.generate_bare,
    )

    try:
        learning_fn("extract from completed exchange")
    except RuntimeError as exc:
        assert getattr(exc, "semantic_learning_deferred", False) is True
        assert exc.wait_for_idle == manager.wait_for_background_idle
    else:
        raise AssertionError("provider contention was not returned to the semantic queue")
    assert manager.calls == 1
    manager.calls = 0
    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=learning_fn)
    try:
        extractor._parse("A durable concept from this message", "answer")
    except RuntimeError as exc:
        assert getattr(exc, "semantic_learning_deferred", False) is True
    else:
        raise AssertionError("provider deferral incorrectly fell back to lexical extraction")
    manager.calls = 0
    receipt = extractor._extract(
        "A durable concept from this message", "answer", None, None,
        "user_topic", "turn-deferred", None, "topic",
    )
    assert receipt["status"] == "deferred"
    assert receipt["learning_status"] == "deferred_provider_busy"
    assert receipt["_wait_for_provider_idle"] == manager.wait_for_background_idle


def test_semantic_learning_cancels_inflight_call_for_new_user_turn_and_requeues():
    class Manager:
        def __init__(self):
            self.kwargs = None

        def generate_bare_result(self, prompt, **kwargs):
            self.kwargs = kwargs
            return {
                "status": "cancelled",
                "reason": "interactive_turn_started",
                "provider_call_count": 1,
            }

        def wait_for_background_idle(self):
            return True

    manager = Manager()
    learning_fn = _resolve_semantic_extractor_llm_fn(
        SimpleNamespace(), manager.generate_bare_result,
    )

    try:
        learning_fn("extract from the completed exchange")
    except RuntimeError as exc:
        assert getattr(exc, "semantic_learning_deferred", False) is True
        assert exc.wait_for_idle == manager.wait_for_background_idle
    else:
        raise AssertionError("interactive cancellation was treated as learning failure")

    assert manager.kwargs["_cancel_on_interactive_turn"] is True


def test_deferred_semantic_turn_yields_worker_to_next_queued_turn():
    class ImmediateTimer:
        def __init__(self, _delay, callback):
            self.callback = callback
            self.daemon = False

        def start(self):
            self.callback()

    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=None)
    finished = []

    def callback_for(turn):
        return lambda receipt: finished.append((turn, receipt["status"]))

    extractor._extract = Mock(side_effect=[
        {"status": "deferred", "learning_status": "deferred_provider_busy"},
        {"status": "completed", "learning_status": "accepted_topic_turn"},
        {"status": "completed", "learning_status": "accepted_decision_turn"},
    ])
    extractor._queue.put(("first", "answer", None, None, "user_topic", "turn-1", callback_for("turn-1"), "topic", 0))
    extractor._queue.put(("second", "answer", None, None, "user_topic", "turn-2", callback_for("turn-2"), "decision", 0))
    extractor._worker_running = True

    with patch("cognition.semantic_extractor.threading.Timer", ImmediateTimer):
        extractor._drain_queue()

    assert extractor._extract.call_args_list[1].args[0] == "second"
    assert extractor._extract.call_args_list[2].args[0] == "first"
    assert finished == [("turn-2", "completed"), ("turn-1", "completed")]
    assert extractor._queue.unfinished_tasks == 0


def test_semantic_learning_waits_for_interactive_provider_idle_without_retry_exhaustion():
    import threading

    provider_idle = threading.Event()
    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=None)
    attempts = []

    def wait_for_provider_idle():
        return provider_idle.wait(2.0)

    def extract(*args, **kwargs):
        attempts.append(args[5])
        if len(attempts) == 1:
            return {
                "status": "deferred",
                "learning_status": "deferred_provider_busy",
                "_wait_for_provider_idle": wait_for_provider_idle,
            }
        return {
            "status": "completed",
            "learning_status": "accepted_topic_turn",
            "turn_id": args[5],
        }

    extractor._extract = Mock(side_effect=extract)
    with patch("cognition.semantic_extractor._MAX_DEFERRED_RETRIES", 0):
        future = extractor.extract_async(
            "A durable topic from this user message", "A grounded answer",
            turn_id="turn-provider-deferred", turn_kind_hint="topic",
        )
        assert not future.done()
        provider_idle.set()
        receipt = future.result(timeout=3.0)

    assert receipt["status"] == "completed"
    assert receipt["turn_id"] == "turn-provider-deferred"
    assert attempts == ["turn-provider-deferred", "turn-provider-deferred"]
    assert extractor._queue.unfinished_tasks == 0


def test_deferred_semantic_turn_exhaustion_is_reported_and_worker_continues():
    class ImmediateTimer:
        def __init__(self, _delay, callback):
            self.callback = callback
            self.daemon = False

        def start(self):
            self.callback()

    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=None)
    finished = []
    extractor._extract = Mock(return_value={
        "status": "deferred", "learning_status": "deferred_provider_busy",
    })
    item = ("user", "answer", None, None, "user_topic", "turn-1", finished.append, "topic", 0)
    extractor._queue.put(item)
    extractor._worker_running = True

    with patch("cognition.semantic_extractor._MAX_DEFERRED_RETRIES", 1), \
         patch("cognition.semantic_extractor.threading.Timer", ImmediateTimer):
        extractor._drain_queue()

    assert extractor._extract.call_count == 2
    assert finished == [{
        "status": "failed",
        "learning_status": "deferred_retry_exhausted",
        "retry_exhausted": True,
    }]
    assert extractor._queue.unfinished_tasks == 0


def test_deferred_semantic_retry_preserves_user_provenance():
    class ImmediateTimer:
        def __init__(self, _delay, callback):
            self.callback = callback
            self.daemon = False

        def start(self):
            self.callback()

    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=None)
    extractor._extract = Mock(side_effect=[
        {"status": "deferred", "learning_status": "provider_busy"},
        {"status": "completed", "learning_status": "accepted_topic_turn"},
    ])
    completion = Future()
    item = (
        "Explain the current project goal.", "The goal is the cognitive audit.",
        None, None, "user_topic", "deferred-user-turn", None, "topic", False,
        0, completion, False, False, "fred",
    )
    extractor._queue.put(item)
    extractor._worker_running = True

    with patch("cognition.semantic_extractor._MAX_DEFERRED_RETRIES", 1), \
         patch("cognition.semantic_extractor.threading.Timer", ImmediateTimer):
        extractor._drain_queue()

    assert extractor._extract.call_count == 2
    assert extractor._extract.call_args_list[1].kwargs["user_id"] == "fred"
    assert extractor._extract.call_args_list[1].args[5] == "deferred-user-turn"
    assert completion.result(timeout=0) == {
        "status": "completed", "learning_status": "accepted_topic_turn",
    }
    assert extractor._queue.unfinished_tasks == 0


def test_source_recall_is_classified_by_semantic_extractor_not_a_lexical_gate():
    organism = _organism_stub()

    receipt = CognitiveOrganism._post_interaction(
        organism,
        user_input=(
            "Rappelle uniquement la consigne que je t’ai donnée : "
            "poursuivre l’audit sans redémarrer Lumina après chaque correctif."
        ),
        response="Je ne trouve pas de source suffisamment précise.",
        cycle_data={"emo_values": {}},
        decision=None,
        turn_id="recall-control-turn",
    )

    organism._semantic_extractor.extract_async.assert_called_once()
    assert receipt["semantic_topic_learning"] == {
        "status": "queued",
        "turn_id": "recall-control-turn",
        "reason": "semantic_intent_classification",
    }


def test_ordinary_topic_turn_still_queues_semantic_learning():
    organism = _organism_stub()

    receipt = CognitiveOrganism._post_interaction(
        organism,
        user_input="Explain how memory retrieval supports the cognitive audit.",
        response="Retrieval supplies prior episodes for the current turn.",
        cycle_data={"emo_values": {}, "cycle_id": 88},
        decision=None,
        turn_id="ordinary-topic-turn",
        user_id="fred",
    )

    organism._semantic_extractor.extract_async.assert_called_once_with(
        user_input="Explain how memory retrieval supports the cognitive audit.",
        response="Retrieval supplies prior episodes for the current turn.",
        workspace=organism.workspace,
        observation_role="user_topic",
        turn_id="ordinary-topic-turn",
        cycle_id=88,
        completion_callback=None,
        turn_kind_hint="",
        profile_claim_candidate_hint=False,
        goal_commitment_candidate=False,
        user_id="fred",
        affect_interpretation_allowed=True,
    )
    assert receipt["semantic_topic_learning"]["status"] == "queued"
    assert receipt["semantic_topic_learning"]["reason"] == "semantic_intent_classification"


def test_upstream_turn_kind_is_forwarded_without_disabling_topic_learning():
    organism = _organism_stub()

    with patch(
        "cognition.profile_flow.update_behavioral_user_profile",
        return_value={"status": "updated", "changed": True, "persisted": True},
    ) as update_profile:
        receipt = CognitiveOrganism._post_interaction(
            organism,
            user_input="How are you?",
            response="I am doing well.",
            cycle_data={"emo_values": {}, "cycle_id": 89},
            decision=None,
            turn_id="deterministic-social-turn",
            semantic_turn_kind_hint="social",
        )

    organism._semantic_extractor.extract_async.assert_called_once_with(
        user_input="How are you?",
        response="I am doing well.",
        workspace=organism.workspace,
        observation_role="user_topic",
        turn_id="deterministic-social-turn",
        cycle_id=89,
        completion_callback=None,
        turn_kind_hint="social",
        profile_claim_candidate_hint=False,
        goal_commitment_candidate=False,
        user_id="",
        affect_interpretation_allowed=True,
    )
    assert receipt["semantic_topic_learning"]["status"] == "queued"
    update_profile.assert_called_once()
    assert update_profile.call_args.kwargs["learn_semantic_profile"] is False


def test_profile_claim_candidate_requires_human_turn_and_learning_permission():
    for human_interaction, profile_learning_allowed, turn_kind, expected in (
        (True, True, "feedback", True),
        (True, True, "topic", True),
        (True, True, "self_report", False),
        (True, False, "topic", False),
        (False, True, "topic", False),
    ):
        organism = _organism_stub()
        CognitiveOrganism._post_interaction(
            organism,
            user_input="Je préfère les réponses concises.",
            response="Compris.",
            cycle_data={"emo_values": {}},
            decision=None,
            human_interaction=human_interaction,
            turn_id="profile-candidate-eligibility",
            semantic_turn_kind_hint=turn_kind,
            profile_learning_allowed=profile_learning_allowed,
        )
        assert organism._semantic_extractor.extract_async.call_args.kwargs[
            "profile_claim_candidate_hint"
        ] is expected


def test_unclassified_turn_does_not_promote_lexical_words_into_semantic_profile():
    organism = _organism_stub()

    with patch(
        "cognition.profile_flow.update_behavioral_user_profile",
        return_value={"status": "updated", "changed": True, "persisted": True},
    ) as update_profile:
        CognitiveOrganism._post_interaction(
            organism,
            user_input="Repeat these three tokens exactly: cobalt, amber, ivory.",
            response="cobalt, amber, ivory.",
            cycle_data={"emo_values": {}},
            decision=None,
            turn_id="unclassified-profile-turn",
            semantic_turn_kind_hint="unclassified",
        )

    assert update_profile.call_args.kwargs["learn_semantic_profile"] is False


def test_world_model_does_not_retokenize_typed_topic_or_decision_turns():
    for turn_kind in ("topic", "decision"):
        organism = _organism_stub()
        with patch(
            "cognition.profile_flow.update_behavioral_user_profile",
            return_value={"status": "updated", "changed": True, "persisted": True},
        ) as update_profile:
            CognitiveOrganism._post_interaction(
                organism,
                user_input="A semantically classified input.",
                response="A response.",
                cycle_data={"emo_values": {}},
                decision=None,
                turn_id=f"{turn_kind}-profile-turn",
                semantic_turn_kind_hint=turn_kind,
            )

        assert update_profile.call_args.kwargs["learn_semantic_profile"] is False


def test_grounded_semantic_concepts_update_world_model_with_source_receipt():
    message = "I am exploring climate adaptation."
    turn_id = "semantic-topic-profile-turn"
    with TemporaryDirectory() as directory:
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._record_turn_stage = Mock()
        bridge._organism = SimpleNamespace(
            world_model=WorldModel(None, path=str(Path(directory) / "world.json")),
        )
        receipt = {
            "turn_id": turn_id,
            "source_message_sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(),
            "status": "completed",
            "learning_status": "accepted_topic_turn",
            "turn_kind": "topic",
            "_grounded_concepts": ["climate adaptation"],
        }

        result = bridge._record_semantic_topic_extraction(
            receipt, turn_id, user_id="fred", source_message=message,
            learn_world_model_topics=True,
        )

    topic_receipt = result["world_model_topic_profile"]
    assert topic_receipt["status"] == "updated"
    assert topic_receipt["persisted"] is True
    assert topic_receipt["concepts_added"] == 1
    assert topic_receipt["source_turn_records_in_memory"] == 1
    assert topic_receipt["source_turn_records_persisted"] == 1
    assert "_grounded_concepts" not in bridge._record_turn_stage.call_args_list[0].kwargs["output"]
    assert bridge._record_turn_stage.call_args_list[1].args[:2] == (
        "world_model_topic_profile_update", "updated",
    )
    assert bridge._record_turn_stage.call_args_list[1].kwargs["consumes"] == (
        "semantic_topic_extraction",
    )


def test_semantic_topic_profile_refuses_mismatched_source_fingerprint():
    with TemporaryDirectory() as directory:
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._record_turn_stage = Mock()
        bridge._organism = SimpleNamespace(
            world_model=WorldModel(None, path=str(Path(directory) / "world.json")),
        )
        receipt = {
            "turn_id": "source-turn", "source_message_sha256": "wrong",
            "status": "completed", "learning_status": "accepted_topic_turn",
            "turn_kind": "topic", "_grounded_concepts": ["astronomy"],
        }

        result = bridge._record_semantic_topic_extraction(
            receipt, "source-turn", user_id="fred", source_message="a different source",
            learn_world_model_topics=True,
        )

        assert result["world_model_topic_profile"]["status"] == "source_provenance_mismatch"
        assert bridge._organism.world_model.user_profiles == {}


def test_affect_self_report_uses_upstream_act_without_auxiliary_extraction_call():
    llm_fn = Mock(side_effect=AssertionError("self-report act is already classified"))
    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=llm_fn)

    receipt = extractor._extract(
        "Describe the affect currently modeled in you.",
        "My modeled state is positive.",
        None,
        Mock(),
        "user_topic",
        "self-report-turn",
        None,
        "self_report",
    )

    llm_fn.assert_not_called()
    assert receipt["status"] == "completed"
    assert receipt["turn_kind"] == "self_report"
    assert receipt["classification_source"] == "upstream_turn_contract"
    assert receipt["learning_status"] == "skipped_non_topic_turn"
    assert receipt["concepts_parsed"] == 0


def test_affect_interpretation_requires_route_even_with_stale_candidates():
    llm_fn = Mock(side_effect=AssertionError("unrelated follow-up must not trigger affect parse"))
    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=llm_fn)
    extractor._affect_interpretation_candidates = Mock(return_value={
        "consolidated": {},
        "uninterpreted": {"learned:test": {"concept_id": "learned:test"}},
        # A stale candidate exists, but this turn has no upstream affect route.
        # Candidate presence alone must not trigger the auxiliary LLM call.
        "pending": {"learned:pending": {
            "concept_id": "learned:pending",
            "interpretation": {"status": "hypothesis", "text": "pending source-bound meaning"},
        }},
        "revisable": {"learned:accepted": {
            "concept_id": "learned:accepted",
            "interpretation": {"status": "accepted", "text": "accepted source-bound meaning"},
        }},
        "event_uninterpreted": {},
        "event_pending": {"event:old": {"event_id": "event:old"}},
        "event_revisable": {},
    })

    future = extractor.extract_async(
        "What do you mean by the concept you just explained?",
        "Here is a clarification of the immediately previous explanation.",
        workspace=Mock(),
        observation_role="user_topic",
        turn_id="unrelated-follow-up-affect-candidates",
        turn_kind_hint="follow_up",
        affect_interpretation_allowed=False,
    )
    receipt = future.result(timeout=3)

    llm_fn.assert_not_called()
    assert receipt["status"] == "completed"
    assert receipt["turn_id"] == "unrelated-follow-up-affect-candidates"
    assert receipt["turn_kind"] == "follow_up"
    assert receipt["parse_status"] == "not_needed_upstream_classification"
    assert receipt["affect_interpretation_status"] == (
        "skipped_upstream_affect_policy"
    )
    assert receipt["learning_status"] == "skipped_non_topic_turn"


def test_affect_self_report_does_not_update_user_semantic_profile():
    organism = _organism_stub()

    with patch(
        "cognition.profile_flow.update_behavioral_user_profile",
        return_value={"status": "skipped", "changed": False, "persisted": False},
    ) as update_profile:
        CognitiveOrganism._post_interaction(
            organism,
            user_input="Describe the affect currently modeled in you.",
            response="My modeled state is positive.",
            cycle_data={"emo_values": {}},
            decision=None,
            turn_id="self-report-profile-turn",
            semantic_turn_kind_hint="self_report",
            affect_interpretation_allowed=False,
        )

    assert organism._semantic_extractor.extract_async.call_args.kwargs["turn_kind_hint"] == "self_report"
    assert organism._semantic_extractor.extract_async.call_args.kwargs[
        "affect_interpretation_allowed"
    ] is False
    assert update_profile.call_args.kwargs["learn_semantic_profile"] is False


def test_closed_world_report_route_is_forwarded_as_non_topic_learning_act():
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=True,
    ) == "other"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=True,
        deterministic_affect_report=False,
        closed_world_report=True,
    ) == "retrieval"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=True,
        closed_world_report=True,
    ) == "social"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        goal_means_decision=True,
    ) == "decision"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        affect_self_evidence_query=True,
    ) == "self_report"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        affect_self_integration_query=True,
    ) == "self_report"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=True,
        deterministic_affect_report=False,
        closed_world_report=False,
        affect_self_evidence_query=True,
    ) == "retrieval"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
    ) == ""
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        explicit_profile_learning_opt_out=True,
    ) == "instruction"


def test_historical_affect_followup_is_preserved_as_affect_related_follow_up():
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        affect_historical_followup_query=True,
    ) == "follow_up"


def test_auxiliary_affect_interpretation_requires_an_upstream_semantic_route():
    base = {
        "human_interaction": True,
        "deterministic_affect_report": False,
        "affect_self_integration_query": False,
        "affect_self_evidence_query": False,
        "affect_historical_followup_query": False,
    }
    assert _should_run_affect_semantic_learning(**base) is False
    assert _should_run_affect_semantic_learning(
        **{**base, "affect_self_integration_query": True}
    ) is True
    assert _should_run_affect_semantic_learning(
        **{**base, "affect_self_evidence_query": True}
    ) is True
    assert _should_run_affect_semantic_learning(
        **{**base, "affect_historical_followup_query": True}
    ) is True
    assert _should_run_affect_semantic_learning(
        **{**base, "deterministic_affect_report": True,
           "affect_self_integration_query": True}
    ) is False
    assert _should_run_affect_semantic_learning(
        **{**base, "human_interaction": False,
           "affect_historical_followup_query": True}
    ) is False


def test_post_turn_lifecycle_receives_selected_affect_route_not_global_permission():
    source = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "to_thread"
        and any(
            isinstance(arg, ast.Attribute)
            and arg.attr == "_run_full_post_turn_lifecycle"
            for arg in node.args
        )
    ]
    assert len(calls) == 1
    call = calls[0]
    route_kind_call = next(
        arg for arg in call.args
        if isinstance(arg, ast.Call)
        and isinstance(arg.func, ast.Name)
        and arg.func.id == "_semantic_turn_kind_for_route"
    )
    assert any(
        keyword.arg == "affect_historical_followup_query"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "_affect_historical_followup_query"
        for keyword in route_kind_call.keywords
    )
    permission_call = next(
        arg for arg in reversed(call.args)
        if isinstance(arg, ast.Call)
        and isinstance(arg.func, ast.Name)
        and arg.func.id == "_should_run_affect_semantic_learning"
    )
    assert {
        keyword.arg for keyword in permission_call.keywords
    } == {
        "human_interaction",
        "deterministic_affect_report",
        "affect_self_integration_query",
        "affect_self_evidence_query",
        "affect_historical_followup_query",
    }


def test_autobiographical_retrieval_is_forwarded_as_retrieval_for_learning():
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={
            "status": "classified", "kind": "autobiographical_retrieval",
        },
    ) == "retrieval"


def test_adjacent_semantic_follow_up_keeps_its_act_without_becoming_a_topic():
    turn_kind = _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "classified", "kind": "follow_up"},
        adjacent_context_selected=True,
    )
    assert turn_kind == "follow_up"

    llm_fn = Mock(side_effect=AssertionError("adjacent context already resolves this follow-up"))
    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=llm_fn)
    receipt = extractor._extract(
        "meaning",
        "The explanation of the immediately previous answer.",
        None,
        Mock(),
        "user_topic",
        "meaning-follow-up-turn",
        None,
        turn_kind,
    )

    llm_fn.assert_not_called()
    assert receipt["turn_kind"] == "follow_up"
    assert receipt["classification_source"] == "upstream_turn_contract"
    assert receipt["learning_status"] == "skipped_non_topic_turn"
    assert receipt["concepts_parsed"] == 0

    # A classified follow-up remains non-topic even if arbitration did not
    # need to select the adjacent-context fallback.
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "classified", "kind": "follow_up"},
    ) == "follow_up"

    uncertain_follow_up = _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
        adjacent_user_question_match=True,
    )
    assert uncertain_follow_up == "follow_up"
    uncertain_receipt = extractor._extract(
        "Meaning—what's on your mind?",
        "Clarification of the previous answer.",
        None,
        Mock(),
        "user_topic",
        "uncertain-adjacent-follow-up-turn",
        None,
        uncertain_follow_up,
    )
    assert uncertain_receipt["turn_kind"] == "follow_up"
    assert uncertain_receipt["parse_status"] == "not_needed_upstream_classification"
    assert uncertain_receipt["concepts_parsed"] == 0
    llm_fn.assert_not_called()

    # A directly classified topic keeps its ordinary learning path even when
    # the dialogue arbiter also attached prior context.
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
        adjacent_context_selected=True,
        adjacent_user_question_match=True,
    ) == "topic"


def test_semantic_selection_is_forwarded_to_post_turn_learning_as_follow_up():
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "classified", "kind": "selection"},
    ) == "follow_up"


def test_semantic_independent_topic_is_forwarded_as_a_fresh_topic():
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "classified", "kind": "independent_topic"},
    ) == "topic"


def test_dialogue_adjacent_selection_is_forwarded_to_post_turn_classifier():
    source = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_semantic_turn_kind_for_route"
    ]
    keyword = next(
        (item for call in calls for item in call.keywords
         if item.arg == "adjacent_context_selected"),
        None,
    )
    assert keyword is not None
    assert isinstance(keyword.value, ast.Call)
    assert isinstance(keyword.value.func, ast.Name)
    assert keyword.value.func.id == "bool"
    assert isinstance(keyword.value.args[0], ast.Call)
    assert isinstance(keyword.value.args[0].func, ast.Attribute)
    assert keyword.value.args[0].func.attr == "get"

    relation_keyword = next(
        (item for call in calls for item in call.keywords
         if item.arg == "adjacent_user_question_match"),
        None,
    )
    assert relation_keyword is not None
    assert isinstance(relation_keyword.value, ast.Call)
    assert isinstance(relation_keyword.value.func, ast.Name)
    assert relation_keyword.value.func.id == "bool"


def test_current_focus_route_skips_reclassifying_non_topic_turn_after_response():
    turn_kind = _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        current_cognitive_focus_query=True,
    )
    assert turn_kind == "other"

    llm_fn = Mock(side_effect=AssertionError("route already classifies the focus query"))
    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=llm_fn)
    receipt = extractor._extract(
        "What's on your mind right now?",
        "My current focus is: knowledge integration.",
        None,
        Mock(),
        "user_topic",
        "focus-query-turn",
        None,
        turn_kind,
    )

    llm_fn.assert_not_called()
    assert receipt["classification_source"] == "upstream_turn_contract"
    assert receipt["learning_status"] == "skipped_non_topic_turn"
    assert receipt["turn_kind"] == "other"


def test_semantic_social_affect_route_skips_reclassifying_checkin_after_response():
    turn_kind = _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        social_affect_status_query=True,
        closed_world_report=False,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
    )
    assert turn_kind == "social"

    llm_fn = Mock(side_effect=AssertionError("semantic route already classified a social check-in"))
    extractor = SemanticExtractor(semantic_memory=Mock(), llm_fn=llm_fn)
    receipt = extractor._extract(
        "Et en français, comment vas-tu aujourd'hui ?",
        "Mon état modélisé est positif.",
        None,
        Mock(),
        "user_topic",
        "social-affect-checkin-turn",
        None,
        turn_kind,
    )

    llm_fn.assert_not_called()
    assert receipt["classification_source"] == "upstream_turn_contract"
    assert receipt["learning_status"] == "skipped_non_topic_turn"
    assert receipt["turn_kind"] == "social"


def test_social_affect_route_is_forwarded_to_post_turn_semantic_classification():
    source = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_semantic_turn_kind_for_route"
    ]
    keyword = next(
        (item for call in calls for item in call.keywords
         if item.arg == "social_affect_status_query"),
        None,
    )

    assert keyword is not None
    assert isinstance(keyword.value, ast.Name)
    assert keyword.value.id == "_social_affect_status_query"


def test_current_focus_route_is_forwarded_to_post_turn_semantic_classification():
    source = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_semantic_turn_kind_for_route"
    ]
    keyword = next(
        (item for call in calls for item in call.keywords
         if item.arg == "current_cognitive_focus_query"),
        None,
    )

    assert keyword is not None
    assert isinstance(keyword.value, ast.Name)
    assert keyword.value.id == "_current_cognitive_focus_query"


def test_cross_lingual_semantic_act_is_used_only_when_upstream_confident():
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
    ) == "topic"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=True,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "classified", "kind": "topic"},
    ) == "retrieval"
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        semantic_turn_kind={"status": "uncertain", "kind": "uncertain"},
    ) == ""


def test_response_revision_route_skips_reclassifying_an_instruction_as_a_topic():
    assert _semantic_turn_kind_for_route(
        explicit_memory_recall=False,
        deterministic_affect_report=False,
        closed_world_report=False,
        response_format_revision=True,
    ) == "instruction"
