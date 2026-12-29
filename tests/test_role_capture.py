import unittest
from unittest.mock import patch

from cliosight_app.ai import role_capture


def summary_request():
    return {
        "task": {"kind": "row_summary", "columns": ["value"], "instructions": "One sentence."},
        "models": ["a", "b"], "confirm_synthetic": True,
        "cases": [{"id": str(index), "input": [str(index)], "expected": "value " + str(index)}
                  for index in range(30)],
    }


class FakeModel:
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def check(self):
        pass


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [{"name": "a", "digest": "a" * 64}, {"name": "b", "digest": "b" * 64}]

    def test_capture_uses_actual_role_output_for_each_case(self):
        calls = []

        def summarize(model, columns, values, instructions):
            calls.append((model.name, columns, values, instructions))
            return "value " + values[0] if model.name == "a" else "wrong"

        with patch.object(role_capture, "_catalog", return_value=self.catalog), \
                patch.object(role_capture.summarization, "LocalModel", FakeModel), \
                patch.object(role_capture.summarization, "_summarize_row", side_effect=summarize):
            evidence = role_capture.capture(summary_request())
        self.assertEqual(len(calls), 60)
        self.assertEqual(evidence["context"], role_capture.summary_context(["value"], "One sentence."))
        first = evidence["cases"][0]
        self.assertEqual([item["passed"] for item in first["outcomes"]], [True, False])
        self.assertEqual([item["response"] for item in evidence["artifacts"][0]["outputs"]],
                         ["value 0", "wrong"])
        self.assertEqual(first["reviewed_by"], "pending")

    def test_rejects_unconfirmed_duplicate_and_unversioned_inputs(self):
        request = summary_request()
        request["confirm_synthetic"] = False
        with self.assertRaisesRegex(ValueError, "synthetic"):
            role_capture.capture(request)
        request = summary_request()
        request["cases"][1]["input"] = request["cases"][0]["input"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            role_capture.capture(request)
        request = summary_request()
        request["cases"][0]["input"] = ["x" * 300 + "first"]
        request["cases"][1]["input"] = ["x" * 300 + "second"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            role_capture.capture(request)
        with patch.object(role_capture, "_catalog", return_value=[{"name": "a", "digest": "a" * 64}]):
            with self.assertRaisesRegex(ValueError, "verifiable digest"):
                role_capture.capture(summary_request())

    def test_changed_model_version_aborts_without_returning_evidence(self):
        changed = [self.catalog[0], {"name": "b", "digest": "c" * 64}]
        with patch.object(role_capture, "_catalog", side_effect=[self.catalog, self.catalog, changed]), \
                patch.object(role_capture.summarization, "LocalModel", FakeModel), \
                patch.object(role_capture.summarization, "_summarize_row", return_value="result"):
            with self.assertRaisesRegex(ValueError, "version changed"):
                role_capture.capture(summary_request())

    def test_verifier_capture_uses_real_verdict_gate(self):
        request = {
            "task": {"kind": "verifier", "rule": "The fee is 10.", "language": "en"},
            "models": ["a", "b"], "confirm_synthetic": True,
            "cases": [{"id": str(index), "input": {"answer": "Fee is 10. Case " + str(index),
                       "facts": ["The fee is 10."]}, "expected": False} for index in range(30)],
        }
        llm = role_capture._genai("llm")
        calls = []

        def complete(model, system, prompt, temperature, seed, json_mode):
            calls.append((model, system, prompt, temperature, seed, json_mode))
            return '{"facts":[{"fact":"The fee is 10.","present":true,"evidence":"10"}],"unsupported_claims":[]}'

        with patch.object(role_capture, "_catalog", return_value=self.catalog), \
                patch.dict(llm.PROVIDERS, {"ollama": complete}):
            evidence = role_capture.capture(request)
        self.assertEqual(len(calls), 60)
        self.assertEqual(calls[0][1:2], (None,))
        self.assertEqual(calls[0][3:], (0.0, 0, True))
        self.assertEqual(evidence["context"], role_capture.verifier_context("The fee is 10.", "en"))
        self.assertTrue(all(outcome["passed"] for outcome in evidence["cases"][1]["outcomes"]))


if __name__ == "__main__":
    unittest.main()
