"""Isolated generation, language-scoped review, execution and A2A delivery."""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from . import adversary, ai_review, cli, harness, metrics, models, reference, reporting


RULES = {"easy": "presets/easy_fee.md", "medium": "presets/medium_fee.md",
         "hard": "deposit_interest.md"}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def write(path, value):
    harness._write_checkpoint(str(path), value)


def validate(parameters):
    level = parameters["difficulty"]
    if level not in RULES:
        raise ValueError("Unknown difficulty")
    languages = adversary.selected_languages(parameters["languages"])
    policies = adversary.review_policy_map(languages, policies=parameters["review_policies"])
    if set(parameters["review_policies"]) != set(languages):
        raise ValueError("Provide exactly one review policy per selected language")
    selections = models.validate_config(parameters["roles"])
    if set(parameters["roles"]) != {"adversary", "critic", "verifier", "dispute"}:
        raise ValueError("Specify all pipeline roles")
    targets = parameters["targets"]
    if not isinstance(targets, list) or not 1 <= len(targets) <= 8 or len(set(targets)) != len(targets):
        raise ValueError("Choose 1-8 distinct targets")
    provider = "ollama" if level == "easy" else "copilot"
    dual = parameters.get("dual_copilot_review", False)
    if type(dual) is not bool:
        raise ValueError("dual_copilot_review must be a boolean")
    if dual:
        first, second = selections["verifier"], selections["dispute"]
        if (first[0] != "copilot" or second[0] != "copilot"
                or first[1] == second[1] or "auto" in (first[1], second[1])):
            raise ValueError("Dual review requires two distinct named Copilot answer reviewers")
    for target in targets:
        if dual and provider == "copilot" and target in (first[1], second[1]):
            raise ValueError("A target cannot review its own answers")
        selection = models.validate_selection("target", provider, target)
        checked = {**selections, "target": selection}
        if dual and level == "easy":
            checked.update({"verifier": ("ollama", "local"), "dispute": ("off", "off")})
        models.validate_difficulty(level, checked)
    return languages, policies


def advance(directory, request):
    parameters = request["parameters"]
    languages, policies = validate(parameters)
    if request.get("allow_copilot") is not True:
        raise ValueError("Cloud use requires explicit allow_copilot consent")
    card_url = reporting._loopback_url(request["agent_card_url"], "Agent Card URL")
    if not os.environ.get("CLIOSIGHT_A2A_REPORT_TOKEN"):
        raise ValueError("A2A reporting token is not configured in the worker environment")
    directory = Path(directory)
    state_path = directory / "state.json"
    with harness._checkpoint_lock(str(state_path)):
        if state_path.exists():
            state = harness.load(state_path)
            if state["parameters"] != parameters or state["agent_card_url"] != card_url:
                raise ValueError("Pipeline configuration changed; refusing to reuse its state")
        else:
            rule = (Path(__file__).resolve().parent.parent / "rules" / RULES[parameters["difficulty"]]).read_text(
                encoding="utf-8")
            state = {"parameters": parameters, "agent_card_url": card_url, "source_rule": rule,
                     "status": "new", "runs": [], "next_target": 0}
            write(state_path, state)
        os.environ["CLIOSIGHT_AUTO_REPORT"] = "0"
        models.apply_config(parameters["roles"])
        if state["status"] == "new":
            rules = directory / "rules"
            rules.mkdir(mode=0o700, exist_ok=True)
            filename = Path(RULES[parameters["difficulty"]]).name
            (rules / filename).write_text(state["source_rule"], encoding="utf-8")
            state["status"] = "generating"
            write(state_path, state)
            items_path = directory / "items.json"
            cli.cmd_generate(argparse.Namespace(
                rules=str(rules), rule=filename, items=str(items_path),
                rule_difficulty=parameters["difficulty"], languages=languages,
                reference=reference.match_reference(state["source_rule"]) is not None,
            ))
            state["items"] = adversary.load(items_path)
            if len(state["items"]) != 1:
                raise ValueError("Pipeline requires exactly one generated rule")
            state["status"] = "generated"
            write(state_path, state)
        if state["status"] == "generated":
            state["status"] = "reviewing"
            write(state_path, state)
            dual = parameters.get("dual_copilot_review", False)
            automatic = languages if dual else [lang for lang in languages if policies[lang] != "human"]
            for item in state["items"]:
                if automatic:
                    item["ai_reviewed_languages"] = ai_review.review(item, automatic)
                    if dual:
                        item["second_ai_reviewed_languages"] = ai_review.review(
                            item, automatic, copilot_model="gpt-6.3-astra")
            state["status"] = "reviewed_ai"
            write(state_path, state)
        if state["status"] == "reviewed_ai":
            missing = [lang for lang in languages if any(
                not adversary.reviewed_for(item, [lang], policies[lang]) for item in state["items"])]
            review_hash = fingerprint(state["items"])
            if missing and request.get("approved_fingerprint") != review_hash:
                return {"status": "pending_review", "difficulty": parameters["difficulty"],
                        "fingerprint": review_hash, "languages": missing, "items": state["items"],
                        "message": "Review the generated cases, approve the required languages, then resume."}
            for item in state["items"]:
                for lang in missing:
                    item.setdefault("reviewed_languages", {})[lang] = adversary.review_fingerprint(item, lang)
                for lang in languages:
                    if not adversary.reviewed_for(item, [lang], policies[lang]):
                        raise ValueError("A required language approval is missing")
            state["items_fingerprint"] = fingerprint(state["items"])
            state["status"] = "ready"
            write(state_path, state)
        if state["status"] not in ("ready", "reviewing_answers", "reporting", "completed"):
            raise RuntimeError("Pipeline interrupted during %s; inspect its private state before starting a new run."
                               % state["status"])
        if fingerprint(state["items"]) != state["items_fingerprint"]:
            raise ValueError("Reviewed cases changed; refusing to resume")
        while state["next_target"] < len(parameters["targets"]):
            index = state["next_target"]
            target = parameters["targets"][index]
            provider = "ollama" if parameters["difficulty"] == "easy" else "copilot"
            models.apply_selection("target", provider, target)
            if state["status"] == "ready":
                state["status"] = "running"
                write(state_path, state)
                records = harness.run(
                    state["items"], langs=languages, ground_answers=True, temperature=0.0, seed=0,
                    review_policies=policies, checkpoint_path=directory / f"target-{index}.json",
                )
                expected = {(lang, kind) for lang in languages for kind in ("answer", "code")}
                if len(records) != len(expected) or {(r["lang"], r["kind"]) for r in records} != expected:
                    raise ValueError("Target returned an incomplete response manifest")
                if parameters.get("dual_copilot_review", False):
                    for record in records:
                        item = next(item for item in state["items"] if item["rule_id"] == record["rule_id"])
                        lang = record["lang"]
                        record["case_ai_reviews"] = [
                            item["ai_reviewed_languages"][lang],
                            item["second_ai_reviewed_languages"][lang],
                        ]
                state["records"] = records
                state["records_fingerprint"] = fingerprint(records)
                state["status"] = "reviewing_answers"
                write(state_path, state)
            if state["status"] == "reviewing_answers":
                records = state["records"]
                if fingerprint(records) != state["records_fingerprint"]:
                    raise ValueError("Completed answers changed; refusing to resume")
                disputed = [index for index, record in enumerate(records)
                            if record["kind"] == "answer" and record["verdict"].get("disputed")]
                if disputed and parameters.get("dual_copilot_review", False):
                    approval = request.get("answer_review")
                    if not isinstance(approval, dict) or approval.get("fingerprint") != state["records_fingerprint"]:
                        return {"status": "pending_answer_review", "difficulty": parameters["difficulty"],
                                "fingerprint": state["records_fingerprint"],
                                "answers": [{"index": i, **records[i]} for i in disputed],
                                "message": "Review each disputed answer before reporting."}
                    decisions = approval.get("decisions")
                    if (not isinstance(decisions, dict)
                            or set(decisions) != {str(index) for index in disputed}
                            or any(type(value) is not bool for value in decisions.values())
                            or not isinstance(approval.get("reviewed_by"), str)
                            or not isinstance(approval.get("reviewed_at"), str)):
                        raise ValueError("Every disputed answer requires an explicit human decision")
                    for index in disputed:
                        record = records[index]
                        original = record["verdict"]
                        record["human_answer_review"] = {
                            "approved": decisions[str(index)], "reviewed_by": approval["reviewed_by"],
                            "reviewed_at": approval["reviewed_at"], "original_verdict": original,
                        }
                        record["verdict"] = {**original, "pass": decisions[str(index)],
                                             "detail": original.get("detail", "") + "; resolved by human review"}
                document = metrics.build_run_document(records)
                harness.archive_run(records, str(directory / "history"), allow_existing=True)
                state["document"] = document
                state["document_fingerprint"] = fingerprint(document)
                state.pop("records")
                state.pop("records_fingerprint")
                state["status"] = "reporting"
                write(state_path, state)
            if fingerprint(state["document"]) != state["document_fingerprint"]:
                raise ValueError("Completed report changed; refusing delivery")
            try:
                response = reporting.send_from_environment(state["document"], card_url)
                task = response.get("task")
                if (not isinstance(task, dict) or not isinstance(task.get("id"), str)
                        or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED"):
                    raise reporting.ReportingError("Cliosight did not confirm the completed report")
            except reporting.ReportingError as exc:
                return {"status": "pending_report", "difficulty": parameters["difficulty"],
                        "message": "A2A delivery needs attention: %s. Resume to retry the same archived run." % exc,
                        "run_id": state["document"]["run_id"]}
            state["runs"].append({"target": target, "run_id": state["document"]["run_id"],
                                  "task_id": task["id"]})
            state.pop("document")
            state.pop("document_fingerprint")
            state["next_target"] += 1
            state["status"] = "ready"
            write(state_path, state)
            if state["next_target"] < len(parameters["targets"]):
                return {"status": "target_completed", "runs": state["runs"]}
        state["status"] = "completed"
        write(state_path, state)
        return {"status": "completed", "runs": state["runs"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error("Use Python 3.11+; set CLIOSIGHT_GENAI_PYTHON to the GenAI environment's Python.")
    result = advance(args.directory, json.loads(args.request.read_text(encoding="utf-8")))
    write(args.directory / "outcome.json", result)


if __name__ == "__main__":
    main()
