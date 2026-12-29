import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from http.cookiejar import CookieJar
from pathlib import Path
import types
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

from cliosight_app.notebooks import notebook_storage


ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS = (
    "genai_run_analysis.ipynb",
    "genai_client_workflow.ipynb",
    "genai_automation_explorer.ipynb",
    "genai_sdk_bridge.ipynb",
    "genai_scoreboard.ipynb",
)


def execute_notebook(name, replacements=None):
    cleaned = notebook_storage.clean_notebook((ROOT / "notebooks" / name).read_bytes())
    verification = notebook_storage.verify_python_code(cleaned)
    if not verification["valid"]:
        raise AssertionError(verification)
    namespace = {}
    with contextlib.redirect_stdout(io.StringIO()):
        for cell in json.loads(cleaned)["cells"]:
            if cell["cell_type"] == "code":
                source = cell["source"]
                for old, new in (replacements or {}).items():
                    source = source.replace(old, new)
                exec(compile(source, name, "exec"), namespace)
    return namespace


class GenaiNotebookTests(unittest.TestCase):
    def setUp(self):
        self.sdk_path = patch.object(
            sys, "path", [str(ROOT / "integrations/genai-stress-testing"), *sys.path]
        )
        self.sdk_path.start()
        self.addCleanup(self.sdk_path.stop)

    def test_synthetic_defaults_run_without_account_access(self):
        for name in NOTEBOOKS:
            with self.subTest(name=name):
                result = execute_notebook(name)
                if name == "genai_run_analysis.ipynb":
                    self.assertEqual(result["run_summary"]["tests"].tolist(), [2, 2])
                    self.assertEqual(result["run_summary"]["passed"].tolist(), [1, 2])
                    self.assertEqual(result["nearest_rank_p95"](pd.Series(range(1, 21))), 19)
                if name == "genai_scoreboard.ipynb":
                    overall = result["scoreboard"].iloc[0]
                    self.assertEqual((overall["passed"], overall["completed"], overall["score_percent"]),
                                     (12, 16, 75))

    def test_notebook_finds_project_from_notebooks_directory(self):
        path = ROOT / "notebooks" / "genai_automation_explorer.ipynb"
        notebook = json.loads(path.read_text())
        cell = next(cell for cell in notebook["cells"] if cell["cell_type"] == "code")
        result = subprocess.run(
            [sys.executable, "-c", "".join(cell["source"])],
            cwd=path.parent, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Public client methods:", result.stdout)

    def test_scoreboard_notebook_persists_through_real_cliosight_client(self):
        from app import app, init_db
        from automation_worker import AccountClient
        from cliosight import harness, web

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            app.config, TESTING=True, DATABASE=str(Path(directory) / "app.sqlite3")
        ):
            preview = execute_notebook("genai_scoreboard.ipynb")
            server_app = web.App()
            server_app.history = str(Path(directory) / "history")
            for run in preview["runs"]:
                harness.archive_run(run, server_app.history)
            original_app = web.APP
            web.APP = server_app
            self.addCleanup(setattr, web, "APP", original_app)
            server = web.serve("127.0.0.1", 0, block=False, load_config=False)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            init_db()
            http = app.test_client()
            for path in ("/register", "/login"):
                token = http.get("/api/session").get_json()["csrf_token"]
                http.post(path, data={"username": "notebook", "password": "test-notebook-password",
                                      "csrf_token": token})
            with http.session_transaction() as state:
                owner_id = state["user_id"]
            client = AccountClient(app, owner_id, "notebook", "http://localhost", 0)
            client.session = types.SimpleNamespace(cookies=CookieJar())
            with patch("cliosight_client.CliosightClient", return_value=client), \
                    patch.object(web, "authorize", return_value=200), \
                    patch.object(client, "login"), \
                    patch("builtins.input", return_value="notebook"), \
                    patch("getpass.getpass", return_value="test-notebook-password"):
                result = execute_notebook("genai_scoreboard.ipynb", {
                    "PUBLISH_REPORT = False": "PUBLISH_REPORT = True",
                    "USE_SAVED_RUNS = False": "USE_SAVED_RUNS = True",
                    "SELECTED_RUN_IDS = []": "SELECTED_RUN_IDS = " + repr(
                        [run[0]["run_id"] for run in preview["runs"]]
                    ),
                    "GENAI_URL = 'http://127.0.0.1:8765'": (
                        f"GENAI_URL = 'http://127.0.0.1:{server.server_address[1]}'"
                    ),
                })
            self.assertEqual(len(client.reports()), 1)
            self.assertEqual(float(result["saved_overall"]["completed"]), 16)
            self.assertEqual(float(result["saved_overall"]["score_percent"]), 75)
            self.assertEqual(result["saved_overall"]["coverage"], "unknown")

    def test_both_sdk_docs_and_notebook_are_served(self):
        from app import app

        client = app.test_client()
        page = client.get("/python-sdk")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"GenAIStressClient", page.data)
        self.assertIn(b"CliosightClient", page.data)
        self.assertIn(b'href="/#notebooks"', page.data)
        for notebook in ("cliosight_methods_demo.ipynb", "automation_demo.ipynb",
                         "finance_collections_demo.ipynb"):
            self.assertIn(notebook.encode(), page.data)
        download = client.get("/python-sdk/scoreboard.ipynb")
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["Content-Disposition"])
        self.assertEqual(json.loads(download.data)["nbformat"], 4)
        download.close()

    def test_project_overview_is_served_with_requested_sections(self):
        from app import app

        page = app.test_client().get("/project-overview")
        self.assertEqual(page.status_code, 200)
        for heading in (
            "Solution overview and key features",
            "Technology stack and system architecture",
            "GenAI models and components used",
            "Data sources and processing approach",
            "Security, privacy, and responsible AI considerations",
            "Scalability and potential real-world application",
        ):
            self.assertIn(heading.encode(), page.data)
        self.assertIn(b"smaller implementation", page.data)
        self.assertIn(b'href="http://127.0.0.1:8765/python-sdk"', page.data)

    def test_account_read_and_synthetic_write_paths_with_mocked_client(self):
        client = MagicMock()
        client.session_info.return_value = {"username": "synthetic"}
        client.create_dataset.side_effect = [1, 2]
        client.read_dataset.return_value = pd.DataFrame({"value": [1]})
        client.prepare_dataset.return_value = {"id": 3}
        client.create_report.return_value = {"id": 4}
        client.read_report.return_value = pd.DataFrame({"value": [1]})
        client.train_classifier.return_value = {"id": 5}
        client.evaluate_model.return_value = {"id": 6}
        client.predict.return_value = {"id": 7}
        client.train_regressor.return_value = {"id": 9}
        client.cluster.return_value = {"id": 10}
        client.wait_for_ml_job.side_effect = [
            {"result": {"model_id": 8}}, {"result": {"accuracy": 1.0}},
            {"result": {"predictions": ["yes"]}},
            {"result": {"model_id": 11}}, {"result": {"labels": [0, 1]}},
        ]
        module = types.ModuleType("cliosight_client")
        module.CliosightClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"cliosight_client": module}), \
                patch("builtins.input", return_value="synthetic"), \
                patch("getpass.getpass", return_value="synthetic"):
            execute_notebook("genai_client_workflow.ipynb", {
                "CONNECT = False": "CONNECT = True",
                "CREATE_DEMO_DATA = False": "CREATE_DEMO_DATA = True",
                "RUN_TABULAR_ML = False": "RUN_TABULAR_ML = True",
            })
        self.assertEqual(client.create_dataset.call_count, 2)
        client.evaluate_model.assert_called_once_with(8, 2, "passed")
        client.predict.assert_called_once_with(8, 2)
        client.cluster.assert_called_once_with(2, ["language", "case_index"], 2)

    def test_sdk_workflow_is_opt_in_and_runs_both_cases_without_double_reporting(self):
        sdk = types.ModuleType("cliosight.sdk")
        sdk.load_items = MagicMock(return_value=["reviewed"])
        sdk.load_run = MagicMock()
        sdk.run = MagicMock(side_effect=[["baseline"], ["candidate"]])
        sdk.save_run = MagicMock()
        sdk.compare_runs = MagicMock(return_value={
            "verification_unknown": False, "target_options_unknown": False,
            "summary": {}, "by_language": {}, "cases": [],
        })
        package = types.ModuleType("cliosight")
        package.sdk = sdk
        with patch.dict("sys.modules", {"cliosight": package, "cliosight.sdk": sdk}), \
                patch.dict(os.environ, {"CLIOSIGHT_AUTO_REPORT": "1"}), \
                patch("builtins.display", create=True):
            execute_notebook("genai_run_analysis.ipynb", {"RUN_REVIEWED = False": "RUN_REVIEWED = True"})
            self.assertEqual(os.environ["CLIOSIGHT_AUTO_REPORT"], "1")
        self.assertEqual(sdk.run.call_count, 2)
        self.assertEqual(sdk.save_run.call_count, 2)
        sdk.compare_runs.assert_called_once_with(["baseline"], ["candidate"])

    def test_account_comparison_reads_without_running_or_resubmitting(self):
        client = MagicMock()
        client.session_info.return_value = {"username": "synthetic"}
        client.read_dataset.return_value = pd.DataFrame([
            {"report_run_id": name, "row_type": "test", "model": "mock:target",
             "language": "en", "kind": "answer", "passed": "true", "latency_ms": "1",
             "case_fingerprint": "case", "record_json": json.dumps({"run_id": name})}
            for name in ("before", "after")
        ])
        client_module = types.ModuleType("cliosight_client")
        client_module.CliosightClient = MagicMock(return_value=client)
        sdk = types.ModuleType("cliosight.sdk")
        sdk.compare_runs = MagicMock(return_value={
            "verification_unknown": True, "target_options_unknown": True,
            "summary": {}, "by_language": {}, "cases": [],
        })
        sdk.run = MagicMock()
        package = types.ModuleType("cliosight")
        package.sdk = sdk
        with patch.dict("sys.modules", {
            "cliosight_client": client_module, "cliosight": package, "cliosight.sdk": sdk,
        }), patch("builtins.input", return_value="synthetic"), \
                patch("getpass.getpass", return_value="synthetic"), \
                patch("builtins.display", create=True):
            execute_notebook("genai_run_analysis.ipynb", {
                "CONNECT = False": "CONNECT = True",
                "DATASET_ID = None": "DATASET_ID = 1",
                "COMPARE_ACCOUNT_RUNS = False": "COMPARE_ACCOUNT_RUNS = True",
                "BASELINE_RUN_ID = None": "BASELINE_RUN_ID = 'before'",
                "CANDIDATE_RUN_ID = None": "CANDIDATE_RUN_ID = 'after'",
            })
        sdk.compare_runs.assert_called_once_with([{"run_id": "before"}], [{"run_id": "after"}])
        sdk.run.assert_not_called()
        client.create_dataset.assert_not_called()

    def test_candidate_resume_loads_baseline_instead_of_rerunning_it(self):
        sdk = types.ModuleType("cliosight.sdk")
        sdk.load_items = MagicMock(return_value=["reviewed"])
        sdk.load_run = MagicMock(return_value=["baseline"])
        sdk.run = MagicMock(return_value=["candidate"])
        sdk.save_run = MagicMock()
        sdk.compare_runs = MagicMock(return_value={
            "verification_unknown": False, "target_options_unknown": False,
            "summary": {}, "by_language": {}, "cases": [],
        })
        package = types.ModuleType("cliosight")
        package.sdk = sdk
        with patch.dict("sys.modules", {"cliosight": package, "cliosight.sdk": sdk}), \
                patch("builtins.display", create=True):
            execute_notebook("genai_run_analysis.ipynb", {
                "RUN_REVIEWED = False": "RUN_REVIEWED = True",
                "RUN_OUTPUT = None": "RUN_OUTPUT = 'existing-run'",
                "RESUME_STAGE = None": "RESUME_STAGE = 'candidate'",
            })
        sdk.load_run.assert_called_once()
        sdk.run.assert_called_once()
        self.assertTrue(sdk.run.call_args.kwargs["resume"])
        sdk.save_run.assert_called_once()
        sdk.compare_runs.assert_called_once_with(["baseline"], ["candidate"])

    def test_sdk_bridge_runs_reports_and_reads_the_same_records(self):
        baseline = [{"run_id": "before", "rule_id": "fee", "lang": "en", "kind": "answer"}]
        candidate = [{"run_id": "after", "rule_id": "fee", "lang": "en", "kind": "answer"}]
        sdk = types.ModuleType("cliosight.sdk")
        sdk.load_items = MagicMock(return_value=["reviewed"])
        sdk.load_run = MagicMock()
        responses = iter([baseline, candidate])
        def run_with_reporting(*args, **kwargs):
            self.assertEqual(os.environ["CLIOSIGHT_AUTO_REPORT"], "1")
            return next(responses)
        sdk.run = MagicMock(side_effect=run_with_reporting)
        sdk.save_run = MagicMock()
        sdk.compare_runs = MagicMock(return_value={
            "verification_unknown": False, "target_options_unknown": False,
            "summary": {"responses": 1}, "by_language": {},
        })
        package = types.ModuleType("cliosight")
        package.sdk = sdk
        client = MagicMock()
        client.read_dataset.side_effect = [
            pd.DataFrame([{"row_type": "test", "report_run_id": record[0]["run_id"],
                           "row_count": "1", "row_index": "0", "record_json": json.dumps(record[0])}])
            for record in (baseline, candidate)
        ]
        client_module = types.ModuleType("cliosight_client")
        client_module.CliosightClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {
            "cliosight": package, "cliosight.sdk": sdk, "cliosight_client": client_module,
        }), patch.dict(os.environ, {"CLIOSIGHT_AUTO_REPORT": "0"}), \
                patch("builtins.input", return_value="synthetic"), \
                patch("getpass.getpass", return_value="synthetic"):
            result = execute_notebook("genai_sdk_bridge.ipynb", {
                "RUN_ONLINE = False": "RUN_ONLINE = True",
                "SEND_REPORTS = False": "SEND_REPORTS = True",
                "READ_CLIOSIGHT = False": "READ_CLIOSIGHT = True",
                "BASELINE_DATASET_ID = None": "BASELINE_DATASET_ID = 1",
                "CANDIDATE_DATASET_ID = None": "CANDIDATE_DATASET_ID = 2",
            })
            self.assertEqual(os.environ["CLIOSIGHT_AUTO_REPORT"], "0")
        self.assertEqual(sdk.run.call_count, 2)
        self.assertEqual(sdk.save_run.call_count, 2)
        self.assertEqual(sdk.compare_runs.call_count, 2)
        sdk.compare_runs.assert_called_with(baseline, candidate)
        self.assertEqual(client.read_dataset.call_count, 2)
        self.assertEqual(result["result"]["summary"]["responses"], 1)

    def test_sdk_bridge_rejects_incomplete_saved_run(self):
        client = MagicMock()
        client.read_dataset.return_value = pd.DataFrame([{
            "row_type": "test", "report_run_id": "before", "row_count": "2",
            "row_index": "0", "record_json": "{}",
        }])
        client_module = types.ModuleType("cliosight_client")
        client_module.CliosightClient = MagicMock(return_value=client)
        sdk = types.ModuleType("cliosight.sdk")
        sdk.compare_runs = MagicMock()
        package = types.ModuleType("cliosight")
        package.sdk = sdk
        with patch.dict("sys.modules", {
            "cliosight": package, "cliosight.sdk": sdk, "cliosight_client": client_module,
        }), patch("builtins.input", return_value="synthetic"), \
                patch("getpass.getpass", return_value="synthetic"), \
                self.assertRaisesRegex(ValueError, "incomplete"):
            execute_notebook("genai_sdk_bridge.ipynb", {
                "READ_CLIOSIGHT = False": "READ_CLIOSIGHT = True",
                "BASELINE_DATASET_ID = None": "BASELINE_DATASET_ID = 1",
                "CANDIDATE_DATASET_ID = None": "CANDIDATE_DATASET_ID = 1",
                "BASELINE_RUN_ID = None": "BASELINE_RUN_ID = 'before'",
                "CANDIDATE_RUN_ID = None": "CANDIDATE_RUN_ID = 'after'",
            })
        sdk.compare_runs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
