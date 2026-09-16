from __future__ import annotations

import unittest

from scripts.visual_ml.calibrate_device_thresholds import best_f1
from scripts.visual_ml.evaluate_acceptance import check


class VisualMlPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            {"label": "normal", "score": 0.1},
            {"label": "normal", "score": 0.2},
            {"label": "anomaly", "score": 0.8},
            {"label": "anomaly", "score": 0.9},
        ]

    def test_device_calibration_requires_both_classes(self) -> None:
        threshold, result = best_f1(self.rows)
        missing, missing_result = best_f1([{"label": "normal", "score": 0.1}])

        self.assertEqual(threshold, 0.8)
        self.assertEqual(result["precision"], 1.0)
        self.assertIsNone(missing)
        self.assertEqual(missing_result, {})

    def test_acceptance_comparison_is_explicit(self) -> None:
        self.assertTrue(check("recall", 0.95, ">=", 0.9)["passed"])
        self.assertFalse(check("false_positive_rate", 0.2, "<=", 0.05)["passed"])


if __name__ == "__main__":
    unittest.main()
