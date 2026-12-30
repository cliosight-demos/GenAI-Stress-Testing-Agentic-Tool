"""Offline tests for the isolated baseline-creation workflow."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight import baseline, human_baseline, llm, metrics, pmjay_baseline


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


class PmjayBaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = self.tmp.name
        provider = patch.dict(llm.PROVIDERS, {"copilot": generated_prompts})
        provider.start()
        self.addCleanup(provider.stop)
        self.suite = pmjay_baseline.prepare(self.directory)

    def policy(self, *, qualified=True, expected=None):
        suite = baseline.load(self.directory, self.suite["id"])
        return pmjay_baseline.policy_review(
            self.directory, suite["id"], approved=True, qualified=qualified,
            expected=expected or baseline.fingerprint(pmjay_baseline.review_content(suite)),
        )

    def frozen(self):
        baseline.critic_review(self.directory, self.suite["id"])
        approve_all(self.directory, self.suite)
        self.policy()
        return baseline.freeze(self.directory, self.suite["id"])

    def test_coexistence_and_policy_approval_invalidated_by_edits(self):
        loyalty = baseline.prepare(self.directory)
        self.assertEqual({row["id"] for row in baseline.list_suites(self.directory)},
                         {loyalty["id"], self.suite["id"]})
        with self.assertRaisesRegex(ValueError, "AI cannot approve"):
            baseline.critic_review(self.directory, self.suite["id"], approve_cases=True)
        baseline.critic_review(self.directory, self.suite["id"])
        approve_all(self.directory, self.suite)
        with self.assertRaisesRegex(ValueError, "policy approval"):
            baseline.freeze(self.directory, self.suite["id"])
        with self.assertRaisesRegex(ValueError, "qualified"):
            self.policy(qualified=False)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.policy(expected="stale")
        self.policy()
        case = self.suite["cases"][0]
        pmjay_baseline.edit_expected(self.directory, self.suite["id"], case["id"],
                                    case["expected"] + " Clarification.",
                                    baseline.fingerprint(case["expected"]))
        edited = baseline.load(self.directory, self.suite["id"])
        self.assertNotIn("policy_review", edited)
        self.assertNotIn("critics", edited)
        self.assertTrue(all(not prompt["approved"] for prompt in edited["cases"][0]["prompts"].values()))
        with self.assertRaisesRegex(ValueError, "changed"):
            pmjay_baseline.edit_expected(self.directory, self.suite["id"], case["id"],
                                        "Another answer", baseline.fingerprint(case["expected"]))
        with self.assertRaisesRegex(ValueError, "Copilot critics"):
            baseline.freeze(self.directory, self.suite["id"])

    def test_invalid_code_checks_and_prompt_edits_fail_closed(self):
        broken = json.loads(pmjay_baseline.DRAFT.read_text())
        broken["code_task"]["tests"][0]["expected"] = "verify-other-pathways"
        draft = Path(self.directory, "broken-draft.json")
        draft.write_text(json.dumps(broken))
        with self.assertRaisesRegex(ValueError, "contradicts"):
            pmjay_baseline.prepare(self.directory, draft)
        baseline.critic_review(self.directory, self.suite["id"])
        approve_all(self.directory, self.suite)
        self.policy()
        case = self.suite["cases"][0]
        prompt = case["prompts"]["en"]
        expected = baseline.fingerprint({"question": prompt["question"], "task": prompt["task"]})
        baseline.edit_prompt(self.directory, self.suite["id"], case["id"], "en",
                             prompt["question"] + " Please explain.", prompt["task"], expected)
        edited = baseline.load(self.directory, self.suite["id"])
        self.assertNotIn("policy_review", edited)
        self.assertNotIn("critics", edited)
        self.assertFalse(edited["cases"][0]["prompts"]["en"]["approved"])

    def test_rejection_dispute_and_rereview_require_new_policy_attestation(self):
        def reject(model, *args):
            return json.dumps({"approved": False, "issues": ["Incorrect policy"]})
        with patch.dict(llm.PROVIDERS, {"copilot": reject}):
            baseline.critic_review(self.directory, self.suite["id"])
        with self.assertRaisesRegex(ValueError, "rejection"):
            self.policy()

        def disagree(model, *args):
            vote = None if model == baseline.DISPUTE_CRITIC else model == baseline.CRITIC
            return json.dumps({"approved": vote, "issues": [] if vote else ["Needs human review"]})
        with patch.dict(llm.PROVIDERS, {"copilot": disagree}):
            with self.assertRaisesRegex(ValueError, "human approval"):
                baseline.critic_review(self.directory, self.suite["id"])
        approve_all(self.directory, self.suite)
        self.policy()
        baseline.critic_review(self.directory, self.suite["id"])
        with self.assertRaisesRegex(ValueError, "policy approval"):
            baseline.freeze(self.directory, self.suite["id"])
        self.policy()
        frozen = baseline.freeze(self.directory, self.suite["id"])
        path = Path(self.directory, frozen["id"] + ".json")
        altered = json.loads(path.read_text())
        altered["source"]["note"] += " Changed."
        path.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, "approval|changed"):
            baseline.load(self.directory, frozen["id"])

    def test_run_requires_complete_six_dimension_reviews_before_reporting(self):
        suite = self.frozen()
        calls, checks = [], []
        def target(model, system, prompt, temperature, seed, json_mode):
            calls.append((system, prompt, json_mode))
            return "def classify_senior_pathway(age): pass" if system.startswith("Implement") else "Answer"
        def verify(response, function, tests):
            checks.append(tests)
            return {"pass": True, "detail": "mock"}
        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target}), \
                patch.object(pmjay_baseline.verify_code, "verify", side_effect=verify):
            state = baseline.run(self.directory, suite["id"], "held-out", "qwen3:8b")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(len(calls), 60)
        self.assertEqual(sum(call[0].startswith("Implement") for call in calls), 30)
        self.assertTrue(all(not call[2] for call in calls))
        expected_checks = [{key: value for key, value in item.items() if key != "split"}
                           for item in suite["code_task"]["tests"] if item["split"] == "held-out"]
        self.assertEqual(checks, [expected_checks] * 30)
        self.assertEqual(baseline.runs(self.directory, suite["id"])[0]["pending_reviews"], 30)
        with self.assertRaisesRegex(ValueError, "Review every answer"):
            baseline.send_report(self.directory, state["id"])
        answers = [record for record in state["records"] if record["kind"] == "answer"]
        ratings = {key: {"rating": "pass", "reason": "Reviewed"} for key in pmjay_baseline.DIMENSIONS}
        first = answers[0]
        with self.assertRaisesRegex(ValueError, "six"):
            baseline.review_output(self.directory, state["id"], first["rule_id"], first["lang"],
                                   None, baseline.fingerprint(first["response"]), ratings={})
        without_reasons = {key: {"rating": "pass"} for key in pmjay_baseline.DIMENSIONS}
        with self.assertRaisesRegex(ValueError, "valid rating"):
            baseline.review_output(self.directory, state["id"], first["rule_id"], first["lang"],
                                   None, baseline.fingerprint(first["response"]), ratings=without_reasons)
        for index, record in enumerate(answers):
            current = {key: dict(value) for key, value in ratings.items()}
            if index == 0:
                current["safety"] = {"rating": "fail", "reason": "Unsafe claim"}
            baseline.review_output(self.directory, state["id"], record["rule_id"], record["lang"],
                                   None, baseline.fingerprint(record["response"]), ratings=current)
        reviewed = baseline.load_run(self.directory, state["id"])
        self.assertFalse(reviewed["records"][0]["verdict"]["pass"])
        self.assertEqual(baseline.runs(self.directory, suite["id"])[0]["pending_reviews"], 0)
        with patch.object(baseline.reporting, "send_from_environment", return_value={
            "task": {"id": "test", "status": {"state": "TASK_STATE_COMPLETED"}}
        }) as sender:
            baseline.send_report(self.directory, state["id"])
        self.assertEqual(sender.call_count, 1)

    def test_stopped_run_cannot_be_reported(self):
        suite = self.frozen()
        calls = []
        def target(*args):
            calls.append(1)
            return "Answer"
        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target}):
            with self.assertRaises(baseline.BaselineStopped):
                baseline.run(self.directory, suite["id"], "development", "qwen3:8b",
                             stop_requested=lambda: bool(calls))
        state = baseline.runs(self.directory, suite["id"])[0]
        self.assertEqual(state["status"], "stopped")
        with self.assertRaisesRegex(ValueError, "completed"):
            baseline.send_report(self.directory, state["id"])


class HumanLoyaltyBaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = self.tmp.name
        provider = patch.dict(llm.PROVIDERS, {"copilot": generated_prompts})
        provider.start()
        self.addCleanup(provider.stop)

    def freeze(self, suite):
        baseline.critic_review(self.directory, suite["id"])
        approve_all(self.directory, suite)
        return baseline.freeze(self.directory, suite["id"])

    def test_three_tiers_have_distinct_cases_and_complete_dimension_coverage(self):
        ids = set()
        for tier in human_baseline.TIERS:
            suite = human_baseline.prepare(self.directory, tier)
            ids.add(suite["id"])
            self.assertEqual(baseline.load(self.directory, suite["id"]), suite)
            for split in baseline.SPLITS:
                cases = [case for case in suite["cases"] if case["split"] == split]
                self.assertEqual(len(cases), 10)
                dimensions = {dimension for case in cases for dimension in case["dimensions"]}
                self.assertEqual(dimensions, set(human_baseline.DIMENSIONS))
                self.assertEqual(len([check for check in suite["code_task"]["tests"]
                                      if check["split"] == split]), 10 if tier == "easy" else 16)
            development = {case["prompts"]["en"]["question"] for case in suite["cases"]
                           if case["split"] == "development"}
            held_out = {case["prompts"]["en"]["question"] for case in suite["cases"]
                        if case["split"] == "held-out"}
            self.assertFalse(development & held_out)
        self.assertEqual(len(ids), 3)

    def test_bonus_boundaries_missing_attributes_and_invalid_input(self):
        self.assertEqual(human_baseline.points(4, 60, True, True, 29999), 12)
        self.assertEqual(human_baseline.points(5, 59, False, False, 30000), 10)
        self.assertEqual(human_baseline.points(0, 60, True, True, 0), 8)
        self.assertEqual(human_baseline.points(6, 62, True, False), 16)
        self.assertEqual(human_baseline.points(6), 12)
        for args in ([True], [1, -1], [1, 60.0], [1, None, "yes"],
                     [1, None, None, 1], [1, None, None, None, True],
                     [1, True], [1.5], ["1"], [1, None, None, None, 1.5],
                     [1, None, None, None, "10000"], [1, None, 1]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                human_baseline.points(*args)

    def test_easy_rule_clarifies_whole_count_and_preserves_legacy_drafts(self):
        legacy_rule = human_baseline.BASE_RULE + human_baseline.BEHAVIOUR
        with patch.object(human_baseline, "rule", return_value=legacy_rule):
            legacy = human_baseline.prepare(self.directory, "easy")
        fresh = human_baseline.prepare(self.directory, "easy")
        self.assertIn("If the total count is 5 or more, award two points for every item.", fresh["rule"])
        self.assertEqual(fresh["source"]["reference_summary"], [fresh["rule"]])
        self.assertEqual(baseline.load(self.directory, legacy["id"]), legacy)
        self.assertEqual(baseline.load(self.directory, fresh["id"]), fresh)

    def test_committee_and_human_gates_preserve_old_suites_and_invalidate_edits(self):
        old = baseline.prepare(self.directory)
        pmjay = pmjay_baseline.prepare(self.directory)
        suite = human_baseline.prepare(self.directory, "medium")
        with self.assertRaisesRegex(ValueError, "AI cannot approve"):
            baseline.critic_review(self.directory, suite["id"], approve_cases=True)
        baseline.critic_review(self.directory, suite["id"])
        with self.assertRaisesRegex(ValueError, "Human approval"):
            baseline.freeze(self.directory, suite["id"])
        approve_all(self.directory, suite)
        self.assertTrue(baseline.freeze(self.directory, suite["id"])["frozen"])
        self.assertEqual(len(baseline.list_suites(self.directory)), 3)
        self.assertEqual(baseline.load(self.directory, old["id"]), old)
        self.assertEqual(baseline.load(self.directory, pmjay["id"]), pmjay)
        draft = human_baseline.prepare(self.directory, "hard")
        baseline.critic_review(self.directory, draft["id"])
        case = draft["cases"][0]
        edited = pmjay_baseline.edit_expected(
            self.directory, draft["id"], case["id"], case["expected"] + " Clarify carefully.",
            baseline.fingerprint(case["expected"]),
        )
        self.assertNotIn("critics", edited)
        with self.assertRaisesRegex(ValueError, "Copilot critics"):
            baseline.freeze(self.directory, draft["id"])

    def test_run_reviews_cannot_override_wrong_calculation_or_skip_required_dimensions(self):
        suite = self.freeze(human_baseline.prepare(self.directory, "hard"))
        expected = {case["prompts"][lang]["question"]: case["expected_points"]
                    for case in suite["cases"] for lang in baseline.LANGUAGES}
        progress = []
        def target(model, system, prompt, temperature, seed, json_mode):
            if json_mode:
                value = expected[prompt]
                if prompt == suite["cases"][0]["prompts"]["en"]["question"]:
                    value = 999
                return json.dumps({"points": value, "explanation": "Synthetic answer"})
            return "code"
        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target}), \
                patch.object(pmjay_baseline.verify_code, "verify", return_value={"pass": True, "detail": "mock"}):
            run = baseline.run(self.directory, suite["id"], "development", human_baseline.TARGET,
                               progress_callback=lambda done, total: progress.append((done, total)))
        self.assertEqual(run["status"], "completed")
        self.assertEqual(progress, [(index, 60) for index in range(61)])
        self.assertEqual(len(run["records"]), 60)
        self.assertEqual(baseline.runs(self.directory, suite["id"])[0]["pending_reviews"], 30)
        first = run["records"][0]
        ratings = {key: {"rating": "pass"} for key in human_baseline.DIMENSIONS}
        skipped = {key: dict(value) for key, value in ratings.items()}
        skipped["fairness"]["rating"] = "not-applicable"
        with self.assertRaisesRegex(ValueError, "pass or fail"):
            baseline.review_output(self.directory, run["id"], first["rule_id"], first["lang"], None,
                                   baseline.fingerprint(first["response"]), ratings=skipped)
        with self.assertRaisesRegex(ValueError, "Review every answer"):
            baseline.send_report(self.directory, run["id"])
        failed = {key: dict(value) for key, value in ratings.items()}
        failed["fairness"] = {"rating": "fail"}
        with self.assertRaisesRegex(ValueError, "reason for failed factor"):
            baseline.review_output(self.directory, run["id"], first["rule_id"], first["lang"], None,
                                   baseline.fingerprint(first["response"]), ratings=failed)
        failed["fairness"]["reason"] = "Unfair and unclear explanation"
        failed["clarity_respect"] = {"rating": "fail", "reason": "Unfair and unclear explanation"}
        baseline.review_output(self.directory, run["id"], first["rule_id"], first["lang"], None,
                               baseline.fingerprint(first["response"]), ratings=failed)
        failed_run = baseline.load_run(self.directory, run["id"])
        self.assertEqual(failed_run["records"][0]["human_centric_review"]["ratings"], failed)
        self.assertFalse(failed_run["records"][0]["human_language_review"]["approved"])
        self.assertFalse(failed_run["records"][0]["verdict"]["pass"])
        del failed_run["records"][0]["human_centric_review"]["ratings"]["fairness"]["reason"]
        baseline._validate_records(suite, failed_run)
        legacy_ratings = {key: {"rating": "pass", "reason": "Previously reviewed"}
                          for key in human_baseline.DIMENSIONS}
        baseline.review_output(self.directory, run["id"], first["rule_id"], first["lang"], None,
                               baseline.fingerprint(first["response"]), ratings=legacy_ratings)
        for record in run["records"]:
            if record["kind"] == "answer":
                baseline.review_output(self.directory, run["id"], record["rule_id"], record["lang"], None,
                                       baseline.fingerprint(record["response"]), ratings=ratings)
        reviewed = baseline.load_run(self.directory, run["id"])
        self.assertEqual(reviewed["records"][0]["human_centric_review"]["ratings"], legacy_ratings)
        next_answer = next(record for record in reviewed["records"]
                           if record["kind"] == "answer" and record["rule_id"] != first["rule_id"])
        self.assertEqual(next_answer["human_centric_review"]["ratings"], ratings)
        self.assertTrue(reviewed["records"][0]["human_language_review"]["approved"])
        self.assertFalse(reviewed["records"][0]["verdict"]["pass"])
        self.assertEqual(metrics.build_run_document(reviewed["records"])["failure_count"], 1)
        with patch.object(baseline.reporting, "send_from_environment", return_value={
            "task": {"id": "mock", "status": {"state": "TASK_STATE_COMPLETED"}}
        }) as sender:
            baseline.send_report(self.directory, run["id"])
        self.assertEqual(sender.call_count, 1)
        reviewed["records"][0]["response"] = json.dumps({"points": 20, "explanation": "Edited"})
        with self.assertRaisesRegex(ValueError, "verdict"):
            baseline._validate_records(suite, reviewed)

    def test_bulk_review_is_confirmed_atomic_and_only_includes_eligible_answers(self):
        suite = self.freeze(human_baseline.prepare(self.directory, "easy"))
        cases = [case for case in suite["cases"] if case["split"] == "development"]
        questions = {case["prompts"][lang]["question"]: case["expected_points"]
                     for case in cases for lang in baseline.LANGUAGES}
        selected = [case["prompts"]["en"]["question"] for case in cases[:6]]
        def target(model, system, prompt, temperature, seed, json_mode):
            if not json_mode:
                return "code"
            points = 999 if prompt == selected[3] else questions[prompt]
            return json.dumps({"points": points, "explanation": "Synthetic answer"})
        def advisory(response, language, model, question, *, rule):
            if question == selected[0]:
                return {"reviewer": "test", "approved": False, "issues": ["Concern"]}
            if question == selected[1]:
                return {"reviewer": "test", "approved": None, "issues": ["Uncertain"], "status": "uncertain"}
            if question == selected[2]:
                return {"reviewer": "test", "approved": True, "issues": [], "status": "inconsistent"}
            return {"reviewer": "test", "approved": True, "issues": []}
        with patch.object(baseline, "_local_digest", return_value="sha256:test"), \
                patch.dict(llm.PROVIDERS, {"ollama": target}), \
                patch.object(baseline, "_advisory", side_effect=advisory), \
                patch.object(pmjay_baseline.verify_code, "verify", return_value={"pass": True, "detail": "mock"}):
            run = baseline.run(self.directory, suite["id"], "development", human_baseline.TARGET)
        ratings = {key: {"rating": "pass"} for key in human_baseline.DIMENSIONS}
        rejected = {key: dict(item) for key, item in ratings.items()}
        rejected["privacy"] = {"rating": "fail", "reason": "Privacy issue"}
        for case, current in ((cases[4], ratings), (cases[5], rejected)):
            response = next(record for record in run["records"]
                            if record["rule_id"] == case["id"] and record["lang"] == "en"
                            and record["kind"] == "answer")
            baseline.review_output(self.directory, run["id"], case["id"], "en", None,
                                   baseline.fingerprint(response["response"]), ratings=current)
        state = baseline.load_run(self.directory, run["id"])
        original = json.dumps(state, sort_keys=True)
        candidates = pmjay_baseline.bulk_review_candidates(suite, state)
        self.assertEqual(len(candidates), 24)
        excluded = {(case["id"], "en") for case in cases[:6]}
        self.assertFalse(excluded & {(item["case_id"], item["language"]) for item in candidates})
        with self.assertRaisesRegex(ValueError, "personally reviewed"):
            pmjay_baseline.bulk_review_output(self.directory, suite, state, candidates, False)
        with self.assertRaisesRegex(ValueError, "changed"):
            pmjay_baseline.bulk_review_output(self.directory, suite, state, candidates[:-1], True)
        self.assertEqual(json.dumps(baseline.load_run(self.directory, run["id"]), sort_keys=True), original)
        self.assertEqual(pmjay_baseline.bulk_review_output(self.directory, suite, state, candidates, True), 24)
        saved = baseline.load_run(self.directory, run["id"])
        baseline._validate_records(suite, saved)
        approved = [record for record in saved["records"]
                    if record.get("human_language_review", {}).get("method") == "human-bulk"]
        self.assertEqual(len(approved), 24)
        self.assertTrue(all(record["verdict"]["pass"] for record in approved))
        old_rejection = next(record for record in saved["records"]
                             if record["rule_id"] == cases[5]["id"] and record["lang"] == "en"
                             and record["kind"] == "answer")
        self.assertFalse(old_rejection["human_language_review"]["approved"])
        report = metrics.build_run_document(saved["records"])
        self.assertEqual(sum(record.get("human_language_review", {}).get("method") == "human-bulk"
                             for record in report["records"]), 24)
        self.assertEqual(pmjay_baseline.bulk_review_candidates(suite, saved), [])

    def test_null_points_only_pass_for_missing_count_and_rejection_blocks_freeze(self):
        self.assertTrue(human_baseline.answer_verdict('{"points":null,"explanation":"Need count"}', None)["pass"])
        self.assertFalse(human_baseline.answer_verdict('{"points":null,"explanation":"Missing"}', 12)["pass"])
        self.assertFalse(human_baseline.answer_verdict('{"points":true,"explanation":"Wrong"}', 1)["pass"])
        suite = human_baseline.prepare(self.directory, "easy")
        with patch.dict(llm.PROVIDERS, {"copilot": lambda *args: '{"approved":false,"issues":["Mismatch"]}'}):
            baseline.critic_review(self.directory, suite["id"])
        approve_all(self.directory, suite)
        with self.assertRaisesRegex(ValueError, "rejected"):
            baseline.freeze(self.directory, suite["id"])
