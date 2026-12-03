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
from datetime import datetime, timezone
from typing import Any


# Nomic v1.5's live cosine scores for clear French sensor queries in this
# project are around 0.50; discrimination is carried jointly by the margin.
# This remains an uncalibrated semantic score, not a confidence probability.
_MIN_SENSOR_SIMILARITY = 0.49
_MIN_SENSOR_MARGIN = 0.02
_MAX_CURRENT_AGE_SECONDS = 15.0
_FIELD_UNIT_SUFFIXES = (
    ("_dps", "degrees_per_second"),
    ("_mps", "meters_per_second"),
    ("_deg", "degrees"),
    ("_rad", "radians"),
    ("_mm", "millimeters"),
    ("_m", "meters"),
    ("_g", "g"),
)
_EPOCH_TIMESTAMP_FIELDS = frozenset({
    "observed_at", "received_at", "captured_at", "timestamp",
})
_NESTED_SAMPLE_ID_FIELDS = frozenset({
    "id", "name", "channel", "sensor", "sensor_id", "source", "topic",
})
_NESTED_SAMPLE_TIME_FIELDS = frozenset({
    "age_ms", "age_seconds", "observed_at", "received_at", "captured_at",
    "timestamp", "stale_after_seconds",
})
_CAMERA_POSITION_FIELDS = (
    "state", "range_m", "forward_m", "lateral_m", "vertical_m",
    "bearing_deg_approx", "candidate_range_m", "candidate_forward_m",
    "candidate_lateral_m", "candidate_vertical_m", "uncertainty_m_approx",
    "uncertainty_state", "coordinate_frame", "source", "calibrated_range_m",
    "calibration_extrapolated", "calibration_rmse_m", "frame_delta_s", "reason",
)


def should_resolve_current_sensor_scope(
    memory_profile_intent: dict[str, Any] | None,
    *,
    body_observation_intent: dict[str, Any] | None = None,
    explicit_memory_recall: bool = False,
) -> bool:
    """Keep the typed-sensor fallback subordinate to higher-level routes.

    Typed sensor matching is a fallback when the broad Body router is
    uncertain. A classified non-Body intent or explicit dialogue recall has
    higher-level route authority and must not be overridden by nearest-sensor
    similarity alone.
    """
    if explicit_memory_recall:
        return False
    intent = str((memory_profile_intent or {}).get("intent") or "").strip().casefold()
    if intent == "history_recall":
        return False
    body_status = str((body_observation_intent or {}).get("status") or "").strip().casefold()
    return body_status != "non_body_observation_intent"


def resolve_current_sensor_scope(
    user_input: str,
    observations: list[dict[str, Any]],
    *,
    memory_profile_intent: dict[str, Any] | None = None,
    body_observation_intent: dict[str, Any] | None = None,
    explicit_memory_recall: bool = False,
    embedder: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Resolve live sensor evidence without overriding a history-recall route."""
    if not should_resolve_current_sensor_scope(
        memory_profile_intent,
        body_observation_intent=body_observation_intent,
        explicit_memory_recall=explicit_memory_recall,
    ):
        reason = (
            "history_recall_has_route_authority"
            if explicit_memory_recall
            or str((memory_profile_intent or {}).get("intent") or "").strip().casefold() == "history_recall"
            else "semantic_non_body_route_has_authority"
        )
        status = (
            "skipped_competing_history_recall"
            if reason == "history_recall_has_route_authority"
            else "skipped_competing_non_body_intent"
        )
        return {
            "status": status,
            "selected": [],
            "reason_code": reason,
            "candidate_count": 0,
        }
    return select_current_sensor_scope(
        user_input, observations, embedder=embedder, now=now,
    )


def _normalize_epoch_timestamps(value: Any) -> Any:
    """Render absolute epoch values as UTC instants, never bare durations."""
    if isinstance(value, list):
        return [_normalize_epoch_timestamps(item) for item in value]
    if not isinstance(value, dict):
        return value
    normalized = {}
    for key, item in value.items():
        if str(key) in _EPOCH_TIMESTAMP_FIELDS and isinstance(item, (int, float)) and not isinstance(item, bool):
            try:
                epoch_seconds = float(item)
                if math.isfinite(epoch_seconds) and 946684800 <= epoch_seconds < 4102444800:
                    item = datetime.fromtimestamp(
                        epoch_seconds, tz=timezone.utc,
                    ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            except (OverflowError, OSError, TypeError, ValueError):
                pass
        normalized[str(key)] = _normalize_epoch_timestamps(item)
    return normalized


def _annotate_confidence_score_semantics(value: Any) -> Any:
    """Project numeric confidence under an unambiguous, unit-preserving name."""
    if isinstance(value, list):
        return [_annotate_confidence_score_semantics(item) for item in value]
    if not isinstance(value, dict):
        return value
    annotated = {
        str(key): _annotate_confidence_score_semantics(item)
        for key, item in value.items()
    }
    score = annotated.get("confidence")
    if isinstance(score, (int, float)) and not isinstance(score, bool):
        annotated.pop("confidence", None)
        annotated["source_confidence_score"] = score
        annotated["confidence_score_semantics"] = (
            "source numeric scale preserved; units and calibration not supplied; "
            "not a percentage or probability"
        )
    return annotated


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
        "as direct displacement measurements. Preserve each supplied unit exactly; "
        "do not convert or relabel measurements. In particular, fields ending in "
        "`_deg` are degrees, `_rad` are radians, `_dps` is degrees per second, "
        "`_mps` is meters per second, and `_g` is g."
    )


def current_body_reasoning_contract() -> str:
    """Preserve freshness and epistemic limits of composite Body observations."""
    return (
        "Interpret every Body observation at the granularity of its measured fields. "
        "A newly received composite sensor record can contain older individual channels; "
        "use each channel's own `sample_age_seconds` and `sample_freshness`, not only "
        "the enclosing record's timestamp. Stale nested measurements are omitted by the "
        "projection; report only their channel identity and age, not a prior value or status. "
        "A channel marked stale/unknown or unavailable does not describe the current environment. "
        "A no-echo or unavailable range means "
        "the sensor did not provide a valid measurement; it does not mean the path is clear, "
        "the region is empty, or an obstacle is absent. Freshness describes age, not accuracy. "
        "A confidence value is source-specific and is not a calibrated probability or a "
        "general reliability guarantee unless its source explicitly defines that meaning. "
        "A `source_confidence_score` is a source-specific numeric score with its original "
        "scale preserved; do not convert it to a probability, chance, or percentage. "
        "Use percent/probability wording only when the evidence explicitly defines a calibrated "
        "percentage or probability. "
        "Do not describe every returned value as fresh or reliable based on one fresh record; "
        "qualify each conclusion by its own source, channel age, state, and interpretation limits. "
        "Report geographic coordinates as coordinates; do not convert them into a place name "
        "unless a current geocoding result is explicitly included in the evidence. Do not infer "
        "that the Body is near the user or use the user's location as a reference unless a "
        "current user-location observation is explicitly included in the evidence. "
        "Absolute timestamps are UTC instants, not durations: never report an epoch timestamp "
        "as seconds elapsed. Describe sample age only from an explicit `age_seconds` or "
        "`sample_age_seconds` field. For low-confidence vision detections, call them candidates "
        "and keep detection confidence separate from distance-estimate uncertainty; if no "
        "distance uncertainty was supplied, say that it is unavailable rather than guessing."
    )


def _with_declared_field_units(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    annotated = dict(value)
    units = {
        str(key): unit
        for key in value
        for suffix, unit in _FIELD_UNIT_SUFFIXES
        if str(key).endswith(suffix)
    }
    if units:
        annotated["declared_field_units"] = units
    return annotated


def _compact_camera_detections(value: Any) -> list[dict[str, Any]]:
    """Project detections from typed fields, not free-text summaries/facts."""
    if not isinstance(value, list):
        return []
    projected: list[dict[str, Any]] = []
    for detection in value:
        if not isinstance(detection, dict):
            continue
        row = {
            key: detection[key]
            for key in ("detection_index", "label", "frame_id", "captured_at")
            if key in detection
        }
        position = detection.get("position_estimate")
        if isinstance(position, dict):
            row["position_estimate"] = {
                key: position[key] for key in _CAMERA_POSITION_FIELDS if key in position
            }
        association = detection.get("radar_association")
        if isinstance(association, dict):
            row["radar_association"] = {
                key: association[key]
                for key in ("state", "target_id", "target_index", "reason")
                if key in association
            }
        confidence = detection.get("confidence")
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
            row["confidence"] = confidence
        projected.append(row)
    return projected


def _annotate_nested_measurement_freshness(
    value: Any, *, stale_after_seconds: float = _MAX_CURRENT_AGE_SECONDS,
) -> Any:
    """Keep stale channel identity/age, but never project its old measurement."""
    if isinstance(value, list):
        return [
            _annotate_nested_measurement_freshness(
                item, stale_after_seconds=stale_after_seconds,
            )
            for item in value
        ]
    if not isinstance(value, dict):
        return value

    age_seconds = None
    if "age_ms" in value:
        try:
            age_seconds = max(0.0, float(value["age_ms"]) / 1000.0)
        except (TypeError, ValueError):
            pass
    elif "age_seconds" in value:
        try:
            age_seconds = max(0.0, float(value["age_seconds"]))
        except (TypeError, ValueError):
            pass

    if age_seconds is not None:
        try:
            threshold = float(value.get("stale_after_seconds") or stale_after_seconds)
        except (TypeError, ValueError):
            threshold = stale_after_seconds
        freshness = "LIVE" if age_seconds <= threshold else "STALE/UNKNOWN"
        if freshness != "LIVE":
            # A recently received aggregate may contain channels whose sample
            # is old. Keep enough metadata to report which channel is stale and
            # how old it is; omit the previous reading/status so it cannot be
            # mistaken for a current environmental measurement.
            annotated = {
                key: item for key, item in value.items()
                if key in _NESTED_SAMPLE_ID_FIELDS | _NESTED_SAMPLE_TIME_FIELDS
            }
            annotated["sample_age_seconds"] = round(age_seconds, 3)
            annotated["sample_freshness"] = freshness
            annotated["measurement_value_omitted"] = True
            return annotated

    annotated = {
        key: _annotate_nested_measurement_freshness(
            item, stale_after_seconds=stale_after_seconds,
        )
        for key, item in value.items()
    }
    if age_seconds is not None:
        annotated["sample_age_seconds"] = round(age_seconds, 3)
        annotated["sample_freshness"] = freshness
    return annotated


def _compact_observation_value(
    subject: str, value: Any, *, stale_after_seconds: float = _MAX_CURRENT_AGE_SECONDS,
) -> Any:
    """Keep the Body's interpreted facts while dropping bulky transport detail."""
    if not isinstance(value, dict):
        return value
    if subject == "camera.yolox":
        interpretation = value.get("body_interpretation")
        compact_interpretation = None
        if isinstance(interpretation, dict):
            compact_interpretation = {
                key: interpretation[key]
                for key in (
                    "state", "modality", "interpretation_source", "limits",
                    "observed_at", "age_seconds", "freshness",
                )
                if key in interpretation
            }
        return {
            key: value[key]
            for key in ("state", "frame_id", "captured_at", "simulated")
            if key in value
        } | (
            {"body_interpretation": compact_interpretation}
            if compact_interpretation else {}
        ) | {
            "detections": _compact_camera_detections(value.get("detections")),
        }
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
    compacted = _with_declared_field_units({
        key: item for key, item in value.items() if key not in transport_fields
    })
    return _annotate_nested_measurement_freshness(
        compacted, stale_after_seconds=stale_after_seconds,
    )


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
    payload = _annotate_confidence_score_semantics(_normalize_epoch_timestamps({
        "subject": record.get("subject"),
        "value": _annotate_nested_measurement_freshness(
            _with_declared_field_units(record.get("value")),
            stale_after_seconds=float(
                record.get("stale_after_seconds") or _MAX_CURRENT_AGE_SECONDS
            ),
        ),
        "unit": record.get("unit"),
        "source": record.get("source"),
        "observed_at": record.get("observed_at"),
        "received_at": record.get("received_at"),
        "age_seconds": round(age, 2) if age is not None else None,
        "freshness": freshness,
        "confidence": record.get("confidence"),
        "provenance": record.get("provenance"),
    }))
    return (
        "BODY SENSOR EVIDENCE (one semantically selected typed record; raw source data). "
        "For a request or follow-up asking for this sensor's current data, report the "
        "available measured fields from this record immediately. Treat an elliptical "
        "follow-up that narrows a current Body request as a request to show those values; "
        "do not answer only with agreement, reassurance, or an offer to analyze them later. "
        "Do not ask what the user wants done with the readings unless the user asks for an "
        "action and required details are genuinely missing. If this record has no fresh "
        "measurement, state that explicitly instead of implying data are available.\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


def format_current_body_observations(
    observations: list[dict[str, Any]], *, now: float | None = None,
) -> str:
    """Render fresh evidence plus stale-source status for broad current Body queries.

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
            rows.append({
                "subject": record.get("subject"),
                "source": record.get("source"),
                "age_seconds": round(age, 2) if math.isfinite(age) else None,
                "freshness": "STALE/UNKNOWN",
                "value": None,
                "exclusion_reason": "sample exceeds the current-observation age limit",
            })
            continue
        rows.append(_annotate_confidence_score_semantics(_normalize_epoch_timestamps({
            "subject": record.get("subject"),
            "value": _compact_observation_value(
                subject,
                record.get("value"),
                stale_after_seconds=min(stale_after, _MAX_CURRENT_AGE_SECONDS),
            ),
            "unit": record.get("unit"),
            "source": record.get("source"),
            "observed_at": record.get("observed_at"),
            "received_at": record.get("received_at"),
            "age_seconds": round(age, 2),
            "freshness": "LIVE",
            "confidence": record.get("confidence"),
            "provenance": record.get("provenance"),
        })))
    return (
        "CURRENT BODY OBSERVATIONS (fresh sensor, camera, runtime, and power measurements; stale records appear as source/age status only and never include their old values; no actuator inventory or action affordances):\n"
        + json.dumps(rows, ensure_ascii=False, separators=(",", ":"), default=str)
    )
