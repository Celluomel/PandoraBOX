"""Semantic scope selection for current Body sensor evidence in Brain prompts.

This module ranks typed, timestamped sensor records against the user's query
with the configured multilingual quality embedder. It does not interpret the
measurement or create a response; it only keeps unrelated evidence categories
from competing with a clearly requested sensor record.
"""
from __future__ import annotations

import json
import math
import time
from typing import Any


# Nomic v1.5's live cosine scores for clear French sensor queries in this
# project are around 0.50; discrimination is carried jointly by the margin.
# This remains an uncalibrated semantic score, not a confidence probability.
_MIN_SENSOR_SIMILARITY = 0.49
_MIN_SENSOR_MARGIN = 0.02
_MAX_CURRENT_AGE_SECONDS = 15.0


def current_sensor_reasoning_contract() -> str:
    """State measurement limits the Brain must preserve when interpreting sensors."""
    return (
        "When `sensor.imu` is the evidence, report only the supplied acceleration, "
        "angular rate, attitude, and Body interpretation. A `stationary` IMU "
        "interpretation is not proof of zero translation: low acceleration or gyro "
        "readings alone cannot establish world position, displacement, translational "
        "speed, or absence of translation. Make those claims only when an explicit, "
        "fresh odometry or position source supports them. Attribute classifications "
        "such as `stationary` to the Body interpretation rather than presenting them "
        "as direct displacement measurements."
    )


def _compact_observation_value(subject: str, value: Any) -> Any:
    """Keep the Body's interpreted facts while dropping bulky transport detail."""
    if not isinstance(value, dict):
        return value
    if subject == "camera.yolox":
        interpretation = value.get("body_interpretation")
        compact_interpretation = None
        if isinstance(interpretation, dict):
            compact_interpretation = {
                key: interpretation[key]
                for key in ("state", "summary", "limits", "observed_at", "age_seconds", "freshness")
                if key in interpretation
            }
        return {
            key: value[key]
            for key in ("state", "frame_id", "captured_at", "simulated")
            if key in value
        } | ({"body_interpretation": compact_interpretation} if compact_interpretation else {})
    if subject == "body.runtime":
        return {
            key: value[key]
            for key in ("runtime", "timestamp", "bridge_connected", "camera", "robot", "power", "world_model", "plugins")
            if key in value
        }
    # Preserve the typed measurement and its Body interpretation. Remove only
    # transport/firmware bookkeeping that adds prompt weight without changing
    # the sensor's reading or availability.
    transport_fields = {
        "transport", "sequence", "firmware_setup_stage", "firmware_loop_sequence",
    }
    return {key: item for key, item in value.items() if key not in transport_fields}


def select_current_sensor_scope(
    user_input: str,
    observations: list[dict[str, Any]],
    *,
    embedder: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Select a single clearly relevant fresh ``sensor.*`` observation.

    The query is embedded against descriptions synthesized from each typed
    record's subject, source, and available field names. A broad or ambiguous
    query leaves the complete Body context untouched.
    """
    value = " ".join(str(user_input or "").split()).strip()
    if not value:
        return {"status": "empty_query", "selected": [], "reason_code": "empty_query"}

    captured_at = float(now if now is not None else time.time())
    candidates: list[tuple[dict[str, Any], str]] = []
    for item in observations:
        if not isinstance(item, dict) or not str(item.get("subject") or "").startswith("sensor."):
            continue
        try:
            observed_at = float(item.get("observed_at") or 0.0)
        except (TypeError, ValueError):
            observed_at = 0.0
        age = max(0.0, captured_at - observed_at) if observed_at else math.inf
        try:
            stale_after = float(item.get("stale_after_seconds") or _MAX_CURRENT_AGE_SECONDS)
        except (TypeError, ValueError):
            stale_after = _MAX_CURRENT_AGE_SECONDS
        if not math.isfinite(age) or age > min(stale_after, _MAX_CURRENT_AGE_SECONDS):
            continue

        raw = item.get("value")
        fields = ", ".join(sorted(str(key) for key in raw)) if isinstance(raw, dict) else ""
        subject = str(item.get("subject") or "")
        sensor_identity = subject.removeprefix("sensor.").replace("_", " ").replace("-", " ")
        interpretation = ""
        if isinstance(raw, dict):
            body_interpretation = raw.get("body_interpretation")
            if isinstance(body_interpretation, dict):
                interpretation = " ".join(
                    str(body_interpretation.get(key) or "")
                    for key in ("summary", "state", "limits")
                ).strip()
        descriptor = (
            f"Typed observation subject: {subject}. "
            f"Sensor identity: {sensor_identity}. "
            f"Current measured fields: {fields or 'unspecified'}. "
            f"Measurement unit: {item.get('unit') or 'unspecified'}. "
            f"Sensor interpretation: {interpretation or 'not supplied'}."
        )
        candidates.append((item, descriptor))

    if not candidates:
        return {
            "status": "no_fresh_sensor_candidates",
            "selected": [],
            "reason_code": "no_fresh_sensor_candidates",
            "candidate_count": 0,
        }

    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            raise RuntimeError("interactive quality embedding unavailable")
        vectors, space = encoder([value, *(descriptor for _, descriptor in candidates)])
        import numpy as np
        matrix = np.asarray(vectors, dtype="float64")
        if matrix.ndim != 2 or matrix.shape[0] != len(candidates) + 1 or not np.isfinite(matrix).all():
            raise ValueError("sensor scope received invalid embeddings")
        if not str(space).endswith(":text-embedding-nomic-embed-text-v1.5"):
            raise RuntimeError("sensor scope requires Nomic v1.5")
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        normalized = matrix / np.maximum(norms, 1e-12)
        scores = normalized[1:] @ normalized[0]
        order = np.argsort(scores)[::-1]
        best_index = int(order[0])
        best_score = float(scores[best_index])
        runner_score = float(scores[int(order[1])]) if len(order) > 1 else -1.0
        margin = best_score - runner_score
        matched = (
            best_score >= _MIN_SENSOR_SIMILARITY
            and margin >= _MIN_SENSOR_MARGIN
        )
        selected = [candidates[best_index][0]] if matched else []
        return {
            "status": "specific_sensor_selected" if matched else "sensor_scope_ambiguous",
            "selected": selected,
            "reason_code": "semantic_subject_similarity_margin" if matched else "no_clear_sensor_scope",
            "candidate_count": len(candidates),
            "selected_subject": str(candidates[best_index][0].get("subject") or "") if matched else "",
            "similarity": round(best_score, 4),
            "runner_up_similarity": round(runner_score, 4),
            "margin": round(margin, 4),
            "embedding_space": str(space),
            "score_semantics": "uncalibrated Nomic v1.5 cosine score; not a probability",
        }
    except Exception as exc:
        return {
            "status": "scope_router_unavailable",
            "selected": [],
            "reason_code": type(exc).__name__,
            "candidate_count": len(candidates),
        }


def should_suppress_history_for_current_observation(
    body_intent: dict[str, Any], sensor_scope: dict[str, Any], *,
    explicit_recall: bool = False, explicit_profile_lookup: bool = False,
) -> bool:
    """Keep historical retrieval out of a semantically current Body-data turn."""
    if explicit_recall or explicit_profile_lookup:
        return False
    if str(sensor_scope.get("status") or "") == "specific_sensor_selected":
        return True
    return bool(body_intent.get("route"))


def format_current_sensor_evidence(record: dict[str, Any], *, now: float | None = None) -> str:
    """Render one timestamped raw observation without interpreting it."""
    captured_at = float(now if now is not None else time.time())
    try:
        observed_at = float(record.get("observed_at") or 0.0)
    except (TypeError, ValueError):
        observed_at = 0.0
    try:
        received_at = float(record.get("received_at") or 0.0)
    except (TypeError, ValueError):
        received_at = 0.0
    age = max(0.0, captured_at - observed_at) if observed_at else None
    freshness = "LIVE" if age is not None and age <= _MAX_CURRENT_AGE_SECONDS else "STALE/UNKNOWN"
    payload = {
        "subject": record.get("subject"),
        "value": record.get("value"),
        "unit": record.get("unit"),
        "source": record.get("source"),
        "observed_at": record.get("observed_at"),
        "received_at": record.get("received_at"),
        "age_seconds": round(age, 2) if age is not None else None,
        "freshness": freshness,
        "confidence": record.get("confidence"),
        "provenance": record.get("provenance"),
    }
    return (
        "BODY SENSOR EVIDENCE (one semantically selected typed record; raw source data):\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


def format_current_body_observations(
    observations: list[dict[str, Any]], *, now: float | None = None,
) -> str:
    """Render fresh sensor/perception/runtime evidence for broad current Body queries.

    Hardware inventories and planned/action affordances are intentionally
    omitted here; they are a different evidence domain and remain available
    through the ordinary Body context when a capability question is asked.
    """
    captured_at = float(now if now is not None else time.time())
    rows: list[dict[str, Any]] = []
    for record in observations:
        if not isinstance(record, dict):
            continue
        subject = str(record.get("subject") or "")
        if not (
            subject.startswith("sensor.")
            or subject == "camera.yolox"
            or subject == "body.runtime"
            or subject.startswith(("power.", "energy."))
        ):
            continue
        try:
            observed_at = float(record.get("observed_at") or 0.0)
        except (TypeError, ValueError):
            observed_at = 0.0
        try:
            stale_after = float(record.get("stale_after_seconds") or _MAX_CURRENT_AGE_SECONDS)
        except (TypeError, ValueError):
            stale_after = _MAX_CURRENT_AGE_SECONDS
        age = max(0.0, captured_at - observed_at) if observed_at else math.inf
        if not math.isfinite(age) or age > min(stale_after, _MAX_CURRENT_AGE_SECONDS):
            continue
        rows.append({
            "subject": record.get("subject"),
            "value": _compact_observation_value(subject, record.get("value")),
            "unit": record.get("unit"),
            "source": record.get("source"),
            "observed_at": record.get("observed_at"),
            "received_at": record.get("received_at"),
            "age_seconds": round(age, 2),
            "freshness": "LIVE",
            "confidence": record.get("confidence"),
            "provenance": record.get("provenance"),
        })
    return (
        "CURRENT BODY OBSERVATIONS (fresh timestamped sensor, camera, runtime, and power records only; no actuator inventory, action affordances, or stale samples):\n"
        + json.dumps(rows, ensure_ascii=False, separators=(",", ":"), default=str)
    )
