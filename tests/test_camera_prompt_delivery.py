"""Current Brain-PC camera evidence must reach the final provider prompt."""

import ast
import inspect
import threading
import textwrap
import time
from types import SimpleNamespace
from unittest.mock import patch

from cognition.persona_bridge import PersonaBridge
from cognition.presence_engine import FacePresenceState, PresenceEngine
from cognition.prompt_context_budget import fit_system_prompt_to_context
from managers.vision_manager import NARRATIVE_PROMPT, PerceptionLoop, StreamingVisionManager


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


def test_prompt_explains_text_only_camera_input_and_protects_that_contract():
    source = inspect.getsource(PersonaBridge._append_live_evidence_context)
    assert "no raw camera pixels, still-image payload, or video stream" in source
    assert "only through the timestamped text reports in this prompt" in source
    assert "Never invent visual details" in source

    camera_truth = (
        "━━ LOCAL CAMERA TRUTH ━━\n"
        "BRAIN-PC CAMERA STATUS: active; latest frame is 0.4s old; "
        "recent face-recognition result, recognized=Fred."
    )
    modality = (
        "━━ CAMERA INPUT MODALITY ━━\n"
        "This language-model request contains no raw camera pixels, still-image payload, "
        "or video stream. Camera information reaches you only through the timestamped "
        "text reports in this prompt."
    )
    scene = (
        "━━ WHAT YOU CURRENTLY SEE ━━\n"
        "The fresh text report describes Fred seated at a desk."
    )
    prompt = "base\n\n" + camera_truth + "\n\n" + modality + "\n\n" + scene
    protected = PersonaBridge._protected_local_camera_prompt_sections(prompt)

    assert protected == [camera_truth, modality, scene]
    final_prompt, receipt = fit_system_prompt_to_context(
        prompt,
        "Are you receiving a camera snapshot?",
        context_tokens=900,
        output_tokens=120,
        protected_tail="\n\n".join(protected),
    )
    assert receipt["protected_tail_preserved"] is True
    assert modality in final_prompt


def test_camera_context_stage_emits_private_fingerprint_for_downstream_consumers():
    tree = ast.parse(textwrap.dedent(
        inspect.getsource(PersonaBridge._append_live_evidence_context)
    ))
    camera_stage = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_record_turn_stage"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "brain_pc_camera_context"
    )
    output = next(keyword.value for keyword in camera_stage.keywords if keyword.arg == "output")
    output_source = ast.unparse(output)

    assert "_prompt_fragment_receipt(camera_context)" in output_source
    assert "description" not in output_source


def _vision_context(*, active, description=None, scene_age=None, now=None):
    now = time.time() if now is None else now
    vision = object.__new__(StreamingVisionManager)
    vision.camera_active = active
    vision.face_detection_enabled = False
    vision.frame_updated_at = now - 0.4 if active else 0.0
    vision.last_face_detection_at = 0.0

    class WorkingMemory:
        def get_raw(self):
            current = None
            if description is not None:
                current = {
                    "description": description,
                    "updated_at_unix": now - scene_age if scene_age is not None else None,
                }
            return {"current": current}

    vision.working_memory = WorkingMemory()
    return vision.get_visual_context_for_prompt()


def test_camera_prompt_distinguishes_fresh_stale_and_missing_scene_description():
    fresh = _vision_context(
        active=True, description="Fred is seated at a desk beside a monitor.", scene_age=2.0
    )
    assert "current generated observation, 2.0s old" in fresh
    assert "Fred is seated at a desk beside a monitor." in fresh

    stale = _vision_context(
        active=True, description="Fred is seated at a desk.", scene_age=45.0
    )
    assert "cached/stale observation" in stale
    assert "does not establish what is visible now" in stale

    missing = _vision_context(active=True)
    assert "unavailable; no generated scene description" in missing
    assert "Face-recognition output, co-presence" in missing


def test_camera_scene_observation_is_not_called_current_when_camera_is_inactive():
    context = _vision_context(
        active=False, description="A red mug is on the desk.", scene_age=1.0
    )
    assert "cached/stale observation" in context
    assert "A red mug is on the desk." in context
    assert "does not establish what is visible now" in context


def test_failed_vision_provider_response_is_not_saved_as_scene_description():
    loop = object.__new__(PerceptionLoop)
    loop._vm = SimpleNamespace(
        get_frame_as_base64=lambda _frame: "encoded-frame",
        llm=SimpleNamespace(
            generate_with_vision=lambda **_kwargs: {
                "text": "Error: LM Studio status 400", "success": False,
            }
        ),
        lava_model="qwen4-35b-a3b-uncensored",
    )
    with patch(
        "managers.settings_manager.config",
        SimpleNamespace(VISION_LLM_MODE="direct"),
    ):
        assert loop._get_narrative(object()) is None


def test_scene_description_prompt_requests_neutral_visible_facts():
    prompt = NARRATIVE_PROMPT.casefold()

    assert "visible physical scene" in prompt
    assert "do not use first person" in prompt
    assert "infer emotions or intentions" in prompt
    assert "clearly visible" in prompt


def test_legacy_persisted_provider_error_is_not_presented_as_camera_observation():
    context = _vision_context(
        active=True, description="Error: LM Studio status 400", scene_age=1_266_678.9
    )

    assert "unavailable; no generated scene description" in context
    assert "LM Studio status 400" not in context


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


def test_presence_prompt_names_what_presence_engine_knows_and_does_not_know():
    engine = object.__new__(PresenceEngine)
    engine._lock = threading.Lock()
    now = time.time()
    engine._faces = {
        "face-1": FacePresenceState(
            face_id="face-1", face_name="Fred", is_active=True,
            last_seen_ts=now - 0.8,
        ),
    }
    vision = SimpleNamespace(presence_engine=engine)
    app_state = SimpleNamespace(vision=vision)

    with patch("core.state.state", app_state):
        prompt_context, receipt = PersonaBridge._local_presence_prompt_context()

    assert "PresenceEngine confirms 1 currently tracked face(s) (Fred" in prompt_context
    assert "same Brain-PC camera" in prompt_context
    assert "not a scene description" in prompt_context
    assert receipt["status"] == "current_confirmed"
    assert receipt["recognized_name_count"] == 1

    engine._faces["face-1"].last_seen_ts = now - 20.0
    with patch("core.state.state", app_state):
        prompt_context, receipt = PersonaBridge._local_presence_prompt_context()
    assert "no fresh confirmed co-presence" in prompt_context
    assert "does not establish that the camera image is empty" in prompt_context
    assert receipt["status"] == "not_currently_confirmed"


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
