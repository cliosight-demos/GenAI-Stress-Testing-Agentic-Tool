"""Run one local target against the saved, reviewed daily Easy cases."""

import argparse
import json
import os
from pathlib import Path

from . import adversary, llm, sdk, verify_code


CASES = (
    ("en", "items-en-hi.json"),
    ("hi", "items-en-hi.json"),
    ("hinglish", "items-hinglish-kn.json"),
    ("kn", "items-hinglish-kn.json"),
    ("kannlish", "items-kannlish.json"),
)


def run(model, directory, review_policy="either"):
    directory = Path(directory)
    cases = Path(__file__).resolve().parent.parent / "runs" / "daily-easy"
    rule = (Path(__file__).resolve().parent.parent / "rules" / "presets" / "easy_fee.md").read_text(
        encoding="utf-8"
    )
    plans = []
    for language, filename in CASES:
        path = cases / filename
        if not path.is_file():
            raise ValueError(f"{language} case is missing; review it before running")
        items = sdk.load_items(str(path))
        if (len(items) != 1 or items[0]["rule_text"] != rule
                or not adversary.reviewed_for(items[0], [language], review_policy)):
            raise ValueError(f"{language} case is missing, changed, or not reviewed")
        items[0]["rule_difficulty"] = "easy"
        plans.append((language, items))

    verifier = "qwen3.5:9b" if model == "phi4:latest" else "phi4:latest"
    for role, name in (("TARGET", model), ("VERIFIER", verifier),
                       ("ADVERSARY", "qwen3.5:9b"), ("CRITIC", "qwen3:8b")):
        os.environ[role + "_PROVIDER"] = "ollama"
        os.environ[role + "_MODEL"] = name
    os.environ["DISPUTE_PROVIDER"] = "off"
    os.environ["CLIOSIGHT_AUTO_REPORT"] = "0"
    os.environ["OLLAMA_BASE_URL"] = "http://127.0.0.1:11434"
    rows = []
    for language, items in plans:
        checkpoint = directory / f"{language}-checkpoint.json"
        error = None
        try:
            records = sdk.run(items, langs=[language], ground_answers=True, checkpoint_path=checkpoint)
        except (llm.LLMError, OSError, RuntimeError, ValueError) as exc:
            error = f"{type(exc).__name__}: {exc}"
            print(f"{model} {language}: incomplete: {error}", flush=True)
            records = sdk.load_run(str(checkpoint)).get("records", []) if checkpoint.exists() else []
        by_kind = {record["kind"]: record for record in records}
        item = items[0]
        human_approvals = item.get("reviewed_languages", {})
        human = item.get("reviewed") is True or (
            isinstance(human_approvals, dict) and language in human_approvals
            and human_approvals[language] == adversary.review_fingerprint(item, language)
        )
        reviewer = "human" if human and review_policy != "ai" else item["ai_reviewed_languages"][language]["reviewer"]
        for kind in ("answer", "code"):
            record = by_kind.get(kind)
            infrastructure_error = (
                record and kind == "code" and any(
                    record["verdict"].get("detail", "").startswith(prefix)
                    for prefix in verify_code.SANDBOX_INFRASTRUCTURE_ERRORS
                )
            )
            complete = record is not None and not infrastructure_error
            rows.append({
                "model": model,
                "language": language,
                "kind": kind,
                "status": "completed" if complete else "incomplete",
                "passed": record["verdict"]["pass"] if complete else None,
                "error": record["verdict"]["detail"] if infrastructure_error else (
                    error or "No verified response" if not complete else ""
                ),
                "verifier": verifier if kind == "answer" else "sandboxed code checks",
                "case_fingerprint": record["case_fingerprint"] if record else "",
                "run_id": record["run_id"] if record else "",
                "completed_at": record["completed_at"] if record else "",
                "latency_ms": record["latency_ms"] if record else None,
                "case_review": reviewer,
                "integer_check": item.get("require_int_return", False) if kind == "code" else None,
            })
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--review-policy", choices=adversary.REVIEW_POLICIES, default="either")
    args = parser.parse_args()
    directory = Path(args.directory)
    llm.PROVIDERS.pop("copilot", None)
    rows = run(args.model, directory, args.review_policy)
    output = directory / "responses.json"
    with output.open("x", encoding="utf-8") as stream:
        json.dump(rows, stream, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
