"""Synchronous, local workflow mock; not the production Cliosight automation API."""

import argparse
import hashlib
import json
import logging
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
from typing import Iterator, Optional

import requests
from jsonschema import Draft202012Validator

from automation_jobs import ArtifactStore, INPUTS, OUTPUTS, execute_job, validate_parameters
from cliosight_client import CliosightClient
from cliosight_app.genai.stress_pipeline import PipelinePending


ROOT = Path(__file__).resolve().parent
LOGGER = logging.getLogger(__name__)


def json_text(value: object) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkflowFailed(RuntimeError):
    def __init__(self, run_id: str, message: str):
        self.run_id = run_id
        super().__init__(f"Workflow {run_id} failed: {message}")


class WorkflowPaused(RuntimeError):
    def __init__(self, run_id: str, cancelled: bool = False, pending: bool = False):
        self.run_id = run_id
        self.cancelled = cancelled
        self.pending = pending
        super().__init__("Workflow paused" if not cancelled else "Workflow stopped")


def validate_definition(definition: dict, inputs: dict) -> list:
    if not isinstance(inputs, dict):
        raise ValueError("Workflow inputs must be an object.")
    schema = json.loads((ROOT / "cliosight_app" / "automation" / "automation_schema.json").read_text())
    Draft202012Validator(schema).validate(definition)
    if definition["trigger_definition"]["workflow_code"] != definition["code"]:
        raise ValueError("Trigger must reference this workflow's code.")
    jobs = {job["code"]: job["job_definition"] for job in definition["job_definitions"]}
    if len(jobs) != len(definition["job_definitions"]):
        raise ValueError("Duplicate job code.")
    for job in jobs.values():
        validate_parameters(job["operation"], job["parameters"])
        if job["operation"] in {"save_report", "write_dataset", "send_email", "backup_account_database",
                                 "import_external_api", "daily_easy_target", "daily_easy_report",
                                 "genai_pipeline"} and job.get("max_attempts", 1) != 1:
            raise ValueError("Cliosight writes, backups, and emails cannot be retried automatically.")
    steps = definition["workflow_definition"]["steps"]
    by_code = {step["code"]: step for step in steps}
    if len(by_code) != len(steps):
        raise ValueError("Duplicate step code.")
    for step in steps:
        if step["job_code"] not in jobs:
            raise ValueError(f"Unknown job in step {step['code']}.")
        if set(step["depends_on"]) - set(by_code):
            raise ValueError(f"Unknown dependency in step {step['code']}.")
        if set(step["inputs"]) != INPUTS[jobs[step["job_code"]]["operation"]]:
            raise ValueError(f"Invalid input names in step {step['code']}.")
    ordered = []
    ancestors = {}
    pending = list(steps)
    while pending:
        ready = [step for step in pending if set(step["depends_on"]) <= set(ancestors)]
        if not ready:
            raise ValueError("Workflow dependencies contain a cycle.")
        for step in ready:
            parents = set(step["depends_on"])
            ancestors[step["code"]] = parents | set().union(*(ancestors[parent] for parent in parents))
            ordered.append(step)
            pending.remove(step)

    def check_binding(binding: dict, allowed: set) -> None:
        if "input" in binding:
            if binding["input"] not in inputs:
                raise ValueError(f"Missing workflow input: {binding['input']}")
            return
        source = binding["step"]
        if source not in allowed:
            raise ValueError(f"Output binding references a step without a dependency: {source}")
        operation = jobs[by_code[source]["job_code"]]["operation"]
        if binding["output"] not in OUTPUTS[operation]:
            raise ValueError(f"Unknown output {binding['output']} for {source}.")

    for step in steps:
        for binding in step["inputs"].values():
            check_binding(binding, ancestors[step["code"]])
    for binding in definition["workflow_definition"]["outputs"].values():
        check_binding(binding, set(by_code))
    return ordered


class WorkflowRunner:
    def __init__(self, client: CliosightClient, state_dir: Optional[Path] = None):
        self.client = client
        session = client.session_info()
        if not session["username"]:
            raise ValueError("Log in to Cliosight before creating a workflow runner.")
        identity = {"server": client.base_url, "username": session["username"]}
        owner = hashlib.sha256(json_text(identity).encode()).hexdigest()
        self.directory = Path(state_dir or ROOT / "instance" / "automation") / owner
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.identity = identity
        self.database = self.directory / "runs.sqlite3"
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
                    fingerprint TEXT NOT NULL, status TEXT NOT NULL,
                    definition_json TEXT NOT NULL, inputs_json TEXT NOT NULL,
                    outputs_json TEXT, error TEXT, created_at TEXT NOT NULL, finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS steps (
                    run_id TEXT NOT NULL REFERENCES runs(id), code TEXT NOT NULL,
                    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    output_json TEXT, error TEXT, started_at TEXT, finished_at TEXT,
                    PRIMARY KEY (run_id, code)
                );
            """)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def get_run(self, run_id: str) -> dict:
        with self.connect() as connection:
            run = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None:
                raise ValueError("Run not found in this account's local history.")
            steps = connection.execute(
                "SELECT code, status, attempts, output_json, error, started_at, finished_at "
                "FROM steps WHERE run_id = ? ORDER BY rowid", (run_id,),
            ).fetchall()
        result = dict(run)
        for key in ("definition", "inputs", "outputs"):
            raw = result.pop(key + "_json")
            result[key] = json.loads(raw) if raw is not None else None
        result["steps"] = []
        for step in steps:
            item = dict(step)
            raw = item.pop("output_json")
            item["output"] = json.loads(raw) if raw is not None else None
            result["steps"].append(item)
        result["artifact_directory"] = str(self.directory / run_id)
        return result

    def run(self, definition: dict, inputs: dict, request_key: str, control=None,
            *, require_checkpoint: bool = False) -> dict:
        if not isinstance(request_key, str) or not request_key.strip() or len(request_key) > 128:
            raise ValueError("request_key must be a nonblank string of at most 128 characters.")
        ordered = validate_definition(definition, inputs)
        fingerprint = hashlib.sha256(json_text({"definition": definition, "inputs": inputs}).encode()).hexdigest()
        if {"server": self.client.base_url, "username": self.client.session_info()["username"]} != self.identity:
            raise ValueError("The client server or account changed; create a new runner.")
        resumed = False
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT * FROM runs WHERE request_key = ?", (request_key,)).fetchone()
            if require_checkpoint and existing is None:
                raise ValueError("Missing workflow checkpoint; refusing to replay completed work.")
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise ValueError("request_key was already used with different inputs or definition.")
                if existing["status"] == "succeeded":
                    return self.get_run(existing["id"])
                if existing["status"] == "failed":
                    raise WorkflowFailed(existing["id"], existing["error"])
                if existing["status"] != "paused":
                    raise RuntimeError(f"Run {existing['id']} is already running.")
                run_id = existing["id"]
                connection.execute("UPDATE runs SET status='running' WHERE id=?", (run_id,))
                resumed = True
            if not resumed:
                run_id = uuid.uuid4().hex
                connection.execute(
                    "INSERT INTO runs (id, request_key, fingerprint, status, definition_json, inputs_json, created_at) "
                    "VALUES (?, ?, ?, 'running', ?, ?, ?)",
                    (run_id, request_key, fingerprint, json_text(definition), json_text(inputs), now()),
                )
                connection.executemany("INSERT INTO steps (run_id, code, status) VALUES (?, ?, 'pending')",
                                       [(run_id, step["code"]) for step in ordered])
        outputs = {}
        jobs = {job["code"]: job["job_definition"] for job in definition["job_definitions"]}

        def resolve(binding: dict):
            return inputs[binding["input"]] if "input" in binding else outputs[binding["step"]][binding["output"]]

        step_code = ""
        try:
            store = ArtifactStore(self.directory / run_id)
            if resumed:
                with self.connect() as connection:
                    saved = connection.execute(
                        "SELECT code, status, output_json FROM steps WHERE run_id=? ORDER BY rowid",
                        (run_id,)).fetchall()
                if [row["code"] for row in saved] != [step["code"] for step in ordered]:
                    raise ValueError("Incomplete workflow checkpoint.")
                for index, row in enumerate(saved):
                    if row["status"] == "pending":
                        continue
                    if row["status"] != "succeeded" or len(outputs) != index:
                        raise ValueError("Inconsistent workflow checkpoint.")
                    output = json.loads(row["output_json"])
                    for value in output.values():
                        if isinstance(value, dict) and "file" in value and "sha256" in value:
                            store.read_bytes(value)
                    outputs[row["code"]] = output
            for step in ordered:
                step_code = step["code"]
                if step_code in outputs:
                    continue
                action = control() if control else None
                if action:
                    self._interrupt(run_id, step_code, action)
                job = jobs[step["job_code"]]
                bound = {name: resolve(binding) for name, binding in step["inputs"].items()}
                for attempt in range(1, job.get("max_attempts", 1) + 1):
                    with self.connect() as connection:
                        connection.execute(
                            "UPDATE steps SET status='running', attempts=?, started_at=? WHERE run_id=? AND code=?",
                            (attempt, now(), run_id, step_code),
                        )
                    try:
                        output = execute_job(job["operation"], bound, job["parameters"],
                                             store, self.client, step_code, run_id)
                        break
                    except (requests.Timeout, requests.ConnectionError):
                        if attempt == job.get("max_attempts", 1):
                            raise
                        LOGGER.warning("Retrying local workflow %s step %s after transport failure.", run_id, step_code)
                        time.sleep(attempt)
                outputs[step_code] = output
                with self.connect() as connection:
                    connection.execute(
                        "UPDATE steps SET status='succeeded', output_json=?, finished_at=? WHERE run_id=? AND code=?",
                        (json_text(output), now(), run_id, step_code),
                    )
            final = {name: resolve(binding) for name, binding in definition["workflow_definition"]["outputs"].items()}
            with self.connect() as connection:
                connection.execute("UPDATE runs SET status='succeeded', outputs_json=?, finished_at=? WHERE id=?",
                                   (json_text(final), now(), run_id))
        except PipelinePending as exc:
            with self.connect() as connection:
                connection.execute(
                    "UPDATE steps SET status='pending', output_json=?, error=?, finished_at=? "
                    "WHERE run_id=? AND code=?",
                    (json_text({"genai": exc.detail}), str(exc), now(), run_id, step_code),
                )
                connection.execute("UPDATE runs SET status='paused' WHERE id=?", (run_id,))
            raise WorkflowPaused(run_id, pending=True) from exc
        except WorkflowPaused:
            raise
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            LOGGER.error("Workflow %s failed at step %s (%s).", run_id, step_code, type(exc).__name__)
            with self.connect() as connection:
                connection.execute(
                    "UPDATE steps SET status='failed', error=?, finished_at=? "
                    "WHERE run_id=? AND code=? AND status='running'", (message, now(), run_id, step_code),
                )
                connection.execute("UPDATE steps SET status='skipped', finished_at=? WHERE run_id=? AND status='pending'",
                                   (now(), run_id))
                connection.execute("UPDATE runs SET status='failed', error=?, finished_at=? WHERE id=?",
                                   (message, now(), run_id))
            raise WorkflowFailed(run_id, message) from exc
        return self.get_run(run_id)

    def _interrupt(self, run_id: str, step_code: str, action: str):
        status = "cancelled" if action == "stop" else "paused"
        with self.connect() as connection:
            connection.execute("UPDATE runs SET status=?, finished_at=? WHERE id=?",
                               (status, now() if action == "stop" else None, run_id))
            if step_code:
                connection.execute(
                    "UPDATE steps SET status='pending', started_at=NULL, finished_at=NULL, error=NULL "
                    "WHERE run_id=? AND code=? AND status='running'",
                    (run_id, step_code),
                )
        raise WorkflowPaused(run_id, action == "stop")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5000")
    parser.add_argument("--username", required=True)
    parser.add_argument("--report", help="Existing report ID or same-server report URL")
    parser.add_argument("--definition", type=Path, default=ROOT / "examples" / "local_ai_ml_workflow.json")
    parser.add_argument("--key", help="Replay protection key; defaults to a new UUID")
    parser.add_argument("--show-run", help="Inspect a stored run without executing")
    args = parser.parse_args()
    client = CliosightClient(args.url)
    client.login(args.username, getpass("Cliosight password: "))
    runner = WorkflowRunner(client)
    if args.show_run:
        print(json.dumps(runner.get_run(args.show_run), indent=2))
        return
    if not args.report:
        parser.error("--report is required unless --show-run is provided")
    definition = json.loads(args.definition.read_text())
    try:
        result = runner.run(definition, {"report": args.report}, args.key or uuid.uuid4().hex)
    except WorkflowFailed as exc:
        parser.exit(1, str(exc) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
