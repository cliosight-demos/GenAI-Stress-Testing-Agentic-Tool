"""Background worker for the automation queue.

Run it beside the web app:

    python automation_worker.py

It starts due schedules, turns new local mail into events, runs queued
workflows, and writes queued AI row summaries. One workflow never runs twice at
the same time: later runs wait in the queue. Start more workers to run
different workflows in parallel.
"""

import argparse
import json
import logging
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

import pandas as pd
import requests

from cliosight_app.automation import automation_events as events
from cliosight_app.automation import automation_mail
from cliosight_app.data import ml_storage
from cliosight_app.ai import summarization
from cliosight_app.ai import role_review_queue
from cliosight_app.ai import ai_model_config
from cliosight_app.ai import role_selection
from app import INSTANCE, app, init_db
from automation import WorkflowFailed, WorkflowPaused, WorkflowRunner
from cliosight_client import CliosightClient


LOGGER = logging.getLogger("cliosight.worker")
# Row summaries are written a few rows at a time, so due workflows are not kept waiting.
SUMMARY_ROWS_PER_PASS = 10
MODEL_DISCOVERY_CHECK_SECONDS = 300
RETIREMENT_CHECK_SECONDS = 300
ROLE_REVIEW_CHECK_SECONDS = 30
ROLE_CAPTURE_CHECK_SECONDS = 30
GENAI_DIR = Path(__file__).resolve().parent / "integrations" / "genai-stress-testing"


class _Response:
    def __init__(self, response):
        self._response = response
        self.status_code = response.status_code

    def json(self):
        value = self._response.get_json(silent=True)
        if value is None:
            raise ValueError("The app did not return JSON.")
        return value


class AccountClient(CliosightClient):
    """Calls the app in-process as one account, so the worker needs no password.

    Requests carry a marker that only in-process calls can set. The app uses it
    to label data changes made by a workflow, which stops trigger loops.
    """

    def __init__(self, flask_app, user_id: int, username: str, base_url: str, run_id: int):
        self.automation_run_id = run_id
        self.base_url = base_url.rstrip("/")
        self._http = flask_app.test_client()
        with self._http.session_transaction(base_url=self.base_url) as state:
            state["user_id"] = user_id
            state["username"] = username
        self._environ = {"cliosight.workflow_run": str(run_id)}

    def _request(self, method, path, **kwargs):
        options = {name: kwargs[name] for name in ("headers", "json", "data")
                   if name in kwargs and kwargs[name] is not None}
        if kwargs.get("files"):
            # requests sends files as (name, stream, type); Flask's test client wants (stream, name, type).
            form = dict(options.get("data") or {})
            for field, (filename, stream, content_type) in kwargs["files"].items():
                form[field] = (stream, filename, content_type)
            options["data"] = form
        response = self._http.open(
            path, method=method, base_url=self.base_url, query_string=kwargs.get("params"),
            environ_overrides=self._environ, **options,
        )
        if response.status_code >= 400:
            body = response.get_json(silent=True)
            detail = body.get("error") if isinstance(body, dict) else response.status
            raise requests.HTTPError(f"{response.status_code}: {detail}")
        return _Response(response)


def process_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _steps(detail: dict) -> list:
    names = ("code", "status", "attempts", "error", "started_at", "finished_at")
    return [{**{name: step[name] for name in names}, "output": step["output"]}
            for step in detail["steps"]]


class Worker:
    def __init__(self, database: str, state_dir: Path, base_url: str,
                 maildir: Optional[Path] = None):
        self.database = database
        self.state_dir = Path(state_dir)
        self.base_url = base_url
        self.maildir = maildir
        self.host = socket.gethostname()
        self.name = f"{self.host}:{os.getpid()}"
        # True while a row-summary request is part-way through.
        self.busy = False
        self._discovery_thread = None
        self._last_discovery_check = float("-inf")
        self._retirement_thread = None
        self._last_retirement_check = float("-inf")
        self._role_review_thread = None
        self._last_role_review_check = float("-inf")
        self._role_capture_thread = None
        self._last_role_capture_check = float("-inf")

    def _role_owners(self):
        with self.connect() as connection:
            admin = connection.execute(
                "SELECT id, username, password_hash FROM users ORDER BY id LIMIT 1").fetchone()
            genai_owner = connection.execute(
                "SELECT id, username, password_hash FROM users WHERE id=?",
                (app.config.get("GENAI_UI_OWNER_ID"),),
            ).fetchone()
        return tuple((owner["id"], role_review_queue.owner_binding(owner)) if owner else None
                     for owner in (admin, genai_owner))

    def _run_role_capture(self, identifier, claim):
        try:
            subprocess.run(
                [sys.executable, "-m", "cliosight_app.ai.role_capture_runner",
                 "--database", str(role_review_queue.path_for(self.database)),
                 "--account-database", self.database, "--id", identifier, "--claim", claim],
                cwd=GENAI_DIR.parent.parent, check=True, timeout=25200, capture_output=True,
            )
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            LOGGER.error("Role evaluation %s failed: %s", identifier, type(exc).__name__)
            with closing(role_review_queue.connect(role_review_queue.path_for(self.database))) as connection:
                role_review_queue.fail_capture(
                    connection, identifier, claim,
                    "Local evaluation failed; check model availability and worker logs. "
                    "It will not be retried automatically.",
                )

    def start_role_capture(self):
        now = time.monotonic()
        if (now - self._last_role_capture_check < ROLE_CAPTURE_CHECK_SECONDS
                or (self._role_capture_thread is not None and self._role_capture_thread.is_alive())):
            return
        self._last_role_capture_check = now
        try:
            owners = self._role_owners()
            with closing(role_review_queue.connect(role_review_queue.path_for(self.database))) as connection:
                role_review_queue.expire_captures(connection)
                claim = role_review_queue.claim_capture(connection, *owners)
        except sqlite3.Error:
            LOGGER.exception("Could not check the role evaluation queue.")
            return
        if claim is not None:
            self._role_capture_thread = threading.Thread(
                target=self._run_role_capture, args=claim, name="role-capture")
            try:
                self._role_capture_thread.start()
            except RuntimeError:
                LOGGER.exception("Could not start role evaluation %s.", claim[0])
                with closing(role_review_queue.connect(role_review_queue.path_for(self.database))) as connection:
                    role_review_queue.fail_capture(connection, *claim, "Could not start role evaluation.")

    def _run_role_review(self, identifier, claim):
        python = os.environ.get("CLIOSIGHT_GENAI_PYTHON", sys.executable)
        try:
            subprocess.run(
                [python, "-m", "cliosight_app.ai.role_committee_runner",
                 "--database", str(role_review_queue.path_for(self.database)),
                 "--account-database", self.database, "--id", identifier, "--claim", claim],
                cwd=GENAI_DIR.parent.parent, check=True, timeout=6000, capture_output=True,
            )
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            LOGGER.error("Committee review %s failed: %s", identifier, type(exc).__name__)
            with closing(role_review_queue.connect(role_review_queue.path_for(self.database))) as connection:
                role_review_queue.fail(
                    connection, identifier, claim,
                    "Committee review failed; check model availability and worker configuration. "
                    "It will not be retried automatically.",
                )

    def start_role_review(self):
        now = time.monotonic()
        if (now - self._last_role_review_check < ROLE_REVIEW_CHECK_SECONDS
                or (self._role_review_thread is not None and self._role_review_thread.is_alive())):
            return
        self._last_role_review_check = now
        try:
            admin, genai_owner = self._role_owners()
            with closing(role_review_queue.connect(role_review_queue.path_for(self.database))) as connection:
                role_review_queue.expire_interrupted(connection)
                claim = role_review_queue.claim_due(connection, admin, genai_owner)
        except sqlite3.Error:
            LOGGER.exception("Could not check the committee review queue.")
            return
        if claim is not None:
            self._role_review_thread = threading.Thread(
                target=self._run_role_review, args=claim, name="role-review")
            try:
                self._role_review_thread.start()
            except RuntimeError:
                LOGGER.exception("Could not start committee review %s.", claim[0])
                with closing(role_review_queue.connect(role_review_queue.path_for(self.database))) as connection:
                    role_review_queue.fail(connection, *claim, "Could not start committee review.")

    def _run_model_discovery(self) -> None:
        python = os.environ.get("CLIOSIGHT_GENAI_PYTHON", sys.executable)
        try:
            subprocess.run(
                [python, "-m", "cliosight.model_discovery", "--state",
                 str(self.state_dir.parent / "model-discovery.json")],
                cwd=GENAI_DIR, check=True, timeout=90,
            )
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            LOGGER.error("Model discovery failed: %s", exc)

    def start_model_discovery(self) -> None:
        now = time.monotonic()
        if (now - self._last_discovery_check < MODEL_DISCOVERY_CHECK_SECONDS
                or (self._discovery_thread is not None and self._discovery_thread.is_alive())):
            return
        self._last_discovery_check = now
        path = self.state_dir.parent / "model-discovery.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            previous = datetime.fromisoformat(data["last_attempt"])
            if previous.utcoffset() is None:
                raise ValueError("the last attempt has no timezone")
            status = data["status"]
            if status not in ("in_progress", "ok", "partial", "error"):
                raise ValueError("invalid discovery status")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError) as exc:
            LOGGER.error("Cannot read model discovery schedule: %s", exc)
            return
        else:
            delay = timedelta(minutes=5) if status == "in_progress" else timedelta(days=1)
            if datetime.now(timezone.utc) - previous < delay:
                return
        self._discovery_thread = threading.Thread(target=self._run_model_discovery,
                                                  name="model-discovery")
        self._discovery_thread.start()

    def _run_retirement_check(self) -> None:
        python = os.environ.get("CLIOSIGHT_GENAI_PYTHON", sys.executable)
        try:
            subprocess.run(
                [python, "-m", "cliosight.retirement_watch", "--state",
                 str(self.state_dir.parent / "model-retirements.json")],
                cwd=GENAI_DIR, check=True, timeout=60,
            )
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            LOGGER.error("Retirement monitoring failed: %s", exc)

    def start_retirement_check(self) -> None:
        now = time.monotonic()
        if (now - self._last_retirement_check < RETIREMENT_CHECK_SECONDS
                or (self._retirement_thread is not None and self._retirement_thread.is_alive())):
            return
        self._last_retirement_check = now
        self._retirement_thread = threading.Thread(target=self._run_retirement_check,
                                                   name="model-retirements")
        self._retirement_thread.start()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
        finally:
            connection.close()

    def recover(self) -> int:
        with self.connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            return events.fail_interrupted_runs(connection, self.host, process_is_alive)

    def start_schedules(self) -> int:
        with self.connect() as connection:
            # Look first, so an idle worker does not keep taking the write lock.
            if connection.execute(
                "SELECT 1 FROM workflow_triggers WHERE kind = 'schedule' AND enabled = 1 "
                "AND next_run_at <= ? AND workflow_config_id IN ("
                "SELECT id FROM automation_configs WHERE enabled=1) LIMIT 1",
                (events.stamp(events.utc_now()),),
            ).fetchone() is None:
                return 0
            connection.execute("BEGIN IMMEDIATE")
            with connection:
                return events.enqueue_due_schedules(connection, events.utc_now())

    def read_mail(self) -> int:
        """Publish an email.received event for each new message in the local Maildir."""
        if self.maildir is None:
            return 0
        published = 0
        for key, path, payload in automation_mail.new_messages(self.maildir):
            if payload is None:
                LOGGER.warning("Skipped an email larger than 10 MB.")
            else:
                with self.connect() as connection, connection:
                    accounts = events.publish_email(connection, key, payload)
                published += accounts
                if not accounts:
                    LOGGER.info("No workflow trigger is waiting for mail to %s.",
                                ", ".join(payload["to"]) or "an unknown address")
            # Committed first, then marked read: a crash in between re-reads the
            # message, and its unique key stops a second run from starting.
            automation_mail.mark_seen(path)
        return published

    def execute(self, run: sqlite3.Row, username: str) -> tuple:
        try:
            client = AccountClient(app, run["owner_id"], username, self.base_url, run["id"])
            runner = WorkflowRunner(client, self.state_dir)
            def control():
                with self.connect() as connection:
                    row = connection.execute(
                        "SELECT control_action FROM automation_runs WHERE id=?", (run["id"],)
                    ).fetchone()
                return row["control_action"] if row else "stop"
            try:
                result = runner.run(
                    json.loads(run["definition_json"]), json.loads(run["inputs_json"]),
                    f"queue-{run['id']}-{run['queued_at']}",
                    control,
                    require_checkpoint=run["started_at"] is not None,
                )
            except WorkflowPaused as exc:
                if exc.pending:
                    with self.connect() as connection, connection:
                        connection.execute(
                            "UPDATE automation_runs SET control_action='pause' "
                            "WHERE id=? AND control_action IS NULL", (run["id"],))
                detail = runner.get_run(exc.run_id)
                return "paused" if not exc.cancelled else "cancelled", None, _steps(detail), None
            except WorkflowFailed as exc:
                detail = runner.get_run(exc.run_id)
                return "failed", None, _steps(detail), detail["error"]
            return "succeeded", result["outputs"], _steps(result), None
        except Exception as exc:
            LOGGER.exception("Run %s could not be executed.", run["id"])
            return "failed", None, None, f"{type(exc).__name__}: {exc}"

    def run_next(self) -> bool:
        with self.connect() as connection:
            if connection.execute(
                "SELECT 1 FROM automation_runs WHERE status = 'queued' LIMIT 1"
            ).fetchone() is None:
                return False
            run = events.claim_next_run(connection, self.name)
            if run is None:
                return False
            user = connection.execute(
                "SELECT username FROM users WHERE id = ?", (run["owner_id"],)
            ).fetchone()
        LOGGER.info("Run %s started: %s (%s).", run["id"], run["workflow_name"], run["started_by"])
        status, outputs, steps, error = self.execute(run, user["username"])
        with self.connect() as connection, connection:
            if status == "paused":
                paused = connection.execute(
                    "UPDATE automation_runs SET status='queued', claimed_by=NULL, steps_json=? "
                    "WHERE id=? AND status='running' AND control_action='pause'",
                    (json.dumps(steps, sort_keys=True), run["id"]),
                )
                if not paused.rowcount:
                    # Stop can supersede pause between the checkpoint and its acknowledgement.
                    status = "cancelled"
                    events.finish_run(connection, run["id"], status, steps=steps)
            else:
                events.finish_run(connection, run["id"], status, outputs, steps, error)
        LOGGER.info("Run %s %s.", run["id"], status)
        return True

    def save_row_summaries(self, job: sqlite3.Row, table: dict, options: dict,
                           summaries: list, username: str) -> dict:
        """Save the finished table as a new report or dataset in the owner's account."""
        frame = pd.DataFrame(summarization.result_rows(table["rows"], summaries),
                             columns=table["columns"] + [options["summary_column"]])
        client = AccountClient(app, job["owner_id"], username, self.base_url,
                               f"summary-{job['id']}")
        save_as = options["save_as"]
        if save_as["kind"] == "report":
            created = client.create_report(save_as["name"], frame)
            return {"kind": "report", "name": save_as["name"], "id": created["id"],
                    "dataset_id": created["dataset_id"], "url": created["url"]}
        dataset_id = client.create_dataset(save_as["name"], frame)
        return {"kind": "dataset", "name": save_as["name"], "id": dataset_id}

    def run_row_summaries(self) -> bool:
        """Write the next few row summaries of one request. Returns True if work was done."""
        self.busy = False
        with self.connect() as connection:
            if connection.execute(
                "SELECT 1 FROM row_summary_requests WHERE status IN ('queued', 'running') LIMIT 1"
            ).fetchone() is None:
                return False
            with connection:
                summarization.requeue_interrupted(connection, self.host, process_is_alive)
            job = summarization.claim_request(connection, self.name)
            if job is None:
                return False
            user = connection.execute(
                "SELECT username FROM users WHERE id = ?", (job["owner_id"],)
            ).fetchone()
        table = json.loads(job["table_json"])
        options = json.loads(job["options_json"])
        summaries = json.loads(job["summaries_json"])
        batch = table["rows"][len(summaries):len(summaries) + SUMMARY_ROWS_PER_PASS]
        status = error = saved = None
        try:
            model_name = job["model"]
            if model_name is None:
                try:
                    model_name = ai_model_config.automation_model()
                except ai_model_config.ModelConfigError as exc:
                    raise summarization.ModelError(str(exc)) from exc
                try:
                    with self.connect() as connection:
                        decision = role_selection.summary(
                            connection, self.database, model_name, options["columns"], options["instructions"])
                except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
                    raise summarization.ModelError("Could not resolve reviewed role evidence.") from exc
                model_name = decision["selection"]["model"]
                options["routing"] = {"selected": decision["selected"], "reason": decision["reason"]}
                if decision["selected"]:
                    options["routing"]["version"] = decision["selection"]["version"]
                with self.connect() as connection, connection:
                    changed = connection.execute(
                        "UPDATE row_summary_requests SET model = ?, options_json = ? "
                        "WHERE id = ? AND status = 'running' AND claimed_by = ? AND model IS NULL",
                        (model_name, json.dumps(options, ensure_ascii=False), job["id"], self.name),
                    ).rowcount
                if not changed:
                    LOGGER.info("Row summary %s was cancelled or reassigned.", job["id"])
                    return True
            model, written = summarization.summarize_row_batch(
                table["columns"], batch, options["columns"], options["instructions"], model_name=model_name,
                model_digest=options.get("routing", {}).get("version"))
        except summarization.ModelError as exc:
            status, error = "failed", str(exc)
        else:
            summaries += written
            with self.connect() as connection, connection:
                if not summarization.store_progress(connection, job["id"], summaries, model):
                    LOGGER.info("Row summary %s was cancelled.", job["id"])
                    return True
            if len(summaries) < job["rows_total"]:
                self.busy = True
                return True
            if all(text is None for text in summaries):
                status, error = "failed", "The local model returned no usable summary for any row."
            else:
                status = "succeeded"
                if options["save_as"]:
                    try:
                        saved = self.save_row_summaries(job, table, options, summaries,
                                                        user["username"])
                    except Exception as exc:
                        LOGGER.exception("Row summary %s could not be saved.", job["id"])
                        status = "failed"
                        error = f"The summaries were written, but saving them failed: {exc}"
        with self.connect() as connection, connection:
            summarization.finish_request(connection, job["id"], status, error, saved)
        LOGGER.info("Row summary %s %s.", job["id"], status)
        return True

    def run_ml_job(self) -> bool:
        with self.connect() as connection:
            with connection:
                ml_storage.requeue_interrupted(connection, self.host, process_is_alive)
            job = ml_storage.claim_job(connection, self.name)
            if job is None:
                return False
        result = trained = error = None
        try:
            payload = json.loads(job["payload_json"])
            model = None
            if payload["model_id"] is not None:
                with self.connect() as connection:
                    item = connection.execute(
                        "SELECT model_json FROM ml_models WHERE id=? AND owner_id=?",
                        (payload["model_id"], job["owner_id"]),
                    ).fetchone()
                if item is not None:
                    model = json.loads(item["model_json"])
            operation = job["operation"]
            if operation in ("train_classifier", "train_regressor"):
                kind = "classifier" if operation == "train_classifier" else "regressor"
                trained = ml_storage.fit(kind, payload["rows"], payload["features"], payload["target"])
            elif operation == "cluster":
                result = ml_storage.fit("cluster", payload["rows"], payload["features"],
                                        n_clusters=payload["n_clusters"])
            elif model is None:
                raise ValueError("The saved model no longer exists.")
            elif operation == "predict":
                result = {"predictions": ml_storage.predict(model, payload["rows"])}
            elif operation == "evaluate":
                result = ml_storage.evaluate(model, payload["rows"])
            else:
                raise ValueError("Unsupported machine-learning operation.")
        except (ValueError, ImportError) as exc:
            error = str(exc)
        except Exception:
            LOGGER.exception("Machine-learning job %s failed.", job["id"])
            error = "Machine-learning job failed; check the worker logs."
        with self.connect() as connection:
            error = ml_storage.finish_job(connection, job, result=result, model=trained, error=error)
        LOGGER.info("Machine-learning job %s %s.", job["id"], "failed" if error else "finished")
        return True

    def pass_once(self, stop: Optional[threading.Event] = None) -> int:
        """Do everything that is due now. Returns the number of runs executed."""
        self.recover()
        self.start_schedules()
        try:
            self.read_mail()
        except (automation_mail.MailError, OSError) as exc:
            LOGGER.error("Could not read the mailbox: %s", exc)
        executed = 0
        while not (stop and stop.is_set()) and self.run_next():
            executed += 1
        try:
            self.run_row_summaries()
        except Exception:
            LOGGER.exception("Row summaries could not be processed.")
        try:
            self.run_ml_job()
        except Exception:
            LOGGER.exception("Machine-learning jobs could not be processed.")
        return executed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true",
                        help="Process everything that is due now, then exit.")
    parser.add_argument("--poll-seconds", type=float, default=2.0,
                        help="How often to look for new work (default: 2).")
    args = parser.parse_args()
    if not 0.2 <= args.poll_seconds <= 3600:
        parser.error("--poll-seconds must be from 0.2 to 3600")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    init_db()
    maildir = os.environ.get("CLIOSIGHT_MAILDIR", "").strip()
    worker = Worker(
        app.config["DATABASE"], INSTANCE / "automation",
        os.environ.get("CLIOSIGHT_BASE_URL", "http://127.0.0.1:5000"),
        Path(maildir).expanduser() if maildir else None,
    )
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    LOGGER.info("Worker %s started. Mailbox: %s.", worker.name, worker.maildir or "not configured")
    last_cleanup = float("-inf")
    while not stop.is_set():
        worker.start_model_discovery()
        worker.start_retirement_check()
        worker.start_role_review()
        worker.start_role_capture()
        worker.pass_once(stop)
        if time.monotonic() - last_cleanup > 3600:
            with worker.connect() as connection, connection:
                events.prune_events(connection)
                summarization.prune_requests(connection)
                ml_storage.prune_jobs(connection)
            last_cleanup = time.monotonic()
        if worker.busy and not stop.is_set():
            # A row-summary request is part-way through: carry on without pausing.
            continue
        if args.once:
            break
        stop.wait(args.poll_seconds)
    LOGGER.info("Worker %s stopped.", worker.name)


if __name__ == "__main__":
    main()
