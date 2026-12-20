import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from core.turn_execution_context import current_turn_id, normalize_turn_id


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "runtime_python_execution_audit_under_test",
    ROOT / "scripts" / "audit_runtime_python_execution.py",
)
audit = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = audit
SPEC.loader.exec_module(audit)

WRAPPER_SPEC = importlib.util.spec_from_file_location(
    "llm_call_audit_under_test",
    ROOT / "scripts" / "audit_llm_calls.py",
)
wrapper = importlib.util.module_from_spec(WRAPPER_SPEC)
sys.modules[WRAPPER_SPEC.name] = wrapper
WRAPPER_SPEC.loader.exec_module(wrapper)


def test_active_turn_id_reads_only_safe_contextvar_identity():
    token = current_turn_id.set("lumina-turn-123")
    try:
        assert audit._active_turn_id() == "lumina-turn-123"
    finally:
        current_turn_id.reset(token)


def test_turn_id_normalization_rejects_free_text_and_oversized_values():
    assert normalize_turn_id("caller-turn_7:slot.2") == "caller-turn_7:slot.2"
    assert normalize_turn_id("turn id with spaces") == ""
    assert normalize_turn_id("x" * 121) == ""


def test_per_turn_file_counts_and_module_imports_are_distinguished():
    audit.turn_file_calls.clear()
    audit.turn_module_calls.clear()
    audit._record_call("cognition/sample.py", False, "turn-a")
    audit._record_call("cognition/sample.py", True, "turn-a")

    assert audit.turn_file_calls["turn-a"]["cognition/sample.py"] == 2
    assert audit.turn_module_calls["turn-a"]["cognition/sample.py"] == 1


def test_turn_history_is_bounded():
    old_max = audit.MAX_AUDIT_TURNS
    audit.MAX_AUDIT_TURNS = 2
    audit.turn_file_calls.clear()
    audit.turn_module_calls.clear()
    try:
        for turn_id in ("turn-a", "turn-b", "turn-c"):
            audit._record_call("cognition/sample.py", False, turn_id)
        assert list(audit.turn_file_calls) == ["turn-b", "turn-c"]
        assert list(audit.turn_module_calls) == ["turn-b", "turn-c"]
    finally:
        audit.MAX_AUDIT_TURNS = old_max
        audit.turn_file_calls.clear()
        audit.turn_module_calls.clear()


def test_audit_profile_accepts_only_full_git_revision_hashes(monkeypatch):
    expected = "a" * 40
    monkeypatch.setenv("LUMINA_AUDIT_GIT_COMMIT", expected)
    assert audit._audit_git_commit() == expected

    monkeypatch.setenv("LUMINA_AUDIT_GIT_COMMIT", "main")
    assert audit._audit_git_commit() is None


def test_cmd_audit_launcher_binds_profile_to_repository_revision():
    launcher = (ROOT / "start.bat").read_text(encoding="utf-8")
    audit_branch = launcher.split(
        'if /I "%LUMINA_MODULE_EXECUTION_AUDIT%"=="1" (', 1
    )[1].split("\n) else (", 1)[0]

    assert "git rev-parse HEAD" in audit_branch
    assert "LUMINA_AUDIT_GIT_COMMIT" in audit_branch
    assert "LUMINA_MODULE_AUDIT_OUTPUT" in audit_branch
    assert "scripts\\audit_llm_calls.py app.py" in audit_branch


def test_python_audit_wrapper_refreshes_stale_launch_identity(monkeypatch, tmp_path):
    expected = "b" * 40
    monkeypatch.setenv("LUMINA_AUDIT_GIT_COMMIT", "c" * 40)
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        if command[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(stdout=f"{expected}\n")
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(wrapper.subprocess, "run", fake_run)
    identity = wrapper._capture_audit_launch_identity(tmp_path)

    assert identity == {
        "launch_revision": expected,
        "brain_source_dirty_at_launch": False,
    }
    assert os.environ.get("LUMINA_AUDIT_GIT_COMMIT") == expected
    assert os.environ.get("LUMINA_AUDIT_BRAIN_SOURCE_DIRTY") == "0"
    assert len(calls) == 2


def test_python_audit_wrapper_clears_stale_revision_when_git_unavailable(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMINA_AUDIT_GIT_COMMIT", "d" * 40)

    def failed_run(_command, **_kwargs):
        raise OSError("git unavailable")

    monkeypatch.setattr(wrapper.subprocess, "run", failed_run)
    identity = wrapper._capture_audit_launch_identity(tmp_path)

    assert identity == {
        "launch_revision": None,
        "brain_source_dirty_at_launch": None,
    }
    assert os.environ.get("LUMINA_AUDIT_GIT_COMMIT") is None
    assert os.environ.get("LUMINA_AUDIT_BRAIN_SOURCE_DIRTY") == "unknown"


def test_module_execution_profile_is_unique_per_writer_pid(tmp_path):
    configured = tmp_path / "runtime_python_execution.json"

    first = wrapper._module_execution_profile_path(
        tmp_path, process_id=101, configured_path=configured,
    )
    second = wrapper._module_execution_profile_path(
        tmp_path, process_id=202, configured_path=configured,
    )

    assert first == tmp_path / "runtime_python_execution.101.json"
    assert second == tmp_path / "runtime_python_execution.202.json"
    assert first != second


def test_module_execution_profile_resolves_relative_config_under_repo(tmp_path):
    profile = wrapper._module_execution_profile_path(
        tmp_path, process_id=101,
        configured_path=Path("logs") / "runtime_python_execution.json",
    )

    assert profile == (tmp_path / "logs" / "runtime_python_execution.101.json").resolve()
