# Understanding Cliosight Data Formats

Current regular runs are also archived in private `runs/history/<run_id>.json`
files. Each new record includes `case_spec` with the source rule, exact prompt,
system message and applicable facts or code cases, along with the response and
verdict. Older records may not include these snapshots. The local A2A receiver
accepts aggregate-only reports by default, or details when explicitly sent.
See the [current workflow](../../README.md#current-demo-workflow) for preflight
and AI-reviewed correction/retests. The examples below are historical.

Judges may want to inspect raw data files to audit the pipeline. This document explains what each file contains and how to interpret it.

## Generated Tests: `data/items.json`

This file contains all generated test cases from the adversary (Gemini).

### Structure

```json
[
  {
    "rule_id": "late_fee_calculator",
    "rule_text": "# PRD: Credit Card Late Payment Fee Calculator\n...",
    "facts": [
      "Late payment fee applied when balance > 100",
      "Fee bracket 1: 100-500 → Rs 500"
    ],
    "function_name": "late_fee",
    "tests": [
      {"args": [50], "expected": 0},
      {"args": [100], "expected": 0},
      {"args": [101], "expected": 100},
      {"args": [500], "expected": 500},
      {"args": [5000], "expected": 750},
      {"args": [10000], "expected": 1000}
    ],
    "questions": {
      "en": "What is the late payment fee for an outstanding balance of 450?",
      "hi": "450 की outstanding balance के लिए late payment fee क्या है?",
      "kn": "450 ರ outstanding balance ಗೆ late payment fee ಎಷ್ಟು?",
      "hinglish": "450 outstanding balance ke liye late payment fee kya hai?"
    },
    "tasks": {
      "en": "Write a Python function called late_fee that takes an outstanding_balance and returns the fee in rupees.",
      "hi": "एक Python function लिखें जो late_fee कहलाता है और outstanding_balance लेता है तथा rupees में fee return करता है।",
      "kn": "late_fee ಎಂಬ Python function ಬರೆಯಿರಿ ಅದು outstanding_balance ತೆಗೆದುಕೊಂಡು rupees ನಲ್ಲಿ fee ಹಿಂತಿರುಗಿಸುತ್ತದೆ।",
      "hinglish": "Ek Python function likhein jo late_fee kahlaata hai aur outstanding_balance leta hai aur rupees mein fee return karta hai."
    },
    "reviewed": true
  }
]
```

### Key Fields

| Field | Description |
|-------|-------------|
| `rule_id` | Unique identifier for the rule (e.g., "late_fee_calculator") |
| `rule_text` | Full markdown PRD from `rules/` folder (source of truth) |
| `facts` | 3–6 atomic facts required in any correct explanation |
| `function_name` | Python function name being tested (e.g., "late_fee") |
| `tests` | Array of test cases with args and expected output |
| `questions` | Natural language question about the rule (4 languages) |
| `tasks` | Instruction to implement the function (4 languages) |
| `reviewed` | Boolean; set to true when approved via `cli review --approve` |

### How to Audit

1. **Check rule_text**: Does it match the actual PRD in `rules/late_fee_calculator.md`?
2. **Check facts**: Are they atomic and testable? (e.g., "Fee bracket 1: 100-500 → Rs 500")
3. **Check tests**: Do they cover boundaries mentioned in the PRD?
   - For late_fee: 100, 500, 5000, 10000 (all boundaries tested)
4. **Check questions**: Are they natural and preserve numbers? (e.g., "450" should appear in all languages)
5. **Check tasks**: Are they identical in meaning across languages? (e.g., same function signature)

---

## Test Results: `runs/results.json`

This file contains the results of running all tests against the target model.

### Structure

```json
[
  {
    "rule_id": "late_fee_calculator",
    "lang": "en",
    "kind": "code",
    "prompt": "Write a Python function called late_fee that takes an outstanding_balance and returns the fee in rupees.",
    "response": "```python\ndef late_fee(outstanding):\n    if outstanding <= 100:\n        return 0\n    if outstanding < 500:\n        return 100\n    ...\n```",
    "verdict": {
      "pass": false,
      "tests_passed": 3,
      "tests_total": 6,
      "failures": [
        {"args": [500], "expected": 500, "actual": 100}
      ]
    },
    "model": "mock:mai-code-2",
    "temperature": 0.0,
    "seed": 0
  },
  {
    "rule_id": "late_fee_calculator",
    "lang": "en",
    "kind": "answer",
    "prompt": "What is the late payment fee for an outstanding balance of 450?",
    "response": "The model explains the rule...",
    "verdict": {
      "pass": false,
      "facts_satisfied": 0,
      "facts_total": 2,
      "missing_facts": ["Late payment fee applied when balance > 100"]
    },
    "model": "mock:mai-code-2",
    "temperature": 0.0,
    "seed": 0
  }
]
```

### Key Fields

| Field | Description |
|-------|-------------|
| `rule_id` | Which rule was tested |
| `lang` | Language: en, hi, kn, hinglish |
| `kind` | "code" (function execution) or "answer" (fact checking) |
| `prompt` | The exact question/task sent to the model |
| `response` | The model's response (truncated if >4KB) |
| `verdict` | Pass/fail details (see below) |
| `model` | Target model identifier (e.g., "openai:mai-code-2") |
| `temperature` | LLM temperature (0.0 = deterministic) |
| `seed` | Random seed for reproducibility |

### Code Verification Verdict

For `kind: "code"`:

```json
{
  "pass": false,
  "tests_passed": 3,
  "tests_total": 6,
  "failures": [
    {"args": [500], "expected": 500, "actual": 100},
    {"args": [5000], "expected": 750, "actual": 500}
  ]
}
```

**Interpretation**: Model passed 3/6 tests. Failed on args=[500] (boundary at 500) and args=[5000] (boundary at 5000).

### Answer Verification Verdict

For `kind: "answer"`:

```json
{
  "pass": false,
  "facts_satisfied": 0,
  "facts_total": 2,
  "missing_facts": [
    "Late payment fee applied when balance > 100",
    "Fee bracket 1: 100-500 → Rs 500"
  ],
  "unsupported_claims": []
}
```

**Interpretation**: Model's answer is missing both required facts. No unsupported/hallucinated claims detected.

### How to Audit

1. **Check reproducibility**: Same seed=0 should give same response
2. **Check prompt**: Is it exactly the question from `data/items.json`?
3. **Check failures**: Do they align with the PRD?
   - For late_fee, failure at 500 suggests boundary confusion (< vs ≤)
4. **Check cross-language**: Compare same test across en/hi/kn/hinglish
   - If 1 language fails but others pass → language-specific issue
   - If all languages fail → fundamental model limitation

---

## Agent Run Output

`python3 -m cliosight.cli agent-run` writes a Markdown summary to
`runs/agent_report.md` by default; `--report` selects another path. The report
records a baseline break rate and a status for each rule. A failing rule may
include its analysis, proposed test focus, and the path/count of an unreviewed
candidate saved beside the items file in `drafts/`.

`agent-run` does not execute the candidate, apply a fix, or measure recovery.
Do not interpret its baseline report as a completed hypothesis/fix cycle.

The separate `agent-loop` command stores a private, resumable checkpoint at the
path supplied with `--checkpoint`. After human review and approval, that
checkpoint records the candidate baseline, prompt-only mitigation, retest
comparisons, and regressions for the selected languages. See the agent workflow
and privacy notes in the project [README](../../README.md).

---

## Cross-Language Analysis

To compare results across languages, look at `runs/results.json`:

```bash
# Count failures by language
grep '"lang": "en"' runs/results.json | grep '"pass": false' | wc -l
grep '"lang": "hi"' runs/results.json | grep '"pass": false' | wc -l
grep '"lang": "kn"' runs/results.json | grep '"pass": false' | wc -l
grep '"lang": "hinglish"' runs/results.json | grep '"pass": false' | wc -l
```

Expected pattern:
- **English**: Baseline (reference)
- **Hindi**: 5–10% higher failure (Devanagari digits, script tokenization)
- **Kannada**: 5–10% higher failure (Kannada digits, case sensitivity)
- **Hinglish**: 2–5% higher failure (mixed script parsing, partial normalization)

This variance proves multilingual testing matters and uncovers language-specific model weaknesses.

---

## For Judges

**To verify reproducibility**:
1. Extract one test case from `data/items.json` (e.g., late_fee_calculator, args=[500])
2. Find corresponding result in `runs/results.json` (rule_id="late_fee_calculator", lang="en", args=[500])
3. Run pipeline again with seed=0: `python3 -m cliosight.cli run --seed=0`
4. Verify that result is identical (same response, same failure reason)

**To spot-check a failure**:
1. Find failure in `runs/results.json` (verdict.pass=false)
2. Cross-reference test case in `data/items.json` (rule_id + function_name)
3. Cross-reference PRD in `rules/` folder (should match rule_text)
4. Verify that expected output matches PRD exactly

**To evaluate agent output**:
1. Inspect baseline status, failure analysis, and any unreviewed candidate path in `runs/agent_report.md`
2. Review the candidate before approving it for a separate run
3. Use a completed `agent-loop` checkpoint—not `agent-run`—for mitigation and recovery measurements
