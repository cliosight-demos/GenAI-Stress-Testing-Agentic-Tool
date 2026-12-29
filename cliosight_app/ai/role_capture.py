"""Capture local, paired supporting-role evaluations for later review."""

import hashlib
import importlib
import json
import re
from pathlib import Path

from cliosight_app.ai import summarization


MIN_CASES = 30
MAX_CASES = 50
MAX_MODELS = 4
MAX_INPUT_BYTES = 60_000
_DIGEST = re.compile(r"(?:sha256:)?[a-f0-9]{64}\Z")


class CaptureCancelled(RuntimeError):
    """The owner cancelled the evaluation or is no longer authorized."""


def _genai(module):
    package = "integrations.genai-stress-testing.cliosight"
    return importlib.import_module(package + "." + module if module else package)


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _implementation(*modules):
    digest = hashlib.sha256()
    for module in modules:
        digest.update(Path(module.__file__).read_bytes())
    return digest.hexdigest()


def summary_context(columns, instructions):
    return {
        "role": "row_summary", "domain": "cliosight",
        "business_rule": _fingerprint({"columns": columns, "instructions": instructions}),
        "language": "specified-in-instructions",
        "evaluation": _implementation(summarization),
    }


def verifier_context(rule, language):
    return _genai("role_routing").verifier_context(rule, language)


def _catalog(kind):
    if kind == "verifier":
        return _genai("models").local_model_entries()
    with summarization.requests.Session() as http:
        http.trust_env = False
        try:
            response = http.get(f"{summarization.OLLAMA_URL}/api/tags", timeout=(5, 10), allow_redirects=False)
            response.raise_for_status()
            payload = response.json()
        except (summarization.requests.RequestException, ValueError) as exc:
            raise summarization.ModelError("Could not inspect local summary models.") from exc
    entries = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in entries
    ):
        raise ValueError("Invalid local summary model catalog")
    return [item for item in entries if not item.get("remote_host") and not item.get("remote_model")]


def _versions(names, kind):
    entries = _catalog(kind)
    models = {}
    for entry in entries:
        name, digest = entry["name"], entry.get("digest")
        if name in models:
            raise ValueError("Duplicate local model name in catalog")
        if isinstance(digest, str) and _DIGEST.fullmatch(digest):
            models[name] = digest.removeprefix("sha256:")
    if any(name not in models for name in names):
        raise ValueError("Every evaluation model must be installed locally with a verifiable digest")
    return {name: models[name] for name in names}


def _validate(payload):
    if not isinstance(payload, dict) or set(payload) != {"task", "models", "cases", "confirm_synthetic"}:
        raise ValueError("Specify a task, models, cases and synthetic-data confirmation")
    if payload["confirm_synthetic"] is not True:
        raise ValueError("Confirm that all evaluation inputs are non-sensitive synthetic data")
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError("The evaluation inputs exceed the size limit")
    names, cases, task = payload["models"], payload["cases"], payload["task"]
    if (not isinstance(names, list) or not 2 <= len(names) <= MAX_MODELS
            or any(not isinstance(name, str) or not name.strip() or name != name.strip() for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("Choose 2-4 distinct local models")
    if not isinstance(cases, list) or not MIN_CASES <= len(cases) <= MAX_CASES:
        raise ValueError("Provide 30-50 distinct development cases")
    if not isinstance(task, dict):
        raise ValueError("Specify an evaluation task")
    kind = task.get("kind")
    if kind == "row_summary":
        if set(task) != {"kind", "columns", "instructions"}:
            raise ValueError("Invalid row-summary evaluation task")
        columns = task["columns"]
        if (not isinstance(columns, list) or not columns
                or any(not isinstance(column, str) or not column.strip() for column in columns)
                or len(set(columns)) != len(columns)):
            raise ValueError("Provide distinct row-summary columns")
        instructions = summarization.clean_instructions(task["instructions"], "")
        if instructions != task["instructions"]:
            raise ValueError("Instructions must not have surrounding whitespace")
        context = summary_context(columns, instructions)
    elif kind == "verifier":
        if set(task) != {"kind", "rule", "language"}:
            raise ValueError("Invalid verifier evaluation task")
        if not isinstance(task["rule"], str) or not task["rule"].strip():
            raise ValueError("A verifier evaluation requires a source rule")
        if task["language"] not in _genai("").LANGS:
            raise ValueError("Choose a supported evaluation language")
        context = verifier_context(task["rule"], task["language"])
    else:
        raise ValueError("Unsupported evaluation task")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"id", "input", "expected"}:
            raise ValueError("Every case requires an id, input and expected result")
        if not isinstance(case["id"], str) or not case["id"].strip() or case["id"] != case["id"].strip():
            raise ValueError("Every case requires a nonempty id")
        if case["id"] in seen:
            raise ValueError("Case ids must be distinct")
        seen.add(case["id"])
        if kind == "row_summary":
            if (not isinstance(case["input"], list) or len(case["input"]) != len(task["columns"])
                    or any(not isinstance(value, str) for value in case["input"])
                    or not any(value.strip() for value in case["input"])
                    or not isinstance(case["expected"], str) or not case["expected"].strip()
                    or case["expected"] != " ".join(case["expected"].split())):
                raise ValueError("Each row case requires text values and a normalized expected summary")
        else:
            value = case["input"]
            if (not isinstance(value, dict) or set(value) != {"answer", "facts"}
                    or not isinstance(value["answer"], str) or not value["answer"].strip()
                    or not isinstance(value["facts"], list) or not value["facts"]
                    or any(not isinstance(fact, str) or not fact.strip() for fact in value["facts"])
                    or len(set(value["facts"])) != len(value["facts"])
                    or type(case["expected"]) is not bool):
                raise ValueError("Each verifier case requires an answer, distinct facts and a boolean result")
    if kind == "row_summary":
        inputs = [_fingerprint({name: value[:summarization.MAX_ROW_CELL_CHARS]
                                for name, value in zip(task["columns"], case["input"]) if value.strip()})
                  for case in cases]
    else:
        inputs = [_fingerprint(case["input"]) for case in cases]
    if len(set(inputs)) != len(inputs):
        raise ValueError("Evaluation inputs must be distinct")
    return kind, names, cases, context


def capture(payload, *, still_authorized=lambda: True):
    """Run only the app's local role implementation and return captured evidence."""
    kind, names, cases, context = _validate(payload)
    versions = _versions(names, kind)
    if len(set(versions.values())) != len(versions):
        raise ValueError("Evaluation models must have distinct model weights")
    verifier = _genai("verify_answer") if kind == "verifier" else None
    llm = _genai("llm") if kind == "verifier" else None
    artifacts, outcomes = [], []
    for case in cases:
        artifact_outputs, case_outcomes = [], []
        for name in names:
            if not still_authorized():
                raise CaptureCancelled("Evaluation was cancelled or authorization changed")
            if _versions(names, kind) != versions:
                raise ValueError("A model version changed during evaluation")
            if kind == "row_summary":
                with summarization.LocalModel(name) as model:
                    model.check()
                    response = summarization._summarize_row(
                        model, payload["task"]["columns"], case["input"], payload["task"]["instructions"])
                passed = response == case["expected"]
            else:
                value = case["input"]
                prompt = verifier.PROMPT.format(
                    rule=payload["task"]["rule"], facts="\n".join("- " + fact for fact in value["facts"]),
                    answer=value["answer"])
                response = llm.PROVIDERS["ollama"](name, None, prompt, 0.0, 0, True)
                decision = verifier.apply_number_gate(
                    llm.parse_json(response), value["answer"], value["facts"], payload["task"]["rule"])
                passed = decision["pass"] == case["expected"]
            if _versions(names, kind) != versions:
                raise ValueError("A model version changed during evaluation")
            if not still_authorized():
                raise CaptureCancelled("Evaluation was cancelled or authorization changed")
            identity = {"provider": "ollama", "model": name, "version": versions[name]}
            artifact_outputs.append({**identity, "response": response})
            case_outcomes.append({**identity, "passed": passed})
        scenario = {"task": payload["task"], "input": case["input"]}
        artifacts.append({"id": case["id"], "dimension": "accuracy",
                          "scenario": json.dumps(scenario, ensure_ascii=False),
                          "expected": json.dumps(case["expected"], ensure_ascii=False),
                          "outputs": artifact_outputs})
        outcomes.append({"id": case["id"], "dimension": "accuracy", "split": "development",
                         "reviewed_by": "pending", "outcomes": case_outcomes})
    evidence = {"purpose": "supporting_role_evaluation", "context": context,
                "required_dimensions": ["accuracy"], "cases": outcomes, "artifacts": artifacts}
    if kind == "row_summary":
        current_context = summary_context(payload["task"]["columns"], payload["task"]["instructions"])
    else:
        current_context = verifier_context(payload["task"]["rule"], payload["task"]["language"])
    if current_context != context:
        raise ValueError("The evaluation implementation or settings changed during capture")
    _genai("role_committee")._validate(evidence)
    return evidence
