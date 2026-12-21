"""Current Brain-PC camera evidence must reach the final provider prompt."""

import ast
import inspect
import threading
import time

from cognition.persona_bridge import PersonaBridge
from cognition.presence_engine import FacePresenceState, PresenceEngine
from cognition.prompt_context_budget import fit_system_prompt_to_context


def test_camera_truth_and_same_turn_observation_are_protected_from_prompt_trimming():
    camera_truth = (
        "━━ LOCAL CAMERA TRUTH ━━\n"
        "Use only the current Brain-PC camera evidence.\n"
        "BRAIN-PC CAMERA STATUS: active; latest frame is 0.4s old; "
        "recent face-recognition result (0.8s old), recognized=Fred."
    )
    current_view = (
        "━━ WHAT YOU CURRENTLY SEE ━━\n"
        "A camera observation supplied for this turn says: recognized face Fred."
    )
    source_prompt = "Earlier persona/context " + ("unrelated material " * 500)
    source_prompt += "\n\n" + camera_truth + "\n\n" + current_view

    protected = PersonaBridge._protected_local_camera_prompt_sections(source_prompt)
    assert protected == [camera_truth, current_view]

    final_prompt, receipt = fit_system_prompt_to_context(
        source_prompt,
        "Who is visible in the current camera frame?",
        context_tokens=900,
        output_tokens=120,
        protected_tail="\n\n".join(protected),
    )
    assert receipt["protected_tail_preserved"] is True
    assert camera_truth in final_prompt
    assert current_view in final_prompt


def test_fresh_presence_engine_snapshot_is_available_for_prompt_context_only():
    engine = object.__new__(PresenceEngine)
    engine._lock = threading.Lock()
    now = time.time()
    engine._faces = {
        "face-1": FacePresenceState(
            face_id="face-1", face_name="Fred", is_active=True,
            last_seen_ts=now - 0.8,
        ),
        "face-2": FacePresenceState(
            face_id="face-2", face_name="Unknown", is_active=True,
            last_seen_ts=now - 1.2,
        ),
    }

    result = engine.current_prompt_snapshot(now=now)

    assert result["status"] == "current_confirmed"
    assert result["source"] == "presence_engine_from_brain_pc_camera"
    assert result["active_count"] == 2
    assert result["recognized_names"] == ["Fred"]
    assert result["age_seconds"] == 0.8


def test_presence_engine_snapshot_excludes_stale_or_inactive_faces():
    engine = object.__new__(PresenceEngine)
    engine._lock = threading.Lock()
    now = time.time()
    engine._faces = {
        "stale": FacePresenceState(
            face_id="stale", face_name="Fred", is_active=True,
            last_seen_ts=now - 7.0,
        ),
        "inactive": FacePresenceState(
            face_id="inactive", face_name="Alice", is_active=False,
            last_seen_ts=now - 0.2,
        ),
    }

    result = engine.current_prompt_snapshot(now=now)

    assert result["status"] == "not_currently_confirmed"
    assert result["active_count"] == 0
    assert result["recognized_names"] == []


def test_final_evidence_delivery_receipt_is_at_provider_handoff():
    source = inspect.getsourcefile(PersonaBridge)
    tree = ast.parse(open(source, encoding="utf-8").read())
    persona_bridge = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    method = next(
        node for node in persona_bridge.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_stream_with_full_lifecycle"
    )
    stages = [
        node for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_record_turn_stage"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "final_provider_prompt_evidence_delivery"
    ]
    assert len(stages) == 1
    stage = stages[0]
    assert "brain_pc_camera_context" in ast.unparse(stage)
    assert "external_research_context" in ast.unparse(stage)
    assert "source_context_sha256" in ast.unparse(stage)
    final_scope_call = next(
        node for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "append_and_fit_final_system_scope"
    )
    primary_input = next(
        node for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_record_turn_stage"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "primary_generation_input"
    )
    assert stage.lineno > final_scope_call.lineno
    assert stage.lineno < primary_input.lineno
    assert "final_provider_prompt_evidence_delivery" in ast.unparse(primary_input)


def test_presence_engine_context_is_scoped_into_human_prompt_and_protected():
    source = inspect.getsourcefile(PersonaBridge)
    tree = ast.parse(open(source, encoding="utf-8").read())
    persona_bridge = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    method = next(
        node for node in persona_bridge.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_append_live_evidence_context"
    )
    method_source = ast.unparse(method)
    assert "_local_presence_prompt_context" in method_source
    assert "presence_engine_prompt_context" in method_source
    assert "turn_id=audit_turn_id" in method_source
    assert "━━ CURRENT CO-PRESENCE SIGNAL ━━" in inspect.getsource(
        PersonaBridge._local_presence_prompt_context
    )
    assert "━━ CURRENT CO-PRESENCE SIGNAL ━━" in inspect.getsource(
        PersonaBridge._protected_local_camera_prompt_sections
    )
