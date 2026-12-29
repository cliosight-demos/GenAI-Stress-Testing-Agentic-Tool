"""Workflow triggers, the event log and the run queue.

Everything here is stored in the app's SQLite database, so a data change and the
event it publishes are committed together. Functions never commit: the caller
owns the transaction.
"""

import json
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from jsonschema import ValidationError

from automation import validate_definition
from cliosight_app.automation.automation_config import workflow_inputs
from cliosight_app.automation.automation_mail import normalize_address
from cliosight_app.automation.automation_schedule import first_run, next_run, validate_schedule


SCHEMA = """
    CREATE TABLE IF NOT EXISTS workflow_triggers (
        id INTEGER PRIMARY KEY,
        owner_id INTEGER NOT NULL REFERENCES users(id),
        workflow_config_id INTEGER NOT NULL REFERENCES automation_configs(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('schedule', 'event', 'webhook')),
        definition_json TEXT NOT NULL,
        event_type TEXT,
        email_address TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        next_run_at TEXT,
        webhook_token TEXT UNIQUE,
        webhook_secret TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(owner_id, name)
    );
    CREATE TABLE IF NOT EXISTS automation_events (
        id INTEGER PRIMARY KEY,
        owner_id INTEGER NOT NULL REFERENCES users(id),
        event_type TEXT NOT NULL,
        source TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        dedupe_key TEXT NOT NULL,
        runs_queued INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        UNIQUE(owner_id, dedupe_key)
    );
    CREATE TABLE IF NOT EXISTS automation_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL REFERENCES users(id),
        workflow_config_id INTEGER REFERENCES automation_configs(id) ON DELETE SET NULL,
        workflow_name TEXT NOT NULL,
        trigger_id INTEGER REFERENCES workflow_triggers(id) ON DELETE SET NULL,
        started_by TEXT NOT NULL,
        event_id INTEGER REFERENCES automation_events(id) ON DELETE SET NULL,
        status TEXT NOT NULL
            CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
        definition_json TEXT NOT NULL,
        inputs_json TEXT NOT NULL,
        outputs_json TEXT,
        steps_json TEXT,
        error TEXT,
        dedupe_key TEXT,
        claimed_by TEXT,
        queued_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        UNIQUE(owner_id, dedupe_key)
    );
    CREATE INDEX IF NOT EXISTS automation_runs_queue ON automation_runs(status, id);
"""

APP_EVENT_TYPES = ("dataset.created", "dataset.updated", "report.created", "report.updated")
EMAIL_EVENT = "email.received"
WEBHOOK_EVENT = "webhook.received"
CUSTOM_EVENT = re.compile(r"^custom\.[a-z0-9][a-z0-9_.-]{0,62}$")
EVENT_PATH = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,5}$")
EVENT_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_TRIGGERS_PER_ACCOUNT = 50
MAX_QUEUED_RUNS_PER_ACCOUNT = 200
SCALARS = (str, int, float, bool)


class QueueFull(RuntimeError):
    """Raised when an account already has too many runs waiting."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False)


def agent_audit_event(connection: sqlite3.Connection, owner_id: int, request_id: str,
                      phase: str, payload: dict) -> bool:
    """Append private agent metadata without triggering workflows."""
    cursor = connection.execute(
        "INSERT OR IGNORE INTO automation_events (owner_id, event_type, source, payload_json, "
        "dedupe_key, created_at) VALUES (?, 'agent.query', 'agent', ?, ?, ?)",
        (owner_id, _json(payload), f"agent.query:{request_id}:{phase}", stamp(utc_now())),
    )
    return bool(cursor.rowcount)


def has_agent_audit_event(connection: sqlite3.Connection, owner_id: int,
                          request_id: str, phase: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM automation_events WHERE owner_id=? AND dedupe_key=?",
        (owner_id, f"agent.query:{request_id}:{phase}"),
    ).fetchone() is not None


def get_agent_audit_event(connection: sqlite3.Connection, owner_id: int,
                          request_id: str, phase: str):
    row = connection.execute(
        "SELECT payload_json FROM automation_events WHERE owner_id=? AND dedupe_key=?",
        (owner_id, f"agent.query:{request_id}:{phase}"),
    ).fetchone()
    return json.loads(row[0]) if row else None


def agent_proposal_event(connection: sqlite3.Connection, owner_id: int, proposal_id: str,
                         phase: str, payload: dict) -> bool:
    """Append a proposal record without triggering workflows."""
    cursor = connection.execute(
        "INSERT OR IGNORE INTO automation_events (owner_id, event_type, source, payload_json, "
        "dedupe_key, created_at) VALUES (?, 'agent.proposal', 'agent', ?, ?, ?)",
        (owner_id, _json(payload), f"agent.proposal:{proposal_id}:{phase}", stamp(utc_now())),
    )
    return bool(cursor.rowcount)


def get_agent_proposal_event(connection: sqlite3.Connection, owner_id: int,
                             proposal_id: str, phase: str):
    row = connection.execute(
        "SELECT payload_json FROM automation_events WHERE owner_id=? AND dedupe_key=?",
        (owner_id, f"agent.proposal:{proposal_id}:{phase}"),
    ).fetchone()
    return json.loads(row[0]) if row else None


def validate_trigger_definition(definition: dict, workflow_config: dict) -> str:
    """Check a workflow trigger and return its kind: schedule, event or webhook."""
    if not isinstance(definition, dict):
        raise ValueError("definition must be a JSON object.")
    kind = definition.get("trigger_type")
    allowed = {
        "schedule": {"trigger_type", "schedule", "inputs"},
        "event": {"trigger_type", "event_type", "filter", "inputs"},
        "webhook": {"trigger_type", "inputs"},
    }
    if kind not in allowed:
        raise ValueError("trigger_type must be schedule, event, or webhook.")
    unknown = set(definition) - allowed[kind]
    if unknown:
        raise ValueError(f"Unknown field(s) for a {kind} trigger: {', '.join(sorted(unknown))}.")

    if kind == "schedule":
        if "schedule" not in definition:
            raise ValueError("A schedule trigger needs a schedule object.")
        validate_schedule(definition["schedule"])
    if kind == "event":
        event_type = definition.get("event_type")
        if not isinstance(event_type, str) or not (
            event_type in APP_EVENT_TYPES or event_type == EMAIL_EVENT
            or CUSTOM_EVENT.fullmatch(event_type)
        ):
            raise ValueError(
                "event_type must be one of " + ", ".join(APP_EVENT_TYPES + (EMAIL_EVENT,))
                + ", or a custom name such as custom.order_paid."
            )
        _validate_filter(event_type, definition.get("filter", {}))

    bindings = definition.get("inputs")
    if not isinstance(bindings, dict):
        raise ValueError("inputs must be an object; use {} when the workflow has no inputs.")
    needed = set(workflow_inputs(workflow_config))
    if set(bindings) != needed:
        missing = ", ".join(sorted(needed - set(bindings))) or "none"
        extra = ", ".join(sorted(set(bindings) - needed)) or "none"
        raise ValueError(
            f"inputs must name exactly the workflow's inputs. Missing: {missing}. Not used: {extra}."
        )
    for name, binding in bindings.items():
        if isinstance(binding, dict):
            path = binding.get("event")
            if set(binding) != {"event"} or not isinstance(path, str) or not EVENT_PATH.fullmatch(path):
                raise ValueError(
                    f"Input {name!r} must be a plain value or {{\"event\": \"field_name\"}}."
                )
            if kind == "schedule":
                raise ValueError(f"Input {name!r}: a schedule has no event data; use a plain value.")
        elif not isinstance(binding, SCALARS):
            raise ValueError(f"Input {name!r} must be text, a number, true/false, or an event field.")
        elif isinstance(binding, str) and not binding.strip():
            raise ValueError(f"Input {name!r} is empty; fill in a value.")
    return kind


def validate_run_inputs(inputs: object) -> None:
    """Inputs given directly to a run must be filled-in plain values."""
    if not isinstance(inputs, dict) or len(_json(inputs)) > MAX_PAYLOAD_BYTES:
        raise ValueError("inputs must be a JSON object of at most 64 KB.")
    for name, value in inputs.items():
        if not isinstance(value, SCALARS):
            raise ValueError(f"Input {name!r} must be text, a number, or true/false.")
        if isinstance(value, str) and not value.strip():
            raise ValueError(f"Input {name!r} is empty; fill in a value.")


def _validate_filter(event_type: str, condition: object) -> None:
    if not isinstance(condition, dict) or len(condition) > 10:
        raise ValueError("filter must be an object with at most 10 fields.")
    if event_type == EMAIL_EVENT:
        if set(condition) - {"to", "from", "subject_contains"} or "to" not in condition:
            raise ValueError(
                "An email filter needs \"to\" (the receiving address) and may add "
                "\"from\" and \"subject_contains\"."
            )
        normalize_address(condition["to"])
        if "from" in condition:
            normalize_address(condition["from"])
        subject = condition.get("subject_contains", "x")
        if not isinstance(subject, str) or not subject.strip() or len(subject) > 200:
            raise ValueError("subject_contains must be 1-200 characters of text.")
        return
    for name, expected in condition.items():
        if not EVENT_PATH.fullmatch(name) or not isinstance(expected, SCALARS):
            raise ValueError("Each filter entry must compare an event field with a plain value.")


def _lookup(payload: dict, path: str) -> object:
    value = payload
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            raise KeyError(path)
        value = value[part]
    return value


def event_matches(definition: dict, event_type: str, payload: dict) -> bool:
    condition = definition.get("filter", {})
    if event_type == EMAIL_EVENT:
        if normalize_address(condition["to"]) not in payload.get("to", []):
            return False
        if "from" in condition and normalize_address(condition["from"]) != payload.get("from"):
            return False
        wanted = condition.get("subject_contains", "").strip().lower()
        return wanted in str(payload.get("subject", "")).lower()
    for path, expected in condition.items():
        try:
            if _lookup(payload, path) != expected:
                return False
        except KeyError:
            return False
    return True


def resolve_inputs(bindings: dict, payload: Optional[dict]) -> dict:
    """Turn a trigger's input bindings into concrete workflow inputs."""
    inputs = {}
    for name, binding in bindings.items():
        if not isinstance(binding, dict):
            inputs[name] = binding
            continue
        try:
            value = _lookup(payload or {}, binding["event"])
        except KeyError:
            raise ValueError(f"The event has no field {binding['event']!r} for input {name!r}.") from None
        if not isinstance(value, SCALARS):
            raise ValueError(f"Event field {binding['event']!r} is not a plain value.")
        inputs[name] = value
    return inputs


def trigger_record(row: sqlite3.Row, base_url: str) -> dict:
    record = {
        "id": row["id"],
        "name": row["name"],
        "workflow_config_id": row["workflow_config_id"],
        "workflow_name": row["workflow_name"],
        "kind": row["kind"],
        "definition": json.loads(row["definition_json"]),
        "workflow_enabled": bool(row["workflow_enabled"]),
        "enabled": bool(row["enabled"] and row["workflow_enabled"]),
        "next_run_at": row["next_run_at"] if row["enabled"] and row["workflow_enabled"] else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if row["kind"] == "webhook":
        record["webhook_url"] = f"{base_url.rstrip('/')}/api/automation/webhooks/{row['webhook_token']}"
    return record


CONTROL_STATES = {
    ("queued", "pause"): "paused",
    ("running", "pause"): "pausing",
    ("running", "stop"): "stopping",
}


def run_record(row: sqlite3.Row, detail: bool = False) -> dict:
    record = {
        "id": row["id"],
        "workflow_config_id": row["workflow_config_id"],
        "workflow_name": row["workflow_name"],
        "trigger_id": row["trigger_id"],
        "started_by": row["started_by"],
        "event_id": row["event_id"],
        "status": CONTROL_STATES.get((row["status"], row["control_action"]), row["status"]),
        "error": row["error"],
        "queued_at": row["queued_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }
    if detail:
        for name in ("inputs", "outputs", "steps"):
            raw = row[name + "_json"]
            record[name] = json.loads(raw) if raw is not None else None
    return record


def event_record(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "event_type": row["event_type"],
        "source": row["source"],
        "payload": json.loads(row["payload_json"]),
        "runs_queued": row["runs_queued"],
        "created_at": row["created_at"],
    }


TRIGGER_SELECT = (
    "SELECT t.*, c.name AS workflow_name, c.enabled AS workflow_enabled FROM workflow_triggers t "
    "JOIN automation_configs c ON c.id = t.workflow_config_id "
)


def save_trigger(connection: sqlite3.Connection, owner_id: int, name: str,
                 workflow_config_id: int, definition: dict,
                 trigger_id: Optional[int] = None) -> tuple:
    """Insert or replace a trigger. Returns (id, new_webhook_secret_or_None)."""
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        raise ValueError("name must be a non-empty string of at most 200 characters.")
    if isinstance(workflow_config_id, bool) or not isinstance(workflow_config_id, int):
        raise ValueError("workflow_config_id must be the ID of a saved workflow config.")
    config = connection.execute(
        "SELECT * FROM automation_configs WHERE id = ? AND owner_id = ? AND kind = 'workflow'",
        (workflow_config_id, owner_id),
    ).fetchone()
    if config is None:
        raise ValueError("workflow_config_id must be the ID of a saved workflow config.")
    kind = validate_trigger_definition(definition, json.loads(config["config_json"]))
    now = utc_now()
    event_type = email_address = next_at = None
    if kind == "schedule":
        next_at = stamp(first_run(definition["schedule"], now))
    elif kind == "webhook":
        event_type = WEBHOOK_EVENT
    else:
        event_type = definition["event_type"]
        if event_type == EMAIL_EVENT:
            email_address = normalize_address(definition["filter"]["to"])
            taken = connection.execute(
                "SELECT 1 FROM workflow_triggers WHERE email_address = ? AND owner_id != ?",
                (email_address, owner_id),
            ).fetchone()
            if taken:
                raise ValueError("Another account already receives email for this address.")

    values = (name.strip(), workflow_config_id, kind, _json(definition), event_type,
              email_address, next_at, stamp(now))
    if trigger_id is None:
        count = connection.execute(
            "SELECT COUNT(*) FROM workflow_triggers WHERE owner_id = ?", (owner_id,)
        ).fetchone()[0]
        if count >= MAX_TRIGGERS_PER_ACCOUNT:
            raise ValueError(f"An account can have at most {MAX_TRIGGERS_PER_ACCOUNT} workflow triggers.")
        token = secret = None
        if kind == "webhook":
            token, secret = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        cursor = connection.execute(
            "INSERT INTO workflow_triggers (name, workflow_config_id, kind, definition_json, "
            "event_type, email_address, next_run_at, updated_at, created_at, owner_id, "
            "webhook_token, webhook_secret) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values + (stamp(now), owner_id, token, secret),
        )
        return cursor.lastrowid, secret
    existing = connection.execute(
        "SELECT kind FROM workflow_triggers WHERE id = ? AND owner_id = ?", (trigger_id, owner_id)
    ).fetchone()
    if existing["kind"] != kind:
        raise ValueError("A trigger's type cannot change; delete it and create a new one.")
    connection.execute(
        "UPDATE workflow_triggers SET name = ?, workflow_config_id = ?, kind = ?, "
        "definition_json = ?, event_type = ?, email_address = ?, next_run_at = ?, updated_at = ? "
        "WHERE id = ? AND owner_id = ?",
        values + (trigger_id, owner_id),
    )
    return trigger_id, None


def set_trigger_enabled(connection: sqlite3.Connection, owner_id: int, trigger_id: int,
                        enabled: bool) -> None:
    row = connection.execute(
        "SELECT t.*, c.enabled AS workflow_enabled FROM workflow_triggers t "
        "JOIN automation_configs c ON c.id=t.workflow_config_id "
        "WHERE t.id = ? AND t.owner_id = ?", (trigger_id, owner_id)
    ).fetchone()
    if enabled and not row["workflow_enabled"]:
        raise ValueError("Enable the workflow before resuming its trigger.")
    next_at = None
    if enabled and row["kind"] == "schedule":
        next_at = stamp(first_run(json.loads(row["definition_json"])["schedule"], utc_now()))
    connection.execute(
        "UPDATE workflow_triggers SET enabled = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
        (int(enabled), next_at, stamp(utc_now()), trigger_id),
    )


def enqueue_run(connection: sqlite3.Connection, config: sqlite3.Row, started_by: str,
                inputs: Optional[dict], trigger_id: Optional[int] = None,
                event_id: Optional[int] = None, dedupe_key: Optional[str] = None,
                error: Optional[str] = None) -> Optional[int]:
    """Add one run to the queue. Returns its ID, or None for a duplicate request.

    A run whose inputs cannot be prepared is recorded as failed, so the account
    can see why nothing started.
    """
    owner_id = config["owner_id"]
    if not config["enabled"]:
        return None
    definition = json.loads(config["config_json"])
    if error is None:
        try:
            validate_definition(definition, inputs)
        except (ValueError, ValidationError) as exc:
            error = f"The workflow could not be started: {getattr(exc, 'message', exc)}"
    if error is None:
        waiting = connection.execute(
            "SELECT COUNT(*) FROM automation_runs WHERE owner_id = ? AND status = 'queued'",
            (owner_id,),
        ).fetchone()[0]
        if waiting >= MAX_QUEUED_RUNS_PER_ACCOUNT:
            raise QueueFull(f"This account already has {waiting} runs waiting.")
    now = stamp(utc_now())
    cursor = connection.execute(
        "INSERT OR IGNORE INTO automation_runs (owner_id, workflow_config_id, workflow_name, "
        "trigger_id, started_by, event_id, status, definition_json, inputs_json, error, "
        "dedupe_key, queued_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (owner_id, config["id"], config["name"], trigger_id, started_by, event_id,
         "failed" if error else "queued", _json(definition), _json(inputs or {}), error,
         dedupe_key, now, now if error else None),
    )
    return cursor.lastrowid if cursor.rowcount else None


def publish_event(connection: sqlite3.Connection, owner_id: int, event_type: str,
                  payload: dict, source: str, dedupe_key: Optional[str] = None,
                  only_trigger_id: Optional[int] = None) -> dict:
    """Record an event and queue a run for every enabled trigger that matches it.

    Events published while a workflow is running (source "workflow") are logged
    but start nothing, so a workflow cannot retrigger itself in a loop.
    """
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object.")
    payload_json = _json(payload)
    if len(payload_json.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("payload must be at most 64 KB of JSON.")
    cursor = connection.execute(
        "INSERT OR IGNORE INTO automation_events (owner_id, event_type, source, payload_json, "
        "dedupe_key, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (owner_id, event_type, source, payload_json, dedupe_key or uuid.uuid4().hex,
         stamp(utc_now())),
    )
    if not cursor.rowcount:
        return {"event_id": None, "duplicate": True, "runs_queued": 0}
    event_id = cursor.lastrowid
    queued = 0
    if source != "workflow":
        query = ("SELECT t.* FROM workflow_triggers t JOIN automation_configs c "
                 "ON c.id=t.workflow_config_id WHERE t.owner_id = ? AND t.enabled = 1 "
                 "AND c.enabled = 1 AND t.event_type = ?")
        values = [owner_id, event_type]
        if only_trigger_id is not None:
            query += " AND t.id = ?"
            values.append(only_trigger_id)
        for trigger in connection.execute(query + " ORDER BY t.id", values).fetchall():
            definition = json.loads(trigger["definition_json"])
            if trigger["kind"] == "event" and not event_matches(definition, event_type, payload):
                continue
            config = connection.execute(
                "SELECT * FROM automation_configs WHERE id = ?", (trigger["workflow_config_id"],)
            ).fetchone()
            inputs = error = None
            try:
                inputs = resolve_inputs(definition["inputs"], payload)
            except ValueError as exc:
                error = str(exc)
            try:
                enqueue_run(connection, config, trigger["kind"], inputs, trigger["id"],
                            event_id, error=error)
            except QueueFull:
                break
        queued = connection.execute(
            "SELECT COUNT(*) FROM automation_runs WHERE event_id = ? AND status = 'queued'",
            (event_id,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE automation_events SET runs_queued = ? WHERE id = ?", (queued, event_id)
        )
    return {"event_id": event_id, "duplicate": False, "runs_queued": queued}


def publish_email(connection: sqlite3.Connection, key: str, payload: dict) -> int:
    """Publish one received email to every account that claimed a recipient address."""
    recipients = payload.get("to", [])
    if not recipients:
        return 0
    marks = ", ".join("?" for _ in recipients)
    owners = connection.execute(
        f"SELECT DISTINCT owner_id FROM workflow_triggers WHERE event_type = ? "
        f"AND email_address IN ({marks})", [EMAIL_EVENT] + list(recipients),
    ).fetchall()
    for owner in owners:
        publish_event(connection, owner["owner_id"], EMAIL_EVENT, payload, "email",
                      dedupe_key=f"email:{key}")
    return len(owners)


def enqueue_due_schedules(connection: sqlite3.Connection, now: datetime) -> int:
    """Queue a run for each schedule that is due, then move it to its next time."""
    started = 0
    due = connection.execute(
        "SELECT t.* FROM workflow_triggers t JOIN automation_configs c "
        "ON c.id=t.workflow_config_id WHERE t.kind = 'schedule' AND t.enabled = 1 "
        "AND c.enabled = 1 AND t.next_run_at IS NOT NULL AND t.next_run_at <= ? "
        "ORDER BY t.next_run_at, t.id",
        (stamp(now),),
    ).fetchall()
    for trigger in due:
        definition = json.loads(trigger["definition_json"])
        config = connection.execute(
            "SELECT * FROM automation_configs WHERE id = ?", (trigger["workflow_config_id"],)
        ).fetchone()
        try:
            run_id = enqueue_run(
                connection, config, "schedule", resolve_inputs(definition["inputs"], None),
                trigger["id"], dedupe_key=f"schedule:{trigger['id']}:{trigger['next_run_at']}",
            )
        except QueueFull:
            # Leave the schedule due so it is tried again on the next pass.
            continue
        started += 1 if run_id else 0
        following = next_run(definition["schedule"],
                             datetime.fromisoformat(trigger["next_run_at"]), now)
        connection.execute(
            "UPDATE workflow_triggers SET next_run_at = ?, enabled = ? WHERE id = ?",
            (stamp(following) if following else None, int(following is not None), trigger["id"]),
        )
    return started


def skip_disabled_occurrences(connection: sqlite3.Connection, config_id: int) -> None:
    now = utc_now()
    for trigger in connection.execute(
        "SELECT id, definition_json, next_run_at FROM workflow_triggers "
        "WHERE workflow_config_id=? AND enabled=1 AND kind='schedule' AND next_run_at<=?",
        (config_id, stamp(now)),
    ).fetchall():
        following = next_run(json.loads(trigger["definition_json"])["schedule"],
                             datetime.fromisoformat(trigger["next_run_at"]), now)
        connection.execute(
            "UPDATE workflow_triggers SET next_run_at=?, enabled=? WHERE id=?",
            (stamp(following) if following else None, int(following is not None), trigger["id"]),
        )


def claim_next_run(connection: sqlite3.Connection, worker: str) -> Optional[sqlite3.Row]:
    """Atomically take the oldest waiting run whose workflow is not already running."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        run = connection.execute(
            "SELECT r.* FROM automation_runs AS r JOIN automation_configs c "
            "ON c.id=r.workflow_config_id AND c.owner_id=r.owner_id "
            "WHERE c.enabled=1 AND c.kind='workflow' AND r.status = 'queued' "
            "AND r.control_action IS NULL AND NOT EXISTS ("
            "  SELECT 1 FROM automation_runs AS busy WHERE "
            "busy.status = 'running' "
            "  AND busy.owner_id = r.owner_id AND busy.workflow_config_id = r.workflow_config_id"
            ") ORDER BY r.id LIMIT 1"
        ).fetchone()
        if run is not None:
            connection.execute(
                "UPDATE automation_runs SET status = 'running', started_at = COALESCE(started_at, ?), claimed_by = ? "
                "WHERE id = ?", (stamp(utc_now()), worker, run["id"]),
            )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return run


def finish_run(connection: sqlite3.Connection, run_id: int, status: str,
               outputs: Optional[dict] = None, steps: Optional[list] = None,
               error: Optional[str] = None) -> None:
    connection.execute(
        "UPDATE automation_runs SET status = ?, outputs_json = ?, steps_json = ?, error = ?, "
        "finished_at = ?, control_action = NULL WHERE id = ? AND status='running'",
        (status, _json(outputs) if outputs is not None else None,
         _json(steps) if steps is not None else None, error, stamp(utc_now()), run_id),
    )


def fail_interrupted_runs(connection: sqlite3.Connection, host: str,
                          is_alive: Callable[[int], bool]) -> int:
    """Mark runs whose worker process on this host has stopped as failed."""
    failed = 0
    for run in connection.execute(
        "SELECT id, claimed_by FROM automation_runs WHERE status = 'running'"
    ).fetchall():
        run_host, _, pid = (run["claimed_by"] or "").rpartition(":")
        if run_host == host and pid.isdigit() and not is_alive(int(pid)):
            finish_run(connection, run["id"], "failed", error=(
                "The worker stopped before this run finished. It was not restarted "
                "automatically because some steps may already have written data."
            ))
            failed += 1
    return failed


def prune_events(connection: sqlite3.Connection, keep_days: int = 30) -> None:
    now = utc_now()
    connection.execute(
        "DELETE FROM automation_events WHERE (archive_id IS NULL AND created_at < ?) "
        "OR (archive_id IS NOT NULL AND archive_expires_at <= ?)",
        (stamp(now - timedelta(days=keep_days)), stamp(now)),
    )
