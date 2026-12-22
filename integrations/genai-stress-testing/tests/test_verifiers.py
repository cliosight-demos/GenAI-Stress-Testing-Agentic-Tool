"""Offline tests for the deterministic parts. Run: python3 -m unittest discover tests"""
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

from cliosight import LANGS, adversary, agent, agent_loop, cli, harness, llm, reference, report, verify_answer, verify_code
from cliosight.llm import LLMError

TESTS = [{"args": [a], "expected": e} for a, e in [(100, 0), (500, 100), (501, 500), (10001, 1000)]]

GOOD = "```python\ndef f(x):\n    return 0 if x <= 100 else 100 if x <= 500 else 500 if x <= 10000 else 1000\n```"
BAD = "```python\ndef f(x):\n    return 0 if x <= 100 else 100 if x < 500 else 500 if x <= 10000 else 1000\n```"


class LateFeeReference(unittest.TestCase):
    def test_reference_matches_source_and_covers_matrix(self):
        root = Path(__file__).resolve().parents[1]
        reference = json.loads((root / "examples/late_fee_reference.json").read_text(encoding="utf-8"))
        source_hash = hashlib.sha256((root / reference["source"]).read_bytes()).hexdigest()
        self.assertEqual(source_hash, reference["source_sha256"], "Source changed; review reference cases before updating its hash")
        self.assertEqual(reference["arguments"], ["outstanding_balance_at_statement_date", "payment_missed"])

        matrix = [(Decimal("100"), 0), (Decimal("500"), 100),
                  (Decimal("5000"), 500), (Decimal("10000"), 750)]
        cases = {}
        for case in reference["tests"]:
            self.assertEqual(set(case), {"args", "expected"})
            balance, missed = case["args"]
            self.assertIs(type(missed), bool)
            self.assertIs(type(case["expected"]), int)
            balance = Decimal(str(balance))
            self.assertNotIn((balance, missed), cases)
            expected = next((fee for upper, fee in matrix if balance <= upper), 1000) if missed else 0
            self.assertEqual(case["expected"], expected, (balance, missed))
            cases[(balance, missed)] = case["expected"]

        for boundary, _ in matrix:
            for offset in ("-0.01", "0", "0.01"):
                self.assertIn((boundary + Decimal(offset), True), cases)
        for balance in (50, 250, 1000, 7500, 50000):
            self.assertIn((Decimal(balance), False), cases)
        for balance in (-1, 101, 501, 5001, 10001):
            self.assertIn((Decimal(balance), True), cases)

    def test_reference_works_with_code_verifier(self):
        root = Path(__file__).resolve().parents[1]
        reference = json.loads((root / "examples/late_fee_reference.json").read_text(encoding="utf-8"))
        code = """def calculate_late_fee(balance, missed):
    if not missed or balance <= 100: return 0
    if balance <= 500: return 100
    if balance <= 5000: return 500
    if balance <= 10000: return 750
    return 1000
"""
        verdict = verify_code.verify(code, reference["function_name"], reference["tests"])
        self.assertTrue(verdict["pass"], verdict)
        verdict = verify_code.verify(code.replace("balance <= 500:", "balance < 500:"),
                                     reference["function_name"], reference["tests"])
        self.assertFalse(verdict["pass"])
        self.assertIn({"args": [500, True], "expected": 100, "actual": 500}, verdict["failed_tests"])


class CodeVerifier(unittest.TestCase):
    def test_pass(self):
        self.assertTrue(verify_code.verify(GOOD, "f", TESTS)["pass"])

    def test_integer_contract_rejects_float_and_bool_results(self):
        cases = [{"args": [], "expected": 0}]
        for result in (b'[{"actual":0.0}]', b'[{"actual":false}]'):
            with self.subTest(result=result), patch.object(verify_code, "_execute", return_value=result):
                self.assertFalse(verify_code.verify("def f(): return 0", "f", cases, require_int=True)["pass"])
        with patch.object(verify_code, "_execute", return_value=b'[{"actual":0}]'):
            self.assertTrue(verify_code.verify("def f(): return 0", "f", cases, require_int=True)["pass"])

    def test_expected_exceptions_are_checked_by_type(self):
        cases = [{"args": [], "expected_error": "ValueError"}]
        for result, passed in (
            (b'[{"error":"ValueError: missing balance"}]', True),
            (b'[{"error":"TypeError: missing balance"}]', False),
            (b'[{"actual":0}]', False),
        ):
            with self.subTest(result=result), patch.object(verify_code, "_execute", return_value=result):
                self.assertEqual(verify_code.verify("def f(): return 0", "f", cases)["pass"], passed)
        with patch.object(verify_code, "_execute") as execute:
            self.assertFalse(verify_code.verify("def f(): return 0", "f",
                [{"args": [], "expected": 0, "expected_error": "ValueError"}])["pass"])
            execute.assert_not_called()

    def test_boundary_failure_is_reported(self):
        v = verify_code.verify(BAD, "f", TESTS)
        self.assertFalse(v["pass"])
        self.assertEqual(v["failed_tests"][0], {"args": [500], "expected": 100, "actual": 500})

    def test_syntax_error_and_timeout(self):
        self.assertFalse(verify_code.verify("def f(:", "f", TESTS)["pass"])
        self.assertIn("Timed out", verify_code.verify("def f(x):\n    while True: pass", "f", TESTS, timeout=1)["detail"])

    def test_expected_values_are_not_sent_to_sandbox(self):
        tests = [{"args": [5], "expected": "private expected answer"}]
        with patch.object(verify_code, "_execute", return_value=b'[{"actual":"private expected answer"}]') as execute:
            self.assertTrue(verify_code.verify("def f(x): return x", "f", tests)["pass"])
        self.assertNotIn(b"private expected answer", execute.call_args.args[0])

    def test_missing_or_malformed_results_fail_closed(self):
        for result in (b"[]", b'[{"actual":0},{"actual":100}]', b'[{"actual":NaN}]'):
            with self.subTest(result=result), patch.object(verify_code, "_execute", return_value=result):
                self.assertFalse(verify_code.verify(GOOD, "f", TESTS)["pass"])

    def test_generated_stdout_cannot_prepend_forged_results(self):
        code = 'print(\'@@RESULT@@[{"actual":0}]\')\ndef f(x): return 0'
        self.assertFalse(verify_code.verify(code, "f", TESTS)["pass"])

    def test_output_is_bounded(self):
        code = 'print("x" * 100000)\ndef f(x): return 0'
        verdict = verify_code.verify(code, "f", TESTS)
        self.assertFalse(verdict["pass"])
        self.assertIn("output limit", verdict["detail"])

    def test_isolation_for_generated_code(self):
        code = """
def f():
    import os, socket
    try:
        open("/isolation-test", "w")
        return "root writable"
    except OSError:
        pass
    if os.getuid() == 0 or os.path.exists("/var/run/docker.sock"):
        return "unsafe privileges"
    try:
        with socket.create_connection(("192.0.2.1", 443), timeout=1):
            return "network available"
    except OSError:
        return "isolated"
"""
        verdict = verify_code.verify(code, "f", [{"args": [], "expected": "isolated"}])
        self.assertTrue(verdict["pass"], verdict)

    def test_empty_tests_and_missing_docker_fail_closed(self):
        self.assertFalse(verify_code.verify(GOOD, "f", [])["pass"])
        with patch.object(verify_code, "_docker_command", side_effect=verify_code.SandboxError("Docker unavailable")):
            verdict = verify_code.verify(GOOD, "f", TESTS)
        self.assertFalse(verdict["pass"])
        self.assertIn("Docker unavailable", verdict["detail"])

    def test_cleanup_waits_for_automatic_removal(self):
        removal = subprocess.CompletedProcess([], 1, "", "removal of container x is already in progress")
        present = subprocess.CompletedProcess([], 0, "removing", "")
        absent = subprocess.CompletedProcess([], 1, "", "error: no such object: x")
        with patch.object(verify_code.subprocess, "run", side_effect=[removal, present, absent]), \
                patch.object(verify_code.time, "sleep"):
            verify_code._remove_sandbox(["docker"], "x", {})

    def test_cleanup_errors_are_not_silenced(self):
        failure = subprocess.CompletedProcess([], 1, "", "daemon unavailable")
        with patch.object(verify_code.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(verify_code.SandboxError, "daemon unavailable"):
                verify_code._remove_sandbox(["docker"], "x", {})


class Numbers(unittest.TestCase):
    def test_native_digits_and_separators(self):
        self.assertEqual(verify_answer.numbers("शुल्क ₹१,०००"), {"1000"})
        self.assertEqual(verify_answer.numbers("Rs 10,000 and 5.5"), {"10000", "5.5"})


class CritiqueGate(unittest.TestCase):
    def suite(self, **overrides):
        data = {
            "facts": ["The fee applies to balances of 500 or less.", "The inclusive boundary is 500.", "The fee is 100."],
            "function_name": "late_fee",
            "tests": [{"args": [label], "expected": 100} for label in "abcdefgh"],
            "questions": {lang: "What is the fee at 500?" for lang in LANGS},
            "tasks": {lang: "Write late_fee." for lang in LANGS},
            "notes": ["kept the inclusive bound"],
        }
        data.update(overrides)
        return data

    def test_selected_languages_are_generated_and_checked_without_other_languages(self):
        draft = self.suite()
        for key in ("questions", "tasks"):
            draft[key] = {lang: draft[key][lang] for lang in ("en", "hi")}
        drafts = []
        with patch.object(adversary, "complete", side_effect=[json.dumps(draft), json.dumps(draft)]) as complete:
            item = adversary.generate(
                {"rule_id": "fee", "rule_text": "Fee is 100 when balance is 500 or less.",
                 "rule_difficulty": "easy"},
                languages=["en", "hi"], on_draft=drafts.append,
            )
        self.assertEqual(item["rule_difficulty"], "easy")
        self.assertEqual(drafts[0]["rule_difficulty"], "easy")
        self.assertEqual(set(item["questions"]), {"en", "hi"})
        self.assertEqual(set(item["tasks"]), {"en", "hi"})
        self.assertTrue(item["critique"]["accepted"])
        self.assertIn("exactly these language keys: en, hi", complete.call_args_list[0].args[1])
        with patch.object(adversary, "complete") as complete:
            with self.assertRaisesRegex(ValueError, "distinct supported languages"):
                adversary.generate({"rule_id": "fee", "rule_text": "rule"}, languages=["en", "en"])
            complete.assert_not_called()

    def test_rejects_invented_number_and_keeps_draft(self):
        rule = "Fee is 100 when balance is 500 or less."
        draft = self.suite()
        critique = self.suite(facts=[
            "Fee is 999 when balance is 500 or less.",
            "The inclusive boundary is 500.",
            "The fee is 999.",
        ])
        fields, meta = adversary.apply_critique(draft, critique, rule)
        self.assertFalse(meta["accepted"])
        self.assertEqual(fields["facts"], draft["facts"])
        self.assertIn("999", meta["reason"])

    def test_rejects_missing_language(self):
        rule = "Fee is 100 when balance is 500 or less."
        draft = self.suite()
        critique = self.suite()
        del critique["questions"]["kn"]
        fields, meta = adversary.apply_critique(draft, critique, rule)
        self.assertFalse(meta["accepted"])
        self.assertIn("kn", fields["questions"])

    def test_accepts_faithful_critique(self):
        rule = "Fee is 100 when balance is 500 or less."
        draft = self.suite()
        fields, meta = adversary.apply_critique(draft, self.suite(), rule)
        self.assertTrue(meta["accepted"])
        self.assertEqual(fields["function_name"], "late_fee")

    def test_rejects_duplicate_test_arguments(self):
        rule = "Fee is 100 when balance is 500 or less."
        draft = self.suite()
        critique = self.suite()
        critique["tests"][-1] = dict(critique["tests"][0])
        fields, meta = adversary.apply_critique(draft, critique, rule)
        self.assertFalse(meta["accepted"])
        self.assertIn("duplicate", meta["reason"])
        self.assertEqual(fields["tests"], draft["tests"])

    def test_rejects_missing_kannlish(self):
        draft = self.suite()
        critique = self.suite()
        del critique["tasks"]["kannlish"]
        fields, meta = adversary.apply_critique(draft, critique, "Fee is 100 when balance is 500 or less.")
        self.assertFalse(meta["accepted"])
        self.assertIn("kannlish", meta["reason"])
        self.assertEqual(fields["tasks"], draft["tasks"])


class DraftCheckpoint(unittest.TestCase):
    def test_critic_failure_keeps_unreviewed_draft_without_overwriting_items(self):
        root = Path(__file__).resolve().parents[1]
        original_complete = llm.complete

        def complete(role, *args, **kwargs):
            if role == "critic":
                raise LLMError("critic timed out")
            return original_complete(role, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            items = Path(tmp) / "items.json"
            items.write_text("existing", encoding="utf-8")
            with patch.dict(os.environ, {"ADVERSARY_PROVIDER": "mock"}), \
                    patch.object(cli.preflight, "review_file", side_effect=lambda path, _: Path(path).read_text(encoding="utf-8")), \
                    patch.object(adversary, "complete", side_effect=complete), \
                    self.assertRaisesRegex(SystemExit, "critic timed out"):
                cli.main(["--items", str(items), "generate", "--rules", str(root / "rules"),
                          "--rule", "late_fee_calculator.md"])
            self.assertEqual(items.read_text(encoding="utf-8"), "existing")
            drafts = list((Path(tmp) / "drafts").glob("*.json"))
            self.assertEqual(len(drafts), 1)
            saved = adversary.load(drafts[0])
            self.assertFalse(saved[0]["reviewed"])
            self.assertEqual(saved[0]["critique"]["status"], "pending")
            with self.assertRaisesRegex(RuntimeError, "has not been reviewed"):
                harness.run(saved)


class OllamaStreaming(unittest.TestCase):
    def test_remote_or_missing_models_cannot_receive_prompts(self):
        for tags in (
            {"models": [{"name": "test:latest", "remote_model": "cloud-model", "remote_host": "https://ollama.com"}]},
            {"models": []},
            {"unexpected": []},
        ):
            opener = Mock()
            opener.open.return_value = io.BytesIO(json.dumps(tags).encode())
            with self.subTest(tags=tags), \
                    patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://127.0.0.1:11434"}), \
                    patch.object(llm.urllib.request, "build_opener", return_value=opener), \
                    self.assertRaises(LLMError):
                llm._ollama("test", None, "private prompt", 0, 0, False)
            self.assertEqual(opener.open.call_count, 1)

    def test_remote_ollama_endpoint_is_rejected_before_network(self):
        for url in ("http://example.com:11434", "https://localhost:11434",
                    "http://localhost:11434/extra", "http://user@localhost:11434"):
            with self.subTest(url=url), patch.dict(os.environ, {"OLLAMA_BASE_URL": url}), \
                    patch.object(llm.urllib.request, "build_opener") as network:
                with self.assertRaisesRegex(LLMError, "local HTTP URL"):
                    llm._ollama("test", None, "private prompt", 0, 0, False)
                network.assert_not_called()

    def test_stream_combines_chunks_and_rejects_incomplete_output(self):
        for data, expected in (
            (b'{"message":{"content":"hello"},"done":false}\n'
             b'{"message":{"content":" world"},"done":true,"done_reason":"stop","eval_count":2}\n',
             "hello world"),
            (b'{"message":{"content":"unfinished"},"done":false}\n', None),
            (b'{"message":{"content":"partial"},"done":true,"done_reason":"length"}\n', None),
        ):
            tags = b'{"models":[{"name":"test:latest"}]}'
            opener = Mock()
            opener.open.side_effect = [io.BytesIO(tags), io.BytesIO(data)]
            with self.subTest(data=data), \
                    patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://127.0.0.1:11434"}), \
                    patch.object(llm.urllib.request, "build_opener", return_value=opener):
                if expected is None:
                    with self.assertRaises(LLMError):
                        llm._ollama("test", None, "prompt", 0, 0, False)
                else:
                    self.assertEqual(llm._ollama("test", None, "prompt", 0, 0, False), expected)


class MockLateFeeDraft(unittest.TestCase):
    def test_mock_cases_match_reference_and_reject_other_rules(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "rules/late_fee_calculator.md").read_text(encoding="utf-8")
        with patch.dict(os.environ, {"ADVERSARY_PROVIDER": "mock", "CRITIC_PROVIDER": "mock"}):
            item = adversary.generate({"rule_id": "late_fee_calculator", "rule_text": source})
            for other in ("A different banking rule.", source.replace("≤ 500 | 100", "≤ 500 | 200")):
                with self.subTest(other=other[:30]), self.assertRaisesRegex(LLMError, "only supports"):
                    adversary.generate({"rule_id": "other", "rule_text": other})
        expected = {0: 0, 50: 0, 100: 0, 101: 100, 250: 100, 500: 100,
                    501: 500, 1000: 500, 5000: 500, 5001: 750, 10000: 750, 10001: 1000}
        self.assertEqual({case["args"][0]: case["expected"] for case in item["tests"]}, expected)
        self.assertTrue(item["critique"]["accepted"], item["critique"])
        self.assertEqual({case["args"][0] for case in item["tests"]} & {100, 500, 5000, 10000},
                         {100, 500, 5000, 10000})


class AnswerGate(unittest.TestCase):
    def test_malformed_verifier_output_is_not_scored_as_target_success(self):
        fact = "Fee is 100"
        invalid = [
            {"facts": [{"fact": fact, "present": "false", "evidence": "no"}], "unsupported_claims": []},
            {"facts": [], "unsupported_claims": []},
            {"facts": [{"fact": fact, "present": True, "evidence": "yes"}], "unsupported_claims": "none"},
            {"facts": [{"fact": fact, "present": True, "evidence": "yes"}] * 2, "unsupported_claims": []},
        ]
        for verdict in invalid:
            with self.subTest(verdict=verdict), self.assertRaisesRegex(ValueError, "verifier"):
                verify_answer.apply_number_gate(verdict, "Fee is 100", [fact], "Fee is 100")

    def test_number_gate_overrides_a_present_mark(self):
        verdict = {"facts": [{"fact": "Fee is 100", "present": True, "evidence": "model said so"}], "unsupported_claims": []}
        gated = verify_answer.apply_number_gate(verdict, "the fee is high", ["Fee is 100"], "Fee is 100")
        self.assertFalse(gated["pass"])
        self.assertEqual(gated["number_gate"], ["Fee is 100"])

    def test_stray_answer_number_cannot_pass(self):
        verdict = {"facts": [{"fact": "Fee is 100", "present": True, "evidence": "quoted"}], "unsupported_claims": []}
        gated = verify_answer.apply_number_gate(verdict, "fee is 100 or 999", ["Fee is 100"], "Fee is 100")
        self.assertFalse(gated["pass"])
        self.assertIn("999", " ".join(gated["unsupported_claims"]))

    def test_dispute_cannot_upgrade_a_failure(self):
        primary = {"pass": False, "detail": "missing fact"}
        second = {"pass": True, "detail": "looks fine"}
        merged = verify_answer.merge_dispute(primary, second)
        self.assertFalse(merged["pass"])
        self.assertTrue(merged["disputed"])

    def test_agreement_stays_a_pass(self):
        merged = verify_answer.merge_dispute({"pass": True, "detail": "ok"}, {"pass": True, "detail": "ok"})
        self.assertTrue(merged["pass"])
        self.assertFalse(merged["disputed"])


class Report(unittest.TestCase):
    def test_inconsistency_detected(self):
        recs = [
            {"rule_id": "r", "kind": "code", "lang": "en", "verdict": {"pass": True}},
            {"rule_id": "r", "kind": "code", "lang": "kn", "verdict": {"pass": False}},
        ]
        self.assertEqual(len(report.inconsistencies(recs)), 1)

    def test_unmeasured_kannlish_is_not_reported_as_passing(self):
        recs = [{"rule_id": "r", "lang": "en", "kind": "answer", "target": "mock:mock", "verdict": {"pass": True}}]
        self.assertIn("| kannlish | - | - |", report.break_table(recs))
        self.assertIn("No differences observed among recorded results.", report.render(recs))


class DeterministicReferenceAndReviewGate(unittest.TestCase):
    def test_reference_generation_can_use_only_selected_languages(self):
        root = Path(__file__).resolve().parents[1]
        contract, source = reference.load_late_fee_reference(root=root)
        prompts = {
            "questions": {"en": "Explain the fee.", "hi": "शुल्क समझाएं।"},
            "tasks": {"en": "Write calculate_late_fee.", "hi": "calculate_late_fee लिखें।"},
        }
        with patch.object(adversary, "complete", side_effect=[json.dumps(prompts), json.dumps(prompts)]):
            item = adversary.generate(
                {"rule_id": "fee", "rule_text": source.decode("utf-8")},
                reference=contract, languages=["en", "hi"],
            )
        self.assertEqual(set(item["tasks"]), {"en", "hi"})
        self.assertEqual(item["tests"], contract["tests"])
        self.assertTrue(item["critique"]["accepted"])

    def test_reference_generation_locks_tests_and_validates_language_prompts(self):
        root = Path(__file__).resolve().parents[1]
        contract, source = reference.load_late_fee_reference(root=root)
        self.assertIsNotNone(reference.match_reference(source.decode("utf-8"), root=root))
        self.assertIsNone(reference.match_reference("Different rule", root=root))

        draft_prompts = {
            "questions": {lang: "Explain late fee for 100 and 500 (%s)" % lang for lang in LANGS},
            "tasks": {lang: "Write calculate_late_fee(outstanding_balance_at_statement_date, payment_missed) (%s)" % lang for lang in LANGS},
        }
        bad_critique = {
            "questions": dict(draft_prompts["questions"]),
            "tasks": dict(draft_prompts["tasks"], kn="Write wrong_fn(x)"),
            "notes": ["renamed function"],
        }

        def fake_complete(role, prompt, **kwargs):
            self.assertIn("If payment_missed is false, return 0.", prompt)
            if role == "adversary":
                return json.dumps(draft_prompts)
            if role == "critic":
                return json.dumps(bad_critique)
            raise AssertionError("Unexpected role: %s" % role)

        checkpoints = []
        with patch.object(adversary, "complete", side_effect=fake_complete), \
                patch.object(adversary, "role_config", return_value=("mock", "qwen3.5:9b")):
            item = adversary.generate(
                str(root / "rules/late_fee_calculator.md"),
                on_draft=checkpoints.append,
                reference=contract,
            )

        self.assertEqual(len(checkpoints), 1)
        self.assertFalse(checkpoints[0]["reviewed"])
        self.assertFalse(item["reviewed"])
        self.assertTrue(item["deterministic_reference"])
        self.assertEqual(item["function_name"], "calculate_late_fee")
        self.assertEqual(item["tests"], contract["tests"])
        self.assertFalse(item["critique"]["accepted"])
        self.assertIn("calculate_late_fee", item["critique"]["reason"])
        self.assertIn("calculate_late_fee", item["tasks"]["kn"])
        leaked = {
            "questions": dict(draft_prompts["questions"]),
            "tasks": dict(draft_prompts["tasks"], en="def calculate_late_fee(a, b): return 0"),
        }
        self.assertIn("def ", adversary.validate_language_prompts(leaked, source.decode("utf-8"), "calculate_late_fee"))
        dup = {
            "questions": dict(draft_prompts["questions"], kannlish=draft_prompts["questions"]["hinglish"]),
            "tasks": dict(draft_prompts["tasks"]),
        }
        self.assertIn("identical", adversary.validate_language_prompts(dup, source.decode("utf-8"), "calculate_late_fee"))

    def test_invalid_review_and_return_contract_fail_before_target(self):
        item = {
            "rule_id": "fee",
            "reviewed": True,
            "questions": {lang: "question" for lang in LANGS},
            "tasks": {lang: "task" for lang in LANGS},
        }
        for change in ({"reviewed": "false"}, {"reviewed": 1}, {"require_int_return": "true"}, {"require_int_return": None}):
            with self.subTest(change=change), patch.object(harness, "complete") as target:
                with self.assertRaises((ValueError, RuntimeError)):
                    harness.run([dict(item, **change)], kinds=("code",))
                target.assert_not_called()

    def test_dict_generation_is_never_auto_reviewed_and_agent_stops_for_review(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "rules/late_fee_calculator.md").read_text(encoding="utf-8")
        with patch.dict(os.environ, {"ADVERSARY_PROVIDER": "mock", "CRITIC_PROVIDER": "mock"}):
            item = adversary.generate({"rule_id": "late_fee_calculator", "rule_text": source})
        self.assertFalse(item["reviewed"])

        reviewed_item = dict(item, reviewed=True)
        failing_baseline = [{"lang": "en", "kind": "code", "verdict": {"pass": False, "detail": "fail"}}]
        with tempfile.TemporaryDirectory() as tmp:
            items_path = Path(tmp) / "items.json"
            with patch.dict(os.environ, {"ADVERSARY_PROVIDER": "mock", "CRITIC_PROVIDER": "mock"}), \
                    patch.object(agent.harness, "run", return_value=failing_baseline) as run_mock, \
                    patch.object(agent.Agent, "analyze_failures", return_value={"root_cause": "boundary", "fixable": True, "hypothesis": "h", "affected_langs": ["en"]}), \
                    patch.object(agent.Agent, "propose_adversarial_focus", return_value={"focus": "boundary 500", "rationale": "r"}):
                orch = agent.Agent(max_iterations_per_rule=2, items_path=str(items_path))
                trace = orch.run([reviewed_item])
            self.assertEqual(run_mock.call_count, 1)
            it = trace[0]["iterations"][0]
            self.assertEqual(it["status"], "pending_review")
            self.assertTrue(Path(it["draft_path"]).is_file())
            self.assertFalse(adversary.load(it["draft_path"])[0]["reviewed"])
            rendered = agent.render_agent_report(trace)
            self.assertIn("pending_review", rendered)


class AgentLoop(unittest.TestCase):
    def item(self):
        return {
            "rule_id": "fee", "rule_text": "Fee is 100.", "facts": ["Fee is 100."],
            "function_name": "fee", "tests": [{"args": [1], "expected": 100}],
            "questions": {lang: "question " + lang for lang in LANGS},
            "tasks": {lang: "task " + lang for lang in LANGS}, "reviewed": False,
        }

    def approve(self, item, languages):
        item["reviewed_languages"] = {lang: adversary.review_fingerprint(item, lang) for lang in languages}
        return item

    def test_scoped_review_is_required_and_invalidated_by_changes(self):
        item = self.approve(self.item(), ["en", "hi", "hinglish"])
        self.assertTrue(adversary.reviewed_for(item, ["en", "hi"]))
        self.assertFalse(adversary.reviewed_for(item, ["kn"]))
        with patch.object(harness, "complete") as target:
            with self.assertRaisesRegex(RuntimeError, "not been reviewed"):
                harness.run([item], langs=["kn"])
            target.assert_not_called()
        item["questions"]["en"] = "changed"
        self.assertFalse(adversary.reviewed_for(item, ["en"]))
        self.assertTrue(adversary.reviewed_for(item, ["hi"]))
        item["tests"][0]["expected"] = 200
        self.assertFalse(adversary.reviewed_for(item, ["hi"]))

    def test_cycle_pauses_resumes_and_measures_recovery_and_regression(self):
        item = self.approve(self.item(), ["en", "hi"])
        roles = {role + "_PROVIDER": "mock" for role in ("TARGET", "VERIFIER", "DISPUTE", "ADVERSARY", "CRITIC")}
        def fake_run(items, langs, prompt_addition=None, ground_answers=False):
            self.assertEqual(langs, ["en", "hi"])
            self.assertTrue(ground_answers)
            mitigated = prompt_addition is not None
            return [
                {"rule_id": "fee", "lang": "en", "kind": "answer",
                 "verdict": {"pass": mitigated, "detail": "boundary"}},
                {"rule_id": "fee", "lang": "hi", "kind": "answer",
                 "verdict": {"pass": not mitigated, "detail": "boundary"}},
            ]

        def generate(original, focus, on_draft, reference, languages):
            self.assertEqual(languages, ["en", "hi"])
            draft = self.item()
            on_draft(draft)
            return draft

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, roles), \
                patch.object(agent_loop.preflight, "review"), \
                patch.object(agent_loop.harness, "run", side_effect=fake_run) as runs, \
                patch.object(agent.Agent, "analyze_failures", return_value={"fixable": True, "hypothesis": "boundary"}), \
                patch.object(agent.Agent, "propose_adversarial_focus", return_value={"focus": "boundary"}), \
                patch.object(agent.Agent, "propose_fix", return_value={"prompt_addition": "Check the boundary."}), \
                patch.object(adversary, "generate", side_effect=generate):
            checkpoint = str(Path(tmp) / "loop.json")
            state = agent_loop.start([item], ["en", "hi"], checkpoint)
            self.assertEqual(state["status"], "pending_review")
            self.assertEqual(runs.call_count, 1)
            with self.assertRaisesRegex(ValueError, "approve"):
                agent_loop.advance(checkpoint)
            self.assertEqual(runs.call_count, 1)
            draft_path = state["draft_path"]
            with patch("sys.stdout", new_callable=io.StringIO):
                cli.main(["--items", draft_path, "review", "--approve", "--languages", "en", "hi"])
            draft = adversary.load(draft_path)[0]
            self.assertFalse(draft["reviewed"])
            self.assertFalse(adversary.reviewed_for(draft, ["kn"]))
            draft["tests"][0]["expected"] = 101
            adversary.save([draft], draft_path)
            with self.assertRaisesRegex(ValueError, "approve"):
                agent_loop.advance(checkpoint)
            draft["tests"][0]["expected"] = 100
            adversary.save([draft], draft_path)
            state = agent_loop.advance(checkpoint)
            self.assertEqual(state["status"], "completed")
            self.assertEqual(runs.call_count, 4)
            for name in ("original_comparison", "candidate_comparison"):
                self.assertEqual(state[name]["recovered"], 1)
                self.assertEqual(state[name]["regressed"], 1)
                self.assertEqual(state[name]["recovery_rate"], 1.0)
                self.assertEqual(state[name]["by_language"]["en"]["recovered"], 1)
                self.assertEqual(state[name]["by_language"]["hi"]["regressed"], 1)
            self.assertEqual(agent_loop.advance(checkpoint)["status"], "completed")
            self.assertEqual(runs.call_count, 4)
            self.assertEqual(os.stat(checkpoint).st_mode & 0o777, 0o600)

    def test_automatic_ai_review_requires_opt_in_and_continues_cycle(self):
        item = self.approve(self.item(), ["en"])
        roles = {role + "_PROVIDER": "mock" for role in ("TARGET", "VERIFIER", "DISPUTE", "ADVERSARY", "CRITIC")}
        record = {"rule_id": "fee", "lang": "en", "kind": "answer",
                  "verdict": {"pass": False, "detail": "boundary"}}
        def review(candidate, languages):
            return {lang: {"fingerprint": adversary.review_fingerprint(candidate, lang),
                           "reviewer": "copilot:test"} for lang in languages}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, roles), \
                patch.object(agent_loop.preflight, "review"), \
                patch.object(agent_loop.harness, "run", return_value=[record]), \
                patch.object(agent.Agent, "analyze_failures", return_value={"fixable": True}), \
                patch.object(agent.Agent, "propose_adversarial_focus", return_value={"focus": "boundary"}), \
                patch.object(agent.Agent, "propose_fix", return_value={"prompt_addition": "Check the rule."}), \
                patch.object(adversary, "generate", side_effect=lambda *args, **kwargs: self.item()), \
                patch.object(agent_loop.ai_review, "review", side_effect=review) as reviewer:
            path = str(Path(tmp) / "loop.json")
            with self.assertRaisesRegex(ValueError, "Copilot opt-in"):
                agent_loop.start([item], ["en"], path, auto_review=True)
            state = agent_loop.start([item], ["en"], path, allow_copilot=True, auto_review=True)
            self.assertEqual(state["status"], "completed")
            self.assertTrue(adversary.reviewed_for(state["candidate"], ["en"]))
            self.assertFalse(state["candidate"]["reviewed"])
            reviewer.assert_called_once()

    def test_configuration_and_missing_review_fail_before_calls(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent_loop.harness, "run") as run:
            path = str(Path(tmp) / "loop.json")
            with self.assertRaisesRegex(ValueError, "approve"):
                agent_loop.start([self.item()], ["en"], path)
            with self.assertRaisesRegex(ValueError, "supported languages"):
                agent_loop.start([self.item()], ["unknown"], path)
            with patch.dict(os.environ, {"TARGET_PROVIDER": "openai"}):
                with self.assertRaisesRegex(ValueError, "local Ollama"):
                    agent_loop.start([self.approve(self.item(), ["en"])], ["en"], path)
            run.assert_not_called()

    def test_sandbox_infrastructure_failure_does_not_count_as_model_failure(self):
        record = {"kind": "code", "verdict": {"pass": False, "detail": "Local Docker socket not found; code execution is disabled"}}
        with patch.object(agent_loop.harness, "run", return_value=[record]):
            with self.assertRaisesRegex(RuntimeError, "Local Docker socket"):
                agent_loop._run(self.item(), ["en"])

    def test_cycle_with_mock_models_and_real_harness(self):
        source = (Path(__file__).resolve().parents[1] / "rules/late_fee_calculator.md").read_text(encoding="utf-8")
        roles = {role + "_PROVIDER": "mock" for role in ("TARGET", "VERIFIER", "DISPUTE", "ADVERSARY", "CRITIC")}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, roles), \
                patch.object(agent_loop.preflight, "review"):
            item = adversary.generate({"rule_id": "late_fee_calculator", "rule_text": source})
            self.approve(item, ["en", "hi", "hinglish"])
            path = str(Path(tmp) / "loop.json")
            state = agent_loop.start([item], ["en", "hi", "hinglish"], path)
            candidate = adversary.load(state["draft_path"])[0]
            self.approve(candidate, ["en", "hi", "hinglish"])
            adversary.save([candidate], state["draft_path"])
            state = agent_loop.advance(path)
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["original_comparison"]["cases"], 6)
            self.assertEqual(state["candidate_comparison"]["cases"], 6)
            self.assertTrue(all("Check the boundary." in record["system"] for record in state["baseline_mitigated"]))
            self.assertTrue(all("Check the boundary." not in record["system"] for record in state["baseline"]))


if __name__ == "__main__":
    unittest.main()
