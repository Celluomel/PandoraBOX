import json

from cognition.societal_awareness import SocietalAwarenessEngine


def test_societal_ripple_history_persists_category_without_raw_user_text(tmp_path):
    marker = "NOVA-QUARTZ-PRIVATE-TEST"
    user_text = (
        f"Please explain this temporary fictional label {marker}. "
        "Do not save it as a durable fact about me. "
        + "This is a test of broad educational impact, not a personal profile. " * 4
    )
    path = tmp_path / "societal_awareness.json"

    engine = SocietalAwarenessEngine(path=str(path))
    ripple = engine.assess_ripple(user_text)
    assert ripple.ripple_type == "education"
    engine.record_outcome(ripple, "A short educational response.")

    persisted_text = path.read_text(encoding="utf-8")
    persisted = json.loads(persisted_text)
    assert marker not in persisted_text
    assert persisted["ripple_history"][-1]["note"] == ""
    assert persisted["ripple_history"][-1]["domain"] == "education"
    assert persisted["positive_contributions"][-1]["summary"] == "education"
