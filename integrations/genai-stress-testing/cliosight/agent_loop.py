"""A resumable, human-gated agent cycle for selected reviewed languages."""
import json
import os
import tempfile
from urllib.parse import urlparse

from . import adversary, agent, ai_review, harness, preflight, reference, verify_code
from .llm import role_config

REVIEWABLE_LANGUAGES = ("en", "hi", "kn", "hinglish", "kannlish")


def _configuration(allow_copilot=False):
    roles = {role: list(role_config(role)) for role in ("target", "verifier", "dispute", "adversary", "critic")}
    for role, (provider, _) in roles.items():
        allowed = ("mock", "ollama", "off") if role == "dispute" else ("mock", "ollama")
        if allow_copilot:
            allowed += ("copilot",)
        if provider not in allowed:
            raise ValueError("Agent loop requires local Ollama or mock providers unless Copilot is explicitly allowed; %s uses %s" % (role, provider))
    if any(provider == "ollama" for provider, _ in roles.values()):
        base = urlparse(os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434"))
        if base.scheme != "http" or base.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Agent loop requires a local Ollama URL")
    return roles


def _write(path, state):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix=".agent-loop-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def start(items, languages, checkpoint, allow_copilot=False, auto_review=False):
    if not isinstance(items, list) or len(items) != 1:
        raise ValueError("Agent loop requires exactly one item")
    if not languages or len(set(languages)) != len(languages) or any(lang not in REVIEWABLE_LANGUAGES for lang in languages):
        raise ValueError("Select distinct supported languages")
    item = items[0]
    if auto_review and not allow_copilot:
        raise ValueError("Automatic AI review requires explicit Copilot opt-in")
    if not adversary.reviewed_for(item, languages):
        raise ValueError("Review and approve the selected languages and shared cases before starting")
    roles = _configuration(allow_copilot)
    audit_dir = os.path.join(os.path.dirname(os.path.abspath(checkpoint)), "preflight")
    preflight.review(item["rule_text"], audit_dir)
    state = {
        "version": 1, "status": "started", "languages": list(languages),
        "roles": roles, "item": item, "allow_copilot": allow_copilot,
        "ground_answers": True, "auto_review": auto_review,
    }
    fd = os.open(checkpoint, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(state, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return advance(checkpoint, allow_copilot=allow_copilot)


def _compare(before, after):
    def keyed(records):
        result = {}
        for record in records:
            key = (record["rule_id"], record["lang"], record["kind"])
            if key in result or type(record["verdict"].get("pass")) is not bool:
                raise ValueError("Invalid or duplicate result in agent loop")
            result[key] = record["verdict"]["pass"]
        return result
    old, new = keyed(before), keyed(after)
    if not old or old.keys() != new.keys():
        raise ValueError("Baseline and mitigation results do not cover the same cases")
    def summarize(keys):
        failures = sum(not old[key] for key in keys)
        recovered = sum(not old[key] and new[key] for key in keys)
        return {
            "cases": len(keys), "baseline_failures": failures, "recovered": recovered,
            "regressed": sum(old[key] and not new[key] for key in keys),
            "after_failures": sum(not new[key] for key in keys),
            "recovery_rate": recovered / failures if failures else None,
        }
    result = summarize(list(old))
    result["by_language"] = {
        lang: summarize([key for key in old if key[1] == lang])
        for lang in sorted({key[1] for key in old})
    }
    return result


def _run(item, langs, prompt_addition=None, ground_answers=False):
    results = harness.run([item], langs=langs, prompt_addition=prompt_addition, ground_answers=ground_answers)
    for record in results:
        detail = record["verdict"].get("detail", "")
        if record["kind"] == "code" and isinstance(detail, str) and detail.startswith(verify_code.SANDBOX_INFRASTRUCTURE_ERRORS):
            raise RuntimeError("Cannot complete agent cycle: " + detail)
    return results


def advance(checkpoint, allow_copilot=False):
    with open(checkpoint, encoding="utf-8") as stream:
        state = json.load(stream)
    if state.get("version") != 1:
        raise ValueError("Unsupported agent checkpoint")
    if state.get("allow_copilot", False) is not allow_copilot:
        raise ValueError("Resume must use the same explicit Copilot opt-in as the checkpoint")
    if type(state.get("auto_review", False)) is not bool or type(state.get("ground_answers", False)) is not bool:
        raise ValueError("Invalid agent checkpoint options")
    if state.get("auto_review", False) and not allow_copilot:
        raise ValueError("Automatic AI review requires explicit Copilot opt-in")
    if state["roles"] != _configuration(allow_copilot):
        raise ValueError("Model configuration changed since the checkpoint; restore it before resuming")
    item, langs = state["item"], state["languages"]
    ground_answers = state.get("ground_answers", False)
    orchestrator = agent.Agent(items_path=checkpoint)

    if state["status"] == "started":
        state["baseline"] = _run(item, langs, ground_answers=ground_answers)
        state["status"] = "baseline_complete"
        _write(checkpoint, state)

    if state["status"] == "baseline_complete":
        if all(r["verdict"]["pass"] for r in state["baseline"]):
            state["status"] = "already_passing"
            _write(checkpoint, state)
            return state
        analysis = orchestrator.analyze_failures(item, state["baseline"])
        if not isinstance(analysis, dict) or type(analysis.get("fixable")) is not bool:
            raise ValueError("Failure analysis must contain a boolean fixable field")
        state["analysis"] = analysis
        if not analysis["fixable"]:
            state["status"] = "not_fixable"
            _write(checkpoint, state)
            return state
        focus = orchestrator.propose_adversarial_focus(item, state["baseline"], 0)
        if not isinstance(focus, dict) or not isinstance(focus.get("focus"), str) or not focus["focus"].strip():
            raise ValueError("Agent did not propose a valid test focus")
        state["focus"] = focus

        def checkpoint_draft(draft):
            state["pre_critique_draft_path"] = adversary.save_draft(draft, checkpoint)
            _write(checkpoint, state)

        contract = reference.match_reference(item["rule_text"]) if item.get("deterministic_reference") else None
        if item.get("deterministic_reference") and contract is None:
            raise ValueError("No matching deterministic reference for this item")
        candidate = adversary.generate(item, focus=focus["focus"], on_draft=checkpoint_draft,
                                       reference=contract, languages=langs)
        state["draft_path"] = adversary.save_draft(candidate, checkpoint)
        state["status"] = "pending_review"
        _write(checkpoint, state)
        if not state.get("auto_review", False):
            return state

    if state["status"] == "pending_review":
        candidates = adversary.load(state["draft_path"])
        if not isinstance(candidates, list) or len(candidates) != 1:
            raise ValueError("Expected one candidate in the reviewed draft")
        candidate = candidates[0]
        if candidate.get("rule_id") != item.get("rule_id") or candidate.get("rule_text") != item.get("rule_text"):
            raise ValueError("Candidate source rule differs from the original")
        if state.get("auto_review", False) and not adversary.reviewed_for(candidate, langs):
            candidate.setdefault("ai_reviewed_languages", {}).update(ai_review.review(candidate, langs))
            adversary.save([candidate], state["draft_path"])
        if not adversary.reviewed_for(candidate, langs):
            raise ValueError("Review and approve the selected candidate languages and shared cases before resuming")
        state["candidate"] = candidate
        state["status"] = "candidate_reviewed"
        _write(checkpoint, state)

    if state["status"] == "candidate_reviewed":
        state["candidate_baseline"] = _run(state["candidate"], langs, ground_answers=ground_answers)
        state["status"] = "candidate_baseline_complete"
        _write(checkpoint, state)

    if state["status"] == "candidate_baseline_complete":
        proposal = orchestrator.propose_fix(item, state["analysis"], state["baseline"])
        if not isinstance(proposal, dict) or not isinstance(proposal.get("prompt_addition"), str) or not proposal["prompt_addition"].strip():
            raise ValueError("Agent did not propose a valid prompt-only mitigation")
        state["proposal"] = proposal
        state["status"] = "mitigation_proposed"
        _write(checkpoint, state)

    if state["status"] == "mitigation_proposed":
        state["baseline_mitigated"] = _run(item, langs, prompt_addition=state["proposal"]["prompt_addition"], ground_answers=ground_answers)
        state["status"] = "original_retested"
        _write(checkpoint, state)

    if state["status"] == "original_retested":
        state["candidate_mitigated"] = _run(state["candidate"], langs, prompt_addition=state["proposal"]["prompt_addition"], ground_answers=ground_answers)
        state["original_comparison"] = _compare(state["baseline"], state["baseline_mitigated"])
        state["candidate_comparison"] = _compare(state["candidate_baseline"], state["candidate_mitigated"])
        state["status"] = "completed"
        _write(checkpoint, state)

    if state["status"] not in ("completed", "already_passing", "not_fixable"):
        raise ValueError("Unrecognized agent checkpoint status: %s" % state["status"])
    return state


def render(state):
    lines = ["Agent cycle: %s" % state["status"], "Languages: " + ", ".join(state["languages"])]
    if state.get("draft_path"):
        lines.append("Candidate: " + state["draft_path"])
    if state.get("proposal"):
        lines.append("Prompt-only mitigation: " + state["proposal"]["prompt_addition"])
    for key, label in (("original_comparison", "Original"), ("candidate_comparison", "Candidate")):
        if key in state:
            result = state[key]
            lines.append("%s: %d/%d failures recovered; %d regressions; %d/%d failures after mitigation."
                         % (label, result["recovered"], result["baseline_failures"], result["regressed"],
                            result["after_failures"], result["cases"]))
            for lang, summary in result["by_language"].items():
                lines.append("  %s: %d/%d recovered; %d regressions; %d/%d failures after mitigation."
                             % (lang, summary["recovered"], summary["baseline_failures"], summary["regressed"],
                                summary["after_failures"], summary["cases"]))
    lines.append("AI proposals are experimental; a single retest does not prove reliability.")
    return "\n".join(lines)
