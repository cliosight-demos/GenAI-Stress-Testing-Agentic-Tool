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
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import LANGS, adversary, cli, harness, metrics, models, reporting

STATIC = os.path.join(os.path.dirname(__file__), "static")
CONFIG_PATH = "runs/ui_config.json"
MAX_BODY = 1_000_000
RULE_PRESETS = {
    "easy": ("presets", "easy_fee.md"),
    "medium": ("presets", "medium_fee.md"),
    "hard": ("", "deposit_interest.md"),
}
DIFFICULTIES = ("custom", "easy", "medium", "hard")


class Job:
    def __init__(self):
        self.lock = threading.RLock()
        self.running = False
        self.action = None
        self.log = ""
        self.error = None

    def snapshot(self):
        with self.lock:
            return {
                "running": self.running,
                "action": self.action,
                "log": self.log,
                "error": self.error,
            }

    def begin(self, action):
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.action = action
            self.log = ""
            self.error = None
            return True

    def write(self, text):
        with self.lock:
            self.log = (self.log + text)[-20000:]

    def finish(self, error=None):
        with self.lock:
            self.running = False
            self.error = error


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
        self.rule_difficulty = "custom"
        self.rules = "rules"
        self.items = cli.ITEMS
        self.results = cli.RESULTS
        self.history = "runs/history"
        self.fixed = cli.FIXED
        self.report = cli.REPORT
        self.agent_report = "runs/agent_report.md"
        self.reference_dir = "runs/reference"
        self.reference_results = None
        self.loop_checkpoint = None


APP = App()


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
    payload["rule_presets"] = {level: name for level, (_, name) in RULE_PRESETS.items()}
    payload["items_path"] = APP.items
    payload["has_items"] = os.path.exists(APP.items)
    payload["has_results"] = os.path.exists(APP.results)
    payload["has_report"] = os.path.exists(APP.report)
    payload["languages"] = LANGS
    payload["automatic_reporting"] = os.environ.get("CLIOSIGHT_AUTO_REPORT") == "1"
    return payload


def run_action(action, payload):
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


def execute(action, payload):
    old = sys.stdout
    sys.stdout = Tee(old, APP.job.write)
    error = None
    try:
        run_action(action, payload)
    except (Exception, SystemExit) as exc:
        error = str(exc) or exc.__class__.__name__
        print("error: %s" % error)
    finally:
        sys.stdout = old
        APP.job.finish(error)


def start_job(action, payload):
    if action not in ("generate", "approve", "ai-review", "run", "run-reference", "fix", "report", "send-report", "agent-run",
                      "agent-loop", "agent-loop-review", "agent-loop-resume"):
        raise ValueError("Unknown action")
    if action == "send-report" and payload.get("confirm_details") is not True:
        raise ValueError("Confirm that source rules, cases and responses will be sent to Cliosight")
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
    with APP.job.lock:
        if (("difficulty" in payload and payload["difficulty"] != APP.rule_difficulty)
                or (action == "generate" and payload.get("difficulty", "custom") != APP.rule_difficulty)):
            raise ValueError("Rule difficulty changed; reload before starting")
        if action in ("generate", "run", "run-reference", "fix", "agent-run",
                      "agent-loop", "agent-loop-resume"):
            models.validate_difficulty(APP.rule_difficulty, {})
        if not APP.job.begin(action):
            raise RuntimeError("A job is already running")
    threading.Thread(target=execute, args=(action, payload), daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            self._file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8")
            return
        if path == "/python-sdk":
            self._file(os.path.join(STATIC, "python-sdk.html"), "text/html; charset=utf-8")
            return
        if path == "/python-sdk/scoreboard.ipynb":
            notebook = Path(__file__).resolve().parents[3] / "genai_scoreboard.ipynb"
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
        routes = {
            "/api/meta": meta,
            "/api/local-models": lambda: {"models": models.local_models()},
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
        path = urlparse(self.path).path
        try:
            payload = self._body()
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        try:
            if path == "/api/config":
                with APP.job.lock:
                    if APP.job.running:
                        raise RuntimeError("Cannot change models while a job is running")
                    if "difficulty" in payload and payload["difficulty"] != APP.rule_difficulty:
                        raise models.ConfigError("Rule difficulty changed; reload before saving")
                    models.validate_difficulty(APP.rule_difficulty, models.validate_config(payload))
                    applied = models.save_config(payload, APP.config_path)
                self._json(200, {"saved": applied, "config": models.public_config()})
                return
            if path == "/api/rule-difficulty":
                difficulty = payload.get("difficulty")
                if difficulty not in DIFFICULTIES:
                    raise ValueError("Unknown rule difficulty")
                if difficulty != "custom":
                    rule_path(difficulty, RULE_PRESETS[difficulty][1])
                with APP.job.lock:
                    if APP.job.running:
                        raise RuntimeError("Cannot change rule difficulty while a job is running")
                    atomic_write(APP.rule_config_path, json.dumps({"difficulty": difficulty}) + "\n")
                    APP.rule_difficulty = difficulty
                self._json(200, {"difficulty": difficulty})
                return
            if path == "/api/rule":
                text, original = payload.get("text"), payload.get("original")
                if not isinstance(text, str) or not text.strip() or len(text) > 500_000:
                    raise ValueError("Rule text must be nonempty and at most 500,000 characters")
                if not isinstance(original, str):
                    raise ValueError("The original rule text is required")
                with APP.job.lock:
                    if APP.job.running:
                        raise RuntimeError("Cannot edit a rule while a job is running")
                    rule = rule_path(payload.get("difficulty"), payload.get("name"))
                    if read_text(rule) != original:
                        raise RuntimeError("Rule changed since it was opened; reload before saving")
                    atomic_write(rule, text, stat.S_IMODE(os.stat(rule).st_mode))
                self._json(200, {"name": payload["name"], "text": text})
                return
            if path == "/api/job":
                action = payload.get("action")
                start_job(action, payload)
                self._json(202, APP.job.snapshot())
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
