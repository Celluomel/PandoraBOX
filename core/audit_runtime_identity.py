"""Small, privacy-safe identity for the process launched in audit mode."""

from __future__ import annotations

import os
from collections.abc import Mapping


def audit_runtime_identity(environ: Mapping[str, str] | None = None) -> dict[str, object]:
    """Return the audit launch revision without reading mutable repository state.

    The launcher captures the revision before Python starts. A missing value is
    reported as unknown rather than inferred from the current working tree.
    """
    values = os.environ if environ is None else environ
    enabled = str(values.get("LUMINA_MODULE_EXECUTION_AUDIT", "")).strip().casefold() in {
        "1", "true", "yes", "on",
    }
    if not enabled:
        return {
            "enabled": False,
            "process_id": None,
            "launch_revision": None,
            "brain_source_dirty_at_launch": None,
        }
    revision = str(values.get("LUMINA_AUDIT_GIT_COMMIT", "")).strip() or None
    dirty_value = str(
        values.get("LUMINA_AUDIT_BRAIN_SOURCE_DIRTY", "")
    ).strip().casefold()
    dirty = True if dirty_value == "1" else False if dirty_value == "0" else None
    return {
        "enabled": True,
        "process_id": os.getpid(),
        "launch_revision": revision,
        "brain_source_dirty_at_launch": dirty,
    }
