"""Generate tests from banking PRD documents."""
import argparse
import glob
import hashlib
import json
import math
import os
import sys
from pathlib import Path

from . import LANGS, adversary, agent, agent_loop, ai_review, harness, metrics, preflight, reference, report, reporting, review_assist
from .llm import LLMError

ITEMS = "data/items.json"
RESULTS = "runs/results.json"
FIXED = "runs/results_fixed.json"
REPORT = "runs/report.md"


def cmd_generate(args):
    languages = adversary.selected_languages(getattr(args, "languages", None))
    paths = sorted(glob.glob(os.path.join(args.rules, "*.txt"))) + sorted(glob.glob(os.path.join(args.rules, "*.md")))
    if getattr(args, "rule", None):
        paths = [path for path in paths if os.path.basename(path) == args.rule]
        if not paths:
            raise ValueError("Selected rule is not a .txt or .md file in %s" % args.rules)
    if not paths:
        sys.exit("No .txt or .md rules in %s" % args.rules)
    audit_dir = os.path.join(os.path.dirname(os.path.abspath(args.items)), "preflight")
    rules = [(p, preflight.review_file(p, audit_dir)) for p in paths]
    items = []
    for p, rule_text in rules:
        print("Generating tests for %s ..." % p)
        contract = None
        if getattr(args, "reference", False):
            contract = reference.match_reference(rule_text)
            if contract is None:
                raise ValueError("No verified deterministic reference contract matches %s" % p)
        def checkpoint(draft):
            path = adversary.save_draft(draft, args.items)
            print("Unreviewed draft saved to %s before critique." % path)
        item = {"rule_id": os.path.splitext(os.path.basename(p))[0], "rule_text": rule_text}
        if getattr(args, "rule_difficulty", None) is not None:
            item["rule_difficulty"] = args.rule_difficulty
        items.append(adversary.generate(item, on_draft=checkpoint, reference=contract, languages=languages))
    adversary.save(items, args.items)
    print("Wrote %s. Review the selected translations and tests before approval." % args.items)


def cmd_review(args):
    items = adversary.load(args.items)
    languages = getattr(args, "languages", None)
    if languages is not None and len(set(languages)) != len(languages):
        raise ValueError("Select distinct languages")
    selected = languages if languages is not None else list(LANGS)
    if getattr(args, "ai", False) and args.approve:
        raise ValueError("Choose either human approval or AI review")
    if getattr(args, "ai", False):
        approvals = [ai_review.review(item, selected) for item in items]
        for item, approval in zip(items, approvals):
            item.setdefault("ai_reviewed_languages", {}).update(approval)
        adversary.save(items, args.items)
        print("AI-reviewed %d item(s) for %s with %s; this is not human approval."
              % (len(items), ", ".join(selected), ai_review.MODEL))
    elif args.approve:
        for item in items:
            for group in ("questions", "tasks"):
                missing = adversary.missing_prompts(item, group, selected)
                if missing:
                    raise ValueError(
                        "Item %r is missing %s for %s; add the translations before approval."
                        % (item["rule_id"], group, ", ".join(missing))
                    )
    for item in items:
        print("== %s ==" % item["rule_id"])
        print("Source rule:\n%s" % item["rule_text"])
        print("facts:", *item["facts"], sep="\n  - ")
        for lang in selected:
            print("[%s] Q: %s\n     T: %s" % (lang, item["questions"].get(lang, "(missing)"), item["tasks"].get(lang, "(missing)")))
        print("function:", item["function_name"])
        print("tests:", json.dumps(item["tests"], ensure_ascii=False, indent=2))
    if args.approve:
        for item in items:
            if languages is None:
                item["reviewed"] = True
            else:
                approvals = item.get("reviewed_languages")
                if not isinstance(approvals, dict):
                    approvals = {}
                for lang in selected:
                    approvals[lang] = adversary.review_fingerprint(item, lang)
                item["reviewed_languages"] = approvals
        adversary.save(items, args.items)
        print("Approved %d item(s) for %s." % (len(items), ", ".join(selected)))


def cmd_review_assist(args):
    if os.path.lexists(args.output):
        raise ValueError("Review output already exists: %s" % args.output)
    result = review_assist.build(adversary.load(args.items), simulate=args.simulate)
    review_assist.save(result, args.output)
    print("Wrote %s. This is not an approval and does not change the items." % args.output)


def cmd_run(args):
    items = adversary.load(args.items)
    records = harness.run(items, langs=getattr(args, "languages", None), temperature=args.temperature, seed=args.seed,
                          ground_answers=not getattr(args, "blind_answers", False),
                          review_policy=getattr(args, "review_policy", "either"),
                          review_policies=getattr(args, "review_policies", None))
    archive = harness.save_run(records, args.results)
    print("Wrote %s" % args.results)
    print("Archived completed run to %s" % archive)


def cmd_run_late_fee_reference(args):
    if args.confirm_task_contract is not True:
        raise ValueError("Confirm the reviewed task contract before running reference cases")
    if not isinstance(args.languages, list) or not args.languages or any(
        not isinstance(lang, str) or lang not in LANGS for lang in args.languages
    ) or len(set(args.languages)) != len(args.languages):
        raise ValueError("Select one or more distinct supported reference languages")
    ref_contract, source = reference.load_late_fee_reference()
    tests = ref_contract["tests"]

    matches = [item for item in adversary.load(args.items) if item.get("rule_id") == "late_fee_calculator"]
    if len(matches) != 1:
        raise ValueError("Items must contain exactly one late_fee_calculator item")
    item = matches[0]
    if item.get("reviewed") is not True:
        raise ValueError("Late-fee item must be reviewed before running reference cases")
    if item.get("rule_text") != source.decode("utf-8"):
        raise ValueError("Late-fee item does not match the reference source")
    if item.get("function_name") != ref_contract["function_name"]:
        raise ValueError("Late-fee task must use calculate_late_fee(balance, payment_missed)")
    tasks = item.get("tasks")
    if not isinstance(tasks, dict) or any(
        not isinstance(tasks.get(lang), str) or ref_contract["function_name"] not in tasks[lang]
        for lang in args.languages
    ):
        raise ValueError("A selected language task is missing or does not name calculate_late_fee")
    if os.path.lexists(args.output):
        raise ValueError("Reference output already exists: %s" % args.output)
    if not os.path.isdir(os.path.dirname(os.path.abspath(args.output))):
        raise ValueError("Reference output directory does not exist")

    reference_item = dict(item, tests=tests, require_int_return=True)
    records = harness.run(
        [reference_item], kinds=("code",), langs=args.languages, temperature=args.temperature, seed=args.seed
    )
    with open(args.output, "x", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    print("Wrote reference-code results to %s; the reviewed item was not changed." % args.output)


def cmd_fix(args):
    items = adversary.load(args.items)
    before = harness.load(args.results)
    failed = {(r["rule_id"], r["lang"], r["kind"]) for r in before if not r["verdict"]["pass"]}
    if not failed:
        print("Nothing to fix.")
        return
    languages = [lang for lang in LANGS if any(key[1] == lang for key in failed)]
    after = harness.run(items, fix=True, only=failed, langs=languages, temperature=args.temperature, seed=args.seed,
                        review_policy=getattr(args, "review_policy", "either"),
                        review_policies=getattr(args, "review_policies", None))
    harness.save(after, args.fixed)
    recovered = sum(r["verdict"]["pass"] for r in after)
    print("Recovered %d of %d failing cases with the source rule supplied." % (recovered, len(after)))


def cmd_report(args):
    records = harness.load(args.results)
    fixed = harness.load(args.fixed) if os.path.exists(args.fixed) else None
    text = report.render(records, fixed)
    os.makedirs(os.path.dirname(args.report) or ".", exist_ok=True)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(text)
    print(text)


def cmd_ui(args):
    from .web import serve
    serve(args.host, args.port, open_browser=args.open)


def cmd_agent_run(args):
    items = adversary.load(args.items)
    for item in items:
        if not adversary.reviewed_for(item, LANGS):
            raise RuntimeError("Item %r not reviewed; run `review --approve` first." % item["rule_id"])
    audit_dir = os.path.join(os.path.dirname(os.path.abspath(args.items)), "preflight")
    for item in items:
        preflight.review(item["rule_text"], audit_dir)
    orchestrator = agent.Agent(max_iterations_per_rule=4, items_path=args.items)
    trace = orchestrator.run(items)
    text = agent.render_agent_report(trace)
    os.makedirs(os.path.dirname(args.report) or ".", exist_ok=True)
    with open(args.report, "w", encoding="utf-8") as f:
        f.write(text)
    print(text)


def cmd_agent_loop(args):
    if args.resume:
        state = agent_loop.advance(args.checkpoint, allow_copilot=args.allow_copilot)
    else:
        state = agent_loop.start(adversary.load(args.items), args.languages, args.checkpoint,
                                 allow_copilot=args.allow_copilot, auto_review=getattr(args, "auto_review", False))
    print(agent_loop.render(state))
    if state["status"] == "pending_review":
        print("Review and approve the selected languages in the candidate, then resume with --resume.")


def cmd_report_send(args):
    payload = reporting.load_payload(args.payload)
    result = reporting.send_from_environment(payload, args.agent_card_url)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_report_metrics(args):
    documents = metrics.build_documents(harness.load(args.results), include_details=args.include_details)
    if args.index is None:
        print(json.dumps(documents, ensure_ascii=False, indent=2))
        return
    if args.index < 0 or args.index >= len(documents):
        raise ValueError("Metrics index must be between 0 and %d" % (len(documents) - 1))
    print(json.dumps(documents[args.index], ensure_ascii=False, indent=2))


def cmd_report_run(args):
    document = metrics.build_run_document(harness.load(args.results))
    result = reporting.send_from_environment(document)
    task = result.get("task")
    if not isinstance(task, dict) or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED":
        raise reporting.ReportingError("Cliosight did not confirm the completed report")
    print("Saved run report to Cliosight: %s" % task["id"])


def main(argv=None):
    p = argparse.ArgumentParser(prog="cliosight", description=__doc__)
    p.add_argument("--items", default=ITEMS)
    p.add_argument("--results", default=RESULTS)
    p.add_argument("--fixed", default=FIXED)
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="adversary: build multilingual questions, tasks and tests from rules")
    g.add_argument("--rules", default="rules")
    g.add_argument("--rule", help="generate from one named file within --rules")
    g.add_argument("--languages", nargs="+", choices=list(LANGS),
                   help="generate only these languages (default: all)")
    g.add_argument(
        "--reference",
        action="store_true",
        help="use a verified deterministic reference contract for facts/tests and generate only multilingual prompts",
    )
    g.set_defaults(fn=cmd_generate)

    r = sub.add_parser("review", help="print generated items; --approve marks them reviewed")
    r.add_argument("--approve", action="store_true")
    r.add_argument("--ai", action="store_true", help="use cloud AI review instead of human approval")
    r.add_argument("--languages", nargs="+", choices=list(LANGS),
                   help="review only these languages and the shared source, facts, and tests")
    r.set_defaults(fn=cmd_review)

    aid = sub.add_parser("review-assist", help="create a non-approving multilingual review aid")
    aid.add_argument("--output", required=True, help="new private JSON file; existing files are not overwritten")
    aid.add_argument("--simulate", action="store_true", help="skip models and clearly label the report simulated")
    aid.set_defaults(fn=cmd_review_assist)

    for name, fn, help_ in (("run", cmd_run, "run harness + verifiers against the target"), ("fix", cmd_fix, "re-run failures with the source rule supplied")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("--temperature", type=float, default=0.0)
        s.add_argument("--seed", type=int, default=0)
        s.add_argument("--review-policy", choices=adversary.REVIEW_POLICIES, default="either",
                       help="require human, AI, or either review for each selected language")
        if name == "run":
            s.add_argument("--languages", nargs="+", choices=list(LANGS), help="run only selected reviewed languages")
            s.add_argument("--blind-answers", action="store_true", help="omit the source rule from baseline answer tasks")
        s.set_defaults(fn=fn)

    reference = sub.add_parser(
        "run-late-fee-reference", help="run reviewed late-fee code tasks against the separate reference cases"
    )
    reference.add_argument("--output", required=True, help="new results file; existing files are not overwritten")
    reference.add_argument("--languages", nargs="+", choices=list(LANGS), default=list(LANGS))
    reference.add_argument("--temperature", type=float, default=0.0)
    reference.add_argument("--seed", type=int, default=0)
    reference.add_argument(
        "--confirm-task-contract", action="store_true", required=True,
        help="confirm each selected reviewed task asks for calculate_late_fee(balance, payment_missed) in that order",
    )
    reference.set_defaults(fn=cmd_run_late_fee_reference)

    rep = sub.add_parser("report", help="write and print the failure report")
    rep.add_argument("--report", default=REPORT)
    rep.set_defaults(fn=cmd_report)

    agent = sub.add_parser(
        "agent-run",
        help="experimental baseline analysis; save unreviewed candidates for failing rules",
    )
    agent.add_argument("--report", default="runs/agent_report.md")
    agent.set_defaults(fn=cmd_agent_run)

    loop = sub.add_parser("agent-loop", help="run or resume one human-gated prompt-mitigation cycle")
    loop.add_argument("--checkpoint", required=True, help="private checkpoint file; parent directory must exist")
    loop.add_argument("--resume", action="store_true", help="resume an existing checkpoint after review")
    loop.add_argument("--allow-copilot", action="store_true", help="allow Copilot cloud roles and their credit usage, including on resume")
    loop.add_argument("--auto-review", action="store_true", help="automatically AI-review candidates using Copilot")
    loop.add_argument("--languages", nargs="+", choices=list(agent_loop.REVIEWABLE_LANGUAGES),
                      default=["en", "hi", "hinglish"], help="languages to run when starting")
    loop.set_defaults(fn=cmd_agent_loop)

    ui = sub.add_parser("ui", help="local web UI with adversary and verifier model choices")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--open", action="store_true", help="open a browser tab")
    ui.set_defaults(fn=cmd_ui)

    report_send = sub.add_parser(
        "report-send",
        help="submit validated completed-run metrics to the local Cliosight A2A agent",
    )
    report_send.add_argument("--payload", required=True, help="path to a completed metrics JSON document")
    report_send.add_argument(
        "--agent-card-url",
        default=os.environ.get("CLIOSIGHT_A2A_AGENT_CARD_URL"),
        help="loopback Agent Card URL (or CLIOSIGHT_A2A_AGENT_CARD_URL)",
    )
    report_send.set_defaults(fn=cmd_report_send)

    report_metrics = sub.add_parser(
        "report-metrics", help="build one aggregate-only report document from a completed run"
    )
    report_metrics.add_argument("--index", type=int, help="output only this zero-based workload group")
    report_metrics.add_argument("--include-details", action="store_true", help="include private run records, rules and cases")
    report_metrics.set_defaults(fn=cmd_report_metrics)
    report_run = sub.add_parser("report-run", help="send a saved complete run to Cliosight")
    report_run.set_defaults(fn=cmd_report_run)

    args = p.parse_args(argv)
    try:
        args.fn(args)
    except (LLMError, RuntimeError, ValueError) as e:
        sys.exit("error: %s" % e)


if __name__ == "__main__":
    main()
