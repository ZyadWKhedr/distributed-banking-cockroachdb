"""Offline checks for the distribution experiment helpers."""
import unittest
from uuid import UUID

from person6.distribution_lab import BOUNDARIES, percentile, summarize


class DistributionTests(unittest.TestCase):
    def test_eight_uniform_uuid_segments(self):
        points = [0, *(UUID(x).int for x in BOUNDARIES), 2**128]
        self.assertEqual(len(points) - 1, 8)
        self.assertEqual(set(b - a for a, b in zip(points, points[1:])), {2**125})

    def test_replication_and_leases_are_separate(self):
        rows = [
            {"range_id": 1, "lease_holder": 1, "replicas": [1, 2, 3]},
            {"range_id": 2, "lease_holder": 1, "replicas": [1, 2, 3]},
            {"range_id": 3, "lease_holder": 2, "replicas": [1, 2]},
            {"range_id": 3, "lease_holder": 2, "replicas": [1, 2]},
            {"range_id": 4, "lease_holder": None, "replicas": [2, 3]},
        ]
        result = summarize(rows)
        self.assertEqual(result["ranges"], 4)
        self.assertEqual(result["leaseholders_by_node"], {"1": 2, "2": 1})
        self.assertEqual(result["replicas_by_node"], {"1": 3, "2": 4, "3": 3})
        self.assertEqual(result["ranges_with_fewer_than_three_replicas"], 2)
        self.assertEqual(result["missing_leaseholders"], 1)

    def test_nearest_rank_percentiles(self):
        self.assertIsNone(percentile([], .95))
        self.assertEqual(percentile([40, 10, 30, 20], .5), 20)
        self.assertEqual(percentile([40, 10, 30, 20], .95), 40)


if __name__ == "__main__":
    unittest.main()
