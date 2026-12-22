import copy
import unittest
from unittest.mock import patch

from cliosight import harness
from cliosight.sdk import compare_runs


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        item = {
            "reviewed": True, "rule_id": "fee", "rule_text": "The answer is 1.",
            "facts": ["The answer is 1."],
            "questions": {"en": "What is the answer?", "hi": "Answer?"},
            "tasks": {}, "tests": [], "function_name": "f",
        }
        with patch.object(harness, "role_config", return_value=("mock", "model")), \
                patch.object(harness, "complete", return_value="1"), \
                patch.object(harness.verify_answer, "verify", side_effect=lambda *args: {"pass": True}):
            self.before = harness.run([item], kinds=("answer",), langs=("en", "hi"))
            self.after = harness.run(
                [item], kinds=("answer",), langs=("en", "hi"), prompt_addition="Check boundaries."
            )

    def test_prompt_change_keeps_cases_and_shows_recoveries_and_regressions(self):
        self.before[0]["verdict"]["pass"] = False
        self.after[1]["verdict"]["pass"] = False
        result = compare_runs(self.before, self.after)
        self.assertEqual(result["summary"], {
            "responses": 2, "baseline_failures": 1, "candidate_failures": 1,
            "recovered": 1, "regressed": 1,
        })
        self.assertFalse(result["verification_unknown"])
        self.assertEqual(result["by_language"]["en"]["recovered"], 1)
        self.assertEqual(result["by_language"]["hi"]["regressed"], 1)

    def test_changed_case_target_or_verifier_cannot_be_compared(self):
        for mutation in ("checks", "target", "verifier"):
            after = copy.deepcopy(self.after)
            if mutation == "checks":
                after[0]["case_spec"]["checks"].append("Changed")
            elif mutation == "target":
                after[0]["target"] = "mock:another"
            else:
                after[0]["verification"]["verifier"] = "mock:another"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                compare_runs(self.before, after)

    def test_old_records_flag_unknown_verification(self):
        for record in self.before + self.after:
            del record["verification"]
        self.assertTrue(compare_runs(self.before, self.after)["verification_unknown"])

    def test_old_ollama_records_flag_unknown_target_options(self):
        for record in self.before + self.after:
            record["target"] = "ollama:model"
        self.assertTrue(compare_runs(self.before, self.after)["target_options_unknown"])

    def test_duplicate_cases_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            compare_runs(self.before + [self.before[0]], self.after)


if __name__ == "__main__":
    unittest.main()
