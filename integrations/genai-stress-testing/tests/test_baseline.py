"""Offline tests for the isolated baseline-creation workflow."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight import baseline, llm, metrics


def generated_prompts(model, system, prompt, temperature, seed, json_mode):
    if "IDS AND COUNTS: " in prompt:
        counts = json.loads(prompt.split("IDS AND COUNTS: ", 1)[1])
        return json.dumps({
            case_id: {"question": "How many points for %s items?" % count,
                      "task": "Write calculate_points(count) for the rule."}
            for case_id, count in counts.items()
        })
    return json.dumps({"approved": True, "issues": []})


def approve_all(directory, suite):
    baseline.review(directory, suite["id"], "rule", None, True, baseline.fingerprint(suite["rule"]))
    for case in suite["cases"]:
        for language, prompt in case["prompts"].items():
            baseline.review(directory, suite["id"], case["id"], language, True,
                            baseline.fingerprint({"question": prompt["question"], "task": prompt["task"]}))


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = self.tmp.name
        self.provider = patch.dict(llm.PROVIDERS, {"copilot": generated_prompts})
        self.provider.start()
        self.addCleanup(self.provider.stop)
        self.suite = baseline.prepare(self.directory)

    def test_freeze_requires_review_and_detects_changed_approved_content(self):
        with self.assertRaisesRegex(ValueError, "approval"):
            baseline.freeze(self.directory, self.suite["id"])
        approve_all(self.directory, self.suite)
        with self.assertRaisesRegex(ValueError, "Copilot critic"):
            baseline.freeze(self.directory, self.suite["id"])
        baseline.critic_review(self.directory, self.suite["id"])
        frozen = baseline.freeze(self.directory, self.suite["id"])
        self.assertTrue(frozen["frozen"])
        path = Path(self.directory, frozen["id"] + ".json")
        altered = json.loads(path.read_text())
        altered["cases"][0]["prompts"]["en"]["question"] += " Changed."
        path.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, "changed"):
            baseline.load(self.directory, frozen["id"])

    def test_edit_invalidates_prompt_approval_and_ai_review(self):
        approve_all(self.directory, self.suite)
        baseline.critic_review(self.directory, self.suite["id"])
        case = self.suite["cases"][0]
        prompt = case["prompts"]["en"]
        expected = baseline.fingerprint({"question": prompt["question"], "task": prompt["task"]})
        baseline.edit_prompt(self.directory, self.suite["id"], case["id"], "en",
                             prompt["question"] + " Please explain.", prompt["task"], expected)
        edited = baseline.load(self.directory, self.suite["id"])
        self.assertFalse(edited["cases"][0]["prompts"]["en"]["approved"])
        self.assertIsNone(edited["critic"])
        self.assertNotIn("critics", edited)
        with self.assertRaisesRegex(ValueError, "changed"):
            baseline.review(self.directory, self.suite["id"], case["id"], "en", True, expected)

    def test_second_critic_rejection_blocks_freeze(self):
        approve_all(self.directory, self.suite)
        def review(model, *args):
            rejected = model in (baseline.SECOND_CRITIC, baseline.DISPUTE_CRITIC)
            return json.dumps({"approved": not rejected,
                               "issues": ["Incorrect translation"] if rejected else []})
        with patch.dict(llm.PROVIDERS, {"copilot": review}):
            suite = baseline.critic_review(self.directory, self.suite["id"])
        self.assertEqual(len(suite["critics"]), 2)
        with self.assertRaisesRegex(ValueError, "reviewers rejected"):
            baseline.freeze(self.directory, self.suite["id"])

    def test_explicit_ai_approval_requires_two_reviews_and_is_not_human_approval(self):
        reviewed = baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        self.assertFalse(reviewed["rule_approved"])
        self.assertTrue(all(not prompt["approved"] for case in reviewed["cases"]
                            for prompt in case["prompts"].values()))
        self.assertEqual(reviewed["case_approval"]["method"], "ai")
        self.assertEqual(reviewed["case_approval"]["reviewers"],
                         ["copilot:" + baseline.CRITIC, "copilot:" + baseline.SECOND_CRITIC])
        frozen = baseline.freeze(self.directory, self.suite["id"])
        self.assertTrue(frozen["frozen"])
        path = Path(self.directory, frozen["id"] + ".json")
        altered = json.loads(path.read_text())
        altered["case_approval"]["method"] = "human"
        path.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, "Frozen baseline case set changed"):
            baseline.load(self.directory, frozen["id"])

    def test_ai_rejection_or_edit_invalidates_ai_case_approval(self):
        baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        case = self.suite["cases"][0]
        prompt = case["prompts"]["en"]
        expected = baseline.fingerprint({"question": prompt["question"], "task": prompt["task"]})
        baseline.edit_prompt(self.directory, self.suite["id"], case["id"], "en",
                             prompt["question"] + " Please explain.", prompt["task"], expected)
        self.assertNotIn("case_approval", baseline.load(self.directory, self.suite["id"]))
        def reject_second(model, *args):
            rejected = model in (baseline.SECOND_CRITIC, baseline.DISPUTE_CRITIC)
            return json.dumps({"approved": not rejected, "issues": ["Incorrect translation"] if rejected else []})
        with patch.dict(llm.PROVIDERS, {"copilot": reject_second}):
            reviewed = baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        self.assertNotIn("case_approval", reviewed)
        with self.assertRaisesRegex(ValueError, "Human approval"):
            baseline.freeze(self.directory, self.suite["id"])

    def test_dispute_reviewer_resolves_split_and_records_all_votes(self):
        calls = []
        def review(model, *args):
            calls.append(model)
            rejected = model == baseline.SECOND_CRITIC
            return json.dumps({"approved": not rejected,
                               "issues": ["Translation issue"] if rejected else []})
        with patch.dict(llm.PROVIDERS, {"copilot": review}):
            suite = baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        self.assertEqual(calls, [baseline.CRITIC, baseline.SECOND_CRITIC, baseline.DISPUTE_CRITIC])
        self.assertEqual([vote["approved"] for vote in suite["case_approval"]["votes"]],
                         [True, False, True])
        self.assertTrue(baseline.freeze(self.directory, suite["id"])["frozen"])

    def test_unresolved_dispute_requires_human_approval(self):
        def review(model, *args):
            if model == baseline.DISPUTE_CRITIC:
                return json.dumps({"approved": None, "issues": ["Cannot decide"]})
            rejected = model == baseline.SECOND_CRITIC
            return json.dumps({"approved": not rejected, "issues": ["Unclear"] if rejected else []})
        with patch.dict(llm.PROVIDERS, {"copilot": review}):
            with self.assertRaisesRegex(ValueError, "human approval is required"):
                baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        self.assertIsNone(baseline.load(self.directory, self.suite["id"])["case_dispute"]["approved"])
        with self.assertRaisesRegex(ValueError, "Human approval"):
            baseline.freeze(self.directory, self.suite["id"])
        approve_all(self.directory, self.suite)
        self.assertTrue(baseline.freeze(self.directory, self.suite["id"])["frozen"])

    def test_dispute_service_failure_records_human_fallback(self):
        def review(model, *args):
            if model == baseline.DISPUTE_CRITIC:
                raise llm.LLMError("Service unavailable")
            rejected = model == baseline.SECOND_CRITIC
            return json.dumps({"approved": not rejected, "issues": ["Unclear"] if rejected else []})
        with patch.dict(llm.PROVIDERS, {"copilot": review}):
            with self.assertRaisesRegex(ValueError, "human approval is required"):
                baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        suite = baseline.load(self.directory, self.suite["id"])
        self.assertIsNone(suite["case_dispute"]["approved"])
        self.assertIn("Service unavailable", suite["case_dispute"]["issues"][0])
        self.assertNotIn("case_approval", suite)

    def test_human_rejection_overrides_ai_case_approval(self):
        suite = baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        baseline.review(self.directory, suite["id"], "rule", None, False, baseline.fingerprint(suite["rule"]))
        self.assertNotIn("case_approval", baseline.load(self.directory, suite["id"]))
        with self.assertRaisesRegex(ValueError, "Human approval"):
            baseline.freeze(self.directory, suite["id"])

    def test_ai_approval_is_recorded_in_run_cases(self):
        baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        suite = baseline.freeze(self.directory, self.suite["id"])
        reviewers = []
        progress = []

        def target(model, system, prompt, temperature, seed, json_mode):
            if json_mode:
                count = int(re.search(r"\d+", prompt).group())
                return json.dumps({"points": baseline.points(count), "explanation": "test"})
            return "code"

        def language_review(model, *args):
            reviewers.append(model)
            return json.dumps({"approved": True, "issues": []})

        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target, "copilot": language_review}), \
                patch.object(baseline.verify_code, "verify", return_value={"pass": True, "detail": "mock"}):
            state = baseline.run(self.directory, suite["id"], "development", "qwen3:8b",
                                 progress_callback=lambda completed, total: progress.append((completed, total)))
        self.assertEqual(len(state["records"]), 60)
        self.assertEqual(progress, [(completed, 60) for completed in range(61)])
        self.assertEqual(reviewers.count("gemini-4-hydrogen"), 30)
        self.assertEqual(len(reviewers), 30)
        self.assertTrue(all(not record["reviewer_flagged_for_human_review"]
                            for record in state["records"] if record["kind"] == "answer"))
        self.assertTrue(all(record["case_spec"]["baseline_case_approval"] == suite["case_approval"]
                            for record in state["records"]))
        self.assertEqual(metrics.build_run_document(state["records"])["test_count"], 60)

    def test_uncertain_answer_requires_human_decision(self):
        approve_all(self.directory, self.suite)
        baseline.critic_review(self.directory, self.suite["id"])
        baseline.freeze(self.directory, self.suite["id"])
        def target(model, system, prompt, temperature, seed, json_mode):
            if not json_mode:
                return "code"
            count = int(re.search(r"\d+", prompt).group())
            return json.dumps({"points": baseline.points(count), "explanation": "test"})
        def advice(model, *args):
            return json.dumps({"approved": None, "issues": ["Unsure about the explanation"]})
        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target, "copilot": advice}), \
                patch.object(baseline.verify_code, "verify", return_value={"pass": True, "detail": "mock"}):
            state = baseline.run(self.directory, self.suite["id"], "development", "qwen3:8b")
        record = state["records"][0]
        self.assertEqual(len(record["language_advisories"]), 1)
        self.assertEqual(record["language_advisory"]["status"], "uncertain")
        self.assertTrue(record["verdict"]["disputed"])
        self.assertFalse(record["verdict"]["pass"])
        self.assertTrue(record["reviewer_flagged_for_human_review"])
        self.assertFalse(record["human_reviewed"])
        with self.assertRaisesRegex(ValueError, "Review every answer"):
            baseline.send_report(self.directory, state["id"])
        baseline.review_output(self.directory, state["id"], record["rule_id"], record["lang"],
                               True, baseline.fingerprint(record["response"]))
        reviewed = baseline.load_run(self.directory, state["id"])["records"][0]
        self.assertTrue(reviewed["verdict"]["pass"])
        self.assertTrue(reviewed["human_language_review"]["approved"])
        self.assertTrue(reviewed["human_reviewed"])
        self.assertTrue(reviewed["reviewer_flagged_for_human_review"])
        reported = metrics.build_run_document(baseline.load_run(self.directory, state["id"])["records"])
        self.assertTrue(reported["records"][0]["reviewer_flagged_for_human_review"])
        self.assertTrue(reported["records"][0]["human_reviewed"])

    def test_numeric_answer_requires_an_integer_and_nonempty_explanation(self):
        self.assertTrue(baseline._answer_verdict('{"points": 2, "explanation": "ok"}', 2)["pass"])
        for response in ('{"points": true, "explanation": "ok"}',
                         '{"points": 2, "explanation": ""}', "2 points"):
            self.assertFalse(baseline._answer_verdict(response, 2)["pass"])

    def test_inconsistent_language_review_requires_human_review(self):
        response = '{"points": 1, "explanation": "One item earns one point."}'
        def review(model, system, prompt, temperature, seed, json_mode):
            self.assertIn("How many points for 1 item?", prompt)
            self.assertIn("not a request to implement", prompt)
            return json.dumps({"approved": True, "issues": ["It does not implement the function."]})
        with patch.dict(llm.PROVIDERS, {"copilot": review}):
            advisory = baseline._advisory(response, "en", baseline.VERIFIER,
                                          "How many points for 1 item?")
        self.assertIsNone(advisory["approved"])
        self.assertTrue(advisory["reported_approved"])
        self.assertEqual(advisory["issues"], ["It does not implement the function."])

    def test_inconsistent_negative_and_malformed_language_reviews(self):
        response = '{"points": 1, "explanation": "One item earns one point."}'
        with patch.dict(llm.PROVIDERS, {"copilot": lambda *args: '{"approved": false, "issues": []}'}):
            advisory = baseline._advisory(response, "en", baseline.VERIFIER, "How many points for 1 item?")
        self.assertIsNone(advisory["approved"])
        self.assertFalse(advisory["reported_approved"])
        with patch.dict(llm.PROVIDERS, {"copilot": lambda *args: '{"approved": null, "issues": []}'}):
            advisory = baseline._advisory(response, "en", baseline.VERIFIER, "How many points for 1 item?")
        self.assertEqual(advisory["status"], "inconsistent")
        with patch.dict(llm.PROVIDERS, {"copilot": lambda *args: '{"approved": "yes", "issues": []}'}):
            with self.assertRaisesRegex(ValueError, "invalid language review"):
                baseline._advisory(response, "en", baseline.VERIFIER, "How many points for 1 item?")

    def test_inconsistent_advisory_cannot_pass_without_human_review(self):
        approve_all(self.directory, self.suite)
        baseline.critic_review(self.directory, self.suite["id"])
        baseline.freeze(self.directory, self.suite["id"])

        def target(model, system, prompt, temperature, seed, json_mode):
            if not json_mode:
                return "code"
            count = int(re.search(r"\d+", prompt).group())
            return json.dumps({"points": baseline.points(count), "explanation": "test"})

        def advice(model, *args):
            return json.dumps({"approved": True, "issues": ["Contradictory review"]})

        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target, "copilot": advice}), \
                patch.object(baseline.verify_code, "verify", return_value={"pass": True, "detail": "mock"}):
            state = baseline.run(self.directory, self.suite["id"], "development", "qwen3:8b")
        record = state["records"][0]
        self.assertFalse(record["verdict"]["pass"])
        self.assertTrue(record["verdict"]["disputed"])
        self.assertIsNone(record["language_advisories"][0]["approved"])
        with self.assertRaisesRegex(ValueError, "Review every answer"):
            baseline.send_report(self.directory, state["id"])
        baseline.review_output(self.directory, state["id"], record["rule_id"], record["lang"],
                               True, baseline.fingerprint(record["response"]))
        self.assertTrue(baseline.load_run(self.directory, state["id"])["records"][0]["verdict"]["pass"])

    def test_generation_stop_discards_partial_draft(self):
        stopped = False
        calls = []

        def generate(*args):
            nonlocal stopped
            calls.append(args[0])
            stopped = True
            return generated_prompts(*args)

        with patch.dict(llm.PROVIDERS, {"copilot": generate}):
            with self.assertRaises(baseline.BaselineStopped):
                baseline.prepare(self.directory, stop_requested=lambda: stopped)
        self.assertEqual(len(calls), 1)
        self.assertEqual([suite["id"] for suite in baseline.list_suites(self.directory)], [self.suite["id"]])

    def test_review_stop_does_not_save_partial_votes(self):
        stopped = False

        def review(*args):
            nonlocal stopped
            stopped = True
            return json.dumps({"approved": True, "issues": []})

        with patch.dict(llm.PROVIDERS, {"copilot": review}):
            with self.assertRaises(baseline.BaselineStopped):
                baseline.critic_review(self.directory, self.suite["id"], stop_requested=lambda: stopped)
        self.assertIsNone(baseline.load(self.directory, self.suite["id"])["critic"])

    def test_run_stop_saves_completed_records_without_reporting(self):
        baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        baseline.freeze(self.directory, self.suite["id"])
        stopped = False
        calls = []

        def target(model, system, prompt, temperature, seed, json_mode):
            calls.append(json_mode)
            return json.dumps({"points": 1, "explanation": "test"}) if json_mode else "code"

        def verify(*args, **kwargs):
            nonlocal stopped
            stopped = True
            return {"pass": True, "detail": "mock"}

        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target}), \
                patch.object(baseline.verify_code, "verify", side_effect=verify):
            with self.assertRaises(baseline.BaselineStopped):
                baseline.run(self.directory, self.suite["id"], "development", "qwen3:8b",
                             stop_requested=lambda: stopped)
        self.assertEqual(calls, [True, False])
        runs = baseline.runs(self.directory, self.suite["id"])
        self.assertEqual(len(runs), 1)
        state = baseline.load_run(self.directory, runs[0]["id"])
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(len(state["records"]), 2)
        with self.assertRaisesRegex(ValueError, "Only completed"):
            baseline.send_report(self.directory, state["id"])

    def test_run_stop_after_language_review_retains_no_partial_record(self):
        baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        baseline.freeze(self.directory, self.suite["id"])
        stopped = False
        reviews = []

        def review(model, *args):
            nonlocal stopped
            reviews.append(model)
            stopped = True
            return json.dumps({"approved": True, "issues": []})

        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": lambda *args: '{"points":1,"explanation":"ok"}',
                                           "copilot": review}):
            with self.assertRaises(baseline.BaselineStopped):
                baseline.run(self.directory, self.suite["id"], "development", "qwen3:8b",
                             stop_requested=lambda: stopped)
        self.assertEqual(reviews, [baseline.VERIFIER])
        run = baseline.runs(self.directory, self.suite["id"])[0]
        self.assertEqual(run["status"], "stopped")
        self.assertEqual(baseline.load_run(self.directory, run["id"])["records"], [])

    def test_human_language_approval_cannot_override_wrong_points(self):
        approve_all(self.directory, self.suite)
        baseline.critic_review(self.directory, self.suite["id"])
        baseline.freeze(self.directory, self.suite["id"])
        def target(model, system, prompt, temperature, seed, json_mode):
            return '{"points": 999, "explanation": "test"}' if json_mode else "code"
        def advice(model, *args):
            return json.dumps({"approved": False, "issues": ["Language issue"]})
        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target, "copilot": advice}), \
                patch.object(baseline.verify_code, "verify", return_value={"pass": True, "detail": "mock"}):
            state = baseline.run(self.directory, self.suite["id"], "development", "qwen3:8b")
        record = state["records"][0]
        self.assertTrue(record["reviewer_flagged_for_human_review"])
        self.assertFalse(record["language_advisory"]["approved"])
        baseline.review_output(self.directory, state["id"], record["rule_id"], record["lang"],
                               True, baseline.fingerprint(record["response"]))
        self.assertFalse(baseline.load_run(self.directory, state["id"])["records"][0]["verdict"]["pass"])

    def test_mock_run_requires_human_review_before_reporting(self):
        approve_all(self.directory, self.suite)
        baseline.critic_review(self.directory, self.suite["id"])
        baseline.freeze(self.directory, self.suite["id"])

        def target(model, system, prompt, temperature, seed, json_mode):
            if json_mode:
                count = int(re.search(r"\d+", prompt).group())
                return json.dumps({"points": baseline.points(count), "explanation": "test"})
            return "def calculate_points(count): return count"

        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target}), \
                patch.object(baseline.verify_code, "verify", return_value={"pass": True, "detail": "mock"}):
            state = baseline.run(self.directory, self.suite["id"], "development", "qwen3:8b")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(len(state["records"]), 60)
        self.assertEqual(len({record["rule_id"] for record in state["records"]}), 10)
        self.assertEqual(baseline.runs(self.directory, self.suite["id"])[0]["pending_reviews"], 30)
        with self.assertRaisesRegex(ValueError, "Review every answer"):
            baseline.send_report(self.directory, state["id"])
        first_answer = next(record for record in state["records"] if record["kind"] == "answer")
        baseline.review_output(self.directory, state["id"], first_answer["rule_id"], first_answer["lang"],
                               False, baseline.fingerprint(first_answer["response"]))
        self.assertEqual(baseline.runs(self.directory, self.suite["id"])[0]["pending_reviews"], 29)
        for record in state["records"]:
            if record["kind"] == "answer":
                baseline.review_output(self.directory, state["id"], record["rule_id"], record["lang"],
                                       True, baseline.fingerprint(record["response"]))
        state = baseline.load_run(self.directory, state["id"])
        self.assertEqual(baseline.runs(self.directory, self.suite["id"])[0]["pending_reviews"], 0)
        document = metrics.build_run_document(state["records"])
        self.assertEqual(document["test_count"], 60)
        with patch.object(baseline.reporting, "send_from_environment", return_value={
            "task": {"id": "test", "status": {"state": "TASK_STATE_COMPLETED"}}
        }) as sender:
            baseline.send_report(self.directory, state["id"])
        self.assertEqual(sender.call_count, 1)

    def test_sandbox_failure_leaves_run_incomplete(self):
        approve_all(self.directory, self.suite)
        baseline.critic_review(self.directory, self.suite["id"])
        baseline.freeze(self.directory, self.suite["id"])
        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": lambda *args: '{"points":1,"explanation":"ok"}'}), \
                patch.object(baseline.verify_code, "verify", return_value={
                    "pass": False, "detail": "Docker CLI not found; code execution is disabled"}):
            with self.assertRaisesRegex(RuntimeError, "sandbox unavailable"):
                baseline.run(self.directory, self.suite["id"], "development", "qwen3:8b")
        run = baseline.runs(self.directory, self.suite["id"])[0]
        self.assertEqual(run["status"], "in_progress")
        self.assertNotIn("pending_reviews", run)
        with self.assertRaisesRegex(ValueError, "completed"):
            baseline.send_report(self.directory, run["id"])
        state = baseline.load_run(self.directory, run["id"])
        state["status"] = "completed"
        baseline._write(Path(self.directory, "runs", run["id"] + ".json"), state)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            baseline.send_report(self.directory, run["id"])
