import json
from types import SimpleNamespace

from cognition.aspirational_self import AspirationalSelf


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

