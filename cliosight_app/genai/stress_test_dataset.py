"""Convert validated A2A stress-test reports into queryable dataset rows."""

import csv
import hashlib
import io
import json


LEGACY_COLUMNS = (
    "report_run_id", "row_index", "row_count", "schema_version", "row_type",
    "period_start", "period_end", "workload", "model", "test_count", "failure_count",
    "mean_latency_ms", "p95_latency_ms", "token_usage", "run_id", "completed_at",
    "rule_id", "language", "kind", "passed", "latency_ms", "case_fingerprint",
    "rule", "checks_json", "prompt", "system", "response", "verdict_json",
    "temperature", "seed", "record_json",
)
_REVIEW_COLUMN_INDEX = LEGACY_COLUMNS.index("report_run_id") + 1
COLUMNS = (LEGACY_COLUMNS[:_REVIEW_COLUMN_INDEX]
           + ("human_reviewed", "reviewer_flagged_for_human_review")
           + LEGACY_COLUMNS[_REVIEW_COLUMN_INDEX:])

DEMO_SUMMARY_COLUMNS = (
    "date", "date_note", "model", "difficulty", "difficulty_source",
    "language", "passed", "failed", "tests", "pass_percent",
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def review_columns(record):
    if record.get("kind") != "answer" or record.get("case_spec", {}).get("baseline_tag") != "baseline-creation":
        return "", ""
    review = record.get("human_language_review")
    response_fingerprint = hashlib.sha256(
        json.dumps(record.get("response"), sort_keys=True, ensure_ascii=True).encode()
    ).hexdigest()
    reviewed = (
        isinstance(review, dict)
        and type(review.get("approved")) is bool
        and review.get("response_fingerprint") == response_fingerprint
    )
    flagged = record["verdict"].get("disputed") is True
    return str(reviewed).lower(), str(flagged).lower()


def upgrade_legacy_rows(rows):
    upgraded = []
    for row in rows:
        if len(row) != len(LEGACY_COLUMNS):
            raise ValueError("The daily stress-test dataset has an incompatible row.")
        if row[LEGACY_COLUMNS.index("row_type")] == "aggregate":
            extra = ("", "")
        else:
            try:
                record = json.loads(row[LEGACY_COLUMNS.index("record_json")])
                extra = review_columns(record)
            except (TypeError, ValueError, KeyError, AttributeError) as exc:
                raise ValueError("The daily stress-test dataset contains an invalid record.") from exc
        upgraded.append(row[:_REVIEW_COLUMN_INDEX] + list(extra) + row[_REVIEW_COLUMN_INDEX:])
    return upgraded


def rows_for_report(payload):
    records = payload.get("records", [])
    entries = records if records else [None]
    rows = []
    for index, record in enumerate(entries):
        row = {key: payload.get(key) for key in (
            "schema_version", "period_start", "period_end", "workload", "model",
            "test_count", "failure_count", "mean_latency_ms", "p95_latency_ms", "token_usage",
        )}
        row.update(report_run_id=payload["run_id"], row_index=index, row_count=len(entries),
                   row_type="test" if record is not None else "aggregate")
        if record is not None:
            spec = record["case_spec"]
            row.update(
                run_id=record["run_id"], completed_at=record["completed_at"],
                rule_id=record["rule_id"], language=record["lang"], kind=record["kind"],
                passed=str(record["verdict"]["pass"]).lower(), latency_ms=record["latency_ms"],
                case_fingerprint=record["case_fingerprint"], rule=spec["rule"],
                checks_json=_json(spec["checks"]), prompt=record["prompt"], system=record["system"],
                response=record["response"], verdict_json=_json(record["verdict"]),
                temperature=record.get("temperature"), seed=record.get("seed"), record_json=_json(record),
            )
            row["human_reviewed"], row["reviewer_flagged_for_human_review"] = review_columns(record)
        rows.append(["" if row.get(column) is None else str(row[column]) for column in COLUMNS])
    return rows


def write_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    return output.getvalue()
