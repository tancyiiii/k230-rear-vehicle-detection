"""Regression checks for the fixed-box range comparison."""

import unittest

from evaluate_range_ablation import evaluate


class RangeAblationTests(unittest.TestCase):
    def test_both_estimators_use_the_same_candidate_box(self):
        truck = [5, 140, 140, 180, 180, 10.0, 0.0, 0, -1, 8.0]
        truck_box = [140.0, 140.0, 180.0, 180.0, 0.9, 5, 1.0]
        person = [6, 150, 100, 170, 180, 10.0, 0.0, 0, -1, 8.0]
        person_box = [150.0, 100.0, 170.0, 180.0, 0.9, 6, 1.0]
        records = [("sequence", 0, 92.38, 164.22, [truck, person],
                    [[], [truck_box, person_box]])]

        result = evaluate(records)

        self.assertEqual(result["truck"]["n"], 1)
        self.assertEqual(len(result["truck"]["mae"]), 3)
        self.assertNotEqual(result["truck"]["mae"][0], result["truck"]["mae"][1])
        self.assertEqual(result["truck"]["mae"][1], result["truck"]["mae"][2])
        self.assertEqual(result["person"]["mae"][0], result["person"]["mae"][2])
        self.assertNotEqual(result["person"]["mae"][1], result["person"]["mae"][2])


if __name__ == "__main__":
    unittest.main()
