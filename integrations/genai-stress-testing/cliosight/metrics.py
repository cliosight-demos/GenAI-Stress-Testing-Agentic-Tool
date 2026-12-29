"""Build deterministic, aggregate-only reporting documents from completed runs."""

import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import datetime, timezone

from . import reporting, verify_code


def build_documents(records, include_details=False):
    if not isinstance(records, list) or not records:
        raise ValueError("A nonempty list of completed run records is required")
    groups = defaultdict(list)
    run_id = None
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Each run record must be an object")
        current_id = record.get("run_id")
        if not isinstance(current_id, str) or not reporting.RUN_ID_PATTERN.fullmatch(current_id):
            raise ValueError("Run records must contain a valid run_id")
        if run_id is None:
            run_id = current_id
        elif run_id != current_id:
            raise ValueError("Records from different runs cannot be combined")
        labels = [record.get(name) for name in ("rule_id", "lang", "kind", "target")]
        if any(not isinstance(value, str) or not value for value in labels):
            raise ValueError("Run records must identify rule, language, kind and target")
        fingerprint = record.get("case_fingerprint")
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
            raise ValueError("Each record must have a valid case fingerprint")
        verdict = record.get("verdict")
        if not isinstance(verdict, dict) or type(verdict.get("pass")) is not bool:
            raise ValueError("Each record must have a boolean verdict")
        latency = record.get("latency_ms")
        if type(latency) not in (int, float) or not math.isfinite(latency) or not 0 <= latency <= 1_000_000_000:
            raise ValueError("Each record must have a valid target latency")
        timestamp = record.get("completed_at")
        if not isinstance(timestamp, str) or len(timestamp) > 40:
            raise ValueError("Each record must have a timezone-aware completion time")
        try:
            instant = datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise ValueError("Each record must have a timezone-aware completion time") from exc
        if instant.utcoffset() is None:
            raise ValueError("Each record must have a timezone-aware completion time")
        day = instant.astimezone(timezone.utc).date().isoformat()
        groups[(*labels, fingerprint, day)].append(record)

    documents = []
    for key in sorted(groups):
        rule, language, kind, target, fingerprint, day = key
        samples = groups[key]
        latencies = sorted(sample["latency_ms"] for sample in samples)
        group_hash = hashlib.sha256(json.dumps([run_id, *key], ensure_ascii=True).encode()).hexdigest()
        document = {
            "schema_version": 1,
            "run_id": "run:" + group_hash,
            "period_start": day,
            "period_end": day,
            "workload": "%s:%s:%s:%s" % (rule, language, kind, fingerprint[:16]),
            "model": target,
            "test_count": len(samples),
            "failure_count": sum(not sample["verdict"]["pass"] for sample in samples),
            "mean_latency_ms": sum(latencies) / len(latencies),
            "p95_latency_ms": latencies[math.ceil(0.95 * len(latencies)) - 1],
            "token_usage": None,
        }
        if include_details:
            document["schema_version"] = 2
            document["records"] = samples
        documents.append(reporting.validate_payload(document))
    return documents


def build_run_document(records):
    """Build one detailed report for a completed run, using the local completion day."""
    build_documents(records)
    if len(records) > 100:
        raise ValueError("A run report supports at most 100 records")
    for record in records:
        detail = record["verdict"].get("detail", "")
        if (record["kind"] == "code" and isinstance(detail, str)
                and detail.startswith(verify_code.SANDBOX_INFRASTRUCTURE_ERRORS)):
            raise ValueError("Sandbox infrastructure failed; results cannot be reported: " + detail)
    targets = {record["target"] for record in records}
    if len(targets) != 1:
        raise ValueError("A run report requires one target model")
    latencies = sorted(record["latency_ms"] for record in records)
    completed = max(datetime.fromisoformat(record["completed_at"]) for record in records)
    day = completed.date().isoformat()
    report_records = []
    for record in records:
        if (record["kind"] == "answer" and isinstance(record.get("case_spec"), dict)
                and record["case_spec"].get("baseline_tag") == "baseline-creation"):
            record = dict(record)
            review = record.get("human_language_review")
            response_fingerprint = hashlib.sha256(
                json.dumps(record.get("response"), sort_keys=True, ensure_ascii=True).encode()
            ).hexdigest()
            record["human_reviewed"] = (
                isinstance(review, dict)
                and type(review.get("approved")) is bool
                and review.get("response_fingerprint") == response_fingerprint
            )
            record["reviewer_flagged_for_human_review"] = record["verdict"].get("disputed") is True
        report_records.append(record)
    return reporting.validate_payload({
        "schema_version": 3,
        "run_id": records[0]["run_id"],
        "period_start": day,
        "period_end": day,
        "workload": "complete-run",
        "model": records[0]["target"],
        "test_count": len(records),
        "failure_count": sum(not record["verdict"]["pass"] for record in records),
        "mean_latency_ms": sum(latencies) / len(latencies),
        "p95_latency_ms": latencies[math.ceil(0.95 * len(latencies)) - 1],
        "token_usage": None,
        "records": report_records,
    })
