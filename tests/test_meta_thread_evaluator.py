from types import SimpleNamespace

from cognition.meta_thread_evaluator import MetaThreadEvaluator
from cognition.thought_thread_engine import ThoughtThreadEngine, TTEContext


def _thread(**overrides):
    values = {
        "id": "thread-private-id",
        "topic": "Développer une compréhension du sujet",
        "goal": "Développer une compréhension durable",
        "planned_actions": ["Review evidence and build a report"],
        "history": [
            {"confidence": 0.99, "action_status": "planned_not_executed"}
            for _ in range(8)
        ],
        "confidence": 0.99,
        "dissonance": 0.1,
        "current_state": {},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_scheduler_history_does_not_claim_goal_alignment_progress_or_calibration():
    thread = _thread()
    original_confidence = thread.confidence
    original_actions = list(thread.planned_actions)
    selection = SimpleNamespace(dominant=thread, secondary=[])

    evaluator = MetaThreadEvaluator()
    report = evaluator.evaluate(selection, [thread])
    assessment = report.dominant_assessment

    assert assessment.goal_alignment is None
    assert assessment.progress_rate is None
    assert assessment.confidence_calibration is None
    assert assessment.drift_score is None
    assert assessment.quality_score is None
    assert assessment.evidence_status == "no_terminal_action_receipt"
    assert assessment.goal_outcome_status == "unverified"
    assert assessment.is_stalled is None
    assert assessment.is_overclaiming is None
    assert report.overall_quality is None
    assert report.evidence_status == "goal_effect_unverified"
    assert evaluator.summary()["recent_stalls_unverified"] == 1
    assert "no terminal action receipt" in assessment.directive
    assert "well-calibrated" not in report.meta_directive
    assert thread.confidence == original_confidence
    assert thread.planned_actions == original_actions


def test_action_execution_receipts_are_distinguished_from_goal_effect():
    thread = _thread(current_state={"action_receipts": [
        {"execution_id": "exec-1", "action": "memory_recall", "success": True},
        {"execution_id": "exec-1", "action": "memory_recall", "success": True},
        {"execution_id": "exec-2", "action": "self_question", "success": False},
        {"execution_id": "invalid", "success": True},
    ]})
    selection = SimpleNamespace(dominant=thread, secondary=[])

    report = MetaThreadEvaluator().evaluate(selection, [thread])
    assessment = report.dominant_assessment

    assert assessment.action_receipt_count == 2
    assert assessment.action_success_count == 1
    assert assessment.action_failure_count == 1
    assert assessment.evidence_status == "action_execution_only"
    assert assessment.goal_outcome_status == "unverified"
    assert "goal effect remains unverified" in assessment.observation
    assert "broader goal was achieved" in assessment.directive
    assert report.overall_quality is None


def test_meta_evaluator_consumes_the_canonical_tte_resolution_receipt(tmp_path):
    engine = ThoughtThreadEngine(str(tmp_path / "threads.json"))
    context = TTEContext()
    thread = engine.spawn_thread(context, {"topic": "evidence", "goal": "verify"})
    evaluator = MetaThreadEvaluator()

    engine.resolve_thread(thread, context, success=True)
    without_ref = evaluator._assess_thread(thread, is_dominant=True)
    assert without_ref.goal_outcome_status == "unverified"

    engine.resolve_thread(
        thread, context, success=True, evidence_ref="outcome-ref-incomplete"
    )
    incomplete = evaluator._assess_thread(thread, is_dominant=True)
    assert incomplete.goal_outcome_status == "unverified"

    engine.resolve_thread(
        thread, context, success=True, evidence_ref="outcome-ref-1",
        outcome_statement="The stated criterion was observed and met.",
        outcome_confidence=0.9,
    )
    success = evaluator._assess_thread(thread, is_dominant=True)
    assert success.goal_outcome_status == "verified_success"
    assert success.evidence_status == "goal_outcome_receipt_present"

    engine.resolve_thread(
        thread, context, success=False, evidence_ref="outcome-ref-2",
        outcome_statement="The stated criterion was observed and not met.",
        outcome_confidence=0.85,
    )
    failure = evaluator._assess_thread(thread, is_dominant=True)
    assert failure.goal_outcome_status == "verified_failure"
    assert failure.evidence_status == "goal_outcome_receipt_present"
