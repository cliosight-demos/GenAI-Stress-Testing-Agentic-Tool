import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight import LANGS, adversary, cli, harness, metrics, reporting, review_assist
from cliosight.llm import LLMError


def record(**changes):
    value = {
        "run_id": "run-1",
        "rule_id": "fee",
        "lang": "en",
        "kind": "answer",
        "target": "ollama:example",
        "completed_at": "2026-12-14T12:00:00+00:00",
        "latency_ms": 10.0,
        "case_fingerprint": "a" * 64,
        "verdict": {"pass": True},
    }
    value.update(changes)
    return value


class MetricsTests(unittest.TestCase):
    def test_baseline_report_records_review_status_for_legacy_answers(self):
        response = '{"points": 1, "explanation": "One point."}'
        fingerprint = hashlib.sha256(json.dumps(
            response, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        answer = record(
            case_spec={"rule_difficulty": None, "baseline_tag": "baseline-creation"},
            response=response, verdict={"pass": True, "disputed": True},
            human_language_review={"approved": True, "response_fingerprint": fingerprint},
        )
        document = metrics.build_run_document([answer])
        self.assertTrue(document["records"][0]["human_reviewed"])
        self.assertTrue(document["records"][0]["reviewer_flagged_for_human_review"])
        self.assertNotIn("human_reviewed", answer)
        answer["human_language_review"]["response_fingerprint"] = "stale"
        answer["verdict"]["disputed"] = False
        document = metrics.build_run_document([answer])
        self.assertFalse(document["records"][0]["human_reviewed"])
        self.assertFalse(document["records"][0]["reviewer_flagged_for_human_review"])

    def test_grouped_metrics_are_stable_and_distinguish_changed_cases(self):
        samples = [
            record(),
            record(latency_ms=20, verdict={"pass": False}),
            record(case_fingerprint="b" * 64, latency_ms=30),
        ]
        documents = metrics.build_documents(samples)
        self.assertEqual(len(documents), 2)
        first = documents[0]
        self.assertEqual((first["test_count"], first["failure_count"]), (2, 1))
        self.assertEqual(first["mean_latency_ms"], 15)
        self.assertEqual(first["p95_latency_ms"], 20)
        self.assertIsNone(first["token_usage"])
        self.assertNotEqual(first["workload"], documents[1]["workload"])
        self.assertEqual(documents, metrics.build_documents(list(reversed(samples))))
        self.assertEqual(reporting.validate_payload(first), first)

    def test_missing_timing_or_ambiguous_data_fails(self):
        incomplete = record()
        del incomplete["latency_ms"]
        for records in (
            [incomplete],
            [record(verdict={"pass": "yes"})],
            [record(completed_at="2026-12-14T00:00:00")],
            [record(), record(run_id="other")],
        ):
            with self.subTest(records=records), self.assertRaises(ValueError):
                metrics.build_documents(records)

    def test_harness_records_real_timing_and_workload_fingerprint(self):
        item = {
            "reviewed": True,
            "rule_id": "fee",
            "rule_difficulty": "easy",
            "rule_text": "The answer is 1.",
            "facts": ["The answer is 1."],
            "questions": {"en": "What is the answer?"},
            "tasks": {"en": "Write code."},
            "tests": [],
            "function_name": "f",
        }
        with patch.object(harness, "role_config", return_value=("ollama", "example")), \
                patch.object(harness, "complete", return_value="1"), \
                patch.object(harness.verify_answer, "verify", return_value={"pass": True}):
            first = harness.run([item], kinds=("answer",), langs=("en",))[0]
            second = harness.run([copy.deepcopy(item)], kinds=("answer",), langs=("en",))[0]
        self.assertGreaterEqual(first["latency_ms"], 0)
        self.assertEqual(first["case_fingerprint"], second["case_fingerprint"])
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(len(metrics.build_documents([first])), 1)
        self.assertEqual(first["verification"]["method"], "model-and-number-gate")
        self.assertEqual(first["verification"]["verifier"], "ollama:example")
        self.assertEqual(first["rule_difficulty"], "easy")
        self.assertEqual(first["case_spec"]["rule_difficulty"], "easy")

    def test_ollama_sampling_limits_are_recorded(self):
        item = {
            "reviewed": True, "rule_id": "fee", "rule_text": "The answer is 1.",
            "facts": ["The answer is 1."], "questions": {"en": "What is the answer?"},
            "tasks": {}, "tests": [], "function_name": "f",
        }
        with patch.dict(os.environ, {"OLLAMA_NUM_PREDICT": "256", "OLLAMA_NUM_CTX": "4096"}), \
                patch.object(harness, "role_config", return_value=("ollama", "example")), \
                patch.object(harness, "complete", return_value="1"), \
                patch.object(harness.verify_answer, "verify", return_value={"pass": True}):
            sample = harness.run([item], kinds=("answer",), langs=("en",))[0]
        self.assertEqual(sample["case_spec"]["target_options"], {"num_predict": 256, "num_ctx": 4096})
        self.assertEqual(metrics.build_run_document([sample])["records"][0]["verification"], sample["verification"])

    def test_grounded_answer_records_rule_and_checks_without_changing_blind_mode(self):
        item = {
            "reviewed": True, "rule_id": "fee", "rule_text": "The answer is 1.",
            "facts": ["The answer is 1."], "questions": {"en": "What is the answer?"},
            "tasks": {"en": "Write code."}, "tests": [], "function_name": "f",
        }
        with patch.object(harness, "role_config", return_value=("mock", "mock")), \
                patch.object(harness, "complete", return_value="1"), \
                patch.object(harness.verify_answer, "verify", return_value={"pass": True}):
            blind = harness.run([item], kinds=("answer",), langs=("en",))[0]
            grounded = harness.run([item], kinds=("answer",), langs=("en",), ground_answers=True)[0]
        self.assertNotIn(item["rule_text"], blind["system"])
        self.assertIn(item["rule_text"], grounded["system"])
        self.assertEqual(grounded["case_spec"]["rule"], item["rule_text"])
        self.assertEqual(grounded["case_spec"]["checks"], item["facts"])
        self.assertNotEqual(blind["case_fingerprint"], grounded["case_fingerprint"])
        item["facts"].append("Changed later.")
        self.assertEqual(grounded["case_spec"]["checks"], ["The answer is 1."])

    def test_completed_runs_are_archived_without_overwriting_earlier_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "results.json")
            first = [{"run_id": "a" * 32, "case_spec": {"rule": "first"}}]
            second = [{"run_id": "b" * 32, "case_spec": {"rule": "second"}}]
            first_path = harness.save_run(first, path)
            second_path = harness.save_run(second, path)
            self.assertEqual(harness.load(first_path), first)
            self.assertEqual(harness.load(second_path), second)
            self.assertEqual(harness.load(path), second)
            self.assertEqual(os.stat(first_path).st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                harness.save_run(first, path)
            self.assertEqual(harness.load(path), second)

    def test_details_are_opt_in_and_require_run_snapshots(self):
        sample = record(case_spec={"rule": "Fee is 100.", "checks": ["100"]})
        aggregate = metrics.build_documents([sample])[0]
        detailed = metrics.build_documents([sample], include_details=True)[0]
        self.assertNotIn("records", aggregate)
        self.assertEqual(detailed["schema_version"], 2)
        self.assertEqual(detailed["records"], [sample])
        del sample["case_spec"]
        with self.assertRaises(reporting.ReportingError):
            metrics.build_documents([sample], include_details=True)

    def test_complete_run_uses_recorded_local_completion_day(self):
        samples = [
            record(case_spec={"rule": "r", "checks": []},
                   completed_at="2026-12-14T23:59:00+05:30"),
            record(lang="hi", case_spec={"rule": "r", "checks": []},
                   completed_at="2026-12-15T00:01:00+05:30",
                   latency_ms=20, verdict={"pass": False}),
        ]
        result = metrics.build_run_document(samples)
        self.assertEqual((result["schema_version"], result["run_id"]), (3, "run-1"))
        self.assertEqual((result["period_end"], result["test_count"], result["failure_count"]),
                         ("2026-12-15", 2, 1))
        self.assertEqual((result["mean_latency_ms"], result["p95_latency_ms"]), (15, 20))

    def test_automatic_reporting_archives_first_and_surfaces_failures(self):
        item = {
            "reviewed": True, "rule_id": "fee", "rule_text": "The answer is 1.",
            "facts": ["The answer is 1."], "questions": {"en": "What is the answer?"},
            "tasks": {"en": "Write code."}, "tests": [], "function_name": "f",
        }
        with patch.dict(os.environ, {"CLIOSIGHT_AUTO_REPORT": "1"}), \
                patch.object(harness, "role_config", return_value=("mock", "mock")), \
                patch.object(harness, "complete", return_value="1"), \
                patch.object(harness.verify_answer, "verify", return_value={"pass": True}), \
                patch.object(harness, "archive_run", return_value="runs/history/saved.json") as archive, \
                patch.object(reporting, "send_from_environment",
                             side_effect=reporting.ReportingError("receiver unavailable")):
            with self.assertRaisesRegex(RuntimeError, "saved.json.*receiver unavailable"):
                harness.run([item], kinds=("answer",), langs=("en",))
            archive.assert_called_once()

    def test_cli_lists_groups_or_selects_one_document(self):
        samples = [record(), record(case_fingerprint="b" * 64)]
        with patch.object(harness, "load", return_value=samples), \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            cli.main(["report-metrics"])
        listed = json.loads(stdout.getvalue())
        with patch.object(harness, "load", return_value=samples), \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            cli.main(["report-metrics", "--index", "1"])
        self.assertEqual(json.loads(stdout.getvalue()), listed[1])
        with patch.object(harness, "load", return_value=samples), self.assertRaises(SystemExit):
            cli.main(["report-metrics", "--index", "2"])


class LateFeeReferenceRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.items = Path(self.tmp.name) / "items.json"
        self.output = Path(self.tmp.name) / "reference-results.json"
        root = Path(__file__).resolve().parents[1]
        self.reference = json.loads((root / "examples/late_fee_reference.json").read_text(encoding="utf-8"))
        self.item = {
            "rule_id": "late_fee_calculator",
            "rule_text": (root / "rules/late_fee_calculator.md").read_text(encoding="utf-8"),
            "reviewed": True,
            "function_name": "calculate_late_fee",
            "tasks": {"en": "Write calculate_late_fee(balance, payment_missed)."},
            "tests": [{"args": [1], "expected": 99}],
        }

    def run_reference(self, extra=()):
        self.items.write_text(json.dumps([self.item]), encoding="utf-8")
        cli.main([
            "--items", str(self.items), "run-late-fee-reference",
            "--output", str(self.output), "--languages", "en", *extra,
        ])

    def test_runs_separately_with_reference_checks(self):
        with patch.object(harness, "run", return_value=[record(kind="code")]) as run:
            self.run_reference(["--confirm-task-contract"])
        item = run.call_args.args[0][0]
        self.assertEqual(item["tests"], self.reference["tests"])
        self.assertEqual(run.call_args.kwargs["kinds"], ("code",))
        self.assertEqual(run.call_args.kwargs["langs"], ["en"])
        self.assertEqual(json.loads(self.items.read_text(encoding="utf-8"))[0]["tests"], self.item["tests"])
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8"))[0]["kind"], "code")

    def test_fails_before_target_for_unreviewed_mismatched_or_existing_output(self):
        for change in (
            {"reviewed": False},
            {"rule_text": "changed"},
            {"function_name": "late_fee"},
            {"tasks": {"en": "Write a function."}},
        ):
            with self.subTest(change=change):
                original = self.item.copy()
                self.item.update(change)
                with patch.object(harness, "run") as run, self.assertRaises(SystemExit):
                    self.run_reference(["--confirm-task-contract"])
                run.assert_not_called()
                self.item = original
        self.output.write_text("existing", encoding="utf-8")
        with patch.object(harness, "run") as run, self.assertRaises(SystemExit):
            self.run_reference(["--confirm-task-contract"])
        run.assert_not_called()
        self.assertEqual(self.output.read_text(encoding="utf-8"), "existing")

    def test_requires_contract_confirmation_and_unchanged_source(self):
        with patch.object(harness, "run") as run, self.assertRaises(SystemExit):
            self.run_reference()
        run.assert_not_called()
        with patch.object(Path, "read_bytes", return_value=b"changed"), \
                patch.object(harness, "run") as run, self.assertRaises(SystemExit):
            self.run_reference(["--confirm-task-contract"])
        run.assert_not_called()

    def test_reference_run_executes_code_in_existing_verifier(self):
        code = """def calculate_late_fee(balance, payment_missed):
    if not payment_missed or balance <= 100: return 0
    if balance <= 500: return 100
    if balance <= 5000: return 500
    if balance <= 10000: return 750
    return 1000
"""
        with patch.object(harness, "complete", return_value=code), \
                patch.object(harness, "role_config", return_value=("mock", "mock")):
            self.run_reference(["--confirm-task-contract"])
        result = json.loads(self.output.read_text(encoding="utf-8"))[0]
        self.assertTrue(result["verdict"]["pass"], result)
        self.assertEqual(result["verdict"]["detail"], "29/29 tests passed")
        self.assertEqual(result["kind"], "code")
        self.assertEqual(len(result["case_fingerprint"]), 64)


class ReviewAssistanceTests(unittest.TestCase):
    def item(self):
        return {
            "rule_id": "fee", "rule_text": "Fee is 100.",
            "facts": ["Fee is 100."], "tests": [{"args": [1], "expected": 100}],
            "questions": {lang: "question " + lang for lang in LANGS},
            "tasks": {lang: "task " + lang for lang in LANGS},
            "reviewed": False,
        }

    def test_simulation_is_separate_and_never_approves(self):
        item = self.item()
        with tempfile.TemporaryDirectory() as tmp:
            items = Path(tmp) / "items.json"
            output = Path(tmp) / "review.json"
            items.write_text(json.dumps([item]), encoding="utf-8")
            with patch.object(review_assist, "_local_completion") as complete:
                cli.main(["--items", str(items), "review-assist", "--simulate", "--output", str(output)])
                complete.assert_not_called()
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "simulated_not_reviewed")
            self.assertEqual(json.loads(items.read_text(encoding="utf-8"))[0], item)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(SystemExit):
                cli.main(["--items", str(items), "review-assist", "--simulate", "--output", str(output)])

    def test_ai_review_is_advisory_and_fails_on_invalid_output(self):
        def complete(model, prompt):
            if model == review_assist.NORMALIZER:
                return json.dumps({"english_translation": "translation"})
            return json.dumps({"issues": ["Check the boundary."]})

        with patch.object(review_assist, "_local_completion", side_effect=complete) as call:
            result = review_assist.build([self.item()])
        self.assertEqual(call.call_count, 8)
        kannada = next(row for row in result["items"][0]["comparisons"] if row["language"] == "kn")
        self.assertEqual(kannada["status"], "ai_assisted_not_human_verified")
        self.assertEqual(kannada["assistance"]["tasks"]["issues"], ["Check the boundary."])
        self.assertNotIn("reviewed", result["items"][0])
        with patch.object(review_assist, "_local_completion", return_value="{}"):
            with self.assertRaisesRegex(LLMError, "lacks an English translation"):
                review_assist.build([self.item()])

    def test_remote_ollama_is_rejected(self):
        with patch.dict("os.environ", {"OLLAMA_BASE_URL": "http://example.com:11434"}):
            with self.assertRaisesRegex(LLMError, "local Ollama"):
                review_assist._local_completion("model", "prompt")


class KannlishTests(unittest.TestCase):
    def item(self):
        return {
            "reviewed": True,
            "rule_id": "fee",
            "rule_text": "The answer is 1.",
            "facts": ["The answer is 1."],
            "questions": {lang: "question " + lang for lang in LANGS},
            "tasks": {lang: "task " + lang for lang in LANGS},
            "tests": [{"args": [1], "expected": 1}],
            "function_name": "f",
        }

    def test_mock_generation_includes_kannlish(self):
        source = (Path(__file__).resolve().parents[1] / "rules/late_fee_calculator.md").read_text(encoding="utf-8")
        with patch.dict("os.environ", {"ADVERSARY_PROVIDER": "mock", "CRITIC_PROVIDER": "mock"}):
            item = adversary.generate({"rule_id": "fee", "rule_text": source})
        self.assertTrue(item["questions"]["kannlish"])
        self.assertTrue(item["tasks"]["kannlish"])

    def test_harness_sends_both_kannlish_prompts_and_reports_language(self):
        with patch.object(harness, "role_config", return_value=("mock", "mock")), \
                patch.object(harness, "complete", return_value="response") as complete, \
                patch.object(harness.verify_answer, "verify", return_value={"pass": True}), \
                patch.object(harness.verify_code, "verify", return_value={"pass": True}):
            records = harness.run([self.item()])
        self.assertEqual(len(records), 10)
        self.assertEqual([r["kind"] for r in records if r["lang"] == "kannlish"], ["answer", "code"])
        self.assertIn("question kannlish", [call.args[1] for call in complete.call_args_list])
        self.assertIn("task kannlish", [call.args[1] for call in complete.call_args_list])

    def test_legacy_items_fail_before_any_target_calls_or_approval(self):
        legacy = self.item()
        del legacy["tasks"]["kannlish"]
        with patch.object(harness, "complete") as complete, \
                self.assertRaisesRegex(RuntimeError, "tasks for kannlish"):
            harness.run([self.item(), legacy])
        complete.assert_not_called()
        legacy["reviewed"] = False
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "items.json"
            path.write_text(json.dumps([legacy]), encoding="utf-8")
            with self.assertRaises(SystemExit):
                cli.main(["--items", str(path), "review", "--approve"])
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))[0]["reviewed"])


if __name__ == "__main__":
    unittest.main()
