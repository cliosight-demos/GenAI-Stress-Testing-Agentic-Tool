import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from cliosight import role_committee
from cliosight.role_routing import fingerprint


def evidence():
    return {
        "purpose": "supporting_role_evaluation",
        "context": {"role": "verifier", "domain": "fictional",
                    "business_rule": "synthetic-rule", "language": "en",
                    "evaluation": "fixture-v1"},
        "required_dimensions": ["accuracy"],
        "cases": [{
            "id": "case-1", "dimension": "accuracy", "split": "development",
            "reviewed_by": "pending",
            "outcomes": [{"provider": "ollama", "model": "a",
                          "version": "version-a", "passed": True}],
        }],
        "artifacts": [{
            "id": "case-1", "dimension": "accuracy", "scenario": "A fictional scenario",
            "expected": "42", "outputs": [{"provider": "ollama", "model": "a",
                                             "version": "version-a", "response": "42"}],
        }],
    }


class CommitteeTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, tzinfo=timezone.utc)
        self.options = {
            "pending_since": self.now - timedelta(hours=24),
            "owner_review_status": "pending", "synthetic_confirmed": True,
            "cloud_consent": True, "now": self.now,
        }
        self.complete = Mock(return_value='{"approved":true,"issues":[]}')
        self.providers = patch.dict(role_committee.llm.PROVIDERS, {"copilot": self.complete})
        self.providers.start()
        self.addCleanup(self.providers.stop)

    def test_unanimous_distinct_models_review_same_evidence(self):
        data = evidence()
        result = role_committee.review(data, **self.options)
        self.assertTrue(result["approved"])
        self.assertEqual(result["review_type"], "ai_committee")
        self.assertEqual(result["evidence_fingerprint"], fingerprint(data))
        self.assertEqual([call.args[0] for call in self.complete.call_args_list],
                         list(role_committee.MODELS))
        self.assertEqual(len({call.args[2] for call in self.complete.call_args_list}), 1)
        self.assertIn("A fictional scenario", self.complete.call_args.args[2])

    def test_never_invokes_models_before_gates(self):
        for change in (
            {"pending_since": self.now - timedelta(hours=23, minutes=59)},
            {"owner_review_status": "approved"},
            {"owner_review_status": "rejected"},
            {"synthetic_confirmed": False},
            {"cloud_consent": False},
            {"pending_since": datetime(2026, 12, 26)},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                role_committee.review(evidence(), **{**self.options, **change})
        self.complete.assert_not_called()

    def test_rejection_prevents_approval_and_unnecessary_calls(self):
        self.complete.side_effect = [
            '{"approved":true,"issues":[]}',
            '{"approved":false,"issues":["The expected result is unsupported"]}',
        ]
        result = role_committee.review(evidence(), **self.options)
        self.assertFalse(result["approved"])
        self.assertEqual(len(result["reviews"]), 2)
        self.assertEqual(self.complete.call_count, 2)

    def test_invalid_or_incomplete_decision_fails_explicitly(self):
        for value in ("not json", '{"approved":true,"issues":["problem"]}',
                      '{"approved":false,"issues":[]}'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.complete.return_value = value
                role_committee.review(evidence(), **self.options)

    def test_baseline_held_out_and_missing_output_are_rejected(self):
        baseline = evidence()
        baseline["purpose"] = "baseline"
        held_out = evidence()
        held_out["cases"][0]["split"] = "held-out"
        missing = evidence()
        missing["artifacts"][0]["outputs"] = []
        self_review = evidence()
        outcome = self_review["cases"][0]["outcomes"][0]
        artifact = self_review["artifacts"][0]["outputs"][0]
        for item in (outcome, artifact):
            item.update(provider="Copilot", model=role_committee.MODELS[0].upper())
        for data in (baseline, held_out, missing, self_review):
            with self.subTest(data=data), self.assertRaises(ValueError):
                role_committee.review(data, **self.options)
        self.complete.assert_not_called()

    def test_review_is_bound_to_the_immutable_sent_snapshot(self):
        data = evidence()
        original = copy.deepcopy(data)

        def mutate(*args):
            data["artifacts"][0]["expected"] = "changed"
            return json.dumps({"approved": True, "issues": []})

        self.complete.side_effect = mutate
        result = role_committee.review(data, **self.options)
        self.assertEqual(result["evidence_fingerprint"], fingerprint(original))
        self.assertNotEqual(result["evidence_fingerprint"], fingerprint(data))


if __name__ == "__main__":
    unittest.main()
