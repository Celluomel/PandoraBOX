import sys
import unittest
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", package)

from cognition.body_sensor_scope import (
    current_body_reasoning_contract,
    current_sensor_reasoning_contract,
    format_current_body_observations,
    format_current_sensor_evidence,
    resolve_current_sensor_scope,
    select_current_sensor_scope,
    should_resolve_current_sensor_scope,
    should_suppress_history_for_current_observation,
)


class _SensorScopeEmbedder:
    embedding_space_id = "test:text-embedding-nomic-embed-text-v1.5"

    def __init__(self, mode="imu"):
        self.mode = mode

    def encode_interactive_with_metadata(self, texts):
        import numpy as np
        rows = []
        for text in texts:
            value = str(text)
            if value == "current IMU measurements":
                rows.append([1.0, 0.0])
            elif value.casefold() == "oui les données de l’imu":
                rows.append([1.0, 0.0])
            elif value == "broad sensor question":
                rows.append([0.71, 0.70])
            elif "subject: sensor.imu." in value:
                rows.append([0.98, 0.12])
            elif "subject: sensor.ultrasonic." in value:
                rows.append([0.15, 0.99])
            else:
                rows.append([0.0, 1.0])
        return np.asarray(rows, dtype=float).tolist(), self.embedding_space_id


def _observation(subject, observed_at=100.0):
    return {
        "subject": subject,
        "value": {"roll_deg": -2.4} if subject == "sensor.imu" else {"front_left_m": 0.8},
        "unit": "mixed",
        "source": f"remote:body:{subject}",
        "observed_at": observed_at,
        "received_at": observed_at + 0.01,
        "confidence": 1.0,
        "provenance": {"sequence": 7},
    }


class BodySensorScopeTests(unittest.TestCase):
    def test_explicit_history_recall_keeps_authority_over_live_sensor_scope(self):
        self.assertFalse(should_resolve_current_sensor_scope({
            "intent": "history_recall",
        }))
        self.assertFalse(should_resolve_current_sensor_scope(
            {"intent": "uncertain"}, explicit_memory_recall=True,
        ))
        self.assertFalse(should_resolve_current_sensor_scope(
            {"intent": "uncertain"},
            body_observation_intent={"status": "non_body_observation_intent"},
        ))
        self.assertTrue(should_resolve_current_sensor_scope({
            "intent": "uncertain",
        }, body_observation_intent={"status": "intent_uncertain"}))
        self.assertTrue(should_resolve_current_sensor_scope({
            "intent": "uncertain",
        }))
        self.assertTrue(should_resolve_current_sensor_scope(None))

    def test_explicit_history_recall_cannot_be_overridden_by_sensor_similarity(self):
        class MustNotRun:
            def encode_interactive_with_metadata(self, _texts):
                raise AssertionError("sensor embedder must not override history recall")

        result = resolve_current_sensor_scope(
            "current IMU measurements",
            [_observation("sensor.imu"), _observation("sensor.ultrasonic")],
            memory_profile_intent={"intent": "history_recall"},
            embedder=MustNotRun(),
            now=101.0,
        )

        self.assertEqual(result["status"], "skipped_competing_history_recall")
        self.assertEqual(result["reason_code"], "history_recall_has_route_authority")
        self.assertEqual(result["selected"], [])

    def test_decisive_non_body_route_cannot_be_overridden_by_nearest_sensor(self):
        class MustNotRun:
            def encode_interactive_with_metadata(self, _texts):
                raise AssertionError("a non-Body intent must keep route authority")

        result = resolve_current_sensor_scope(
            "Which exact question should you use as the continuity test?",
            [_observation("sensor.imu"), _observation("sensor.ultrasonic")],
            body_observation_intent={"status": "non_body_observation_intent", "route": False},
            embedder=MustNotRun(),
            now=101.0,
        )

        self.assertEqual(result["status"], "skipped_competing_non_body_intent")
        self.assertEqual(result["reason_code"], "semantic_non_body_route_has_authority")
        self.assertEqual(result["selected"], [])

    def test_composite_sensor_contract_preserves_channel_limits(self):
        contract = current_body_reasoning_contract().casefold()

        self.assertIn("channel's own `sample_age_seconds`", contract)
        self.assertIn("does not mean the path is clear", contract)
        self.assertIn("freshness describes age, not accuracy", contract)
        self.assertIn("not a calibrated probability", contract)
        self.assertIn("do not convert it to a probability, chance, or percentage", contract)
        self.assertIn("do not convert them into a place name", contract)
        self.assertIn("do not infer that the body is near the user", contract)

    def test_imu_contract_does_not_claim_translation_from_inertial_samples(self):
        contract = current_sensor_reasoning_contract().casefold()

        self.assertIn("not proof of zero translation", contract)
        self.assertIn("cannot establish world position, displacement", contract)
        self.assertIn("fresh odometry or position source", contract)

    def test_selected_imu_evidence_labels_angle_units_from_typed_fields(self):
        import json

        evidence = format_current_sensor_evidence({
            "subject": "sensor.imu",
            "value": {
                "roll_deg": -1.578,
                "pitch_deg": 0.1665,
                "yaw_relative_deg": -4.0363,
                "angular_velocity_dps": [-0.06, 0.24, -0.24],
                "acceleration_g": [-0.003, -0.029, 1.029],
            },
            "observed_at": 100.0,
        }, now=101.0)
        payload = json.loads(evidence.split("\n", 1)[1])

        self.assertEqual(payload["value"]["declared_field_units"], {
            "roll_deg": "degrees",
            "pitch_deg": "degrees",
            "yaw_relative_deg": "degrees",
            "angular_velocity_dps": "degrees_per_second",
            "acceleration_g": "g",
        })

    def test_selects_only_the_semantically_matching_fresh_sensor(self):
        result = select_current_sensor_scope(
            "current IMU measurements",
            [_observation("sensor.imu"), _observation("sensor.ultrasonic")],
            embedder=_SensorScopeEmbedder(),
            now=101.0,
        )

        self.assertEqual(result["status"], "specific_sensor_selected")
        self.assertEqual(result["selected_subject"], "sensor.imu")
        self.assertEqual([item["subject"] for item in result["selected"]], ["sensor.imu"])
        self.assertGreaterEqual(result["margin"], 0.02)

    def test_elliptical_imu_followup_still_selects_imu_semantically(self):
        result = select_current_sensor_scope(
            "oui les données de l’IMU",
            [_observation("sensor.imu"), _observation("sensor.ultrasonic")],
            embedder=_SensorScopeEmbedder(),
            now=101.0,
        )

        self.assertEqual(result["status"], "specific_sensor_selected")
        self.assertEqual(result["selected_subject"], "sensor.imu")

    def test_ambiguous_scope_keeps_all_body_context_available(self):
        result = select_current_sensor_scope(
            "broad sensor question",
            [_observation("sensor.imu"), _observation("sensor.ultrasonic")],
            embedder=_SensorScopeEmbedder(),
            now=101.0,
        )

        self.assertEqual(result["status"], "sensor_scope_ambiguous")
        self.assertEqual(result["selected"], [])

    def test_stale_records_are_not_selected_as_current_evidence(self):
        result = select_current_sensor_scope(
            "current IMU measurements",
            [_observation("sensor.imu", observed_at=80.0)],
            embedder=_SensorScopeEmbedder(),
            now=101.0,
        )

        self.assertEqual(result["status"], "no_fresh_sensor_candidates")
        self.assertEqual(result["selected"], [])

    def test_unavailable_router_does_not_select_or_drop_any_evidence(self):
        class Offline:
            embedding_space_id = "offline"

            def encode_interactive_with_metadata(self, texts):
                raise OSError("offline")

        result = select_current_sensor_scope(
            "current IMU measurements", [_observation("sensor.imu")],
            embedder=Offline(), now=101.0,
        )

        self.assertEqual(result["status"], "scope_router_unavailable")
        self.assertEqual(result["selected"], [])

    def test_evidence_projection_preserves_value_origin_and_freshness(self):
        text = format_current_sensor_evidence(_observation("sensor.imu"), now=101.0)

        self.assertIn('"roll_deg":-2.4', text)
        self.assertIn('"source":"remote:body:sensor.imu"', text)
        self.assertIn('"freshness":"LIVE"', text)

    def test_selected_sensor_followup_requires_values_not_social_acknowledgement(self):
        text = format_current_sensor_evidence(_observation("sensor.imu"), now=101.0).casefold()

        self.assertIn("report the available measured fields", text)
        self.assertIn("treat an elliptical follow-up", text)
        self.assertIn("do not answer only with agreement", text)
        self.assertIn('"roll_deg":-2.4', text)

    def test_absolute_epoch_timestamps_are_projected_as_utc_instants(self):
        import json

        observed_at = 1796077895.930
        record = {
            "subject": "camera.yolox",
            "source": "body_camera",
            "observed_at": observed_at,
            "received_at": observed_at + 0.1,
            "stale_after_seconds": 15,
            "value": {
                "captured_at": observed_at - 0.5,
                "detections": [{"label": "chair", "confidence": 0.36}],
            },
        }

        broad = json.loads(format_current_body_observations(
            [record], now=observed_at + 1.0,
        ).split("\n", 1)[1])
        narrow_text = format_current_sensor_evidence(record, now=observed_at + 1.0)
        narrow = json.loads(narrow_text.split("\n", 1)[1])

        self.assertEqual(broad[0]["age_seconds"], 1.0)
        self.assertEqual(broad[0]["observed_at"], "2026-11-30T22:31:35.930Z")
        self.assertEqual(broad[0]["value"]["captured_at"], "2026-11-30T22:31:35.430Z")
        self.assertEqual(narrow["received_at"], "2026-11-30T22:31:36.030Z")
        self.assertNotIn("1796077895.93", format_current_body_observations(
            [record], now=observed_at + 1.0,
        ))

    def test_body_contract_distinguishes_absolute_time_from_sample_age(self):
        contract = current_body_reasoning_contract()

        self.assertIn("UTC instants, not durations", contract)
        self.assertIn("age_seconds", contract)
        self.assertIn("distance-estimate uncertainty", contract)

    def test_broad_projection_excludes_stale_records_and_keeps_fresh_sources(self):
        import json

        text = format_current_body_observations(
            [
                _observation("sensor.imu"),
                _observation("sensor.ultrasonic", observed_at=80.0),
                _observation("robot.capability_inventory"),
            ],
            now=101.0,
        )
        rows = json.loads(text.split("\n", 1)[1])
        stale = next(row for row in rows if row.get("subject") == "sensor.ultrasonic")

        self.assertIn('"subject":"sensor.imu"', text)
        self.assertNotIn('"subject":"robot.capability_inventory"', text)
        self.assertIn('"freshness":"LIVE"', text)
        self.assertEqual(stale["freshness"], "STALE/UNKNOWN")
        self.assertIsNone(stale["value"])
        self.assertEqual(stale["age_seconds"], 21.0)
        self.assertNotIn('"front_left_m":0.8', json.dumps(stale))

    def test_fresh_composite_record_marks_each_nested_channel_age(self):
        import json

        record = {
            "subject": "sensor.ultrasonic",
            "source": "body_bridge",
            "observed_at": 100.0,
            "stale_after_seconds": 15.0,
            "value": {
                "available": True,
                "sensors": [
                    {"id": "front_left", "available": True, "age_ms": 250, "distance_m": 0.8},
                    {"id": "rear", "available": False, "age_ms": 27751, "distance_m": None, "error": "no_echo"},
                ],
            },
        }
        text = format_current_body_observations([record], now=101.0)
        rows = json.loads(text.split("\n", 1)[1])
        channels = {row["id"]: row for row in rows[0]["value"]["sensors"]}
        rear = channels["rear"]

        self.assertEqual(channels["front_left"]["sample_freshness"], "LIVE")
        self.assertEqual(rear["sample_freshness"], "STALE/UNKNOWN")
        self.assertEqual(rear["sample_age_seconds"], 27.751)
        self.assertTrue(rear["measurement_value_omitted"])
        self.assertEqual(set(rear), {
            "id", "age_ms", "sample_age_seconds", "sample_freshness",
            "measurement_value_omitted",
        })

        narrow = format_current_sensor_evidence(record, now=101.0)
        narrow_payload = json.loads(narrow.split("\n", 1)[1])
        narrow_rear = narrow_payload["value"]["sensors"][1]
        self.assertEqual(narrow_rear["sample_freshness"], "STALE/UNKNOWN")
        self.assertNotIn("no_echo", narrow)
        self.assertNotIn("distance_m", narrow_rear)

    def test_confidence_scores_are_marked_as_source_scores_not_probabilities(self):
        import json

        record = {
            "subject": "sensor.mmwave_radar",
            "source": "body_bridge",
            "observed_at": 100.0,
            "confidence": 0.35,
            "value": {"targets": [{"id": 1, "confidence": 0.35}]},
        }
        text = format_current_body_observations([record], now=101.0)
        projected = json.loads(text.split("\n", 1)[1])[0]

        semantics = (
            "source numeric scale preserved; units and calibration not supplied; "
            "not a percentage or probability"
        )
        self.assertNotIn("confidence", projected)
        self.assertEqual(projected["source_confidence_score"], 0.35)
        self.assertEqual(projected["confidence_score_semantics"], semantics)
        target = projected["value"]["targets"][0]
        self.assertNotIn("confidence", target)
        self.assertEqual(target["source_confidence_score"], 0.35)
        self.assertEqual(target["confidence_score_semantics"], semantics)

    def test_current_body_intent_suppresses_history_but_explicit_recall_wins(self):
        intent = {"route": True}
        no_sensor_narrowing = {"status": "sensor_scope_ambiguous"}
        selected_sensor = {"status": "specific_sensor_selected"}

        self.assertTrue(should_suppress_history_for_current_observation(intent, no_sensor_narrowing))
        self.assertTrue(should_suppress_history_for_current_observation({}, selected_sensor))
        self.assertFalse(should_suppress_history_for_current_observation(
            intent, no_sensor_narrowing, explicit_recall=True,
        ))
        self.assertFalse(should_suppress_history_for_current_observation(
            intent, no_sensor_narrowing, explicit_profile_lookup=True,
        ))

    def test_broad_projection_compacts_camera_but_keeps_live_sensor_interpretations(self):
        import json

        camera = _observation("camera.yolox")
        camera["value"] = {
            "state": "ready", "frame_id": "frame-1", "captured_at": 100.0,
            "simulated": False,
            "detections": [{
                "detection_index": 0, "label": "tv", "confidence": 0.5376,
                "position_estimate": {
                    "state": "candidate_unvalidated", "candidate_range_m": 2.0,
                    "reason": "outside validated support", "debug_blob": "x" * 20000,
                },
            }],
            "metric_depth": {"large": "x" * 20000},
            "body_interpretation": {
                "state": "ready", "summary": "tv (54%), range about 2 m",
                "facts": ["{'label':'tv','confidence':0.5376}"], "limits": ["approximate"],
                "observed_at": 100.0, "age_seconds": 1.0, "freshness": "live",
            },
        }
        imu = _observation("sensor.imu")
        imu["value"] = {
            "timestamp": 100.0, "transport": "rpc", "sequence": 92,
            "acceleration_g": [0.0, 0.0, 1.0],
            "body_interpretation": {"summary": "stable", "freshness": "live"},
        }

        text = format_current_body_observations([camera, imu], now=101.0)
        rows = json.loads(text.split("\n", 1)[1])
        camera_row = rows[0]

        self.assertLess(len(text), 3000)
        self.assertNotIn("summary", camera_row["value"]["body_interpretation"])
        self.assertNotIn("facts", camera_row["value"]["body_interpretation"])
        self.assertNotIn("54%", text)
        self.assertIn('"acceleration_g":[0.0,0.0,1.0]', text)
        self.assertNotIn('"metric_depth"', text)
        self.assertIn('"detections"', text)
        self.assertIn('"source_confidence_score":0.5376', text)
        self.assertIn('"candidate_range_m":2.0', text)
        self.assertNotIn("debug_blob", text)


if __name__ == "__main__":
    unittest.main()
