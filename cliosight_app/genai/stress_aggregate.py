"""Non-destructive summaries of complete A2A stress-test datasets."""

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import pandas as pd

import a2a_reporting
from cliosight_app.genai import stress_test_dataset


INDIA = timezone(timedelta(hours=5, minutes=30))


def summarize(frame, day=None):
    columns = list(frame.columns)
    if columns not in (list(stress_test_dataset.COLUMNS), list(stress_test_dataset.LEGACY_COLUMNS)):
        raise ValueError("Expected an unmodified detailed GenAI results dataset.")
    if day is None:
        day = (datetime.now(INDIA).date() - timedelta(days=1)).isoformat()
    try:
        selected = date.fromisoformat(day)
    except (TypeError, ValueError) as exc:
        raise ValueError("Summary date must be an ISO date.") from exc
    if selected.isoformat() != day or selected >= datetime.now(INDIA).date():
        raise ValueError("Summary date must be a closed day in Asia/Kolkata.")

    groups = Counter()
    for run_id, group in frame.groupby("report_run_id", sort=False, dropna=False):
        rows = group.to_dict("records")
        first = rows[0]
        try:
            ordered = sorted(rows, key=lambda row: int(row["row_index"]))
            payload = {
                "schema_version": int(first["schema_version"]),
                "run_id": run_id,
                "period_start": first["period_start"],
                "period_end": first["period_end"],
                "workload": first["workload"],
                "model": first["model"],
                "test_count": int(first["test_count"]),
                "failure_count": int(first["failure_count"]),
                "mean_latency_ms": json.loads(first["mean_latency_ms"]),
                "p95_latency_ms": json.loads(first["p95_latency_ms"]),
                "token_usage": int(first["token_usage"]) if first["token_usage"] else None,
                "records": [json.loads(row["record_json"]) for row in ordered],
            }
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError("Invalid or incomplete detailed GenAI dataset.") from exc
        if payload["schema_version"] != 3:
            raise ValueError("Summary requires complete-run schema v3 reports only.")
        a2a_reporting.validate_report(payload)
        expected = stress_test_dataset.rows_for_report(payload)
        if columns == list(stress_test_dataset.LEGACY_COLUMNS):
            indices = [stress_test_dataset.COLUMNS.index(column) for column in columns]
            expected = [[row[index] for index in indices] for row in expected]
        actual = [[row[column] for column in columns] for row in ordered]
        if actual != expected:
            raise ValueError("GenAI dataset rows do not match their completed report.")
        for record in payload["records"]:
            completed = datetime.fromisoformat(record["completed_at"]).astimezone(INDIA).date()
            if completed == selected:
                difficulty = record.get("rule_difficulty") or "unspecified"
                key = (day, record["target"], difficulty, record["lang"])
                groups[key, record["verdict"]["pass"]] += 1

    if not groups:
        raise ValueError("No complete-run results found for the selected closed day.")
    keys = sorted({key for key, _ in groups})
    result = []
    for key in keys:
        passed, failed = groups[key, True], groups[key, False]
        total = passed + failed
        result.append(dict(zip(("date", "model", "difficulty", "language"), key),
                           passed=passed, failed=failed, tests=total,
                           pass_percent=round(100 * passed / total, 2)))
    return pd.DataFrame(result)


def workflow():
    return {
        "schema_version": 1,
        "code": "genai_day_summary",
        "trigger_definition": {"trigger_type": "manual", "workflow_code": "genai_day_summary"},
        "job_definitions": [
            {"code": "read", "job_definition": {"operation": "read_dataset", "parameters": {}}},
            {"code": "summary", "job_definition": {"operation": "summarize_genai_day", "parameters": {}}},
            {"code": "save", "job_definition": {
                "operation": "save_report", "parameters": {"name": "GenAI closed-day summary"},
            }},
        ],
        "workflow_definition": {
            "steps": [
                {"code": "read", "job_code": "read", "depends_on": [],
                 "inputs": {"dataset_id": {"input": "dataset_id"}}},
                {"code": "summary", "job_code": "summary", "depends_on": ["read"],
                 "inputs": {"table": {"step": "read", "output": "table"}}},
                {"code": "save", "job_code": "save", "depends_on": ["summary"],
                 "inputs": {"table": {"step": "summary", "output": "table"}}},
            ],
            "outputs": {"report": {"step": "save", "output": "report"}},
        },
    }
