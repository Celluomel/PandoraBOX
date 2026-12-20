from core.audit_runtime_identity import audit_runtime_identity


def test_audit_runtime_identity_reports_launcher_revision():
    assert audit_runtime_identity({
        "LUMINA_MODULE_EXECUTION_AUDIT": "1",
        "LUMINA_AUDIT_GIT_COMMIT": "abc123",
        "LUMINA_AUDIT_BRAIN_SOURCE_DIRTY": "0",
    }) == {
        "enabled": True,
        "launch_revision": "abc123",
        "brain_source_dirty_at_launch": False,
    }


def test_audit_runtime_identity_does_not_infer_when_revision_is_missing():
    assert audit_runtime_identity({
        "LUMINA_MODULE_EXECUTION_AUDIT": "true",
    }) == {
        "enabled": True,
        "launch_revision": None,
        "brain_source_dirty_at_launch": None,
    }


def test_audit_runtime_identity_hides_revision_outside_audit_mode():
    assert audit_runtime_identity({
        "LUMINA_MODULE_EXECUTION_AUDIT": "0",
        "LUMINA_AUDIT_GIT_COMMIT": "abc123",
    }) == {
        "enabled": False,
        "launch_revision": None,
        "brain_source_dirty_at_launch": None,
    }
