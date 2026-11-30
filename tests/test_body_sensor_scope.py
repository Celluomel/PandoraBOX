import sys
import unittest
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", package)

from cognition.body_sensor_scope import (
    current_sensor_reasoning_contract,
    format_current_body_observations,
    format_current_sensor_evidence,
    select_current_sensor_scope,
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
    def test_imu_contract_does_not_claim_translation_from_inertial_samples(self):
        contract = current_sensor_reasoning_contract().casefold()

        self.assertIn("not proof of zero translation", contract)
        self.assertIn("cannot establish world position, displacement", contract)
        self.assertIn("fresh odometry or position source", contract)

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

    def test_broad_projection_excludes_stale_records_and_keeps_fresh_sources(self):
        text = format_current_body_observations(
            [
                _observation("sensor.imu"),
                _observation("sensor.ultrasonic", observed_at=80.0),
                _observation("robot.capability_inventory"),
            ],
            now=101.0,
        )

        self.assertIn('"subject":"sensor.imu"', text)
        self.assertNotIn('"subject":"sensor.ultrasonic"', text)
        self.assertNotIn('"subject":"robot.capability_inventory"', text)
        self.assertIn('"freshness":"LIVE"', text)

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
        camera = _observation("camera.yolox")
        camera["value"] = {
            "state": "ready", "frame_id": "frame-1", "captured_at": 100.0,
            "simulated": False, "detections": [{"label": "tv"}] * 100,
            "metric_depth": {"large": "x" * 20000},
            "body_interpretation": {
                "state": "ready", "summary": "tv, range about 2 m",
                "facts": ["large detail"], "limits": ["approximate"],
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

        self.assertLess(len(text), 3000)
        self.assertIn('"summary":"tv, range about 2 m"', text)
        self.assertIn('"acceleration_g":[0.0,0.0,1.0]', text)
        self.assertNotIn('"metric_depth"', text)
        self.assertNotIn('"detections"', text)


if __name__ == "__main__":
    unittest.main()
