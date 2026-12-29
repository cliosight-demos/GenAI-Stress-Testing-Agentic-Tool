"""Cliosight adapter for isolated, manually started GenAI pipelines."""

import json
import os
import subprocess
import sys
from pathlib import Path

INTEGRATION = Path(__file__).resolve().parents[2] / "integrations" / "genai-stress-testing"
LANGUAGES = ("en", "hi", "kn", "hinglish", "kannlish")
DEFAULT_LANGUAGES = ("en", "hi", "hinglish")
MODEL = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$"}
ROLE = {
    "type": "object", "additionalProperties": False, "required": ["provider", "model"],
    "properties": {"provider": {"enum": ["ollama", "copilot", "off"]}, "model": MODEL},
}
PARAMETERS = {
    "difficulty": {"enum": ["easy", "medium", "hard"]},
    "languages": {"type": "array", "minItems": 1, "uniqueItems": True,
                  "items": {"enum": list(LANGUAGES)}},
    "review_policies": {
        "type": "object", "minProperties": 1, "additionalProperties": False,
        "properties": {lang: {"enum": ["either", "human", "ai"]} for lang in LANGUAGES},
    },
    "roles": {
        "type": "object", "additionalProperties": False,
        "required": ["adversary", "critic", "verifier", "dispute"],
        "properties": {name: ROLE for name in ("adversary", "critic", "verifier", "dispute")},
    },
    "targets": {"type": "array", "minItems": 1, "maxItems": 8, "uniqueItems": True, "items": MODEL},
    "dual_copilot_review": {"type": "boolean"},
}


class PipelinePending(RuntimeError):
    def __init__(self, detail):
        self.detail = detail
        super().__init__(detail["message"])


def execute(parameters, inputs, store, client, step):
    if inputs["allow_copilot"] is not True:
        raise ValueError("Set allow_copilot to true to permit cloud preflight, AI review and configured models.")
    run_id = getattr(client, "automation_run_id", None)
    if run_id is None:
        raise ValueError("Start this pipeline from Cliosight's workflow queue.")
    directory = store.path(step + "-pipeline")
    directory.mkdir(mode=0o700, exist_ok=True)
    request_path = directory / "request.json"
    environment = dict(os.environ, CLIOSIGHT_AUTO_REPORT="0")
    output = directory / "outcome.json"
    while True:
        capability = client._request("GET", "/api/automation/genai-reporting").json()
        queued = client.read_automation_run(run_id)
        if queued["status"] in ("pausing", "stopping"):
            raise PipelinePending({"status": "paused", "message": "Stopped at a target boundary."})
        approval = next(((saved.get("output") or {}).get("genai", {}).get("approved_fingerprint")
                         for saved in queued.get("steps") or [] if saved["code"] == step), None)
        answer_review = next(((saved.get("output") or {}).get("genai", {}).get("answer_review")
                              for saved in queued.get("steps") or [] if saved["code"] == step), None)
        request_path.write_text(json.dumps({
            "parameters": parameters, "allow_copilot": True,
            "approved_fingerprint": approval, "agent_card_url": capability["agent_card_url"],
            "answer_review": answer_review,
        }, allow_nan=False), encoding="utf-8")
        request_path.chmod(0o600)
        with (directory / "execution.log").open("a", encoding="utf-8") as log:
            try:
                subprocess.run(
                    [os.environ.get("CLIOSIGHT_GENAI_PYTHON", sys.executable), "-u", "-m", "cliosight.pipeline",
                     "--directory", str(directory), "--request", str(request_path)],
                    cwd=INTEGRATION, env=environment, stdout=log, stderr=subprocess.STDOUT,
                    check=True, timeout=16 * 60 * 60,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError(f"GenAI pipeline stopped; inspect {directory / 'execution.log'}. "
                                   "No automatic model retry was attempted.") from exc
        result = json.loads(output.read_text(encoding="utf-8"))
        if result["status"] != "target_completed":
            break
    if result["status"] in ("pending_review", "pending_answer_review", "pending_report"):
        raise PipelinePending(result)
    if result["status"] != "completed":
        raise RuntimeError("Unexpected GenAI pipeline outcome; inspect " + str(directory))
    return {"runs": result["runs"]}


def workflow():
    jobs = []
    steps = []
    for level in ("easy", "medium", "hard"):
        provider = "ollama" if level == "easy" else "copilot"
        roles = {
            "adversary": {"provider": provider, "model": "qwen3.5:9b" if level == "easy" else "gemini-4-neon"},
            "critic": {"provider": provider, "model": "qwen3:8b" if level == "easy" else "gpt-6.3-astra"},
            "verifier": {"provider": "copilot", "model": "gemini-4-hydrogen"},
            "dispute": {"provider": "copilot", "model": "gpt-6.3-astra"},
        }
        policies = {
            lang: "human"
            for lang in DEFAULT_LANGUAGES
        }
        targets = ["qwen3:8b"] if level == "easy" else [
            "claude-sonnet-5.5" if level == "medium" else "gemini-4-carbon"]
        jobs.append({"code": level, "job_definition": {
            "operation": "genai_pipeline", "max_attempts": 1,
            "parameters": {"difficulty": level, "languages": list(DEFAULT_LANGUAGES),
                           "review_policies": policies, "roles": roles, "targets": targets,
                           "dual_copilot_review": True},
        }})
        steps.append({"code": level, "job_code": level,
                      "depends_on": [] if not steps else [steps[-1]["code"]],
                      "inputs": {"allow_copilot": {"input": "allow_copilot"}}})
    return {
        "schema_version": 1, "code": "genai_easy_medium_hard",
        "trigger_definition": {"trigger_type": "manual", "workflow_code": "genai_easy_medium_hard"},
        "job_definitions": jobs,
        "workflow_definition": {
            "steps": steps,
            "outputs": {level: {"step": level, "output": "runs"} for level in ("easy", "medium", "hard")},
        },
    }
