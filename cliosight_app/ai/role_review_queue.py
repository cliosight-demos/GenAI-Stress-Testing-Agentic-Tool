"""Persistent queue for owner and supporting-role committee reviews."""

import hashlib
import importlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS role_evidence_reviews (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    owner_binding TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('cliosight', 'genai')),
    evidence_json TEXT NOT NULL,
    evidence_fingerprint TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN (
        'pending', 'reviewing', 'owner_approved', 'owner_rejected',
        'committee_approved', 'committee_rejected', 'error'
    )),
    reviewed_by TEXT,
    reviewed_at TEXT,
    result_json TEXT,
    error TEXT,
    claim TEXT,
    claimed_at TEXT
);
CREATE INDEX IF NOT EXISTS role_evidence_pending
    ON role_evidence_reviews(status, submitted_at);
CREATE TABLE IF NOT EXISTS role_evaluation_captures (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    owner_binding TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('cliosight', 'genai')),
    request_json TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'completed', 'cancelled', 'error')),
    claim TEXT,
    claimed_at TEXT,
    evidence_id TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS role_capture_pending
    ON role_evaluation_captures(status, submitted_at);
CREATE TABLE IF NOT EXISTS role_routing_settings (
    scope TEXT PRIMARY KEY CHECK(scope IN ('cliosight', 'genai')),
    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1))
);
"""


def path_for(database):
    return Path(database).parent / "role-reviews.sqlite3"


def connect(path):
    path = Path(path)
    if not path.exists():
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


def initialize(path):
    connection = connect(path)
    try:
        connection.executescript(SCHEMA)
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(role_evidence_reviews)")}
            if "owner_binding" not in columns:
                connection.execute("ALTER TABLE role_evidence_reviews ADD COLUMN owner_binding TEXT")
            if "origin" not in columns:
                connection.execute(
                    "ALTER TABLE role_evidence_reviews ADD COLUMN origin TEXT NOT NULL DEFAULT 'submitted'")
    finally:
        connection.close()


def stamp(now=None):
    value = now or datetime.now(timezone.utc)
    if value.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def routing_enabled(connection, scope):
    if scope not in ("cliosight", "genai"):
        raise ValueError("Invalid routing scope")
    row = connection.execute("SELECT enabled FROM role_routing_settings WHERE scope=?", (scope,)).fetchone()
    return bool(row["enabled"]) if row else True


def set_routing_enabled(connection, scope, enabled):
    if scope not in ("cliosight", "genai") or type(enabled) is not bool:
        raise ValueError("Invalid routing setting")
    with connection:
        connection.execute(
            "INSERT INTO role_routing_settings (scope, enabled) VALUES (?, ?) "
            "ON CONFLICT(scope) DO UPDATE SET enabled=excluded.enabled", (scope, int(enabled)),
        )


def owner_binding(owner):
    value = json.dumps([owner["id"], owner["username"], owner["password_hash"]], ensure_ascii=True)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def submit(connection, owner_id, binding, scope, evidence, evidence_fingerprint, *, now=None):
    identifier = uuid.uuid4().hex
    encoded = json.dumps(evidence, sort_keys=True, ensure_ascii=True, allow_nan=False)
    with connection:
        connection.execute(
            "INSERT INTO role_evidence_reviews "
            "(id, owner_id, owner_binding, scope, evidence_json, evidence_fingerprint, submitted_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            (identifier, owner_id, binding, scope, encoded, evidence_fingerprint, stamp(now)),
        )
    return identifier


def get(connection, identifier, owner_id, binding):
    row = connection.execute(
        "SELECT * FROM role_evidence_reviews WHERE id=? AND owner_id=? AND owner_binding=?",
        (identifier, owner_id, binding),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["evidence"] = json.loads(result.pop("evidence_json"))
    result_json = result.pop("result_json")
    result["result"] = json.loads(result_json) if result_json else None
    result.pop("claim")
    result.pop("owner_binding")
    return result


def list_reviews(connection, owner_id, binding, scope):
    return [dict(row) for row in connection.execute(
        "SELECT id, scope, evidence_fingerprint, submitted_at, status, reviewed_by, reviewed_at, error "
        "FROM role_evidence_reviews WHERE owner_id=? AND owner_binding=? AND scope=? "
        "ORDER BY submitted_at DESC LIMIT 50",
        (owner_id, binding, scope),
    )]


def approved_captured_profiles(connection, owner_id, binding, scope, contexts):
    routing = importlib.import_module("integrations.genai-stress-testing.cliosight.role_routing")
    missing = {_context_key(context) for context in contexts}
    profiles = []
    for row in connection.execute(
        "SELECT r.* FROM role_evidence_reviews r JOIN role_evaluation_captures c ON c.evidence_id=r.id "
        "WHERE r.owner_id=? AND r.owner_binding=? AND r.scope=? AND r.origin='captured' "
        "AND r.status IN ('owner_approved', 'committee_approved') "
        "AND c.owner_id=r.owner_id AND c.owner_binding=r.owner_binding AND c.scope=r.scope "
        "AND c.status='completed' ORDER BY r.reviewed_at DESC, r.id DESC",
        (owner_id, binding, scope),
    ):
        evidence = json.loads(row["evidence_json"])
        if routing.fingerprint(evidence) != row["evidence_fingerprint"]:
            raise ValueError("Captured role evidence no longer matches its approved fingerprint")
        key = _context_key(evidence["context"])
        if key not in missing:
            continue
        reviewer = row["reviewed_by"] if row["status"] == "owner_approved" else "ai_committee"
        profiles.append({"context": evidence["context"],
                         "cases": [{**case, "reviewed_by": reviewer} for case in evidence["cases"]],
                         "required_dimensions": evidence["required_dimensions"], "approved_by": reviewer})
        missing.remove(key)
        if not missing:
            break
    return profiles


def _context_key(context):
    return json.dumps(context, ensure_ascii=True, sort_keys=True, allow_nan=False)


def submit_capture(connection, owner_id, binding, scope, request):
    identifier = uuid.uuid4().hex
    with connection:
        connection.execute(
            "INSERT INTO role_evaluation_captures "
            "(id, owner_id, owner_binding, scope, request_json, submitted_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'queued')",
            (identifier, owner_id, binding, scope,
             json.dumps(request, ensure_ascii=True, sort_keys=True, allow_nan=False), stamp()),
        )
    return identifier


def get_capture(connection, identifier, owner_id, binding):
    row = connection.execute(
        "SELECT id, scope, submitted_at, status, evidence_id, error FROM role_evaluation_captures "
        "WHERE id=? AND owner_id=? AND owner_binding=?", (identifier, owner_id, binding),
    ).fetchone()
    return dict(row) if row is not None else None


def list_captures(connection, owner_id, binding, scope):
    return [dict(row) for row in connection.execute(
        "SELECT id, scope, submitted_at, status, evidence_id, error FROM role_evaluation_captures "
        "WHERE owner_id=? AND owner_binding=? AND scope=? ORDER BY submitted_at DESC LIMIT 50",
        (owner_id, binding, scope),
    )]


def cancel_capture(connection, identifier, owner_id, binding):
    with connection:
        return connection.execute(
            "UPDATE role_evaluation_captures SET status='cancelled', claim=NULL, request_json='{}' "
            "WHERE id=? AND owner_id=? AND owner_binding=? AND status IN ('queued', 'running')",
            (identifier, owner_id, binding),
        ).rowcount == 1


def claim_capture(connection, cliosight_owner, genai_owner, *, now=None):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id FROM role_evaluation_captures WHERE status='queued' "
            "AND ((scope='cliosight' AND owner_id=? AND owner_binding=?) "
            "OR (scope='genai' AND owner_id=? AND owner_binding=?)) "
            "ORDER BY submitted_at, id LIMIT 1",
            (*(cliosight_owner or (None, None)), *(genai_owner or (None, None))),
        ).fetchone()
        if row is None:
            return None
        token = uuid.uuid4().hex
        connection.execute("UPDATE role_evaluation_captures SET status='running', claim=?, claimed_at=? "
                           "WHERE id=? AND status='queued'", (token, stamp(now), row["id"]))
        return row["id"], token


def finish_capture(connection, identifier, token, evidence, evidence_fingerprint):
    review_id = uuid.uuid4().hex
    encoded = json.dumps(evidence, sort_keys=True, ensure_ascii=True, allow_nan=False)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT owner_id, owner_binding, scope FROM role_evaluation_captures "
            "WHERE id=? AND claim=? AND status='running'", (identifier, token),
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            "INSERT INTO role_evidence_reviews "
            "(id, owner_id, owner_binding, scope, evidence_json, evidence_fingerprint, submitted_at, status, origin) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 'captured')",
            (review_id, row["owner_id"], row["owner_binding"], row["scope"], encoded,
             evidence_fingerprint, stamp()),
        )
        connection.execute(
            "UPDATE role_evaluation_captures SET status='completed', claim=NULL, request_json='{}', evidence_id=? "
            "WHERE id=?",
            (review_id, identifier),
        )
    return review_id


def fail_capture(connection, identifier, token, message):
    with connection:
        connection.execute(
            "UPDATE role_evaluation_captures SET status='error', error=?, claim=NULL, request_json='{}' "
            "WHERE id=? AND claim=? AND status='running'", (message, identifier, token),
        )


def expire_captures(connection, *, now=None):
    current = datetime.now(timezone.utc) if now is None else now
    with connection:
        return connection.execute(
            "UPDATE role_evaluation_captures SET status='error', claim=NULL, request_json='{}', "
            "error='Evaluation was interrupted or timed out; it will not be retried automatically.' "
            "WHERE status='running' AND claimed_at<=?",
            (stamp(current - timedelta(hours=8)),),
        ).rowcount


def owner_decide(connection, identifier, owner_id, binding, username, expected, approved):
    if type(approved) is not bool:
        raise ValueError("Choose approve or reject")
    with connection:
        changed = connection.execute(
            "UPDATE role_evidence_reviews SET status=?, reviewed_by=?, reviewed_at=?, claim=NULL "
            "WHERE id=? AND owner_id=? AND owner_binding=? AND evidence_fingerprint=? "
            "AND status IN ('pending', 'reviewing', 'committee_approved', 'committee_rejected', 'error')",
            ("owner_approved" if approved else "owner_rejected", username, stamp(),
             identifier, owner_id, binding, expected),
        ).rowcount
    if not changed:
        raise ValueError("Evidence changed or is no longer awaiting owner review")


def claim_due(connection, cliosight_owner, genai_owner, *, now=None):
    current = datetime.now(timezone.utc) if now is None else now
    cutoff = stamp(current - timedelta(hours=24))
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id FROM role_evidence_reviews WHERE status='pending' AND submitted_at<=? "
            "AND ((scope='cliosight' AND owner_id=? AND owner_binding=?) "
            "OR (scope='genai' AND owner_id=? AND owner_binding=?)) "
            "ORDER BY submitted_at, id LIMIT 1",
            (cutoff, *(cliosight_owner or (None, None)), *(genai_owner or (None, None)))
        ).fetchone()
        if row is None:
            return None
        token = uuid.uuid4().hex
        connection.execute(
            "UPDATE role_evidence_reviews SET status='reviewing', claim=?, claimed_at=? "
            "WHERE id=? AND status='pending'",
            (token, stamp(current), row["id"]),
        )
        return row["id"], token


def still_claimed(connection, identifier, token):
    return connection.execute(
        "SELECT 1 FROM role_evidence_reviews WHERE id=? AND claim=? AND status='reviewing'",
        (identifier, token),
    ).fetchone() is not None


def record_progress(connection, identifier, token, reviews):
    with connection:
        changed = connection.execute(
            "UPDATE role_evidence_reviews SET result_json=? "
            "WHERE id=? AND claim=? AND status='reviewing'",
            (json.dumps({"review_type": "ai_committee", "reviews": reviews, "incomplete": True},
                        ensure_ascii=True, allow_nan=False), identifier, token),
        ).rowcount
    return changed == 1


def finish(connection, identifier, token, result):
    with connection:
        changed = connection.execute(
            "UPDATE role_evidence_reviews SET status=?, result_json=?, reviewed_at=?, claim=NULL "
            "WHERE id=? AND claim=? AND status='reviewing' AND evidence_fingerprint=?",
            ("committee_approved" if result["approved"] else "committee_rejected",
             json.dumps(result, ensure_ascii=True, allow_nan=False), stamp(), identifier, token,
             result["evidence_fingerprint"]),
        ).rowcount
    return changed == 1


def fail(connection, identifier, token, message):
    with connection:
        connection.execute(
            "UPDATE role_evidence_reviews SET status='error', error=?, claim=NULL "
            "WHERE id=? AND claim=? AND status='reviewing'",
            (message, identifier, token),
        )


def expire_interrupted(connection, *, now=None):
    current = datetime.now(timezone.utc) if now is None else now
    with connection:
        return connection.execute(
            "UPDATE role_evidence_reviews SET status='error', claim=NULL, "
            "error='Committee review was interrupted or timed out; it will not be retried automatically.' "
            "WHERE status='reviewing' AND claimed_at<=?",
            (stamp(current - timedelta(hours=2)),),
        ).rowcount
