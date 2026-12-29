"""Client for this prototype's local API, not the production Cliosight API."""

import csv
import hashlib
import hmac
import io
import math
import numbers
import re
import time
import warnings
from urllib.parse import urlsplit

import pandas as pd
import requests


class CliosightClient:
    def __init__(self, base_url="http://127.0.0.1:5000", session=None):
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()

    def _request(self, method, path, **kwargs):
        timeout = kwargs.pop("timeout", 30)
        response = self.session.request(method, self.base_url + path, timeout=timeout, **kwargs)
        if not response.ok:
            try:
                body = response.json()
            except ValueError:
                response.raise_for_status()
            if isinstance(body, dict) and isinstance(body.get("error"), str):
                raise requests.HTTPError(f"{response.status_code}: {body['error']}", response=response)
        response.raise_for_status()
        return response

    def login(self, username, password):
        self.session.cookies.clear()
        token = self._request("GET", "/api/session").json()["csrf_token"]
        self._request("POST", "/login", data={
            "username": username, "password": password, "csrf_token": token,
        })
        if self._request("GET", "/api/session").json()["username"] != username.strip():
            raise ValueError("Invalid username or password.")

    def session_info(self):
        return self._request("GET", "/api/session").json()

    def get_model_config(self):
        """Read the server-wide AI model settings as the server administrator."""
        return self._request("GET", "/api/ai/model-config").json()

    def get_model_discovery(self):
        """Read model-catalog discovery status as the server administrator."""
        return self._request("GET", "/api/ai/model-discovery").json()

    def set_model_config(self, primary_model, reviewer_model, automation_model):
        """Replace the server-wide local AI model settings."""
        return self._write("PUT", "/api/ai/model-config", {
            "provider": "ollama", "primary_model": primary_model,
            "reviewer_model": reviewer_model, "automation_model": automation_model,
        }).json()

    def ask_agent(self, goal, *, max_tools=1, request_id=None):
        """Ask the local read-only agent; its response requires review."""
        payload = {"goal": goal}
        if max_tools != 1 or type(max_tools) is not int:
            payload["max_tools"] = max_tools
        if request_id is not None:
            payload["request_id"] = request_id
        return self._write("POST", "/api/agent/query", payload, timeout=750).json()

    def cancel_agent_query(self, request_id):
        """Request cooperative cancellation of an active agent query."""
        return self._write("POST", f"/api/agent/query/{request_id}/cancel").json()

    def propose_agent_report(self, request_id, name, answer):
        """Create a reviewable report proposal from an approved agent answer."""
        return self._write("POST", "/api/agent/proposals", {
            "request_id": request_id, "name": name, "answer": answer,
        }).json()

    def get_agent_proposal(self, proposal_id):
        return self._request("GET", f"/api/agent/proposals/{proposal_id}").json()

    def approve_agent_proposal(self, proposal_id, confirmation):
        return self._write("POST", f"/api/agent/proposals/{proposal_id}/approve",
                           {"confirmation": confirmation}).json()

    def reject_agent_proposal(self, proposal_id):
        return self._write("POST", f"/api/agent/proposals/{proposal_id}/reject").json()

    def check_integrity(self, checks):
        """Run the selected read-only checks for the authenticated account."""
        return self._write("POST", "/api/integrity-check", {"checks": checks}, timeout=300).json()

    def create_account_backup(self):
        """Create and verify a private, account-database-scoped backup artifact."""
        return self._write("POST", "/api/account-backups", {}, timeout=300).json()

    def account_backups(self):
        """List this account's private backup artifacts and verification summaries."""
        return self._request("GET", "/api/account-backups").json()["backups"]

    def read_account_backup(self, backup_id):
        return self._request(
            "GET", f"/api/account-backups/{self._backup_id(backup_id)}"
        ).json()

    def download_account_backup(self, backup_id):
        """Return verified backup ZIP bytes without writing to local storage."""
        return self._request(
            "GET", f"/api/account-backups/{self._backup_id(backup_id)}/download",
            timeout=300,
        ).content

    def verify_account_backup(self, backup_id):
        """Re-verify this account's stored artifact, including its server-side MAC."""
        return self._write(
            "POST", f"/api/account-backups/{self._backup_id(backup_id)}/verify", {},
            timeout=300,
        ).json()

    @staticmethod
    def _backup_id(backup_id):
        value = str(backup_id)
        if not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("Invalid account backup ID.")
        return value

    def datasets(self):
        return self._request("GET", "/api/datasets").json()["datasets"]

    def list_notebooks(self):
        return self._request("GET", "/api/notebooks").json()["notebooks"]

    def _save_notebook(self, method, path, filename):
        token = self.session_info()["csrf_token"]
        with open(filename, "rb") as file:
            return self._request(method, path, headers={"X-CSRF-Token": token},
                                 files={"file": file}).json()

    def upload_notebook(self, path):
        """Store a private source-only .ipynb copy and return its metadata."""
        return self._save_notebook("POST", "/api/notebooks", path)

    def replace_notebook(self, notebook_id, path):
        return self._save_notebook("PUT", f"/api/notebooks/{int(notebook_id)}", path)

    def read_notebook(self, notebook_id):
        return self._request("GET", f"/api/notebooks/{int(notebook_id)}").json()

    def verify_notebook(self, notebook_id):
        """Check saved Python cells' syntax without running them."""
        return self._write("POST", f"/api/notebooks/{int(notebook_id)}/verify").json()

    def download_notebook(self, notebook_id):
        """Return the stored .ipynb bytes without writing to the local filesystem."""
        return self._request("GET", f"/api/notebooks/{int(notebook_id)}/download").content

    def delete_notebook(self, notebook_id):
        self._write("DELETE", f"/api/notebooks/{int(notebook_id)}")

    def read_dataset(self, dataset_id):
        data = self._request("GET", f"/api/datasets/{int(dataset_id)}").json()
        return pd.DataFrame(data["rows"], columns=data["columns"])

    def upload_csv(self, path, database_id="sqlite"):
        token = self._request("GET", "/api/session").json()["csrf_token"]
        with open(path, "rb") as file:
            response = self._request("POST", "/api/datasets",
                                     headers={"X-CSRF-Token": token},
                                     data={"database_id": database_id},
                                     files={"file": file})
        return response.json()["id"]

    def create_dataset(self, name, frame, database_id="sqlite"):
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 180:
            raise ValueError("Dataset name must be a non-empty string of at most 180 characters.")
        if any(character in name for character in ("/", "\\", "\x00")):
            raise ValueError("Dataset name cannot contain path separators or NUL.")
        payload = self._frame_data(frame)
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(payload["columns"])
        writer.writerows(payload["rows"])
        content = output.getvalue().encode("utf-8")
        if len(content) > 5 * 1024 * 1024:
            raise ValueError("Dataset exceeds the 5 MB CSV limit.")
        filename = name.strip()
        if not filename.lower().endswith(".csv"):
            filename += ".csv"
        token = self._request("GET", "/api/session").json()["csrf_token"]
        response = self._request(
            "POST", "/api/datasets", headers={"X-CSRF-Token": token},
            data={"database_id": database_id},
            files={"file": (filename, io.BytesIO(content), "text/csv")},
        )
        return response.json()["id"]

    def _write(self, method, path, data=None, timeout=30):
        token = self._request("GET", "/api/session").json()["csrf_token"]
        return self._request(method, path, headers={"X-CSRF-Token": token}, json=data,
                             timeout=timeout)

    @staticmethod
    def _frame_data(frame):
        if not isinstance(frame, pd.DataFrame):
            raise TypeError("Expected a pandas DataFrame.")
        if not all(isinstance(column, str) for column in frame.columns):
            raise ValueError("DataFrame column names must be strings.")
        rows = []
        for values in frame.itertuples(index=False, name=None):
            row = []
            for value in values:
                if not pd.api.types.is_scalar(value) or isinstance(value, bytes):
                    raise ValueError("DataFrame values must be non-binary scalars.")
                if pd.isna(value):
                    row.append(None)
                elif (isinstance(value, numbers.Real) and not isinstance(value, numbers.Integral)
                      and not math.isfinite(value)):
                    raise ValueError("DataFrame numbers must be finite.")
                else:
                    row.append(str(value))
            rows.append(row)
        return {"columns": list(frame.columns), "rows": rows}

    def write_dataset(self, dataset_id, frame, mode="replace"):
        data = self._frame_data(frame)
        data["mode"] = mode
        return self._write("PUT", f"/api/datasets/{int(dataset_id)}", data).json()

    def prepare_dataset(self, dataset_id, name, options=None):
        return self._write("POST", f"/api/datasets/{int(dataset_id)}/prepare",
                           {"name": name, "options": options if options is not None else {}}).json()

    def prepare_ml_datasets(self, dataset_id, name, options=None):
        return self._write("POST", f"/api/datasets/{int(dataset_id)}/ml-prepare",
                           {"name": name, "options": options if options is not None else {}}).json()

    def train_classifier(self, dataset_id, target_column, feature_columns):
        return self._write("POST", "/api/ml/jobs", {
            "operation": "train_classifier", "dataset_id": dataset_id,
            "target_column": target_column, "feature_columns": feature_columns,
        }).json()

    def train_regressor(self, dataset_id, target_column, feature_columns):
        return self._write("POST", "/api/ml/jobs", {
            "operation": "train_regressor", "dataset_id": dataset_id,
            "target_column": target_column, "feature_columns": feature_columns,
        }).json()

    def predict(self, model_id, dataset_id):
        return self._write("POST", "/api/ml/jobs", {
            "operation": "predict", "model_id": model_id, "dataset_id": dataset_id,
        }).json()

    def evaluate_model(self, model_id, dataset_id, target_column):
        return self._write("POST", "/api/ml/jobs", {
            "operation": "evaluate", "model_id": model_id, "dataset_id": dataset_id,
            "target_column": target_column,
        }).json()

    def cluster(self, dataset_id, feature_columns, n_clusters):
        return self._write("POST", "/api/ml/jobs", {
            "operation": "cluster", "dataset_id": dataset_id,
            "feature_columns": feature_columns, "n_clusters": n_clusters,
        }).json()

    def read_ml_job(self, job_id):
        return self._request("GET", f"/api/ml/jobs/{int(job_id)}").json()

    def wait_for_ml_job(self, job_id, timeout=300, poll_seconds=2):
        deadline = time.monotonic() + timeout
        while True:
            job = self.read_ml_job(job_id)
            if job["status"] == "succeeded":
                return job
            if job["status"] == "failed":
                raise RuntimeError(f"Machine-learning job {job_id} failed: {job['error']}")
            if job["status"] not in ("queued", "running"):
                raise RuntimeError(f"Machine-learning job {job_id} has an unexpected status.")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Machine-learning job {job_id} is still {job['status']}.")
            time.sleep(poll_seconds)

    def ml_models(self):
        return self._request("GET", "/api/ml/models").json()["models"]

    def delete_ml_model(self, model_id):
        self._write("DELETE", f"/api/ml/models/{int(model_id)}")

    def reports(self):
        return self._request("GET", "/api/reports").json()["reports"]

    def create_report(self, name, frame, database_id="sqlite"):
        data = self._frame_data(frame)
        data.update(name=name, database_id=database_id)
        return self._write("POST", "/api/reports", data).json()

    def _report_api_path(self, report, allow_public=True):
        if isinstance(report, int) and not isinstance(report, bool):
            path = f"/reports/{report}"
        elif isinstance(report, str):
            if report.isdecimal():
                path = f"/reports/{report}"
            else:
                parsed = urlsplit(report)
                base = urlsplit(self.base_url)
                if not parsed.scheme or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError("Provide a full report URL or report ID.")
                default_ports = {"http": 80, "https": 443}
                if (parsed.scheme.lower(), parsed.hostname, parsed.port or default_ports.get(parsed.scheme)) != (
                    base.scheme.lower(), base.hostname, base.port or default_ports.get(base.scheme)
                ):
                    raise ValueError("The report URL must belong to this client’s server.")
                if parsed.query or parsed.fragment:
                    raise ValueError("Report URLs cannot include a query string or fragment.")
                path = parsed.path
        else:
            raise TypeError("Report must be an ID or a report URL.")
        if re.fullmatch(r"/reports/[0-9]+", path):
            return "/api" + path
        if allow_public and re.fullmatch(r"/public/reports/[A-Za-z0-9_-]+", path):
            return "/api" + path
        raise ValueError("Not a supported report URL.")

    def read_report(self, report):
        data = self._request("GET", self._report_api_path(report)).json()
        return pd.DataFrame(data["rows"], columns=data["columns"])

    def append_report(self, report, frame):
        path = self._report_api_path(report, allow_public=False)
        return self._write("POST", f"{path}/rows", self._frame_data(frame)).json()

    def delete_report(self, report):
        self._write("DELETE", self._report_api_path(report, allow_public=False))

    def automation_configs(self, kind=None):
        if kind is not None and kind not in ("trigger", "job", "workflow"):
            raise ValueError("kind must be trigger, job, or workflow.")
        params = {"kind": kind} if kind is not None else {}
        return self._request("GET", "/api/automation/configs", params=params).json()["configs"]

    def read_automation_config(self, config_id):
        return self._request(
            "GET", f"/api/automation/configs/{int(config_id)}"
        ).json()

    def generate_automation_draft(self, kind, prompt):
        if kind not in ("trigger", "job", "workflow"):
            raise ValueError("kind must be trigger, job, or workflow.")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000:
            raise ValueError("Describe the config in 1-2,000 characters.")
        return self._write(
            "POST", "/api/automation/drafts", {"kind": kind, "prompt": prompt}
        ).json()

    def create_automation_config(self, kind, name, config):
        return self._write(
            "POST",
            "/api/automation/configs",
            {"kind": kind, "name": name, "config": config},
        ).json()

    def update_automation_config(self, config_id, kind, name, config):
        return self._write(
            "PUT",
            f"/api/automation/configs/{int(config_id)}",
            {"kind": kind, "name": name, "config": config},
        ).json()

    def delete_automation_config(self, config_id):
        self._write("DELETE", f"/api/automation/configs/{int(config_id)}")

    def disable_workflow(self, config_id):
        return self._write(
            "POST", f"/api/automation/configs/{int(config_id)}/disable").json()

    def enable_workflow(self, config_id):
        return self._write(
            "POST", f"/api/automation/configs/{int(config_id)}/enable").json()

    # --- Running workflows: triggers, schedules, events and run history ---

    def workflow_triggers(self):
        return self._request("GET", "/api/automation/triggers").json()["triggers"]

    def read_workflow_trigger(self, trigger_id):
        return self._request("GET", f"/api/automation/triggers/{int(trigger_id)}").json()

    def create_workflow_trigger(self, name, workflow_config_id, definition):
        """Save a schedule, event, or webhook trigger for a saved workflow.

        A webhook trigger's response includes "webhook_secret" once; store it.
        """
        return self._write("POST", "/api/automation/triggers", {
            "name": name, "workflow_config_id": workflow_config_id, "definition": definition,
        }).json()

    def update_workflow_trigger(self, trigger_id, name, workflow_config_id, definition):
        return self._write("PUT", f"/api/automation/triggers/{int(trigger_id)}", {
            "name": name, "workflow_config_id": workflow_config_id, "definition": definition,
        }).json()

    def pause_workflow_trigger(self, trigger_id):
        return self._write("POST", f"/api/automation/triggers/{int(trigger_id)}/pause").json()

    def resume_workflow_trigger(self, trigger_id):
        return self._write("POST", f"/api/automation/triggers/{int(trigger_id)}/resume").json()

    def delete_workflow_trigger(self, trigger_id):
        self._write("DELETE", f"/api/automation/triggers/{int(trigger_id)}")

    def schedule_workflow(self, name, workflow_config_id, inputs=None, cron=None,
                          timezone="UTC", every_seconds=None, run_at=None):
        """Schedule a workflow. Give exactly one of cron, every_seconds, or run_at.

        cron uses five fields (minute hour day-of-month month day-of-week) in the
        named timezone; run_at is an ISO 8601 time with an offset.
        """
        if sum(value is not None for value in (cron, every_seconds, run_at)) != 1:
            raise ValueError("Give exactly one of cron, every_seconds, or run_at.")
        if cron is not None:
            schedule = {"type": "cron", "expression": cron, "timezone": timezone}
        elif every_seconds is not None:
            schedule = {"type": "interval", "every_seconds": every_seconds}
        else:
            schedule = {"type": "one_time", "run_at": run_at}
        return self.create_workflow_trigger(name, workflow_config_id, {
            "trigger_type": "schedule", "schedule": schedule, "inputs": inputs or {},
        })

    def run_workflow(self, workflow_config_id, inputs=None, request_key=None):
        """Queue a saved workflow to run now. The background worker executes it.

        Reusing a request_key returns the original run instead of starting another.
        """
        data = {"inputs": inputs or {}}
        if request_key is not None:
            data["request_key"] = request_key
        return self._write(
            "POST", f"/api/automation/workflows/{int(workflow_config_id)}/runs", data
        ).json()

    def automation_runs(self, status=None, limit=50):
        params = {"limit": int(limit)}
        if status is not None:
            params["status"] = status
        return self._request("GET", "/api/automation/runs", params=params).json()["runs"]

    def read_automation_run(self, run_id):
        return self._request("GET", f"/api/automation/runs/{int(run_id)}").json()

    def approve_genai_cases(self, run_id, step, fingerprint, *, confirmed=False):
        """Approve displayed cases after actual human review; resume separately."""
        return self._write("POST", f"/api/automation/runs/{int(run_id)}/genai-approve", {
            "step": step, "fingerprint": fingerprint, "confirmed": confirmed,
        }).json()

    def wait_for_automation_run(self, run_id, timeout=300, poll_seconds=2):
        """Poll until a run finishes; returns its details, including steps and outputs."""
        deadline = time.monotonic() + timeout
        while True:
            run = self.read_automation_run(run_id)
            if run["status"] not in ("queued", "running", "pausing", "paused", "stopping"):
                return run
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Run {run_id} is still {run['status']} after {timeout} seconds.")
            time.sleep(poll_seconds)

    def cancel_automation_run(self, run_id):
        return self._write("POST", f"/api/automation/runs/{int(run_id)}/cancel").json()

    def pause_automation_run(self, run_id):
        return self._write("POST", f"/api/automation/runs/{int(run_id)}/pause").json()

    def resume_automation_run(self, run_id):
        return self._write("POST", f"/api/automation/runs/{int(run_id)}/resume").json()

    def stop_automation_run(self, run_id):
        return self._write("POST", f"/api/automation/runs/{int(run_id)}/stop").json()

    def retry_automation_run(self, run_id):
        return self._write("POST", f"/api/automation/runs/{int(run_id)}/retry").json()

    def automation_events(self, limit=50):
        return self._request(
            "GET", "/api/automation/events", params={"limit": int(limit)}
        ).json()["events"]

    def publish_event(self, event_type, payload=None, event_id=None):
        """Publish a custom event (custom.<name>) to start matching event triggers.

        An event_id makes a repeated publish safe: it is recorded only once.
        """
        data = {"event_type": event_type, "payload": payload or {}}
        if event_id is not None:
            data["event_id"] = event_id
        return self._write("POST", "/api/automation/events", data).json()

    @staticmethod
    def webhook_headers(secret, body, event_id, timestamp=None):
        """Headers an external system must send with a webhook request body (bytes)."""
        if not isinstance(body, bytes):
            raise TypeError("body must be the exact request bytes.")
        stamp = str(int(time.time() if timestamp is None else timestamp))
        digest = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256)
        return {
            "Content-Type": "application/json",
            "X-Cliosight-Timestamp": stamp,
            "X-Cliosight-Event-Id": event_id,
            "X-Cliosight-Signature": "sha256=" + digest.hexdigest(),
        }

    # --- AI summaries, written by the local model on the Cliosight server ---

    @staticmethod
    def _summary_body(table=None, **options):
        body = {name: value for name, value in options.items() if value is not None}
        if table is not None:
            body["table"] = table
        return body

    def _summary_target(self, report):
        """API path for a private report, or the report's rows when it is a public link."""
        path = self._report_api_path(report)
        if path.startswith("/api/public/"):
            return "/api/tables", self._frame_data(self.read_report(report))
        return path, None

    def summarize_report(self, report, instructions=None, columns=None, timeout=300):
        """One AI summary of a whole report (report ID or report URL).

        instructions says in plain words how to summarize. The model sees
        statistics for every row; name columns to let it also read the first
        50 rows of those columns. Returns a dictionary with "summary",
        "statistics" and "review_required".
        """
        path, table = self._summary_target(report)
        body = self._summary_body(table, instructions=instructions, columns=columns)
        return self._write("POST", path + "/summary", body, timeout=timeout).json()

    def summarize_dataset(self, dataset_id, instructions=None, columns=None, timeout=300):
        """One AI summary of a whole dataset. See summarize_report."""
        body = self._summary_body(instructions=instructions, columns=columns)
        return self._write("POST", f"/api/datasets/{int(dataset_id)}/summary", body,
                           timeout=timeout).json()

    def summarize_table(self, frame, instructions=None, columns=None, timeout=300):
        """One AI summary of a DataFrame from your own code. See summarize_report."""
        body = self._summary_body(self._frame_data(frame), instructions=instructions,
                                  columns=columns)
        return self._write("POST", "/api/tables/summary", body, timeout=timeout).json()

    def email_report_summary(self, report, recipients, instructions=None, columns=None,
                             subject=None, timeout=300):
        """Summarize a report locally and email its readable result."""
        path, table = self._summary_target(report)
        body = self._summary_body(
            table, instructions=instructions, columns=columns, to=recipients, subject=subject)
        return self._write("POST", path + "/summary-email", body, timeout=timeout).json()

    def email_dataset_summary(self, dataset_id, recipients, instructions=None, columns=None,
                              subject=None, timeout=300):
        """Summarize a dataset locally and email its readable result."""
        body = self._summary_body(
            instructions=instructions, columns=columns, to=recipients, subject=subject)
        return self._write("POST", f"/api/datasets/{int(dataset_id)}/summary-email",
                           body, timeout=timeout).json()

    def email_table_summary(self, frame, recipients, instructions=None, columns=None,
                            subject=None, timeout=300):
        """Summarize a DataFrame locally and email its readable result."""
        body = self._summary_body(
            self._frame_data(frame), instructions=instructions, columns=columns,
            to=recipients, subject=subject)
        return self._write("POST", "/api/tables/summary-email", body, timeout=timeout).json()

    def _row_summaries(self, path, table, wait, timeout, poll_seconds, **options):
        body = self._summary_body(table, **options)
        request = self._write("POST", path + "/row-summaries", body).json()
        if not wait:
            return request
        return self.row_summary_frame(
            self.wait_for_row_summary(request["id"], timeout, poll_seconds))

    def summarize_report_rows(self, report, instructions=None, columns=None,
                              summary_column=None, limit=None, save_as=None,
                              wait=True, timeout=1800, poll_seconds=3):
        """An AI summary for each row of a report (report ID or report URL).

        Returns the rows as a DataFrame with one extra column of summaries
        (named "row_summary" unless summary_column is given). At most 100 rows
        per call; use limit to summarize only the first rows. save_as, for
        example {"kind": "report", "name": "Invoices with notes"}, also saves
        the result as a new report or dataset. The background worker writes the
        summaries; with wait=False the queued request is returned instead.
        """
        path, table = self._summary_target(report)
        return self._row_summaries(
            path, table, wait, timeout, poll_seconds, instructions=instructions,
            columns=columns, summary_column=summary_column, limit=limit, save_as=save_as)

    def summarize_dataset_rows(self, dataset_id, instructions=None, columns=None,
                               summary_column=None, limit=None, save_as=None,
                               wait=True, timeout=1800, poll_seconds=3):
        """An AI summary for each row of a dataset. See summarize_report_rows."""
        return self._row_summaries(
            f"/api/datasets/{int(dataset_id)}", None, wait, timeout, poll_seconds,
            instructions=instructions, columns=columns, summary_column=summary_column,
            limit=limit, save_as=save_as)

    def summarize_table_rows(self, frame, instructions=None, columns=None,
                             summary_column=None, limit=None, save_as=None,
                             wait=True, timeout=1800, poll_seconds=3):
        """An AI summary for each row of a DataFrame from your own code.

        See summarize_report_rows.
        """
        return self._row_summaries(
            "/api/tables", self._frame_data(frame), wait, timeout, poll_seconds,
            instructions=instructions, columns=columns, summary_column=summary_column,
            limit=limit, save_as=save_as)

    def row_summary_requests(self, limit=50):
        return self._request(
            "GET", "/api/row-summaries", params={"limit": int(limit)}
        ).json()["requests"]

    def read_row_summary(self, request_id):
        """Status and progress of a row-summary request; its rows once it has finished."""
        return self._request("GET", f"/api/row-summaries/{int(request_id)}").json()

    def cancel_row_summary(self, request_id):
        return self._write("POST", f"/api/row-summaries/{int(request_id)}/cancel").json()

    def wait_for_row_summary(self, request_id, timeout=1800, poll_seconds=3):
        """Poll until a row-summary request finishes; raises if it failed or was cancelled."""
        deadline = time.monotonic() + timeout
        while True:
            request = self.read_row_summary(request_id)
            if request["status"] == "succeeded":
                return request
            if request["status"] in ("failed", "cancelled"):
                raise RuntimeError(
                    f"Row summary request {request_id} {request['status']}: "
                    f"{request['error'] or 'no summaries were written'}")
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Row summary request {request_id} is still {request['status']} after "
                    f"{timeout} seconds ({request['rows_done']} of {request['rows_total']} rows).")
            time.sleep(poll_seconds)

    def email_row_summary(self, request_id, recipients, subject=None, preview_rows=5):
        """Email a finished row-summary request with a preview and CSV attachment."""
        body = {"to": recipients, "preview_rows": preview_rows}
        if subject is not None:
            body["subject"] = subject
        return self._write("POST", f"/api/row-summaries/{int(request_id)}/email", body).json()

    def email_report_rows(self, report, recipients, instructions=None, columns=None,
                          summary_column=None, limit=None, subject=None, preview_rows=5,
                          timeout=1800, poll_seconds=3):
        """Summarize report rows, wait for completion, and email the full result."""
        request = self.summarize_report_rows(
            report, instructions=instructions, columns=columns,
            summary_column=summary_column, limit=limit, wait=False)
        self.wait_for_row_summary(request["id"], timeout, poll_seconds)
        return self.email_row_summary(
            request["id"], recipients, subject=subject, preview_rows=preview_rows)

    @staticmethod
    def row_summary_frame(request):
        """Turn a finished row-summary request into a DataFrame.

        frame.attrs holds "request_id", "model", "failed_rows" and "saved".
        """
        frame = pd.DataFrame(request["rows"], columns=request["columns"])
        frame.attrs.update(request_id=request["id"], model=request["model"],
                           failed_rows=request["failed_rows"], saved=request["saved"])
        if request["failed_rows"]:
            warnings.warn(
                f"The model could not summarize row(s) {request['failed_rows']}; "
                "their summary is empty.", stacklevel=2)
        return frame
