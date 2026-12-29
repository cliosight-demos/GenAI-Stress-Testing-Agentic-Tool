import json
import os
import socketserver
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests
from werkzeug.serving import make_server

import automation
from cliosight_app.automation import automation_events as events
from cliosight_app.accounts import account_backup
from cliosight_app.genai import stress_daily
from cliosight_app.genai import stress_pipeline
from app import app, db, init_db
from cliosight_app.automation.automation_mail import MailError, send_summary_email, send_table_email
from cliosight_app.automation.automation_schedule import first_run, next_cron, next_run, validate_schedule
from automation_worker import AccountClient, Worker
from cliosight_client import CliosightClient


EXAMPLES = Path(__file__).parent.parent / "examples"
UTC = timezone.utc


class SummaryEmailTests(unittest.TestCase):
    def test_table_and_row_summary_layouts(self):
        server = FakeSMTPServer()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict(os.environ, {"CLIOSIGHT_SMTP_PORT": str(server.server_address[1])}):
                whole = send_summary_email(
                    {"to": ["owner@localhost"], "name": "Sales", "mode": "table"},
                    pd.DataFrame([{"summary": "Sales increased.", "review_required": True}]),
                    "run-1",
                )
                rows = send_summary_email(
                    {"to": ["owner@localhost"], "name": "Sales rows", "mode": "rows",
                     "summary_column": "note", "preview_rows": 1},
                    pd.DataFrame([{"name": "Alice", "note": "Highest amount."},
                                  {"name": "Bob", "note": "Lowest amount."}]),
                    "run-2",
                )
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

        self.assertEqual((whole["mode"], whole["attached_csv"]), ("table", False))
        self.assertEqual((rows["mode"], rows["attached_csv"]), ("rows", True))
        messages = [message_from_bytes(raw, policy=policy.default)
                    for _, raw in server.messages]
        self.assertEqual([str(message["Subject"]) for message in messages],
                         ["Summary: Sales", "Summary: Sales rows"])
        self.assertIn("Sales increased.", messages[0].get_content())
        row_body = messages[1].get_body(preferencelist=("plain",)).get_content()
        self.assertIn("1. Highest amount.", row_body)
        self.assertNotIn("2. Lowest amount.", row_body)
        attachment = next(messages[1].iter_attachments())
        self.assertEqual(attachment.get_filename(), "cliosight-row-summaries.csv")
        self.assertEqual(attachment.get_content().splitlines(),
                         ["name,note", "Alice,Highest amount.", "Bob,Lowest amount."])


class _SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 localhost ESMTP test\r\n")
        recipients = []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            command = line.decode("utf-8", "replace").strip()
            upper = command.upper()
            if upper.startswith("RCPT TO:"):
                recipients.append(command[8:].strip("<> "))
            if upper == "DATA":
                self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                lines = []
                while True:
                    data = self.rfile.readline()
                    if data in (b".\r\n", b""):
                        break
                    lines.append(data[1:] if data.startswith(b"..") else data)
                self.server.messages.append((recipients, b"".join(lines)))
                recipients = []
            if upper == "QUIT":
                self.wfile.write(b"221 Bye\r\n")
                return
            self.wfile.write(b"250 OK\r\n")


class FakeSMTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        self.messages = []
        super().__init__(("127.0.0.1", 0), _SMTPHandler)


class ScheduleRuleTests(unittest.TestCase):
    def test_cron_uses_the_timezone_and_standard_day_rules(self):
        sunday = datetime(2026, 12, 13, 10, 7, tzinfo=UTC)
        # 09:00 on weekdays in India is 03:30 UTC on Monday.
        self.assertEqual(next_cron("0 9 * * 1-5", "Asia/Kolkata", sunday),
                         datetime(2026, 12, 14, 3, 30, tzinfo=UTC))
        self.assertEqual(next_cron("*/15 * * * *", "UTC", sunday),
                         datetime(2026, 12, 13, 10, 15, tzinfo=UTC))
        # Day-of-month and day-of-week both restricted: either one may match.
        self.assertEqual(next_cron("0 0 1 * 1", "UTC", sunday),
                         datetime(2026, 12, 14, 0, 0, tzinfo=UTC))
        self.assertEqual(next_cron("0 0 * * 7", "UTC", sunday),
                         datetime(2026, 12, 20, 0, 0, tzinfo=UTC))
        # 02:30 does not exist in New York on 14 March 2027 (clocks jump forward).
        self.assertEqual(
            next_cron("30 2 * * *", "America/New_York", datetime(2027, 3, 13, 12, 0, tzinfo=UTC)),
            datetime(2027, 3, 15, 6, 30, tzinfo=UTC),
        )
        for expression, zone in (("61 * * * *", "UTC"), ("* * * *", "UTC"), ("0 0 31 2 *", "UTC"),
                                 ("5/10 * * * *", "UTC"), ("0 9 * * *", "Mars/Olympus")):
            with self.assertRaises(ValueError, msg=expression):
                next_cron(expression, zone, sunday)

    def test_interval_skips_missed_times_and_one_time_must_be_in_the_future(self):
        now = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
        hourly = {"type": "interval", "every_seconds": 3600}
        self.assertEqual(first_run(hourly, now), now + timedelta(hours=1))
        # The worker was down for 3.5 hours: run once, then continue on the original rhythm.
        self.assertEqual(next_run(hourly, now, now + timedelta(hours=3, minutes=30)),
                         now + timedelta(hours=4))
        once = {"type": "one_time", "run_at": "2026-12-14T09:00:00+05:30"}
        self.assertEqual(first_run(once, now), datetime(2026, 12, 14, 3, 30, tzinfo=UTC))
        self.assertIsNone(next_run(once, first_run(once, now), now))
        with self.assertRaisesRegex(ValueError, "past"):
            first_run({"type": "one_time", "run_at": "2026-12-01T09:00:00Z"}, now)
        for invalid in ({"type": "interval", "every_seconds": 5},
                        {"type": "one_time", "run_at": "2026-12-14T09:00:00"},
                        {"type": "cron", "expression": "0 9 * * *"},
                        {"type": "daily"}):
            with self.assertRaises(ValueError, msg=str(invalid)):
                validate_schedule(invalid)


class AutomationQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        app.config.update(TESTING=True, DATABASE=str(self.root / "test.sqlite3"))
        init_db()
        self.client = app.test_client()
        self.account(self.client, "alice")
        self.headers = {"X-CSRF-Token": self.token(self.client)}
        self.worker = Worker(app.config["DATABASE"], self.root / "automation", "http://localhost")

    def tearDown(self):
        self.directory.cleanup()

    def token(self, client):
        return client.get("/api/session").get_json()["csrf_token"]

    def account(self, client, username):
        for path in ("/register", "/login"):
            client.post(path, data={"username": username, "password": "password123",
                                    "csrf_token": self.token(client)})
        self.assertEqual(client.get("/api/session").get_json()["username"], username)

    def report(self, name="Sales", client=None, headers=None):
        response = (client or self.client).post("/api/reports", headers=headers or self.headers, json={
            "name": name, "columns": ["name", "amount"],
            "rows": [[" Alice ", "10"], ["Alice", "10"], ["Bob", "20"]],
        })
        self.assertEqual(response.status_code, 201)
        return response.get_json()["id"]

    def test_daily_stress_workflow_persists_snapshot_through_client(self):
        with app.app_context():
            owner_id = db().execute("SELECT id FROM users WHERE username='alice'").fetchone()["id"]
        client = AccountClient(app, owner_id, "alice", "http://localhost", 0)
        config = client.create_automation_config("workflow", "Daily Easy test", stress_daily.workflow())
        queued = client.run_workflow(config["id"])

        def fake_target(model, store, step, review_policy="either"):
            rows = [{
                "model": model, "language": language, "kind": kind, "status": "completed",
                "passed": True, "error": "", "verifier": "local", "case_fingerprint": "case",
                "run_id": "run", "completed_at": "today", "latency_ms": 1,
                "case_review": "local", "integer_check": False,
            } for language in stress_daily.LANGUAGES for kind in ("answer", "code")]
            return store.write_json(step + "-responses.json", rows)

        with patch.object(stress_daily, "run_target", side_effect=fake_target):
            self.worker.pass_once()
        result = client.read_automation_run(queued["id"])
        self.assertEqual(result["status"], "succeeded", result["error"])
        report = client.read_report(result["outputs"]["report"]["id"])
        overall = report.loc[report["row_type"] == "overall"].iloc[0]
        self.assertEqual(float(overall["score_percent"]), 100)
        self.assertEqual(int(overall["completed"]), 80)

    def test_genai_pipeline_human_gate_owner_csrf_stale_approval_and_resume(self):
        with app.app_context():
            owner_id = db().execute("SELECT id FROM users WHERE username='alice'").fetchone()["id"]
        account = AccountClient(app, owner_id, "alice", "http://localhost", 0)
        workflow = stress_pipeline.workflow()
        workflow["job_definitions"] = workflow["job_definitions"][:1]
        workflow["workflow_definition"]["steps"] = workflow["workflow_definition"]["steps"][:1]
        workflow["workflow_definition"]["outputs"] = {"easy": {"step": "easy", "output": "runs"}}
        config = account.create_automation_config("workflow", "GenAI", workflow)
        queued = account.run_workflow(config["id"], {"allow_copilot": True})
        pending = {"status": "pending_review", "difficulty": "easy", "fingerprint": "a" * 64,
                   "languages": ["hi"], "items": [{"rule_text": "Review me."}], "message": "Needs review"}

        def pipeline_job(parameters, inputs, store, client, step):
            detail = client.read_automation_run(queued["id"])
            review = ((detail["steps"] or [{}])[0].get("output") or {}).get("genai", {})
            if review.get("approved_fingerprint") != pending["fingerprint"]:
                raise stress_pipeline.PipelinePending(pending)
            return {"runs": [{"run_id": "test-run", "task_id": "test-task"}]}

        with patch.object(stress_pipeline, "execute", side_effect=pipeline_job):
            self.worker.run_next()
            paused = account.read_automation_run(queued["id"])
            self.assertEqual(paused["status"], "paused", paused)
            self.assertEqual(paused["steps"][0]["output"]["genai"]["languages"], ["hi"])
            path = f"/api/automation/runs/{queued['id']}/genai-approve"
            body = {"step": "easy", "fingerprint": pending["fingerprint"], "confirmed": True}
            self.assertEqual(self.client.post(path, json=body).status_code, 400)
            other = app.test_client()
            self.account(other, "bob")
            self.assertEqual(other.post(path, json=body, headers={
                "X-CSRF-Token": self.token(other)}).status_code, 404)
            self.assertEqual(self.client.post(path, headers=self.headers,
                                             json={**body, "fingerprint": "stale"}).status_code, 409)
            response = self.client.post(path, headers=self.headers, json=body)
            self.assertEqual(response.status_code, 200, response.get_json())
            approved = account.approve_genai_cases(
                queued["id"], "easy", pending["fingerprint"], confirmed=True)
            self.assertEqual(approved["steps"][0]["output"]["genai"]["approved_by"], "alice")
            self.assertEqual(account.read_automation_run(queued["id"])["status"], "paused")
            self.client.post(f"/api/automation/runs/{queued['id']}/resume", headers=self.headers)
            self.worker.run_next()
        result = account.read_automation_run(queued["id"])
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["outputs"]["easy"][0]["task_id"], "test-task")

    def test_genai_disputed_answer_review_requires_owner_and_current_complete_decisions(self):
        with app.app_context():
            owner_id = db().execute("SELECT id FROM users WHERE username='alice'").fetchone()["id"]
        account = AccountClient(app, owner_id, "alice", "http://localhost", 0)
        workflow = stress_pipeline.workflow()
        workflow["job_definitions"] = workflow["job_definitions"][:1]
        workflow["workflow_definition"]["steps"] = workflow["workflow_definition"]["steps"][:1]
        workflow["workflow_definition"]["outputs"] = {"easy": {"step": "easy", "output": "runs"}}
        config = account.create_automation_config("workflow", "GenAI", workflow)
        queued = account.run_workflow(config["id"], {"allow_copilot": True})
        pending = {"status": "pending_answer_review", "difficulty": "easy", "fingerprint": "b" * 64,
                   "answers": [{"index": 0}, {"index": 2}], "message": "Needs review"}

        def pipeline_job(parameters, inputs, store, client, step):
            detail = client.read_automation_run(queued["id"])
            review = ((detail["steps"] or [{}])[0].get("output") or {}).get("genai", {})
            if not review.get("answer_review"):
                raise stress_pipeline.PipelinePending(pending)
            self.assertEqual(review["answer_review"]["decisions"], {"0": True, "2": False})
            self.assertEqual(review["answer_review"]["reviewed_by"], "alice")
            return {"runs": [{"run_id": "test-run", "task_id": "test-task"}]}

        with patch.object(stress_pipeline, "execute", side_effect=pipeline_job):
            self.worker.run_next()
            self.assertEqual(account.read_automation_run(queued["id"])["status"], "paused")
            path = f"/api/automation/runs/{queued['id']}/genai-review-answers"
            body = {"step": "easy", "fingerprint": pending["fingerprint"], "confirmed": True,
                    "decisions": {"0": True, "2": False}}
            self.assertEqual(self.client.post(path, json=body).status_code, 400)
            other = app.test_client()
            self.account(other, "bob")
            self.assertEqual(other.post(path, json=body, headers={"X-CSRF-Token": self.token(other)}).status_code, 404)
            self.assertEqual(self.client.post(path, headers=self.headers,
                                             json={**body, "fingerprint": "stale"}).status_code, 409)
            self.assertEqual(self.client.post(path, headers=self.headers,
                                             json={**body, "decisions": {"0": True}}).status_code, 409)
            self.assertEqual(self.client.post(path, headers=self.headers, json=body).status_code, 200)
            self.assertEqual(self.client.post(path, headers=self.headers, json=body).status_code, 409)
            self.client.post(f"/api/automation/runs/{queued['id']}/resume", headers=self.headers)
            self.worker.run_next()
        self.assertEqual(account.read_automation_run(queued["id"])["status"], "succeeded")

    def test_genai_reporting_capability_requires_matching_account_and_origin(self):
        path = "/api/automation/genai-reporting"
        self.assertEqual(self.client.get(path).status_code, 403)
        with app.app_context():
            owner = db().execute("SELECT id FROM users WHERE username='alice'").fetchone()["id"]
        with patch.dict(app.config, {"A2A_REPORT_OWNER_ID": owner, "A2A_REPORTING_DATABASE": "configured"}), \
                patch.dict(os.environ, {"CLIOSIGHT_A2A_PUBLIC_BASE_URL": "http://localhost"}):
            self.assertEqual(self.client.get(path).status_code, 200)
            with patch.dict(os.environ, {"CLIOSIGHT_A2A_PUBLIC_BASE_URL": "http://127.0.0.1:5000"}):
                self.assertEqual(self.client.get(path).status_code, 409)

    def test_notebook_email_example_sends_to_local_smtp(self):
        report_id = self.report()
        with app.app_context():
            owner_id = db().execute("SELECT id FROM users WHERE username='alice'").fetchone()["id"]
        client = AccountClient(app, owner_id, "alice", "http://localhost", 0)
        wait = client.wait_for_automation_run

        def run_then_wait(run_id):
            self.worker.pass_once()
            return wait(run_id, timeout=5, poll_seconds=0)

        notebook = json.loads((EXAMPLES.parent / "notebooks" / "automation_demo.ipynb").read_text())
        setup = next("".join(cell["source"]) for cell in notebook["cells"]
                     if cell["cell_type"] == "code" and "EXAMPLE = ''" in "".join(cell["source"]))
        example = next("".join(cell["source"]) for cell in notebook["cells"]
                       if cell["cell_type"] == "code"
                       and "if EXAMPLE == 'email_workflow':" in "".join(cell["source"]))
        scope = {"client": client, "json": json, "Path": Path, "uuid": uuid}
        exec(compile(setup, "<notebook setup>", "exec"), scope)
        scope["EXAMPLE"] = "email_workflow"
        smtp = FakeSMTPServer()
        thread = threading.Thread(target=smtp.serve_forever)
        thread.start()
        try:
            with patch.dict(os.environ, {"CLIOSIGHT_SMTP_HOST": "127.0.0.1",
                                        "CLIOSIGHT_SMTP_PORT": str(smtp.server_address[1]),
                                        "CLIOSIGHT_MAIL_ALLOWED_DOMAINS": "localhost"}), \
                    patch("builtins.input", side_effect=["CONFIRM", "owner@localhost", str(report_id)]), \
                    patch.object(client, "wait_for_automation_run", side_effect=run_then_wait):
                exec(compile(example, "<notebook email example>", "exec"), scope)
        finally:
            smtp.shutdown()
            thread.join()
            smtp.server_close()
        self.assertEqual(len(smtp.messages), 1)
        recipients, raw = smtp.messages[0]
        self.assertEqual(recipients, ["owner@localhost"])
        message = message_from_bytes(raw, policy=policy.default)
        attachment = next(message.iter_attachments())
        self.assertEqual(attachment.get_filename(), "cliosight-table.csv")
        self.assertEqual(attachment.get_content().splitlines(),
                         ["name,amount", "Alice,10", "Bob,20"])
        self.assertEqual(client.read_automation_run(scope["run"]["id"])["status"], "succeeded")

    def workflow(self, name="Clean report", example="simple_manual_workflow.json"):
        config = json.loads((EXAMPLES / example).read_text())
        response = self.client.post("/api/automation/configs", headers=self.headers,
                                    json={"kind": "workflow", "name": name, "config": config})
        self.assertEqual(response.status_code, 201)
        return response.get_json()["id"]

    def trigger(self, name, workflow_id, definition, expected=201):
        response = self.client.post("/api/automation/triggers", headers=self.headers, json={
            "name": name, "workflow_config_id": workflow_id, "definition": definition,
        })
        self.assertEqual(response.status_code, expected, response.get_json())
        return response.get_json()

    def runs(self, status=None):
        query = f"?status={status}" if status else ""
        return self.client.get("/api/automation/runs" + query).get_json()["runs"]

    def make_due(self, trigger_id):
        with app.app_context():
            db().execute("UPDATE workflow_triggers SET next_run_at = ? WHERE id = ?",
                         (events.stamp(events.utc_now() - timedelta(minutes=5)), trigger_id))
            db().commit()

    def test_integrity_workflow_runs_on_schedule_and_fails_for_findings(self):
        workflow_id = self.workflow("Integrity", "integrity_workflow.json")
        path = f"/api/automation/workflows/{workflow_id}/runs"
        queued = self.client.post(path, headers=self.headers, json={"inputs": {}})
        self.assertEqual(queued.status_code, 202)
        self.assertEqual(self.worker.pass_once(), 1)
        run = self.client.get(f"/api/automation/runs/{queued.json['id']}").get_json()
        self.assertEqual(run["status"], "succeeded", run["error"])
        self.assertEqual(run["outputs"]["result"]["issues"], [])

        with app.app_context():
            owner_id = db().execute("SELECT id FROM users WHERE username='alice'").fetchone()[0]
            db().execute(
                "INSERT INTO datasets (owner_id, name, content, storage_backend) "
                "VALUES (?, 'missing table', 'a\\nb\\n', 'sqlite')", (owner_id,)
            )
            db().commit()
        trigger = self.trigger("Integrity hourly", workflow_id, {
            "trigger_type": "schedule",
            "schedule": {"type": "interval", "every_seconds": 3600},
            "inputs": {},
        })
        self.make_due(trigger["id"])
        self.assertEqual(self.worker.pass_once(), 1)
        failed = next(item for item in self.runs() if item["status"] == "failed")
        self.assertIn("dataset table(s) are missing", failed["error"])

    def test_database_backup_workflow_runs_manually_and_on_schedule(self):
        with patch.dict(app.config, {"BACKUP_ARTIFACTS_DIR": str(self.root / "backups")}):
            workflow_id = self.workflow("Backup", "database_backup_workflow.json")
            queued = self.client.post(
                f"/api/automation/workflows/{workflow_id}/runs",
                headers=self.headers, json={"inputs": {}},
            )
            self.assertEqual(queued.status_code, 202)
            self.assertEqual(self.worker.pass_once(), 1)
            run = self.client.get(f"/api/automation/runs/{queued.json['id']}").get_json()
            self.assertEqual(run["status"], "succeeded", run["error"])
            self.assertEqual(run["outputs"]["verification"]["scope"],
                             "registered_account_database_data")
            backup_id = run["outputs"]["backup"]["id"]
            self.assertEqual(self.client.get(f"/api/account-backups/{backup_id}/download").status_code, 200)
            trigger = self.trigger("Backup hourly", workflow_id, {
                "trigger_type": "schedule",
                "schedule": {"type": "interval", "every_seconds": 3600},
                "inputs": {},
            })
            self.make_due(trigger["id"])
            self.assertEqual(self.worker.pass_once(), 1)
            self.assertEqual(len(self.client.get("/api/account-backups").json["backups"]), 2)

    def test_workflow_runs_expanded_integrity_checks(self):
        from a2a_reporting import _initialize_database

        report_db = self.root.resolve() / "reporting.sqlite3"
        _initialize_database(report_db)
        config = json.loads((EXAMPLES / "integrity_workflow.json").read_text())
        config["job_definitions"][0]["job_definition"]["parameters"]["checks"] = [
            "reporting_history", "mysql_datasets",
        ]
        created = self.client.post(
            "/api/automation/configs", headers=self.headers,
            json={"kind": "workflow", "name": "Expanded integrity", "config": config},
        )
        self.assertEqual(created.status_code, 201, created.get_json())
        workflow_id = created.json["id"]
        queued = self.client.post(
            f"/api/automation/workflows/{workflow_id}/runs",
            headers=self.headers, json={"inputs": {}},
        )
        self.assertEqual(queued.status_code, 202)
        with patch.dict(app.config, {"A2A_REPORT_OWNER_ID": 1, "A2A_REPORTING_DATABASE": report_db}):
            self.assertEqual(self.worker.pass_once(), 1)
        run = self.client.get(f"/api/automation/runs/{queued.json['id']}").get_json()
        self.assertEqual(run["status"], "succeeded", run["error"])
        self.assertEqual(run["outputs"]["result"]["reporting_tasks_checked"], 0)
        self.assertEqual(run["outputs"]["result"]["mysql_datasets_checked"], 0)

    def test_manual_runs_and_schedules_execute_through_the_worker(self):
        report_id = self.report()
        workflow_id = self.workflow()
        path = f"/api/automation/workflows/{workflow_id}/runs"
        for invalid in ({}, {"report": ""}, {"report": [report_id]}):
            rejected = self.client.post(path, headers=self.headers, json={"inputs": invalid})
            self.assertEqual(rejected.status_code, 400, invalid)
        self.assertEqual(self.runs(), [])
        queued = self.client.post(path, headers=self.headers,
                                  json={"inputs": {"report": report_id}, "request_key": "first"})
        self.assertEqual(queued.status_code, 202)
        self.assertEqual(queued.get_json()["status"], "queued")
        repeated = self.client.post(path, headers=self.headers,
                                    json={"inputs": {"report": report_id}, "request_key": "first"})
        self.assertEqual((repeated.status_code, repeated.get_json()["id"]), (200, queued.get_json()["id"]))

        self.assertEqual(self.worker.pass_once(), 1)
        run = self.client.get(f"/api/automation/runs/{queued.get_json()['id']}").get_json()
        self.assertEqual(run["status"], "succeeded", run["error"])
        self.assertEqual([step["status"] for step in run["steps"]], ["succeeded"] * 3)
        saved = self.client.get(f"/api/reports/{run['outputs']['report']['id']}").get_json()
        self.assertEqual(saved["rows"], [["Alice", "10"], ["Bob", "20"]])

        inputs = {"report": report_id}
        for definition in (
            {"trigger_type": "schedule", "schedule": {"type": "cron", "expression": "every day",
                                                      "timezone": "UTC"}, "inputs": inputs},
            {"trigger_type": "schedule", "schedule": {"type": "interval", "every_seconds": 3600},
             "inputs": {}},
            {"trigger_type": "schedule", "schedule": {"type": "interval", "every_seconds": 3600},
             "inputs": {"report": {"event": "report_id"}}},
            {"trigger_type": "hourly", "inputs": inputs},
        ):
            self.trigger("Invalid", workflow_id, definition, expected=400)
        hourly = self.trigger("Hourly", workflow_id, {
            "trigger_type": "schedule", "schedule": {"type": "interval", "every_seconds": 3600},
            "inputs": inputs,
        })
        self.assertGreater(hourly["next_run_at"], events.stamp(events.utc_now()))
        self.trigger("Hourly", workflow_id, hourly["definition"], expected=409)
        once = self.trigger("Once", workflow_id, {
            "trigger_type": "schedule", "inputs": inputs,
            "schedule": {"type": "one_time",
                         "run_at": events.stamp(events.utc_now() + timedelta(days=1))},
        })
        paused = self.trigger("Paused", workflow_id, hourly["definition"])
        response = self.client.post(f"/api/automation/triggers/{paused['id']}/pause", headers=self.headers)
        self.assertFalse(response.get_json()["enabled"])

        for item in (hourly, once, paused):
            self.make_due(item["id"])
        self.assertEqual(self.worker.pass_once(), 2)
        self.assertEqual(self.worker.pass_once(), 0)
        finished = self.runs()
        self.assertEqual([(run["started_by"], run["status"]) for run in finished[:2]],
                         [("schedule", "succeeded")] * 2)
        triggers = {item["name"]: item for item in
                    self.client.get("/api/automation/triggers").get_json()["triggers"]}
        self.assertGreater(triggers["Hourly"]["next_run_at"], events.stamp(events.utc_now()))
        self.assertFalse(triggers["Once"]["enabled"])
        # A one-time trigger whose time has passed cannot be switched back on.
        passed = dict(once["definition"], schedule={"type": "one_time", "run_at": "2026-01-01T00:00:00Z"})
        with app.app_context():
            db().execute("UPDATE workflow_triggers SET definition_json = ? WHERE id = ?",
                         (json.dumps(passed), once["id"]))
            db().commit()
        resumed = self.client.post(f"/api/automation/triggers/{once['id']}/resume", headers=self.headers)
        self.assertEqual(resumed.status_code, 400)

        other = app.test_client()
        self.account(other, "bob")
        other_headers = {"X-CSRF-Token": self.token(other)}
        self.assertEqual(other.get("/api/automation/triggers").get_json()["triggers"], [])
        self.assertEqual(other.get(f"/api/automation/runs/{run['id']}").status_code, 404)
        self.assertEqual(other.post(path, headers=other_headers, json={"inputs": inputs}).status_code, 404)
        self.assertEqual(other.delete(f"/api/automation/triggers/{hourly['id']}",
                                      headers=other_headers).status_code, 404)

        # Deleting the workflow removes its triggers and cancels runs still waiting.
        waiting = self.client.post(path, headers=self.headers, json={"inputs": inputs}).get_json()
        self.client.delete(f"/api/automation/configs/{workflow_id}", headers=self.headers)
        self.assertEqual(self.client.get("/api/automation/triggers").get_json()["triggers"], [])
        self.assertEqual(self.client.get(f"/api/automation/runs/{waiting['id']}").get_json()["status"],
                         "cancelled")

    def test_runs_of_one_workflow_wait_while_other_workflows_proceed(self):
        report_id = self.report()
        first = self.workflow("First")
        second = self.workflow("Second")
        ids = []
        for workflow_id in (first, first, second):
            response = self.client.post(f"/api/automation/workflows/{workflow_id}/runs",
                                        headers=self.headers, json={"inputs": {"report": report_id}})
            ids.append(response.get_json()["id"])
        with self.worker.connect() as connection:
            self.assertEqual(events.claim_next_run(connection, "host:1")["id"], ids[0])
            # The second run of "First" must wait, so "Second" goes ahead of it.
            self.assertEqual(events.claim_next_run(connection, "host:2")["id"], ids[2])
            self.assertIsNone(events.claim_next_run(connection, "host:3"))
            with connection:
                events.finish_run(connection, ids[0], "succeeded", outputs={})
            self.assertEqual(events.claim_next_run(connection, "host:1")["id"], ids[1])
            # A worker process that no longer exists leaves its run marked as failed.
            with connection:
                self.assertEqual(events.fail_interrupted_runs(connection, "host", lambda pid: pid != 2), 1)
        self.assertEqual(self.client.get(f"/api/automation/runs/{ids[2]}").get_json()["status"], "failed")

        cancelled = self.client.post(f"/api/automation/runs/{ids[1]}/cancel", headers=self.headers)
        self.assertEqual(cancelled.status_code, 409)
        retried = self.client.post(f"/api/automation/runs/{ids[2]}/retry", headers=self.headers)
        self.assertEqual((retried.status_code, retried.get_json()["started_by"]), (202, "retry"))
        cancelled = self.client.post(f"/api/automation/runs/{retried.get_json()['id']}/cancel",
                                     headers=self.headers)
        self.assertEqual(cancelled.get_json()["status"], "cancelled")

    def test_workflow_enable_disable_and_queued_run_pause_resume_stop(self):
        report_id = self.report()
        workflow_id = self.workflow()
        path = f"/api/automation/workflows/{workflow_id}/runs"
        disabled = self.client.post(
            f"/api/automation/configs/{workflow_id}/disable", headers=self.headers)
        self.assertFalse(disabled.get_json()["enabled"])
        rejected = self.client.post(path, headers=self.headers, json={"inputs": {"report": report_id}})
        self.assertEqual(rejected.status_code, 409)
        enabled = self.client.post(
            f"/api/automation/configs/{workflow_id}/enable", headers=self.headers)
        self.assertTrue(enabled.get_json()["enabled"])
        disabled = self.client.get(
            f"/api/automation/configs/{workflow_id}").get_json()
        self.assertTrue(disabled["enabled"])

        run = self.client.post(path, headers=self.headers, json={
            "inputs": {"report": report_id}}).get_json()
        paused = self.client.post(
            f"/api/automation/runs/{run['id']}/pause", headers=self.headers).get_json()
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(self.worker.pass_once(), 0)
        resumed = self.client.post(
            f"/api/automation/runs/{run['id']}/resume", headers=self.headers).get_json()
        self.assertEqual(resumed["status"], "queued")
        self.assertEqual(self.worker.pass_once(), 1)
        self.assertEqual(self.client.get(
            f"/api/automation/runs/{run['id']}").get_json()["status"], "succeeded")

        another = self.client.post(path, headers=self.headers, json={
            "inputs": {"report": report_id}}).get_json()
        stopped = self.client.post(
            f"/api/automation/runs/{another['id']}/stop", headers=self.headers).get_json()
        self.assertEqual(stopped["status"], "cancelled")

    def queue(self, workflow_id, report_id):
        result = self.client.post(f"/api/automation/workflows/{workflow_id}/runs",
                                  headers=self.headers, json={"inputs": {"report": report_id}})
        self.assertEqual(result.status_code, 202, result.json)
        return f"/api/automation/runs/{result.json['id']}"

    @contextmanager
    def active_step(self, operation):
        started, release = threading.Event(), threading.Event()
        execute = automation.execute_job

        def hold(op, *args):
            result = execute(op, *args)
            if op == operation:
                started.set()
                if not release.wait(10):
                    raise TimeoutError("Worker test did not release step")
            return result

        with patch("automation.execute_job", hold), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.worker.run_next)
            try:
                self.assertTrue(started.wait(10))
                yield
            finally:
                release.set()
            self.assertTrue(future.result(timeout=10))

    def test_pause_after_write_and_resume_in_replacement_worker(self):
        config = json.loads((EXAMPLES / "simple_manual_workflow.json").read_text())
        steps = config["workflow_definition"]["steps"]
        steps.append(dict(steps[1], code="finish", depends_on=["save", "read"]))
        saved = self.client.post("/api/automation/configs", headers=self.headers,
                                 json={"kind": "workflow", "name": "Checkpoint", "config": config})
        self.assertEqual(saved.status_code, 201, saved.json)
        path = self.queue(saved.json["id"], self.report())
        with self.active_step("save_report"):
            state = self.client.post(path + "/pause", headers=self.headers).json
            self.assertEqual(state["status"], "pausing")
            self.assertEqual(self.runs("pausing"), [state])
            self.assertFalse(self.runs("paused"))
            self.assertEqual(self.client.post(path + "/resume", headers=self.headers).status_code, 409)
        self.assertEqual(self.runs("paused")[0]["id"], state["id"])
        replacement = Worker(self.worker.database, self.worker.state_dir, self.worker.base_url)
        self.assertEqual(replacement.recover(), 0)
        self.assertFalse(replacement.run_next())
        self.assertEqual(self.client.post(path + "/resume", headers=self.headers).json["status"], "queued")
        with patch("automation.execute_job", wraps=automation.execute_job) as jobs:
            self.assertTrue(replacement.run_next())
            self.assertEqual([call.args[0] for call in jobs.call_args_list], ["clean"])
        final = self.client.get(path).json
        self.assertEqual(final["status"], "succeeded", final)
        self.assertEqual(final["started_at"], state["started_at"])
        self.assertEqual([step["status"] for step in final["steps"]], ["succeeded"] * 4)

    def test_active_stop_and_stop_during_pause_acknowledgement(self):
        workflow, report = self.workflow(), self.report()
        path = self.queue(workflow, report)
        with self.active_step("read_report"):
            state = self.client.post(path + "/stop", headers=self.headers).json
            self.assertEqual(state["status"], "stopping")
            self.assertEqual(self.runs("stopping"), [state])
            self.assertFalse(self.runs("running"))
            self.assertEqual(self.client.post(path + "/pause", headers=self.headers).status_code, 409)
        final = self.client.get(path).json
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual([s["attempts"] for s in final["steps"]], [1, 0, 0])
        path = self.queue(workflow, report)
        execute = self.worker.execute

        def stop_at_handoff(*args):
            result = execute(*args)
            self.assertEqual(result[0], "paused")
            self.assertEqual(self.client.post(path + "/stop", headers=self.headers).json["status"], "stopping")
            return result

        with patch.object(self.worker, "execute", stop_at_handoff), self.active_step("read_report"):
            self.client.post(path + "/pause", headers=self.headers)
        self.assertEqual(self.client.get(path).json["status"], "cancelled")
        self.assertFalse(self.worker.run_next())

    def test_final_write_finishes_before_late_pause(self):
        workflow = self.workflow()
        path = self.queue(workflow, self.report())
        with self.active_step("save_report"):
            self.assertEqual(self.client.post(path + "/pause", headers=self.headers).json["status"], "pausing")
            deleted = self.client.delete(f"/api/automation/configs/{workflow}", headers=self.headers)
            self.assertEqual(deleted.status_code, 409)
        self.assertEqual(self.client.get(path).json["status"], "succeeded")
        self.assertFalse(self.runs("pausing"))
        self.assertEqual(self.client.post(path + "/resume", headers=self.headers).status_code, 409)

    def test_lost_or_corrupt_checkpoint_fails_without_replay(self):
        workflow, report = self.workflow(), self.report()
        for missing in (False, True):
            path = self.queue(workflow, report)
            with self.active_step("read_report"):
                self.client.post(path + "/pause", headers=self.headers)
            self.assertEqual(self.client.get(path).json["status"], "paused")
            if missing:
                self.worker = Worker(self.worker.database, self.root / "empty", self.worker.base_url)
            else:
                next(self.worker.state_dir.rglob("*.csv")).write_bytes(b"changed")
            self.client.post(path + "/resume", headers=self.headers)
            with patch("automation.execute_job") as jobs:
                self.assertTrue(self.worker.run_next())
                jobs.assert_not_called()
            final = self.client.get(path).json
            self.assertEqual(final["status"], "failed")
            self.assertIn("checkpoint" if missing else "checksum", final["error"])

    def test_paused_queue_order_cancel_delete_and_disabled_schedule(self):
        workflow, report = self.workflow(), self.report()
        config = f"/api/automation/configs/{workflow}"
        first, second, third = [self.queue(workflow, report) for _ in range(3)]
        for path in (second, third):
            self.client.post(path + "/pause", headers=self.headers)
        self.assertTrue(self.worker.run_next())
        self.assertEqual(self.client.get(first).json["status"], "succeeded")
        self.assertEqual(self.client.post(second + "/cancel", headers=self.headers).json["status"], "cancelled")
        trigger = self.trigger("Daily", workflow, {
            "trigger_type": "schedule", "schedule": {"type": "interval", "every_seconds": 3600},
            "inputs": {"report": report}})
        fourth = self.queue(workflow, report)
        self.client.post(config + "/disable", headers=self.headers)
        self.make_due(trigger["id"])
        self.assertEqual(self.worker.start_schedules(), 0)
        self.assertFalse(self.worker.run_next())
        for action in (third + "/resume", second + "/retry"):
            self.assertEqual(self.client.post(action, headers=self.headers).status_code, 409)
        self.client.post(config + "/enable", headers=self.headers)
        self.assertEqual(self.worker.start_schedules(), 0)
        self.assertTrue(self.worker.run_next())
        self.assertEqual(self.client.get(fourth).json["status"], "succeeded")
        self.assertEqual(self.client.delete(config, headers=self.headers).status_code, 204)
        self.assertEqual(self.client.get(third).json["status"], "cancelled")
        self.assertFalse(self.runs("paused"))

    def test_control_permissions_and_concurrent_pause(self):
        workflow = self.workflow()
        path = self.queue(workflow, self.report())
        other = app.test_client()
        self.account(other, "bob")
        anonymous = app.test_client()
        for url in [path + "/" + action for action in ("pause", "resume", "stop", "cancel", "retry")] + [
                f"/api/automation/configs/{workflow}/{action}" for action in ("enable", "disable")]:
            self.assertEqual(other.post(url, headers={"X-CSRF-Token": self.token(other)}).status_code, 404)
            self.assertEqual(self.client.post(url).status_code, 400)
            self.assertEqual(anonymous.post(url, headers={"X-CSRF-Token": self.token(anonymous)}).status_code, 401)
        barrier = threading.Barrier(2, timeout=10)
        clients = [app.test_client(), app.test_client()]
        for client in clients:
            client.post("/login", data={"username": "alice", "password": "password123",
                                        "csrf_token": self.token(client)})

        def pause(client):
            headers = {"X-CSRF-Token": self.token(client)}
            barrier.wait()
            return client.post(path + "/pause", headers=headers).status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(pause, clients)), [200, 409])
        self.assertEqual(self.client.post(path + "/cancel", headers=self.headers).json["status"], "cancelled")
        for action in ("pause", "resume", "stop", "cancel"):
            self.assertEqual(self.client.post(path + "/" + action, headers=self.headers).status_code, 409)

    def test_data_events_start_workflows_without_retriggering_themselves(self):
        watched = self.report("Watched")
        ignored = self.report("Ignored")
        workflow_id = self.workflow()
        binding = {"report": {"event": "report_id"}}
        self.trigger("When the watched report changes", workflow_id, {
            "trigger_type": "event", "event_type": "report.updated",
            "filter": {"report_id": watched}, "inputs": binding,
        })
        # The workflow itself saves a report; this trigger would loop without protection.
        self.trigger("When any report is created", workflow_id, {
            "trigger_type": "event", "event_type": "report.created", "inputs": binding,
        })
        self.trigger("Bad event name", workflow_id, {
            "trigger_type": "event", "event_type": "report.exploded", "inputs": binding,
        }, expected=400)

        rows = {"columns": ["name", "amount"], "rows": [["Carol", "30"]]}
        self.client.post(f"/api/reports/{ignored}/rows", headers=self.headers, json=rows)
        self.assertEqual(self.runs(), [])
        self.client.post(f"/api/reports/{watched}/rows", headers=self.headers, json=rows)
        self.assertEqual([(run["started_by"], run["status"]) for run in self.runs()],
                         [("event", "queued")])

        self.assertEqual(self.worker.pass_once(), 1)
        self.assertEqual(self.worker.pass_once(), 0)
        self.assertEqual([run["status"] for run in self.runs()], ["succeeded"])
        recorded = self.client.get("/api/automation/events").get_json()["events"]
        by_workflow = [event for event in recorded if event["source"] == "workflow"]
        self.assertEqual({event["event_type"] for event in by_workflow},
                         {"report.created", "dataset.created"})
        self.assertTrue(all(event["runs_queued"] == 0 for event in by_workflow))
        updated = [event for event in recorded if event["event_type"] == "report.updated"]
        self.assertEqual([event["runs_queued"] for event in updated], [1, 0])

        # A report the account creates itself does start the second trigger.
        self.report("Created by the user")
        self.assertEqual([run["status"] for run in self.runs("queued")], ["queued"])

        custom = {"event_type": "custom.order_paid", "payload": {"report_id": watched},
                  "event_id": "order-1"}
        self.trigger("When an order is paid", workflow_id, {
            "trigger_type": "event", "event_type": "custom.order_paid", "inputs": binding,
        })
        first = self.client.post("/api/automation/events", headers=self.headers, json=custom)
        self.assertEqual((first.status_code, first.get_json()["runs_queued"]), (202, 1))
        again = self.client.post("/api/automation/events", headers=self.headers, json=custom)
        self.assertEqual((again.status_code, again.get_json()["duplicate"]), (200, True))
        rejected = self.client.post("/api/automation/events", headers=self.headers,
                                    json={"event_type": "report.updated", "payload": {}})
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(len(self.runs("queued")), 2)

    def test_event_archives_clear_recent_events_and_are_owner_scoped(self):
        now = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)
        other = app.test_client()
        self.account(other, "bob")
        other_headers = {"X-CSRF-Token": self.token(other)}
        with patch('cliosight_app.automation.automation_events.utc_now', return_value=now):
            for name in ("first", "second"):
                result = self.client.post("/api/automation/events", headers=self.headers, json={
                    "event_type": "custom.test", "payload": {"name": name}, "event_id": name,
                })
                self.assertEqual(result.status_code, 202)
                if name == "first":
                    first_event_id = result.json["event_id"]
            with self.worker.connect() as connection, connection:
                connection.execute(
                    "INSERT INTO automation_runs (owner_id, workflow_name, started_by, event_id, "
                    "status, definition_json, inputs_json, queued_at) VALUES "
                    "(1, 'test', 'event', ?, 'succeeded', '{}', '{}', ?)",
                    (first_event_id, events.stamp(now)),
                )
            self.assertEqual(other.post("/api/automation/events", headers=other_headers, json={
                "event_type": "custom.other", "payload": {},
            }).status_code, 202)
            for invalid in (0, 3651, True, 1.5, "30", None):
                result = self.client.post("/api/automation/event-archives", headers=self.headers,
                                          json={"retention_days": invalid})
                self.assertEqual(result.status_code, 400)
            self.assertEqual(self.client.post("/api/automation/event-archives",
                                               json={"retention_days": 1}).status_code, 400)
            result = self.client.post("/api/automation/event-archives", headers=self.headers,
                                      json={"retention_days": 1})
            self.assertEqual(result.status_code, 201)
            archive = result.get_json()
            self.assertEqual(archive["count"], 2)
            self.assertEqual(archive["expires_at"], events.stamp(now + timedelta(days=1)))
            with self.worker.connect() as connection:
                self.assertEqual(connection.execute(
                    "SELECT event_id FROM automation_runs").fetchone()[0], first_event_id)
            path = "/api/automation/event-archives/" + archive["id"]
            self.assertEqual(self.client.get("/api/automation/events").json["events"], [])
            self.assertEqual(len(other.get("/api/automation/events").json["events"]), 1)
            self.assertEqual(other.get(path).status_code, 404)
            self.assertEqual(other.get(path + "/download").status_code, 404)
            self.assertEqual(other.get("/api/automation/event-archives").json["archives"], [])
            page = self.client.get(path + "?limit=1").json
            self.assertEqual(page["events"][0]["payload"], {"name": "second"})
            older = self.client.get(f"{path}?limit=1&before={page['next_before']}").json
            self.assertEqual(older["events"][0]["payload"], {"name": "first"})
            self.assertIsNone(older["next_before"])
            download = self.client.get(path + "/download")
            self.assertEqual(download.status_code, 200)
            self.assertIn("attachment", download.headers["Content-Disposition"])
            self.assertEqual([item["dedupe_key"] for item in download.json["events"]],
                             ["api:second", "api:first"])
            duplicate = self.client.post("/api/automation/events", headers=self.headers, json={
                "event_type": "custom.test", "payload": {}, "event_id": "first",
            })
            self.assertTrue(duplicate.json["duplicate"])
            self.assertEqual(self.client.post("/api/automation/event-archives", headers=self.headers,
                                              json={"retention_days": 1}).status_code, 409)

        with patch('cliosight_app.automation.automation_events.utc_now', return_value=now + timedelta(days=1)):
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(self.client.get(path + "/download").status_code, 404)
            self.assertEqual(self.client.get("/api/automation/event-archives").json["archives"], [])
            with self.worker.connect() as connection, connection:
                events.prune_events(connection)
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM automation_events WHERE owner_id=1").fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM automation_events WHERE owner_id=2").fetchone()[0], 1)
                self.assertIsNone(connection.execute(
                    "SELECT event_id FROM automation_runs").fetchone()[0])

    def test_archive_survives_normal_retention_and_paginates(self):
        now = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)
        with patch('cliosight_app.automation.automation_events.utc_now', return_value=now):
            archives = []
            for name in ("first", "second"):
                self.client.post("/api/automation/events", headers=self.headers, json={
                    "event_type": "custom.test", "payload": {"name": name},
                })
                archives.append(self.client.post("/api/automation/event-archives", headers=self.headers,
                                                 json={"retention_days": 60}).json["id"])
            self.client.post("/api/automation/events", headers=self.headers, json={
                "event_type": "custom.test", "payload": {"name": "unarchived"},
            })
            page = self.client.get("/api/automation/event-archives?limit=1").json
            self.assertEqual(page["archives"][0]["id"], archives[1])
            older = self.client.get(
                f"/api/automation/event-archives?limit=1&before={page['next_before']}").json
            self.assertEqual(older["archives"][0]["id"], archives[0])
            self.assertIsNone(older["next_before"])

        with patch('cliosight_app.automation.automation_events.utc_now', return_value=now + timedelta(days=31)):
            with self.worker.connect() as connection, connection:
                events.prune_events(connection)
            self.assertEqual(self.client.get("/api/automation/events").json["events"], [])
            self.assertEqual(len(self.client.get("/api/automation/event-archives").json["archives"]), 2)

    def test_delete_event_archive_is_owner_scoped_and_preserves_other_data(self):
        other = app.test_client()
        self.account(other, "bob")
        other_headers = {"X-CSRF-Token": self.token(other)}
        now = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)
        with patch('cliosight_app.automation.automation_events.utc_now', return_value=now):
            event = self.client.post("/api/automation/events", headers=self.headers, json={
                "event_type": "custom.test", "payload": {}, "event_id": "first",
            }).json
            with self.worker.connect() as connection, connection:
                connection.execute(
                    "INSERT INTO automation_runs (owner_id, workflow_name, started_by, event_id, "
                    "status, definition_json, inputs_json, queued_at) VALUES "
                    "(1, 'test', 'event', ?, 'succeeded', '{}', '{}', ?)",
                    (event["event_id"], events.stamp(now)),
                )
            archive = self.client.post("/api/automation/event-archives", headers=self.headers,
                                       json={"retention_days": 30}).json["id"]
            self.client.post("/api/automation/events", headers=self.headers, json={
                "event_type": "custom.test", "payload": {}, "event_id": "second",
            })
            retained = self.client.post("/api/automation/event-archives", headers=self.headers,
                                        json={"retention_days": 30}).json["id"]
            self.client.post("/api/automation/events", headers=self.headers, json={
                "event_type": "custom.test", "payload": {}, "event_id": "recent",
            })
            other.post("/api/automation/events", headers=other_headers, json={
                "event_type": "custom.test", "payload": {},
            })
            other_archive = other.post("/api/automation/event-archives", headers=other_headers,
                                       json={"retention_days": 30}).json["id"]
            path = f"/api/automation/event-archives/{archive}"
            self.assertEqual(other.delete(path, headers=other_headers).status_code, 404)
            self.assertEqual(self.client.delete(path).status_code, 400)
            self.assertEqual(self.client.get(path).status_code, 200)
            self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 204)
            self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 404)
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(self.client.get(path + "/download").status_code, 404)
            self.assertEqual(self.client.get(f"/api/automation/event-archives/{retained}").status_code, 200)
            self.assertEqual(other.get(f"/api/automation/event-archives/{other_archive}").status_code, 200)
            self.assertEqual(len(self.client.get("/api/automation/events").json["events"]), 1)
            with self.worker.connect() as connection:
                self.assertIsNone(connection.execute(
                    "SELECT event_id FROM automation_runs").fetchone()[0])

    def test_account_backup_preserves_event_archive_metadata(self):
        now = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)
        original_database = app.config["DATABASE"]
        with patch('cliosight_app.automation.automation_events.utc_now', return_value=now):
            self.client.post("/api/automation/events", headers=self.headers, json={
                "event_type": "custom.test", "payload": {"value": "archived"},
            })
            archive = self.client.post("/api/automation/event-archives", headers=self.headers,
                                       json={"retention_days": 10}).json
            backup = account_backup.build_account_database_backup(original_database, 1)
            self.assertTrue(account_backup.verify_account_backup(backup)["valid"])
            target = str(self.root / "restore.sqlite3")
            try:
                app.config["DATABASE"] = target
                init_db()
                with sqlite3.connect(target) as connection:
                    connection.execute("INSERT INTO users (id, username, password_hash) VALUES (9, 'target', 'hash')")
                account_backup.restore_account_backup_to_empty_target(backup, target, 9)
                restored = app.test_client()
                with restored.session_transaction() as session:
                    session["user_id"] = 9
                    session["username"] = "target"
                self.assertEqual(restored.get("/api/automation/events").json["events"], [])
                saved = restored.get("/api/automation/event-archives").json["archives"][0]
                self.assertEqual((saved["id"], saved["expires_at"]),
                                 (archive["id"], archive["expires_at"]))
                self.assertEqual(
                    restored.get(f"/api/automation/event-archives/{archive['id']}").json["events"][0]["payload"],
                    {"value": "archived"},
                )
            finally:
                app.config["DATABASE"] = original_database

    def test_signed_webhook_starts_one_run_per_event(self):
        report_id = self.report()
        created = self.trigger("From the billing system", self.workflow(), {
            "trigger_type": "webhook", "inputs": {"report": {"event": "report_id"}},
        })
        secret = created["webhook_secret"]
        path = created["webhook_url"].split("localhost", 1)[1]
        stored = self.client.get(f"/api/automation/triggers/{created['id']}").get_json()
        self.assertNotIn("webhook_secret", stored)

        external = app.test_client()
        body = json.dumps({"report_id": report_id}).encode()
        headers = CliosightClient.webhook_headers(secret, body, "evt-1")
        config = f"/api/automation/configs/{created['workflow_config_id']}"
        self.client.post(config + "/disable", headers=self.headers)
        self.assertEqual(external.post(path, data=body, headers=headers).status_code, 409)
        self.client.post(config + "/enable", headers=self.headers)
        accepted = external.post(path, data=body, headers=headers)
        self.assertEqual((accepted.status_code, accepted.get_json()["runs_queued"]), (202, 1))
        repeated = external.post(path, data=body, headers=headers)
        self.assertEqual((repeated.status_code, repeated.get_json()["duplicate"]), (200, True))
        self.assertEqual(len(self.runs("queued")), 1)

        forged = dict(headers, **{"X-Cliosight-Signature": "sha256=" + "0" * 64})
        self.assertEqual(external.post(path, data=body, headers=forged).status_code, 401)
        tampered = external.post(path, data=body.replace(b"1", b"2"), headers=headers)
        self.assertEqual(tampered.status_code, 401)
        stale = CliosightClient.webhook_headers(secret, body, "evt-2", timestamp=time.time() - 3600)
        self.assertEqual(external.post(path, data=body, headers=stale).status_code, 401)
        self.assertEqual(external.post(path + "x", data=body, headers=headers).status_code, 404)

        # A payload without the expected field is recorded as a failed run with a reason.
        empty = b"{}"
        missing = external.post(path, data=empty,
                                headers=CliosightClient.webhook_headers(secret, empty, "evt-3"))
        self.assertEqual((missing.status_code, missing.get_json()["runs_queued"]), (202, 0))
        self.assertIn("report_id", self.runs("failed")[0]["error"])

        self.client.post(f"/api/automation/triggers/{created['id']}/pause", headers=self.headers)
        paused = external.post(path, data=body,
                               headers=CliosightClient.webhook_headers(secret, body, "evt-4"))
        self.assertEqual(paused.status_code, 409)

    def test_email_arrives_from_and_is_sent_through_the_local_mail_server(self):
        report_id = self.report()
        workflow_id = self.workflow("Email report", "email_report_workflow.json")
        definition = {
            "trigger_type": "event", "event_type": "email.received",
            "filter": {"to": "Cliosight+Reports@localhost", "subject_contains": "send report"},
            "inputs": {"report": report_id},
        }
        self.trigger("Report by email", workflow_id, definition)
        config = f"/api/automation/configs/{workflow_id}"
        self.client.post(config + "/disable", headers=self.headers)
        with self.worker.connect() as connection, connection:
            events.publish_email(connection, "disabled", {
                "from": "disabled@localhost", "to": ["cliosight+reports@localhost"], "subject": "Send report",
            })
        self.assertFalse(self.runs())
        self.client.post(config + "/enable", headers=self.headers)
        self.trigger("No address", workflow_id, {
            "trigger_type": "event", "event_type": "email.received", "inputs": {"report": report_id},
        }, expected=400)
        other = app.test_client()
        self.account(other, "bob")
        claimed = other.post("/api/automation/triggers", headers={"X-CSRF-Token": self.token(other)}, json={
            "name": "Steal", "workflow_config_id": workflow_id, "definition": definition,
        })
        self.assertEqual(claimed.status_code, 400)

        maildir = self.root / "Maildir"
        for name in ("new", "cur", "tmp"):
            (maildir / name).mkdir(parents=True)
        template = ("X-Original-To: cliosight+reports@localhost\r\nDelivered-To: cliosight@localhost\r\n"
                    "From: Finance Lead <lead@localhost>\r\nTo: someone-else@example.com\r\n"
                    "Message-ID: <{0}@localhost>\r\nSubject: {1}\r\n\r\nThanks!\r\n")
        (maildir / "new" / "1.M1.vm").write_text(template.format("a", "Please SEND REPORT today"))
        (maildir / "new" / "2.M2.vm").write_text(template.format("b", "Lunch?"))
        (maildir / "new" / "3.M3.vm").write_text(
            template.format("c", "send report").replace("cliosight+reports@", "cliosight+other@"))

        server = FakeSMTPServer()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict(os.environ, {"CLIOSIGHT_SMTP_PORT": str(server.server_address[1])}):
                worker = Worker(app.config["DATABASE"], self.root / "automation",
                                "http://localhost", maildir)
                self.assertEqual(worker.pass_once(), 1)
                self.assertEqual(worker.pass_once(), 0)
                frame = pd.DataFrame({"name": ["Alice"]})
                with self.assertRaisesRegex(MailError, "not allowed"):
                    send_table_email({"to": ["person@example.com"], "subject": "Hi"}, frame, "run")
                with patch.dict(os.environ, {"CLIOSIGHT_SMTP_HOST": "smtp.example.com"}):
                    with self.assertRaisesRegex(MailError, "CLIOSIGHT_SMTP_HOST"):
                        send_table_email({"to": ["cliosight@localhost"], "subject": "Hi"}, frame, "run")
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

        self.assertEqual(sorted(path.name for path in (maildir / "cur").iterdir()),
                         ["1.M1.vm:2,S", "2.M2.vm:2,S", "3.M3.vm:2,S"])
        self.assertEqual(list((maildir / "new").iterdir()), [])
        run = self.client.get(f"/api/automation/runs/{self.runs()[0]['id']}").get_json()
        self.assertEqual((run["status"], run["started_by"]), ("succeeded", "event"), run["error"])
        self.assertEqual(run["outputs"]["email"]["recipients"], ["cliosight@localhost"])
        received = [event for event in self.client.get("/api/automation/events").get_json()["events"]
                    if event["event_type"] == "email.received"]
        self.assertEqual([(event["payload"]["from"], event["runs_queued"]) for event in received],
                         [("lead@localhost", 0), ("lead@localhost", 1), ("disabled@localhost", 0)])

        self.assertEqual(len(server.messages), 1)
        recipients, raw = server.messages[0]
        self.assertEqual(recipients, ["cliosight@localhost"])
        message = message_from_bytes(raw, policy=policy.default)
        self.assertEqual(message["Subject"], "Your Cliosight report")
        attachment = next(message.iter_attachments())
        self.assertEqual(attachment.get_filename(), "cliosight-table.csv")
        self.assertEqual(attachment.get_content().splitlines(), ["name,amount", "Alice,10", "Bob,20"])

    def test_python_client_schedules_runs_and_publishes_events(self):
        report_id = self.report()
        workflow_id = self.workflow()
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            client = CliosightClient(f"http://127.0.0.1:{server.server_port}")
            client.login("alice", "password123")
            inputs = {"report": report_id}
            daily = client.schedule_workflow("Daily", workflow_id, inputs, cron="0 9 * * *",
                                             timezone="Asia/Kolkata")
            self.assertEqual(daily["kind"], "schedule")
            with self.assertRaises(ValueError):
                client.schedule_workflow("Both", workflow_id, inputs, cron="0 9 * * *", every_seconds=60)
            with self.assertRaises(requests.HTTPError):
                client.schedule_workflow("Never", workflow_id, inputs, cron="0 0 31 2 *")
            self.assertFalse(client.pause_workflow_trigger(daily["id"])["enabled"])
            held = client.run_workflow(workflow_id, inputs)["id"]
            self.assertEqual(client.pause_automation_run(held)["status"], "paused")
            with self.assertRaises(TimeoutError):
                client.wait_for_automation_run(held, timeout=0, poll_seconds=0)
            self.assertFalse(client.disable_workflow(workflow_id)["enabled"])
            self.assertFalse(client.read_workflow_trigger(daily["id"])["workflow_enabled"])
            self.assertTrue(client.enable_workflow(workflow_id)["enabled"])
            self.assertFalse(client.read_workflow_trigger(daily["id"])["enabled"])
            self.assertEqual(client.resume_automation_run(held)["status"], "queued")
            self.assertEqual(client.stop_automation_run(held)["status"], "cancelled")
            self.assertTrue(client.resume_workflow_trigger(daily["id"])["enabled"])
            renamed = client.update_workflow_trigger(daily["id"], "Every morning", workflow_id,
                                                     daily["definition"])
            self.assertEqual(client.read_workflow_trigger(daily["id"])["name"], renamed["name"])

            client.create_workflow_trigger("On custom event", workflow_id, {
                "trigger_type": "event", "event_type": "custom.refresh", "inputs": inputs,
            })
            client.disable_workflow(workflow_id)
            self.assertEqual(client.publish_event("custom.refresh", event_id="disabled")["runs_queued"], 0)
            client.enable_workflow(workflow_id)
            self.assertEqual(client.publish_event("custom.refresh", event_id="refresh-1")["runs_queued"], 1)
            run = client.run_workflow(workflow_id, inputs)
            with self.assertRaises(TimeoutError):
                client.wait_for_automation_run(run["id"], timeout=0, poll_seconds=0)
            self.assertEqual(self.worker.pass_once(), 2)
            finished = client.wait_for_automation_run(run["id"], timeout=5)
            self.assertEqual(finished["status"], "succeeded", finished["error"])
            self.assertEqual(len(client.automation_runs(status="succeeded")), 2)
            self.assertEqual(client.automation_events(limit=1)[0]["source"], "workflow")
            queued = client.run_workflow(workflow_id, inputs)
            self.assertEqual(client.read_automation_run(queued["id"])["status"], "queued")
            self.assertEqual(client.cancel_automation_run(queued["id"])["status"], "cancelled")
            retried = client.retry_automation_run(queued["id"])
            self.assertEqual(retried["started_by"], "retry")
            self.assertEqual(client.cancel_automation_run(retried["id"])["status"], "cancelled")

            client.delete_workflow_trigger(daily["id"])
            self.assertEqual([item["name"] for item in client.workflow_triggers()], ["On custom event"])
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
