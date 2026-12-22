"""Experimental baseline analyzer that saves unreviewed candidates for failing rules."""
import json

from . import LANGS, adversary, harness, reference, verify_code
from .llm import complete, parse_json


class Agent:
    def __init__(self, max_iterations_per_rule=4, items_path="data/items.json"):
        self.max_iterations = max_iterations_per_rule
        self.items_path = items_path
        self.trace = []

    def analyze_failures(self, item, results):
        """Use the configured verifier model to analyze failure patterns."""
        if all(r["verdict"]["pass"] for r in results):
            return {"pattern": "none", "fixable": False}

        failures = [r for r in results if not r["verdict"]["pass"]]
        lang_summary = {}
        for f in failures:
            if f["lang"] not in lang_summary:
                lang_summary[f["lang"]] = []
            lang_summary[f["lang"]].append(
                {"kind": f["kind"], "failed_test": (f["verdict"].get("failed_tests") or [{}])[0], "detail": f["verdict"]["detail"]}
            )

        prompt = f"""Analyze these test failures for the rule: {item['rule_id']}

Failures by language:
{json.dumps(lang_summary, indent=2)}

The rule requires these facts: {json.dumps(item['facts'])}
The function is: {item['function_name']}
Test cases: {json.dumps(item['tests'][:3])} (sample)

Identify:
1. The root cause: boundary confusion, language-specific parsing, type mismatch, etc.
2. Whether it's fixable with grounding or if it's a model limitation.
3. A one-line hypothesis about what's failing.

Return JSON: {{"root_cause": "...", "fixable": true|false, "hypothesis": "...", "affected_langs": [...]}}
"""
        return parse_json(complete("verifier", prompt, temperature=0.0, json_mode=True))

    def propose_adversarial_focus(self, item, prior_results, iteration):
        """Use the configured verifier model to focus a candidate test."""
        prompt = f"""You are testing rule: {item['rule_id']}
Iteration {iteration} of {self.max_iterations}.

Prior test results (break rate by language):
{json.dumps({l: sum(1 for r in prior_results if r['lang']==l and not r['verdict']['pass']) / sum(1 for r in prior_results if r['lang']==l) for l in LANGS if any(r['lang']==l for r in prior_results)}, indent=2)}

The complete rule is: {item['rule_text']}

Propose ONE specific edge case or language variant to test next. Focus on:
- Boundaries that are easy to confuse (< vs <=, ≥ vs >)
- Language-specific digit systems (Devanagari vs Arabic numerals)
- Thresholds near round numbers
- Multilingual ambiguity

Be specific and use only values and scenarios supported by this rule. Do not invent a threshold.
Return JSON: {{"focus": "...", "rationale": "..."}}
"""
        return parse_json(complete("verifier", prompt, temperature=0.3, json_mode=True))

    def propose_fix(self, item, analysis, test_results):
        """Use the configured verifier model to propose a prompt addition."""
        failures = [r for r in test_results if not r["verdict"]["pass"]]
        examples = [{
            "lang": f["lang"], "kind": f["kind"],
            "prompt": item["questions" if f["kind"] == "answer" else "tasks"][f["lang"]],
            "detail": f["verdict"].get("detail"),
            "failed_test": (f["verdict"].get("failed_tests") or [{}])[0],
        } for f in failures[:2]]

        prompt = f"""The model is failing on rule: {item['rule_id']}

Analysis: {json.dumps(analysis)}
Example failures: {json.dumps(examples, indent=2)}

Complete source rule:
{item['rule_text']}

Propose a prompt-only mitigation that applies to the actual answer or code failures.
Use only requirements supported by the source rule. Do not change expected results.
For code tasks require a self-contained function with any needed imports inside it.
Options:
1. Add explicit boundary examples: "If balance is exactly 500, fee is 100 (not 500)."
2. Reformulate the rule as a decision tree or pseudo-code.
3. Ground with language-specific notation: "In Hindi, the boundary is stated as '5000 se zyada par 10000 tak'."
4. Add verification step: "Check your answer: does balance=500 give fee=100? If not, recalculate."

Pick ONE approach. Output a concrete string to add to the system message.

Return JSON: {{"approach": "...", "prompt_addition": "...", "explanation": "..."}}
"""
        return parse_json(complete("verifier", prompt, temperature=0.5, json_mode=True))

    def should_continue(self, iteration, prior_results, latest_results):
        """Decide whether to continue testing this rule or move to the next."""
        if iteration >= self.max_iterations:
            return False
        prior_fail = sum(1 for r in prior_results if not r["verdict"]["pass"]) / len(prior_results) if prior_results else 1
        latest_fail = sum(1 for r in latest_results if not r["verdict"]["pass"]) / len(latest_results) if latest_results else 1
        if latest_fail < 0.1:
            return False
        return True

    def run(self, items):
        """Cycle through all rules, testing and fixing."""
        for item in items:
            if not adversary.reviewed_for(item, LANGS):
                raise RuntimeError("Item %r not reviewed; run `review --approve` first." % item["rule_id"])

            rule_trace = {"rule_id": item["rule_id"], "iterations": []}
            baseline = harness.run([item], langs=LANGS, kinds=("code", "answer"))
            baseline_fail_rate = sum(1 for r in baseline if not r["verdict"]["pass"]) / len(baseline) if baseline else 0
            rule_trace["baseline_break_rate"] = baseline_fail_rate

            if baseline_fail_rate < 0.01:
                rule_trace["iterations"].append({"status": "already_passing", "baseline_pass_rate": 1 - baseline_fail_rate})
                self.trace.append(rule_trace)
                print("%-15s PASS: no failures to fix" % item["rule_id"])
                continue

            for iteration in range(self.max_iterations):
                iter_log = {"iteration": iteration, "results": []}

                analysis = self.analyze_failures(item, baseline if iteration == 0 else rule_trace["iterations"][-1]["results"])
                iter_log["analysis"] = analysis

                if not analysis.get("fixable"):
                    iter_log["status"] = "not_fixable"
                    rule_trace["iterations"].append(iter_log)
                    print("%-15s iter %d: not fixable (%s)" % (item["rule_id"], iteration, analysis.get("hypothesis", "?")))
                    break

                focus = self.propose_adversarial_focus(item, baseline if iteration == 0 else rule_trace["iterations"][-1]["results"], iteration)
                iter_log["focus"] = focus

                def checkpoint(draft):
                    path = adversary.save_draft(draft, self.items_path)
                    iter_log["pre_critique_draft_path"] = path

                contract = reference.match_reference(item["rule_text"]) if item.get("deterministic_reference") else None
                if item.get("deterministic_reference") and contract is None:
                    raise ValueError("No matching deterministic reference for this item")
                new_item = adversary.generate(item, focus=focus.get("focus"), on_draft=checkpoint, reference=contract)
                candidate_path = adversary.save_draft(new_item, self.items_path)
                iter_log["draft_path"] = candidate_path
                iter_log["generated_tests"] = len(new_item.get("tests", []))
                iter_log["status"] = "pending_review"
                rule_trace["iterations"].append(iter_log)
                print(
                    "%-15s iter %d: unreviewed candidate saved to %s; review and approve before running"
                    % (item["rule_id"], iteration, candidate_path)
                )
                break

            self.trace.append(rule_trace)
            print("%-15s baseline break rate: %.0f%%" % (item["rule_id"], 100 * baseline_fail_rate))

        return self.trace


def render_agent_report(trace):
    """Format structured agent trace into a report."""
    lines = ["# Cliosight Agent Report", ""]
    for rule_trace in trace:
        lines.append("## %s" % rule_trace["rule_id"])
        lines.append("Baseline break rate: %.0f%%" % (100 * rule_trace["baseline_break_rate"]))
        lines.append("")
        for i, it in enumerate(rule_trace["iterations"]):
            lines.append("### Iteration %d: %s" % (i, it.get("status", "?")))
            if it.get("analysis"):
                lines.append("**Hypothesis:** %s" % it["analysis"].get("hypothesis", "?"))
                lines.append("**Root cause:** %s" % it["analysis"].get("root_cause", "?"))
            if it.get("focus"):
                lines.append("**Focus:** %s" % it["focus"].get("focus", "?"))
            if it.get("draft_path"):
                lines.append("**Unreviewed draft:** %s" % it["draft_path"])
            if it.get("generated_tests"):
                if "new_failures" in it:
                    lines.append("Tests generated: %d, failures: %d" % (it["generated_tests"], it["new_failures"]))
                else:
                    lines.append("Tests generated: %d (pending human review)" % it["generated_tests"])
            if it.get("proposed_fix"):
                lines.append("**Fix approach:** %s" % it["proposed_fix"].get("approach", "?"))
                lines.append("> %s" % it["proposed_fix"].get("prompt_addition", "?")[:200])
            if it.get("recovery_rate"):
                lines.append("Recovery: %d/%d (%.0f%%)" % (it["recovered"], it["recovered"] + (it["new_failures"] - it["recovered"]), 100 * it["recovery_rate"]))
            lines.append("")
    return "\n".join(lines)
