"""Local web UI for the Cliosight pipeline. Stdlib only.

    python3 -m cliosight.cli ui
"""
import argparse
import glob
import json
import os
import re
import stat
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
import webbrowser
from datetime import datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import LANGS, adversary, baseline, cli, harness, human_baseline, metrics, model_discovery, models, pmjay_baseline, reporting, retirement_watch, role_routing

STATIC = os.path.join(os.path.dirname(__file__), "static")
CONFIG_PATH = "runs/ui_config.json"
MAX_BODY = 1_000_000
RULE_PRESETS = {
    "easy": ("presets", "easy_fee.md"),
    "medium": ("presets", "medium_fee.md"),
    "hard": ("", "deposit_interest.md"),
}
DIFFICULTIES = ("custom", "easy", "medium", "hard")
CLIOSIGHT_URL = "http://127.0.0.1:5000"
STOPPABLE_BASELINE_ACTIONS = ("baseline-generate", "baseline-critic", "baseline-run", "baseline-recheck")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def authorize(cookie_header):
    cookies = SimpleCookie()
    try:
        cookies.load(cookie_header or "")
    except CookieError:
        return 401
    cookie = cookies.get("session")
    if cookie is None or not cookie.value:
        return 401
    request = urllib.request.Request(
        CLIOSIGHT_URL + "/api/genai-access", headers={"Cookie": "session=" + cookie.value}
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=5) as response:
            data = json.load(response)
            return 200 if data == {"allowed": True} else 503
    except urllib.error.HTTPError as exc:
        try:
            return exc.code if exc.code in (401, 403, 429) else 503
        finally:
            exc.close()
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return 503


def cliosight_request(cookie_header, method, path, payload=None):
    cookies = SimpleCookie()
    cookies.load(cookie_header or "")
    cookie = cookies.get("session")
    if cookie is None or not cookie.value:
        raise RuntimeError("Sign in to Cliosight before changing routing settings")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    headers = {"Cookie": "session=" + cookie.value, "Accept": "application/json"}
    if method != "GET":
        request = urllib.request.Request(CLIOSIGHT_URL + "/api/session", headers=headers)
        try:
            with opener.open(request, timeout=5) as response:
                token = json.load(response)["csrf_token"]
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            raise RuntimeError("Could not authorize the routing request with Cliosight") from exc
        headers["X-CSRF-Token"] = token
        headers["Content-Type"] = "application/json"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(CLIOSIGHT_URL + path, data=body, headers=headers, method=method)
    try:
        with opener.open(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise RuntimeError("Cliosight rejected the routing request (HTTP %s)" % exc.code) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError("Cliosight routing service is unavailable") from exc


class Job:
    def __init__(self):
        self.lock = threading.RLock()
        self.running = False
        self.action = None
        self.log = ""
        self.error = None
        self.stop_event = threading.Event()
        self.stopped = False
        self.progress = None
        self.instance = uuid.uuid4().hex
        self.revision = 0

    def snapshot(self):
        with self.lock:
            return {
                "running": self.running,
                "action": self.action,
                "log": self.log,
                "error": self.error,
                "stop_supported": self.running and self.action in STOPPABLE_BASELINE_ACTIONS,
                "stop_requested": self.stop_event.is_set() and self.running,
                "stopped": self.stopped,
                "progress": dict(self.progress) if self.progress is not None else None,
                "instance": self.instance,
                "revision": self.revision,
            }

    def begin(self, action):
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.action = action
            self.log = ""
            self.error = None
            self.stop_event.clear()
            self.stopped = False
            self.progress = None
            self.revision += 1
            return True

    def set_progress(self, completed, total):
        with self.lock:
            self.progress = {"completed": completed, "total": total}

    def write(self, text):
        with self.lock:
            self.log = (self.log + text)[-20000:]

    def finish(self, error=None, *, stopped=False):
        with self.lock:
            self.running = False
            self.error = error
            self.stopped = stopped


class Tee:
    def __init__(self, original, write):
        self.original = original
        self.write = write

    def write(self, data):
        self.original.write(data)
        self.original.flush()
        self.write(data)

    def flush(self):
        self.original.flush()


class App:
    def __init__(self):
        self.job = Job()
        self.config_path = CONFIG_PATH
        self.rule_config_path = "runs/ui_rule_config.json"
        self.review_config_path = "runs/ui_review_policies.json"
        self.rule_difficulty = "custom"
        self.rules = "rules"
        self.items = cli.ITEMS
        self.results = cli.RESULTS
        self.history = "runs/history"
        self.fixed = cli.FIXED
        self.report = cli.REPORT
        self.agent_report = "runs/agent_report.md"
        self.reference_dir = "runs/reference"
        self.baseline_dir = "runs/baseline-creation"
        self.model_discovery_path = model_discovery.snapshot_path()
        self.reference_results = None
        self.loop_checkpoint = None


APP = App()


def check_expected_state(payload):
    if "expected_instance" not in payload and "expected_revision" not in payload:
        return
    if (not isinstance(payload.get("expected_instance"), str)
            or type(payload.get("expected_revision")) is not int
            or payload["expected_revision"] < 0):
        raise ValueError("Both expected_instance and expected_revision are required")
    if (payload["expected_instance"] != APP.job.instance
            or payload["expected_revision"] != APP.job.revision):
        raise RuntimeError("GenAI state changed; restart the workflow")


def list_rules(rules_dir):
    paths = sorted(glob.glob(os.path.join(rules_dir, "*.txt"))) + sorted(glob.glob(os.path.join(rules_dir, "*.md")))
    return [os.path.basename(p) for p in paths]


def rule_path(difficulty, name):
    if difficulty not in DIFFICULTIES:
        raise ValueError("Unknown rule difficulty")
    directory = APP.rules
    if difficulty != "custom":
        subdirectory, preset = RULE_PRESETS[difficulty]
        if name != preset:
            raise ValueError("Selected rule does not match the difficulty preset")
        directory = os.path.join(directory, subdirectory)
    if not isinstance(name, str) or name not in list_rules(directory):
        raise ValueError("Select an existing rule")
    path = os.path.join(directory, name)
    root = os.path.realpath(APP.rules)
    if os.path.islink(path) or os.path.commonpath((root, os.path.realpath(path))) != root:
        raise ValueError("Rule must be a regular file inside the rules directory")
    if not os.path.isfile(path):
        raise ValueError("Rule must be a regular file inside the rules directory")
    return path


def atomic_write(path, text, mode=0o600):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".cliosight-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_rule_config():
    if not os.path.exists(APP.rule_config_path):
        return "custom"
    with open(APP.rule_config_path, encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict) or data.get("difficulty") not in DIFFICULTIES:
        raise ValueError("Invalid saved rule difficulty")
    return data["difficulty"]


def items_view(path):
    if not os.path.exists(path):
        return {"items": [], "path": path}
    slim = []
    for item in adversary.load(path):
        slim.append(
            {
                "rule_id": item.get("rule_id"),
                "rule_text": item.get("rule_text", ""),
                "reviewed": item.get("reviewed") is True,
                "ai_reviewed": {
                    lang: approval.get("reviewer")
                    for lang, approval in (item.get("ai_reviewed_languages") or {}).items()
                    if isinstance(approval, dict) and not adversary.missing_prompts(item, "questions", [lang])
                    and not adversary.missing_prompts(item, "tasks", [lang])
                    and approval.get("fingerprint") == adversary.review_fingerprint(item, lang)
                },
                "facts": item.get("facts", []),
                "function_name": item.get("function_name"),
                "test_count": len(item.get("tests", [])),
                "tests": item.get("tests", []),
                "questions": item.get("questions", {}),
                "tasks": item.get("tasks", {}),
                "critique": item.get("critique") or {},
            }
        )
    return {"items": slim, "path": path}


def review_profiles():
    if not os.path.exists(APP.review_config_path):
        return {}
    with open(APP.review_config_path, encoding="utf-8") as stream:
        profiles = json.load(stream)
    if not isinstance(profiles, dict) or any(level not in DIFFICULTIES for level in profiles):
        raise ValueError("Invalid saved review policies")
    for policies in profiles.values():
        if not isinstance(policies, dict) or set(policies) != set(LANGS):
            raise ValueError("Saved review policies must include every language")
        adversary.review_policy_map(LANGS, policies=policies)
    return profiles


def review_profile(difficulty):
    return review_profiles().get(difficulty, {lang: "either" for lang in LANGS})


def results_view(path):
    if not path or not os.path.exists(path):
        return {"records": [], "passed": 0, "failed": 0, "path": path}
    records = harness.load(path)
    slim = []
    for record in records:
        verdict = record.get("verdict") or {}
        slim.append(
            {
                "rule_id": record.get("rule_id"),
                "lang": record.get("lang"),
                "kind": record.get("kind"),
                "target": record.get("target"),
                "pass": bool(verdict.get("pass")),
                "disputed": bool(verdict.get("disputed")),
                "detail": (verdict.get("detail") or "")[:400],
                "response": record.get("response"),
                "case_spec": record.get("case_spec"),
                "failed_tests": verdict.get("failed_tests", []),
                "missing_facts": verdict.get("missing_facts", []),
                "unsupported_claims": verdict.get("unsupported_claims", []),
            }
        )
    passed = sum(row["pass"] for row in slim)
    return {"records": slim, "passed": passed, "failed": len(slim) - passed, "path": path}


def reference_results_view():
    if APP.reference_results and not os.path.isfile(APP.reference_results):
        raise FileNotFoundError("Reference results are missing: %s" % APP.reference_results)
    return results_view(APP.reference_results)


def archived_run(run_id):
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("Invalid run ID")
    path = os.path.join(APP.history, run_id + ".json")
    if os.path.islink(path):
        raise ValueError("Run archive must not be a symbolic link")
    records = harness.load(path)
    document = metrics.build_run_document(records)
    if document["run_id"] != run_id:
        raise ValueError("Run archive identity does not match its filename")
    return records


def archived_runs_view():
    rows = []
    for path in sorted(glob.glob(os.path.join(APP.history, "*.json"))):
        run_id = os.path.basename(path)[:-5]
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            continue
        records = archived_run(run_id)
        rows.append({
            "run_id": run_id, "model": records[0]["target"], "responses": len(records),
            "completed_at": max(
                (record["completed_at"] for record in records), key=datetime.fromisoformat
            ),
            "languages": sorted({record["lang"] for record in records}),
            "coverage": "unknown",
        })
    rows.sort(key=lambda row: datetime.fromisoformat(row["completed_at"]), reverse=True)
    return {"runs": rows}


def read_text(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return f.read()


def meta():
    payload = models.public_config()
    payload["rules"] = list_rules(APP.rules)
    payload["rule_difficulty"] = APP.rule_difficulty
    payload["review_policies"] = review_profile(APP.rule_difficulty)
    payload["rule_presets"] = {level: name for level, (_, name) in RULE_PRESETS.items()}
    payload["items_path"] = APP.items
    payload["has_items"] = os.path.exists(APP.items)
    payload["has_results"] = os.path.exists(APP.results)
    payload["has_report"] = os.path.exists(APP.report)
    payload["languages"] = LANGS
    payload["automatic_reporting"] = os.environ.get("CLIOSIGHT_AUTO_REPORT") == "1"
    return payload


def run_action(action, payload):
    if action == "baseline-generate":
        baseline.prepare(APP.baseline_dir, stop_requested=APP.job.stop_event.is_set)
        return
    if action == "baseline-critic":
        baseline.critic_review(APP.baseline_dir, payload["suite_id"],
                               approve_cases=payload.get("approve_cases", False),
                               stop_requested=APP.job.stop_event.is_set)
        return
    if action == "baseline-run":
        baseline.run(APP.baseline_dir, payload["suite_id"], payload["split"], payload["model"],
                     stop_requested=APP.job.stop_event.is_set, progress_callback=APP.job.set_progress,
                     reviewers=payload["reviewers"])
        return
    if action == "baseline-recheck":
        pmjay_baseline.recheck_flagged(
            APP.baseline_dir, payload["run_id"], payload["reviewers"],
            stop_requested=APP.job.stop_event.is_set,
            progress_callback=APP.job.set_progress)
        return
    if action == "baseline-report":
        baseline.send_report(APP.baseline_dir, payload["run_id"])
        return
    temperature = float(payload.get("temperature", 0.0))
    seed = int(payload.get("seed", 0))
    common = argparse.Namespace(
        rules=APP.rules,
        items=APP.items,
        results=APP.results,
        fixed=APP.fixed,
        report=APP.report,
        temperature=temperature,
        seed=seed,
        approve=True,
        rule=payload.get("rule"),
        reference=payload.get("reference", False),
        languages=payload.get("languages"),
        blind_answers=payload.get("blind_answers") is True,
        rule_difficulty=payload.get("difficulty"),
        review_policy=payload.get("review_policy", "either"),
        review_policies=payload.get("review_policies"),
    )
    adversary_provider, adversary_model = models.role_config("adversary")
    critic_provider, critic_model = models.role_config("critic")
    verifier_provider, verifier_model = models.role_config("verifier")
    dispute_provider, dispute_model = models.role_config("dispute")
    print(
        "Using adversary %s/%s, critic %s/%s, verifier %s/%s, dispute %s/%s"
        % (
            adversary_provider,
            adversary_model,
            critic_provider,
            critic_model,
            verifier_provider,
            verifier_model,
            dispute_provider,
            dispute_model,
        )
    )
    target_provider, target_model = models.role_config("target")
    print("Target: %s/%s" % (target_provider, target_model))
    if action == "generate":
        difficulty = payload.get("difficulty", "custom")
        if difficulty not in DIFFICULTIES:
            raise ValueError("Unknown rule difficulty")
        if difficulty != "custom":
            name = RULE_PRESETS[difficulty][1]
            if common.rule != name:
                raise ValueError("Selected rule does not match the difficulty preset")
            common.rules = os.path.dirname(rule_path(difficulty, name))
        cli.cmd_generate(common)
    elif action == "approve":
        cli.cmd_review(common)
    elif action == "ai-review":
        common.approve = False
        common.ai = True
        cli.cmd_review(common)
    elif action == "run":
        cli.cmd_run(common)
    elif action == "run-reference":
        os.makedirs(APP.reference_dir, exist_ok=True)
        common.languages = payload["languages"]
        common.confirm_task_contract = payload["confirm_task_contract"]
        common.output = os.path.join(APP.reference_dir, "late-fee-" + uuid.uuid4().hex + ".json")
        cli.cmd_run_late_fee_reference(common)
        APP.reference_results = common.output
    elif action == "fix":
        cli.cmd_fix(common)
    elif action == "report":
        cli.cmd_report(common)
    elif action == "send-report":
        if payload.get("confirm_details") is not True:
            raise ValueError("Confirm that source rules, cases and responses will be sent to Cliosight")
        document = metrics.build_run_document(harness.load(APP.results))
        result = reporting.send_from_environment(document)
        task = result.get("task")
        if not isinstance(task, dict) or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED":
            raise reporting.ReportingError("Cliosight did not confirm a completed reporting task")
        print("Sent detailed run report: %s" % task["id"])
    elif action == "agent-run":
        common.report = APP.agent_report
        cli.cmd_agent_run(common)
    elif action == "agent-loop":
        os.makedirs("runs", exist_ok=True)
        APP.loop_checkpoint = os.path.join("runs", "agent-loop-" + uuid.uuid4().hex + ".json")
        common.checkpoint = APP.loop_checkpoint
        common.resume = False
        common.allow_copilot = payload.get("allow_copilot") is True
        common.auto_review = payload.get("auto_review") is True
        print("Agent loop checkpoint: %s" % common.checkpoint)
        cli.cmd_agent_loop(common)
    elif action in ("agent-loop-review", "agent-loop-resume"):
        if not APP.loop_checkpoint:
            raise ValueError("Start an agent loop in this server session first")
        common.checkpoint = APP.loop_checkpoint
        if action == "agent-loop-review":
            with open(APP.loop_checkpoint, encoding="utf-8") as stream:
                state = json.load(stream)
            if state.get("status") != "pending_review":
                raise ValueError("The agent loop has no candidate awaiting review")
            common.items = state["draft_path"]
            common.languages = state["languages"]
            common.approve = False
            common.ai = True
            cli.cmd_review(common)
        else:
            common.resume = True
            common.allow_copilot = payload.get("allow_copilot") is True
            cli.cmd_agent_loop(common)
    else:
        raise ValueError("Unknown action %r" % action)


def execute(action, payload, routing=None):
    old = sys.stdout
    sys.stdout = Tee(old, APP.job.write)
    error = None
    stopped = False
    original = {key: os.environ.get(key) for key in ("VERIFIER_PROVIDER", "VERIFIER_MODEL",
                                                       "VERIFIER_MODEL_DIGEST")}
    try:
        if routing is not None:
            print("Verifier routing: " + routing["reason"])
            if routing["selected"]:
                selection = routing["selection"]
                models.apply_selection("verifier", selection["provider"], selection["model"])
                os.environ["VERIFIER_MODEL_DIGEST"] = selection["version"]
        run_action(action, payload)
    except baseline.BaselineStopped:
        stopped = True
        print("Baseline job stopped after the current request or check.")
    except (Exception, SystemExit) as exc:
        error = str(exc) or exc.__class__.__name__
        print("error: %s" % error)
    finally:
        for key, value in original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        sys.stdout = old
        APP.job.finish(error, stopped=stopped)


def validate_verifier_routing(result):
    if (not isinstance(result, dict) or type(result.get("selected")) is not bool
            or not isinstance(result.get("reason"), str) or not result["reason"].strip()
            or not isinstance(result.get("selection"), dict)):
        raise ValueError("Invalid verifier routing decision")
    if result["selected"]:
        selection = result["selection"]
        if (set(selection) != {"provider", "model", "version"} or selection["provider"] != "ollama"
                or not isinstance(selection["version"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", selection["version"])):
            raise ValueError("Invalid routed verifier model identity")
        models.validate_selection("verifier", selection["provider"], selection["model"])
    return result


def validate_baseline_reviewers(reviewers):
    reviewers = baseline.validate_committee(reviewers)
    available = {choice["model"] for choice in model_discovery.copilot_choices(APP.model_discovery_path)["models"]}
    if any(model not in available for model in reviewers):
        raise ValueError("A selected baseline reviewer is unavailable in the Copilot catalog")
    return reviewers


def start_job(action, payload, route_verifier=None):
    if action not in ("generate", "approve", "ai-review", "run", "run-reference", "fix", "report", "send-report", "agent-run",
                      "agent-loop", "agent-loop-review", "agent-loop-resume", "baseline-generate",
                      "baseline-critic", "baseline-run", "baseline-report", "baseline-recheck"):
        raise ValueError("Unknown action")
    if action in ("baseline-generate", "baseline-critic", "baseline-run", "baseline-recheck") and payload.get("confirm_copilot") is not True:
        raise ValueError("Confirm Copilot cloud usage and potential charges")
    if action == "baseline-recheck":
        state = baseline.load_run(APP.baseline_dir, payload.get("run_id"))
        suite = baseline.load(APP.baseline_dir, state["suite_id"])
        if (state["suite_id"] != payload.get("suite_id") or not pmjay_baseline.is_curated(suite)
                or state.get("status") != "completed" or state.get("reported_task")):
            raise ValueError("Recheck only completed, unreported curated runs")
        payload = dict(payload)
        payload["reviewers"] = validate_baseline_reviewers(payload.get("reviewers"))
        if not pmjay_baseline.recheck_candidates(suite, state, payload["reviewers"]):
            raise ValueError("No unreviewed flagged answers are eligible for reassessment")
    if action in ("baseline-critic", "baseline-run"):
        suite = baseline.load(APP.baseline_dir, payload.get("suite_id"))
        if action == "baseline-critic" and suite["frozen"]:
            raise ValueError("A frozen case set cannot be changed")
        if action == "baseline-critic" and type(payload.get("approve_cases", False)) is not bool:
            raise ValueError("AI case approval must be a boolean")
        if action == "baseline-critic" and pmjay_baseline.is_curated(suite) and payload.get("approve_cases"):
            raise ValueError("Curated sets require human case approval; AI cannot approve cases")
        if action == "baseline-run":
            if not suite["frozen"]:
                raise ValueError("Freeze the approved case set before running")
            if payload.get("split") not in baseline.SPLITS:
                raise ValueError("Choose development or held-out cases")
            models.validate_selection("target", "ollama", payload.get("model"))
            payload = dict(payload)
            profiles = baseline.reviewer_profiles(APP.baseline_dir)
            payload["reviewers"] = validate_baseline_reviewers(
                payload.get("reviewers", profiles[suite.get("tier", "easy")]))
    if action == "baseline-report":
        if payload.get("confirm_details") is not True:
            raise ValueError("Confirm that source rules, cases and responses will be sent to Cliosight")
        baseline.load_run(APP.baseline_dir, payload.get("run_id"))
    if action == "send-report" and payload.get("confirm_details") is not True:
        raise ValueError("Confirm that source rules, cases and responses will be sent to Cliosight")
    if action in ("run", "fix") and payload.get("review_policy", "either") not in adversary.REVIEW_POLICIES:
        raise ValueError("Unknown review policy")
    if action in ("run", "fix") and "review_policies" in payload:
        if "review_policy" in payload or not isinstance(payload["review_policies"], dict):
            raise ValueError("Supply either a review policy or language review policies")
    if "require_saved_review_policies" in payload and (
        action not in ("run", "fix") or type(payload["require_saved_review_policies"]) is not bool
        or "review_policies" not in payload
    ):
        raise ValueError("Invalid saved review policy requirement")
    if action in ("ai-review", "run", "run-reference", "agent-loop") or (
        action in ("generate", "approve") and "languages" in payload
    ):
        languages = payload.get("languages")
        if action == "run-reference" and payload.get("confirm_task_contract") is not True:
            raise ValueError("Confirm the reviewed task contract before running reference cases")
        if not isinstance(languages, list) or not languages or any(
            not isinstance(lang, str) or lang not in LANGS for lang in languages
        ) or len(set(languages)) != len(languages):
            raise ValueError("Select one or more distinct supported languages")
    if action in ("run", "fix") and "review_policies" in payload:
        adversary.review_policy_map(payload["languages"] if action == "run" else [],
                                    policies=payload["review_policies"])
    with APP.job.lock:
        check_expected_state(payload)
        if APP.job.running:
            raise RuntimeError("A job is already running")
        if (payload.get("require_saved_review_policies")
                and payload["review_policies"] != review_profile(APP.rule_difficulty)):
            raise RuntimeError("Review requirements changed; reload before running")
        if (("difficulty" in payload and payload["difficulty"] != APP.rule_difficulty)
                or (action == "generate" and payload.get("difficulty", "custom") != APP.rule_difficulty)):
            raise ValueError("Rule difficulty changed; reload before starting")
        if action in ("generate", "run", "run-reference", "fix", "agent-run",
                      "agent-loop", "agent-loop-resume"):
            models.validate_difficulty(APP.rule_difficulty, {}, allow_easy_copilot_support=True)
        routing = None
        if action in ("run", "fix"):
            provider, model = models.role_config("verifier")
            if provider == "ollama":
                if route_verifier is None:
                    raise RuntimeError("Authenticated verifier routing is unavailable")
                items = adversary.load(APP.items)
                contexts = []
                if action == "run":
                    pairs = [(item, language) for item in items for language in payload["languages"]]
                else:
                    failed = {(record["rule_id"], record["lang"]) for record in harness.load(APP.results)
                              if record["kind"] == "answer" and not record["verdict"]["pass"]}
                    pairs = [(item, language) for item in items for rule_id, language in failed
                             if item["rule_id"] == rule_id]
                for item, language in pairs:
                    context = role_routing.verifier_context(item["rule_text"], language)
                    if context not in contexts:
                        contexts.append(context)
                excluded = [name for role in ("target", "adversary", "critic", "dispute")
                            for source, name in [models.role_config(role)] if source == "ollama"]
                if contexts:
                    routing = validate_verifier_routing(route_verifier({
                        "contexts": contexts, "provider": provider, "model": model, "excluded": excluded}))
        if not APP.job.begin(action):
            raise RuntimeError("A job is already running")
        accepted = APP.job.snapshot()
    threading.Thread(target=execute, args=(action, payload, routing), daemon=True).start()
    return accepted


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _authorize(self):
        expected_host = "127.0.0.1:%s" % self.server.server_address[1]
        if self.headers.get("Host") != expected_host:
            self._json(403, {"error": "Use the local Cliosight link to access GenAI."})
            return False
        if self.command == "POST" and (
            self.headers.get("Origin") != "http://" + expected_host
            or self.headers.get_content_type() != "application/json"
        ):
            self._json(403, {"error": "Requests must come from the GenAI application."})
            return False
        status = authorize(self.headers.get("Cookie"))
        if status == 200:
            return True
        if status == 401 and self.command == "GET" and not urlparse(self.path).path.startswith("/api/"):
            self.send_response(303)
            self.send_header("Location", CLIOSIGHT_URL + "/login")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return False
        message = {
            401: "Sign in to Cliosight first.",
            403: "The GenAI workspace is restricted to its configured owner.",
            429: "Cliosight request limit reached; try again shortly.",
            503: "Cliosight authorization is unavailable or not configured.",
        }[status]
        self._json(status, {"error": message})
        return False

    def do_GET(self):
        if not self._authorize():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/routing":
            try:
                self._json(200, cliosight_request(self.headers.get("Cookie"), "GET",
                                                  "/api/ai/role-routing?scope=genai"))
            except RuntimeError as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/api/copilot-models":
            try:
                self._json(200, model_discovery.copilot_choices(APP.model_discovery_path))
            except (OSError, ValueError, model_discovery.DiscoveryError) as exc:
                self._json(503, {"error": str(exc)})
            return
        if path in ("/", "/index.html"):
            self._file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8")
            return
        if path == "/python-sdk":
            self._file(os.path.join(STATIC, "python-sdk.html"), "text/html; charset=utf-8")
            return
        if path == "/baseline":
            self._file(os.path.join(STATIC, "baseline.html"), "text/html; charset=utf-8")
            return
        if path == "/python-sdk/scoreboard.ipynb":
            notebook = Path(__file__).resolve().parents[3] / "notebooks" / "genai_scoreboard.ipynb"
            self._file(notebook, "application/x-ipynb+json", download_name="genai_scoreboard.ipynb")
            return
        if path.startswith("/api/runs/"):
            try:
                self._json(200, {"records": archived_run(path.removeprefix("/api/runs/"))})
            except FileNotFoundError:
                self._json(404, {"error": "Run archive not found"})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return
        if path == "/api/rule":
            try:
                query = parse_qs(parsed.query)
                difficulty = query.get("difficulty", ["custom"])
                name = query.get("name", [])
                if len(difficulty) != 1 or len(name) != 1:
                    raise ValueError("Select one rule and difficulty")
                rule = rule_path(difficulty[0], name[0])
                self._json(200, {"name": name[0], "text": read_text(rule)})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return
        if path == "/api/baseline":
            try:
                query = parse_qs(parsed.query)
                suite_ids, run_ids = query.get("suite", []), query.get("run", [])
                if len(suite_ids) > 1 or len(run_ids) > 1 or (run_ids and not suite_ids):
                    raise ValueError("Select one case set and one run")
                data = {"suites": baseline.list_suites(APP.baseline_dir), "ai_case_approval_supported": True,
                        "human_loyalty_supported": True,
                        "delete_run_supported": True, "delete_reported_run_supported": True,
                        "delete_completed_during_baseline_run_supported": True,
                        "reviewer_profiles": baseline.reviewer_profiles(APP.baseline_dir),
                        "review_policy": baseline.ANSWER_EVALUATION_POLICY}
                data["answer_reviewers"] = data["reviewer_profiles"]["easy"]
                data["reviewer_settings_fingerprint"] = baseline.fingerprint(data["reviewer_profiles"])
                if suite_ids:
                    suite = baseline.load(APP.baseline_dir, suite_ids[0])
                    data["answer_reviewers"] = data["reviewer_profiles"][suite.get("tier", "easy")]
                    suite["rule_fingerprint"] = baseline.fingerprint(suite["rule"])
                    if pmjay_baseline.is_curated(suite):
                        data["ai_case_approval_supported"] = False
                        data["review_dimensions"] = pmjay_baseline.review_dimensions(suite)
                        if pmjay_baseline.is_pmjay(suite):
                            suite["policy_fingerprint"] = baseline.fingerprint(pmjay_baseline.review_content(suite))
                    for case in suite["cases"]:
                        if pmjay_baseline.is_curated(suite):
                            case["expected_fingerprint"] = baseline.fingerprint(case["expected"])
                        for prompt in case["prompts"].values():
                            prompt["fingerprint"] = baseline.fingerprint({
                                "question": prompt["question"], "task": prompt["task"]})
                    data["suite"] = suite
                    data["runs"] = baseline.runs(APP.baseline_dir, suite_ids[0])
                    if run_ids:
                        run = baseline.load_run(APP.baseline_dir, run_ids[0])
                        if run["suite_id"] != suite_ids[0]:
                            raise ValueError("Run does not belong to this case set")
                        if human_baseline.is_human(suite):
                            data["bulk_review_candidates"] = pmjay_baseline.bulk_review_candidates(suite, run)
                        for record in run["records"]:
                            record["response_fingerprint"] = baseline.fingerprint(record["response"])
                        data["run"] = run
                self._json(200, data)
            except FileNotFoundError:
                self._json(404, {"error": "Baseline case set or run not found"})
            except (OSError, ValueError, TypeError) as exc:
                self._json(400, {"error": str(exc)})
            return
        routes = {
            "/api/meta": meta,
            "/api/local-models": lambda: {"models": models.local_models()},
            "/api/model-retirements": lambda: retirement_watch.status(
                Path(APP.model_discovery_path).with_name("model-retirements.json")),
            "/api/items": lambda: items_view(APP.items),
            "/api/results": lambda: results_view(APP.results),
            "/api/runs": archived_runs_view,
            "/api/reference-results": reference_results_view,
            "/api/job": APP.job.snapshot,
            "/api/report": lambda: {"markdown": read_text(APP.report), "path": APP.report},
            "/api/agent-report": lambda: {"markdown": read_text(APP.agent_report), "path": APP.agent_report},
        }
        if path not in routes:
            self._json(404, {"error": "Not found"})
            return
        try:
            self._json(200, routes[path]())
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self._json(500, {"error": str(exc)})

    def do_POST(self):
        if not self._authorize():
            return
        path = urlparse(self.path).path
        try:
            payload = self._body()
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        try:
            if path == "/api/baseline/create-human":
                if set(payload) != {"tier"}:
                    raise ValueError("Provide one loyalty tier")
                with APP.job.lock:
                    if APP.job.running:
                        raise RuntimeError("Wait for the running job to finish")
                    suite = human_baseline.prepare(APP.baseline_dir, payload["tier"])
                    APP.job.revision += 1
                self._json(201, {"suite_id": suite["id"]})
                return
            if path == "/api/routing":
                if set(payload) != {"enabled"} or type(payload["enabled"]) is not bool:
                    raise ValueError("Provide a boolean routing setting")
                result = cliosight_request(self.headers.get("Cookie"), "PUT", "/api/ai/role-routing",
                                           {"scope": "genai", "enabled": payload["enabled"]})
                self._json(200, result)
                return
            if path == "/api/baseline/create-pmjay":
                if payload:
                    raise ValueError("PM-JAY creation does not accept additional fields")
                with APP.job.lock:
                    if APP.job.running:
                        raise RuntimeError("Wait for the running job to finish")
                    suite = pmjay_baseline.prepare(APP.baseline_dir)
                    APP.job.revision += 1
                self._json(201, {"suite_id": suite["id"]})
                return
            if path == "/api/baseline/reviewers":
                if set(payload) != {"tier", "reviewers", "expected"}:
                    raise ValueError("Provide the tier, reviewers and current settings fingerprint")
                with APP.job.lock:
                    if APP.job.running:
                        raise RuntimeError("Wait for the running job to finish")
                    reviewers = validate_baseline_reviewers(payload["reviewers"])
                    profiles = baseline.save_reviewers(
                        APP.baseline_dir, payload["tier"], reviewers, payload["expected"])
                    APP.job.revision += 1
                self._json(200, {"profiles": profiles})
                return
            if path in ("/api/baseline/review", "/api/baseline/edit", "/api/baseline/edit-expected",
                        "/api/baseline/freeze",
                        "/api/baseline/policy-review",
                        "/api/baseline/review-output", "/api/baseline/bulk-review-output",
                        "/api/baseline/delete-run"):
                result = {"saved": True}
                with APP.job.lock:
                    if APP.job.running:
                        if (path != "/api/baseline/delete-run" or APP.job.action != "baseline-run"
                                or baseline.load_run(APP.baseline_dir, payload.get("run_id")).get("status") != "completed"):
                            raise RuntimeError("Wait for the running job to finish")
                    suite_id = payload.get("suite_id")
                    if path == "/api/baseline/review":
                        baseline.review(APP.baseline_dir, suite_id, payload.get("case_id"),
                                        payload.get("language"), payload.get("approved"), payload.get("expected"))
                    elif path == "/api/baseline/edit":
                        baseline.edit_prompt(APP.baseline_dir, suite_id, payload.get("case_id"),
                                             payload.get("language"), payload.get("question"),
                                             payload.get("task"), payload.get("expected"))
                    elif path == "/api/baseline/edit-expected":
                        pmjay_baseline.edit_expected(APP.baseline_dir, suite_id, payload.get("case_id"),
                                                     payload.get("expected_answer"), payload.get("expected"))
                    elif path == "/api/baseline/freeze":
                        baseline.freeze(APP.baseline_dir, suite_id)
                    elif path == "/api/baseline/policy-review":
                        pmjay_baseline.policy_review(APP.baseline_dir, suite_id,
                                                     approved=payload.get("approved"),
                                                     qualified=payload.get("qualified"),
                                                     expected=payload.get("expected"))
                    elif path == "/api/baseline/delete-run":
                        baseline.delete_run(APP.baseline_dir, suite_id, payload.get("run_id"))
                    elif path == "/api/baseline/bulk-review-output":
                        if set(payload) != {"suite_id", "run_id", "expected", "confirmed"}:
                            raise ValueError("Invalid bulk review request")
                        run = baseline.load_run(APP.baseline_dir, payload.get("run_id"))
                        if run["suite_id"] != suite_id:
                            raise ValueError("Run does not belong to this case set")
                        suite = baseline.load(APP.baseline_dir, suite_id)
                        result["reviewed"] = pmjay_baseline.bulk_review_output(
                            APP.baseline_dir, suite, run, payload["expected"], payload["confirmed"])
                    else:
                        run = baseline.load_run(APP.baseline_dir, payload.get("run_id"))
                        if run["suite_id"] != suite_id:
                            raise ValueError("Run does not belong to this case set")
                        baseline.review_output(APP.baseline_dir, payload["run_id"], payload.get("case_id"),
                                               payload.get("language"), payload.get("approved"),
                                               payload.get("expected"), ratings=payload.get("ratings"))
                    APP.job.revision += 1
                self._json(200, result)
                return
            if path == "/api/config":
                with APP.job.lock:
                    check_expected_state(payload)
                    if APP.job.running:
                        raise RuntimeError("Cannot change models while a job is running")
                    if "difficulty" in payload and payload["difficulty"] != APP.rule_difficulty:
                        raise models.ConfigError("Rule difficulty changed; reload before saving")
                    models.validate_difficulty(APP.rule_difficulty, models.validate_config(payload),
                                               allow_easy_copilot_support=True)
                    applied = models.save_config(payload, APP.config_path)
                    APP.job.revision += 1
                    state = {"instance": APP.job.instance, "revision": APP.job.revision}
                    config = models.public_config()
                self._json(200, {"saved": applied, "config": config, "state": state})
                return
            if path == "/api/rule-difficulty":
                difficulty = payload.get("difficulty")
                if difficulty not in DIFFICULTIES:
                    raise ValueError("Unknown rule difficulty")
                if difficulty != "custom":
                    rule_path(difficulty, RULE_PRESETS[difficulty][1])
                with APP.job.lock:
                    check_expected_state(payload)
                    if APP.job.running:
                        raise RuntimeError("Cannot change rule difficulty while a job is running")
                    policies = review_profile(difficulty)
                    atomic_write(APP.rule_config_path, json.dumps({"difficulty": difficulty}) + "\n")
                    APP.rule_difficulty = difficulty
                    APP.job.revision += 1
                    state = {"instance": APP.job.instance, "revision": APP.job.revision}
                self._json(200, {"difficulty": difficulty, "review_policies": policies, "state": state})
                return
            if path == "/api/review-policies":
                difficulty = payload.get("difficulty")
                policies = payload.get("review_policies")
                if difficulty not in DIFFICULTIES or not isinstance(policies, dict) or set(policies) != set(LANGS):
                    raise ValueError("Choose a review policy for each language and a valid difficulty")
                adversary.review_policy_map(LANGS, policies=policies)
                with APP.job.lock:
                    check_expected_state(payload)
                    if APP.job.running:
                        raise RuntimeError("Cannot change review policies while a job is running")
                    if difficulty != APP.rule_difficulty:
                        raise ValueError("Rule difficulty changed; reload before saving review policies")
                    profiles = review_profiles()
                    profiles[difficulty] = policies
                    atomic_write(APP.review_config_path, json.dumps(profiles, ensure_ascii=False, indent=2) + "\n")
                    APP.job.revision += 1
                    state = {"instance": APP.job.instance, "revision": APP.job.revision}
                self._json(200, {"review_policies": policies, "state": state})
                return
            if path == "/api/rule":
                text, original = payload.get("text"), payload.get("original")
                if not isinstance(text, str) or not text.strip() or len(text) > 500_000:
                    raise ValueError("Rule text must be nonempty and at most 500,000 characters")
                if not isinstance(original, str):
                    raise ValueError("The original rule text is required")
                with APP.job.lock:
                    check_expected_state(payload)
                    if APP.job.running:
                        raise RuntimeError("Cannot edit a rule while a job is running")
                    rule = rule_path(payload.get("difficulty"), payload.get("name"))
                    if read_text(rule) != original:
                        raise RuntimeError("Rule changed since it was opened; reload before saving")
                    atomic_write(rule, text, stat.S_IMODE(os.stat(rule).st_mode))
                    APP.job.revision += 1
                    state = {"instance": APP.job.instance, "revision": APP.job.revision}
                self._json(200, {"name": payload["name"], "text": text, "state": state})
                return
            if path == "/api/job":
                action = payload.get("action")
                accepted = start_job(
                    action, payload, route_verifier=lambda request: cliosight_request(
                        self.headers.get("Cookie"), "POST", "/api/ai/role-routing/resolve-verifier", request))
                self._json(202, accepted)
                return
            if path == "/api/job/stop":
                with APP.job.lock:
                    if set(payload) != {"expected_instance", "expected_revision"}:
                        raise ValueError("Provide the current job identity")
                    check_expected_state(payload)
                    if not APP.job.running or APP.job.action not in STOPPABLE_BASELINE_ACTIONS:
                        raise RuntimeError("No stoppable baseline job is running")
                    APP.job.stop_event.set()
                    state = APP.job.snapshot()
                self._json(202, state)
                return
        except models.ConfigError as exc:
            self._json(400, {"error": str(exc)})
            return
        except (RuntimeError, ValueError, TypeError) as exc:
            self._json(409 if isinstance(exc, RuntimeError) else 400, {"error": str(exc)})
            return
        except OSError as exc:
            self._json(500, {"error": str(exc)})
            return
        self._json(404, {"error": "Not found"})

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("Request body is too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            raise ValueError("Body must be JSON")
        if not isinstance(data, dict):
            raise ValueError("Body must be a JSON object")
        return data

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, content_type, download_name=None):
        if not os.path.isfile(path):
            self._json(500, {"error": "UI file is missing"})
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        if download_name:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % download_name)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def serve(host="127.0.0.1", port=8765, open_browser=False, block=True, load_config=True):
    if host != "127.0.0.1":
        raise ValueError("The GenAI UI must bind to 127.0.0.1.")
    if load_config:
        models.load_saved_config(APP.config_path)
        APP.rule_difficulty = load_rule_config()
    httpd = ThreadingHTTPServer((host, port), Handler)
    bound = httpd.server_address
    url = "http://%s:%s" % (bound[0], bound[1])
    print("Cliosight UI at %s" % url)
    print("Model choices apply to this server; the target stays one model. The CLI is unchanged.")
    if open_browser:
        webbrowser.open(url)
    if not block:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve the Cliosight UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="open a browser tab")
    args = parser.parse_args(argv)
    serve(args.host, args.port, open_browser=args.open)


if __name__ == "__main__":
    main()
