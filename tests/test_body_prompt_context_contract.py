from cognition.persona_bridge import _normalize_body_prompt_context_bundle


def test_body_prompt_context_bundle_preserves_typed_evidence_and_scope():
    bundle, receipt = _normalize_body_prompt_context_bundle(
        {
            "current_observation": True,
            "evidence": "ultrasonic live: front_left 0.8m",
            "scope": {"sensor": "ultrasonic"},
        },
        body_observation_requested=False,
    )

    assert bundle == {
        "current_observation": True,
        "evidence": "ultrasonic live: front_left 0.8m",
        "scope": {"sensor": "ultrasonic"},
    }
    assert receipt["status"] == "valid_bundle"


def test_unscoped_legacy_body_text_is_discarded_for_general_dialogue():
    bundle, receipt = _normalize_body_prompt_context_bundle(
        "stale body sensor snapshot",
        body_observation_requested=False,
        fallback_scope={"sensor": "ultrasonic"},
    )

    assert bundle == {
        "current_observation": False,
        "evidence": "",
        "scope": {},
    }
    assert receipt == {
        "status": "unscoped_legacy_string_discarded",
        "received_type": "str",
        "received_chars": len("stale body sensor snapshot"),
        "evidence_preserved": False,
    }


def test_legacy_body_text_is_scoped_only_for_a_current_body_observation():
    bundle, receipt = _normalize_body_prompt_context_bundle(
        "ultrasonic live: front_left 0.8m",
        body_observation_requested=True,
        fallback_scope={"sensor": "ultrasonic"},
    )

    assert bundle == {
        "current_observation": True,
        "evidence": "ultrasonic live: front_left 0.8m",
        "scope": {"sensor": "ultrasonic"},
    }
    assert receipt["status"] == "legacy_string_scoped_to_current_observation"


def test_invalid_body_prompt_context_degrades_to_empty_bundle():
    bundle, receipt = _normalize_body_prompt_context_bundle(
        None,
        body_observation_requested=True,
    )

    assert bundle == {
        "current_observation": False,
        "evidence": "",
        "scope": {},
    }
    assert receipt["status"] == "invalid_bundle_discarded"
    assert receipt["received_type"] == "NoneType"
