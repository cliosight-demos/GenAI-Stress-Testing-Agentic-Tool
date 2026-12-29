import hashlib
import json
import os
import uuid

from . import LANGS
from .llm import complete, parse_json, role_config
from .reference import validate_reference_contract
from .verify_answer import numbers

PROMPT = """You are a test author for a multilingual GenAI stress-testing tool.
From the SOURCE RULE below produce one JSON object with exactly these keys:

"facts": 3-6 short strings, each one atomic fact an accurate explanation must contain (numbers and thresholds exact).
"function_name": snake_case name of a pure Python function implementing the rule.
"tests": 8-12 objects {{"args": [...], "expected": ...}} for that function. Include every boundary value on both sides. Expected values must follow the rule exactly.
"questions": object with exactly these language keys: {keys}. Each is a question asking the model to explain what the rule says about the main scenario, written naturally in {langs}. Keep all numbers unchanged.
"tasks": object with exactly these language keys: {keys}. Each asks for a Python function named `function_name` implementing the rule, written naturally in the same language. State the parameter order and return type. Do not reveal the tests. Keep numbers unchanged and write code identifiers in Latin script.

All selected versions must mean exactly the same thing. Return only JSON.

SOURCE RULE:
{rule}
"""

CRITIQUE_PROMPT = """You are the second-stage critic for a multilingual GenAI stress test.
Compare the DRAFT to the SOURCE RULE. Fix only defects: wrong or invented thresholds, inclusive/exclusive mistakes, AND/OR mistakes, missing boundaries, and translations that do not mean the same thing.
Do not invent a clearer rule. Do not add numbers that are not in the source rule. Keep exactly the selected languages: {keys}. Keep code identifiers in Latin script.

Return only JSON with the same keys as the draft plus "notes": a list of short strings describing each correction. If the draft is faithful, return it unchanged and use an empty notes list.

SOURCE RULE:
{rule}

DRAFT_JSON:
{draft}
END_DRAFT
"""

SUITE_KEYS = ("facts", "function_name", "tests", "questions", "tasks")
LANGUAGE_KEYS = ("questions", "tasks")

LANGUAGE_PROMPT = """You write multilingual user prompts for a GenAI business-rule stress test.
Deterministic Python owns the test cases and arithmetic. Do NOT write Python code or function implementations.
Produce one JSON object with exactly two keys: "questions" and "tasks".

"questions": object with exactly these language keys: {keys}. Each is a natural question in {langs} asking the model to explain {task_subject}. Do not give away the answer in the question. Keep all numbers unchanged.
"tasks": object with exactly these language keys: {keys}. Each is a natural coding instruction (NOT Python code, never include `def `) in the same language asking the model to write one pure Python function `{signature}` returning {output_description}. Express the verified rules and their inclusive or exclusive boundaries in words in that language, rather than only mathematical symbols. Explicitly include `{function_name}` and the parameter order ({arguments}) in Latin script. Keep numbers unchanged.

Language rules:
{language_rules}

Return only JSON.

VERIFIED RULE FACTS:
{facts}

ADDITIONAL CODING-TASK REQUIREMENTS:
{task_requirements}

FULL SOURCE RULE (include every applicable requirement in the coding tasks):
{rule}
"""

LANGUAGE_CRITIQUE_PROMPT = """You are the multilingual language critic for a GenAI business-rule stress test.
Deterministic Python owns the test cases and arithmetic. Review ONLY "questions" and "tasks".
Fix only defects:
- translations that do not mean the same thing across the selected languages: {keys}
- questions that state the answer instead of asking a question
- tasks that contain Python code (`def `) instead of instructions
- missing `{function_name}` or wrong parameter order ({arguments}) in any task
- wrong or invented numbers not present in the verified rule facts
- duplicate text across different languages, or an incorrect writing system

Return only JSON with keys "questions", "tasks", and "notes" (list of short strings describing each correction, or empty list if faithful).

VERIFIED RULE FACTS:
{facts}

ADDITIONAL CODING-TASK REQUIREMENTS:
{task_requirements}

FULL SOURCE RULE (check every applicable requirement):
{rule}

DRAFT_JSON:
{draft}
END_DRAFT
"""


def selected_languages(languages=None):
    if languages is None:
        return list(LANGS)
    if (not isinstance(languages, (list, tuple)) or not languages
            or any(not isinstance(lang, str) or lang not in LANGS for lang in languages)
            or len(set(languages)) != len(languages)):
        raise ValueError("Select one or more distinct supported languages")
    return list(languages)


def missing_prompts(item, group, langs):
    prompts = item.get(group)
    if not isinstance(prompts, dict):
        return list(langs)
    return [lang for lang in langs if not isinstance(prompts.get(lang), str) or not prompts[lang].strip()]


def review_fingerprint(item, lang):
    fields = {
        key: item.get(key)
        for key in ("rule_id", "rule_text", "facts", "function_name", "arguments", "tests", "require_int_return")
    }
    fields["language"] = lang
    fields["question"] = item["questions"][lang]
    fields["task"] = item["tasks"][lang]
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


REVIEW_POLICIES = ("either", "human", "ai")


def review_policy_map(langs, policy="either", policies=None):
    if policy not in REVIEW_POLICIES:
        raise ValueError("Unknown review policy")
    if policies is None:
        return {lang: policy for lang in langs}
    if (not isinstance(policies, dict)
            or any(lang not in LANGS or value not in REVIEW_POLICIES
                   for lang, value in policies.items())):
        raise ValueError("Invalid language review policies")
    missing = set(langs) - set(policies)
    if missing:
        raise ValueError("Missing review policy for: " + ", ".join(sorted(missing)))
    return {lang: policies[lang] for lang in langs}


def reviewed_for(item, langs, policy="either"):
    if policy not in REVIEW_POLICIES:
        raise ValueError("Unknown review policy")
    if policy == "either" and item.get("reviewed") is True:
        return True
    approvals = item.get("reviewed_languages")
    ai_approvals = item.get("ai_reviewed_languages")
    for lang in langs:
        if missing_prompts(item, "questions", [lang]) or missing_prompts(item, "tasks", [lang]):
            return False
        fingerprint = review_fingerprint(item, lang)
        human = isinstance(approvals, dict) and approvals.get(lang) == fingerprint
        ai = isinstance(ai_approvals, dict) and isinstance(ai_approvals.get(lang), dict) and (
            ai_approvals[lang].get("fingerprint") == fingerprint
        )
        if policy == "ai" and ai:
            reviewer = ai_approvals[lang].get("reviewer")
            ai = isinstance(reviewer, str) and bool(reviewer.strip())
        if not (human if policy == "human" else ai if policy == "ai" else human or ai):
            return False
    return True


def suite_numbers(data):
    blobs = []
    for fact in data.get("facts") or []:
        blobs.append(str(fact))
    for group in ("questions", "tasks"):
        value = data.get(group) or {}
        if isinstance(value, dict):
            blobs.extend(str(item) for item in value.values())
    for test in data.get("tests") or []:
        if isinstance(test, dict):
            blobs.append(json.dumps(test.get("args")))
            blobs.append(str(test.get("expected")))
    found = set()
    for blob in blobs:
        found |= numbers(blob)
    return found


def validate_suite(data, rule_text, languages=None):
    """Return an error string, or None when the suite is safe to keep."""
    languages = selected_languages(languages)
    if not isinstance(data, dict):
        return "Critique was not an object"
    for key in SUITE_KEYS:
        if key not in data:
            return "Critique missing %s" % key
    if (
        not isinstance(data["facts"], list)
        or not 3 <= len(data["facts"]) <= 6
        or any(not isinstance(fact, str) or not fact.strip() for fact in data["facts"])
    ):
        return "Critique facts must contain 3-6 non-empty strings"
    if not isinstance(data["function_name"], str) or not data["function_name"].strip():
        return "Critique function_name must be a string"
    if not isinstance(data["tests"], list) or not 8 <= len(data["tests"]) <= 12:
        return "Critique tests must contain 8-12 cases"
    seen_args = set()
    for test in data["tests"]:
        if not isinstance(test, dict) or set(test) != {"args", "expected"}:
            return "Critique test missing args or expected"
        if not isinstance(test["args"], list):
            return "Critique test args must be a list"
        try:
            key = json.dumps(test["args"], sort_keys=True, allow_nan=False)
        except (TypeError, ValueError):
            return "Critique test args must contain valid JSON values"
        if key in seen_args:
            return "Critique contains duplicate test arguments"
        seen_args.add(key)
    for group in ("questions", "tasks"):
        if not isinstance(data[group], dict):
            return "Critique %s must be an object" % group
        missing = missing_prompts(data, group, languages)
        if missing:
            return "Critique missing %s languages: %s" % (group, ", ".join(missing))
    stray = sorted(suite_numbers(suite_fields(data, languages)) - numbers(rule_text))
    if stray:
        return "Critique introduced numbers that are not in the source rule: " + ", ".join(stray)
    return None


def language_numbers(data):
    blobs = []
    for group in LANGUAGE_KEYS:
        value = data.get(group) or {}
        if isinstance(value, dict):
            blobs.extend(str(item) for item in value.values())
    found = set()
    for blob in blobs:
        found |= numbers(blob)
    return found


def validate_language_prompts(data, rule_text, function_name, languages=None):
    """Return an error string, or None when multilingual questions/tasks are safe to keep."""
    languages = selected_languages(languages)
    if not isinstance(data, dict):
        return "Critique was not an object"
    for group in LANGUAGE_KEYS:
        if group not in data:
            return "Critique missing %s" % group
        if not isinstance(data[group], dict):
            return "Critique %s must be an object" % group
        missing = missing_prompts(data, group, languages)
        if missing:
            return "Critique missing %s languages: %s" % (group, ", ".join(missing))
    missing_fn = [lang for lang in languages if function_name not in data["tasks"][lang]]
    if missing_fn:
        return "Critique tasks missing function name %s in: %s" % (function_name, ", ".join(missing_fn))
    leaked_code = [lang for lang in languages if "def " in data["tasks"][lang]]
    if leaked_code:
        return "Critique tasks contain Python implementation (`def `) instead of instructions in: %s" % ", ".join(leaked_code)
    for group in LANGUAGE_KEYS:
        normalized = [data[group][lang].strip().lower() for lang in languages]
        if len(set(normalized)) != len(languages):
            return "Critique %s contains identical prompts across different languages" % group
    stray = sorted(language_numbers(language_fields(data, languages)) - numbers(rule_text))
    if stray:
        return "Critique introduced numbers that are not in the source rule: " + ", ".join(stray)
    return None


def language_fields(data, languages=None):
    languages = selected_languages(languages)
    return {key: {lang: data[key][lang] for lang in languages} for key in LANGUAGE_KEYS}


def apply_language_critique(draft, critique, rule_text, function_name, languages=None):
    """Accept a language critique only when translations stay faithful to the rule and function contract."""
    notes = critique.get("notes") if isinstance(critique, dict) else []
    if not isinstance(notes, list):
        notes = [str(notes)]
    notes = [str(note) for note in notes][:12]
    reason = validate_language_prompts(critique, rule_text, function_name, languages)
    if reason:
        return language_fields(draft, languages), {"accepted": False, "reason": reason, "notes": notes}
    return language_fields(critique, languages), {"accepted": True, "reason": "", "notes": notes}


def suite_fields(data, languages=None):
    fields = {key: data[key] for key in SUITE_KEYS}
    fields.update(language_fields(data, languages))
    return fields


def apply_critique(draft, critique, rule_text, languages=None):
    """Accept a critique only when it stays faithful to the source rule. Otherwise keep the draft."""
    notes = critique.get("notes") if isinstance(critique, dict) else []
    if not isinstance(notes, list):
        notes = [str(notes)]
    notes = [str(note) for note in notes][:12]
    reason = validate_suite(critique, rule_text, languages)
    if reason:
        return suite_fields(draft, languages), {"accepted": False, "reason": reason, "notes": notes}
    return suite_fields(critique, languages), {"accepted": True, "reason": "", "notes": notes}


def save_draft(item, items_path):
    directory = os.path.join(os.path.dirname(os.path.abspath(items_path)), "drafts")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, "draft-" + uuid.uuid4().hex + ".json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump([item], f, ensure_ascii=False, indent=2)
    return path


def generate(rule_path_or_item, focus=None, on_draft=None, reference=None, languages=None):
    """Generate tests from a file path or an already-loaded item. Focus can propose specific blind spots.

    When reference is provided, deterministic Python owns facts, function_name, arguments, and tests,
    while the drafter and critic only handle multilingual questions and tasks.
    """
    languages = selected_languages(languages)
    if isinstance(rule_path_or_item, str):
        with open(rule_path_or_item, encoding="utf-8") as f:
            rule = f.read()
        rule_id = os.path.splitext(os.path.basename(rule_path_or_item))[0]
        difficulty = None
    else:
        rule = rule_path_or_item["rule_text"]
        rule_id = rule_path_or_item["rule_id"]
        difficulty = rule_path_or_item.get("rule_difficulty")
    if difficulty is not None and difficulty not in ("easy", "medium", "hard", "custom"):
        raise ValueError("Invalid rule difficulty")

    def preserve_difficulty(item):
        if difficulty is not None:
            item["rule_difficulty"] = difficulty
        return item

    langs = ", ".join("%s=%s" % (lang, LANGS[lang]) for lang in languages)
    keys = ", ".join(languages)
    if reference is not None:
        contract = validate_reference_contract(reference)
        function_name = contract["function_name"]
        arguments = ", ".join(contract["arguments"])
        signature = "%s(%s)" % (function_name, arguments)
        facts_text = "\n".join("- " + fact for fact in contract["facts"])
        requirements = contract.get("task_requirements", [])
        if not isinstance(requirements, list) or any(
            not isinstance(requirement, str) or not requirement.strip()
            for requirement in requirements
        ):
            raise ValueError("Reference task_requirements must be a list of non-empty strings")
        requirements_text = "\n".join("- " + requirement for requirement in requirements) or "(none)"
        prompt = LANGUAGE_PROMPT.format(
            langs=langs,
            keys=keys,
            language_rules="\n".join("- %s: %s" % (lang, LANGS[lang]) for lang in languages),
            signature=signature,
            function_name=function_name,
            arguments=arguments,
            task_subject=contract.get("task_subject", "every late-fee bracket and boundary from the rule"),
            output_description=contract.get("output_description", "an integer rupee fee"),
            facts=facts_text,
            task_requirements=requirements_text,
            rule=rule,
        )
        if focus:
            prompt += "\n\nFOCUS: Emphasize this scenario without changing the rule or signature: %s" % focus
        draft = parse_json(complete("adversary", prompt, temperature=0.2, json_mode=True))
        draft_error = validate_language_prompts(draft, rule, function_name, languages)
        if draft_error:
            raise ValueError("Adversary language output invalid: %s" % draft_error)
        locked = {
            "facts": list(contract["facts"]),
            "function_name": function_name,
            "arguments": list(contract["arguments"]),
            "tests": list(contract["tests"]),
        }
        if "require_int_return" in contract:
            if type(contract["require_int_return"]) is not bool:
                raise ValueError("Reference require_int_return must be a boolean")
            locked["require_int_return"] = contract["require_int_return"]
        if on_draft is not None:
            on_draft(
                preserve_difficulty(dict(
                    locked,
                    **language_fields(draft, languages),
                    rule_id=rule_id,
                    rule_text=rule,
                    reviewed=False,
                    deterministic_reference=True,
                    critique={"status": "pending"},
                ))
            )
        critique_prompt = LANGUAGE_CRITIQUE_PROMPT.format(
            facts=facts_text,
            keys=keys,
            task_requirements=requirements_text,
            function_name=function_name,
            arguments=arguments,
            draft=json.dumps(language_fields(draft, languages), ensure_ascii=False),
            rule=rule,
        )
        if focus:
            critique_prompt += "\n\nFOCUS: Check this scenario without widening the rule: %s" % focus
        critique = parse_json(complete("critic", critique_prompt, temperature=0.0, json_mode=True))
        lang_out, meta = apply_language_critique(draft, critique, rule, function_name, languages)
        provider, model = role_config("critic")
        meta["critic"] = "%s:%s" % (provider, model)
        print(
            "Critique %s (%s)%s"
            % ("accepted" if meta["accepted"] else "rejected", meta["critic"], ": " + meta["reason"] if meta["reason"] else "")
        )
        return preserve_difficulty(dict(
            locked,
            **lang_out,
            rule_id=rule_id,
            rule_text=rule,
            reviewed=False,
            deterministic_reference=True,
            critique=meta,
        ))

    prompt = PROMPT.format(rule=rule, langs=langs, keys=keys)
    if focus:
        prompt += f"\n\nFOCUS: Generate tests that specifically check: {focus}"
    draft = parse_json(complete("adversary", prompt, temperature=0.2, json_mode=True))
    for key in SUITE_KEYS:
        if key not in draft:
            raise ValueError("Adversary output missing %r" % key)
    for group in ("questions", "tasks"):
        missing = missing_prompts(draft, group, languages)
        if missing:
            raise ValueError("Adversary output missing %s languages: %s" % (group, missing))
    if on_draft is not None:
        on_draft(preserve_difficulty(dict(suite_fields(draft, languages), rule_id=rule_id, rule_text=rule,
                                          reviewed=False, critique={"status": "pending"})))
    critique_prompt = CRITIQUE_PROMPT.format(rule=rule, keys=keys,
                                             draft=json.dumps(suite_fields(draft, languages), ensure_ascii=False))
    if focus:
        critique_prompt += "\n\nFOCUS: Check this blind spot and do not widen it into a new rule: %s" % focus
    critique = parse_json(complete("critic", critique_prompt, temperature=0.0, json_mode=True))
    fields, meta = apply_critique(draft, critique, rule, languages)
    provider, model = role_config("critic")
    meta["critic"] = "%s:%s" % (provider, model)
    print(
        "Critique %s (%s)%s"
        % ("accepted" if meta["accepted"] else "rejected", meta["critic"], ": " + meta["reason"] if meta["reason"] else "")
    )
    fields.update(
        {
            "rule_id": rule_id,
            "rule_text": rule,
            "reviewed": False,
            "critique": meta,
        }
    )
    return preserve_difficulty(fields)


def save(items, path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
