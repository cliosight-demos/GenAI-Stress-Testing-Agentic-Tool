import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight import adversary, harness, metrics, reporting


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.item = {
            "reviewed": True, "rule_id": "fee", "rule_text": "The answer is 1.",
            "facts": ["The answer is 1."], "questions": {"en": "English?", "hi": "Hindi?"},
            "tasks": {}, "tests": [], "function_name": "f",
        }

    def test_interrupted_run_resumes_without_repeating_completed_response(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoint.json"
            with patch.object(harness, "role_config", return_value=("mock", "model")), \
                    patch.object(harness.verify_answer, "verify", return_value={"pass": True}), \
                    patch.object(harness, "complete", side_effect=["1", RuntimeError("interrupted")]):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    harness.run([self.item], kinds=("answer",), langs=("en", "hi"), checkpoint_path=path)
            checkpoint = json.loads(path.read_text())
            self.assertEqual(len(checkpoint["records"]), 1)
            self.assertEqual(checkpoint["status"], "in_progress")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(Path(str(path) + ".lock").exists())
            with patch.object(harness, "role_config", return_value=("mock", "model")), \
                    patch.object(harness.verify_answer, "verify", return_value={"pass": True}), \
                    patch.object(harness, "complete", return_value="1") as complete:
                results = harness.run([self.item], kinds=("answer",), langs=("en", "hi"),
                                      checkpoint_path=path, resume=True)
            complete.assert_called_once()
            self.assertEqual([record["lang"] for record in results], ["en", "hi"])
            self.assertTrue(all(record["run_id"] == checkpoint["run_id"] for record in results))
            self.assertEqual(json.loads(path.read_text())["status"], "completed")

    def test_resume_rejects_changed_settings_and_tampered_records(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoint.json"
            with patch.object(harness, "role_config", return_value=("mock", "model")), \
                    patch.object(harness.verify_answer, "verify", return_value={"pass": True}), \
                    patch.object(harness, "complete", side_effect=["1", RuntimeError("interrupted")]):
                with self.assertRaises(RuntimeError):
                    harness.run([self.item], kinds=("answer",), langs=("en", "hi"), checkpoint_path=path)
            with patch.object(harness, "role_config", return_value=("mock", "model")):
                with self.assertRaisesRegex(ValueError, "configuration"):
                    harness.run([self.item], kinds=("answer",), langs=("en", "hi"),
                                checkpoint_path=path, resume=True, temperature=0.5)
                with patch.object(harness, "_implementation_fingerprint", return_value="changed"):
                    with self.assertRaisesRegex(ValueError, "configuration"):
                        harness.run([self.item], kinds=("answer",), langs=("en", "hi"),
                                    checkpoint_path=path, resume=True)
                state = json.loads(path.read_text())
                state["records"][0]["case_spec"]["rule"] = "Changed"
                path.write_text(json.dumps(state))
                with self.assertRaisesRegex(ValueError, "run plan"):
                    harness.run([self.item], kinds=("answer",), langs=("en", "hi"),
                                checkpoint_path=path, resume=True)
                self.assertFalse(Path(str(path) + ".lock").exists())

    def test_resume_rejects_changed_per_language_review_policy(self):
        data = dict(self.item, tasks={"en": "Write code."}, reviewed=False)
        fingerprint = adversary.review_fingerprint(data, "en")
        data["reviewed_languages"] = {"en": fingerprint}
        data["ai_reviewed_languages"] = {"en": {"fingerprint": fingerprint, "reviewer": "mock:reviewer"}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoint.json"
            with patch.object(harness, "role_config", return_value=("mock", "model")), \
                    patch.object(harness, "complete", side_effect=RuntimeError("interrupted")):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    harness.run([data], kinds=("answer",), langs=["en"], checkpoint_path=path,
                                review_policies={"en": "human"})
                with self.assertRaisesRegex(ValueError, "configuration"):
                    harness.run([data], kinds=("answer",), langs=["en"], checkpoint_path=path,
                                resume=True, review_policies={"en": "ai"})

    def test_existing_checkpoint_and_concurrent_lock_fail_explicitly(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(harness, "role_config", return_value=("mock", "model")):
            path = Path(directory) / "checkpoint.json"
            path.write_text("untouched")
            with self.assertRaises(FileExistsError):
                harness.run([self.item], kinds=("answer",), langs=("en",), checkpoint_path=path)
            self.assertEqual(path.read_text(), "untouched")
            lock = Path(str(path) + ".lock")
            lock.write_text("busy")
            with self.assertRaises(FileExistsError):
                harness.run([self.item], kinds=("answer",), langs=("en",), checkpoint_path=path, resume=True)
            self.assertTrue(lock.exists())

    def test_reporting_failure_resumes_without_repeating_the_target(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoint.json"
            archive_dir = str(Path(directory) / "history")
            real_archive = harness.archive_run

            def archive(records, ignored_directory, allow_existing=False):
                return real_archive(records, archive_dir, allow_existing=allow_existing)

            with patch.dict(os.environ, {"CLIOSIGHT_AUTO_REPORT": "1"}), \
                    patch.object(harness, "role_config", return_value=("mock", "model")), \
                    patch.object(harness.verify_answer, "verify", return_value={"pass": True}), \
                    patch.object(harness, "complete", return_value="1") as complete, \
                    patch.object(harness, "archive_run", side_effect=archive), \
                    patch.object(metrics, "build_run_document", return_value={}), \
                    patch.object(reporting, "send_from_environment", side_effect=[
                        ValueError("receiver unavailable"),
                        {"task": {"id": "test", "status": {"state": "TASK_STATE_COMPLETED"}}},
                    ]):
                with self.assertRaisesRegex(RuntimeError, "reporting failed"):
                    harness.run([self.item], kinds=("answer",), langs=("en",), checkpoint_path=path)
                results = harness.run([self.item], kinds=("answer",), langs=("en",),
                                      checkpoint_path=path, resume=True)
            complete.assert_called_once()
            self.assertEqual(len(results), 1)
            self.assertEqual(json.loads(path.read_text())["status"], "completed")


if __name__ == "__main__":
    unittest.main()
