import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight import adversary, agent, agent_loop, ai_review, cli


def item():
    return {
        "rule_id": "fee", "rule_text": "Fee is 100.", "facts": ["Fee is 100."],
        "function_name": "fee", "tests": [{"args": [1], "expected": 100}],
        "questions": {"en": "What is the fee?", "hi": "शुल्क क्या है?"},
        "tasks": {"en": "Write fee(x).", "hi": "fee(x) लिखें।"}, "reviewed": False,
    }


class AiReviewTests(unittest.TestCase):
    def test_agent_focus_receives_the_complete_rule(self):
        data = item()
        data["rule_text"] = "Intro. " + "x" * 250 + " Boundary is 100."
        with patch.object(agent, "complete", return_value='{"focus":"boundary 100"}') as complete:
            agent.Agent().propose_adversarial_focus(data, [], 0)
        self.assertIn(data["rule_text"], complete.call_args.args[1])

    def test_scoped_approval_and_invalidation(self):
        data = item()
        with patch.dict(ai_review.llm.PROVIDERS, {"copilot": lambda *args: '{"approved":true,"issues":[]}'}):
            data["ai_reviewed_languages"] = ai_review.review(data, ["en", "hi"])
        self.assertFalse(data["reviewed"])
        self.assertEqual(data["ai_reviewed_languages"]["en"]["reviewer"], "copilot:claude-opus-5.5")
        self.assertTrue(adversary.reviewed_for(data, ["en", "hi"]))
        data["questions"]["en"] = "Changed"
        self.assertFalse(adversary.reviewed_for(data, ["en"]))
        self.assertTrue(adversary.reviewed_for(data, ["hi"]))
        data["tests"][0]["expected"] = 101
        self.assertFalse(adversary.reviewed_for(data, ["hi"]))

    def test_rejected_or_malformed_reviews_never_approve(self):
        for result in ('not json', '{"approved":true,"issues":["wrong"]}',
                       '{"approved":false,"issues":[]}', '{"approved":false,"issues":["wrong"]}'):
            with self.subTest(result=result), patch.dict(
                ai_review.llm.PROVIDERS, {"copilot": lambda *args: result}
            ), self.assertRaises(ValueError):
                ai_review.review(item(), ["en"])

    def test_explicit_local_review_uses_only_ollama_and_records_model(self):
        local = unittest.mock.Mock(return_value='{"approved":true,"issues":[]}')
        copilot = unittest.mock.Mock()
        with patch.dict(ai_review.llm.PROVIDERS, {"ollama": local, "copilot": copilot}):
            approval = ai_review.review(item(), ["en"], local_model="qwen3.5:9b")
        self.assertEqual(approval["en"]["reviewer"], "ollama:qwen3.5:9b")
        self.assertEqual(local.call_args.args[0], "qwen3.5:9b")
        copilot.assert_not_called()

    def test_missing_prompt_and_changed_reference_rejected_before_cloud_call(self):
        data = item()
        data["deterministic_reference"] = True
        with patch.dict(ai_review.llm.PROVIDERS, {"copilot": unittest.mock.Mock()}) as providers:
            with self.assertRaisesRegex(ValueError, "unchanged deterministic"):
                ai_review.review(data, ["en"])
            with self.assertRaisesRegex(ValueError, "requires questions"):
                ai_review.review(data, ["kn"])
            providers["copilot"].assert_not_called()

    def test_cli_batch_does_not_save_partial_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "items.json")
            original = [item(), item()]
            adversary.save(original, path)
            results = ['{"approved":true,"issues":[]}', '{"approved":false,"issues":["wrong"]}']
            with patch.dict(ai_review.llm.PROVIDERS, {"copilot": lambda *args: results.pop(0)}):
                with self.assertRaises(SystemExit):
                    cli.main(["--items", path, "review", "--ai", "--languages", "en"])
            self.assertEqual(adversary.load(path), original)

    def test_loop_copilot_opt_in_persisted_and_required_on_resume(self):
        data = item()
        data["reviewed_languages"] = {"en": adversary.review_fingerprint(data, "en")}
        roles = {role + "_PROVIDER": "mock" for role in ("TARGET", "VERIFIER", "DISPUTE", "ADVERSARY", "CRITIC")}
        roles["ADVERSARY_PROVIDER"] = "copilot"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, roles), \
                patch.object(agent_loop.preflight, "review"), \
                patch.object(agent_loop.harness, "run", return_value=[
                    {"rule_id": "fee", "lang": "en", "kind": "answer", "verdict": {"pass": True}}
                ]):
            path = str(Path(tmp) / "loop.json")
            with self.assertRaisesRegex(ValueError, "explicitly allowed"):
                agent_loop.start([data], ["en"], path)
            state = agent_loop.start([data], ["en"], path, allow_copilot=True)
            self.assertTrue(state["allow_copilot"])
            with self.assertRaisesRegex(ValueError, "opt-in"):
                agent_loop.advance(path)
            self.assertEqual(agent_loop.advance(path, allow_copilot=True)["status"], "already_passing")
            self.assertTrue(json.loads(Path(path).read_text())["allow_copilot"])

    def test_loop_resumes_with_ai_reviewed_candidate(self):
        data = item()
        with patch.dict(ai_review.llm.PROVIDERS, {"copilot": lambda *args: '{"approved":true,"issues":[]}'}):
            data["ai_reviewed_languages"] = ai_review.review(data, ["en"])
        roles = {role + "_PROVIDER": "mock" for role in ("TARGET", "VERIFIER", "DISPUTE", "ADVERSARY", "CRITIC")}
        record = {"rule_id": "fee", "lang": "en", "kind": "answer", "verdict": {"pass": True}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, roles):
            path, draft = str(Path(tmp) / "loop.json"), str(Path(tmp) / "draft.json")
            adversary.save([data], draft)
            agent_loop._write(path, {
                "version": 1, "status": "pending_review", "languages": ["en"],
                "roles": agent_loop._configuration(), "item": data, "draft_path": draft,
                "baseline": [record], "analysis": {"fixable": True},
            })
            with patch.object(agent_loop, "_run", return_value=[record]), \
                    patch.object(agent_loop.agent.Agent, "propose_fix", return_value={"prompt_addition": "Check the rule."}):
                result = agent_loop.advance(path)
            self.assertEqual(result["status"], "completed")
            self.assertFalse(result["candidate"]["reviewed"])
            self.assertEqual(result["candidate"]["ai_reviewed_languages"]["en"]["reviewer"], "copilot:claude-opus-5.5")


if __name__ == "__main__":
    unittest.main()
