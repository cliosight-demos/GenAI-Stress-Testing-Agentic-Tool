import argparse
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight import agent_loop, cli, preflight


def response(status, issues=None):
    return json.dumps({"status": status, "issues": issues or []})


def issue(kind, detail, old="", new=""):
    return {"kind": kind, "detail": detail, "old": old, "new": new}


class Preflight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rule = self.root / "rule.md"
        self.rule.write_text("April has 31 days.", encoding="utf-8")
        self.audit_dir = str(self.root / "audit")

    def audit(self):
        paths = list(Path(self.audit_dir).glob("*.json"))
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0].stat().st_mode & 0o777, 0o600)
        return json.loads(paths[0].read_text(encoding="utf-8"))

    def test_corrects_original_only_after_independent_confirmation_and_recheck(self):
        correction = issue("objective", "April has 30 days", "31 days", "30 days")
        calls = [
            response("correctable", [correction]),
            json.dumps({"approved": True, "issues": []}),
            response("clear"),
        ]
        with patch.object(preflight, "_call", side_effect=calls) as model:
            result = preflight.review_file(str(self.rule), self.audit_dir)
        self.assertEqual(result, "April has 30 days.")
        self.assertEqual(self.rule.read_text(encoding="utf-8"), result)
        self.assertEqual([call.args[0] for call in model.call_args_list],
                         [preflight.REVIEWER, preflight.CHECKER, preflight.REVIEWER])
        audit = self.audit()
        self.assertEqual(audit["status"], "corrected")
        self.assertEqual(audit["original"], "April has 31 days.")
        self.assertEqual(audit["proposed"], result)

    def test_blocked_ambiguity_and_rejected_fix_leave_original_unchanged(self):
        cases = [
            [response("blocked", [issue("ambiguous", "Closure timing conflicts")])],
            [response("correctable", [issue("objective", "April", "31 days", "30 days")]),
             json.dumps({"approved": False, "issues": ["Policy is unclear"]})],
            [response("correctable", [issue("objective", "April", "31 days", "30 days")]),
             json.dumps({"approved": True, "issues": []}), response("blocked", [issue("ambiguous", "Still unclear")])],
        ]
        for index, calls in enumerate(cases):
            with self.subTest(case=index), patch.object(preflight, "_call", side_effect=calls):
                with self.assertRaisesRegex(ValueError, "PRD preflight blocked"):
                    preflight.review_file(str(self.rule), str(self.root / ("audit-" + str(index))))
                self.assertEqual(self.rule.read_text(encoding="utf-8"), "April has 31 days.")
                audit = next((self.root / ("audit-" + str(index))).glob("*.json"))
                self.assertEqual(json.loads(audit.read_text(encoding="utf-8"))["status"], "blocked")

    def test_invalid_or_nonunique_model_output_fails_closed(self):
        for model_output in (
            "not JSON",
            response("clear", [issue("ambiguous", "conflict")]),
            response("correctable", [issue("objective", "missing", "not present", "new")]),
            response("correctable", [issue("ambiguous", "policy", "31", "30")]),
        ):
            with self.subTest(model_output=model_output), patch.object(preflight, "_call", return_value=model_output):
                with self.assertRaisesRegex(ValueError, "PRD preflight blocked"):
                    preflight.review_file(str(self.rule), self.audit_dir)
                self.assertEqual(self.rule.read_text(encoding="utf-8"), "April has 31 days.")

    def test_clean_rule_requires_independent_checker(self):
        with patch.object(preflight, "_call", side_effect=[
            response("clear"), json.dumps({"approved": False, "issues": ["Wrong month"]}),
        ]) as model:
            with self.assertRaisesRegex(ValueError, "Wrong month"):
                preflight.review_file(str(self.rule), self.audit_dir)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(self.rule.read_text(encoding="utf-8"), "April has 31 days.")

    def test_detects_source_change_before_replacement(self):
        def call(model, prompt):
            if model == preflight.CHECKER:
                self.rule.write_text("Changed by someone else.", encoding="utf-8")
                return json.dumps({"approved": True, "issues": []})
            if "30 days" in prompt:
                return response("clear")
            return response("correctable", [issue("objective", "April", "31 days", "30 days")])

        with patch.object(preflight, "_call", side_effect=call):
            with self.assertRaisesRegex(ValueError, "changed during preflight"):
                preflight.review_file(str(self.rule), self.audit_dir)
        self.assertEqual(self.rule.read_text(encoding="utf-8"), "Changed by someone else.")

    def test_detects_source_change_even_when_no_correction_is_proposed(self):
        def call(model, prompt):
            if model == preflight.CHECKER:
                self.rule.write_text("Changed by someone else.", encoding="utf-8")
                return json.dumps({"approved": True, "issues": []})
            return response("clear")

        with patch.object(preflight, "_call", side_effect=call):
            with self.assertRaisesRegex(ValueError, "changed during preflight"):
                preflight.review_file(str(self.rule), self.audit_dir)
        self.assertEqual(self.rule.read_text(encoding="utf-8"), "Changed by someone else.")

    def test_reviewed_item_needs_regeneration_if_source_requires_fix(self):
        calls = [
            response("correctable", [issue("objective", "April", "31 days", "30 days")]),
            json.dumps({"approved": True, "issues": []}),
            response("clear"),
        ]
        with patch.object(preflight, "_call", side_effect=calls):
            with self.assertRaisesRegex(ValueError, "regenerate"):
                preflight.review("April has 31 days.", self.audit_dir)
        self.assertEqual(self.audit()["status"], "blocked")

    def test_generate_and_new_agent_loop_stop_before_model_work(self):
        args = argparse.Namespace(rules=str(self.root), items=str(self.root / "items.json"),
                                  rule="rule.md", reference=False)
        with patch.object(cli.preflight, "review_file", side_effect=ValueError("ambiguous")) as check, \
                patch.object(cli.adversary, "generate") as draft:
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                cli.cmd_generate(args)
            check.assert_called_once()
            draft.assert_not_called()
        item = {"rule_id": "rule", "rule_text": "conflict", "reviewed": True}
        roles = {role + "_PROVIDER": "mock" for role in ("TARGET", "VERIFIER", "DISPUTE", "ADVERSARY", "CRITIC")}
        with patch.dict(os.environ, roles), \
                patch.object(agent_loop.preflight, "review", side_effect=ValueError("ambiguous")) as check, \
                patch.object(agent_loop.harness, "run") as run:
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                agent_loop.start([item], ["en"], str(self.root / "checkpoint.json"))
            check.assert_called_once()
            run.assert_not_called()
            self.assertFalse((self.root / "checkpoint.json").exists())


if __name__ == "__main__":
    unittest.main()
