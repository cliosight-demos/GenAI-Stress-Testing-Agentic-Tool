import csv
import hashlib
import hmac
import io
import importlib
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask, Response, abort, flash, g, has_request_context, jsonify, redirect, render_template, request,
    send_file, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

import sqlglot
import pandas as pd
from sqlglot import exp
from jsonschema import ValidationError
from sqlglot.errors import ParseError, TokenError

from a2a_reporting import baseline_report_label
from cliosight_app.automation import automation_events as events
from cliosight_app.accounts import account_backup
from cliosight_app.accounts import account_integrity
from cliosight_app.ai import ai_model_config
from cliosight_app.ai import agent_runtime
from cliosight_app.ai import role_review_queue
from cliosight_app.ai import role_capture
from cliosight_app.ai import role_selection
from cliosight_app.data import ml_storage
from cliosight_app.data import mysql_storage
from cliosight_app.notebooks import notebook_storage as notebooks
from cliosight_app.notebooks import jupyter_admin
from cliosight_app import security_settings
from cliosight_app.ai import summarization
from cliosight_app.genai import stress_aggregate
from cliosight_app.genai import stress_daily
from cliosight_app.genai import stress_pipeline
from cliosight_app.genai import stress_test_dataset
from cliosight_app.automation.automation_mail import ADDRESS_PATTERN, MailError, send_summary_email
from data_preparation import prepare_ml_splits, prepare_rows, quality_summary
from automation import validate_definition
from cliosight_app.automation.automation_config import DraftGenerationError, generate_config_draft, validate_config


ROOT = Path(__file__).resolve().parent
INSTANCE = Path(os.environ.get("CLIOSIGHT_INSTANCE", ROOT / "instance"))
INSTANCE.mkdir(mode=0o700, parents=True, exist_ok=True)
SECRET_PATH = INSTANCE / "secret.key"
if not SECRET_PATH.exists():
    try:
        fd = os.open(str(SECRET_PATH), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as secret_file:
            secret_file.write(secrets.token_hex(32))
    except FileExistsError:
        pass

app = Flask(__name__)
app.config.update(
    SECRET_KEY=SECRET_PATH.read_text(),
    DATABASE=str(INSTANCE / "app.sqlite3"),
    BACKUP_ARTIFACTS_DIR=str(INSTANCE / "account-backups"),
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
    MYSQL_INSTANCE=str(INSTANCE),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)
SECURITY = security_settings.load_settings()
app.config.update(
    ALLOW_REGISTRATION=SECURITY["ALLOW_REGISTRATION"],
    SESSION_COOKIE_SECURE=SECURITY["SESSION_COOKIE_SECURE"],
    PERMANENT_SESSION_LIFETIME=timedelta(hours=SECURITY["SESSION_HOURS"]),
    PUBLIC_LINK_DAYS=SECURITY["PUBLIC_LINK_DAYS"],
    LIMITS=SECURITY["LIMITS"],
    NOTEBOOK_LIMITS=SECURITY["NOTEBOOK_LIMITS"],
    EXTERNAL_API_HOSTS=SECURITY["EXTERNAL_API_HOSTS"],
)
if SECURITY["TRUSTED_PROXIES"]:
    # Behind the reverse proxy, take the visitor's address and https from its headers.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=SECURITY["TRUSTED_PROXIES"],
                            x_proto=SECURITY["TRUSTED_PROXIES"], x_host=SECURITY["TRUSTED_PROXIES"])
# Checked when a sign-in names an unknown user, so both cases take the same time.
DUMMY_PASSWORD_HASH = ("pbkdf2:sha256:1000000$vvoPaEPsfwlbnRyT$"
                       "4a7721ca0d956ab6b153d6446b9f9e52d14012995adaa2511d22b7786d35e100")


@app.errorhandler(HTTPException)
def handle_http_error(error):
    if request.path.startswith("/api/"):
        return jsonify(error=error.description), error.code
    return error


@app.errorhandler(mysql_storage.MySQLStorageError)
def handle_mysql_error(error):
    app.logger.error("MySQL storage error: %s", error)
    if request.path.startswith("/api/"):
        return jsonify(error=str(error)), 503
    return Response(f"MySQL storage error: {error}", status=503, mimetype="text/plain")


def db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def role_review_db():
    if "role_review_db" not in g:
        g.role_review_db = role_review_queue.connect(role_review_queue.path_for(app.config["DATABASE"]))
    return g.role_review_db


@app.teardown_appcontext
def close_db(error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()
    connection = g.pop("role_review_db", None)
    if connection is not None:
        connection.close()


def init_db():
    with app.app_context():
        db().executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS datasets (
                id INTEGER PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                content TEXT NOT NULL,
                draft TEXT,
                share_token TEXT UNIQUE,
                allow_public_sql INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS report_links (
                id INTEGER PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                url TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                source_dataset_id INTEGER REFERENCES datasets(id) ON DELETE SET NULL,
                name TEXT NOT NULL,
                content TEXT NOT NULL,
                share_token TEXT UNIQUE,
                allow_public_sql INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS automation_configs (
                id INTEGER PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                kind TEXT NOT NULL CHECK (kind IN ('trigger', 'job', 'workflow')),
                name TEXT NOT NULL,
                config_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(owner_id, kind, name)
            );
            CREATE TABLE IF NOT EXISTS notebooks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                content BLOB NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS notebooks_owner ON notebooks(owner_id);
            CREATE TABLE IF NOT EXISTS hidden_demo_notebooks (
                owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                PRIMARY KEY (owner_id, name)
            );
            DROP TABLE IF EXISTS notebook_launch_passwords;
        """)
        db().executescript(events.SCHEMA)
        db().executescript(summarization.SCHEMA)
        db().executescript(ml_storage.SCHEMA)
        role_review_queue.initialize(role_review_queue.path_for(app.config["DATABASE"]))
        db().execute("BEGIN IMMEDIATE")
        event_columns = {row["name"] for row in db().execute("PRAGMA table_info(automation_events)")}
        for column in ("archive_id", "archived_at", "archive_expires_at"):
            if column not in event_columns:
                db().execute(f"ALTER TABLE automation_events ADD COLUMN {column} TEXT")
        db().execute(
            "CREATE INDEX IF NOT EXISTS automation_events_archive "
            "ON automation_events(owner_id, archive_id, id)"
        )
        config_columns = {row["name"] for row in
                          db().execute("PRAGMA table_info(automation_configs)")}
        if "enabled" not in config_columns:
            db().execute("ALTER TABLE automation_configs ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        run_columns = {row["name"] for row in
                       db().execute("PRAGMA table_info(automation_runs)")}
        if "control_action" not in run_columns:
            db().execute("ALTER TABLE automation_runs ADD COLUMN control_action TEXT")
        db().execute("UPDATE automation_runs SET control_action=NULL WHERE control_action IS NOT NULL "
                     "AND status NOT IN ('queued','running')")
        columns = {row["name"] for row in db().execute("PRAGMA table_info(datasets)")}
        if "storage_backend" not in columns:
            db().execute("ALTER TABLE datasets ADD COLUMN storage_backend TEXT NOT NULL DEFAULT 'sqlite'")
        if "storage_key" not in columns:
            db().execute("ALTER TABLE datasets ADD COLUMN storage_key TEXT")
        if "stress_demo_scoreboard" not in columns:
            db().execute(
                "ALTER TABLE datasets ADD COLUMN stress_demo_scoreboard INTEGER NOT NULL DEFAULT 0 "
                "CHECK (stress_demo_scoreboard IN (0, 1))"
            )
        if db().execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stress_demo_scoreboard_sources'"
        ).fetchone():
            invalid = db().execute(
                "SELECT 1 FROM stress_demo_scoreboard_sources s LEFT JOIN datasets d ON d.id=s.dataset_id "
                "WHERE d.id IS NULL OR d.owner_id != s.owner_id LIMIT 1"
            ).fetchone()
            if invalid:
                raise ValueError("Invalid demo scoreboard dataset ownership")
            db().execute(
                "UPDATE datasets SET stress_demo_scoreboard=1 "
                "WHERE id IN (SELECT dataset_id FROM stress_demo_scoreboard_sources)"
            )
            db().execute("DROP TABLE stress_demo_scoreboard_sources")
        for item in db().execute("SELECT id, content FROM datasets WHERE storage_backend = 'sqlite'").fetchall():
            name = dataset_table_name(item["id"])
            existing = db().execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
            ).fetchone()
            if not existing:
                store_dataset_table(item["id"], item["content"])
        if "share_expires_at" not in columns:
            db().execute("ALTER TABLE datasets ADD COLUMN share_expires_at TEXT")
        report_columns = {row["name"] for row in db().execute("PRAGMA table_info(reports)")}
        if "saved_sql" not in report_columns:
            db().execute("ALTER TABLE reports ADD COLUMN saved_sql TEXT")
        if "share_expires_at" not in report_columns:
            db().execute("ALTER TABLE reports ADD COLUMN share_expires_at TEXT")
        if "source_backend" not in report_columns:
            db().execute("ALTER TABLE reports ADD COLUMN source_backend TEXT")
        if "stress_run_id" not in report_columns:
            db().execute("ALTER TABLE reports ADD COLUMN stress_run_id TEXT")
        db().execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS reports_stress_run "
            "ON reports(owner_id, stress_run_id) WHERE stress_run_id IS NOT NULL"
        )
        db().execute(
            "UPDATE reports SET source_backend = ("
            "SELECT storage_backend FROM datasets "
            "WHERE datasets.id = reports.source_dataset_id AND datasets.owner_id = reports.owner_id"
            ") WHERE source_backend IS NULL AND source_dataset_id IS NOT NULL"
        )
        # A report whose snapshot still equals its source dataset is exactly SELECT * FROM data.
        db().execute(
            "UPDATE reports SET saved_sql = 'SELECT * FROM data' "
            "WHERE saved_sql IS NULL AND source_dataset_id IS NOT NULL "
            "AND content = (SELECT content FROM datasets WHERE datasets.id = reports.source_dataset_id)"
        )
        db().commit()


def usage_limiter():
    return security_settings.UsageLimiter(Path(app.config["DATABASE"]).with_name("limits.sqlite3"))


def notebook_limits():
    configured = app.config["NOTEBOOK_LIMITS"]
    return {
        "count": min(configured["count"], notebooks.MAX_NOTEBOOKS),
        "storage_bytes": min(configured["storage_bytes"], notebooks.MAX_STORAGE),
        "file_bytes": min(configured["file_bytes"], notebooks.MAX_UPLOAD),
    }


def too_many_requests(message, retry_after):
    if request.path.startswith("/api/"):
        response = jsonify(error=message)
    else:
        response = Response(message, mimetype="text/plain")
    response.status_code = 429
    response.headers["Retry-After"] = str(retry_after)
    return response


@app.before_request
def canonical_local_browser_host():
    if (SECURITY["HOSTED"] or app.config["SESSION_COOKIE_SECURE"]
            or request.method not in ("GET", "HEAD") or request.scheme != "http"
            or request.remote_addr not in ("127.0.0.1", "::1")
            or request.host.lower() != "localhost:5000" or request.path.startswith("/api/")
            or not any(mime == "text/html" and quality > 0
                       for mime, quality in request.accept_mimetypes)):
        return None
    return redirect(urlparse(request.url)._replace(netloc="127.0.0.1:5000").geturl())


@app.before_request
def enforce_usage_limits():
    # Static files are tiny; the worker's in-process calls are already trusted.
    if request.endpoint == "static" or request.environ.get("cliosight.workflow_run"):
        return None
    limits = app.config["LIMITS"]
    if "user_id" in session:
        key, kind = f"account:{session['user_id']}", "account"
    else:
        key, kind = f"address:{request.remote_addr or 'unknown'}", "address"
    checks = [(key + ":requests", limits[kind + "_requests_per_minute"])]
    endpoint_limit = security_settings.ENDPOINT_REQUESTS_PER_MINUTE.get(request.endpoint)
    if endpoint_limit:
        scope = key
        if request.endpoint == "api_automation_webhook":
            # One webhook is capped as a whole, whichever addresses call it.
            token = (request.view_args or {}).get("token", "")
            scope = "webhook:" + hashlib.sha256(token.encode()).hexdigest()[:24]
        checks.append((f"{scope}:{request.endpoint}", endpoint_limit))
    try:
        limiter = usage_limiter()
        accepted, retry_after = limiter.add(
            key + ":bytes", 3600, request.content_length or 0,
            limits[kind + "_bytes_per_hour"],
        )
        if not accepted:
            return too_many_requests(
                "The hourly data transfer limit has been reached. Try again later.", retry_after)
        for name, limit in checks:
            accepted, retry_after = limiter.add(name, 60, 1, limit)
            if not accepted:
                return too_many_requests("Too many requests. Try again shortly.", retry_after)
    except sqlite3.Error:
        # A broken counter file must not take the whole app down.
        app.logger.exception("Usage limits could not be checked.")
        return None
    g.usage_key = key
    g.usage_transfer_limit = limits[kind + "_bytes_per_hour"]
    return None


@app.after_request
def finish_response(response):
    key = g.pop("usage_key", None)
    if key is not None:
        size = response.content_length
        if size is None:
            size = response.calculate_content_length() or 0
        try:
            accepted, retry_after = usage_limiter().add(
                key + ":bytes", 3600, size, g.pop("usage_transfer_limit", 0)
            )
            if not accepted:
                # Do not send a response that would take the account/address over
                # its data cap. The request itself was counted before routing.
                response.close()
                response = too_many_requests(
                    "The hourly data transfer limit has been reached. Try again later.",
                    retry_after,
                )
        except sqlite3.Error:
            app.logger.exception("Usage could not be recorded.")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    # Public links carry their secret in the address, so never pass it on as a referrer.
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", security_settings.CONTENT_SECURITY_POLICY)
    if request.endpoint != "static":
        response.headers.setdefault("Cache-Control", "no-store")
    if app.config["SESSION_COOKIE_SECURE"]:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


@app.before_request
def csrf_protection():
    if request.endpoint in ("save_notebook", "api_save_notebook"):
        # Leave room for multipart headers without raising the limit for other routes.
        request.max_content_length = notebook_limits()["file_bytes"] + 64 * 1024
    # Webhook callers have no browser session; they are checked by signature instead.
    if request.endpoint == "api_automation_webhook":
        return
    if request.endpoint == "cliosight_a2a_reporting.handle_jsonrpc":
        try:
            owner = db().execute(
                "SELECT 1 FROM users WHERE id=?", (app.config["A2A_REPORT_OWNER_ID"],)
            ).fetchone()
        except sqlite3.Error:
            app.logger.exception("Could not verify the A2A reporting owner.")
            return Response("A2A reporting owner unavailable.", status=503, mimetype="text/plain")
        if owner is None:
            return Response("A2A reporting owner unavailable.", status=503, mimetype="text/plain")
        return
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        token = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        if not secrets.compare_digest(session["csrf"], token):
            abort(400, "Invalid CSRF token.")


@app.context_processor
def template_helpers():
    return {"csrf_token": session.get("csrf", ""),
            "allow_registration": app.config["ALLOW_REGISTRATION"]}


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            if request.path.startswith("/api/"):
                return jsonify(error="Authentication required."), 401
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped


def stress_report_summaries(owner_id):
    path = app.config.get("A2A_REPORTING_DATABASE")
    if path is None:
        return None
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute(
            "SELECT task_id, created_at, json_extract(payload_json, '$.workload'), "
            "json_extract(payload_json, '$.model'), json_extract(payload_json, '$.failure_count'), "
            "json_extract(payload_json, '$.test_count'), payload_json FROM a2a_reporting_tasks "
            "WHERE owner_id = ? ORDER BY created_at DESC, task_id DESC",
            (owner_id,),
        )
        return [{"id": task_id, "created_at": created_at, "workload": workload,
                 "model": model, "failure_count": failures, "test_count": count,
                 "baseline_label": baseline_report_label(json.loads(payload_json))}
                for task_id, created_at, workload, model, failures, count, payload_json in rows]


@app.get("/stress-reports")
@login_required
def stress_reports():
    try:
        reports = stress_report_summaries(session["user_id"])
    except (sqlite3.Error, ValueError):
        app.logger.exception("Could not read stress-test reports.")
        abort(503, "Stress-test reports are unavailable.")
    return render_template("stress_reports.html", reports=reports)


@app.get("/stress-scoreboard")
@login_required
def stress_scoreboard():
    return render_template("stress_scoreboard.html")


@app.get("/api/stress-scoreboard")
@login_required
def api_stress_scoreboard():
    path = app.config.get("A2A_REPORTING_DATABASE")
    if path is None:
        abort(503, "The stress-test reporting receiver is not configured.")
    try:
        with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as connection:
            rows = connection.execute(
                "SELECT task_id, created_at, json_extract(payload_json, '$.run_id'), "
                "json_extract(payload_json, '$.model'), json_extract(payload_json, '$.period_end'), "
                "json_extract(payload_json, '$.test_count'), json_extract(payload_json, '$.failure_count') "
                "FROM a2a_reporting_tasks WHERE owner_id = ? "
                "AND json_extract(payload_json, '$.schema_version') = 3 "
                "ORDER BY created_at DESC, task_id DESC",
                (session["user_id"],),
            ).fetchall()
        results = []
        for task_id, received, run_id, model, day, tests, failures in rows:
            if (not all(isinstance(value, str) and value for value in (task_id, received, run_id, model, day))
                    or type(tests) is not int or type(failures) is not int
                    or tests < 1 or not 0 <= failures <= tests):
                raise ValueError("Invalid stored complete-run metrics")
            results.append({
                "task_id": task_id, "received_at": received, "run_id": run_id,
                "model": model, "day": day, "passed": tests - failures,
                "tests": tests, "score_percent": round(100 * (tests - failures) / tests, 2),
                "report_url": url_for("stress_report_detail", task_id=task_id),
            })
        groups = []
        sources = db().execute(
            "SELECT id, content, storage_backend FROM datasets "
            "WHERE owner_id=? AND stress_demo_scoreboard=1 ORDER BY id",
            (session["user_id"],),
        ).fetchall()
        for source in sources:
            if source["storage_backend"] != "sqlite":
                raise ValueError("Demo scoreboard dataset must use SQLite")
            headers, summary_rows = parse_csv(source["content"])
            if headers != list(stress_test_dataset.DEMO_SUMMARY_COLUMNS):
                raise ValueError("Invalid demo scoreboard dataset schema")
            for values in summary_rows:
                row = dict(zip(headers, values))
                day = datetime.strptime(row["date"], "%Y-%m-%d").date().isoformat()
                if day != row["date"] or not all(
                    row[key].strip() for key in ("date_note", "model", "difficulty", "difficulty_source", "language")
                ):
                    raise ValueError("Invalid demo scoreboard group")
                passed, failed, tests = (int(row[key]) for key in ("passed", "failed", "tests"))
                if passed < 0 or failed < 0 or tests < 1 or passed + failed != tests:
                    raise ValueError("Invalid demo scoreboard counts")
                score = round(100 * passed / tests, 2)
                if float(row["pass_percent"]) != score:
                    raise ValueError("Invalid demo scoreboard percentage")
                groups.append({
                    "day": day, "model": row["model"], "difficulty": row["difficulty"],
                    "language": row["language"], "passed": passed, "tests": tests,
                    "score_percent": score,
                    "report_url": url_for("dataset", dataset_id=source["id"]),
                })
    except (sqlite3.Error, ValueError):
        app.logger.exception("Could not read the stress-test scoreboard.")
        abort(503, "The stress-test scoreboard is unavailable.")
    response = jsonify(runs=results, demo_groups=groups)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/python-sdk")
def python_sdk_docs():
    return render_template("python_sdk.html")


@app.get("/project-overview")
def project_overview():
    return render_template("project_overview.html")


@app.get("/python-sdk/scoreboard.ipynb")
def scoreboard_notebook():
    return send_file(ROOT / "notebooks" / "genai_scoreboard.ipynb", as_attachment=True,
                     download_name="genai_scoreboard.ipynb")


@app.get("/stress-reports/<task_id>")
@login_required
def stress_report_detail(task_id):
    path = app.config.get("A2A_REPORTING_DATABASE")
    if path is None:
        abort(404)
    try:
        with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as connection:
            row = connection.execute(
                "SELECT payload_json, artifact_text, created_at FROM a2a_reporting_tasks "
                "WHERE owner_id = ? AND task_id = ?",
                (session["user_id"], task_id),
            ).fetchone()
        if row is None:
            abort(404)
        payload = json.loads(row[0])
    except (sqlite3.Error, ValueError):
        app.logger.exception("Could not read the stress-test report.")
        abort(503, "Stress-test report is unavailable.")
    return render_template("stress_report_detail.html", payload=payload, report=row[1], created_at=row[2],
                           baseline_label=baseline_report_label(payload))


def emit_event(owner_id, event_type, payload):
    """Record a data change in the caller's open transaction and queue matching workflows."""
    source = "workflow" if has_request_context() and request.environ.get("cliosight.workflow_run") else "app"
    db().execute("SAVEPOINT automation_event")
    try:
        events.publish_event(db(), owner_id, event_type, payload, source)
    except Exception:
        # An automation problem must never block the data change itself.
        db().execute("ROLLBACK TO automation_event")
        app.logger.exception("Could not publish %s event.", event_type)
    db().execute("RELEASE automation_event")


def public_link_settings(item):
    """Token and expiry for a new or renewed public link."""
    now = events.stamp(events.utc_now())
    expired = item["share_expires_at"] is not None and item["share_expires_at"] <= now
    # An expired link gets a fresh address rather than coming back to life.
    token = item["share_token"] if item["share_token"] and not expired else secrets.token_urlsafe(32)
    days = app.config["PUBLIC_LINK_DAYS"]
    expires = events.stamp(events.utc_now() + timedelta(days=days)) if days else None
    message = "Public sharing settings updated."
    if expires:
        message += f" The link expires on {expires[:10]} (UTC); update sharing to renew it."
    return token, expires, message


def live_link_condition():
    if app.config["PUBLIC_LINK_DAYS"]:
        return "(share_expires_at IS NOT NULL AND share_expires_at > ?)"
    return "(share_expires_at IS NULL OR share_expires_at > ?)"


def owned_dataset(dataset_id):
    item = db().execute(
        "SELECT * FROM datasets WHERE id = ? AND owner_id = ?",
        (dataset_id, session["user_id"]),
    ).fetchone()
    if item is None:
        abort(404)
    return item


def saved_dataset_content(item):
    if item["storage_backend"] == "mysql":
        return mysql_storage.read(app.config["MYSQL_INSTANCE"], item["storage_key"])
    return item["content"]


def compare_numbers_numerically(sql, dialect):
    """Compare text-stored values numerically when a query uses a numeric literal."""
    try:
        expression = sqlglot.parse_one(sql, read=dialect)
    except (ParseError, TokenError, ValueError):
        return sql
    scopes = list(expression.find_all(exp.Where, exp.Having))
    scopes.extend(join.args.get("on") for join in expression.find_all(exp.Join) if join.args.get("on"))
    changed = False

    def numeric(node):
        return isinstance(node, exp.Literal) and node.is_number

    def cast_side(node, side):
        nonlocal changed
        subject = node.args.get(side)
        if subject is not None and not isinstance(subject, exp.Cast):
            node.set(side, exp.cast(subject.copy(), "DOUBLE"))
            changed = True

    for scope in scopes:
        for node in list(scope.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ)):
            if numeric(node.args.get("expression")):
                cast_side(node, "this")
            elif numeric(node.args.get("this")):
                cast_side(node, "expression")
        for node in list(scope.find_all(exp.Between)):
            if numeric(node.args.get("low")) and numeric(node.args.get("high")):
                cast_side(node, "this")
        for node in list(scope.find_all(exp.In)):
            values = node.expressions
            if values and all(numeric(value) for value in values):
                cast_side(node, "this")
    return expression.sql(dialect=dialect) if changed else sql


def query_dataset(item, sql, writable=False, use_draft=False, result_limit=500):
    sql = compare_numbers_numerically(sql, "mysql" if item["storage_backend"] == "mysql" else "sqlite")
    if item["storage_backend"] == "mysql":
        draft = parse_csv(item["draft"]) if use_draft and item["draft"] is not None else None
        return mysql_storage.query(app.config["MYSQL_INSTANCE"], item["storage_key"], sql,
                                   writable=writable, draft=draft, result_limit=result_limit)
    if not use_draft:
        content = dataset_table_csv(item["id"])
    else:
        content = item["draft"] if item["draft"] is not None else item["content"]
    return query_csv(content, sql, writable=writable, result_limit=result_limit)


def parse_csv(content):
    try:
        rows = list(csv.reader(io.StringIO(content, newline=""), strict=True))
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV: {exc}") from exc
    if not rows or not rows[0]:
        raise ValueError("CSV must have a header row.")
    headers = rows[0]
    if any(not name.strip() or "\x00" in name for name in headers):
        raise ValueError("CSV headers cannot be empty.")
    if len({name.casefold() for name in headers}) != len(headers):
        raise ValueError("CSV headers must be unique.")
    if len(headers) > 200:
        raise ValueError("CSV cannot have more than 200 columns.")
    if any(len(row) != len(headers) for row in rows[1:]):
        raise ValueError("Every CSV row must have the same number of columns as the header.")
    return headers, rows[1:]


def read_upload(upload):
    if not upload or not upload.filename or not upload.filename.lower().endswith(".csv"):
        raise ValueError("Choose a CSV file.")
    try:
        content = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("CSV must be encoded as UTF-8.") from exc
    parse_csv(content)
    return content


def quote_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def dataset_table_name(dataset_id):
    return f"dataset_{int(dataset_id)}"


def store_dataset_table(dataset_id, content):
    headers, rows = parse_csv(content)
    table = quote_identifier(dataset_table_name(dataset_id))
    columns = ", ".join(f"{quote_identifier(header)} TEXT" for header in headers)
    db().execute(f"DROP TABLE IF EXISTS {table}")
    db().execute(f"CREATE TABLE {table} ({columns})")
    placeholders = ", ".join("?" for _ in headers)
    db().executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)


def dataset_table_csv(dataset_id):
    table = quote_identifier(dataset_table_name(dataset_id))
    cursor = db().execute(f"SELECT * FROM {table}")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([column[0] for column in cursor.description])
    writer.writerows(cursor)
    return output.getvalue()


SAFE_FUNCTIONS = {
    "abs", "avg", "coalesce", "count", "glob", "ifnull", "instr",
    "length", "like", "lower", "ltrim", "max", "min", "nullif",
    "replace", "round", "rtrim", "substr", "substring", "sum", "total",
    "trim", "typeof", "upper",
}


def query_csv(content, sql, writable=False, result_limit=500):
    sql = compare_numbers_numerically(sql, "sqlite")
    if not sql.strip() or len(sql) > 10000:
        raise ValueError("Enter a SQL statement of at most 10,000 characters.")
    headers, rows = parse_csv(content)
    connection = sqlite3.connect(":memory:", isolation_level=None)
    try:
        columns = ", ".join(f"{quote_identifier(header)} TEXT" for header in headers)
        connection.execute(f"CREATE TABLE data ({columns})")
        placeholders = ", ".join("?" for _ in headers)
        connection.executemany(f"INSERT INTO data VALUES ({placeholders})", rows)
        changed = False

        def authorize(action, arg1, arg2, database, source):
            nonlocal changed
            if action == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                return sqlite3.SQLITE_OK if arg1 == "data" and database == "main" else sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION:
                return sqlite3.SQLITE_OK if (arg2 or "").lower() in SAFE_FUNCTIONS else sqlite3.SQLITE_DENY
            if writable and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                if arg1 == "data" and database == "main":
                    changed = True
                    return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        connection.set_authorizer(authorize)
        deadline = time.monotonic() + 2
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        try:
            cursor = connection.execute(sql)
            result_headers = [column[0] for column in cursor.description] if cursor.description else []
            result_rows = cursor.fetchmany(result_limit + 1) if cursor.description else []
            truncated = len(result_rows) > result_limit
            result_rows = result_rows[:result_limit]
            updated = None
            if changed:
                connection.set_progress_handler(None, 0)
                output = io.StringIO(newline="")
                writer = csv.writer(output)
                writer.writerow(headers)
                writer.writerows(connection.execute("SELECT * FROM data"))
                updated = output.getvalue()
                if len(updated.encode("utf-8")) > 5 * 1024 * 1024:
                    raise ValueError("The edited CSV exceeds the 5 MB limit.")
            return result_headers, result_rows, truncated, updated
        except sqlite3.Error as exc:
            raise ValueError(f"SQL error: {exc}") from exc
    finally:
        connection.close()


def create_dataset_record(name, content, owner_id, database_id="sqlite", storage_key=None):
    cursor = db().execute(
        "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) VALUES (?, ?, ?, ?, ?)",
        (owner_id, name, content, database_id, storage_key),
    )
    if database_id == "mysql":
        headers, rows = parse_csv(content)
        mysql_storage.create(app.config["MYSQL_INSTANCE"], storage_key, headers, rows)
    else:
        store_dataset_table(cursor.lastrowid, content)
    emit_event(owner_id, "dataset.created",
               {"dataset_id": cursor.lastrowid, "name": name, "database_id": database_id})
    return cursor.lastrowid


def stress_run_report_name(payload):
    completed = max(datetime.fromisoformat(record["completed_at"]) for record in payload["records"])
    levels = {record.get("rule_difficulty") for record in payload["records"]}
    labels = {"easy": "Easy", "medium": "Medium", "hard": "Hard", "custom": "Existing rules", None: "Unspecified"}
    level = labels[next(iter(levels))] if len(levels) == 1 else "Mixed"
    label = baseline_report_label(payload)
    prefix = label + " - " if label else ""
    return "%s%s - %s - %s" % (prefix, completed.isoformat(timespec="seconds"), payload["model"], level)


def import_stress_test_report(owner_id, payload):
    name = "GenAI stress test results - %s.csv" % payload["period_end"]
    new_rows = stress_test_dataset.rows_for_report(payload)
    with db():
        db().execute("BEGIN IMMEDIATE")
        matches = db().execute(
            "SELECT * FROM datasets WHERE owner_id = ? AND name = ? ORDER BY id",
            (owner_id, name),
        ).fetchall()
        if len(matches) > 1:
            raise ValueError("Multiple stress-test datasets have the same date and name.")
        if not matches:
            content = stress_test_dataset.write_csv(new_rows)
            if len(content.encode("utf-8")) > 5 * 1024 * 1024:
                raise ValueError("The daily stress-test dataset would exceed 5 MB.")
            dataset_id = create_dataset_record(name, content, owner_id)
        else:
            item = matches[0]
            dataset_id = item["id"]
            if item["storage_backend"] != "sqlite":
                raise ValueError("The daily stress-test dataset must use SQLite.")
            headers, rows = parse_csv(item["content"])
            if headers == list(stress_test_dataset.LEGACY_COLUMNS):
                if item["draft"] is not None:
                    raise ValueError("Save or discard the daily dataset's working copy before importing.")
                rows = stress_test_dataset.upgrade_legacy_rows(rows)
                content = stress_test_dataset.write_csv(rows)
                if len(content.encode("utf-8")) > 5 * 1024 * 1024:
                    raise ValueError("The daily stress-test dataset would exceed 5 MB.")
                store_dataset_table(dataset_id, content)
                db().execute("UPDATE datasets SET content = ? WHERE id = ?", (content, dataset_id))
                emit_event(owner_id, "dataset.updated", {"dataset_id": dataset_id, "name": name})
                headers = list(stress_test_dataset.COLUMNS)
            if headers != list(stress_test_dataset.COLUMNS):
                raise ValueError("The daily stress-test dataset has an incompatible schema.")
            matching = [row for row in rows if row[0] == payload["run_id"]]
            if matching:
                if sorted(matching) != sorted(new_rows):
                    raise ValueError("The daily dataset contains a different or incomplete report.")
            else:
                if item["draft"] is not None:
                    raise ValueError("Save or discard the daily dataset's working copy before importing.")
                content = stress_test_dataset.write_csv(rows + new_rows)
                if len(content.encode("utf-8")) > 5 * 1024 * 1024:
                    raise ValueError("The daily stress-test dataset would exceed 5 MB.")
                store_dataset_table(dataset_id, content)
                db().execute("UPDATE datasets SET content = ? WHERE id = ?", (content, dataset_id))
                emit_event(owner_id, "dataset.updated", {"dataset_id": dataset_id, "name": name})
        if payload["schema_version"] == 3:
            run_content = stress_test_dataset.write_csv(new_rows)
            saved = db().execute(
                "SELECT * FROM reports WHERE owner_id=? AND stress_run_id=?",
                (owner_id, payload["run_id"]),
            ).fetchone()
            if saved:
                saved_headers, saved_rows = parse_csv(saved["content"])
                if saved_headers == list(stress_test_dataset.LEGACY_COLUMNS):
                    saved_content = stress_test_dataset.write_csv(stress_test_dataset.upgrade_legacy_rows(saved_rows))
                else:
                    saved_content = saved["content"]
                if saved["source_dataset_id"] != dataset_id or saved_content != run_content:
                    raise ValueError("The existing run report has changed or has a different source.")
            else:
                report_name = stress_run_report_name(payload)
                report_id = create_report_record(
                    owner_id, dataset_id, report_name, run_content,
                )
                db().execute(
                    "UPDATE reports SET stress_run_id=?, saved_sql=? WHERE id=?",
                    (payload["run_id"], "SELECT * FROM data WHERE report_run_id = '%s'" % payload["run_id"],
                     report_id),
                )


def backfill_stress_test_reports(owner_id):
    import a2a_reporting

    path = app.config.get("A2A_REPORTING_DATABASE")
    if path is None or app.config.get("A2A_REPORT_OWNER_ID") != owner_id:
        raise ValueError("A2A reporting is not configured for this owner.")
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute(
            "SELECT payload_json FROM a2a_reporting_tasks WHERE owner_id = ? ORDER BY created_at, task_id",
            (owner_id,),
        ).fetchall()
    for (payload_json,) in rows:
        import_stress_test_report(owner_id, a2a_reporting.validate_report(json.loads(payload_json)))
    return len(rows)


def persist_dataset(name, content, owner_id, database_id="sqlite", report_name=None):
    if database_id not in ("sqlite", "mysql"):
        raise ValueError("Database must be sqlite or mysql.")
    key = uuid.uuid4().hex if database_id == "mysql" else None
    mysql_created = False
    try:
        with db():
            dataset_id = create_dataset_record(name, content, owner_id, database_id, key)
            mysql_created = database_id == "mysql"
            report_id = None
            if report_name is not None:
                report_id = create_report_record(owner_id, dataset_id, report_name, content)
        return dataset_id, report_id
    except sqlite3.Error:
        if mysql_created:
            mysql_storage.remove(app.config["MYSQL_INSTANCE"], key)
        raise


def create_report_record(owner_id, dataset_id, report_name, content):
    source = db().execute(
        "SELECT storage_backend FROM datasets WHERE id=? AND owner_id=?", (dataset_id, owner_id)
    ).fetchone()
    if source is None:
        raise ValueError("Report source dataset not found.")
    cursor = db().execute(
        "INSERT INTO reports (owner_id, source_dataset_id, name, content, saved_sql, source_backend) "
        "VALUES (?, ?, ?, ?, 'SELECT * FROM data', ?)",
        (owner_id, dataset_id, report_name, content, source["storage_backend"]),
    )
    report_id = cursor.lastrowid
    emit_event(owner_id, "report.created",
               {"report_id": report_id, "name": report_name, "dataset_id": dataset_id})
    return report_id


def create_dataset(upload, owner_id, database_id="sqlite"):
    content = read_upload(upload)
    name = Path(upload.filename).name
    dataset_id, _ = persist_dataset(name, content, owner_id, database_id)
    return dataset_id


@app.route("/")
@login_required
def home():
    datasets = db().execute(
        "SELECT * FROM datasets WHERE owner_id = ? ORDER BY id DESC", (session["user_id"],)
    ).fetchall()
    links = db().execute(
        "SELECT * FROM report_links WHERE owner_id = ? ORDER BY id DESC", (session["user_id"],)
    ).fetchall()
    reports = db().execute(
        "SELECT * FROM reports WHERE owner_id = ? ORDER BY id DESC", (session["user_id"],)
    ).fetchall()
    lab = local_lab_url()
    demos = visible_demo_notebooks()
    saved_notebooks = notebook_list()
    limits = notebook_limits()
    return render_template("home.html", datasets=datasets, links=links, reports=reports,
                           database_backends={item["storage_backend"] for item in datasets},
                           notebooks=saved_notebooks, notebook_limit=limits["count"],
                           notebook_file_limit_kib=limits["file_bytes"] // 1024,
                           notebook_count=len(saved_notebooks),
                           lab=lab, demos=demos,
                           is_primary_admin=db().execute(
                               "SELECT MIN(id) FROM users").fetchone()[0] == session["user_id"])


@app.post("/database-export/<backend>")
@login_required
def download_database_export(backend):
    if backend not in ("sqlite", "mysql"):
        abort(404)
    if db().execute(
        "SELECT 1 FROM datasets WHERE owner_id=? AND storage_backend=? LIMIT 1",
        (session["user_id"], backend),
    ).fetchone() is None:
        abort(404)
    try:
        content = account_backup.build_database_export(
            app.config["DATABASE"], session["user_id"], backend,
            mysql_dataset_reader=lambda key: mysql_storage.read(app.config["MYSQL_INSTANCE"], key),
        )
    except (account_backup.BackupError, sqlite3.Error, mysql_storage.MySQLStorageError):
        app.logger.exception("Database export could not be completed.")
        return Response("The database export could not be completed. Check database availability "
                        "and server logs.",
                        status=503, mimetype="text/plain")
    return send_file(io.BytesIO(content), mimetype="application/zip", as_attachment=True,
                     download_name=f"cliosight-{backend}-datasets.zip")


BACKUP_ARTIFACT_ID = re.compile(r"^[0-9a-f]{32}$")
MAX_ACCOUNT_BACKUP_STORAGE_BYTES = 2 * 1024 * 1024 * 1024


def _account_backup_directory(owner_id, create=False):
    root = Path(app.config["BACKUP_ARTIFACTS_DIR"]).expanduser()
    if root.is_symlink():
        raise account_backup.BackupError("Backup storage cannot be a symbolic link.")
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not root.exists() and not create:
        return None
    if root.is_symlink() or not root.is_dir():
        raise account_backup.BackupError("Private backup storage is unavailable.")
    if stat.S_IMODE(root.stat().st_mode) & 0o077:
        raise account_backup.BackupError("Backup storage permissions are not private.")
    directory = root / str(owner_id)
    if directory.is_symlink():
        raise account_backup.BackupError("Account backup storage cannot be a symbolic link.")
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        if create:
            raise account_backup.BackupError("Private account backup storage is unavailable.")
        return None
    if stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise account_backup.BackupError("Account backup storage permissions are not private.")
    if directory.resolve().parent != root.resolve():
        raise account_backup.BackupError("Account backup storage is outside its private root.")
    return directory


def _backup_metadata_signature(metadata):
    canonical = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(str(app.config["SECRET_KEY"]).encode("utf-8"), canonical, hashlib.sha256).hexdigest()


def _read_account_backup(owner_id, backup_id):
    if not isinstance(backup_id, str) or not BACKUP_ARTIFACT_ID.fullmatch(backup_id):
        abort(404)
    directory = _account_backup_directory(owner_id)
    if directory is None:
        abort(404)
    artifact = directory / (backup_id + ".zip")
    metadata_file = directory / (backup_id + ".json")
    try:
        if artifact.is_symlink() or metadata_file.is_symlink():
            raise account_backup.BackupError("Backup artifact path is invalid.")
        artifact_stat = artifact.stat()
        if not stat.S_ISREG(artifact_stat.st_mode) or artifact_stat.st_size > account_backup.MAX_ARCHIVE_BYTES:
            raise account_backup.BackupError("Backup artifact size or type is invalid.")
        stored = json.loads(metadata_file.read_text(encoding="utf-8"))
        signed = {key: stored[key] for key in ("id", "created_at", "size_bytes", "sha256")}
        if (set(stored) != set(signed) | {"auth_tag"}
                or type(signed["size_bytes"]) is not int or signed["size_bytes"] < 1
                or signed["id"] != backup_id
                or signed["size_bytes"] != artifact_stat.st_size
                or not isinstance(signed["created_at"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", signed["sha256"])
                or not isinstance(stored["auth_tag"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", stored["auth_tag"])
                or not hmac.compare_digest(stored["auth_tag"], _backup_metadata_signature(signed))):
            raise account_backup.BackupError("Backup artifact metadata failed authentication.")
        payload = artifact.read_bytes()
        if hashlib.sha256(payload).hexdigest() != signed["sha256"]:
            raise account_backup.BackupError("Backup artifact checksum mismatch.")
        verification = account_backup.verify_account_backup(payload)
        if verification["scope"] != "registered_account_database_data":
            raise account_backup.BackupError("Unsupported backup artifact scope.")
        return signed, payload, verification
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, account_backup.BackupError):
            raise
        raise account_backup.BackupError("Backup artifact could not be verified.") from exc


@contextmanager
def _account_backup_storage_lock(directory):
    try:
        import fcntl
    except ImportError as exc:
        raise account_backup.BackupError(
            "Cross-process backup storage locking is unavailable."
        ) from exc

    lock_path = directory / ".lock"
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        raise account_backup.BackupError(
            "The account backup storage lock is unavailable."
        ) from exc
    try:
        lock_stat = os.fstat(descriptor)
        if (not stat.S_ISREG(lock_stat.st_mode)
                or stat.S_IMODE(lock_stat.st_mode) & 0o077):
            raise account_backup.BackupError(
                "The account backup storage lock is not private."
            )
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            raise account_backup.BackupError(
                "The account backup storage lock could not be acquired."
            ) from exc
        yield
    finally:
        os.close(descriptor)


def _list_account_backups_unlocked(owner_id, directory):
    names = set()
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_file():
            raise account_backup.BackupError("Backup storage contains an unsupported entry.")
        if path.name == ".lock":
            if stat.S_IMODE(path.stat().st_mode) & 0o077:
                raise account_backup.BackupError(
                    "The account backup storage lock is not private."
                )
            continue
        if path.suffix not in (".zip", ".json") or not BACKUP_ARTIFACT_ID.fullmatch(path.stem):
            raise account_backup.BackupError("Backup storage contains an unsupported entry.")
        names.add(path.stem)
    backups = []
    for backup_id in sorted(names):
        metadata, _, verification = _read_account_backup(owner_id, backup_id)
        backups.append({**metadata, "verification": verification})
    return sorted(backups, key=lambda item: item["created_at"], reverse=True)


def _list_account_backups(owner_id):
    directory = _account_backup_directory(owner_id)
    if directory is None:
        return []
    with _account_backup_storage_lock(directory):
        return _list_account_backups_unlocked(owner_id, directory)


def _write_private_file(path, content):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(str(path), flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as target:
            target.write(content)
            target.flush()
            os.fsync(target.fileno())
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def _store_account_backup(owner_id, payload, verification):
    directory = _account_backup_directory(owner_id, create=True)
    with _account_backup_storage_lock(directory):
        existing = _list_account_backups_unlocked(owner_id, directory)
        existing_size = sum(item["size_bytes"] for item in existing)
        if existing_size + len(payload) > MAX_ACCOUNT_BACKUP_STORAGE_BYTES:
            raise account_backup.BackupError(
                "Account backup storage is full; no old backup was deleted."
            )
        backup_id = uuid.uuid4().hex
        metadata = {
            "id": backup_id,
            "created_at": verification["created_at"],
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
        signed = {**metadata, "auth_tag": _backup_metadata_signature(metadata)}
        archive_path = directory / (backup_id + ".zip")
        metadata_path = directory / (backup_id + ".json")
        created_paths = []
        try:
            _write_private_file(archive_path, payload)
            created_paths.append(archive_path)
            _write_private_file(metadata_path, json.dumps(
                signed, sort_keys=True, separators=(",", ":")
            ).encode("utf-8"))
            created_paths.append(metadata_path)
        except OSError:
            for path in created_paths:
                try:
                    path.unlink()
                except OSError:
                    pass
            raise
    return metadata


@app.route("/api/account-backups", methods=["GET", "POST"])
@login_required
def api_account_backups():
    owner_id = session["user_id"]
    if request.method == "GET":
        try:
            return jsonify(backups=_list_account_backups(owner_id))
        except account_backup.BackupError:
            app.logger.exception("Account backup listing could not be verified.")
            abort(503, "Backup artifacts could not be verified.")
    payload = request_json_object()
    if payload:
        abort(400, "The backup request does not accept parameters.")
    try:
        archive = account_backup.build_account_database_backup(
            app.config["DATABASE"], owner_id,
            mysql_dataset_reader=lambda key: mysql_storage.read(
                app.config["MYSQL_INSTANCE"], key
            ),
        )
        verification = account_backup.verify_account_backup(archive)
        metadata = _store_account_backup(owner_id, archive, verification)
    except (account_backup.BackupError, sqlite3.Error, mysql_storage.MySQLStorageError, OSError):
        app.logger.exception("Account database backup could not be completed.")
        abort(503, "The account database backup could not be completed and verified.")
    return jsonify(backup=metadata, verification=verification), 201


@app.get("/api/account-backups/<backup_id>")
@login_required
def api_read_account_backup(backup_id):
    try:
        metadata, _, verification = _read_account_backup(session["user_id"], backup_id)
    except account_backup.BackupError:
        app.logger.exception("Account backup could not be verified.")
        abort(503, "The backup artifact could not be verified.")
    return jsonify(backup=metadata, verification=verification)


@app.get("/api/account-backups/<backup_id>/download")
@login_required
def api_download_account_backup(backup_id):
    try:
        metadata, payload, _ = _read_account_backup(session["user_id"], backup_id)
    except account_backup.BackupError:
        app.logger.exception("Account backup could not be verified for download.")
        abort(503, "The backup artifact could not be verified.")
    return send_file(
        io.BytesIO(payload), mimetype="application/zip", as_attachment=True,
        download_name=f"cliosight-account-database-{metadata['created_at'][:10]}.zip",
    )


@app.post("/api/account-backups/<backup_id>/verify")
@login_required
def api_verify_account_backup(backup_id):
    try:
        metadata, _, verification = _read_account_backup(session["user_id"], backup_id)
    except account_backup.BackupError:
        app.logger.exception("Account backup verification failed.")
        abort(503, "The backup artifact could not be verified.")
    return jsonify(backup=metadata, verification=verification)


@app.post("/integrity-check")
@login_required
def run_integrity_check():
    try:
        checks = account_integrity.validate_checks(request.form.getlist("checks"))
    except ValueError as exc:
        abort(400, str(exc))
    try:
        result = check_account_integrity(checks)
    except (sqlite3.Error, ValueError, mysql_storage.MySQLStorageError):
        app.logger.exception("Account integrity check could not be completed.")
        return Response("The integrity check could not be completed.", status=503, mimetype="text/plain")
    return render_template("integrity.html", result=result)


@app.post("/api/integrity-check")
@login_required
def api_integrity_check():
    payload = request_json_object()
    if set(payload) != {"checks"}:
        abort(400, "Provide only checks.")
    try:
        checks = account_integrity.validate_checks(payload["checks"])
    except ValueError as exc:
        abort(400, str(exc))
    try:
        return jsonify(check_account_integrity(checks))
    except (sqlite3.Error, ValueError, mysql_storage.MySQLStorageError):
        app.logger.exception("Account integrity check could not be completed.")
        abort(503, "The integrity check could not be completed.")


def check_account_integrity(checks):
    owner_id = session["user_id"]
    reporting_path = (
        app.config.get("A2A_REPORTING_DATABASE")
        if app.config.get("A2A_REPORT_OWNER_ID") == owner_id else None
    )
    return account_integrity.check_account(
        app.config["DATABASE"], owner_id, checks, reporting_database_path=reporting_path,
        mysql_dataset_reader=lambda key: mysql_storage.read(app.config["MYSQL_INSTANCE"], key),
    )


def visible_demo_notebooks():
    demos = []
    if local_lab_url():
        hidden = {row["name"] for row in db().execute(
            "SELECT name FROM hidden_demo_notebooks WHERE owner_id=?", (session["user_id"],))}
        for name in notebooks.DEMO_FILES:
            if name in hidden:
                continue
            path = ROOT / "notebooks" / name
            if not path.is_symlink() and path.is_file():
                demos.append({"name": name, "size_bytes": path.stat().st_size})
    return demos


def local_lab_url():
    if not SECURITY["HOSTED"] and request.remote_addr in ("127.0.0.1", "::1"):
        return f"http://localhost:{jupyter_admin.MANAGED_PORT}/lab/tree/"
    return None


def available_managed_lab_url():
    url = local_lab_url()
    if not url:
        return None
    try:
        if jupyter_admin.managed_process(ROOT) is not None:
            return url
    except (OSError, subprocess.SubprocessError, jupyter_admin.JupyterAdminError):
        app.logger.exception("Could not verify the managed JupyterLab server.")
    return None


def verified_managed_lab_url():
    if not local_lab_url():
        abort(404)
    url = available_managed_lab_url()
    if not url:
        abort(503, "Managed JupyterLab is not running or could not be verified.")
    return url


@app.get("/notebooks/lab")
@login_required
def sign_in_to_managed_lab():
    return redirect(verified_managed_lab_url())


@app.post("/admin/jupyter-password")
@login_required
def change_jupyter_password():
    if not local_lab_url() or db().execute(
            "SELECT MIN(id) FROM users").fetchone()[0] != session["user_id"]:
        abort(403)
    user = db().execute("SELECT password_hash FROM users WHERE id=?",
                        (session["user_id"],)).fetchone()
    scope = f"jupyter-admin:{session['user_id']}"
    limiter = usage_limiter()
    accepted, retry = limiter.add(scope, security_settings.LOGIN_WINDOW_SECONDS, 1,
                                  app.config["LIMITS"]["failed_logins"])
    if not accepted:
        abort(429, f"Too many attempts. Try again in {retry} seconds.")
    account_password = request.form.get("account_password", "")
    password = request.form.get("new_jupyter_password", "")
    if not check_password_hash(user["password_hash"], account_password):
        abort(403, "Incorrect Cliosight account password.")
    if not 8 <= len(password) <= 128 or not password.strip():
        abort(400, "Use a JupyterLab password of 8 to 128 characters.")
    if password != request.form.get("confirm_jupyter_password"):
        abort(400, "JupyterLab passwords do not match.")
    try:
        jupyter_admin.set_password_and_restart(password, ROOT)
    except (OSError, subprocess.SubprocessError, ValueError, jupyter_admin.JupyterAdminError) as exc:
        app.logger.exception("Could not change the JupyterLab password.")
        abort(503, str(exc))
    limiter.remove(scope, security_settings.LOGIN_WINDOW_SECONDS)
    flash("JupyterLab password changed. Sign in to JupyterLab again.")
    return redirect(url_for("home", _anchor="notebooks"))


def demo_notebook_path(key):
    if key not in notebooks.DEMO_FILES:
        abort(404)
    path = ROOT / "notebooks" / key
    if path.is_symlink() or not path.is_file():
        abort(404)
    return path


@app.post("/notebooks/demos/<key>/hide")
@login_required
def hide_demo_notebook(key):
    if not local_lab_url():
        abort(404)
    demo_notebook_path(key)
    with db():
        db().execute("INSERT INTO hidden_demo_notebooks(owner_id, name) VALUES (?, ?) "
                     "ON CONFLICT(owner_id, name) DO NOTHING", (session["user_id"], key))
    flash("Example removed from your list. The original notebook is unchanged.")
    return redirect(url_for("home", _anchor="notebooks"))


@app.get("/notebooks/<key>/download")
@login_required
def download_demo_notebook(key):
    if not local_lab_url():
        abort(404)
    response = send_file(demo_notebook_path(key), as_attachment=True,
                         mimetype="application/x-ipynb+json")
    response.headers["Cache-Control"] = "no-store"
    return response


def checked_launch(key):
    if not local_lab_url():
        abort(404)
    item = None
    if key in notebooks.DEMO_FILES:
        demo_notebook_path(key)
    elif re.fullmatch(r"[1-9][0-9]{0,18}", key) and int(key) < 2**63:
        item = owned_notebook(int(key))
    else:
        abort(404)
    return item


@app.post("/notebooks/<key>/open")
@login_required
def open_notebook(key):
    item = checked_launch(key)
    lab = verified_managed_lab_url()
    if item is None:
        return render_template("open_notebook.html", lab_url=lab + "notebooks/" + key)
    return launch_private_notebook(item, lab)


def launch_private_notebook(item, lab, created=False):
    directory = ROOT / "notebook-work" / str(session["user_id"])
    if directory.resolve() != directory:
        abort(503, "The working copy directory must not be a symbolic link.")
    try:
        path = notebooks.working_copy(directory, item)
    except (OSError, ValueError):
        app.logger.exception("Failed to open notebook %s", item["id"])
        abort(503, "Cannot open the JupyterLab working copy. Check local storage and permissions.")
    # Keep the form submission same-origin under the application's CSP.
    return render_template("open_notebook.html", created=created,
                           lab_url=lab + path.relative_to(ROOT).as_posix())


def notebook_list():
    return [dict(row) for row in db().execute(
        "SELECT id, name, length(content) AS size_bytes, updated_at FROM notebooks "
        "WHERE owner_id = ? ORDER BY updated_at DESC, id DESC", (session["user_id"],))]


def owned_notebook(notebook_id):
    item = db().execute("SELECT * FROM notebooks WHERE owner_id = ? AND id = ?",
                        (session["user_id"], notebook_id)).fetchone()
    if item is None:
        abort(404)
    return item


@app.get("/api/notebooks")
@login_required
def api_notebooks():
    return jsonify(notebooks=notebook_list())


@app.post("/notebooks/<int:notebook_id>/verify")
@app.post("/api/notebooks/<int:notebook_id>/verify", endpoint="api_verify_notebook")
@login_required
def verify_notebook(notebook_id):
    item = owned_notebook(notebook_id)
    result = notebooks.verify_python_code(item["content"])
    result.update(id=item["id"], name=item["name"])
    if request.path.startswith("/api/"):
        return jsonify(result)
    return render_template("notebook.html", item=item,
                           cells=json.loads(item["content"])["cells"],
                           verification=result)


@app.get("/notebooks/<int:notebook_id>", endpoint="view_notebook_page")
@app.get("/api/notebooks/<int:notebook_id>")
@login_required
def view_notebook(notebook_id):
    item = owned_notebook(notebook_id)
    if request.path.startswith("/api/"):
        return Response(item["content"], mimetype="application/json")
    return render_template("notebook.html", item=item, cells=json.loads(item["content"])["cells"])


@app.get("/api/notebooks/<int:notebook_id>/download")
@login_required
def download_notebook(notebook_id):
    item = owned_notebook(notebook_id)
    response = send_file(io.BytesIO(item["content"]), as_attachment=True, download_name=item["name"],
                         mimetype="application/x-ipynb+json")
    response.headers["Cache-Control"] = "no-store"
    return response


def checked_notebook_name(name):
    if (not name.lower().endswith(".ipynb") or not name[:-6].strip() or len(name) > 180
            or re.search(r"[/\\\x00-\x1f\x7f]", name)):
        abort(400, "Choose an .ipynb filename of at most 180 characters without path separators.")
    return name


@app.post("/notebooks/create")
@login_required
def create_notebook():
    name = request.form.get("name", "").strip()
    if not name.lower().endswith(".ipynb"):
        name += ".ipynb"
    notebook_id = store_notebook(checked_notebook_name(name), notebooks.blank_notebook())
    if local_lab_url():
        lab = available_managed_lab_url()
        if lab:
            return launch_private_notebook(owned_notebook(notebook_id), lab, created=True)
        flash("Notebook created, but managed JupyterLab is unavailable or could not be verified.")
        return redirect(url_for("home", _anchor="notebooks"))
    flash("Notebook created.")
    return redirect(url_for("home", _anchor="notebooks"))


@app.post("/notebooks")
@app.post("/notebooks/<int:notebook_id>/replace")
@app.post("/api/notebooks", endpoint="api_save_notebook")
@app.put("/api/notebooks/<int:notebook_id>", endpoint="api_save_notebook")
@login_required
def save_notebook(notebook_id=None):
    upload = request.files.get("file")
    if not upload or len(request.files.getlist("file")) != 1:
        abort(400, "Choose one .ipynb file.")
    name = checked_notebook_name((upload.filename or "").strip())
    file_limit = notebook_limits()["file_bytes"]
    raw = upload.read(file_limit + 1)
    if len(raw) > file_limit:
        abort(413, f"Notebook exceeds {file_limit // 1024} KiB.")
    try:
        content = notebooks.clean_notebook(raw)
    except ValueError as exc:
        abort(400, str(exc))
    creating = notebook_id is None
    notebook_id = store_notebook(name, content, notebook_id)
    if request.path.startswith("/api/"):
        return jsonify(id=notebook_id, name=name, size_bytes=len(content)), 201 if creating else 200
    flash("Notebook saved without outputs or extra metadata.")
    return redirect(url_for("home", _anchor="notebooks"))


def store_notebook(name, content, notebook_id=None):
    owner = session["user_id"]
    creating = notebook_id is None
    limits = notebook_limits()
    if len(content) > limits["file_bytes"]:
        abort(413, f"Stored notebook exceeds {limits['file_bytes'] // 1024} KiB.")
    with db():
        # Serialize quota checks with writes, including simultaneous uploads.
        db().execute("BEGIN IMMEDIATE")
        if not creating:
            owned_notebook(notebook_id)
        others = [item for item in notebook_list() if item["id"] != notebook_id]
        if creating and len(others) >= limits["count"]:
            abort(409, "Notebook limit reached. Replace or delete an existing notebook.")
        if sum(item["size_bytes"] for item in others) + len(content) > limits["storage_bytes"]:
            abort(409, "Notebook storage quota exceeded.")
        if creating:
            notebook_id = db().execute(
                "INSERT INTO notebooks(owner_id, name, content) VALUES (?, ?, ?)",
                (owner, name, content)).lastrowid
        else:
            db().execute("UPDATE notebooks SET name=?, content=?, updated_at=CURRENT_TIMESTAMP "
                         "WHERE owner_id=? AND id=?", (name, content, owner, notebook_id))
    return notebook_id


@app.post("/notebooks/<int:notebook_id>/delete")
@app.delete("/api/notebooks/<int:notebook_id>", endpoint="api_delete_notebook")
@login_required
def delete_notebook(notebook_id):
    with db():
        if not db().execute("DELETE FROM notebooks WHERE owner_id=? AND id=?",
                            (session["user_id"], notebook_id)).rowcount:
            abort(404)
    if request.method == "DELETE":
        return "", 204
    flash("Notebook deleted.")
    return redirect(url_for("home", _anchor="notebooks"))


@app.get("/automation")
@login_required
def automation_page():
    configs = db().execute(
        "SELECT id, kind, name, created_at, updated_at FROM automation_configs "
        "WHERE owner_id = ? ORDER BY updated_at DESC, id DESC",
        (session["user_id"],),
    ).fetchall()
    examples = {
        "trigger": json.loads((ROOT / "examples" / "tutorial_update_trigger.json").read_text()),
        "job": json.loads((ROOT / "examples" / "prepare_ml_splits_job.json").read_text()),
        "workflow": json.loads((ROOT / "examples" / "simple_manual_workflow.json").read_text()),
        "integrity": json.loads((ROOT / "examples" / "integrity_workflow.json").read_text()),
        "backup": json.loads((ROOT / "examples" / "database_backup_workflow.json").read_text()),
        "daily_easy": stress_daily.workflow(),
        "genai_summary": stress_aggregate.workflow(),
        "genai_pipeline": stress_pipeline.workflow(),
    }
    trigger_examples = json.loads((ROOT / "examples" / "workflow_triggers.json").read_text())
    return render_template("automation.html", configs=configs, examples=examples,
                           trigger_examples=trigger_examples)


def create_account(username, password):
    if not 1 <= len(username) <= 80 or len(password) < 8:
        raise ValueError("Enter a username and a password of at least 8 characters.")
    with db():
        db().execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (username, generate_password_hash(password, method="pbkdf2:sha256:1000000")),
        )


@app.route("/register", methods=["GET", "POST"])
def register():
    if not app.config["ALLOW_REGISTRATION"]:
        abort(403, "Registration is closed on this server. Ask the administrator for an account.")
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        try:
            create_account(username, password)
        except ValueError as exc:
            flash(str(exc))
        except sqlite3.IntegrityError:
            flash("That username is already in use.")
        else:
            flash("Account created. Please sign in.")
            return redirect(url_for("login"))
    return render_template("auth.html", action="Register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        cap = app.config["LIMITS"]["failed_logins"]
        address = request.remote_addr or "unknown"
        name = hashlib.sha256(username.casefold().encode()).hexdigest()[:24]
        # Guesses are capped for one username from one address, and more loosely
        # for each address and each username overall.
        guards = ((f"login:{address}:{name}", cap), (f"login-address:{address}", cap * 4),
                  (f"login-user:{name}", cap * 4))
        limiter = usage_limiter()
        try:
            for key, limit in guards:
                accepted, retry_after = limiter.add(
                    key, security_settings.LOGIN_WINDOW_SECONDS, 1, limit
                )
                if not accepted:
                    flash("Too many failed sign-in attempts. "
                          f"Try again in about {retry_after // 60 + 1} minutes.")
                    response = app.make_response((render_template("auth.html", action="Sign in"), 429))
                    response.headers["Retry-After"] = str(retry_after)
                    return response
        except sqlite3.Error:
            app.logger.exception("Sign-in limits could not be checked.")
        user = db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        password_ok = check_password_hash(user["password_hash"] if user else DUMMY_PASSWORD_HASH,
                                          request.form.get("password", ""))
        if user and password_ok:
            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["csrf"] = secrets.token_urlsafe(32)
            try:
                for key, _ in guards:
                    limiter.remove(key, security_settings.LOGIN_WINDOW_SECONDS)
            except sqlite3.Error:
                app.logger.exception("A successful sign-in could not release its attempt reservation.")
            return redirect(url_for("home"))
        flash("Invalid username or password.")
    return render_template("auth.html", action="Sign in")


@app.post("/logout")
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.post("/datasets")
@login_required
def upload_dataset():
    try:
        create_dataset(request.files.get("file"), session["user_id"], request.form.get("database_id", "sqlite"))
        flash("CSV uploaded.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("home"))


@app.route("/datasets/<int:dataset_id>", methods=["GET", "POST"])
@login_required
def dataset(dataset_id):
    item = owned_dataset(dataset_id)
    result = None
    error = None
    sql = ""
    if request.method == "POST":
        sql = request.form.get("sql", "")
        try:
            headers, rows, truncated, updated = query_dataset(item, sql, writable=True, use_draft=True)
            if updated is not None:
                db().execute("UPDATE datasets SET draft = ? WHERE id = ?", (updated, dataset_id))
                db().commit()
                flash("Changes are in the working copy. Select Save changes to update the CSV.")
                item = owned_dataset(dataset_id)
            result = (headers, rows, truncated)
        except ValueError as exc:
            error = str(exc)
    content = item["draft"] if item["draft"] is not None else saved_dataset_content(item)
    headers, rows = parse_csv(content)
    return render_template("dataset.html", item=item, headers=headers, rows=rows[:100],
                           result=result, error=error, sql=sql, quality=quality_summary(headers, rows))


@app.post("/datasets/<int:dataset_id>/save")
@login_required
def save_dataset(dataset_id):
    with db():
        db().execute("BEGIN IMMEDIATE")
        item = owned_dataset(dataset_id)
        if item["draft"] is not None:
            if item["storage_backend"] == "mysql":
                headers, rows = parse_csv(item["draft"])
                mysql_storage.write(app.config["MYSQL_INSTANCE"], item["storage_key"], headers, rows)
            else:
                store_dataset_table(dataset_id, item["draft"])
            db().execute("UPDATE datasets SET content = draft, draft = NULL WHERE id = ?", (dataset_id,))
            emit_event(session["user_id"], "dataset.updated",
                       {"dataset_id": dataset_id, "name": item["name"]})
            flash("Changes saved to the dataset.")
    return redirect(url_for("dataset", dataset_id=dataset_id))


@app.post("/datasets/<int:dataset_id>/discard")
@login_required
def discard_dataset(dataset_id):
    owned_dataset(dataset_id)
    db().execute("UPDATE datasets SET draft = NULL WHERE id = ?", (dataset_id,))
    db().commit()
    flash("Working copy discarded.")
    return redirect(url_for("dataset", dataset_id=dataset_id))


@app.get("/datasets/<int:dataset_id>/download")
@login_required
def download_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    return csv_download(item)


def csv_download(item):
    return send_file(io.BytesIO(saved_dataset_content(item).encode("utf-8")), mimetype="text/csv",
                     as_attachment=True, download_name=item["name"])


@app.post("/datasets/<int:dataset_id>/delete")
@login_required
def delete_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    db().execute("BEGIN")
    if item["storage_backend"] == "mysql":
        mysql_storage.remove(app.config["MYSQL_INSTANCE"], item["storage_key"])
    else:
        db().execute(f"DROP TABLE {quote_identifier(dataset_table_name(dataset_id))}")
    db().execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))
    db().commit()
    flash("CSV deleted.")
    return redirect(url_for("home"))


@app.post("/datasets/<int:dataset_id>/share")
@login_required
def share_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    token, expires, message = public_link_settings(item)
    allow_sql = int(request.form.get("allow_sql") == "on")
    db().execute("UPDATE datasets SET share_token = ?, allow_public_sql = ?, share_expires_at = ? "
                 "WHERE id = ?", (token, allow_sql, expires, dataset_id))
    db().commit()
    flash(message)
    return redirect(url_for("dataset", dataset_id=dataset_id))


@app.post("/datasets/<int:dataset_id>/unshare")
@login_required
def unshare_dataset(dataset_id):
    owned_dataset(dataset_id)
    db().execute("UPDATE datasets SET share_token = NULL, allow_public_sql = 0, "
                 "share_expires_at = NULL WHERE id = ?", (dataset_id,))
    db().commit()
    flash("Public link revoked.")
    return redirect(url_for("dataset", dataset_id=dataset_id))


def shared_dataset(token):
    item = db().execute(f"SELECT * FROM datasets WHERE share_token = ? AND {live_link_condition()}",
                        (token, events.stamp(events.utc_now()))).fetchone()
    if item is None:
        abort(404)
    return item


@app.route("/public/<token>", methods=["GET", "POST"])
def public_dataset(token):
    item = shared_dataset(token)
    result = None
    error = None
    sql = ""
    if request.method == "POST":
        if not item["allow_public_sql"]:
            abort(403)
        sql = request.form.get("sql", "")
        try:
            headers, rows, truncated, _ = query_csv(saved_dataset_content(item), sql)
            result = (headers, rows, truncated)
        except ValueError as exc:
            error = str(exc)
    headers, rows = parse_csv(saved_dataset_content(item))
    return render_template("public.html", item=item, token=token, headers=headers,
                           rows=rows[:100], result=result, error=error, sql=sql)


@app.get("/public/<token>/download")
def public_download(token):
    return csv_download(shared_dataset(token))


def owned_report(report_id):
    item = db().execute("SELECT * FROM reports WHERE id = ? AND owner_id = ?",
                        (report_id, session["user_id"])).fetchone()
    if item is None:
        abort(404)
    return item


@app.post("/datasets/<int:dataset_id>/reports")
@login_required
def create_report(dataset_id):
    item = owned_dataset(dataset_id)
    name = request.form.get("report_name", "").strip()
    sql = request.form.get("sql", "")
    try:
        if not name or len(name) > 200:
            raise ValueError("Enter a report name of at most 200 characters.")
        if item["draft"] is not None:
            raise ValueError("Save or discard your CSV changes before creating a report.")
        headers, rows, truncated, _ = query_dataset(item, sql, result_limit=100000)
        if not headers:
            raise ValueError("A report must be created from a read-only query that returns columns.")
        if truncated:
            raise ValueError("Report results exceed the 100,000-row limit. Narrow the query.")
        if any(isinstance(value, bytes) for row in rows for value in row):
            raise ValueError("Binary query results cannot be saved as a report.")
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(rows)
        content = output.getvalue()
        if len(content.encode("utf-8")) > 5 * 1024 * 1024:
            raise ValueError("Report results exceed the 5 MB limit. Narrow the query.")
        try:
            parse_csv(content)
        except ValueError as exc:
            raise ValueError(f"Report columns must have unique, non-empty names: {exc}") from exc
        if len(sql) > 10000:
            raise ValueError("Enter a SQL statement of at most 10,000 characters.")
        cursor = db().execute(
            "INSERT INTO reports (owner_id, source_dataset_id, name, content, saved_sql, source_backend) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session["user_id"], dataset_id, name, content, sql, item["storage_backend"]),
        )
        emit_event(session["user_id"], "report.created",
                   {"report_id": cursor.lastrowid, "name": name, "dataset_id": dataset_id})
        db().commit()
        flash("Report snapshot created.")
        return redirect(url_for("report", report_id=cursor.lastrowid))
    except ValueError as exc:
        content = item["draft"] if item["draft"] is not None else saved_dataset_content(item)
        headers, rows = parse_csv(content)
        return render_template("dataset.html", item=item, headers=headers, rows=rows[:100],
                               result=None, error=str(exc), sql=sql, report_name=name,
                               quality=quality_summary(headers, rows)), 400


@app.route("/reports/<int:report_id>", methods=["GET", "POST"])
@login_required
def report(report_id):
    item = owned_report(report_id)
    headers, rows = parse_csv(item["content"])
    result = None
    error = None
    sql = item["saved_sql"] or ""
    if request.method == "POST":
        sql = request.form.get("sql", "")
        source = None
        if item["source_dataset_id"]:
            source = db().execute(
                "SELECT * FROM datasets WHERE id = ? AND owner_id = ?",
                (item["source_dataset_id"], session["user_id"]),
            ).fetchone()
        try:
            if len(sql) > 10000:
                raise ValueError("Enter a SQL statement of at most 10,000 characters.")
            if source is None:
                raise ValueError("This report has no source dataset, so the query was not run.")
            if source["draft"] is not None:
                raise ValueError("Save or discard source dataset changes before updating this report.")
            result_headers, result_rows, truncated, _ = query_dataset(source, sql, result_limit=100000)
            if not result_headers:
                raise ValueError("Use a read-only query that returns columns.")
            if truncated:
                raise ValueError("Report results exceed the 100,000-row limit. Narrow the query.")
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(result_headers)
            writer.writerows(result_rows)
            content = output.getvalue()
            if len(content.encode("utf-8")) > 5 * 1024 * 1024:
                raise ValueError("Report results exceed the 5 MB limit. Narrow the query.")
            parse_csv(content)
            db().execute("UPDATE reports SET content = ?, saved_sql = ? WHERE id = ?", (content, sql, report_id))
            emit_event(session["user_id"], "report.updated",
                       {"report_id": report_id, "name": item["name"]})
            db().commit()
            item = owned_report(report_id)
            headers, rows = parse_csv(content)
            flash("Report updated from its source dataset.")
        except ValueError as exc:
            error = str(exc)
    return render_template("report.html", item=item, headers=headers, rows=rows[:100],
                           result=result, error=error, sql=sql)


def report_download_response(item):
    filename = secure_filename(item["name"]) or "report"
    return send_file(io.BytesIO(item["content"].encode("utf-8")), mimetype="text/csv",
                     as_attachment=True, download_name=f"{filename}.csv")


@app.get("/reports/<int:report_id>/download")
@login_required
def download_report(report_id):
    return report_download_response(owned_report(report_id))


@app.post("/reports/<int:report_id>/share")
@login_required
def share_report(report_id):
    item = owned_report(report_id)
    token, expires, message = public_link_settings(item)
    db().execute("UPDATE reports SET share_token = ?, allow_public_sql = ?, share_expires_at = ? "
                 "WHERE id = ?", (token, int(request.form.get("allow_sql") == "on"), expires, report_id))
    db().commit()
    flash(message)
    return redirect(url_for("report", report_id=report_id))


@app.post("/reports/<int:report_id>/unshare")
@login_required
def unshare_report(report_id):
    owned_report(report_id)
    db().execute("UPDATE reports SET share_token = NULL, allow_public_sql = 0, "
                 "share_expires_at = NULL WHERE id = ?", (report_id,))
    db().commit()
    flash("Public link revoked.")
    return redirect(url_for("report", report_id=report_id))


def shared_report(token):
    item = db().execute(f"SELECT * FROM reports WHERE share_token = ? AND {live_link_condition()}",
                        (token, events.stamp(events.utc_now()))).fetchone()
    if item is None:
        abort(404)
    return item


@app.route("/public/reports/<token>", methods=["GET", "POST"])
def public_report(token):
    item = shared_report(token)
    result = None
    error = None
    sql = ""
    if request.method == "POST":
        if not item["allow_public_sql"]:
            abort(403)
        sql = request.form.get("sql", "")
        try:
            result_headers, result_rows, truncated, _ = query_csv(item["content"], sql)
            result = (result_headers, result_rows, truncated)
        except ValueError as exc:
            error = str(exc)
    headers, rows = parse_csv(item["content"])
    return render_template("public.html", item=item, token=token, headers=headers,
                           rows=rows[:100], result=result, error=error, sql=sql,
                           download_url=url_for("public_report_download", token=token))


@app.get("/public/reports/<token>/download")
def public_report_download(token):
    return report_download_response(shared_report(token))


@app.post("/reports/<int:report_id>/delete")
@login_required
def delete_snapshot_report(report_id):
    owned_report(report_id)
    db().execute("DELETE FROM reports WHERE id = ?", (report_id,))
    db().commit()
    flash("Report deleted.")
    return redirect(url_for("home"))


@app.post("/reports")
@login_required
def add_report():
    name = request.form.get("name", "").strip()
    url = request.form.get("url", "").strip()
    try:
        parsed = urlparse(url)
        valid_url = parsed.scheme in ("http", "https") and bool(parsed.hostname)
    except ValueError:
        valid_url = False
    if not name or len(name) > 200 or not valid_url:
        flash("Enter a report name and a valid HTTP(S) URL.")
    else:
        db().execute("INSERT INTO report_links (owner_id, name, url) VALUES (?, ?, ?)",
                     (session["user_id"], name, url))
        db().commit()
        flash("Report link saved.")
    return redirect(url_for("home"))


def public_report_token_from_url(url):
    message = "Enter a full public report URL from this Cliosight server."
    try:
        parsed = urlparse(url)
        local = urlparse(request.host_url)
        ports = {"http": 80, "https": 443}
        origin = (parsed.scheme, parsed.hostname, parsed.port or ports.get(parsed.scheme))
        local_origin = (local.scheme, local.hostname, local.port or ports.get(local.scheme))
    except ValueError as exc:
        raise ValueError(message) from exc
    match = re.fullmatch(r"/public/reports/([A-Za-z0-9_-]+)", parsed.path)
    if (parsed.scheme not in ports or origin != local_origin or match is None
            or parsed.username is not None or parsed.password is not None
            or parsed.params or parsed.query or parsed.fragment):
        raise ValueError(message)
    return match.group(1)


@app.post("/reports/import")
@login_required
def import_public_report():
    name = request.form.get("name", "").strip()
    try:
        if not name or len(name) > 200:
            raise ValueError("Enter a report name of at most 200 characters.")
        token = public_report_token_from_url(request.form.get("url", "").strip())
        original = db().execute(
            f"SELECT content FROM reports WHERE share_token = ? AND {live_link_condition()}",
            (token, events.stamp(events.utc_now())),
        ).fetchone()
        if original is None:
            raise ValueError("This public report is unavailable or its link has been revoked.")
        headers, rows = parse_csv(original["content"])
        content = json_data_to_csv({"columns": headers, "rows": rows})
        dataset_name = (secure_filename(name) or "report") + ".csv"
        _, report_id = persist_dataset(dataset_name, content, session["user_id"], report_name=name)
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("home"))
    flash("Report copy saved. It is independent of the original report and public link.")
    return redirect(url_for("report", report_id=report_id))


@app.post("/report-links/<int:report_id>/delete")
@login_required
def delete_report(report_id):
    cursor = db().execute("DELETE FROM report_links WHERE id = ? AND owner_id = ?",
                          (report_id, session["user_id"]))
    db().commit()
    if cursor.rowcount == 0:
        abort(404)
    flash("Report link deleted.")
    return redirect(url_for("home"))


@app.get("/api/session")
def api_session():
    return jsonify(csrf_token=session["csrf"], username=session.get("username"))


@app.get("/api/genai-access")
@login_required
def api_genai_access():
    owner_id = app.config.get("GENAI_UI_OWNER_ID")
    if owner_id is None:
        abort(503, "GenAI workspace owner is not configured.")
    if session["user_id"] != owner_id:
        abort(403, "The GenAI workspace is restricted to its owner.")
    if db().execute("SELECT 1 FROM users WHERE id=?", (owner_id,)).fetchone() is None:
        abort(403, "The GenAI workspace owner is unavailable.")
    return jsonify(allowed=True)


@app.get("/api/datasets")
@login_required
def api_datasets():
    items = db().execute("SELECT id, name, storage_backend AS database_id FROM datasets "
                         "WHERE owner_id = ? ORDER BY id DESC",
                         (session["user_id"],)).fetchall()
    return jsonify(datasets=[dict(item) for item in items])


@app.post("/api/datasets")
@login_required
def api_upload():
    try:
        dataset_id = create_dataset(request.files.get("file"), session["user_id"],
                                    request.form.get("database_id", "sqlite"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(id=dataset_id), 201


@app.get("/api/datasets/<int:dataset_id>")
@login_required
def api_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    headers, rows = parse_csv(saved_dataset_content(item))
    return jsonify(id=item["id"], name=item["name"], database_id=item["storage_backend"],
                   columns=headers, rows=rows)


def request_json_object():
    if not request.is_json:
        abort(415, "Content-Type must be application/json.")
    payload = request.get_json()
    if not isinstance(payload, dict):
        abort(400, "The JSON body must be an object.")
    return payload


@app.route("/api/ai/model-config", methods=["GET", "PUT"])
@login_required
def api_ai_model_config():
    if db().execute("SELECT MIN(id) FROM users").fetchone()[0] != session["user_id"]:
        abort(403, "Only the server administrator can manage AI model settings.")
    if request.method == "PUT":
        payload = request_json_object()
        try:
            ai_model_config.save(payload)
        except ValueError as exc:
            abort(400, str(exc))
        except OSError:
            app.logger.exception("Could not save server AI model settings.")
            abort(503, "The server model configuration could not be saved.")
        return jsonify(payload)
    try:
        return jsonify(ai_model_config.current())
    except ai_model_config.ModelConfigError:
        app.logger.exception("Could not read server AI model settings.")
        abort(503, "The server model configuration could not be read.")


@app.get("/api/ai/model-discovery")
@login_required
def api_ai_model_discovery():
    if db().execute("SELECT MIN(id) FROM users").fetchone()[0] != session["user_id"]:
        abort(403, "Only the server administrator can view model discovery.")
    try:
        return jsonify(ai_model_config.discovery_status())
    except ai_model_config.ModelConfigError:
        app.logger.exception("Could not read model discovery status.")
        abort(503, "The model discovery status could not be read.")


def authorize_role_evidence(scope):
    if scope == "cliosight":
        owner_id = db().execute("SELECT MIN(id) FROM users").fetchone()[0]
    elif scope == "genai":
        owner_id = app.config.get("GENAI_UI_OWNER_ID")
    else:
        abort(400, "Choose the Cliosight or GenAI evidence scope.")
    if owner_id is None or session["user_id"] != owner_id:
        abort(403, "Only the application owner can manage role evidence.")


def role_evidence_owner():
    owner = db().execute("SELECT id, username, password_hash FROM users WHERE id=?",
                         (session["user_id"],)).fetchone()
    if owner is None:
        abort(403, "The evidence owner is unavailable.")
    return owner, role_review_queue.owner_binding(owner)


@app.route("/api/ai/role-captures", methods=["GET", "POST"])
@login_required
def api_role_captures():
    if request.method == "GET":
        scope = request.args.get("scope")
        authorize_role_evidence(scope)
        owner, binding = role_evidence_owner()
        return jsonify(captures=role_review_queue.list_captures(role_review_db(), owner["id"], binding, scope))
    payload = request_json_object()
    if (set(payload) != {"scope", "evaluation", "confirm_copilot"}
            or payload["confirm_copilot"] is not True):
        abort(400, "Confirm potential Copilot committee review and charges.")
    authorize_role_evidence(payload["scope"])
    owner, binding = role_evidence_owner()
    try:
        kind, _, _, _ = role_capture._validate(payload["evaluation"])
        if (payload["scope"], kind) not in (("cliosight", "row_summary"), ("genai", "verifier")):
            raise ValueError("The evaluation task does not match the application scope.")
        identifier = role_review_queue.submit_capture(
            role_review_db(), owner["id"], binding, payload["scope"], payload["evaluation"])
    except (ValueError, TypeError) as exc:
        abort(400, str(exc))
    return jsonify(role_review_queue.get_capture(role_review_db(), identifier, owner["id"], binding)), 202


@app.route("/api/ai/role-routing", methods=["GET", "PUT"])
@login_required
def api_role_routing():
    if request.method == "GET":
        scope = request.args.get("scope")
        authorize_role_evidence(scope)
        return jsonify(scope=scope, enabled=role_review_queue.routing_enabled(role_review_db(), scope))
    payload = request_json_object()
    if set(payload) != {"scope", "enabled"} or type(payload["enabled"]) is not bool:
        abort(400, "Provide the application scope and a boolean routing setting.")
    authorize_role_evidence(payload["scope"])
    role_review_queue.set_routing_enabled(role_review_db(), payload["scope"], payload["enabled"])
    return jsonify(payload)


@app.post("/api/ai/role-routing/resolve-verifier")
@login_required
def api_resolve_genai_verifier():
    authorize_role_evidence("genai")
    payload = request_json_object()
    if (set(payload) != {"contexts", "provider", "model", "excluded"}
            or not isinstance(payload["contexts"], list) or not 1 <= len(payload["contexts"]) <= 100
            or any(not isinstance(context, dict) or context.get("role") != "verifier"
                   or context.get("domain") != "genai" for context in payload["contexts"])
            or not isinstance(payload["provider"], str) or not isinstance(payload["model"], str)
            or not isinstance(payload["excluded"], list)
            or any(not isinstance(name, str) or not name for name in payload["excluded"])):
        abort(400, "Invalid verifier routing request.")
    owner, _ = role_evidence_owner()
    try:
        return jsonify(role_selection.verifier(
            role_review_db(), owner, payload["contexts"], payload["provider"], payload["model"],
            payload["excluded"]))
    except (ValueError, TypeError) as exc:
        abort(400, str(exc))


@app.route("/api/ai/role-captures/<identifier>", methods=["GET", "DELETE"])
@login_required
def api_role_capture(identifier):
    owner, binding = role_evidence_owner()
    item = role_review_queue.get_capture(role_review_db(), identifier, owner["id"], binding)
    if item is None:
        abort(404)
    authorize_role_evidence(item["scope"])
    if request.method == "DELETE":
        if not role_review_queue.cancel_capture(role_review_db(), identifier, owner["id"], binding):
            abort(409, "The evaluation is no longer running or queued.")
        return "", 204
    return jsonify(item)


@app.route("/api/ai/role-evidence", methods=["GET", "POST"])
@login_required
def api_role_evidence():
    if request.method == "GET":
        scope = request.args.get("scope")
        authorize_role_evidence(scope)
        owner, binding = role_evidence_owner()
        return jsonify(reviews=role_review_queue.list_reviews(role_review_db(), owner["id"], binding, scope))
    payload = request_json_object()
    if (set(payload) != {"scope", "evidence", "confirm_synthetic", "confirm_copilot"}
            or payload["confirm_synthetic"] is not True or payload["confirm_copilot"] is not True):
        abort(400, "Confirm non-sensitive synthetic evidence and potential Copilot charges.")
    authorize_role_evidence(payload["scope"])
    owner, binding = role_evidence_owner()
    try:
        committee = importlib.import_module("integrations.genai-stress-testing.cliosight.role_committee")
        committee._validate(payload["evidence"])
        if any(case["reviewed_by"] != "pending" for case in payload["evidence"]["cases"]):
            raise ValueError("New evidence must not claim an existing review.")
        evidence_fingerprint = committee.fingerprint(payload["evidence"])
        identifier = role_review_queue.submit(
            role_review_db(), owner["id"], binding, payload["scope"], payload["evidence"], evidence_fingerprint)
    except (ValueError, TypeError) as exc:
        abort(400, str(exc))
    return jsonify(role_review_queue.get(role_review_db(), identifier, owner["id"], binding)), 201


@app.route("/api/ai/role-evidence/<identifier>", methods=["GET", "DELETE"])
@login_required
def api_get_role_evidence(identifier):
    owner, binding = role_evidence_owner()
    item = role_review_queue.get(role_review_db(), identifier, owner["id"], binding)
    if item is None:
        abort(404)
    authorize_role_evidence(item["scope"])
    if request.method == "DELETE":
        with role_review_db():
            role_review_db().execute(
                "DELETE FROM role_evaluation_captures WHERE evidence_id=? AND owner_id=? AND owner_binding=?",
                (identifier, owner["id"], binding))
            role_review_db().execute(
                "DELETE FROM role_evidence_reviews WHERE id=? AND owner_id=? AND owner_binding=?",
                (identifier, owner["id"], binding))
        return "", 204
    return jsonify(item)


@app.post("/api/ai/role-evidence/<identifier>/review")
@login_required
def api_review_role_evidence(identifier):
    owner, binding = role_evidence_owner()
    item = role_review_queue.get(role_review_db(), identifier, owner["id"], binding)
    if item is None:
        abort(404)
    authorize_role_evidence(item["scope"])
    payload = request_json_object()
    if (set(payload) != {"approved", "fingerprint", "confirmed"}
            or type(payload["approved"]) is not bool or payload["confirmed"] is not True
            or not isinstance(payload["fingerprint"], str)):
        abort(400, "Confirm your decision on the displayed evidence.")
    try:
        role_review_queue.owner_decide(role_review_db(), identifier, owner["id"], binding, owner["username"],
                                       payload["fingerprint"], payload["approved"])
    except ValueError as exc:
        abort(409, str(exc))
    return jsonify(role_review_queue.get(role_review_db(), identifier, owner["id"], binding))


def automation_config_record(item):
    return {
        "id": item["id"],
        "kind": item["kind"],
        "name": item["name"],
        "enabled": bool(item["enabled"]),
        "config": json.loads(item["config_json"]),
        "created_at": item["created_at"],
        "updated_at": item["updated_at"],
    }


def owned_automation_config(config_id):
    item = db().execute(
        "SELECT * FROM automation_configs WHERE id = ? AND owner_id = ?",
        (config_id, session["user_id"]),
    ).fetchone()
    if item is None:
        abort(404)
    return item


@app.get("/api/automation/configs")
@login_required
def api_automation_configs():
    kind = request.args.get("kind")
    if kind is not None and kind not in ("trigger", "job", "workflow"):
        abort(400, "kind must be trigger, job, or workflow.")
    query = (
        "SELECT id, kind, name, config_json, enabled, created_at, updated_at "
        "FROM automation_configs WHERE owner_id = ?"
    )
    parameters = [session["user_id"]]
    if kind is not None:
        query += " AND kind = ?"
        parameters.append(kind)
    query += " ORDER BY updated_at DESC, id DESC"
    items = db().execute(query, parameters).fetchall()
    return jsonify(configs=[automation_config_record(item) for item in items])


@app.get("/api/automation/configs/<int:config_id>")
@login_required
def api_read_automation_config(config_id):
    return jsonify(automation_config_record(owned_automation_config(config_id)))


@app.post("/api/automation/drafts")
@login_required
def api_generate_automation_draft():
    payload = request_json_object()
    if set(payload) != {"kind", "prompt"}:
        abort(400, "Provide only kind and prompt.")
    try:
        draft = generate_config_draft(payload["kind"], payload["prompt"])
    except ValueError as exc:
        abort(400, str(exc))
    except DraftGenerationError as exc:
        return jsonify(error=str(exc)), 503
    return jsonify(draft)


@app.post("/api/automation/configs")
@login_required
def api_create_automation_config():
    payload = request_json_object()
    if set(payload) != {"kind", "name", "config"}:
        abort(400, "Provide kind, name, and config.")
    kind = payload["kind"]
    name = payload["name"]
    config = payload["config"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        abort(400, "name must be a non-empty string of at most 200 characters.")
    try:
        validate_config(kind, config)
        config_json = json.dumps(config, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        abort(400, str(exc))
    try:
        with db():
            cursor = db().execute(
                "INSERT INTO automation_configs (owner_id, kind, name, config_json) "
                "VALUES (?, ?, ?, ?)",
                (session["user_id"], kind, name.strip(), config_json),
            )
            item = db().execute(
                "SELECT * FROM automation_configs WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
    except sqlite3.IntegrityError:
        return jsonify(error="A config with this name and type already exists in your account."), 409
    return jsonify(automation_config_record(item)), 201


@app.put("/api/automation/configs/<int:config_id>")
@login_required
def api_update_automation_config(config_id):
    payload = request_json_object()
    db().execute("BEGIN IMMEDIATE")
    existing = owned_automation_config(config_id)
    if set(payload) != {"kind", "name", "config"}:
        abort(400, "Provide kind, name, and config.")
    kind = payload["kind"]
    if existing["kind"] == "workflow" and kind != "workflow" and db().execute(
        "SELECT 1 FROM automation_runs WHERE workflow_config_id=? AND status IN ('queued','running')",
        (config_id,),
    ).fetchone():
        abort(409, "Finish or stop this workflow's runs before changing its type.")
    if existing["kind"] == "workflow" and kind != "workflow" and db().execute(
        "SELECT 1 FROM workflow_triggers WHERE workflow_config_id = ?", (config_id,)
    ).fetchone():
        abort(409, "Delete this workflow's triggers before changing its type.")
    name = payload["name"]
    config = payload["config"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        abort(400, "name must be a non-empty string of at most 200 characters.")
    try:
        validate_config(kind, config)
        config_json = json.dumps(config, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        abort(400, str(exc))
    try:
        with db():
            db().execute(
                "UPDATE automation_configs SET kind = ?, name = ?, config_json = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND owner_id = ?",
                (kind, name.strip(), config_json, config_id, session["user_id"]),
            )
            updated = db().execute(
                "SELECT * FROM automation_configs WHERE id = ? AND owner_id = ?",
                (config_id, session["user_id"]),
            ).fetchone()
    except sqlite3.IntegrityError:
        return jsonify(error="A config with this name and type already exists in your account."), 409
    return jsonify(automation_config_record(updated))


@app.post("/api/automation/configs/<int:config_id>/<action>")
@login_required
def api_set_automation_config_enabled(config_id, action):
    db().execute("BEGIN IMMEDIATE")
    item = owned_automation_config(config_id)
    if action not in ("disable", "enable") or item["kind"] != "workflow":
        abort(400, "Only workflows can be disabled or enabled.")
    enabled = action == "enable"
    with db():
        if enabled and not item["enabled"]:
            events.skip_disabled_occurrences(db(), config_id)
        db().execute(
            "UPDATE automation_configs SET enabled=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND owner_id=?", (int(enabled), config_id, session["user_id"]))
    return jsonify(automation_config_record(owned_automation_config(config_id)))


@app.delete("/api/automation/configs/<int:config_id>")
@login_required
def api_delete_automation_config(config_id):
    db().execute("BEGIN IMMEDIATE")
    owned_automation_config(config_id)
    if db().execute("SELECT 1 FROM automation_runs WHERE workflow_config_id=? AND status='running'",
                    (config_id,)).fetchone():
        abort(409, "Finish or stop the active run before deleting this workflow.")
    with db():
        # Deleting a workflow also removes its triggers; runs still waiting are cancelled.
        db().execute(
            "UPDATE automation_runs SET status = 'cancelled', finished_at = ?, control_action=NULL, "
            "error = 'The workflow was deleted.' "
            "WHERE workflow_config_id = ? AND owner_id = ? AND status = 'queued'",
            (events.stamp(events.utc_now()), config_id, session["user_id"]),
        )
        db().execute(
            "DELETE FROM automation_configs WHERE id = ? AND owner_id = ?",
            (config_id, session["user_id"]),
        )
    return "", 204


def owned_workflow_trigger(trigger_id):
    item = db().execute(
        events.TRIGGER_SELECT + "WHERE t.id = ? AND t.owner_id = ?",
        (trigger_id, session["user_id"]),
    ).fetchone()
    if item is None:
        abort(404)
    return item


def owned_automation_run(run_id):
    item = db().execute(
        "SELECT * FROM automation_runs WHERE id = ? AND owner_id = ?",
        (run_id, session["user_id"]),
    ).fetchone()
    if item is None:
        abort(404)
    return item


def list_limit(default=50, maximum=200):
    value = request.args.get("limit", str(default))
    if not value.isdecimal() or not 1 <= int(value) <= maximum:
        abort(400, f"limit must be a number from 1 to {maximum}.")
    return int(value)


def save_workflow_trigger(trigger_id=None):
    payload = request_json_object()
    if set(payload) != {"name", "workflow_config_id", "definition"}:
        abort(400, "Provide name, workflow_config_id, and definition.")
    try:
        with db():
            saved_id, secret = events.save_trigger(
                db(), session["user_id"], payload["name"], payload["workflow_config_id"],
                payload["definition"], trigger_id,
            )
    except ValueError as exc:
        abort(400, str(exc))
    except sqlite3.IntegrityError:
        abort(409, "A workflow trigger with this name already exists in your account.")
    record = events.trigger_record(owned_workflow_trigger(saved_id), request.url_root)
    if secret is not None:
        # Shown once: the caller must store it to sign webhook requests.
        record["webhook_secret"] = secret
    return record


@app.get("/api/automation/triggers")
@login_required
def api_workflow_triggers():
    items = db().execute(
        events.TRIGGER_SELECT + "WHERE t.owner_id = ? ORDER BY t.id DESC", (session["user_id"],)
    ).fetchall()
    return jsonify(triggers=[events.trigger_record(item, request.url_root) for item in items])


@app.post("/api/automation/triggers")
@login_required
def api_create_workflow_trigger():
    return jsonify(save_workflow_trigger()), 201


@app.get("/api/automation/triggers/<int:trigger_id>")
@login_required
def api_read_workflow_trigger(trigger_id):
    return jsonify(events.trigger_record(owned_workflow_trigger(trigger_id), request.url_root))


@app.put("/api/automation/triggers/<int:trigger_id>")
@login_required
def api_update_workflow_trigger(trigger_id):
    owned_workflow_trigger(trigger_id)
    return jsonify(save_workflow_trigger(trigger_id))


@app.post("/api/automation/triggers/<int:trigger_id>/<any(pause, resume):action>")
@login_required
def api_toggle_workflow_trigger(trigger_id, action):
    db().execute("BEGIN IMMEDIATE")
    owned_workflow_trigger(trigger_id)
    try:
        with db():
            events.set_trigger_enabled(db(), session["user_id"], trigger_id, action == "resume")
    except ValueError as exc:
        abort(400, str(exc))
    return jsonify(events.trigger_record(owned_workflow_trigger(trigger_id), request.url_root))


@app.delete("/api/automation/triggers/<int:trigger_id>")
@login_required
def api_delete_workflow_trigger(trigger_id):
    owned_workflow_trigger(trigger_id)
    with db():
        db().execute(
            "DELETE FROM workflow_triggers WHERE id = ? AND owner_id = ?",
            (trigger_id, session["user_id"]),
        )
    return "", 204


@app.post("/api/automation/workflows/<int:config_id>/runs")
@login_required
def api_run_workflow(config_id):
    payload = request_json_object()
    db().execute("BEGIN IMMEDIATE")
    config = owned_automation_config(config_id)
    if config["kind"] != "workflow":
        abort(400, "Only a workflow config can be run.")
    if not config["enabled"]:
        abort(409, "This workflow is disabled. Enable it before starting a run.")
    if set(payload) - {"inputs", "request_key"}:
        abort(400, "Provide inputs and, optionally, request_key.")
    inputs = payload.get("inputs", {})
    key = payload.get("request_key")
    if key is not None and (not isinstance(key, str) or not events.EVENT_ID.fullmatch(key)):
        abort(400, "request_key must be 1-128 letters, digits, or . _ : - characters.")
    try:
        events.validate_run_inputs(inputs)
        validate_definition(json.loads(config["config_json"]), inputs)
    except (ValueError, ValidationError) as exc:
        abort(400, str(getattr(exc, "message", exc)))
    dedupe_key = f"manual:{key}" if key else None
    try:
        with db():
            run_id = events.enqueue_run(db(), config, "manual", inputs, dedupe_key=dedupe_key)
    except events.QueueFull as exc:
        abort(429, str(exc))
    if run_id is None:
        # The same request_key was already used: return the original run.
        run = db().execute(
            "SELECT * FROM automation_runs WHERE owner_id = ? AND dedupe_key = ?",
            (session["user_id"], dedupe_key),
        ).fetchone()
        return jsonify(events.run_record(run))
    return jsonify(events.run_record(owned_automation_run(run_id))), 202


@app.get("/api/automation/runs")
@login_required
def api_automation_runs():
    status = request.args.get("status")
    query = "SELECT * FROM automation_runs WHERE owner_id = ?"
    values = [session["user_id"]]
    if status is not None:
        controls = {value: key for key, value in events.CONTROL_STATES.items()}
        if status in controls:
            query += " AND status = ? AND control_action = ?"
            values.extend(controls[status])
        elif status in ("queued", "running", "succeeded", "failed", "cancelled"):
            query += " AND status = ? AND control_action IS NULL"
            values.append(status)
        else:
            abort(400, "Invalid workflow run status.")
    items = db().execute(query + " ORDER BY id DESC LIMIT ?", values + [list_limit()]).fetchall()
    return jsonify(runs=[events.run_record(item) for item in items])


@app.get("/api/automation/genai-reporting")
@login_required
def api_genai_reporting():
    if (app.config.get("A2A_REPORT_OWNER_ID") != session["user_id"]
            or not app.config.get("A2A_REPORTING_DATABASE")):
        abort(403, "GenAI reporting must be configured for this workflow's account.")
    base = os.environ.get("CLIOSIGHT_A2A_PUBLIC_BASE_URL", "").rstrip("/")
    if not base:
        abort(503, "The A2A public base URL is not configured.")
    if base != request.url_root.rstrip("/"):
        abort(409, "Workflow server and A2A reporting origin must match.")
    return jsonify(agent_card_url=base + "/.well-known/agent-card.json")


@app.post("/api/automation/runs/<int:run_id>/genai-approve")
@login_required
def api_approve_genai_cases(run_id):
    payload = request_json_object()
    if (set(payload) != {"step", "fingerprint", "confirmed"}
            or payload["confirmed"] is not True):
        abort(400, "Confirm that you reviewed all required languages and tests.")
    with db():
        db().execute("BEGIN IMMEDIATE")
        run = owned_automation_run(run_id)
        if run["status"] != "queued" or run["control_action"] != "pause":
            abort(409, "Only a paused workflow can accept a case approval.")
        steps = json.loads(run["steps_json"] or "[]")
        match = next((step for step in steps if step["code"] == payload["step"]), None)
        review = (match.get("output") or {}).get("genai", {}) if match else {}
        if (review.get("status") != "pending_review"
                or review.get("fingerprint") != payload["fingerprint"]):
            abort(409, "Cases changed or no human review is pending. Refresh run details.")
        review["approved_fingerprint"] = review["fingerprint"]
        review["approved_by"] = session["username"]
        review["approved_at"] = events.stamp(events.utc_now())
        db().execute("UPDATE automation_runs SET steps_json=? WHERE id=?",
                     (json.dumps(steps, sort_keys=True), run_id))
    return jsonify(events.run_record(owned_automation_run(run_id), detail=True))


@app.post("/api/automation/runs/<int:run_id>/genai-review-answers")
@login_required
def api_review_genai_answers(run_id):
    payload = request_json_object()
    if (set(payload) != {"step", "fingerprint", "decisions", "confirmed"}
            or payload["confirmed"] is not True or not isinstance(payload["decisions"], dict)
            or any(type(value) is not bool for value in payload["decisions"].values())):
        abort(400, "Confirm and provide a decision for every disputed answer.")
    with db():
        db().execute("BEGIN IMMEDIATE")
        run = owned_automation_run(run_id)
        if run["status"] != "queued" or run["control_action"] != "pause":
            abort(409, "Only a paused workflow can accept answer reviews.")
        steps = json.loads(run["steps_json"] or "[]")
        match = next((step for step in steps if step["code"] == payload["step"]), None)
        review = (match.get("output") or {}).get("genai", {}) if match else {}
        answers = review.get("answers")
        if (review.get("status") != "pending_answer_review"
                or review.get("fingerprint") != payload["fingerprint"]
                or not isinstance(answers, list)
                or set(payload["decisions"]) != {str(answer["index"]) for answer in answers}
                or review.get("answer_review")):
            abort(409, "Answers changed or no answer review is pending. Refresh run details.")
        review["answer_review"] = {
            "fingerprint": review["fingerprint"], "decisions": payload["decisions"],
            "reviewed_by": session["username"], "reviewed_at": events.stamp(events.utc_now()),
        }
        db().execute("UPDATE automation_runs SET steps_json=? WHERE id=?",
                     (json.dumps(steps, sort_keys=True), run_id))
    return jsonify(events.run_record(owned_automation_run(run_id), detail=True))


@app.get("/api/automation/runs/<int:run_id>")
@login_required
def api_read_automation_run(run_id):
    return jsonify(events.run_record(owned_automation_run(run_id), detail=True))


@app.post("/api/automation/runs/<int:run_id>/cancel")
@login_required
def api_cancel_automation_run(run_id):
    owned_automation_run(run_id)
    with db():
        cursor = db().execute(
            "UPDATE automation_runs SET status = 'cancelled', control_action=NULL, finished_at = ? "
            "WHERE id = ? AND owner_id = ? AND status = 'queued'",
            (events.stamp(events.utc_now()), run_id, session["user_id"]),
        )
    if not cursor.rowcount:
        abort(409, "Only a run that is still waiting can be cancelled.")
    return jsonify(events.run_record(owned_automation_run(run_id)))


@app.post("/api/automation/runs/<int:run_id>/<action>")
@login_required
def api_control_automation_run(run_id, action):
    db().execute("BEGIN IMMEDIATE")
    run = owned_automation_run(run_id)
    if action == "pause":
        if run["status"] not in ("queued", "running") or run["control_action"]:
            abort(409, "Only a queued or running workflow can be paused.")
        with db():
            db().execute("UPDATE automation_runs SET control_action='pause' WHERE id=?",
                         (run_id,))
    elif action == "stop":
        if run["status"] not in ("queued", "running") or run["control_action"] == "stop":
            abort(409, "Only a queued or running workflow can be stopped.")
        with db():
            if run["status"] == "queued":
                db().execute(
                    "UPDATE automation_runs SET status='cancelled', control_action=NULL, "
                    "finished_at=?, error='Run stopped by the user.' WHERE id=?",
                    (events.stamp(events.utc_now()), run_id))
            else:
                db().execute("UPDATE automation_runs SET control_action='stop' WHERE id=?",
                             (run_id,))
    elif action == "resume":
        if run["status"] != "queued" or run["control_action"] != "pause":
            abort(409, "Only a paused workflow can be resumed.")
        if not owned_automation_config(run["workflow_config_id"])["enabled"]:
            abort(409, "Enable this workflow before resuming.")
        with db():
            db().execute("UPDATE automation_runs SET control_action=NULL WHERE id=?", (run_id,))
    else:
        abort(400, "action must be pause, stop, or resume.")
    return jsonify(events.run_record(owned_automation_run(run_id)))


@app.post("/api/automation/runs/<int:run_id>/retry")
@login_required
def api_retry_automation_run(run_id):
    db().execute("BEGIN IMMEDIATE")
    run = owned_automation_run(run_id)
    if run["status"] not in ("failed", "cancelled"):
        abort(409, "Only a failed or cancelled run can be retried.")
    if run["workflow_config_id"] is None:
        abort(409, "This run's workflow was deleted.")
    config = owned_automation_config(run["workflow_config_id"])
    if not config["enabled"]:
        abort(409, "This workflow is disabled. Enable it before retrying the run.")
    try:
        with db():
            new_id = events.enqueue_run(db(), config, "retry", json.loads(run["inputs_json"]))
    except events.QueueFull as exc:
        abort(429, str(exc))
    return jsonify(events.run_record(owned_automation_run(new_id))), 202


@app.get("/api/automation/events")
@login_required
def api_automation_events():
    items = db().execute(
        "SELECT * FROM automation_events WHERE owner_id = ? AND archive_id IS NULL "
        "ORDER BY id DESC LIMIT ?",
        (session["user_id"], list_limit()),
    ).fetchall()
    return jsonify(events=[events.event_record(item) for item in items])


@app.post("/api/automation/event-archives")
@login_required
def api_archive_automation_events():
    payload = request_json_object()
    days = payload.get("retention_days")
    if set(payload) != {"retention_days"} or type(days) is not int or not 1 <= days <= 3650:
        abort(400, "retention_days must be an integer from 1 to 3650.")
    now = events.utc_now()
    archive_id = uuid.uuid4().hex
    with db():
        cursor = db().execute(
            "UPDATE automation_events SET archive_id=?, archived_at=?, archive_expires_at=? "
            "WHERE owner_id=? AND archive_id IS NULL",
            (archive_id, events.stamp(now), events.stamp(now + timedelta(days=days)),
             session["user_id"]),
        )
        if not cursor.rowcount:
            abort(409, "There are no recent events to archive.")
        count = cursor.rowcount
    return jsonify(id=archive_id, count=count, archived_at=events.stamp(now),
                   expires_at=events.stamp(now + timedelta(days=days))), 201


def archive_before_id():
    before = request.args.get("before")
    if before is not None and (not before.isdecimal() or len(before) > 19
                               or not 1 <= int(before) <= 9223372036854775807):
        abort(400, "before must be a positive event ID.")
    return int(before) if before is not None else None


@app.get("/api/automation/event-archives")
@login_required
def api_automation_event_archives():
    before = archive_before_id()
    limit = list_limit()
    items = db().execute(
        "SELECT archive_id AS id, MIN(archived_at) AS archived_at, "
        "MIN(archive_expires_at) AS expires_at, COUNT(*) AS count, MAX(id) AS last_event_id "
        "FROM automation_events WHERE owner_id=? AND archive_id IS NOT NULL "
        "AND archive_expires_at > ? GROUP BY archive_id "
        "HAVING (? IS NULL OR MAX(id) < ?) ORDER BY MAX(id) DESC LIMIT ?",
        (session["user_id"], events.stamp(events.utc_now()), before, before, limit + 1),
    ).fetchall()
    return jsonify(archives=[dict(item) for item in items[:limit]],
                   next_before=items[limit - 1]["last_event_id"] if len(items) > limit else None)


def owned_event_archive(archive_id):
    if not re.fullmatch(r"[0-9a-f]{32}", archive_id):
        abort(404)
    item = db().execute(
        "SELECT MIN(archived_at) AS archived_at, MIN(archive_expires_at) AS expires_at, "
        "COUNT(*) AS count FROM automation_events WHERE owner_id=? AND archive_id=? "
        "AND archive_expires_at > ?",
        (session["user_id"], archive_id, events.stamp(events.utc_now())),
    ).fetchone()
    if not item["count"]:
        abort(404)
    return {"id": archive_id, **dict(item)}


def archived_event_record(item):
    return {**events.event_record(item), "dedupe_key": item["dedupe_key"]}


@app.get("/api/automation/event-archives/<archive_id>")
@login_required
def api_read_automation_event_archive(archive_id):
    archive = owned_event_archive(archive_id)
    before = archive_before_id()
    limit = list_limit()
    items = db().execute(
        "SELECT * FROM automation_events WHERE owner_id=? AND archive_id=? "
        "AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?",
        (session["user_id"], archive_id, before, before, limit + 1),
    ).fetchall()
    return jsonify(archive=archive, events=[archived_event_record(item) for item in items[:limit]],
                   next_before=items[limit - 1]["id"] if len(items) > limit else None)


@app.delete("/api/automation/event-archives/<archive_id>")
@login_required
def api_delete_automation_event_archive(archive_id):
    with db():
        db().execute("BEGIN IMMEDIATE")
        owned_event_archive(archive_id)
        db().execute(
            "DELETE FROM automation_events WHERE owner_id=? AND archive_id=?",
            (session["user_id"], archive_id),
        )
    return "", 204


@app.get("/api/automation/event-archives/<archive_id>/download")
@login_required
def api_download_automation_event_archive(archive_id):
    db().execute("BEGIN")
    archive = owned_event_archive(archive_id)
    owner_id = session["user_id"]
    with ExitStack() as stack:
        output = stack.enter_context(tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b"))
        output.write(('{"archive":' + json.dumps(archive) + ',"events":[').encode("utf-8"))
        first = True
        for item in db().execute(
            "SELECT * FROM automation_events WHERE owner_id=? AND archive_id=? ORDER BY id DESC",
            (owner_id, archive_id),
        ):
            if not first:
                output.write(b",")
            output.write(json.dumps(archived_event_record(item)).encode("utf-8"))
            first = False
        output.write(b"]}")
        size = output.tell()
        output.seek(0)
        response = send_file(output, mimetype="application/json", as_attachment=True,
                             download_name=f"cliosight-events-{archive_id}.json")
        response.content_length = size
        stack.pop_all()
        return response


@app.post("/api/automation/events")
@login_required
def api_publish_automation_event():
    payload = request_json_object()
    if set(payload) - {"event_type", "payload", "event_id"} or "event_type" not in payload:
        abort(400, "Provide event_type and, optionally, payload and event_id.")
    event_type = payload["event_type"]
    if not isinstance(event_type, str) or not events.CUSTOM_EVENT.fullmatch(event_type):
        abort(400, "event_type must be a custom name such as custom.order_paid.")
    event_id = payload.get("event_id")
    if event_id is not None and (not isinstance(event_id, str)
                                 or not events.EVENT_ID.fullmatch(event_id)):
        abort(400, "event_id must be 1-128 letters, digits, or . _ : - characters.")
    try:
        with db():
            result = events.publish_event(
                db(), session["user_id"], event_type, payload.get("payload", {}), "api",
                dedupe_key=f"api:{event_id}" if event_id else None,
            )
    except ValueError as exc:
        abort(400, str(exc))
    return jsonify(result), 200 if result["duplicate"] else 202


@app.post("/api/automation/webhooks/<token>")
def api_automation_webhook(token):
    trigger = db().execute(
        events.TRIGGER_SELECT + "WHERE t.webhook_token = ? AND t.kind = 'webhook'", (token,)
    ).fetchone()
    if trigger is None:
        abort(404)
    if request.content_length is None or request.content_length > events.MAX_PAYLOAD_BYTES:
        abort(413, "A webhook body must be at most 64 KB.")
    body = request.get_data()
    timestamp = request.headers.get("X-Cliosight-Timestamp", "")
    expected = "sha256=" + hmac.new(
        trigger["webhook_secret"].encode(), timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    if (not timestamp.isdecimal() or abs(time.time() - int(timestamp)) > 300
            or not hmac.compare_digest(
                expected.encode(), request.headers.get("X-Cliosight-Signature", "").encode())):
        abort(401, "Invalid or expired webhook signature.")
    event_id = request.headers.get("X-Cliosight-Event-Id", "")
    if not events.EVENT_ID.fullmatch(event_id):
        abort(400, "X-Cliosight-Event-Id must be 1-128 letters, digits, or . _ : - characters.")
    if not trigger["enabled"]:
        abort(409, "This webhook trigger is paused.")
    if not trigger["workflow_enabled"]:
        abort(409, "This workflow is disabled.")
    try:
        payload = json.loads(body)
        with db():
            result = events.publish_event(
                db(), trigger["owner_id"], events.WEBHOOK_EVENT, payload, "webhook",
                dedupe_key=f"webhook:{trigger['id']}:{event_id}", only_trigger_id=trigger["id"],
            )
    except ValueError:
        abort(400, "The webhook body must be a JSON object.")
    return jsonify(accepted=True, duplicate=result["duplicate"],
                   runs_queued=result["runs_queued"]), 200 if result["duplicate"] else 202


def summary_source(kind, item_id, payload):
    """The table to summarize: a report or dataset by ID, or a table sent in the request."""
    if kind == "report":
        item = owned_report(item_id)
        headers, rows = parse_csv(item["content"])
        name = item["name"]
    elif kind == "dataset":
        item = owned_dataset(item_id)
        headers, rows = parse_csv(saved_dataset_content(item))
        name = item["name"]
    else:
        table = payload.get("table")
        if not isinstance(table, dict):
            abort(400, 'Send the table as {"table": {"columns": [...], "rows": [...]}}.')
        try:
            headers, rows = parse_csv(json_data_to_csv(table))
        except ValueError as exc:
            abort(400, str(exc))
        name = "table sent in the request"
    return {"kind": kind, "id": item_id, "name": name}, headers, rows


def owned_ml_model(model_id):
    item = db().execute(
        "SELECT * FROM ml_models WHERE id=? AND owner_id=?", (model_id, session["user_id"])
    ).fetchone()
    if item is None:
        abort(404)
    return item


def owned_ml_job(job_id):
    item = db().execute(
        "SELECT * FROM ml_jobs WHERE id=? AND owner_id=?", (job_id, session["user_id"])
    ).fetchone()
    if item is None:
        abort(404)
    return item


@app.post("/api/ml/jobs")
@login_required
def api_create_ml_job():
    payload = request_json_object()
    operation = payload.get("operation")
    fields = {
        "train_classifier": {"operation", "dataset_id", "feature_columns", "target_column"},
        "train_regressor": {"operation", "dataset_id", "feature_columns", "target_column"},
        "predict": {"operation", "dataset_id", "model_id"},
        "evaluate": {"operation", "dataset_id", "model_id", "target_column"},
        "cluster": {"operation", "dataset_id", "feature_columns", "n_clusters"},
    }
    if not isinstance(operation, str) or operation not in fields or set(payload) != fields[operation]:
        abort(400, "Provide the required fields for a supported ML operation.")
    dataset_id = payload["dataset_id"]
    if type(dataset_id) is not int or dataset_id < 1:
        abort(400, "dataset_id must be a positive integer.")
    model_id = None
    target = payload.get("target_column")
    if operation in ("predict", "evaluate"):
        model_id = payload["model_id"]
        if type(model_id) is not int or model_id < 1:
            abort(400, "model_id must be a positive integer.")
        try:
            model = json.loads(owned_ml_model(model_id)["model_json"])
            ml_storage.validate_model(model)
        except (ValueError, OverflowError, RecursionError):
            app.logger.exception("Stored ML model %s is invalid.", model_id)
            abort(503, "Stored machine-learning model is invalid.")
        features = [item["name"] for item in model["features"]]
    else:
        features = payload["feature_columns"]
    if operation in ("train_classifier", "train_regressor", "evaluate") and (
        not isinstance(target, str) or not target
    ):
        abort(400, "target_column must be a nonempty string.")
    n_clusters = payload.get("n_clusters")
    if operation == "cluster" and (type(n_clusters) is not int or not 2 <= n_clusters <= 10):
        abort(400, "n_clusters must be an integer from 2 to 10.")
    _, columns, rows = summary_source("dataset", dataset_id, {})
    try:
        data = ml_storage.validate_table(
            columns, rows, features, target=target,
            min_rows=2 if operation in ("train_classifier", "train_regressor", "cluster") else 1,
        )
        if operation == "cluster" and n_clusters > len(data):
            raise ValueError("n_clusters cannot exceed the number of rows.")
        job_payload = {"dataset_id": dataset_id, "features": features, "target": target,
                       "model_id": model_id, "n_clusters": n_clusters, "rows": data}
        db().execute("BEGIN IMMEDIATE")
        with db():
            job_id = ml_storage.create_job(db(), session["user_id"], operation, job_payload)
    except ValueError as exc:
        abort(400, str(exc))
    except ml_storage.QueueFull as exc:
        db().rollback()
        abort(429, str(exc))
    return jsonify(ml_storage.job_record(owned_ml_job(job_id))), 202


@app.get("/api/ml/jobs/<int:job_id>")
@login_required
def api_read_ml_job(job_id):
    return jsonify(ml_storage.job_record(owned_ml_job(job_id)))


@app.get("/api/ml/models")
@login_required
def api_ml_models():
    items = db().execute(
        "SELECT * FROM ml_models WHERE owner_id=? ORDER BY id DESC", (session["user_id"],)
    ).fetchall()
    models = []
    for item in items:
        try:
            model = json.loads(item["model_json"])
            ml_storage.validate_model(model)
        except (ValueError, OverflowError, RecursionError):
            app.logger.exception("Stored ML model %s is invalid.", item["id"])
            abort(503, "Stored machine-learning model is invalid.")
        models.append({"id": item["id"], "kind": item["kind"],
                       "features": [feature["name"] for feature in model["features"]],
                       "target": model["target"], "created_at": item["created_at"]})
    return jsonify(models=models)


@app.delete("/api/ml/models/<int:model_id>")
@login_required
def api_delete_ml_model(model_id):
    owned_ml_model(model_id)
    with db():
        db().execute("DELETE FROM ml_models WHERE id=? AND owner_id=?", (model_id, session["user_id"]))
    return "", 204


def summary_payload(kind, allowed):
    payload = request_json_object()
    allowed = set(allowed) | ({"table"} if kind == "table" else set())
    unknown = set(payload) - allowed
    if unknown:
        abort(400, f"Unknown field(s): {', '.join(sorted(unknown))}. "
                   f"Allowed: {', '.join(sorted(allowed))}.")
    return payload


def owned_row_summary(request_id):
    item = db().execute(
        "SELECT * FROM row_summary_requests WHERE id = ? AND owner_id = ?",
        (request_id, session["user_id"]),
    ).fetchone()
    if item is None:
        abort(404)
    return item


@app.post("/api/reports/<int:item_id>/summary", defaults={"kind": "report"})
@app.post("/api/datasets/<int:item_id>/summary", defaults={"kind": "dataset"})
@app.post("/api/tables/summary", defaults={"kind": "table", "item_id": None})
@login_required
def api_summary(kind, item_id):
    payload = summary_payload(kind, ("instructions", "columns"))
    source, headers, rows = summary_source(kind, item_id, payload)
    try:
        result = summarization.summarize_table(
            headers, rows, payload.get("instructions"), payload.get("columns"))
    except ValueError as exc:
        abort(400, str(exc))
    except summarization.ModelError as exc:
        return jsonify(error=str(exc)), 503
    return jsonify(source=source, **result)


@app.post("/api/reports/<int:item_id>/summary-email", defaults={"kind": "report"})
@app.post("/api/datasets/<int:item_id>/summary-email", defaults={"kind": "dataset"})
@app.post("/api/tables/summary-email", defaults={"kind": "table", "item_id": None})
@login_required
def api_summary_email(kind, item_id):
    payload = summary_payload(kind, ("instructions", "columns", "to", "subject"))
    recipients = payload.get("to")
    if (not isinstance(recipients, list) or not 1 <= len(recipients) <= 10
            or not all(isinstance(address, str) and re.fullmatch(ADDRESS_PATTERN, address.strip())
                       for address in recipients)):
        abort(400, "to must contain 1-10 valid email addresses.")
    if len(set(address.strip().lower() for address in recipients)) != len(recipients):
        abort(400, "to must not contain duplicate email addresses.")
    subject = payload.get("subject")
    if subject is not None and (not isinstance(subject, str) or not subject.strip()
                                or len(subject) > 200 or "\r" in subject or "\n" in subject):
        abort(400, "subject must be 1-200 characters without line breaks.")
    source, headers, rows = summary_source(kind, item_id, payload)
    try:
        result = summarization.summarize_table(
            headers, rows, payload.get("instructions"), payload.get("columns"))
        frame = pd.DataFrame([{"summary": result["summary"], **result}])
        email = send_summary_email(
            {"to": recipients, "name": source["name"], "mode": "table",
             "subject": subject},
            frame, f"api-{uuid.uuid4().hex}",
        )
    except ValueError as exc:
        abort(400, str(exc))
    except summarization.ModelError as exc:
        return jsonify(error=str(exc)), 503
    except MailError as exc:
        return jsonify(error=str(exc)), 502
    return jsonify(source=source, summary=result["summary"], review_required=True, email=email)


@app.post("/api/reports/<int:item_id>/row-summaries", defaults={"kind": "report"})
@app.post("/api/datasets/<int:item_id>/row-summaries", defaults={"kind": "dataset"})
@app.post("/api/tables/row-summaries", defaults={"kind": "table", "item_id": None})
@login_required
def api_create_row_summary(kind, item_id):
    payload = summary_payload(
        kind, ("instructions", "columns", "summary_column", "limit", "save_as"))
    source, headers, rows = summary_source(kind, item_id, payload)
    try:
        options = summarization.row_options(payload, headers, len(rows))
        # Fail now, not minutes later in the queue, if the model cannot be used.
        summarization.check_model()
        with db():
            request_id = summarization.create_request(
                db(), session["user_id"], source, headers, rows, options)
    except ValueError as exc:
        abort(400, str(exc))
    except summarization.QueueFull as exc:
        abort(429, str(exc))
    except summarization.ModelError as exc:
        return jsonify(error=str(exc)), 503
    return jsonify(summarization.request_record(owned_row_summary(request_id))), 202


@app.get("/api/row-summaries")
@login_required
def api_row_summaries():
    items = db().execute(
        "SELECT * FROM row_summary_requests WHERE owner_id = ? ORDER BY id DESC LIMIT ?",
        (session["user_id"], list_limit()),
    ).fetchall()
    return jsonify(requests=[summarization.request_record(item) for item in items])


@app.get("/api/row-summaries/<int:request_id>")
@login_required
def api_read_row_summary(request_id):
    return jsonify(summarization.request_record(owned_row_summary(request_id), detail=True))


@app.post("/api/row-summaries/<int:request_id>/email")
@login_required
def api_email_row_summary(request_id):
    item = owned_row_summary(request_id)
    payload = request_json_object()
    allowed = {"to", "subject", "preview_rows"}
    unknown = set(payload) - allowed
    if unknown:
        abort(400, f"Unknown field(s): {', '.join(sorted(unknown))}.")
    recipients = payload.get("to")
    if (not isinstance(recipients, list) or not 1 <= len(recipients) <= 10
            or not all(isinstance(address, str) and re.fullmatch(ADDRESS_PATTERN, address.strip())
                       for address in recipients)):
        abort(400, "to must contain 1-10 valid email addresses.")
    if len(set(address.strip().lower() for address in recipients)) != len(recipients):
        abort(400, "to must not contain duplicate email addresses.")
    subject = payload.get("subject")
    if subject is not None and (not isinstance(subject, str) or not subject.strip()
                                or len(subject) > 200 or "\r" in subject or "\n" in subject):
        abort(400, "subject must be 1-200 characters without line breaks.")
    record = summarization.request_record(item, detail=True)
    if record["status"] != "succeeded":
        abort(409, "Row summaries must finish successfully before they can be emailed.")
    source = record["source"]
    preview_rows = payload.get("preview_rows", 5)
    if not isinstance(preview_rows, int) or not 1 <= preview_rows <= 10:
        abort(400, "preview_rows must be an integer from 1 to 10.")
    try:
        frame = pd.DataFrame(record["rows"], columns=record["columns"])
        email = send_summary_email(
            {"to": recipients, "name": source["name"], "mode": "rows",
             "summary_column": record["summary_column"], "preview_rows": preview_rows,
             "subject": subject},
            frame, f"api-{uuid.uuid4().hex}",
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except MailError as exc:
        return jsonify(error=str(exc)), 502
    return jsonify(email=email, request_id=request_id, review_required=True)


@app.post("/api/row-summaries/<int:request_id>/cancel")
@login_required
def api_cancel_row_summary(request_id):
    owned_row_summary(request_id)
    with db():
        cancelled = summarization.cancel_request(db(), session["user_id"], request_id)
    if not cancelled:
        abort(409, "This request has already finished.")
    return jsonify(summarization.request_record(owned_row_summary(request_id)))


def json_data_to_csv(payload):
    headers = payload.get("columns")
    rows = payload.get("rows")
    if not isinstance(headers, list) or not all(isinstance(header, str) for header in headers):
        raise ValueError("columns must be a list of strings.")
    if not isinstance(rows, list) or len(rows) > 100000:
        raise ValueError("rows must be a list containing at most 100,000 rows.")
    for row in rows:
        if not isinstance(row, list) or len(row) != len(headers):
            raise ValueError("Every row must be a list matching the column count.")
        for value in row:
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError("Data values must be strings, numbers, booleans, or null.")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Numbers must be finite.")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    content = output.getvalue()
    if len(content.encode("utf-8")) > 5 * 1024 * 1024:
        raise ValueError("Data exceeds the 5 MB limit.")
    parse_csv(content)
    return content


def create_prepared_dataset(item, name, options):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        raise ValueError("Enter a dataset name of at most 200 characters.")
    if not isinstance(options, dict):
        raise ValueError("options must be an object.")
    if item["draft"] is not None:
        raise ValueError("Save or discard your CSV changes before preparing data.")
    headers, rows = parse_csv(saved_dataset_content(item))
    prepared, summary = prepare_rows(headers, rows, options)
    content = json_data_to_csv({"columns": headers, "rows": prepared})
    dataset_id, _ = persist_dataset(name.strip(), content, session["user_id"], item["storage_backend"])
    return dataset_id, summary


def create_ml_datasets(item, name, options):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 180:
        raise ValueError("Enter a dataset name of at most 180 characters.")
    if item["draft"] is not None:
        raise ValueError("Save or discard your CSV changes before preparing data.")
    headers, rows = parse_csv(saved_dataset_content(item))
    result_headers, parts, summary = prepare_ml_splits(headers, rows, options)
    contents = {part: json_data_to_csv({"columns": result_headers, "rows": values})
                for part, values in parts.items()}
    created_mysql = []
    committed = False
    ids = {}
    try:
        with db():
            for part, content in contents.items():
                key = uuid.uuid4().hex if item["storage_backend"] == "mysql" else None
                ids[part] = create_dataset_record(
                    f"{name.strip()} - {part}", content, session["user_id"], item["storage_backend"], key
                )
                if key is not None:
                    created_mysql.append(key)
        committed = True
    finally:
        if not committed:
            failures = []
            for key in created_mysql:
                try:
                    mysql_storage.remove(app.config["MYSQL_INSTANCE"], key)
                except mysql_storage.MySQLStorageError as exc:
                    app.logger.error("Could not clean up prepared MySQL dataset %s: %s", key, exc)
                    failures.append(key)
            if failures:
                raise mysql_storage.MySQLStorageError("Preparation failed and MySQL cleanup was incomplete.")
    return ids, summary


@app.post("/datasets/<int:dataset_id>/ml-prepare")
@login_required
def ml_prepare_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    try:
        options = {
            "train_percent": int(request.form.get("train_percent", "70")),
            "validation_percent": int(request.form.get("validation_percent", "15")),
            "seed": int(request.form.get("ml_seed", "0")),
            "numeric_columns": request.form.getlist("numeric_columns"),
            "imputation": request.form.get("imputation", "none"),
            "scaling": request.form.get("scaling", "none"),
            "categorical_columns": request.form.getlist("categorical_columns"),
            "target_column": request.form.get("target_column") or None,
            "balance": "balance" in request.form,
        }
        ids, summary = create_ml_datasets(item, request.form.get("name", ""), options)
    except ValueError as exc:
        flash(f"ML preparation failed: {exc}")
        return redirect(url_for("dataset", dataset_id=dataset_id))
    flash(f"Created training, validation and test datasets: {summary['rows']['train']}, "
          f"{summary['rows']['validation']} and {summary['rows']['test']} rows. "
          "The source was not changed.")
    return render_template("ml_preparation.html", ids=ids, summary=summary)


@app.post("/api/datasets/<int:dataset_id>/ml-prepare")
@login_required
def api_ml_prepare_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    payload = request_json_object()
    if set(payload) - {"name", "options"}:
        abort(400, "Unknown ML preparation field.")
    try:
        ids, summary = create_ml_datasets(item, payload.get("name"), payload.get("options", {}))
    except ValueError as exc:
        abort(400, str(exc))
    return jsonify(datasets={name: {"id": dataset_id, "url": url_for("dataset", dataset_id=dataset_id, _external=True)}
                             for name, dataset_id in ids.items()}, summary=summary), 201


@app.post("/datasets/<int:dataset_id>/prepare")
@login_required
def prepare_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    try:
        count = int(request.form.get("duplicate_rows", "0"))
        seed = int(request.form.get("seed", "0"))
        options = {
            "trim": "trim" in request.form,
            "deduplicate": "deduplicate" in request.form,
            "fill_missing": request.form.get("fill_missing") if "fill_enabled" in request.form else None,
            "duplicate_rows": count,
            "seed": seed,
        }
        new_id, summary = create_prepared_dataset(item, request.form.get("name", ""), options)
    except ValueError as exc:
        flash(f"Data preparation failed: {exc}")
        return redirect(url_for("dataset", dataset_id=dataset_id))
    flash(f"Prepared a new dataset: {summary['before']['rows']} input rows, "
          f"{summary['after']['rows']} output rows. The original was not changed.")
    return redirect(url_for("dataset", dataset_id=new_id))


@app.post("/api/datasets/<int:dataset_id>/prepare")
@login_required
def api_prepare_dataset(dataset_id):
    item = owned_dataset(dataset_id)
    payload = request_json_object()
    if set(payload) - {"name", "options"}:
        abort(400, "Unknown preparation field.")
    try:
        new_id, summary = create_prepared_dataset(item, payload.get("name"), payload.get("options", {}))
    except ValueError as exc:
        abort(400, str(exc))
    return jsonify(id=new_id, url=url_for("dataset", dataset_id=new_id, _external=True),
                   summary=summary), 201


@app.put("/api/datasets/<int:dataset_id>")
@login_required
def api_write_dataset(dataset_id):
    payload = request_json_object()
    mode = payload.get("mode", "replace")
    if mode not in ("replace", "append"):
        abort(400, "mode must be replace or append.")
    try:
        content = json_data_to_csv(payload)
    except ValueError as exc:
        abort(400, str(exc))
    with db():
        db().execute("BEGIN IMMEDIATE")
        item = owned_dataset(dataset_id)
        if item["draft"] is not None:
            abort(409, "Save or discard the dataset's working copy before writing.")
        old_headers, old_rows = parse_csv(saved_dataset_content(item))
        new_headers, new_rows = parse_csv(content)
        if old_headers != new_headers:
            abort(400, "Columns must match the existing dataset, in the same order.")
        if mode == "append":
            if len(old_rows) + len(new_rows) > 100000:
                abort(400, "The combined dataset exceeds the 100,000-row limit.")
            try:
                content = json_data_to_csv({"columns": old_headers, "rows": old_rows + new_rows})
            except ValueError as exc:
                abort(400, str(exc))
        db().execute("UPDATE datasets SET content = ? WHERE id = ?", (content, dataset_id))
        if item["storage_backend"] == "mysql":
            headers, rows = parse_csv(content)
            mysql_storage.write(app.config["MYSQL_INSTANCE"], item["storage_key"], headers, rows)
        else:
            store_dataset_table(dataset_id, content)
        emit_event(session["user_id"], "dataset.updated",
                   {"dataset_id": dataset_id, "name": item["name"]})
    return jsonify(id=dataset_id, mode=mode)


@app.get("/api/reports")
@login_required
def api_reports():
    items = db().execute(
        "SELECT id, name, source_dataset_id, saved_sql FROM reports WHERE owner_id = ? ORDER BY id DESC",
        (session["user_id"],),
    ).fetchall()
    return jsonify(reports=[
        {**dict(item), "url": url_for("report", report_id=item["id"], _external=True)}
        for item in items
    ])


@app.post("/api/reports")
@login_required
def api_create_report():
    payload = request_json_object()
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        abort(400, "name must be a non-empty string of at most 200 characters.")
    name = name.strip()
    database_id = payload.get("database_id", "sqlite")
    if database_id not in ("sqlite", "mysql"):
        abort(400, "Database must be sqlite or mysql.")
    try:
        content = json_data_to_csv(payload)
    except ValueError as exc:
        abort(400, str(exc))
    dataset_name = (secure_filename(name) or "report") + ".csv"
    dataset_id, report_id = persist_dataset(dataset_name, content, session["user_id"], database_id, name)
    return jsonify(id=report_id, dataset_id=dataset_id,
                   url=url_for("report", report_id=report_id, _external=True)), 201


def report_json(item):
    headers, rows = parse_csv(item["content"])
    return jsonify(id=item["id"], name=item["name"], columns=headers, rows=rows)


@app.get("/api/reports/<int:report_id>")
@login_required
def api_read_report(report_id):
    return report_json(owned_report(report_id))


def agent_read_tool(name, arguments):
    if name in ("list_datasets", "list_reports"):
        table = "datasets" if name == "list_datasets" else "reports"
        items = db().execute(
            f"SELECT id, name FROM {table} WHERE owner_id = ? ORDER BY id DESC LIMIT 51",
            (session["user_id"],),
        ).fetchall()
        return {"items": [dict(item) for item in items[:50]], "truncated": len(items) > 50}

    if name == "read_dataset":
        item = owned_dataset(arguments["dataset_id"])
        content = saved_dataset_content(item)
    elif name == "read_report":
        item = owned_report(arguments["report_id"])
        content = item["content"]
    else:
        raise ValueError("Unavailable agent tool.")
    headers, rows = parse_csv(content)
    columns = [column[:80] for column in headers[:8]]
    preview = [[cell[:80] for cell in row[:8]] for row in rows[:5]]
    truncated = (len(headers) > 8 or len(rows) > 5
                 or any(len(column) > 80 for column in headers[:8])
                 or any(len(cell) > 80 for row in rows[:5] for cell in row[:8]))
    return {"id": item["id"], "name": item["name"], "columns": columns, "rows": preview,
            "total_rows": len(rows), "total_columns": len(headers), "truncated": truncated}


@app.post("/api/agent/query")
@login_required
def api_agent_query():
    payload = request_json_object()
    if "goal" not in payload or set(payload) - {"goal", "max_tools", "request_id"}:
        abort(400, "Provide goal and optionally max_tools and request_id.")
    try:
        max_tools = payload.get("max_tools", 1)
        agent_runtime.validate_request(payload["goal"], max_tools)
        request_id = validate_agent_request_id(payload.get("request_id", str(uuid.uuid4())))
    except ValueError as exc:
        abort(400, str(exc))

    owner_id = session["user_id"]
    with db():
        db().execute("BEGIN IMMEDIATE")
        if not events.agent_audit_event(db(), owner_id, request_id, "started", {
            "request_id": request_id, "status": "started", "max_tools": max_tools,
        }):
            abort(409, "This agent request ID has already been used.")

    attempted_tools = []
    outcome = "failed"
    failure = None
    result = None

    def execute_tool(name, arguments):
        attempted_tools.append(name)
        return agent_read_tool(name, arguments)

    try:
        try:
            result = agent_runtime.run(
                payload["goal"], execute_tool, max_tools=max_tools,
                cancellation_check=lambda: events.has_agent_audit_event(
                    db(), owner_id, request_id, "cancel_requested"
                ),
            )
            outcome = "succeeded"
        except agent_runtime.AgentCancelled:
            outcome = "cancelled"
        except (ValueError, agent_runtime.AgentError, HTTPException) as exc:
            failure = exc
    finally:
        with db():
            db().execute("BEGIN IMMEDIATE")
            if events.has_agent_audit_event(db(), owner_id, request_id, "cancel_requested"):
                outcome = "cancelled"
            review = result.get("review") if isinstance(result, dict) else None
            approved = review.get("approved") if isinstance(review, dict) else None
            answer = result.get("answer") if isinstance(result, dict) else None
            answer_hmac = (
                agent_answer_hmac(answer)
                if outcome == "succeeded" and approved is True and isinstance(answer, str) else None
            )
            events.agent_audit_event(db(), owner_id, request_id, "finished", {
                "request_id": request_id, "status": outcome, "tools": attempted_tools,
                "review_approved": approved if type(approved) is bool else None,
                "answer_hmac": answer_hmac,
            })
    if outcome == "cancelled":
        return jsonify(error="The agent request was cancelled.", request_id=request_id), 409
    if isinstance(failure, HTTPException):
        raise failure
    if isinstance(failure, ValueError):
        abort(400, str(failure))
    if isinstance(failure, agent_runtime.AgentError):
        return jsonify(error=str(failure), request_id=request_id), 503
    result["request_id"] = request_id
    return jsonify(result)


def validate_agent_request_id(value):
    try:
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError) as exc:
        raise ValueError("request_id must be a canonical UUID.") from exc
    return value


def agent_answer_hmac(answer):
    return agent_hmac(answer.encode("utf-8"))


def agent_hmac(payload):
    key = app.config["SECRET_KEY"]
    if isinstance(key, str):
        key = key.encode("utf-8")
    if not isinstance(key, bytes) or not key:
        raise RuntimeError("The application secret key is unavailable.")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


@app.post("/api/agent/query/<request_id>/cancel")
@login_required
def api_cancel_agent_query(request_id):
    try:
        request_id = validate_agent_request_id(request_id)
    except ValueError as exc:
        abort(400, str(exc))
    owner_id = session["user_id"]
    with db():
        db().execute("BEGIN IMMEDIATE")
        if not events.has_agent_audit_event(db(), owner_id, request_id, "started"):
            abort(404, "Agent request not found.")
        if events.has_agent_audit_event(db(), owner_id, request_id, "finished"):
            abort(409, "The agent request has already finished.")
        events.agent_audit_event(db(), owner_id, request_id, "cancel_requested", {
            "request_id": request_id, "status": "cancel_requested",
        })
    return jsonify(request_id=request_id, status="cancel_requested"), 202


def agent_proposal_confirmation(proposal):
    encoded = json.dumps(proposal, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return agent_hmac(encoded.encode("utf-8"))


def owned_agent_proposal(proposal_id):
    proposal = events.get_agent_proposal_event(db(), session["user_id"], proposal_id, "created")
    if proposal is None:
        abort(404, "Agent proposal not found.")
    if (not isinstance(proposal, dict)
            or set(proposal) != {"proposal_id", "request_id", "name", "answer", "expires_at"}
            or proposal["proposal_id"] != proposal_id
            or not isinstance(proposal["name"], str)
            or not proposal["name"].strip() or len(proposal["name"]) > 200
            or not isinstance(proposal["answer"], str)
            or not proposal["answer"].strip() or len(proposal["answer"]) > agent_runtime.MAX_ANSWER
            or not isinstance(proposal["expires_at"], str)):
        raise ValueError("Stored agent proposal is invalid.")
    validate_agent_request_id(proposal["request_id"])
    try:
        expiry = datetime.fromisoformat(proposal["expires_at"])
        if expiry.tzinfo is None or events.stamp(expiry) != proposal["expires_at"]:
            raise ValueError
    except ValueError as exc:
        raise ValueError("Stored agent proposal expiry is invalid.") from exc
    return proposal


@app.post("/api/agent/proposals")
@login_required
def api_create_agent_proposal():
    payload = request_json_object()
    if set(payload) != {"request_id", "name", "answer"}:
        abort(400, "Provide request_id, name and answer.")
    try:
        request_id = validate_agent_request_id(payload["request_id"])
    except ValueError as exc:
        abort(400, str(exc))
    name, answer = payload["name"], payload["answer"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        abort(400, "name must be a non-empty string of at most 200 characters.")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > agent_runtime.MAX_ANSWER:
        abort(400, "answer must be a non-empty reviewed agent answer.")
    owner_id = session["user_id"]
    with db():
        db().execute("BEGIN IMMEDIATE")
        audit = events.get_agent_audit_event(db(), owner_id, request_id, "finished")
        digest = audit.get("answer_hmac") if isinstance(audit, dict) else None
        if (not isinstance(audit, dict) or audit.get("status") != "succeeded"
                or audit.get("review_approved") is not True or not isinstance(digest, str)
                or not hmac.compare_digest(digest, agent_answer_hmac(answer))):
            abort(409, "The answer is not an approved result of this account's agent request.")
        proposal_id = str(uuid.uuid4())
        proposal = {
            "proposal_id": proposal_id, "request_id": request_id, "name": name.strip(),
            "answer": answer, "expires_at": events.stamp(events.utc_now() + timedelta(minutes=15)),
        }
        if not events.agent_proposal_event(db(), owner_id, proposal_id, "created", proposal):
            raise RuntimeError("Could not allocate a unique agent proposal.")
    return jsonify(**proposal, status="pending", confirmation=agent_proposal_confirmation(proposal)), 201


@app.get("/api/agent/proposals/<proposal_id>")
@login_required
def api_get_agent_proposal(proposal_id):
    try:
        proposal_id = validate_agent_request_id(proposal_id)
        proposal = owned_agent_proposal(proposal_id)
    except ValueError as exc:
        abort(400, str(exc))
    owner_id = session["user_id"]
    approved = events.get_agent_proposal_event(db(), owner_id, proposal_id, "approved")
    rejected = events.get_agent_proposal_event(db(), owner_id, proposal_id, "rejected")
    status = ("approved" if approved else "rejected" if rejected else
              "expired" if proposal["expires_at"] <= events.stamp(events.utc_now()) else "pending")
    return jsonify(**proposal, status=status, confirmation=agent_proposal_confirmation(proposal),
                   result=approved)


@app.post("/api/agent/proposals/<proposal_id>/approve")
@login_required
def api_approve_agent_proposal(proposal_id):
    try:
        proposal_id = validate_agent_request_id(proposal_id)
    except ValueError as exc:
        abort(400, str(exc))
    payload = request_json_object()
    if (set(payload) != {"confirmation"} or not isinstance(payload["confirmation"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", payload["confirmation"])):
        abort(400, "Provide the proposal confirmation.")
    owner_id = session["user_id"]
    with db():
        db().execute("BEGIN IMMEDIATE")
        proposal = owned_agent_proposal(proposal_id)
        if not hmac.compare_digest(payload["confirmation"], agent_proposal_confirmation(proposal)):
            abort(409, "The proposal changed; review it again.")
        previous = events.get_agent_proposal_event(db(), owner_id, proposal_id, "approved")
        if previous is not None:
            return jsonify(**previous), 200
        if events.get_agent_proposal_event(db(), owner_id, proposal_id, "rejected") is not None:
            abort(409, "The proposal was rejected.")
        if proposal["expires_at"] <= events.stamp(events.utc_now()):
            abort(409, "The proposal has expired.")
        content = json_data_to_csv({"columns": ["agent_answer"], "rows": [[proposal["answer"]]]})
        dataset_name = (secure_filename(proposal["name"]) or "report") + ".csv"
        dataset_id = create_dataset_record(dataset_name, content, owner_id)
        report_id = create_report_record(owner_id, dataset_id, proposal["name"], content)
        result = {"proposal_id": proposal_id, "report_id": report_id, "dataset_id": dataset_id}
        if not events.agent_proposal_event(db(), owner_id, proposal_id, "approved", result):
            raise RuntimeError("Could not record agent proposal approval.")
    return jsonify(**result), 201


@app.post("/api/agent/proposals/<proposal_id>/reject")
@login_required
def api_reject_agent_proposal(proposal_id):
    try:
        proposal_id = validate_agent_request_id(proposal_id)
    except ValueError as exc:
        abort(400, str(exc))
    owner_id = session["user_id"]
    with db():
        db().execute("BEGIN IMMEDIATE")
        owned_agent_proposal(proposal_id)
        if events.get_agent_proposal_event(db(), owner_id, proposal_id, "approved") is not None:
            abort(409, "The proposal was already approved.")
        events.agent_proposal_event(db(), owner_id, proposal_id, "rejected", {
            "proposal_id": proposal_id, "status": "rejected",
        })
    return jsonify(proposal_id=proposal_id, status="rejected")


@app.get("/api/public/reports/<token>")
def api_read_public_report(token):
    return report_json(shared_report(token))


@app.post("/api/reports/<int:report_id>/rows")
@login_required
def api_append_report(report_id):
    payload = request_json_object()
    try:
        content = json_data_to_csv(payload)
    except ValueError as exc:
        abort(400, str(exc))
    with db():
        db().execute("BEGIN IMMEDIATE")
        item = owned_report(report_id)
        old_headers, old_rows = parse_csv(item["content"])
        new_headers, new_rows = parse_csv(content)
        if old_headers != new_headers:
            abort(400, "Columns must match the existing report, in the same order.")
        if len(old_rows) + len(new_rows) > 100000:
            abort(400, "The combined report exceeds the 100,000-row limit.")
        try:
            updated = json_data_to_csv({"columns": old_headers, "rows": old_rows + new_rows})
        except ValueError as exc:
            abort(400, str(exc))
        db().execute("UPDATE reports SET content = ? WHERE id = ?", (updated, report_id))
        emit_event(session["user_id"], "report.updated",
                   {"report_id": report_id, "name": item["name"]})
    return jsonify(id=report_id, rows_added=len(new_rows))


@app.delete("/api/reports/<int:report_id>")
@login_required
def api_delete_report(report_id):
    owned_report(report_id)
    with db():
        db().execute("DELETE FROM reports WHERE id = ?", (report_id,))
    return "", 204


def configure_a2a_reporting():
    names = (
        "CLIOSIGHT_A2A_REPORTING_DATABASE", "CLIOSIGHT_A2A_REPORT_TOKEN",
        "CLIOSIGHT_A2A_REPORT_OWNER_ID", "CLIOSIGHT_A2A_PUBLIC_BASE_URL",
    )
    settings = {name: os.environ.get(name) for name in names}
    if not any(name in os.environ for name in names):
        return
    if not all(settings.values()):
        raise RuntimeError("All Cliosight A2A reporting settings must be configured together.")
    try:
        owner_id = int(settings["CLIOSIGHT_A2A_REPORT_OWNER_ID"])
    except ValueError as exc:
        raise RuntimeError("CLIOSIGHT_A2A_REPORT_OWNER_ID must be a positive integer.") from exc
    report_path = Path(settings["CLIOSIGHT_A2A_REPORTING_DATABASE"])
    application_path = Path(app.config["DATABASE"])
    if (report_path.resolve() == application_path.resolve()
            or (report_path.exists() and application_path.exists()
                and os.path.samefile(report_path, application_path))):
        raise RuntimeError("A2A reporting requires a separate SQLite database.")
    import a2a_reporting
    a2a_reporting.register_a2a_reporting(
        app,
        database_path=report_path,
        submit_token=settings["CLIOSIGHT_A2A_REPORT_TOKEN"],
        owner_id=owner_id,
        public_base_url=settings["CLIOSIGHT_A2A_PUBLIC_BASE_URL"],
        on_report=import_stress_test_report,
    )
    app.config["A2A_REPORT_OWNER_ID"] = owner_id
    app.config["A2A_REPORTING_DATABASE"] = report_path.resolve()


configure_a2a_reporting()

genai_owner = os.environ.get("CLIOSIGHT_GENAI_UI_OWNER_ID")
if genai_owner is not None:
    if not genai_owner.isascii() or not genai_owner.isdecimal() or int(genai_owner) < 1:
        raise RuntimeError("CLIOSIGHT_GENAI_UI_OWNER_ID must be a positive integer.")
    app.config["GENAI_UI_OWNER_ID"] = int(genai_owner)
else:
    app.config["GENAI_UI_OWNER_ID"] = app.config.get("A2A_REPORT_OWNER_ID")


if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=5000)
