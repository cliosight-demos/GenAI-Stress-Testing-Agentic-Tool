"""Compare completed runs without treating a prompt intervention as a new case."""

import hashlib
import json

from . import metrics


def _keyed(records):
    metrics.build_run_document(records)
    result = {}
    for record in records:
        spec = record["case_spec"]
        fingerprint = hashlib.sha256(
            json.dumps(spec, sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        if fingerprint != record["case_fingerprint"]:
            raise ValueError("A case specification does not match its fingerprint")
        if (spec.get("prompt") != record.get("prompt")
                or spec.get("system") != record.get("system")
                or spec.get("temperature") != record.get("temperature")
                or spec.get("seed") != record.get("seed")):
            raise ValueError("A case specification does not match its recorded inputs")
        identity = {
            "rule_id": record["rule_id"],
            "lang": record["lang"],
            "kind": record["kind"],
            "target": record["target"],
            "case": {key: value for key, value in spec.items() if key != "system"},
        }
        key = json.dumps(identity, sort_keys=True, ensure_ascii=True)
        if key in result:
            raise ValueError("A run contains duplicate benchmark cases")
        result[key] = record
    return result


def compare_runs(baseline, candidate):
    """Compare matching cases, reporting both recoveries and regressions.

    Systems may differ intentionally. Model tags do not establish immutable
    model versions; older records may not identify the answer verifier.
    """
    before, after = _keyed(baseline), _keyed(candidate)
    if before.keys() != after.keys():
        raise ValueError("Runs must use the same cases, target and sampling settings")
    cases = []
    verification_unknown = False
    for key in sorted(before):
        old, new = before[key], after[key]
        old_verification, new_verification = old.get("verification"), new.get("verification")
        if old_verification is None or new_verification is None:
            verification_unknown = True
        elif old_verification != new_verification:
            raise ValueError("Runs must use the same verification configuration")
        old_pass, new_pass = old["verdict"]["pass"], new["verdict"]["pass"]
        status = ("recovered" if not old_pass and new_pass else
                  "regressed" if old_pass and not new_pass else
                  "passed" if old_pass else "failed")
        cases.append({
            "rule_id": old["rule_id"], "language": old["lang"], "kind": old["kind"],
            "status": status, "baseline": old, "candidate": new,
        })

    def summary(selected):
        return {
            "responses": len(selected),
            "baseline_failures": sum(not case["baseline"]["verdict"]["pass"] for case in selected),
            "candidate_failures": sum(not case["candidate"]["verdict"]["pass"] for case in selected),
            "recovered": sum(case["status"] == "recovered" for case in selected),
            "regressed": sum(case["status"] == "regressed" for case in selected),
        }

    return {
        "baseline_run_id": baseline[0]["run_id"],
        "candidate_run_id": candidate[0]["run_id"],
        "target": baseline[0]["target"],
        "verification_unknown": verification_unknown,
        "target_options_unknown": any(
            record["target"].startswith("ollama:")
            and "target_options" not in record["case_spec"]
            for record in baseline + candidate
        ),
        "summary": summary(cases),
        "by_language": {
            language: summary([case for case in cases if case["language"] == language])
            for language in sorted({case["language"] for case in cases})
        },
        "cases": cases,
    }
