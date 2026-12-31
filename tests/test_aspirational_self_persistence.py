import json
from types import SimpleNamespace

import pytest

from cognition.aspirational_self import (
    Aspiration,
    AspirationalSelf,
    ProtoAspiration,
)


def test_load_recomputes_aspiration_tension_from_current_and_desired(tmp_path, monkeypatch):
    state_path = tmp_path / "aspirational_self.json"
    state_path.write_text(
        json.dumps(
            {
                "aspirations": {
                    "epistemic": {
                        "domain": "epistemic",
                        "description": "Build a grounded account",
                        "state_current": 0.6,
                        "state_desired": 1.0,
                        "tension": 0.75,
                        "emotional_charge": "curiosity",
                        "origin_story": "test fixture",
                    },
                    "completed": {
                        "domain": "memory",
                        "description": "Keep the derived gap at zero",
                        "state_current": 0.9,
                        "state_desired": 0.8,
                        "tension": 0.7,
                        "emotional_charge": "neutral",
                        "origin_story": "test fixture",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(AspirationalSelf, "PERSIST_PATH", state_path)

    model = AspirationalSelf(SimpleNamespace())

    assert model.aspirations["epistemic"].tension == 0.4
    assert model.aspirations["completed"].tension == 0.0
    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["aspirations"]["epistemic"]["tension"] == 0.4
    assert persisted["aspirations"]["completed"]["tension"] == 0.0


def test_proto_promotion_creates_tension_as_the_derived_state_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(
        AspirationalSelf, "PERSIST_PATH", tmp_path / "aspirational_self.json"
    )
    model = AspirationalSelf(SimpleNamespace())
    model._proto["reasoning"] = ProtoAspiration(
        domain="reasoning",
        contexts=["a", "b", "c"],
        total_signals=3,
        dream_cycles_seen=1,
        avg_intensity=0.4,
        dominant_emotion="negative",
    )

    model._promote_protos()

    aspiration = model.aspirations["reasoning"]
    assert aspiration.state_current == 0.6
    assert aspiration.state_desired == 0.8
    assert aspiration.tension == pytest.approx(0.2)


def test_reinforcing_proto_updates_target_without_breaking_tension_invariant(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        AspirationalSelf, "PERSIST_PATH", tmp_path / "aspirational_self.json"
    )
    model = AspirationalSelf(SimpleNamespace())
    model.aspirations["reasoning"] = Aspiration(
        domain="reasoning",
        description="Build deeper reasoning",
        state_current=0.6,
        state_desired=0.8,
        tension=0.2,
        emotional_charge="curiosity",
        origin_story="test fixture",
    )
    model._proto["reasoning"] = ProtoAspiration(
        domain="reasoning",
        contexts=["a", "b", "c"],
        total_signals=6,
        dream_cycles_seen=1,
        avg_intensity=0.5,
        dominant_emotion="negative",
    )

    model._promote_protos()

    aspiration = model.aspirations["reasoning"]
    assert aspiration.state_desired == pytest.approx(0.85)
    assert aspiration.tension == pytest.approx(0.25)
    assert aspiration.tension == pytest.approx(
        max(0.0, aspiration.state_desired - aspiration.state_current)
    )


def test_insurmountable_revision_keeps_target_bounded_and_gap_consistent(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        AspirationalSelf, "PERSIST_PATH", tmp_path / "aspirational_self.json"
    )
    model = AspirationalSelf(SimpleNamespace())
    aspiration = Aspiration(
        domain="reasoning",
        description="Build deeper reasoning",
        state_current=0.9,
        state_desired=1.0,
        tension=0.1,
        emotional_charge="urgency",
        origin_story="test fixture",
        tension_history=[(1.0, 0.9), (2.0, 0.92), (3.0, 0.95)],
    )
    model.aspirations["reasoning"] = aspiration

    model._revise_insurmountable()

    assert 0.0 <= aspiration.state_desired <= 1.0
    assert aspiration.tension == pytest.approx(
        max(0.0, aspiration.state_desired - aspiration.state_current)
    )

