import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight import daily_easy, llm


class DailyEasyTests(unittest.TestCase):
    def test_local_roles_and_incomplete_verdicts(self):
        source = (Path(daily_easy.__file__).resolve().parent.parent / "rules" / "presets" / "easy_fee.md").read_text()

        def load_items(path):
            return [{
                "rule_text": source, "ai_reviewed_languages": {
                    language: {"reviewer": "local"} for language, _ in daily_easy.CASES
                },
            }]

        def run(items, langs, **kwargs):
            self.assertEqual(os.environ["TARGET_PROVIDER"], "ollama")
            self.assertEqual(os.environ["VERIFIER_PROVIDER"], "ollama")
            self.assertEqual(os.environ["VERIFIER_MODEL"], "qwen3.5:9b")
            self.assertEqual(os.environ["DISPUTE_PROVIDER"], "off")
            self.assertEqual(os.environ["CLIOSIGHT_AUTO_REPORT"], "0")
            common = {"case_fingerprint": "case", "run_id": "run",
                      "completed_at": "today", "latency_ms": 1}
            return [
                dict(common, kind="answer", verdict={"pass": True}),
                dict(common, kind="code", verdict={
                    "pass": False, "detail": "Docker CLI not found; code execution is disabled",
                }),
            ]

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ), \
                patch.object(Path, "is_file", return_value=True), \
                patch.dict(llm.PROVIDERS), patch.object(daily_easy.sdk, "load_items", side_effect=load_items), \
                patch.object(daily_easy.sdk, "run", side_effect=run), \
                patch.object(daily_easy.adversary, "reviewed_for", return_value=True):
            rows = daily_easy.run("phi4:latest", directory)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["passed"], True)
        self.assertEqual(rows[1]["status"], "incomplete")
        self.assertIsNone(rows[1]["passed"])
        self.assertIn("Docker CLI not found", rows[1]["error"])

    def test_missing_review_stops_before_model_calls(self):
        source = (Path(daily_easy.__file__).resolve().parent.parent / "rules" / "presets" / "easy_fee.md").read_text()
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(daily_easy.sdk, "load_items", return_value=[{"rule_text": source}]), \
                patch.object(daily_easy.adversary, "reviewed_for", return_value=False), \
                patch.object(daily_easy.sdk, "run") as run:
            with self.assertRaisesRegex(ValueError, "not reviewed"):
                daily_easy.run("qwen3:8b", directory)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
