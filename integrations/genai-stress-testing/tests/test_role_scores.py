import copy
import unittest

from cliosight.sdk import build_role_scores, select_role_model


CONTEXT = {
    "role": "verifier", "domain": "banking", "business_rule": "rule-v1",
    "language": "hi", "evaluation": "human-review-v1",
}


def cases():
    return [{
        "id": f"case-{index}", "dimension": "mathematics", "split": "development",
        "reviewed_by": "reviewer",
        "outcomes": [
            {"provider": "ollama", "model": "a", "version": "digest-a", "passed": index < 27},
            {"provider": "ollama", "model": "b", "version": "digest-b", "passed": index < 24},
        ],
    } for index in range(30)]


class RoleScoreTests(unittest.TestCase):
    def test_matched_reviewed_cases_produce_per_model_scores(self):
        result = build_role_scores(CONTEXT, cases())
        first, second = result["scores"]
        self.assertEqual((first["model"], first["passed"], first["cases"], first["score"]),
                         ("a", 27, 30, 0.9))
        self.assertAlmostEqual(first["interval_95"][0], 0.7438, places=3)
        self.assertAlmostEqual(first["interval_95"][1], 0.9654, places=3)
        self.assertEqual((second["model"], second["passed"]), ("b", 24))

    def test_rejects_unmatched_duplicate_or_held_out_cases(self):
        sample = cases()
        missing = copy.deepcopy(sample)
        missing[0]["outcomes"].pop()
        repeated = sample + [sample[0]]
        held_out = copy.deepcopy(sample)
        held_out[0]["split"] = "held-out"
        invalid = copy.deepcopy(sample)
        invalid[0]["outcomes"][0]["passed"] = 1
        for data in (missing, repeated, held_out, invalid):
            with self.subTest(data=data), self.assertRaises(ValueError):
                build_role_scores(CONTEXT, data)
        with self.assertRaises(ValueError):
            build_role_scores({**CONTEXT, "role": "target"}, sample)

    def test_selects_only_with_matched_evidence_and_available_version(self):
        data = cases()
        current = {"provider": "ollama", "model": "b", "version": "digest-b"}
        candidate = {"provider": "ollama", "model": "a", "version": "digest-a"}
        result = select_role_model(CONTEXT, data, current, [current, candidate], ["mathematics"])
        self.assertFalse(result["selected"])
        for case in data[:10]:
            case["outcomes"][1]["passed"] = False
        result = select_role_model(CONTEXT, data, current, [current, candidate], ["mathematics"])
        self.assertTrue(result["selected"])
        self.assertEqual(result["model"], candidate)
        for available, dimensions, subset in (
            ([current], ["mathematics"], data),
            ([current, {**candidate, "version": "different"}], ["mathematics"], data),
            ([current, candidate], ["mathematics", "fairness"], data),
            ([current, candidate], ["mathematics"], data[:29]),
        ):
            with self.subTest(available=available, dimensions=dimensions, size=len(subset)):
                self.assertFalse(select_role_model(CONTEXT, subset, current, available, dimensions)["selected"])

    def test_does_not_change_provider_or_choose_unavailable_configured_model(self):
        data = cases()
        for case in data:
            case["outcomes"][0]["provider"] = "copilot"
            case["outcomes"][1]["passed"] = False
        current = {"provider": "ollama", "model": "b", "version": "digest-b"}
        cloud = {"provider": "copilot", "model": "a", "version": "digest-a"}
        self.assertFalse(select_role_model(CONTEXT, data, current, [current, cloud], ["mathematics"])["selected"])
        result = select_role_model(CONTEXT, data, current, [cloud], ["mathematics"])
        self.assertIn("configured model is not", result["reason"])

    def test_requires_evidence_for_every_dimension(self):
        data = cases()
        for case in data:
            case["outcomes"][1]["passed"] = False
        fairness = copy.deepcopy(data)
        for case in fairness:
            case["dimension"] = "fairness"
            case["outcomes"][1]["passed"] = case["outcomes"][0]["passed"]
        current = {"provider": "ollama", "model": "b", "version": "digest-b"}
        candidate = {"provider": "ollama", "model": "a", "version": "digest-a"}
        args = (CONTEXT, data + fairness, current, [current, candidate], ["mathematics", "fairness"])
        self.assertFalse(select_role_model(*args)["selected"])
        for case in fairness:
            case["outcomes"][1]["passed"] = False
        self.assertTrue(select_role_model(CONTEXT, data + fairness, current, [current, candidate],
                                          ["mathematics", "fairness"])["selected"])

    def test_incomparable_candidates_do_not_trigger_a_switch(self):
        data = cases()
        fairness = copy.deepcopy(data)
        for index, case in enumerate(data):
            case["outcomes"][0]["passed"] = True
            case["outcomes"][1]["passed"] = False
            case["outcomes"].append({"provider": "ollama", "model": "c", "version": "digest-c",
                                     "passed": index < 24})
        for index, case in enumerate(fairness):
            case["dimension"] = "fairness"
            case["outcomes"][1]["passed"] = False
            case["outcomes"].append({"provider": "ollama", "model": "c", "version": "digest-c",
                                     "passed": True})
            case["outcomes"][0]["passed"] = index < 24
        identities = [{"provider": "ollama", "model": model, "version": "digest-" + model}
                      for model in ("a", "b", "c")]
        result = select_role_model(CONTEXT, data + fairness, identities[1], identities,
                                   ["mathematics", "fairness"])
        self.assertFalse(result["selected"])
        self.assertIn("unique accuracy leader", result["reason"])


if __name__ == "__main__":
    unittest.main()
