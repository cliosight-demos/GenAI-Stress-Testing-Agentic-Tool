import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from automation_worker import GENAI_DIR, Worker


class ModelDiscoveryWorkerTests(unittest.TestCase):
    def test_retirement_check_runs_in_genai_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Worker(":memory:", Path(directory) / "automation", "http://localhost")
            with patch.dict("os.environ", {"CLIOSIGHT_GENAI_PYTHON": "/example/python"}), \
                    patch("automation_worker.subprocess.run") as run:
                worker._run_retirement_check()
            self.assertEqual(run.call_args.args[0], [
                "/example/python", "-m", "cliosight.retirement_watch", "--state",
                str(Path(directory) / "model-retirements.json"),
            ])
            self.assertEqual(run.call_args.kwargs["cwd"], GENAI_DIR)

    def test_retirement_worker_starts_at_most_once_per_poll_interval(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Worker(":memory:", Path(directory) / "automation", "http://localhost")
            with patch("automation_worker.time.monotonic", side_effect=[1000, 1001]), \
                    patch("automation_worker.threading.Thread") as thread:
                thread.return_value.is_alive.return_value = False
                worker.start_retirement_check()
                worker.start_retirement_check()
        thread.assert_called_once()

    def test_discovery_runs_in_genai_environment_without_a_model_call(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Worker(":memory:", Path(directory) / "automation", "http://localhost")
            with patch.dict("os.environ", {"CLIOSIGHT_GENAI_PYTHON": "/example/python"}), \
                    patch("automation_worker.subprocess.run") as run:
                worker._run_model_discovery()
            self.assertEqual(run.call_args.args[0], [
                "/example/python", "-m", "cliosight.model_discovery", "--state",
                str(Path(directory) / "model-discovery.json"),
            ])
            self.assertEqual(run.call_args.kwargs["cwd"], GENAI_DIR)
            self.assertEqual(run.call_args.kwargs["timeout"], 90)

    def test_worker_starts_at_most_one_background_check_per_interval(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Worker(":memory:", Path(directory) / "automation", "http://localhost")
            with patch("automation_worker.time.monotonic", side_effect=[1000, 1001]), \
                    patch("automation_worker.threading.Thread") as thread:
                thread.return_value.is_alive.return_value = False
                worker.start_model_discovery()
                worker.start_model_discovery()
        thread.assert_called_once()
        thread.return_value.start.assert_called_once()

    def test_recent_snapshot_does_not_spawn_a_check(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Worker(":memory:", Path(directory) / "automation", "http://localhost")
            Path(directory, "model-discovery.json").write_text(json.dumps({
                "last_attempt": datetime.now(timezone.utc).isoformat(),
                "status": "ok",
            }), encoding="utf-8")
            with patch("automation_worker.threading.Thread") as thread:
                worker.start_model_discovery()
            thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()
