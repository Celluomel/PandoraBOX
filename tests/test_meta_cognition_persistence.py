"""Persistence behavior for pre-response metacognitive checks."""
from __future__ import annotations

from cognition.meta_cognition import MetaCognition


def test_pre_response_does_not_save_when_no_observation_was_added(tmp_path):
    meta = MetaCognition(str(tmp_path / "metacognition.json"))
    saves = []
    meta._save = lambda: saves.append("save")

    directive = meta.pre_response_directive(
        emotional_state={"anxiety": 0.1, "frustration": 0.1},
        recent_contradictions=0,
        low_energy=False,
    )

    assert directive == ""
    assert saves == []


def test_pre_response_persists_new_observation(tmp_path):
    meta = MetaCognition(str(tmp_path / "metacognition.json"))
    saves = []
    meta._save = lambda: saves.append("save")

    directive = meta.pre_response_directive(
        emotional_state={"anxiety": 0.9},
        recent_contradictions=0,
        low_energy=False,
    )

    assert "anxious" in directive
    assert len(meta._log) == 1
    assert saves == ["save"]


def test_pre_response_low_energy_directive_does_not_persist_unchanged_log(tmp_path):
    meta = MetaCognition(str(tmp_path / "metacognition.json"))
    saves = []
    meta._save = lambda: saves.append("save")

    directive = meta.pre_response_directive(
        emotional_state={},
        recent_contradictions=0,
        low_energy=True,
    )

    assert "cognitive energy is low" in directive
    assert meta._log == []
    assert saves == []
