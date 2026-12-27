import copy
import json
import math
import unittest
from pathlib import Path

from surge_adapter.minimal_projection_v1_1 import (
    MinimalProjectionV11Adapter,
    MinimalProjectionV11Rejected,
)


class MinimalProjectionV11AdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = MinimalProjectionV11Adapter()
        self.base = {
            "schema_version": "1.1.0",
            "packet_id": "pkt-001",
            "idempotency_key": "idem-001",
            "source_id": "projector-01",
            "observed_at": "2026-12-05T05:00:00+09:00",
            "information": "柴犬",
            "target_cluster": "cluster-dog",
            "distance": 0.0,
            "projector_profile": {
                "projector_id": "embedder-ja",
                "projector_version": "1.2.0",
                "metric_id": "cosine-distance",
                "metric_version": "1",
                "direction": "distance_lower_is_closer",
                "scale": "0..2",
                "normalization_id": "none",
            },
            "inventory_revision": "inv-42",
        }

    def test_shared_v1_1_conformance_fixtures_validate(self):
        fixture_path = Path(__file__).parent / "conformance" / "SURGE_v1.1_MINIMAL_PROJECTION.json"
        suite = json.loads(fixture_path.read_text(encoding="utf-8"))
        self.assertEqual(suite["schema_version"], "1.1.0")
        for case in suite["cases"]:
            with self.subTest(case=case["id"]):
                projection = {key: value for key, value in case.items() if key != "id"}
                projection["schema_version"] = suite["schema_version"]
                self.adapter.validate(projection)

    def test_target_and_zero_distance_are_preserved(self):
        result = self.adapter.validate(self.base)
        self.assertEqual(result.target_cluster, "cluster-dog")
        self.assertEqual(result.distance, 0.0)
        self.assertEqual(result.projector_profile.metric_id, "cosine-distance")

    def test_no_target_requires_null_distance(self):
        value = copy.deepcopy(self.base)
        value["target_cluster"] = None
        value["distance"] = None
        result = self.adapter.validate(value)
        self.assertIsNone(result.target_cluster)
        self.assertIsNone(result.distance)

    def test_zero_is_not_missing(self):
        value = copy.deepcopy(self.base)
        value["distance"] = 0
        self.assertEqual(self.adapter.validate(value).distance, 0.0)

    def test_no_target_with_numeric_distance_is_rejected(self):
        value = copy.deepcopy(self.base)
        value["target_cluster"] = None
        with self.assertRaises(MinimalProjectionV11Rejected):
            self.adapter.validate(value)

    def test_target_with_null_distance_is_rejected(self):
        value = copy.deepcopy(self.base)
        value["distance"] = None
        with self.assertRaises(MinimalProjectionV11Rejected):
            self.adapter.validate(value)

    def test_non_finite_distance_is_rejected(self):
        for distance in (math.nan, math.inf, -math.inf):
            value = copy.deepcopy(self.base)
            value["distance"] = distance
            with self.subTest(distance=distance):
                with self.assertRaises(MinimalProjectionV11Rejected):
                    self.adapter.validate(value)

    def test_invalid_metric_profile_and_extra_semantics_are_rejected(self):
        value = copy.deepcopy(self.base)
        value["projector_profile"].pop("normalization_id")
        with self.assertRaises(MinimalProjectionV11Rejected):
            self.adapter.validate(value)
        value = copy.deepcopy(self.base)
        value["classification"] = "DOG"
        with self.assertRaises(MinimalProjectionV11Rejected):
            self.adapter.validate(value)

    def test_inventory_revision_and_target_are_checked(self):
        result = self.adapter.validate_against_inventory(
            self.base, current_inventory_revision="inv-42",
            cluster_ids={"cluster-dog", "cluster-cat"})
        self.assertEqual(result.target_cluster, "cluster-dog")

        with self.assertRaisesRegex(MinimalProjectionV11Rejected, "STALE_INVENTORY_REVISION"):
            self.adapter.validate_against_inventory(
                self.base, current_inventory_revision="inv-41",
                cluster_ids={"cluster-dog"})

        unknown = copy.deepcopy(self.base)
        unknown["target_cluster"] = "cluster-unknown"
        with self.assertRaisesRegex(MinimalProjectionV11Rejected, "UNKNOWN_TARGET_CLUSTER"):
            self.adapter.validate_against_inventory(
                unknown, current_inventory_revision="inv-42",
                cluster_ids={"cluster-dog"})

        no_target = copy.deepcopy(self.base)
        no_target["target_cluster"] = None
        no_target["distance"] = None
        result = self.adapter.validate_against_inventory(
            no_target, current_inventory_revision="inv-42", cluster_ids=set())
        self.assertIsNone(result.target_cluster)

    def test_blank_information_and_invalid_timestamp_are_rejected(self):
        value = copy.deepcopy(self.base)
        value["information"] = "  "
        with self.assertRaisesRegex(MinimalProjectionV11Rejected, "INFORMATION_MUST_NOT_BE_BLANK"):
            self.adapter.validate(value)
        value = copy.deepcopy(self.base)
        value["observed_at"] = "not-a-time"
        with self.assertRaises(MinimalProjectionV11Rejected):
            self.adapter.validate(value)


if __name__ == "__main__":
    unittest.main()
