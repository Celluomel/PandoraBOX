"""Opt-in, path-only Python execution audit for one Lumina process session.

Enable through start.bat with LUMINA_MODULE_EXECUTION_AUDIT=1. This records
which repository .py files execute Python code, not source text, arguments,
locals, prompts, sensor payloads, or return values.
"""
from __future__ import annotations

import atexit
import faulthandler
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import threading
import time
from collections import Counter


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = Path(os.environ.get(
    "LUMINA_MODULE_AUDIT_OUTPUT", str(ROOT / "logs" / "runtime_python_execution.json")
)).resolve()
EXCLUDED_DIRS = {
    ".git", ".venv", "venv", "body_venv", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache",
}
TEST_OR_TOOL_DIRS = {"tests", "scripts", "tools", "archive", "artifacts"}
file_calls: Counter[str] = Counter()
module_calls: Counter[str] = Counter()
relative_path_cache: dict[str, str | None] = {}
turn_file_calls: dict[str, Counter[str]] = {}
turn_module_calls: dict[str, Counter[str]] = {}
MAX_AUDIT_TURNS = 32
last_flush = 0.0
_turn_context_var = None


def _audit_git_commit() -> str | None:
    """Return only a full revision hash supplied by the PID-safe launcher."""
    value = os.environ.get("LUMINA_AUDIT_GIT_COMMIT", "").strip().lower()
    return value if re.fullmatch(r"[0-9a-f]{40,64}", value) else None


def _repo_relative(filename: str) -> str | None:
    cached = relative_path_cache.get(filename)
    if filename in relative_path_cache:
        return cached
    try:
        absolute = Path(os.path.abspath(filename))
        relative = absolute.relative_to(ROOT)
    except (OSError, ValueError):
        relative_path_cache[filename] = None
        return None
    if relative.suffix.lower() != ".py" or {
        part.casefold() for part in relative.parts
    }.intersection(EXCLUDED_DIRS):
        relative_path_cache[filename] = None
        return None
    value = relative.as_posix()
    relative_path_cache[filename] = value
    return value


def _repository_python_files() -> list[str]:
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--", "*.py"],
            cwd=ROOT, capture_output=True, text=True, timeout=10, check=True,
        )
        files = {
            line.strip().replace("\\", "/")
            for line in result.stdout.splitlines()
            if line.strip().lower().endswith(".py")
        }
    except (OSError, subprocess.SubprocessError):
        # Fallback for exported source trees without Git metadata. Prune
        # generated environments and caches before descending into them.
        files = set()
        excluded = {item.casefold() for item in EXCLUDED_DIRS}
        for current, directories, filenames in os.walk(ROOT, topdown=True):
            directories[:] = [name for name in directories if name.casefold() not in excluded]
            for filename in filenames:
                if filename.casefold().endswith(".py"):
                    files.add(Path(current, filename).relative_to(ROOT).as_posix())
    return sorted(files | set(file_calls))


def _scope(path: str) -> str:
    parts = {part.casefold() for part in Path(path).parts}
    if "body_runtime_host" in parts:
        return "body_runtime_code"
    if TEST_OR_TOOL_DIRS.intersection(parts):
        return "test_or_tool"
    return "brain_or_shared_library"


def _active_turn_id() -> str:
    """Read only the opaque ContextVar identity; never inspect frame locals."""
    global _turn_context_var
    if _turn_context_var is None:
        module = sys.modules.get("core.turn_execution_context")
        _turn_context_var = getattr(module, "current_turn_id", None) if module else None
    if _turn_context_var is None:
        return ""
    try:
        value = _turn_context_var.get()
    except Exception:
        return ""
    return value if isinstance(value, str) and len(value) <= 120 else ""


def _record_call(path: str, module_body: bool, turn_id: str = "") -> None:
    file_calls[path] += 1
    if module_body:
        module_calls[path] += 1
    if not turn_id:
        return
    if turn_id not in turn_file_calls:
        turn_file_calls[turn_id] = Counter()
        turn_module_calls[turn_id] = Counter()
        while len(turn_file_calls) > MAX_AUDIT_TURNS:
            oldest = next(iter(turn_file_calls))
            turn_file_calls.pop(oldest, None)
            turn_module_calls.pop(oldest, None)
    turn_file_calls[turn_id][path] += 1
    if module_body:
        turn_module_calls[turn_id][path] += 1


def _profile(frame, event, arg):
    del arg
    if event != "call":
        return
    relative = _repo_relative(frame.f_code.co_filename)
    if relative is None:
        return
    _record_call(
        relative,
        frame.f_code.co_name == "<module>",
        _active_turn_id(),
    )
    global last_flush
    now = time.monotonic()
    if now - last_flush >= 30:
        last_flush = now
        _write_report()


def _write_report() -> None:
    files = _repository_python_files()
    executed = sorted(file_calls)
    unexecuted = sorted(set(files) - set(executed))
    report = {
        "schema": "lumina_python_execution_audit.v1",
        "scope": "current app.py process and its Python threads; subprocesses are separate",
        "created_at_unix": time.time(),
        "pid": os.getpid(),
        "git_commit": _audit_git_commit(),
        "profiling_enabled": True,
        "overhead_note": "sys.setprofile observes Python function/module calls; use for audit sessions only",
        "scope_note": "Scope labels classify source paths; every listed execution occurred in this app.py process and its Python threads.",
        "repository_python_files": len(files),
        "executed_file_count": len(executed),
        "unexecuted_file_count": len(unexecuted),
        "executed_files": [
            {"path": path, "module_body_executions": module_calls.get(path, 0),
             "python_call_events": file_calls[path],
             "scope": _scope(path)}
            for path in executed
        ],
        "turn_execution_summaries": [
            {
                "turn_id": turn_id,
                "executed_file_count": len(calls),
                "python_call_events": sum(calls.values()),
                "executed_files": [
                    {
                        "path": path,
                        "module_body_executions": turn_module_calls.get(turn_id, {}).get(path, 0),
                        "python_call_events": count,
                        "scope": _scope(path),
                    }
                    for path, count in sorted(calls.items())
                ],
            }
            for turn_id, calls in turn_file_calls.items()
        ],
        "unexecuted_files": unexecuted,
        "limitations": [
            "A file absent from this report may be optional, platform-specific, or scenario-gated; absence alone is not a defect.",
            "A call event proves code execution, not correct output or useful downstream effect.",
            "The module body count distinguishes module import/execution from calls into an already imported module.",
            "Per-turn records are correlated by an opaque ContextVar turn ID; background tasks that inherit the context remain attributed to their originating turn.",
            "A per-turn file call proves execution in that turn context, not correctness or usefulness of its output; use turn receipts for causal outputs.",
        ],
    }
    try:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        temporary = OUTPUT.with_suffix(OUTPUT.suffix + ".tmp")
        temporary.write_text(json.dumps(report, indent=2), encoding="utf-8")
        os.replace(temporary, OUTPUT)
    except OSError as exc:
        print(f"[module-audit] Could not write report: {type(exc).__name__}", file=sys.stderr)


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: audit_runtime_python_execution.py app.py [app args...]", file=sys.stderr)
        return 2
    target = Path(sys.argv[1]).resolve()
    if not target.is_file() or target.suffix.lower() != ".py":
        print("Audit target must be an existing Python file.", file=sys.stderr)
        return 2
    try:
        stack_dump_seconds = float(os.environ.get("LUMINA_AUDIT_STACK_DUMP_SECONDS", "0"))
    except (TypeError, ValueError):
        stack_dump_seconds = 0.0
    if stack_dump_seconds > 0:
        faulthandler.dump_traceback_later(
            max(5.0, min(stack_dump_seconds, 3600.0)), repeat=True, file=sys.stderr,
        )

    atexit.register(_write_report)
    sys.path.insert(0, str(ROOT))
    sys.argv = [str(target), *sys.argv[2:]]
    sys.setprofile(_profile)
    threading.setprofile(_profile)
    try:
        runpy.run_path(str(target), run_name="__main__")
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
        _write_report()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
