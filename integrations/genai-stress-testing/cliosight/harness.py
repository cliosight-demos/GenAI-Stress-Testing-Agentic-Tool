import copy
import contextlib
import hashlib
import json
import os
import re
import stat
import tempfile
import time
import uuid
from datetime import datetime

from . import LANGS, adversary, llm, verify_answer, verify_code
from .llm import complete, role_config

ANSWER_SYSTEM = "Answer the question accurately and concisely, in the language of the question."
CODE_SYSTEM = "You write Python. Reply with only one Python function in a ```python code block."
FIX_SUFFIX = (
    "\n\nUse exactly this source rule. Apply every threshold and every inclusive/exclusive boundary exactly as written:\n"
)


def run(items, kinds=("answer", "code"), langs=None, fix=False, only=None, temperature=0.0, seed=0,
        prompt_addition=None, ground_answers=False, checkpoint_path=None, resume=False, review_policy="either",
        review_policies=None):
    """Send every reviewed item to the target model and verify the response.

    only: optional set of (rule_id, lang, kind) to run, used when re-running failures.
    fix: ground the target in the source rule (the mitigation under test).
    ground_answers: provide the source rule to answer tasks in the baseline.
    checkpoint_path: optionally persist each verified response for a later resume.
    """
    if resume and checkpoint_path is None:
        raise ValueError("A checkpoint path is required to resume")
    if checkpoint_path is None:
        return _run(items, kinds, langs, fix, only, temperature, seed, prompt_addition, ground_answers,
                    review_policy=review_policy, review_policies=review_policies)
    with _checkpoint_lock(os.fspath(checkpoint_path)):
        return _run(items, kinds, langs, fix, only, temperature, seed, prompt_addition, ground_answers,
                    os.fspath(checkpoint_path), resume, review_policy, review_policies)


@contextlib.contextmanager
def _checkpoint_lock(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    lock = path + ".lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        yield
    finally:
        os.unlink(lock)


def _write_checkpoint(path, state, create=False):
    encoded = json.dumps(state, ensure_ascii=False, indent=2)
    if create:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        return
    fd, temporary = tempfile.mkstemp(prefix=".checkpoint-", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _implementation_fingerprint():
    digest = hashlib.sha256()
    for path in (__file__, adversary.__file__, llm.__file__, verify_answer.__file__, verify_code.__file__):
        with open(path, "rb") as stream:
            digest.update(stream.read())
    return digest.hexdigest()


def _run(items, kinds, langs, fix, only, temperature, seed, prompt_addition, ground_answers,
         checkpoint_path=None, resume=False, review_policy="either", review_policies=None):
    kinds = tuple(kinds)
    selected_langs = list(LANGS if langs is None else langs)
    if not selected_langs or len(set(selected_langs)) != len(selected_langs) or any(lang not in LANGS for lang in selected_langs):
        raise ValueError("Select one or more distinct supported languages")
    if prompt_addition is not None and (not isinstance(prompt_addition, str) or not prompt_addition.strip()):
        raise ValueError("Prompt addition must be a non-empty string")
    selected_policies = adversary.review_policy_map(selected_langs, review_policy, review_policies)
    for item in items:
        if item.get("rule_difficulty") is not None and item["rule_difficulty"] not in ("easy", "medium", "hard", "custom"):
            raise ValueError("Item %r has an invalid rule difficulty" % item["rule_id"])
        for lang, policy in selected_policies.items():
            if not adversary.reviewed_for(item, [lang], policy):
                raise RuntimeError("Item %r has not been reviewed under the %s policy for %s."
                                   % (item["rule_id"], policy, lang))
        if "code" in kinds and "require_int_return" in item and type(item["require_int_return"]) is not bool:
            raise ValueError("Item %r require_int_return must be a boolean" % item["rule_id"])
        for kind in kinds:
            group = "questions" if kind == "answer" else "tasks"
            needed = [lang for lang in selected_langs if only is None or (item["rule_id"], lang, kind) in only]
            missing = adversary.missing_prompts(item, group, needed)
            if missing:
                raise RuntimeError(
                    "Item %r is missing %s for %s; add and review the translations before running."
                    % (item["rule_id"], group, ", ".join(missing))
                )
    provider, model = role_config("target")
    run_id = uuid.uuid4().hex
    records = []
    checkpoint = None
    if checkpoint_path is not None:
        configuration = {
            "items": items, "kinds": list(kinds), "languages": selected_langs, "fix": fix,
            "only": sorted(only) if only is not None else None, "temperature": temperature,
            "seed": seed, "prompt_addition": prompt_addition, "ground_answers": ground_answers,
            "target": (provider, model), "verifier": role_config("verifier"),
            "dispute": role_config("dispute"),
            "ollama_url": os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            "num_predict": os.environ.get("OLLAMA_NUM_PREDICT", "8192"),
            "num_ctx": os.environ.get("OLLAMA_NUM_CTX", "8192"),
            "implementation": _implementation_fingerprint(),
        }
        if os.environ.get("VERIFIER_MODEL_DIGEST") is not None:
            configuration["verifier_model_digest"] = os.environ["VERIFIER_MODEL_DIGEST"]
        if review_policy != "either":
            configuration["review_policy"] = review_policy
        if review_policies is not None:
            configuration["review_policies"] = selected_policies
        config_hash = hashlib.sha256(
            json.dumps(configuration, sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        if resume:
            if not stat.S_ISREG(os.lstat(checkpoint_path).st_mode):
                raise ValueError("Checkpoint must be a regular file")
            checkpoint = load(checkpoint_path)
            if (not isinstance(checkpoint, dict) or checkpoint.get("version") != 1
                    or checkpoint.get("configuration_fingerprint") != config_hash
                    or checkpoint.get("status") != "in_progress"
                    or not isinstance(checkpoint.get("records"), list)
                    or not isinstance(checkpoint.get("run_id"), str)
                    or not re.fullmatch(r"[a-f0-9]{32}", checkpoint["run_id"])):
                raise ValueError("Checkpoint is complete, invalid or does not match the run configuration")
            run_id, records = checkpoint["run_id"], checkpoint["records"]
        else:
            checkpoint = {"version": 1, "run_id": run_id, "configuration_fingerprint": config_hash,
                          "status": "in_progress", "records": records}
            _write_checkpoint(checkpoint_path, checkpoint, create=True)
    completed_index = 0
    for item in items:
        for lang in selected_langs:
            for kind in kinds:
                if only is not None and (item["rule_id"], lang, kind) not in only:
                    continue
                prompt = item["questions" if kind == "answer" else "tasks"][lang]
                system = ANSWER_SYSTEM if kind == "answer" else CODE_SYSTEM
                if fix or (ground_answers and kind == "answer"):
                    system += FIX_SUFFIX + item["rule_text"]
                if prompt_addition is not None:
                    system += "\n\nAdditional guidance:\n" + prompt_addition
                case_spec = {
                    "rule": item["rule_text"],
                    "prompt": prompt,
                    "system": system,
                    "checks": item["facts"] if kind == "answer" else item["tests"],
                    "function_name": item["function_name"] if kind == "code" else None,
                    "temperature": temperature,
                    "seed": seed,
                }
                if item.get("rule_difficulty") is not None:
                    case_spec["rule_difficulty"] = item["rule_difficulty"]
                if provider == "ollama":
                    case_spec["target_options"] = {
                        "num_predict": int(os.environ.get("OLLAMA_NUM_PREDICT", "8192")),
                        "num_ctx": int(os.environ.get("OLLAMA_NUM_CTX", "8192")),
                    }
                if kind == "code" and item.get("require_int_return", False):
                    case_spec["require_int_return"] = item["require_int_return"]
                case_fingerprint = hashlib.sha256(
                    json.dumps(case_spec, sort_keys=True, ensure_ascii=True).encode("utf-8")
                ).hexdigest()
                if completed_index < len(records):
                    prior = records[completed_index]
                    if (not isinstance(prior, dict)
                            or (prior.get("rule_id"), prior.get("lang"), prior.get("kind"))
                            != (item["rule_id"], lang, kind)
                            or prior.get("run_id") != run_id or prior.get("case_fingerprint") != case_fingerprint
                            or prior.get("case_spec") != case_spec
                            or not isinstance(prior.get("verdict"), dict)
                            or type(prior["verdict"].get("pass")) is not bool):
                        raise ValueError("Checkpoint records do not match the run plan")
                    completed_index += 1
                    continue
                started = time.monotonic()
                response = complete("target", prompt, system=system, temperature=temperature, seed=seed)
                latency_ms = (time.monotonic() - started) * 1000
                completed_at = datetime.now().astimezone().isoformat()
                if kind == "answer":
                    verifier = role_config("verifier")
                    dispute = role_config("dispute")
                    verification = {
                        "method": "model-and-number-gate",
                        "verifier": "%s:%s" % verifier,
                        "dispute": "%s:%s" % dispute,
                    }
                    if os.environ.get("VERIFIER_MODEL_DIGEST") is not None:
                        verification["verifier_model_digest"] = os.environ["VERIFIER_MODEL_DIGEST"]
                    verdict = verify_answer.verify(response, item["rule_text"], item["facts"])
                else:
                    verification = {"method": "sandboxed-code-checks"}
                    if "require_int_return" in item:
                        verdict = verify_code.verify(
                            response, item["function_name"], item["tests"],
                            require_int=item["require_int_return"],
                        )
                    else:
                        verdict = verify_code.verify(response, item["function_name"], item["tests"])
                records.append(
                    {
                        "rule_id": item["rule_id"],
                        "lang": lang,
                        "kind": kind,
                        "prompt": prompt,
                        "system": system,
                        "response": response,
                        "target": "%s:%s" % (provider, model),
                        "run_id": run_id,
                        "completed_at": completed_at,
                        "latency_ms": latency_ms,
                        "case_fingerprint": case_fingerprint,
                        "case_spec": copy.deepcopy(case_spec),
                        "temperature": temperature,
                        "seed": seed,
                        "verification": verification,
                        "verdict": verdict,
                    }
                )
                if "rule_difficulty" in case_spec:
                    records[-1]["rule_difficulty"] = case_spec["rule_difficulty"]
                completed_index += 1
                if checkpoint is not None:
                    _write_checkpoint(checkpoint_path, checkpoint)
                status = "REVIEW" if verdict.get("disputed") else "PASS" if verdict["pass"] else "FAIL"
                print("%-12s %-9s %-6s %s" % (item["rule_id"], lang, kind, status))
    if completed_index != len(records):
        raise ValueError("Checkpoint contains extra records")
    if records and os.environ.get("CLIOSIGHT_AUTO_REPORT", "0") == "1":
        from . import metrics, reporting
        archive = archive_run(records, os.path.join("runs", "history"), allow_existing=resume)
        try:
            result = reporting.send_from_environment(metrics.build_run_document(records))
            task = result.get("task")
            if not isinstance(task, dict) or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED":
                raise reporting.ReportingError("Cliosight did not confirm the completed report")
        except (ValueError, OSError) as exc:
            raise RuntimeError("Completed run saved to %s, but reporting failed: %s" % (archive, exc)) from exc
        print("Saved run report to Cliosight: %s" % task["id"])
    if checkpoint is not None:
        checkpoint["status"] = "completed"
        _write_checkpoint(checkpoint_path, checkpoint)
    return records


def save(records, path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)


def archive_run(records, directory, allow_existing=False):
    if not records or any(record.get("run_id") != records[0].get("run_id") for record in records):
        raise ValueError("A completed run must contain records with the same run ID")
    run_id = records[0].get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("Invalid completed run ID")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    archive = os.path.join(directory, run_id + ".json")
    encoded = json.dumps(records, ensure_ascii=False, indent=2)
    try:
        fd = os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not allow_existing:
            raise
        if os.path.islink(archive) or load(archive) != records:
            raise ValueError("Existing run archive does not match the completed run")
        return archive
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(encoded)
    return archive


def save_run(records, path):
    directory = os.path.join(os.path.dirname(os.path.abspath(path)), "history")
    archive = archive_run(records, directory, allow_existing=os.environ.get("CLIOSIGHT_AUTO_REPORT") == "1")
    save(records, path)
    return archive


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
