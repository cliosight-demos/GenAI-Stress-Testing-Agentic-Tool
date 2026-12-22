"""Response-level score snapshots; no model calls or account writes."""

import json
from collections import defaultdict
from datetime import datetime

from . import metrics, verify_code


NOTE = (
    "Descriptive scores, not model rankings. Compare matching cases and evaluator settings. "
    "AI verdicts and numeric-gate flags need human review; run records do not certify case approval. "
    "Unknown coverage does not mean complete. Each answer or code response has equal weight."
)


def build_scoreboard(runs, *, expected_cases=None):
    """Return report-ready rows from distinct saved runs.

    expected_cases optionally maps each run ID to (rule_id, language, kind)
    triples from the original run plan, not inferred from observed responses.
    Without that plan, missing responses cannot be counted.
    """
    if not isinstance(runs, list) or not runs:
        raise ValueError("Select at least one saved run")
    if expected_cases is not None and not isinstance(expected_cases, dict):
        raise ValueError("expected_cases must map run IDs to planned cases")
    responses = []
    seen_runs = set()
    for records in runs:
        metrics.build_documents(records)
        run_id = records[0]["run_id"]
        if run_id in seen_runs:
            raise ValueError("A run was selected more than once: " + run_id)
        seen_runs.add(run_id)
        targets = {record["target"] for record in records}
        if len(targets) != 1:
            raise ValueError("Each run must have one target")
        observed = set()
        planned = None
        if expected_cases is not None:
            plan = expected_cases.get(run_id)
            if not isinstance(plan, (list, tuple)) or not plan:
                raise ValueError("Supply the original case plan for every selected run")
            planned = set()
            for case in plan:
                if (not isinstance(case, (list, tuple)) or len(case) != 3
                        or any(not isinstance(value, str) or not value for value in case)
                        or case[2] not in ("answer", "code") or tuple(case) in planned):
                    raise ValueError("Planned cases must be distinct rule/language/kind triples")
                planned.add(tuple(case))
        for record in records:
            key = (record["rule_id"], record["lang"], record["kind"])
            if key[2] not in ("answer", "code") or key in observed:
                raise ValueError("Duplicate or unsupported response in run " + run_id)
            observed.add(key)
            if planned is not None and key not in planned:
                raise ValueError("Observed response is outside the supplied case plan")
            infrastructure_error = (
                record["kind"] == "code" and isinstance(record["verdict"].get("detail"), str)
                and record["verdict"]["detail"].startswith(verify_code.SANDBOX_INFRASTRUCTURE_ERRORS)
            )
            verification = record.get("verification")
            responses.append({
                "row_type": "response", "run_id": run_id, "model": record["target"],
                "language": record["lang"], "kind": record["kind"], "rule_id": record["rule_id"],
                "day": datetime.fromisoformat(record["completed_at"]).date().isoformat(),
                "difficulty": record.get("rule_difficulty") or record.get("case_spec", {}).get(
                    "rule_difficulty", "unspecified"),
                "passed": record["verdict"]["pass"] if not infrastructure_error else None,
                "status": "incomplete" if infrastructure_error else "completed",
                "error": record["verdict"]["detail"] if infrastructure_error else "",
                "case_fingerprint": record["case_fingerprint"],
                "verification": json.dumps(verification, sort_keys=True) if verification else "unknown",
                "latency_ms": record["latency_ms"], "completed_at": record["completed_at"],
                "coverage": "planned" if planned is not None else "unknown",
                "record_json": json.dumps(record, ensure_ascii=False, allow_nan=False),
            })
        if planned is not None:
            for rule_id, language, kind in sorted(planned - observed):
                responses.append({
                    "row_type": "response", "run_id": run_id, "model": records[0]["target"],
                    "rule_id": rule_id, "language": language, "kind": kind, "day": "unknown",
                    "difficulty": "unspecified", "status": "incomplete", "passed": None,
                    "error": "Planned response is missing", "coverage": "planned",
                    "case_fingerprint": "", "verification": "unknown", "record_json": "",
                })
    if expected_cases is not None and set(expected_cases) != seen_runs:
        raise ValueError("Case plans must match the selected run IDs exactly")

    output = []

    def summarize(row_type, group, dimensions):
        completed = [row for row in group if row["status"] == "completed"]
        passed = sum(row["passed"] for row in completed)
        known = all(row["coverage"] == "planned" for row in group)
        output.append({
            "row_type": row_type, **dimensions, "passed": passed, "completed": len(completed),
            "incomplete": sum(row["status"] == "incomplete" for row in group),
            "expected": len(group) if known else None,
            "coverage": "planned" if known else "unknown",
            "score_percent": round(100 * passed / len(completed), 2) if completed else None,
            "case_fingerprints": json.dumps(sorted({
                row["case_fingerprint"] for row in group if row["case_fingerprint"]
            })),
            "verification": json.dumps(sorted({row["verification"] for row in group})),
            "notes": NOTE,
        })

    summarize("overall", responses, {})
    for row_type, names in (
        ("model", ("model",)), ("language", ("language",)), ("kind", ("kind",)),
        ("daily_model", ("day", "model")),
        ("model_language_kind", ("model", "language", "kind", "difficulty")),
    ):
        groups = defaultdict(list)
        for row in responses:
            groups[tuple(row[name] for name in names)].append(row)
        for key in sorted(groups):
            summarize(row_type, groups[key], dict(zip(names, key)))
    return output + responses
