import copy
import hashlib
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

if any(importlib.util.find_spec(module) is None for module in ("jsonschema", "sklearn", "joblib")):
    raise unittest.SkipTest("Install requirements-automation.txt to run automation tests.")

import joblib
import numpy as np
import pandas as pd
import requests
from jsonschema import ValidationError

from automation import ROOT, WorkflowFailed, WorkflowPaused, WorkflowRunner, validate_definition
from automation_jobs import ArtifactStore, execute_job, local_summary
from cliosight_app.genai import stress_aggregate
from cliosight_app.genai import stress_daily
from cliosight_app.genai import stress_pipeline
from cliosight_app.genai import stress_test_dataset
from tests import test_a2a_reporting


class FakeClient:
    base_url = "http://127.0.0.1:5000"

    def __init__(self):
        self.username = "test_owner"
        self.frame = pd.DataFrame({
            "quantity": [str(i) if i % 11 else "" for i in range(1, 41)],
            "unit_price": [str(i * 3) for i in range(1, 41)],
            "total": [str(i * i * 3) for i in range(1, 41)],
            "region": ["West" if i % 2 else "East" for i in range(40)],
            "category": ["A" if i % 3 else "B" for i in range(40)],
            "status": ["Completed" if i % 2 else "Pending" for i in range(40)],
        })
        self.reports_created = []
        self.read_count = 0

    def session_info(self):
        return {"username": self.username, "csrf_token": "fixture"}

    def read_report(self, report):
        self.read_count += 1
        return self.frame.copy()

    def create_report(self, name, frame):
        self.reports_created.append((name, frame.copy()))
        report_id = len(self.reports_created)
        return {"id": report_id, "dataset_id": report_id, "url": self.base_url + f"/reports/{report_id}"}


def definition():
    return json.loads((ROOT / "examples" / "local_ai_ml_workflow.json").read_text())


def copy_workflow():
    value = definition()
    value["job_definitions"] = [job for job in value["job_definitions"] if job["code"] in ("read", "save_ai")]
    value["workflow_definition"] = {
        "steps": [
            {"code": "read", "job_code": "read", "depends_on": [],
             "inputs": {"report": {"input": "report"}}},
            {"code": "save", "job_code": "save_ai", "depends_on": ["read"],
             "inputs": {"table": {"step": "read", "output": "table"}}},
            {"code": "save_again", "job_code": "save_ai", "depends_on": ["save"],
             "inputs": {"table": {"step": "read", "output": "table"}}},
        ],
        "outputs": {"report": {"step": "save", "output": "report"}},
    }
    return value


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.client = FakeClient()

    def tearDown(self):
        self.temporary.cleanup()

    def test_genai_pipeline_validates_language_policies_and_prevents_automatic_retries(self):
        workflow = stress_pipeline.workflow()
        self.assertEqual([step["code"] for step in validate_definition(workflow, {"allow_copilot": False})],
                         ["easy", "medium", "hard"])
        for job in workflow["job_definitions"]:
            params = job["job_definition"]["parameters"]
            self.assertEqual(params["languages"], ["en", "hi", "hinglish"])
            self.assertEqual(len(params["targets"]), 1)
            self.assertTrue(params["dual_copilot_review"])
        workflow["job_definitions"][0]["job_definition"]["parameters"]["review_policies"].pop("hi")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            validate_definition(workflow, {"allow_copilot": True})
        workflow = stress_pipeline.workflow()
        workflow["job_definitions"][0]["job_definition"]["max_attempts"] = 2
        with self.assertRaisesRegex(ValueError, "retried automatically"):
            validate_definition(workflow, {"allow_copilot": True})

    def test_existing_pipeline_config_remains_valid_and_dual_review_requires_distinct_models(self):
        workflow = stress_pipeline.workflow()
        easy = workflow["job_definitions"][0]["job_definition"]["parameters"]
        easy.pop("dual_copilot_review")
        easy["roles"]["verifier"] = {"provider": "ollama", "model": "phi4"}
        easy["roles"]["dispute"] = {"provider": "off", "model": "off"}
        validate_definition(workflow, {"allow_copilot": False})
        easy["dual_copilot_review"] = True
        easy["roles"]["verifier"] = {"provider": "copilot", "model": "same"}
        easy["roles"]["dispute"] = {"provider": "copilot", "model": "same"}
        with self.assertRaisesRegex(ValueError, "distinct named"):
            validate_definition(workflow, {"allow_copilot": True})
        easy["roles"]["dispute"]["model"] = "other"
        medium = workflow["job_definitions"][1]["job_definition"]["parameters"]
        medium["targets"] = [medium["roles"]["verifier"]["model"]]
        with self.assertRaisesRegex(ValueError, "cannot review its own"):
            validate_definition(workflow, {"allow_copilot": True})

    def test_genai_adapter_isolates_processes_checks_consent_and_yields_at_target_boundaries(self):
        store = ArtifactStore(self.directory / "pipeline")
        client = MagicMock()
        client.automation_run_id = 12
        client._request.return_value.json.return_value = {
            "agent_card_url": "http://127.0.0.1:5000/.well-known/agent-card.json"}
        client.read_automation_run.side_effect = [
            {"status": "running", "steps": []}, {"status": "pausing", "steps": []}]
        parameters = stress_pipeline.workflow()["job_definitions"][0]["job_definition"]["parameters"]
        with patch.object(stress_pipeline.subprocess, "run") as process:
            with self.assertRaisesRegex(ValueError, "allow_copilot"):
                stress_pipeline.execute(parameters, {"allow_copilot": False}, store, client, "easy")
            process.assert_not_called()
            client._request.assert_not_called()

            def invoke(*args, **kwargs):
                (store.path("easy-pipeline") / "outcome.json").write_text(json.dumps({
                    "status": "target_completed", "runs": [{"run_id": "first"}],
                }))
                self.assertEqual(kwargs["cwd"], stress_pipeline.INTEGRATION)
                self.assertEqual(kwargs["env"]["CLIOSIGHT_AUTO_REPORT"], "0")

            process.side_effect = invoke
            with self.assertRaises(stress_pipeline.PipelinePending):
                stress_pipeline.execute(parameters, {"allow_copilot": True}, store, client, "easy")
            process.assert_called_once()
            self.assertEqual(client._request.call_count, 2)

    def test_daily_stress_workflow_reports_scores_and_incomplete_responses(self):
        workflow = stress_daily.workflow()
        validate_definition(workflow, {})
        self.assertEqual(len(workflow["workflow_definition"]["steps"]), len(stress_daily.TARGETS) + 1)
        store = ArtifactStore(self.directory / "daily")
        inputs = {}
        for index, model in enumerate(stress_daily.TARGETS):
            rows = [{
                "model": model, "language": language, "kind": kind, "status": "completed",
                "passed": True, "error": "", "verifier": "local", "case_fingerprint": "case",
                "run_id": "run", "completed_at": "today", "latency_ms": 1,
                "case_review": "local", "integer_check": False,
            } for language in stress_daily.LANGUAGES for kind in ("answer", "code")]
            if index == 0:
                rows[0].update(status="incomplete", passed=None, error="model unavailable")
                rows[1]["passed"] = False
            inputs[f"target_{index}"] = store.write_json(f"target-{index}.json", rows)
        with self.assertRaisesRegex(RuntimeError, "1 responses incomplete"):
            stress_daily.create_report(inputs, store, self.client, "score")
        name, frame = self.client.reports_created[0]
        self.assertIn("INCOMPLETE", name)
        overall = frame.iloc[0]
        self.assertEqual((overall["passed"], overall["completed"], overall["incomplete"]), (78, 79, 1))
        self.assertEqual(overall["score_percent"], round(7800 / 79, 2))
        missing = frame[(frame["row_type"] == "response") & (frame["status"] == "incomplete")]
        self.assertEqual(missing.iloc[0]["error"], "model unavailable")
        self.assertEqual(missing.iloc[0]["passed"], "")

    def test_daily_stress_rejects_repeated_or_malformed_responses(self):
        with self.assertRaisesRegex(ValueError, "manifest"):
            stress_daily.validate_rows(stress_daily.TARGETS[0], [])

    def test_closed_day_summary_validates_source_and_groups_results(self):
        payload = test_a2a_reporting.A2AReportingReceiverTests.detailed_metrics()
        first = payload["records"][0]
        first["completed_at"] = "2025-01-01T20:00:00+00:00"
        first["rule_difficulty"] = first["case_spec"]["rule_difficulty"] = "easy"
        first["case_fingerprint"] = hashlib.sha256(
            json.dumps(first["case_spec"], sort_keys=True, ensure_ascii=True).encode()
        ).hexdigest()
        second = copy.deepcopy(first)
        second["lang"] = "hi"
        second["verdict"] = {"pass": True}
        payload.update(schema_version=3, run_id=first["run_id"], workload="complete-run",
                       period_start="2025-01-01", period_end="2025-01-01", test_count=2,
                       failure_count=1, records=[first, second])
        rows = stress_test_dataset.rows_for_report(payload)
        frame = pd.DataFrame(rows, columns=stress_test_dataset.COLUMNS)
        summary = stress_aggregate.summarize(frame, "2025-01-02")
        self.assertEqual(summary[["language", "passed", "failed"]].values.tolist(),
                         [["en", 0, 1], ["hi", 1, 0]])
        legacy = frame[list(stress_test_dataset.LEGACY_COLUMNS)]
        self.assertTrue(stress_aggregate.summarize(legacy, "2025-01-02").equals(summary))
        self.assertEqual(summary["date"].tolist(), ["2025-01-02"] * 2)

        store = ArtifactStore(self.directory / "summary")
        reference = store.write_table("source.csv", frame)
        result = execute_job("summarize_genai_day", {"table": reference}, {"day": "2025-01-02"},
                             store, self.client, "summary", "run")
        self.assertEqual(len(store.read_table(result["table"])), 2)
        workflow = stress_aggregate.workflow()
        workflow["job_definitions"][1]["job_definition"]["parameters"]["day"] = "2025-01-02"
        validate_definition(workflow, {"dataset_id": 1})
        with patch.object(self.client, "read_dataset", return_value=frame, create=True):
            run = WorkflowRunner(self.client, self.directory).run(workflow, {"dataset_id": 1}, "summary")
        self.assertEqual(run["status"], "succeeded")
        self.assertEqual(len(self.client.reports_created[0][1]), 2)
        damaged = frame.copy()
        damaged.loc[0, "passed"] = "true"
        with self.assertRaisesRegex(ValueError, "do not match"):
            stress_aggregate.summarize(damaged, "2025-01-02")
        with self.assertRaisesRegex(ValueError, "one record per test"):
            stress_aggregate.summarize(frame.iloc[:1], "2025-01-02")
        with self.assertRaisesRegex(ValueError, "closed day"):
            stress_aggregate.summarize(frame, "9999-12-31")

    def test_daily_workflow_uses_target_results_to_create_snapshot(self):
        policies = []

        def fake_target(model, store, step, review_policy):
            policies.append(review_policy)
            rows = [{
                "model": model, "language": language, "kind": kind, "status": "completed",
                "passed": True, "error": "", "verifier": "local", "case_fingerprint": "case",
                "run_id": "run", "completed_at": "today", "latency_ms": 1,
                "case_review": "local", "integer_check": False,
            } for language in stress_daily.LANGUAGES for kind in ("answer", "code")]
            return store.write_json(step + "-responses.json", rows)

        runner = WorkflowRunner(self.client, self.directory)
        workflow = stress_daily.workflow()
        workflow["job_definitions"][0]["job_definition"]["parameters"]["review_policy"] = "human"
        with patch.object(stress_daily, "run_target", side_effect=fake_target):
            result = runner.run(workflow, {}, "daily-scores")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(policies, ["human"] + ["either"] * (len(stress_daily.TARGETS) - 1))
        self.assertEqual(result["outputs"]["report"]["id"], 1)
        overall = self.client.reports_created[0][1].iloc[0]
        self.assertEqual((overall["passed"], overall["completed"], overall["score_percent"]), (80, 80, 100))

    def test_graph_and_parameter_validation_before_any_work(self):
        original = definition()
        self.assertEqual(len(validate_definition(original, {"report": 1})), 7)
        variants = []
        value = copy.deepcopy(original)
        value["workflow_definition"]["steps"][0]["depends_on"] = ["clean"]
        variants.append(value)
        value = copy.deepcopy(original)
        value["workflow_definition"]["steps"][2]["depends_on"] = []
        variants.append(value)
        value = copy.deepcopy(original)
        value["workflow_definition"]["steps"][0]["job_code"] = "missing"
        variants.append(value)
        value = copy.deepcopy(original)
        value["job_definitions"][3]["job_definition"]["parameters"]["numeric_columns"] = ["status"]
        variants.append(value)
        value = copy.deepcopy(original)
        value["job_definitions"][4]["job_definition"]["max_attempts"] = 2
        variants.append(value)
        value = copy.deepcopy(original)
        value["job_definitions"][2]["job_definition"]["parameters"]["api_key"] = "not-allowed"
        variants.append(value)
        value = copy.deepcopy(original)
        value["trigger_definition"]["trigger_type"] = "update"
        variants.append(value)
        value = copy.deepcopy(original)
        value["workflow_definition"]["outputs"]["model"]["output"] = "missing"
        variants.append(value)
        runner = WorkflowRunner(self.client, self.directory)
        for value in variants:
            with self.subTest(value=value), self.assertRaises((ValueError, ValidationError)):
                runner.run(value, {"report": 1}, "invalid")
        self.assertEqual(self.client.read_count, 0)
        self.assertEqual(self.client.reports_created, [])

    def test_account_database_backup_workflow_job_returns_verified_artifact_once(self):
        workflow = {
            "schema_version": 1,
            "code": "database_backup",
            "trigger_definition": {
                "trigger_type": "manual", "workflow_code": "database_backup",
            },
            "job_definitions": [{
                "code": "backup",
                "job_definition": {"operation": "backup_account_database", "parameters": {}},
            }],
            "workflow_definition": {
                "steps": [{
                    "code": "backup", "job_code": "backup",
                    "depends_on": [], "inputs": {},
                }],
                "outputs": {
                    "artifact": {"step": "backup", "output": "backup"},
                    "verification": {"step": "backup", "output": "verification"},
                },
            },
        }
        artifact = {"id": "a" * 32, "size_bytes": 100, "sha256": "b" * 64}
        verified = {"valid": True, "scope": "registered_account_database_data", "restore_supported": True}
        runner = WorkflowRunner(self.client, self.directory)
        with patch.object(
            self.client, "create_account_backup",
            return_value={"backup": artifact, "verification": verified}, create=True,
        ) as create_backup:
            result = runner.run(workflow, {}, "database-backup")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["outputs"]["artifact"], artifact)
        self.assertEqual(result["outputs"]["verification"], verified)
        create_backup.assert_called_once_with()

        workflow["job_definitions"][0]["job_definition"]["max_attempts"] = 2
        with self.assertRaisesRegex(ValueError, "backups"):
            validate_definition(workflow, {})

    def test_real_ml_pipeline_training_only_preprocessing_and_persistent_replay(self):
        runner = WorkflowRunner(self.client, self.directory)
        summary = (pd.DataFrame([{"summary": "Fixture summary"}]), {"rows": 40}, {"name": "fixture"})
        with patch("automation_jobs.local_summary", return_value=summary):
            run = runner.run(definition(), {"report": 1}, "complete")
        self.assertEqual(run["status"], "succeeded")
        self.assertTrue(all(step["status"] == "succeeded" for step in run["steps"]))
        self.assertEqual(len(self.client.reports_created), 3)
        store = ArtifactStore(Path(run["artifact_directory"]))
        model = joblib.load(store.path(run["outputs"]["model"]["file"]))
        classifier = next(step for step in run["steps"] if step["code"] == "classify")
        split = json.loads(store.path(classifier["output"]["split"]["file"]).read_text())
        self.assertFalse(set(split["train_indices"]) & set(split["test_indices"]))
        self.assertEqual(sorted(split["train_indices"] + split["test_indices"]), list(range(40)))
        train = self.client.frame.iloc[split["train_indices"]]
        expected = np.nanmedian(pd.to_numeric(train["quantity"], errors="coerce"))
        imputer = model["pipeline"].named_steps["prepare"].named_transformers_["numeric"].named_steps["impute"]
        self.assertAlmostEqual(imputer.statistics_[0], expected)
        self.assertNotIn("status", model["features"])
        predicted = self.client.reports_created[2][1]
        self.assertEqual(len(predicted), len(split["test_indices"]))
        self.assertEqual(predicted["actual"].tolist(),
                         self.client.frame.iloc[split["test_indices"]]["status"].tolist())
        held_out = self.client.frame.iloc[split["test_indices"]][model["features"]].copy()
        for column in model["parameters"]["numeric_columns"]:
            held_out[column] = pd.to_numeric(held_out[column], errors="coerce")
        self.assertEqual(model["pipeline"].predict(held_out).tolist(), predicted["predicted"].tolist())
        metrics = self.client.reports_created[1][1].set_index("metric")["value"]
        self.assertTrue(0 <= float(metrics["f1_macro"]) <= 1)
        self.assertIn("baseline_f1_macro", metrics.index)
        reloaded = WorkflowRunner(self.client, self.directory)
        self.assertEqual(reloaded.run(definition(), {"report": 1}, "complete")["id"], run["id"])
        self.assertEqual(self.client.read_count, 1)
        self.assertEqual(len(self.client.reports_created), 3)
        with self.assertRaisesRegex(ValueError, "different inputs"):
            reloaded.run(definition(), {"report": 2}, "complete")

    def test_failed_write_is_recorded_and_never_automatically_replayed(self):
        runner = WorkflowRunner(self.client, self.directory)
        with patch.object(self.client, "create_report", side_effect=requests.Timeout("uncertain write")) as save:
            with self.assertRaises(WorkflowFailed) as caught:
                runner.run(copy_workflow(), {"report": 1}, "failure")
            run = runner.get_run(caught.exception.run_id)
            self.assertEqual(run["status"], "failed")
            self.assertEqual([step["status"] for step in run["steps"]], ["succeeded", "failed", "skipped"])
            with self.assertRaises(WorkflowFailed):
                runner.run(copy_workflow(), {"report": 1}, "failure")
            self.assertEqual(save.call_count, 1)
            self.assertIn("uncertain write", run["error"])
        with patch("automation.ArtifactStore", side_effect=OSError("cannot create artifacts")):
            with self.assertRaises(WorkflowFailed) as initialization:
                runner.run(copy_workflow(), {"report": 1}, "initialization-failure")
        failed = runner.get_run(initialization.exception.run_id)
        self.assertEqual(failed["status"], "failed")
        self.assertTrue(all(step["status"] == "skipped" for step in failed["steps"]))

    def test_paused_run_resumes_without_replaying_succeeded_steps(self):
        runner = WorkflowRunner(self.client, self.directory)
        controls = iter([None, "pause", None])
        with self.assertRaises(WorkflowPaused) as paused:
            runner.run(copy_workflow(), {"report": 1}, "pause-run", lambda: next(controls))
        detail = runner.get_run(paused.exception.run_id)
        self.assertEqual([step["status"] for step in detail["steps"]],
                         ["succeeded", "pending", "pending"])
        self.assertEqual(self.client.read_count, 1)
        resumed = runner.run(copy_workflow(), {"report": 1}, "pause-run")
        self.assertEqual(resumed["status"], "succeeded")
        self.assertEqual(self.client.read_count, 1)
        self.assertEqual(len(self.client.reports_created), 2)

    def test_transport_read_retry_and_account_isolation(self):
        runner = WorkflowRunner(self.client, self.directory)
        with patch.object(self.client, "read_report", side_effect=[
            requests.ConnectionError("temporary"), self.client.frame,
        ]), patch("automation.time.sleep"):
            run = runner.run(copy_workflow(), {"report": 1}, "retry")
        self.assertEqual(run["steps"][0]["attempts"], 2)
        self.client.username = "different_owner"
        with self.assertRaisesRegex(ValueError, "account changed"):
            runner.run(copy_workflow(), {"report": 1}, "new")
        other = WorkflowRunner(self.client, self.directory)
        with self.assertRaisesRegex(ValueError, "not found"):
            other.get_run(run["id"])

    def test_artifacts_reject_escape_and_tampering(self):
        store = ArtifactStore(self.directory / "artifacts")
        with self.assertRaises(ValueError):
            store.path("../elsewhere.csv")
        reference = store.write_table("data.csv", self.client.frame)
        store.path("data.csv").write_text("quantity\nchanged\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            store.read_table(reference)

    def test_local_ai_sends_only_statistics_and_validates_completion(self):
        frame = self.client.frame.assign(customer="PRIVATE_NAME_NOT_FOR_MODEL")
        params = {"model": "fixture:4b", "numeric_columns": ["quantity"], "timeout_seconds": 30}
        http = MagicMock()
        tags = MagicMock(status_code=200)
        tags.json.return_value = {"models": [{"name": "fixture:4b", "digest": "fixture-digest"}]}
        generated = MagicMock(status_code=200)
        generated.json.return_value = {"done": True, "response": '{"summary": "A bounded summary."}'}
        http.get.return_value = tags
        http.post.return_value = generated
        with patch("automation_jobs.requests.Session") as factory:
            factory.return_value.__enter__.return_value = http
            table, stats, model = local_summary(frame, params)
            self.assertFalse(http.trust_env)
            payload = http.post.call_args.kwargs["json"]
            self.assertNotIn("PRIVATE_NAME_NOT_FOR_MODEL", payload["prompt"])
            self.assertNotIn("customer", payload["prompt"])
            self.assertEqual(stats["rows"], 40)
            self.assertTrue(model["review_required"])
            self.assertEqual(table.iloc[0]["summary"], "A bounded summary.")
            generated.json.return_value = {"done": True, "response": '{"summary": "ok", "extra": 1}'}
            with self.assertRaises(ValidationError):
                local_summary(frame, params)
            generated.json.return_value = {"done": True, "done_reason": "length", "response": "{}"}
            with self.assertRaisesRegex(ValueError, "output budget"):
                local_summary(frame, params)
            tags.json.return_value = {"models": []}
            calls = http.post.call_count
            with self.assertRaisesRegex(ValueError, "not installed"):
                local_summary(frame, params)
            self.assertEqual(http.post.call_count, calls)

    @unittest.skipUnless(os.environ.get("CLIOSIGHT_TEST_OLLAMA") == "1", "Requires running local Ollama")
    def test_live_ollama_and_ml_over_temporary_http_api(self):
        from werkzeug.serving import make_server
        from app import app, init_db
        from cliosight_client import CliosightClient

        old_config = {key: app.config[key] for key in ("DATABASE", "TESTING", "SECRET_KEY")}
        app.config.update(DATABASE=str(self.directory / "http.sqlite3"), TESTING=True,
                          SECRET_KEY=os.urandom(32))
        server = None
        thread = None
        try:
            init_db()
            registration = app.test_client()
            csrf = registration.get("/api/session").get_json()["csrf_token"]
            response = registration.post("/register", headers={"X-CSRF-Token": csrf}, data={
                "username": "automation_fixture", "password": "local-fixture-only",
            })
            self.assertEqual(response.status_code, 302)
            server = make_server("127.0.0.1", 0, app, threaded=True)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            client = CliosightClient(f"http://127.0.0.1:{server.server_port}")
            client.login("automation_fixture", "local-fixture-only")
            frame = pd.read_csv(ROOT / "sample-sales.csv", dtype=str, keep_default_na=False)
            source = client.create_report("Automation source fixture", frame)
            runner = WorkflowRunner(client, self.directory / "live-runs")
            result = runner.run(definition(), {"report": source["id"]}, "live-local")
            self.assertEqual(result["status"], "succeeded")
            self.assertTrue(client.read_report(source["id"]).equals(frame))
            for key in ("ai_report", "metrics_report", "predictions_report"):
                self.assertFalse(client.read_report(result["outputs"][key]["id"]).empty)
            summary = client.read_report(result["outputs"]["ai_report"]["id"])
            print("\nLIVE LOCAL AI:", summary.iloc[0]["summary"])
            print("LIVE ML METRICS:", client.read_report(result["outputs"]["metrics_report"]["id"]).to_dict("records"))
            self.assertEqual(len(client.reports()), 4)
        finally:
            if server is not None:
                server.shutdown()
                if thread is not None:
                    thread.join()
                server.server_close()
            app.config.update(old_config)


if __name__ == "__main__":
    unittest.main()
