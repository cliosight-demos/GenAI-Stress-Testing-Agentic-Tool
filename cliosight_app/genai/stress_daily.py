"""Local-only Easy stress-test automation jobs."""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]
INTEGRATION = ROOT / "integrations" / "genai-stress-testing"
TARGETS = (
    "qwen3:8b", "qwen3.5:9b", "qwen3.6:27b", "frob/sarvam:30b",
    "aya-expanse:8b", "phi4:latest", "gemma3:4b", "nemotron-3-nano:4b",
)
LANGUAGES = ("en", "hi", "hinglish", "kn", "kannlish")


def run_target(model, store, step, review_policy="either"):
    directory = store.path(step + "-stress")
    directory.mkdir(mode=0o700)
    subprocess.run(
        [sys.executable, "-u", "-m", "cliosight.daily_easy",
         "--model", model, "--directory", str(directory), "--review-policy", review_policy],
        cwd=INTEGRATION, check=True, timeout=16 * 60 * 60,
    )
    rows = json.loads((directory / "responses.json").read_text(encoding="utf-8"))
    validate_rows(model, rows)
    return store.write_json(step + "-responses.json", rows)


def validate_rows(model, rows):
    expected = {(language, kind) for language in LANGUAGES for kind in ("answer", "code")}
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError(f"{model} returned an incomplete response manifest")
    found = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("model") != model:
            raise ValueError("Invalid daily response model")
        key = (row.get("language"), row.get("kind"))
        if key not in expected or key in found:
            raise ValueError("Invalid or duplicate daily response")
        found.add(key)
        if row.get("status") == "completed":
            if type(row.get("passed")) is not bool or not row.get("case_fingerprint"):
                raise ValueError("Completed responses must have a verdict and case fingerprint")
        elif row.get("status") != "incomplete" or row.get("passed") is not None or not row.get("error"):
            raise ValueError("Incomplete responses must have an error and no verdict")


def score_table(rows):
    records = []
    now = datetime.now().astimezone().isoformat(timespec="seconds")

    def summary(label, group, **dimensions):
        completed = [row for row in group if row["status"] == "completed"]
        passed = sum(row["passed"] for row in completed)
        records.append({
            "row_type": label, "model": dimensions.get("model", ""),
            "language": dimensions.get("language", ""), "kind": dimensions.get("kind", ""),
            "passed": passed, "completed": len(completed),
            "incomplete": len(group) - len(completed),
            "score_percent": round(100 * passed / len(completed), 2) if completed else None,
            "as_of": now, "difficulty": "easy",
        })

    summary("overall", rows)
    for model in TARGETS:
        subset = [row for row in rows if row["model"] == model]
        summary("model", subset, model=model)
        for language in LANGUAGES:
            summary("model_language", [row for row in subset if row["language"] == language],
                    model=model, language=language)
    for language in LANGUAGES:
        summary("language", [row for row in rows if row["language"] == language], language=language)
    for kind in ("answer", "code"):
        summary("kind", [row for row in rows if row["kind"] == kind], kind=kind)
    for row in rows:
        records.append({
            "row_type": "response", "model": row["model"], "language": row["language"],
            "kind": row["kind"], "passed": row["passed"],
            "completed": 1 if row["status"] == "completed" else 0,
            "incomplete": 1 if row["status"] == "incomplete" else 0,
            "as_of": now, "difficulty": "easy", "status": row["status"],
            "error": row["error"], "verifier": row["verifier"],
            "case_fingerprint": row["case_fingerprint"], "run_id": row["run_id"],
            "completed_at": row["completed_at"], "latency_ms": row["latency_ms"],
            "case_review": row["case_review"], "integer_check": row["integer_check"],
        })
    return pd.DataFrame(records).fillna("")


def create_report(inputs, store, client, step):
    rows = []
    for index, model in enumerate(TARGETS):
        target_rows = store.read_json(inputs[f"target_{index}"])
        validate_rows(model, target_rows)
        rows.extend(target_rows)
    frame = score_table(rows)
    table = store.write_table(step + "-scores.csv", frame)
    incomplete = sum(row["status"] == "incomplete" for row in rows)
    name = "Daily Easy local model scores " + datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    if incomplete:
        name += " INCOMPLETE"
    report = client.create_report(name, frame)
    if incomplete:
        raise RuntimeError(f"{incomplete} responses incomplete; see report {report['url']}")
    return {"table": table, "report": report}


def workflow():
    jobs = []
    steps = []
    bindings = {}
    for index, model in enumerate(TARGETS):
        code = f"target_{index}"
        jobs.append({"code": code, "job_definition": {
            "operation": "daily_easy_target", "parameters": {"model": model, "review_policy": "either"},
        }})
        steps.append({"code": code, "job_code": code, "depends_on": [], "inputs": {}})
        bindings[code] = {"step": code, "output": "responses"}
    jobs.append({"code": "score", "job_definition": {
        "operation": "daily_easy_report", "parameters": {},
    }})
    steps.append({"code": "score", "job_code": "score", "depends_on": list(bindings),
                  "inputs": bindings})
    return {
        "schema_version": 1, "code": "daily_easy_models",
        "trigger_definition": {"trigger_type": "manual", "workflow_code": "daily_easy_models"},
        "job_definitions": jobs,
        "workflow_definition": {
            "steps": steps, "outputs": {"report": {"step": "score", "output": "report"}},
        },
    }
