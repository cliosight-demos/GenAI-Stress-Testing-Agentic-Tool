"""Convert validated A2A stress-test reports into queryable dataset rows."""

import csv
import io
import json


COLUMNS = (
    "report_run_id", "row_index", "row_count", "schema_version", "row_type",
    "period_start", "period_end", "workload", "model", "test_count", "failure_count",
    "mean_latency_ms", "p95_latency_ms", "token_usage", "run_id", "completed_at",
    "rule_id", "language", "kind", "passed", "latency_ms", "case_fingerprint",
    "rule", "checks_json", "prompt", "system", "response", "verdict_json",
    "temperature", "seed", "record_json",
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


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
        rows.append(["" if row.get(column) is None else str(row[column]) for column in COLUMNS])
    return rows


def write_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    return output.getvalue()
