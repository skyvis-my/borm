import unittest
from comparison.parity import estimate, metrics


class PairedGate(unittest.TestCase):
    def test_percentiles_use_nearest_rank(self):
        self.assertEqual(metrics(list(range(1000, 0, -1))), (500, 950, 990, 500500))

    def test_p95_gate_uses_upper_bound(self):
        self.assertEqual(estimate([1.0]*200, 1)[-1], "pass")
        self.assertEqual(estimate([1.1]*200, 1)[-1], "fail")
        self.assertEqual(estimate([0.0, 1.2]*100, 1)[-1], "inconclusive")

    def test_invalid_samples(self):
        for block in ([1]*999, [1]*999 + [0]):
            with self.assertRaises(AssertionError):
                metrics(block)
