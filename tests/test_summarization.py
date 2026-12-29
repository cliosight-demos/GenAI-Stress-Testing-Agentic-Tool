import json
import os
import re
import socket
import tempfile
import threading
import time
import types
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests
from werkzeug.serving import make_server

from cliosight_app import security_settings
from cliosight_app.ai import summarization
from app import app, db, init_db
from automation_worker import Worker
from cliosight_client import CliosightClient


EXAMPLES = Path(__file__).parent.parent / "examples"


class FakeResponse:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class FakeOllama:
    """Stands in for the local Ollama server and records every prompt it is sent."""

    def __init__(self, answer=None, models=("fixture:1b",)):
        self.prompts = []
        self.used_models = []
        self.models = models
        self.digests = {}
        self.answer = answer or (lambda prompt: json.dumps({"summary": f"Summary {len(self.prompts)}"}))

    def get(self, url, **_):
        return FakeResponse({"models": [{"name": name, **({"digest": self.digests[name]}
                                                         if name in self.digests else {})}
                                        for name in self.models]})

    def post(self, url, **options):
        self.used_models.append(options["json"]["model"])
        self.prompts.append(options["json"]["system"] + options["json"]["prompt"])
        return FakeResponse({"done": True, "response": self.answer(self.prompts[-1])})

    def close(self):
        pass


class SummarizationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        app.config.update(TESTING=True, DATABASE=str(self.root / "test.sqlite3"))
        init_db()
        self.client = app.test_client()
        self.account(self.client, "alice")
        self.headers = {"X-CSRF-Token": self.token(self.client)}
        self.worker = Worker(app.config["DATABASE"], self.root / "automation", "http://localhost")
        self.model = FakeOllama()
        for context in (
            patch.dict(os.environ, {"CLIOSIGHT_OLLAMA_MODEL": "fixture:1b"}),
            # Only summarization's own HTTP calls are replaced; the Python client still uses requests.
            patch.object(summarization, "requests", types.SimpleNamespace(
                Session=lambda: self.model, ConnectionError=requests.ConnectionError,
                Timeout=requests.Timeout)),
            patch.dict(security_settings.ENDPOINT_REQUESTS_PER_MINUTE,
                       {"api_summary": 1000, "api_create_row_summary": 1000}),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.addCleanup(self.directory.cleanup)

    def token(self, client):
        return client.get("/api/session").get_json()["csrf_token"]

    def account(self, client, username):
        for path in ("/register", "/login"):
            client.post(path, data={"username": username, "password": "password123",
                                    "csrf_token": self.token(client)})
        self.assertEqual(client.get("/api/session").get_json()["username"], username)

    def report(self, columns, rows, name="Invoices"):
        response = self.client.post("/api/reports", headers=self.headers,
                                    json={"name": name, "columns": columns, "rows": rows})
        self.assertEqual(response.status_code, 201)
        return response.get_json()

    def post(self, path, body, expected):
        response = self.client.post(path, headers=self.headers, json=body)
        self.assertEqual(response.status_code, expected, response.get_json())
        return response.get_json()

    def finish(self):
        for _ in range(30):
            self.worker.pass_once()
            if not self.worker.busy:
                return
        self.fail("The worker did not finish the row summaries.")

    def test_table_summary_reads_rows_only_for_named_columns(self):
        created = self.report(["name", "amount", "region"],
                              [["Alice", "10", "north"], ["Bob", "30", "south"], ["Cara", "", "north"]])
        report_path = f"/api/reports/{created['id']}/summary"

        result = self.post(report_path, {"instructions": "Mention the total first."}, 200)
        self.assertEqual((result["summary"], result["rows"], result["rows_read"]), ("Summary 1", 3, 0))
        self.assertTrue(result["review_required"])
        self.assertEqual(result["source"], {"kind": "report", "id": created["id"], "name": "Invoices"})
        amount = result["statistics"]["columns"]["amount"]
        self.assertEqual((amount["type"], amount["sum"], amount["blank"], amount["max"]),
                         ("number", 40.0, 1, 30.0))
        self.assertEqual(result["statistics"]["columns"]["region"]["most_common"],
                         [["north", 2]])
        prompt = self.model.prompts[0]
        self.assertLess(prompt.index("Rules:"), prompt.index("Mention the total first."))
        self.assertNotIn("first_rows", prompt)
        self.assertNotIn("Bob", prompt)

        result = self.post(f"/api/datasets/{created['dataset_id']}/summary",
                           {"columns": ["name", "amount"]}, 200)
        self.assertEqual((result["rows_read"], result["columns"]), (3, ["name", "amount"]))
        self.assertIn("first_rows", self.model.prompts[1])
        self.assertIn("Bob", self.model.prompts[1])
        self.assertNotIn("south", self.model.prompts[1])

        sent = self.post("/api/tables/summary",
                         {"table": {"columns": ["city"], "rows": [["Pune"], [None]]}}, 200)
        self.assertEqual(sent["source"]["kind"], "table")

        for body in ({"columns": ["missing"]}, {"instructions": "  "}, {"model": "other"},
                     {"instructions": "x" * 1001}):
            self.post(report_path, body, 400)
        self.post("/api/tables/summary", {"table": {"columns": ["city"], "rows": []}}, 400)
        self.post("/api/tables/summary", {}, 400)
        other = app.test_client()
        self.account(other, "bob")
        denied = other.post(report_path, headers={"X-CSRF-Token": self.token(other)}, json={})
        self.assertEqual(denied.status_code, 404)

        asked = len(self.model.prompts)
        self.model.models = ("another:1b",)
        self.assertIn("not installed", self.post(report_path, {}, 503)["error"])
        self.post(f"/api/reports/{created['id']}/row-summaries", {}, 503)
        self.assertEqual(len(self.model.prompts), asked)
        self.assertEqual(self.client.get("/api/row-summaries").get_json()["requests"], [])

        with patch.dict(security_settings.ENDPOINT_REQUESTS_PER_MINUTE, {"api_summary": 1}):
            self.assertEqual(self.client.post(report_path, headers=self.headers, json={}).status_code, 429)

    def test_summary_email_api_contracts(self):
        created = self.report(["name", "amount"], [["Alice", "10"], ["Bob", "30"]])
        email = {"message_id": "<fixture@localhost>", "recipients": ["owner@localhost"],
                 "rows": 1, "attached_csv": False, "mode": "table"}
        with patch("app.send_summary_email", return_value=email) as send:
            result = self.post(
                f"/api/reports/{created['id']}/summary-email",
                {"to": ["owner@localhost"], "instructions": "Two sentences."}, 200)
        self.assertEqual(result["email"], email)
        self.assertEqual(result["source"]["name"], "Invoices")
        self.assertEqual(send.call_args.args[0]["name"], "Invoices")

        queued = self.post(
            f"/api/reports/{created['id']}/row-summaries", {"limit": 2}, 202)
        self.finish()
        with patch("app.send_summary_email", return_value={
                **email, "attached_csv": True, "mode": "rows", "rows": 2}) as send:
            emailed = self.post(
                f"/api/row-summaries/{queued['id']}/email",
                {"to": ["owner@localhost"], "preview_rows": 1}, 200)
        self.assertEqual(emailed["email"]["mode"], "rows")
        self.assertEqual(send.call_args.args[0]["summary_column"], "row_summary")

    def test_row_summaries_are_written_in_steps_and_saved(self):
        rows = [[f"row-{number}", f"note {number}", "TOPSECRET"] for number in range(1, 13)]
        rows[2] = ["", "", "TOPSECRET"]

        def answer(prompt):
            name = re.search(r'"name": "(row-\d+)"', prompt).group(1)
            return "not json" if name == "row-7" else json.dumps({"summary": f"About {name}"})

        self.model.answer = answer
        created = self.report(["name", "note", "secret"], rows)
        path = f"/api/reports/{created['id']}/row-summaries"
        queued = self.post(path, {
            "instructions": "One short sentence.", "columns": ["name", "note"],
            "summary_column": "ai_note", "save_as": {"kind": "report", "name": "With notes"},
        }, 202)
        self.assertEqual((queued["status"], queued["rows_total"], queued["rows_done"]), ("queued", 12, 0))

        self.worker.pass_once()
        partial = self.client.get(f"/api/row-summaries/{queued['id']}").get_json()
        self.assertEqual((partial["status"], partial["rows_done"]), ("running", 10))
        self.assertNotIn("rows", partial)
        self.assertTrue(self.worker.busy)
        self.finish()

        done = self.client.get(f"/api/row-summaries/{queued['id']}").get_json()
        self.assertEqual((done["status"], done["rows_done"], done["failed_rows"]), ("succeeded", 12, [7]))
        self.assertEqual(done["columns"], ["name", "note", "secret", "ai_note"])
        self.assertEqual([row[3] for row in done["rows"]][:4],
                         ["About row-1", "About row-2", "", "About row-4"])
        self.assertEqual(done["rows"][6][3], "")
        # The blank row needed no model call; the failed row was tried twice.
        self.assertEqual(len(self.model.prompts), 12)
        self.assertTrue(all("TOPSECRET" not in prompt for prompt in self.model.prompts))
        self.assertTrue(all("One short sentence." in prompt for prompt in self.model.prompts))

        saved = self.client.get(f"/api/reports/{done['saved']['id']}").get_json()
        self.assertEqual((saved["name"], saved["columns"], len(saved["rows"])),
                         ("With notes", done["columns"], 12))
        original = self.client.get(f"/api/reports/{created['id']}").get_json()
        self.assertEqual(original["columns"], ["name", "note", "secret"])

        other = app.test_client()
        self.account(other, "bob")
        self.assertEqual(other.get(f"/api/row-summaries/{queued['id']}").status_code, 404)
        self.assertEqual(other.get("/api/row-summaries").get_json()["requests"], [])

    def test_row_summary_limits_cancelling_and_recovery(self):
        big = {"columns": ["value"], "rows": [[str(number)] for number in range(101)]}
        self.assertIn("at most 100", self.post("/api/tables/row-summaries", {"table": big}, 400)["error"])
        for body in ({"limit": 0}, {"limit": 101}, {"summary_column": "VALUE"},
                     {"save_as": {"kind": "notebook", "name": "x"}},
                     {"save_as": {"kind": "dataset", "name": "a/b"}}):
            self.post("/api/tables/row-summaries", {"table": big, **body}, 400)

        first = self.post("/api/tables/row-summaries", {"table": big, "limit": 3}, 202)
        self.assertEqual(first["rows_total"], 3)
        cancel = f"/api/row-summaries/{first['id']}/cancel"
        self.assertEqual(self.post(cancel, None, 200)["status"], "cancelled")
        self.post(cancel, None, 409)
        self.assertEqual(self.worker.run_row_summaries(), False)

        # A worker process that died part-way: the request continues from its finished rows.
        second = self.post("/api/tables/row-summaries", {"table": big, "limit": 3}, 202)
        host = socket.gethostname()
        with self.worker.connect() as connection:
            self.assertEqual(summarization.claim_request(connection, f"{host}:1")["id"], second["id"])
            with connection:
                summarization.store_progress(connection, second["id"], ["Done earlier"], "fixture:1b")
                self.assertEqual(
                    summarization.requeue_interrupted(connection, host, lambda pid: False), 1)
        self.finish()
        done = self.client.get(f"/api/row-summaries/{second['id']}").get_json()
        self.assertEqual([row[1] for row in done["rows"]], ["Done earlier", "Summary 1", "Summary 2"])

        for _ in range(summarization.MAX_ACTIVE_REQUESTS):
            self.post("/api/tables/row-summaries", {"table": big, "limit": 1}, 202)
        self.post("/api/tables/row-summaries", {"table": big, "limit": 1}, 429)

    def test_row_summary_keeps_its_model_across_batches_and_recovery(self):
        self.model.models = ("fixture:1b", "replacement:1b")
        table = {"columns": ["value"], "rows": [[str(number)] for number in range(12)]}
        queued = self.post("/api/tables/row-summaries", {"table": table}, 202)
        self.assertTrue(self.worker.run_row_summaries())
        self.assertEqual(len(self.model.used_models), 10)
        with patch.dict(os.environ, {"CLIOSIGHT_OLLAMA_MODEL": "replacement:1b"}):
            with self.worker.connect() as connection, connection:
                self.assertEqual(summarization.requeue_interrupted(
                    connection, self.worker.host, lambda pid: False), 1)
            self.finish()
        done = self.client.get(f"/api/row-summaries/{queued['id']}").get_json()
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["model"], "fixture:1b")
        self.assertEqual(self.model.used_models, ["fixture:1b"] * 12)

    def test_row_summary_fails_instead_of_switching_if_pinned_model_disappears(self):
        table = {"columns": ["value"], "rows": [[str(number)] for number in range(12)]}
        queued = self.post("/api/tables/row-summaries", {"table": table}, 202)
        self.assertTrue(self.worker.run_row_summaries())
        self.model.models = ("replacement:1b",)
        with patch.dict(os.environ, {"CLIOSIGHT_OLLAMA_MODEL": "replacement:1b"}):
            self.finish()
        done = self.client.get(f"/api/row-summaries/{queued['id']}").get_json()
        self.assertEqual(done["status"], "failed")
        self.assertIn("fixture:1b", done["error"])
        self.assertEqual(self.model.used_models, ["fixture:1b"] * 10)

    def test_python_client_summarizes_reports_datasets_and_dataframes(self):
        created = self.report(["name", "amount"], [["Alice", "10"], ["Bob", "30"], ["Cara", "50"]])
        self.client.post(f"/reports/{created['id']}/share", data={"csrf_token": self.token(self.client)})
        with app.app_context():
            token = db().execute("SELECT share_token FROM reports WHERE id = ?",
                                 (created["id"],)).fetchone()[0]
        server = make_server("127.0.0.1", 0, app, threaded=True)
        stop = threading.Event()

        def work():
            while not stop.is_set():
                self.worker.pass_once()
                time.sleep(0.02)

        threads = [threading.Thread(target=server.serve_forever), threading.Thread(target=work)]
        for thread in threads:
            thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            client = CliosightClient(base)
            client.login("alice", "password123")

            summary = client.summarize_report(created["url"].replace("http://localhost", base),
                                              instructions="Two sentences.")
            self.assertEqual((summary["source"]["kind"], summary["rows"]), ("report", 3))
            shared = client.summarize_report(f"{base}/public/reports/{token}", columns=["name"])
            self.assertEqual((shared["source"]["kind"], shared["rows_read"]), ("table", 3))
            self.assertEqual(client.summarize_dataset(created["dataset_id"])["rows"], 3)
            frame = pd.DataFrame({"city": ["Pune", "Delhi"], "sales": [5, 7]})
            self.assertEqual(client.summarize_table(frame)["statistics"]["columns"]["sales"]["sum"], 12.0)

            notes = client.summarize_dataset_rows(created["dataset_id"], limit=2, poll_seconds=0.05)
            self.assertEqual(notes.columns.tolist(), ["name", "amount", "row_summary"])
            self.assertEqual((len(notes), notes.attrs["failed_rows"], notes.attrs["saved"]), (2, [], None))
            self.assertTrue(notes["row_summary"].str.startswith("Summary").all())
            saved = client.summarize_table_rows(
                frame, instructions="One line.", summary_column="note",
                save_as={"kind": "dataset", "name": "City notes"}, poll_seconds=0.05)
            self.assertEqual(client.read_dataset(saved.attrs["saved"]["id"]).columns.tolist(),
                             ["city", "sales", "note"])
            self.assertEqual(len(client.row_summary_requests()), 2)
            request = client.read_row_summary(saved.attrs["request_id"])
            self.assertEqual(client.row_summary_frame(request).to_dict("records"),
                             saved.to_dict("records"))

            email = {"message_id": "<fixture@localhost>", "recipients": ["owner@localhost"],
                     "rows": 1, "attached_csv": False, "mode": "table"}
            with patch("app.send_summary_email", return_value=email) as send:
                recipients = ["owner@localhost"]
                self.assertEqual(client.email_report_summary(created["id"], recipients)["email"], email)
                self.assertEqual(client.email_dataset_summary(created["dataset_id"], recipients)["email"], email)
                self.assertEqual(client.email_table_summary(frame, recipients)["email"], email)
                self.assertEqual(client.email_row_summary(request["id"], recipients)["email"], email)
                self.assertEqual(client.email_report_rows(
                    created["id"], recipients, limit=1, poll_seconds=0.05)["email"], email)
                self.assertEqual(send.call_count, 5)

            self.model.answer = lambda prompt: (
                "not json" if "Alice" in prompt else json.dumps({"summary": "Fine"}))
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                partial = client.summarize_report_rows(created["id"], poll_seconds=0.05)
            self.assertEqual(partial["row_summary"].tolist(), ["", "Fine", "Fine"])
            self.assertTrue(any("row(s) [1]" in str(item.message) for item in caught))

            self.model.answer = lambda prompt: "not json"
            with self.assertRaisesRegex(RuntimeError, "no usable summary"):
                client.summarize_report_rows(created["id"], poll_seconds=0.05)
            stop.set()
            threads[1].join()
            waiting = client.summarize_report_rows(created["id"], wait=False)
            self.assertEqual(client.cancel_row_summary(waiting["id"])["status"], "cancelled")
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                client.wait_for_row_summary(waiting["id"])
        finally:
            stop.set()
            server.shutdown()
            for thread in threads:
                thread.join()
            server.server_close()

    def test_workflow_steps_summarize_a_report_and_its_rows(self):
        created = self.report(["name", "amount"], [["Alice", "10"], ["Bob", "30"]])
        config = json.loads((EXAMPLES / "summarize_report_workflow.json").read_text())
        workflow = self.post("/api/automation/configs",
                             {"kind": "workflow", "name": "Summaries", "config": config}, 201)
        run = self.post(f"/api/automation/workflows/{workflow['id']}/runs",
                        {"inputs": {"report": created["id"]}}, 202)
        self.assertEqual(self.worker.pass_once(), 1)

        finished = self.client.get(f"/api/automation/runs/{run['id']}").get_json()
        self.assertEqual(finished["status"], "succeeded", finished["error"])
        outputs = finished["outputs"]
        self.assertEqual((outputs["summary"]["rows"], outputs["summary"]["review_required"]), (2, True))
        with_notes = self.client.get(f"/api/reports/{outputs['rows_report']['id']}").get_json()
        self.assertEqual(with_notes["columns"], ["name", "amount", "ai_note"])
        self.assertTrue(all(row[2].startswith("Summary") for row in with_notes["rows"]))
        overview = self.client.get(f"/api/reports/{outputs['summary_report']['id']}").get_json()
        self.assertEqual(overview["columns"][0], "summary")
        self.assertTrue(any("Mention the amount first." in prompt for prompt in self.model.prompts))

    def test_workflow_can_email_a_report_summary(self):
        created = self.report(["name", "amount"], [["Alice", "10"], ["Bob", "30"]])
        config = json.loads((EXAMPLES / "email_summary_workflow.json").read_text())
        workflow = self.post("/api/automation/configs",
                             {"kind": "workflow", "name": "Email summary", "config": config}, 201)
        run = self.post(f"/api/automation/workflows/{workflow['id']}/runs",
                        {"inputs": {"report": created["id"]}}, 202)
        delivery = {"message_id": "<fixture@localhost>", "recipients": ["owner@localhost"],
                    "rows": 1, "attached_csv": False, "mode": "table"}
        with patch("automation_jobs.send_summary_email", return_value=delivery) as send:
            self.assertEqual(self.worker.pass_once(), 1)
        finished = self.client.get(f"/api/automation/runs/{run['id']}").get_json()
        self.assertEqual(finished["status"], "succeeded", finished["error"])
        self.assertEqual(finished["outputs"]["email"], delivery)
        self.assertEqual(send.call_args.args[0]["name"], "Monthly report")


if __name__ == "__main__":
    unittest.main()
