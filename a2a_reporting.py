"""Loopback-only A2A 1.0 JSON-RPC receiver for stress-test reports.

Integrate explicitly with ``register_a2a_reporting``; this module has no
application import, startup hook, email delivery, or execution side effects.
"""
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import sqlite3
import stat
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from flask import Blueprint, Response, current_app, request


MAX_METRICS_BYTES = 16_384
MAX_BODY_BYTES = 1_048_576
MAX_TASKS_PER_OWNER = 1_000
SCHEMA_VERSION = 1
SKILL_ID = "stress-test-reporting"
REQUIRED_METRIC_FIELDS = {
    "schema_version",
    "run_id",
    "period_start",
    "period_end",
    "workload",
    "model",
    "test_count",
    "failure_count",
    "mean_latency_ms",
    "p95_latency_ms",
    "token_usage",
}
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9._~-]{32,256}$")
TASK_NOT_FOUND = -32001
VERSION_NOT_SUPPORTED = -32009


class MetricsValidationError(ValueError):
    """The submitted metrics do not match the supported schema."""


class MetricsConflictError(ValueError):
    """A run ID was already used with a different validated payload."""


class TaskCapacityError(RuntimeError):
    """The configured owner's bounded report store is full."""


def validate_metrics(payload):
    """Validate schema v1 metrics without coercion or implicit defaults."""
    if not isinstance(payload, dict) or set(payload) != REQUIRED_METRIC_FIELDS:
        raise MetricsValidationError("Metrics must contain exactly the schema v1 fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != SCHEMA_VERSION:
        raise MetricsValidationError("Unsupported metrics schema_version")
    if not isinstance(payload["run_id"], str) or not RUN_ID_PATTERN.fullmatch(payload["run_id"]):
        raise MetricsValidationError("Invalid run_id")
    for field in ("workload", "model"):
        if not isinstance(payload[field], str) or not LABEL_PATTERN.fullmatch(payload[field]):
            raise MetricsValidationError("Invalid %s" % field)
    try:
        start = date.fromisoformat(payload["period_start"])
        end = date.fromisoformat(payload["period_end"])
    except (TypeError, ValueError):
        raise MetricsValidationError("period_start and period_end must be ISO dates")
    if (
        not isinstance(payload["period_start"], str)
        or not isinstance(payload["period_end"], str)
        or start.isoformat() != payload["period_start"]
        or end.isoformat() != payload["period_end"]
        or start > end
    ):
        raise MetricsValidationError("Invalid reporting period")
    for field in ("test_count", "failure_count"):
        value = payload[field]
        if type(value) is not int or not 0 <= value <= 1_000_000_000:
            raise MetricsValidationError("Invalid %s" % field)
    if payload["failure_count"] > payload["test_count"]:
        raise MetricsValidationError("failure_count cannot exceed test_count")
    for field in ("mean_latency_ms", "p95_latency_ms"):
        value = payload[field]
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or not 0 <= value <= 1_000_000_000
        ):
            raise MetricsValidationError("Invalid %s" % field)
    token_usage = payload["token_usage"]
    if token_usage is not None and (
        type(token_usage) is not int or not 0 <= token_usage <= 1_000_000_000
    ):
        raise MetricsValidationError("token_usage must be null or a nonnegative integer")
    return payload


def validate_report(payload):
    """Validate aggregate metrics or a detailed completed-run document."""
    if not isinstance(payload, dict) or payload.get("schema_version") not in (2, 3):
        return validate_metrics(payload)
    if type(payload.get("schema_version")) is not int or set(payload) != REQUIRED_METRIC_FIELDS | {"records"}:
        raise MetricsValidationError("Detailed report must contain metrics and records")
    metrics = {key: payload[key] for key in REQUIRED_METRIC_FIELDS}
    metrics["schema_version"] = 1
    validate_metrics(metrics)
    records = payload["records"]
    if not isinstance(records, list) or not 1 <= len(records) <= 100 or len(records) != metrics["test_count"]:
        raise MetricsValidationError("Detailed report requires one record per test")
    group = None
    latencies = []
    failures = 0
    completed = []
    for record in records:
        if not isinstance(record, dict):
            raise MetricsValidationError("Invalid detailed record")
        spec = record.get("case_spec")
        verdict = record.get("verdict")
        difficulty = record.get("rule_difficulty")
        if (difficulty is not None and difficulty not in ("easy", "medium", "hard", "custom")) or (
            isinstance(spec, dict) and spec.get("rule_difficulty") != difficulty
        ):
            raise MetricsValidationError("Invalid detailed rule difficulty")
        if (
            not isinstance(spec, dict)
            or not isinstance(spec.get("rule"), str) or not spec["rule"]
            or not isinstance(spec.get("checks"), list)
            or not isinstance(record.get("prompt"), str)
            or not isinstance(record.get("system"), str)
            or not isinstance(record.get("response"), str)
            or spec.get("prompt") != record["prompt"]
            or spec.get("system") != record["system"]
            or spec.get("temperature") != record.get("temperature")
            or spec.get("seed") != record.get("seed")
            or not isinstance(verdict, dict) or type(verdict.get("pass")) is not bool
            or record.get("target") != metrics["model"]
        ):
            raise MetricsValidationError("Invalid detailed record or case specification")
        fingerprint = hashlib.sha256(
            json.dumps(spec, sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        if record.get("case_fingerprint") != fingerprint:
            raise MetricsValidationError("Detailed case fingerprint does not match")
        labels = [record.get(name) for name in ("rule_id", "lang", "kind", "target")]
        run_id = record.get("run_id")
        if any(not isinstance(value, str) or not value for value in labels) or not isinstance(run_id, str):
            raise MetricsValidationError("Detailed record is missing run identifiers")
        if not RUN_ID_PATTERN.fullmatch(run_id):
            raise MetricsValidationError("Invalid detailed run ID")
        try:
            instant = datetime.fromisoformat(record["completed_at"])
            if instant.utcoffset() is None:
                raise ValueError("timezone is required")
            day = instant.astimezone(timezone.utc).date().isoformat()
            completed.append(instant)
        except (KeyError, TypeError, ValueError):
            raise MetricsValidationError("Invalid detailed completion time")
        key = (run_id, *labels, fingerprint, day)
        if group is None:
            group = key
        elif payload["schema_version"] == 2 and key != group:
            raise MetricsValidationError("Detailed records must belong to one workload group")
        if payload["schema_version"] == 3 and run_id != metrics["run_id"]:
            raise MetricsValidationError("Detailed records must belong to the reported run")
        latency = record.get("latency_ms")
        if type(latency) not in (int, float) or not math.isfinite(latency) or not 0 <= latency <= 1_000_000_000:
            raise MetricsValidationError("Invalid detailed latency")
        latencies.append(latency)
        failures += not verdict["pass"]
    run_id, rule, language, kind, target, fingerprint, day = group
    group_hash = hashlib.sha256(
        json.dumps([run_id, rule, language, kind, target, fingerprint, day], ensure_ascii=True).encode()
    ).hexdigest()
    latencies.sort()
    if payload["schema_version"] == 2:
        identity_matches = (
            metrics["run_id"] == "run:" + group_hash
            and metrics["workload"] == "%s:%s:%s:%s" % (rule, language, kind, fingerprint[:16])
            and metrics["period_start"] == day and metrics["period_end"] == day
        )
    else:
        local_day = max(completed).date().isoformat()
        identity_matches = (metrics["workload"] == "complete-run"
                            and metrics["period_start"] == local_day
                            and metrics["period_end"] == local_day)
    if (
        not identity_matches or metrics["failure_count"] != failures
        or not math.isclose(metrics["mean_latency_ms"], sum(latencies) / len(latencies))
        or metrics["p95_latency_ms"] != latencies[math.ceil(0.95 * len(latencies)) - 1]
    ):
        raise MetricsValidationError("Detailed records do not match reported metrics")
    return payload


def _report_metrics(payload):
    if payload["schema_version"] == 1:
        return payload
    return {key: 1 if key == "schema_version" else payload[key] for key in REQUIRED_METRIC_FIELDS}


def baseline_report_label(payload):
    records = payload.get("records")
    if not isinstance(records, list) or not records:
        return None
    split = None
    domain = None
    tier = None
    for record in records:
        spec = record.get("case_spec") if isinstance(record, dict) else None
        if not isinstance(spec, dict) or spec.get("baseline_tag") != "baseline-creation":
            return None
        current = spec.get("baseline_split")
        if current not in ("development", "held-out") or (split is not None and current != split):
            return None
        current_domain = spec.get("baseline_domain", "loyalty-points")
        if current_domain not in ("loyalty-points", "pmjay-senior", "loyalty-human") or (
            domain is not None and current_domain != domain
        ):
            return None
        if current_domain == "loyalty-human":
            current_tier = spec.get("baseline_tier")
            if current_tier not in ("easy", "medium", "hard") or (tier is not None and tier != current_tier):
                return None
            tier = current_tier
        split = current
        domain = current_domain
    label = "PM-JAY - " if domain == "pmjay-senior" else (
        "Loyalty Human - " + tier.capitalize() + " - " if domain == "loyalty-human" else ""
    )
    return "Baseline - " + label + split.capitalize()


def _format_number(value):
    if type(value) is int:
        return str(value)
    return format(value, ".12g")


def _format_metric_comparison(label, current, baseline, unit="", delta_unit=None):
    if current is None or baseline is None:
        return "- %s: unavailable" % label
    delta = current - baseline
    suffix = delta_unit if delta_unit is not None else unit
    return (
        "- %s: %s%s vs %s%s (delta %s%s)"
        % (
            label,
            _format_number(current),
            unit,
            _format_number(baseline),
            unit,
            "+" if delta > 0 else "",
            _format_number(delta) + suffix,
        )
    )


def _daily_failure_rate(payload):
    if payload["test_count"] == 0:
        return None
    return 100 * payload["failure_count"] / payload["test_count"]


def _latency_when_tested(payload, field):
    return payload[field] if payload["test_count"] > 0 else None


def _historical_comparison(connection, owner_id, payload):
    """Build a bounded-window comparison from exact matching daily records."""
    current_day = date.fromisoformat(payload["period_start"])
    result = {
        "current_day": current_day,
        "previous_day": None,
        "previous_day_metrics": None,
        "seven_day_start": None,
        "seven_day_end": None,
        "seven_day_coverage": 0,
        "seven_day_metrics": None,
    }
    if payload["period_start"] != payload["period_end"]:
        result["unavailable_reason"] = "current report is not a single UTC day"
        return result
    if current_day == date.min:
        result["unavailable_reason"] = "preceding dates are outside the supported calendar"
        return result

    result["seven_day_end"] = current_day - timedelta(days=1)
    if current_day >= date.min + timedelta(days=7):
        result["seven_day_start"] = current_day - timedelta(days=7)

    first_day = result["seven_day_start"] or date.min
    last_day = result["seven_day_end"]
    matching_by_day = {}
    rows = connection.execute(
        "SELECT payload_json, created_at, task_id FROM a2a_reporting_tasks "
        "WHERE owner_id = ?",
        (owner_id,),
    ).fetchall()
    for payload_json, created_at, task_id in rows:
        try:
            historical = _report_metrics(validate_report(json.loads(payload_json)))
            historical_day = date.fromisoformat(historical["period_start"])
        except (TypeError, ValueError, json.JSONDecodeError, RecursionError):
            continue
        if (
            historical["period_start"] != historical["period_end"]
            or historical["workload"] != payload["workload"]
            or historical["model"] != payload["model"]
            or not first_day <= historical_day <= last_day
        ):
            continue
        ordering = (created_at, task_id)
        previous = matching_by_day.get(historical_day)
        if previous is None or ordering > previous[0]:
            matching_by_day[historical_day] = (ordering, historical)

    previous_day = current_day - timedelta(days=1)
    result["previous_day"] = previous_day
    prior = matching_by_day.get(previous_day)
    if prior is not None:
        result["previous_day_metrics"] = prior[1]

    if result["seven_day_start"] is None:
        return result

    seven_dates = [
        current_day - timedelta(days=offset)
        for offset in range(7, 0, -1)
    ]
    result["seven_day_coverage"] = sum(day in matching_by_day for day in seven_dates)
    if result["seven_day_coverage"] != 7:
        return result

    daily = [matching_by_day[day][1] for day in seven_dates]
    tests_total = sum(item["test_count"] for item in daily)
    baseline = {
        "test_count": sum(item["test_count"] for item in daily) / 7,
        "failure_count": sum(item["failure_count"] for item in daily) / 7,
        "failure_rate": (
            100 * sum(item["failure_count"] for item in daily) / tests_total
            if tests_total
            else None
        ),
        "mean_latency_ms": (
            sum(item["mean_latency_ms"] * item["test_count"] for item in daily) / tests_total
            if tests_total
            else None
        ),
        "p95_latency_ms": None,
        "token_usage": (
            sum(item["token_usage"] for item in daily) / 7
            if all(item["token_usage"] is not None for item in daily)
            else None
        ),
    }
    result["seven_day_metrics"] = baseline
    return result


def _render_comparison(payload, comparison):
    lines = [
        "\n## Historical comparison (UTC)\n",
        "- Match key: workload fingerprint `%s`; model `%s`.\n"
        % (payload["workload"], payload["model"]),
    ]
    reason = comparison.get("unavailable_reason")
    if reason:
        lines.append("- Previous UTC day: unavailable (%s).\n" % reason)
        lines.append("- Preceding seven UTC days: unavailable (%s).\n" % reason)
        return "".join(lines)

    previous_day = comparison["previous_day"]
    previous = comparison["previous_day_metrics"]
    if previous is None:
        lines.append(
            "- Previous UTC day (%s): unavailable (no matching daily report).\n"
            % previous_day.isoformat()
        )
    else:
        lines.append("- Previous UTC day (%s):\n" % previous_day.isoformat())
        lines.append(_format_metric_comparison(
            "Test count", payload["test_count"], previous["test_count"]
        ) + "\n")
        lines.append(_format_metric_comparison(
            "Failure count", payload["failure_count"], previous["failure_count"]
        ) + "\n")
        lines.append(_format_metric_comparison(
            "Failure rate",
            _daily_failure_rate(payload),
            _daily_failure_rate(previous),
            unit="%",
            delta_unit=" percentage points",
        ) + "\n")
        lines.append(_format_metric_comparison(
            "Mean latency",
            _latency_when_tested(payload, "mean_latency_ms"),
            _latency_when_tested(previous, "mean_latency_ms"),
            " ms",
        ) + "\n")
        lines.append(_format_metric_comparison(
            "P95 latency",
            _latency_when_tested(payload, "p95_latency_ms"),
            _latency_when_tested(previous, "p95_latency_ms"),
            " ms",
        ) + "\n")
        lines.append(_format_metric_comparison(
            "Token usage", payload["token_usage"], previous["token_usage"]
        ) + "\n")

    if comparison["seven_day_start"] is None:
        lines.append(
            "- Preceding seven UTC days: unavailable "
            "(preceding dates are outside the supported calendar).\n"
        )
        return "".join(lines)
    start = comparison["seven_day_start"].isoformat()
    end = comparison["seven_day_end"].isoformat()
    baseline = comparison["seven_day_metrics"]
    if baseline is None:
        lines.append(
            "- Preceding seven UTC days (%s to %s): unavailable "
            "(matching daily coverage %d/7; all seven days are required).\n"
            % (start, end, comparison["seven_day_coverage"])
        )
        return "".join(lines)

    lines.append("- Preceding seven UTC days (%s to %s):\n" % (start, end))
    lines.append(_format_metric_comparison(
        "Average daily test count", payload["test_count"], baseline["test_count"]
    ) + "\n")
    lines.append(_format_metric_comparison(
        "Average daily failure count", payload["failure_count"], baseline["failure_count"]
    ) + "\n")
    lines.append(_format_metric_comparison(
        "Failure rate",
        _daily_failure_rate(payload),
        baseline["failure_rate"],
        unit="%",
        delta_unit=" percentage points",
    ) + "\n")
    lines.append(_format_metric_comparison(
        "Test-weighted mean latency",
        _latency_when_tested(payload, "mean_latency_ms"),
        baseline["mean_latency_ms"],
        " ms",
    ) + "\n")
    lines.append(
        "- P95 latency: unavailable (daily P95 values cannot be combined into a "
        "seven-day percentile).\n"
    )
    lines.append(_format_metric_comparison(
        "Average daily token usage", payload["token_usage"], baseline["token_usage"]
    ) + "\n")
    return "".join(lines)


def render_report(payload, historical_comparison=None):
    """Return a deterministic Markdown artifact from validated metrics."""
    count = payload["test_count"]
    passed = count - payload["failure_count"]
    pass_rate = "%.2f%%" % (100 * passed / count) if count else "n/a"
    token_usage = (
        "unavailable"
        if payload["token_usage"] is None
        else str(payload["token_usage"])
    )
    mean_latency = "%s ms" % payload["mean_latency_ms"] if count else "unavailable"
    p95_latency = "%s ms" % payload["p95_latency_ms"] if count else "unavailable"
    label = baseline_report_label(payload)
    report = (
        "# %sGenAI stress-test report\n\n"
        "- Run: `%s`\n"
        "- Period: %s to %s\n"
        "- Workload: `%s`\n"
        "- Model: `%s`\n"
        "- Tests: %d\n"
        "- Failures: %d\n"
        "- Pass rate: %s\n"
        "- Mean target-call wall time: %s\n"
        "- P95 target-call wall time: %s\n"
        "- Token usage: %s\n"
    ) % (
        (label + " - ") if label else "",
        payload["run_id"],
        payload["period_start"],
        payload["period_end"],
        payload["workload"],
        payload["model"],
        count,
        payload["failure_count"],
        pass_rate,
        mean_latency,
        p95_latency,
        token_usage,
    )
    if historical_comparison is not None:
        report += _render_comparison(payload, historical_comparison)
    return report


def _validate_database_path(database_path):
    if not isinstance(database_path, (str, os.PathLike)):
        raise ValueError("A dedicated absolute SQLite database path is required")
    path = Path(database_path)
    if not path.is_absolute() or path.name in ("", ".", ".."):
        raise ValueError("SQLite database path must be absolute")
    if not path.parent.is_dir():
        raise ValueError("SQLite database parent directory must already exist")
    try:
        info = path.lstat()
    except FileNotFoundError:
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(str(path), flags, 0o600)
        os.close(descriptor)
        info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("SQLite database must be a regular file, not a symlink")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("SQLite database permissions must be private (0600)")
    return str(path)


def _validate_configuration(database_path, submit_token, owner_id, public_base_url):
    path = _validate_database_path(database_path)
    if not isinstance(submit_token, str) or not TOKEN_PATTERN.fullmatch(submit_token):
        raise ValueError("submit_token must be a configured 32-256 character URL-safe token")
    if type(owner_id) is not int or owner_id <= 0:
        raise ValueError("owner_id must be a positive fixed integer")
    if not isinstance(public_base_url, str) or len(public_base_url) > 2048:
        raise ValueError("public_base_url must be explicitly configured")
    try:
        parsed = urlsplit(public_base_url)
        ip = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except ValueError:
        raise ValueError("public_base_url must use a numeric loopback IP")
    if (
        parsed.scheme != "http"
        or not ip.is_loopback
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("public_base_url must be a loopback HTTP origin with no path")
    return path, submit_token, owner_id, public_base_url.rstrip("/")


def _connect(database_path):
    connection = sqlite3.connect(database_path, timeout=5, isolation_level=None)
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _initialize_database(database_path):
    connection = _connect(database_path)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS a2a_reporting_tasks ("
            "task_id TEXT PRIMARY KEY, "
            "owner_id INTEGER NOT NULL CHECK (owner_id > 0), "
            "run_id TEXT NOT NULL, "
            "payload_json TEXT NOT NULL, "
            "artifact_text TEXT NOT NULL, "
            "created_at TEXT NOT NULL, "
            "UNIQUE (owner_id, run_id))"
        )
    finally:
        connection.close()


def _insert_or_get_task(database_path, owner_id, payload):
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    connection = _connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT task_id, payload_json, created_at FROM a2a_reporting_tasks "
            "WHERE owner_id = ? AND run_id = ?",
            (owner_id, payload["run_id"]),
        ).fetchone()
        if row:
            if row[1] != canonical:
                raise MetricsConflictError("run_id already exists with different metrics")
            connection.commit()
            return row[0], row[2]
        task_count = connection.execute(
            "SELECT COUNT(*) FROM a2a_reporting_tasks WHERE owner_id = ?",
            (owner_id,),
        ).fetchone()[0]
        if task_count >= MAX_TASKS_PER_OWNER:
            raise TaskCapacityError("Report storage capacity reached")
        metrics = _report_metrics(payload)
        comparison = None if payload["schema_version"] == 3 else _historical_comparison(connection, owner_id, metrics)
        artifact = render_report(payload, comparison)
        task_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        connection.execute(
            "INSERT INTO a2a_reporting_tasks "
            "(task_id, owner_id, run_id, payload_json, artifact_text, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, owner_id, payload["run_id"], canonical, artifact, created_at),
        )
        connection.commit()
        return task_id, created_at
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()


def _get_task(database_path, owner_id, task_id):
    connection = _connect(database_path)
    try:
        return connection.execute(
            "SELECT task_id, run_id, payload_json, artifact_text, created_at "
            "FROM a2a_reporting_tasks WHERE owner_id = ? AND task_id = ?",
            (owner_id, task_id),
        ).fetchone()
    finally:
        connection.close()


def _task_response(row):
    task_id, run_id, payload_json, artifact_text, created_at = row
    task = {
        "id": task_id,
        "contextId": task_id,
        "status": {
            "state": "TASK_STATE_COMPLETED",
            "timestamp": created_at,
        },
        "artifacts": [{
            "artifactId": "report-" + task_id,
            "name": "GenAI stress-test report",
            "description": "Deterministic report for run %s" % run_id,
            "parts": [{
                "text": artifact_text,
                "mediaType": "text/markdown",
            }],
        }],
        "metadata": {"run_id": run_id},
    }
    payload = json.loads(payload_json)
    if payload["schema_version"] in (2, 3):
        task["artifacts"].append({
            "artifactId": "details-" + task_id,
            "name": "Stress-test run details",
            "parts": [{"data": {"records": payload["records"]}, "mediaType": "application/json"}],
        })
    return task


def _json_response(body, status=200, headers=None):
    response = Response(
        json.dumps(body, ensure_ascii=True, separators=(",", ":")),
        status=status,
        content_type="application/json",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    for name, value in (headers or {}).items():
        response.headers[name] = value
    return response


def _rpc_error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _duplicate_rejecting_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_nonfinite_json(_value):
    raise ValueError("non-finite JSON number")


def _parse_request():
    if request.content_type != "application/json":
        raise ValueError("Content-Type must be application/json")
    length = request.content_length
    if length is None or length <= 0:
        raise ValueError("Content-Length is required")
    if length > MAX_BODY_BYTES:
        raise OverflowError("Request body exceeds limit")
    raw = request.get_data(cache=False, as_text=False)
    if len(raw) != length:
        raise ValueError("Incomplete request body")
    try:
        decoded = raw.decode("utf-8")
        payload = json.loads(
            decoded,
            object_pairs_hook=_duplicate_rejecting_object,
            parse_constant=_reject_nonfinite_json,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        if length > MAX_METRICS_BYTES:
            raise OverflowError("Request body exceeds limit")
        raise ValueError("Body must be valid UTF-8 JSON without duplicate keys")
    if length > MAX_METRICS_BYTES:
        try:
            data = payload["params"]["message"]["parts"][0]["data"]
        except (KeyError, IndexError, TypeError):
            raise OverflowError("Request body exceeds limit")
        if not isinstance(data, dict) or data.get("schema_version") not in (2, 3):
            raise OverflowError("Request body exceeds limit")
    return payload


def _is_loopback_request():
    if any(
        name == "HTTP_FORWARDED"
        or name == "HTTP_X_REAL_IP"
        or name.startswith("HTTP_X_FORWARDED_")
        for name in request.environ
    ):
        return False
    remote_addr = request.environ.get("REMOTE_ADDR")
    try:
        return ipaddress.ip_address(remote_addr).is_loopback
    except (TypeError, ValueError):
        return False


def _authorized(submit_token):
    values = request.headers.getlist("Authorization")
    if len(values) != 1:
        return False
    scheme, separator, supplied = values[0].partition(" ")
    if scheme.lower() != "bearer" or not separator or not supplied or " " in supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), submit_token.encode("utf-8"))


def _valid_rpc_id(value):
    return (
        isinstance(value, str) and 1 <= len(value) <= 128
    ) or (
        type(value) is int and 0 <= value <= 2**53
    )


def _validate_rpc_envelope(payload):
    if (
        not isinstance(payload, dict)
        or set(payload) != {"jsonrpc", "id", "method", "params"}
        or payload.get("jsonrpc") != "2.0"
        or not _valid_rpc_id(payload.get("id"))
        or not isinstance(payload.get("method"), str)
        or not isinstance(payload.get("params"), dict)
    ):
        return None, None, False
    return payload["id"], payload["method"], True


def _metrics_from_message(params):
    if set(params) != {"message"} or not isinstance(params["message"], dict):
        raise MetricsValidationError("SendMessage params must contain only message")
    message = params["message"]
    if (
        set(message) != {"messageId", "role", "parts", "metadata"}
        or not isinstance(message.get("messageId"), str)
        or not 1 <= len(message["messageId"]) <= 128
        or message.get("role") != "ROLE_USER"
        or not isinstance(message.get("parts"), list)
        or len(message["parts"]) != 1
        or not isinstance(message.get("metadata"), dict)
        or message["metadata"] != {"cliosight.skill_id": SKILL_ID}
    ):
        raise MetricsValidationError("Invalid stress-test reporting Message")
    part = message["parts"][0]
    if (
        not isinstance(part, dict)
        or set(part) != {"data", "mediaType"}
        or part.get("mediaType") != "application/json"
    ):
        raise MetricsValidationError("Message must contain one application/json data Part")
    return validate_report(part["data"])


def _make_agent_card(public_base_url):
    bearer_requirement = [{"schemes": {"reportBearer": {"list": []}}}]
    return {
        "name": "Cliosight reporting agent",
        "description": "Accepts completed GenAI stress-test metrics and returns a report artifact.",
        "version": "1.0.0",
        "supportedInterfaces": [{
            "url": public_base_url + "/a2a",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }],
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json", "text/markdown"],
        "securitySchemes": {
            "reportBearer": {
                "httpAuthSecurityScheme": {"scheme": "Bearer"}
            }
        },
        "securityRequirements": bearer_requirement,
        "skills": [{
            "id": SKILL_ID,
            "name": "Stress-test reporting",
            "description": "Validate completed run metrics and return a deterministic report.",
            "tags": ["stress-testing", "reporting", "metrics"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json", "text/markdown"],
            "securityRequirements": bearer_requirement,
        }],
    }


def register_a2a_reporting(
    app,
    *,
    database_path,
    submit_token,
    owner_id,
    public_base_url,
    on_report=None,
):
    """Register A2A endpoints on an existing Flask app with explicit security config.

    ``database_path`` must be a dedicated private SQLite file with an existing
    parent directory. ``submit_token`` maps only to ``owner_id``. The caller
    must also bind the Flask server to loopback and not place this endpoint
    behind a network-facing proxy.
    """
    path, token, fixed_owner_id, base_url = _validate_configuration(
        database_path, submit_token, owner_id, public_base_url
    )
    _initialize_database(path)
    blueprint = Blueprint("cliosight_a2a_reporting", __name__)

    @blueprint.before_request
    def require_loopback():
        if not _is_loopback_request():
            return _json_response({"error": "Loopback access only"}, status=403)

    @blueprint.get("/.well-known/agent-card.json")
    def agent_card():
        return _json_response(_make_agent_card(base_url))

    @blueprint.post("/a2a")
    def handle_jsonrpc():
        if not _authorized(token):
            return _json_response(
                {"error": "Unauthorized"},
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if request.headers.get("A2A-Version") != "1.0":
            return _json_response(_rpc_error(None, VERSION_NOT_SUPPORTED, "A2A-Version 1.0 is required"))
        try:
            rpc = _parse_request()
        except OverflowError:
            return _json_response(_rpc_error(None, -32600, "Request body exceeds limit"))
        except ValueError as exc:
            return _json_response(_rpc_error(None, -32700, str(exc)))

        request_id, method, valid = _validate_rpc_envelope(rpc)
        if not valid:
            return _json_response(_rpc_error(None, -32600, "Invalid JSON-RPC request"))
        if method == "SendMessage":
            try:
                metrics = _metrics_from_message(rpc["params"])
                task_id, _created_at = _insert_or_get_task(path, fixed_owner_id, metrics)
            except MetricsConflictError as exc:
                return _json_response(_rpc_error(request_id, -32602, str(exc)))
            except MetricsValidationError as exc:
                return _json_response(_rpc_error(request_id, -32602, str(exc)))
            except TaskCapacityError:
                return _json_response(
                    _rpc_error(request_id, -32000, "Report storage capacity reached")
                )
            except sqlite3.Error:
                current_app.logger.exception("A2A report persistence failed")
                return _json_response(_rpc_error(request_id, -32603, "Report persistence failed"))
            row = _get_task(path, fixed_owner_id, task_id)
            if row is None:
                return _json_response(_rpc_error(request_id, -32603, "Report task unavailable"))
            if on_report is not None:
                try:
                    on_report(fixed_owner_id, metrics)
                except (sqlite3.Error, ValueError):
                    current_app.logger.exception("A2A report dataset import failed")
                    return _json_response(_rpc_error(
                        request_id, -32603, "Report saved, but dataset import failed; retry the submission"
                    ))
            return _json_response({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"task": _task_response(row)},
            })
        if method == "GetTask":
            params = rpc["params"]
            if (
                set(params) - {"id", "historyLength"}
                or not isinstance(params.get("id"), str)
                or not params["id"]
                or ("historyLength" in params and (
                    type(params["historyLength"]) is not int
                    or params["historyLength"] < 0
                ))
            ):
                return _json_response(_rpc_error(request_id, -32602, "Invalid GetTask params"))
            row = _get_task(path, fixed_owner_id, params["id"])
            if row is None:
                return _json_response(_rpc_error(request_id, TASK_NOT_FOUND, "Task not found"))
            return _json_response({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"task": _task_response(row)},
            })
        return _json_response(_rpc_error(request_id, -32601, "Method not found"))

    app.register_blueprint(blueprint)
    return blueprint
