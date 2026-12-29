import copy
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from cliosight import adversary, harness, pipeline, reporting


def parameters():
    return {
        "difficulty": "easy", "languages": ["en", "hi", "kannlish"],
        "review_policies": {"en": "ai", "hi": "human", "kannlish": "ai"},
        "roles": {
            "adversary": {"provider": "ollama", "model": "draft"},
            "critic": {"provider": "ollama", "model": "critic"},
            "verifier": {"provider": "ollama", "model": "verifier"},
            "dispute": {"provider": "off", "model": "off"},
        },
        "targets": ["target-one", "target-two"],
    }


def generate(rule, **kwargs):
    return {
        **rule, "reviewed": False, "facts": ["The fee is 100."],
        "function_name": "calculate_fee", "tests": [{"args": [10000], "expected": 100}],
        "questions": {lang: "What is the fee?" for lang in kwargs["languages"]},
        "tasks": {lang: "Implement calculate_fee(amount)." for lang in kwargs["languages"]},
    }


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.request = {
            "parameters": parameters(), "allow_copilot": True,
            "agent_card_url": "http://127.0.0.1:5000/.well-known/agent-card.json",
        }
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.temporary.cleanup)
        self.stack.enter_context(patch.dict(os.environ, {"CLIOSIGHT_A2A_REPORT_TOKEN": "x" * 32}))
        self.preflight = self.stack.enter_context(patch.object(
            pipeline.cli.preflight, "review_file", side_effect=lambda path, audit: Path(path).read_text()))
        self.generate = self.stack.enter_context(patch.object(
            pipeline.cli.adversary, "generate", side_effect=generate))
        self.ai = self.stack.enter_context(patch.dict(
            pipeline.ai_review.llm.PROVIDERS,
            {"copilot": lambda *args: '{"approved":true,"issues":[]}'}))
        self.complete = self.stack.enter_context(patch.object(harness, "complete", return_value="100"))
        for verifier in (harness.verify_answer, harness.verify_code):
            self.stack.enter_context(patch.object(verifier, "verify", return_value={"pass": True}))
        self.send = self.stack.enter_context(patch.object(
            reporting, "send_from_environment",
            return_value={"task": {"id": "task", "status": {"state": "TASK_STATE_COMPLETED"}}}))

    def advance(self):
        while True:
            result = pipeline.advance(self.directory, self.request)
            if result["status"] != "target_completed":
                return result

    def approve(self):
        pending = self.advance()
        self.request["approved_fingerprint"] = pending["fingerprint"]
        return pending

    def test_generate_all_selected_languages_and_pause_then_approve_run_report(self):
        pending = self.approve()
        self.assertEqual(pending["languages"], ["hi"])
        self.assertEqual(set(pending["items"][0]["tasks"]), {"en", "hi", "kannlish"})
        self.assertFalse(adversary.reviewed_for(pending["items"][0], ["hi"], "human"))
        self.complete.assert_not_called()
        self.send.assert_not_called()
        result = self.advance()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["runs"]), 2)
        self.assertEqual(self.complete.call_count, 12)
        self.assertEqual(self.send.call_count, 2)
        self.generate.assert_called_once()
        self.preflight.assert_called_once()
        self.assertTrue(all(call.args[0]["schema_version"] == 3 for call in self.send.call_args_list))
        self.assertEqual(len(list((self.directory / "history").glob("*.json"))), 2)
        self.advance()
        self.assertEqual(self.complete.call_count, 12)
        self.assertEqual(self.send.call_count, 2)

    def test_reporting_failure_resumes_same_run_without_repeating_models(self):
        self.approve()
        self.send.side_effect = reporting.ReportingError("receiver unavailable")
        pending = self.advance()
        self.assertEqual(pending["status"], "pending_report")
        self.assertEqual(self.complete.call_count, 6)
        original = copy.deepcopy(self.send.call_args.args[0])
        self.send.side_effect = None
        self.assertEqual(self.advance()["status"], "completed")
        self.assertEqual(self.send.call_args_list[1].args[0], original)
        self.assertEqual(self.complete.call_count, 12)
        self.generate.assert_called_once()

    def test_all_ai_never_creates_a_human_approval(self):
        self.request["parameters"]["review_policies"]["hi"] = "ai"
        self.assertEqual(self.advance()["status"], "completed")
        saved = json.loads((self.directory / "state.json").read_text())
        self.assertNotIn("reviewed_languages", saved["items"][0])
        self.assertTrue(adversary.reviewed_for(saved["items"][0], ["hi"], "ai"))

    def test_stale_approval_does_not_run_or_regenerate(self):
        self.approve()
        self.request["approved_fingerprint"] = "old"
        self.assertEqual(self.advance()["status"], "pending_review")
        self.generate.assert_called_once()
        self.complete.assert_not_called()

    def test_cloud_opt_in_configuration_changes_and_interruption_fail_closed(self):
        self.request["allow_copilot"] = False
        with self.assertRaisesRegex(ValueError, "consent"):
            self.advance()
        self.preflight.assert_not_called()
        self.request["allow_copilot"] = True
        self.approve()
        self.request["parameters"]["targets"] = ["changed"]
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            self.advance()
        self.complete.assert_not_called()
        self.request["parameters"] = parameters()
        path = self.directory / "state.json"
        state = json.loads(path.read_text())
        state["status"] = "running"
        path.write_text(json.dumps(state))
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.advance()
        self.complete.assert_not_called()

    def test_ai_rejection_is_not_reported(self):
        self.request["parameters"]["review_policies"]["hi"] = "ai"
        with patch.dict(pipeline.ai_review.llm.PROVIDERS,
                        {"copilot": lambda *args: '{"approved":false,"issues":["Wrong translation"]}'}):
            with self.assertRaisesRegex(ValueError, "Wrong translation"):
                self.advance()
        self.complete.assert_not_called()
        self.send.assert_not_called()

    def test_sandbox_infrastructure_failure_is_not_reported_as_model_failure(self):
        self.approve()
        with patch.object(harness.verify_code, "verify", return_value={
            "pass": False, "detail": harness.verify_code.SANDBOX_INFRASTRUCTURE_ERRORS[0] + " unavailable",
        }):
            with self.assertRaisesRegex(ValueError, "Sandbox infrastructure"):
                self.advance()
        self.send.assert_not_called()

    def test_target_boundary_persists_progress_for_a_fresh_process(self):
        self.approve()
        first = pipeline.advance(self.directory, self.request)
        self.assertEqual(first["status"], "target_completed")
        self.assertEqual(self.complete.call_count, 6)
        state = json.loads((self.directory / "state.json").read_text())
        self.assertEqual(state["next_target"], 1)
        self.assertEqual(len(state["runs"]), 1)
        self.assertEqual(pipeline.advance(self.directory, self.request)["status"], "completed")
        self.assertEqual(self.complete.call_count, 12)

    def test_medium_and_hard_use_copilot_and_their_own_rule_snapshots(self):
        for level in ("medium", "hard"):
            with self.subTest(level=level), tempfile.TemporaryDirectory() as directory:
                self.request["parameters"]["difficulty"] = level
                for role in ("adversary", "critic", "verifier"):
                    self.request["parameters"]["roles"][role]["provider"] = "copilot"
                pending = pipeline.advance(directory, self.request)
                self.assertEqual(pending["difficulty"], level)
                source = (Path(pipeline.__file__).resolve().parent.parent / "rules" / pipeline.RULES[level]).read_text()
                self.assertEqual(pending["items"][0]["rule_text"], source)
                self.assertEqual(pending["items"][0]["rule_difficulty"], level)
        self.complete.assert_not_called()

    def dual_review(self):
        params = self.request["parameters"]
        params["dual_copilot_review"] = True
        params["roles"]["verifier"] = {"provider": "copilot", "model": "first"}
        params["roles"]["dispute"] = {"provider": "copilot", "model": "second"}
        params["targets"] = ["target-one"]

    def test_dual_case_review_covers_human_languages_and_rejection_stops(self):
        self.dual_review()
        calls = []
        def review(model, *args):
            calls.append(model)
            return json.dumps({"approved": model != "gpt-6.3-astra",
                               "issues": ["Bad translation"] if model == "gpt-6.3-astra" else []})
        with patch.dict(pipeline.ai_review.llm.PROVIDERS, {"copilot": review}):
            with self.assertRaisesRegex(ValueError, "gpt-6.3-astra.*Bad translation"):
                self.advance()
        self.assertEqual(calls, ["claude-opus-5.5", "gpt-6.3-astra"])
        self.complete.assert_not_called()
        self.send.assert_not_called()

    def test_disagreement_pauses_until_each_human_decision_without_repeating_calls(self):
        self.dual_review()
        pending = self.approve()
        item = pending["items"][0]
        self.assertEqual(set(item["ai_reviewed_languages"]), {"en", "hi", "kannlish"})
        self.assertEqual(set(item["second_ai_reviewed_languages"]), {"en", "hi", "kannlish"})
        with patch.object(harness.verify_answer, "verify", return_value={
            "pass": False, "disputed": True, "detail": "Disagreement",
            "dispute": {"pass": True, "detail": "Correct"},
        }):
            pending = self.advance()
        self.assertEqual(pending["status"], "pending_answer_review")
        self.assertEqual(len(pending["answers"]), 3)
        self.assertEqual(self.complete.call_count, 6)
        self.send.assert_not_called()
        self.request["answer_review"] = {
            "fingerprint": pending["fingerprint"], "reviewed_by": "reviewer", "reviewed_at": "today",
            "decisions": {str(answer["index"]): True for answer in pending["answers"]},
        }
        self.assertEqual(self.advance()["status"], "completed")
        self.assertEqual(self.complete.call_count, 6)
        document = self.send.call_args.args[0]
        self.assertEqual(document["failure_count"], 0)
        answers = [record for record in document["records"] if record["kind"] == "answer"]
        self.assertTrue(all(record["human_answer_review"]["approved"] for record in answers))
        self.assertTrue(all(len(record["case_ai_reviews"]) == 2 for record in answers))

    def test_dual_review_requires_distinct_named_copilot_models_for_every_level(self):
        self.dual_review()
        for level in ("easy", "medium", "hard"):
            params = self.request["parameters"]
            params["difficulty"] = level
            for role in ("adversary", "critic"):
                params["roles"][role]["provider"] = "ollama" if level == "easy" else "copilot"
            pipeline.validate(params)
            params["roles"]["dispute"]["model"] = "first"
            with self.assertRaisesRegex(ValueError, "distinct named"):
                pipeline.validate(params)
            params["roles"]["dispute"]["model"] = "second"
            if level != "easy":
                params["targets"] = ["first"]
                with self.assertRaisesRegex(ValueError, "cannot review its own"):
                    pipeline.validate(params)
                params["targets"] = ["target-one"]
