import math
import unittest

from data_preparation import prepare_ml_splits


class MLPreparationTests(unittest.TestCase):
    def setUp(self):
        self.headers = ["value", "color", "label"]
        self.rows = [
            ["", "red", "A"], ["5", "red", "A"], ["1000", "green", "A"],
            ["9", "blue", "A"], ["", "blue", "B"], ["7", "red", "A"],
            ["2000", "green", "A"], ["1", "red", "A"], ["3", "blue", "A"],
            ["11", "blue", "A"],
        ]
        self.options = {
            "train_percent": 60, "validation_percent": 20, "seed": 0,
            "numeric_columns": ["value"], "imputation": "mean", "scaling": "standard",
            "categorical_columns": ["color"], "target_column": "label", "balance": True,
        }

    def test_fit_training_only_encode_unknown_and_balance_training(self):
        headers, splits, summary = prepare_ml_splits(self.headers, self.rows, self.options)
        self.assertEqual(headers, ["value", "color__0", "color__1", "color__unknown", "label"])
        self.assertEqual(summary["categories"]["color"], ["blue", "red"])
        self.assertEqual(summary["rows"], {"train": 10, "validation": 2, "test": 2})
        self.assertEqual([row[-1] for row in splits["train"]].count("A"), 5)
        self.assertEqual([row[-1] for row in splits["train"]].count("B"), 5)
        self.assertEqual(summary["numeric_parameters"]["value"]["impute_value"], 5)
        self.assertAlmostEqual(summary["numeric_parameters"]["value"]["scale"], math.sqrt(40 / 6))
        self.assertAlmostEqual(float(splits["validation"][0][0]), 995 / math.sqrt(40 / 6))
        self.assertEqual(splits["validation"][0][1:4], ["0", "0", "1"])
        self.assertAlmostEqual(float(splits["validation"][1][0]), 0)
        self.assertEqual(prepare_ml_splits(self.headers, self.rows, self.options)[1], splits)
        self.assertEqual(self.rows[0][0], "")

    def test_median_minmax_and_failure_cases(self):
        options = dict(self.options, imputation="median", scaling="minmax", balance=False)
        _, splits, summary = prepare_ml_splits(self.headers, self.rows, options)
        self.assertEqual(summary["numeric_parameters"]["value"]["impute_value"], 5)
        self.assertEqual(summary["numeric_parameters"]["value"]["offset"], 1)
        self.assertEqual(summary["numeric_parameters"]["value"]["scale"], 8)
        self.assertEqual(float(splits["validation"][0][0]), 999 / 8)
        for invalid in (
            {"train_percent": 90, "validation_percent": 10},
            {"numeric_columns": ["value"], "imputation": "none", "scaling": "standard"},
            {"numeric_columns": ["label"], "categorical_columns": ["label"]},
            {"balance": True},
            {"categorical_columns": ["absent"]},
            {"seed": True},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                prepare_ml_splits(self.headers, self.rows, invalid)
        bad_rows = [list(row) for row in self.rows]
        bad_rows[2][0] = "not numeric"
        with self.assertRaisesRegex(ValueError, "non-numeric"):
            prepare_ml_splits(self.headers, bad_rows, self.options)
        constant = [[str(1), row[1], row[2]] for row in self.rows]
        with self.assertRaisesRegex(ValueError, "zero training variation"):
            prepare_ml_splits(self.headers, constant, self.options)

    def test_imputation_only_preserves_existing_numeric_text(self):
        rows = [[str(9007199254740993 + index), "A"] for index in range(10)]
        rows[0][0] = ""
        _, splits, _ = prepare_ml_splits(
            ["value", "label"], rows, {"numeric_columns": ["value"], "imputation": "mean"}
        )
        values = {row[0] for part in splits.values() for row in part}
        self.assertIn("9007199254740994", values)


if __name__ == "__main__":
    unittest.main()
