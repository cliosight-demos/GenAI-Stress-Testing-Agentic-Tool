import copy
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if any(importlib.util.find_spec(module) is None for module in ("jsonschema", "sklearn", "joblib")):
    raise unittest.SkipTest("Install requirements-automation.txt to run automation tests.")

import pandas as pd

from automation import ROOT, WorkflowRunner, validate_definition
from automation_jobs import ArtifactStore
from finance_collections_demo import create_demo_datasets, run_demo
from finance_demo_data import generate_finance_data


class FakeCliosight:
    base_url = "http://127.0.0.1:5000"

    def __init__(self):
        self.data = {}
        self.names = {}
        self.next_id = 1
        self.writes = []
        self.reports_created = []

    def session_info(self):
        return {"username": "finance_fixture", "csrf_token": "fixture"}

    def create_dataset(self, name, frame):
        dataset_id = self.next_id
        self.next_id += 1
        self.data[dataset_id] = frame.copy()
        self.names[dataset_id] = name
        return dataset_id

    def read_dataset(self, dataset_id):
        return self.data[int(dataset_id)].copy()

    def write_dataset(self, dataset_id, frame, mode="replace"):
        dataset_id = int(dataset_id)
        if list(self.data[dataset_id].columns) != list(frame.columns):
            raise ValueError("Dataset columns do not match.")
        self.data[dataset_id] = frame.copy()
        self.writes.append((dataset_id, frame.copy()))
        return {"id": dataset_id, "mode": mode}

    def create_report(self, name, frame):
        report_id = len(self.reports_created) + 1
        result = {"id": report_id, "dataset_id": report_id,
                  "url": f"{self.base_url}/reports/{report_id}"}
        self.reports_created.append((name, frame.copy(), result))
        return result


class FinanceWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.directory.name) / "runs"
        self.client = FakeCliosight()
        self.as_of_date = "2026-12-13"
        self.dataset_ids = create_demo_datasets(
            self.client, self.as_of_date, "Finance test",
        )
        self.workflow = json.loads(
            (ROOT / "examples" / "finance_collections_workflow.json").read_text(),
        )
        self.inputs = {**self.dataset_ids, "as_of_date": self.as_of_date}

    def tearDown(self):
        self.directory.cleanup()

    def run_with_mock_ai(self, key="finance-test"):
        def summarize(frame, parameters):
            self.assertEqual(len(frame.columns), 6)
            self.assertEqual(set(parameters["numeric_columns"]),
                             {"invoice_count", "open_balance",
                              "expected_cash_by_due_date", "average_late_payment_probability"})
            return (pd.DataFrame([{
                "summary": "Fixture-only aggregate summary.", "model": "fixture",
                "model_digest": "test", "input_rows": len(frame),
                "statistics_json": "{}", "review_required": True,
            }]), {"rows": len(frame)}, {"name": "fixture"})

        with patch("automation_jobs.local_summary", side_effect=summarize):
            return run_demo(self.client, self.dataset_ids, self.as_of_date,
                            key, self.state_dir)

    def test_finance_workflow_cleans_trains_scores_and_updates_two_datasets_in_stages(self):
        original_history = self.client.read_dataset(self.dataset_ids["history_dataset_id"])
        original_open = self.client.read_dataset(self.dataset_ids["open_dataset_id"])
        ordered = validate_definition(self.workflow, self.inputs)
        self.assertEqual(len(ordered), 15)
        run = self.run_with_mock_ai()
        self.assertEqual(run["status"], "succeeded")
        self.assertTrue(all(step["status"] == "succeeded" for step in run["steps"]))

        history_step = next(step for step in run["steps"] if step["code"] == "clean_history")
        quality = history_step["output"]["quality"]
        self.assertEqual(quality["before"]["duplicate_rows"], 1)
        self.assertEqual(quality["after"]["rows"], 360)
        open_step = next(step for step in run["steps"] if step["code"] == "clean_open")
        self.assertEqual(open_step["output"]["quality"]["after"]["rows"], 60)

        worklist_id = self.dataset_ids["worklist_dataset_id"]
        forecast_id = self.dataset_ids["forecast_dataset_id"]
        worklist_writes = [frame for dataset_id, frame in self.client.writes
                           if dataset_id == worklist_id]
        self.assertEqual(len(worklist_writes), 2)
        self.assertEqual(len(worklist_writes[0]), 60)
        self.assertTrue(worklist_writes[0]["late_payment_probability"].eq("").all())
        final_worklist = self.client.read_dataset(worklist_id)
        self.assertEqual(len(final_worklist), 60)
        self.assertTrue(final_worklist["late_payment_probability"].astype(float).between(0, 1).all())
        self.assertTrue(final_worklist["collection_priority"].isin(
            ["High", "Medium", "Standard"],
        ).all())
        self.assertEqual(final_worklist["priority_rank"].astype(int).tolist(),
                         list(range(1, 61)))
        self.assertEqual(self.client.read_dataset(forecast_id).columns.tolist(), [
            "due_month", "aging_bucket", "invoice_count", "open_balance",
            "expected_cash_by_due_date", "average_late_payment_probability",
        ])
        self.assertEqual(len(self.client.writes), 3)
        self.assertTrue(self.client.read_dataset(
            self.dataset_ids["history_dataset_id"],
        ).equals(original_history))
        self.assertTrue(self.client.read_dataset(
            self.dataset_ids["open_dataset_id"],
        ).equals(original_open))

        store = ArtifactStore(Path(run["artifact_directory"]))
        prepared = next(step for step in run["steps"] if step["code"] == "prepare_training")
        metadata = store.read_json(prepared["output"]["metadata"])
        train = store.read_table(prepared["output"]["train"])
        counts = train["late_payment"].value_counts()
        self.assertEqual(counts.nunique(), 1)
        self.assertEqual(metadata["scaling"], "standard")
        self.assertEqual(metadata["imputation"], "median")
        self.assertEqual(set(metadata["categories"]), {"customer_segment", "payment_terms", "region"})
        self.assertIn("invoice_amount", metadata["numeric_parameters"])
        metrics = store.read_table(run["outputs"]["metrics"])
        self.assertEqual(set(metrics["split"]), {"validation", "test"})
        self.assertIn("baseline_f1_macro", set(metrics["metric"]))
        self.assertIn("f1_macro", set(metrics["metric"]))
        self.assertEqual(len(self.client.reports_created), 1)
        self.assertEqual(self.client.reports_created[0][1].iloc[0]["summary"],
                         "Fixture-only aggregate summary.")

        before_writes = len(self.client.writes)
        before_reports = len(self.client.reports_created)
        replay = self.run_with_mock_ai()
        self.assertEqual(replay["id"], run["id"])
        self.assertEqual(len(self.client.writes), before_writes)
        self.assertEqual(len(self.client.reports_created), before_reports)

    def test_definition_rejects_retried_dataset_replacement(self):
        invalid = copy.deepcopy(self.workflow)
        write_job = next(
            job for job in invalid["job_definitions"]
            if job["code"] == "write_worklist_stage"
        )
        write_job["job_definition"]["max_attempts"] = 2
        with self.assertRaisesRegex(ValueError, "Cliosight writes"):
            validate_definition(invalid, self.inputs)

    @unittest.skipUnless(os.environ.get("CLIOSIGHT_TEST_OLLAMA") == "1",
                         "Requires running local Ollama")
    def test_live_finance_workflow_uses_isolated_http_account(self):
        import threading

        from app import app, init_db
        from cliosight_client import CliosightClient
        from werkzeug.serving import make_server

        old_config = {key: app.config[key] for key in ("DATABASE", "TESTING", "SECRET_KEY")}
        app.config.update(DATABASE=str(Path(self.directory.name) / "isolated.sqlite3"),
                          TESTING=True, SECRET_KEY=os.urandom(32))
        server = None
        thread = None
        try:
            init_db()
            registration = app.test_client()
            csrf = registration.get("/api/session").get_json()["csrf_token"]
            response = registration.post("/register", headers={"X-CSRF-Token": csrf}, data={
                "username": "finance_fixture", "password": "fixture-only-password",
            })
            self.assertEqual(response.status_code, 302)
            server = make_server("127.0.0.1", 0, app, threaded=True)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            client = CliosightClient(f"http://127.0.0.1:{server.server_port}")
            client.login("finance_fixture", "fixture-only-password")
            ids = create_demo_datasets(client, self.as_of_date, "Finance integration")
            history_before = client.read_dataset(ids["history_dataset_id"])
            open_before = client.read_dataset(ids["open_dataset_id"])
            key = "finance-integration"
            run = run_demo(client, ids, self.as_of_date, key,
                           Path(self.directory.name) / "isolated-runs")
            self.assertEqual(run["status"], "succeeded")
            worklist = client.read_dataset(ids["worklist_dataset_id"])
            forecast = client.read_dataset(ids["forecast_dataset_id"])
            self.assertEqual(len(worklist), 60)
            self.assertIn("collection_priority", worklist.columns)
            self.assertEqual(int(forecast["invoice_count"].astype(int).sum()), 60)
            self.assertTrue(client.read_dataset(ids["history_dataset_id"]).equals(history_before))
            self.assertTrue(client.read_dataset(ids["open_dataset_id"]).equals(open_before))
            report_id = run["outputs"]["ai_report"]["id"]
            self.assertFalse(client.read_report(report_id).empty)
            reports_before = len(client.reports())
            replay = run_demo(client, ids, self.as_of_date, key,
                              Path(self.directory.name) / "isolated-runs")
            self.assertEqual(replay["id"], run["id"])
            self.assertEqual(len(client.reports()), reports_before)
        finally:
            if server is not None:
                server.shutdown()
                if thread is not None:
                    thread.join()
                server.server_close()
            app.config.update(old_config)


if __name__ == "__main__":
    unittest.main()
