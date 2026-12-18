import json
import hashlib

from cognition.identity_grounding import IdentityGrounding
from cognition.persona_bridge import _prompt_assembly_dependencies


def test_self_correction_event_persists_its_source_turn_and_is_retrievable(tmp_path):
    grounding = IdentityGrounding(persona_dir=str(tmp_path))
    grounding.record_interaction_evidence(
        user_input="That missed the point.",
        response="I will correct the answer.",
        correction={
            "feedback_kind": "correction",
            "id": "correction-rule-1",
            "confidence": 0.58,
            "rule": "Answer the user's stated objective first.",
        },
        turn_id="turn-correction-17",
    )

    stored = json.loads(grounding.path.read_text(encoding="utf-8"))
    event = stored["autobiographical_timeline"][-1]
    assert event["kind"] == "self_correction"
    assert event["source_turn_id"] == "turn-correction-17"

    context, receipt = grounding.autobiographical_event_context()
    assert receipt["status"] == "injected"
    assert receipt["record_count"] == 1
    assert receipt["source_turn_ids_present"] == 1
    assert receipt["timestamped_record_count"] == 1
    assert receipt["unprovenanced_record_count"] == 0
    assert receipt["context_sha256"] == hashlib.sha256(context.encode("utf-8")).hexdigest()
    assert "kind=self_correction" in context
    assert "source_turn_id=turn-correction-17" in context
    assert "Answer the user's stated objective first." in context


def test_empty_self_event_ledger_is_explicitly_empty(tmp_path):
    grounding = IdentityGrounding(persona_dir=str(tmp_path))

    context, receipt = grounding.autobiographical_event_context()

    assert receipt["status"] == "empty"
    assert receipt["record_count"] == 0
    assert "No timestamped, source-linked internal event record is currently available" in context
    assert "A present focus, aspiration, drive, goal, plan" in context
    assert "does not establish that a related dated event occurred" in context
    assert receipt["context_sha256"] == hashlib.sha256(context.encode("utf-8")).hexdigest()


def test_timestamped_event_without_source_turn_is_not_recallable(tmp_path):
    grounding = IdentityGrounding(persona_dir=str(tmp_path))
    grounding.path.parent.mkdir(parents=True, exist_ok=True)
    grounding.path.write_text(json.dumps({
        "autobiographical_timeline": [{
            "id": "legacy-event-1",
            "kind": "agency_transition",
            "observed_at": 1790000000.0,
            "status": "observed",
            "summary": "An old, unlinked event",
        }],
    }), encoding="utf-8")

    context, receipt = grounding.autobiographical_event_context()

    assert receipt["status"] == "empty"
    assert receipt["record_count"] == 0
    assert receipt["timestamped_record_count"] == 1
    assert receipt["unprovenanced_record_count"] == 1
    assert "legacy-event-1" not in context
    assert "No timestamped, source-linked internal event record is currently available" in context


def test_prompt_assembly_receipt_consumes_injected_autobiographical_events():
    dependencies = _prompt_assembly_dependencies({
        "autobiographical_event_context": {
            "status": "injected",
            "output_fingerprint": "event-context-fingerprint",
            "output_quality": "present_redacted",
        },
    })

    assert "autobiographical_event_context" in dependencies


def test_prompt_assembly_receipt_consumes_explicit_empty_event_evidence():
    dependencies = _prompt_assembly_dependencies({
        "autobiographical_event_context": {
            "status": "injected_empty",
            "output_fingerprint": "empty-event-context-fingerprint",
            "output_quality": "present_redacted",
        },
    })

    assert "autobiographical_event_context" in dependencies
