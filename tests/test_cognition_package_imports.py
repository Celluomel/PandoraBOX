"""The cognition package must keep leaf imports independent of the full stack."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _run_python(source: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-c", source],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def test_importing_leaf_module_does_not_eagerly_load_faiss_or_ai_system() -> None:
    result = _run_python(
        "import sys; import cognition.self_description; "
        "print('ai_system_loaded=', 'cognition.ai_system' in sys.modules); "
        "print('faiss_loaded=', any(name == 'faiss' or name.startswith('faiss.') "
        "for name in sys.modules))"
    )

    assert result.returncode == 0, result.stderr
    assert "ai_system_loaded= False" in result.stdout
    assert "faiss_loaded= False" in result.stdout


def test_package_level_exports_remain_available_on_demand() -> None:
    result = _run_python(
        "from cognition import EmotionalStateManager, STAGE_PROFILES, goal_semantics; "
        "assert EmotionalStateManager.__name__ == 'EmotionalStateManager'; "
        "assert isinstance(STAGE_PROFILES, dict); "
        "assert goal_semantics.__name__ == 'cognition.goal_semantics'; "
        "print('compatibility-ok')"
    )

    assert result.returncode == 0, result.stderr
    assert "compatibility-ok" in result.stdout
