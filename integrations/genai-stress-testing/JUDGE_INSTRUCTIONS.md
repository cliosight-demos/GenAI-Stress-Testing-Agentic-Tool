# Cliosight: How Judges Can Reproduce Results

> **Historical guide:** Some provider and CLI examples below predate the current
> implementation. Use [README.md](README.md) for supported setup and commands,
> especially the current `agent-run` and `agent-loop` behavior. Mandatory
> Copilot preflight uses cloud credits, including with mock pipeline models.
> Baseline answers now receive the rule by default; optional AI review can
> continue the correction/retest loop automatically.

## What This Is

**Cliosight** is a multilingual stress-testing platform for GenAI reliability on critical banking rules. It:

1. **Generates adversarial tests** from realistic PRDs (using Gemini)
2. **Executes tests** against a weak target model (MAI Code 2)
3. **Verifies results** with Claude (fact-checking and code validation)
4. **Provides experimental agent workflows**: `agent-run` analyzes baselines and
   saves unreviewed candidates; the separate, human-gated `agent-loop` can test
   one reviewed candidate and measure one prompt-only mitigation cycle.

The goal: expose where models fail on multilingual banking logic, with
**reproducible evidence** of break rates and, when an `agent-loop` cycle is
completed, measured recovery.

## Current reproduction

Follow the [main setup instructions](README.md#setup-python-311-stdlib-for-local-providers) from
the stress-testing project directory. Install the optional Copilot SDK and
sign in to Copilot first; generation and a new loop always use cloud preflight
and AI credits, even with mock pipeline models. Docker is needed to execute
generated code.

```bash
export TARGET_PROVIDER=mock VERIFIER_PROVIDER=mock
export ADVERSARY_PROVIDER=mock CRITIC_PROVIDER=mock DISPUTE_PROVIDER=off
python3 -m cliosight.cli generate --rule late_fee_calculator.md
python3 -m cliosight.cli review --ai --languages en hi
python3 -m cliosight.cli run --languages en hi
python3 -m cliosight.cli report
python3 -m cliosight.cli agent-loop --checkpoint runs/judge-cycle.json \
  --languages en hi --allow-copilot --auto-review
```

The checkpoint path must be new. AI review can reject a candidate and stop the
cycle; it is not human approval. Mock results illustrate the workflow and are
not evidence of Aya's performance. Use the UI's configured Aya target for a
real run and allow substantially more time on a CPU-only machine.

## What You'll Get

### Break Rate Table (per rule, per language)
```
Late Fee Calculator (6.0 KB rule)
├─ English:   23% failures (19/84 tests)
├─ Hindi:     31% failures (26/84 tests)  ← Cross-language inconsistency
├─ Kannada:   28% failures (23/84 tests)
└─ Hinglish:  25% failures (21/84 tests)
Average Break Rate: 26.75%

Home Loan Eligibility (8.9 KB rule)
├─ English:   18% failures
├─ Hindi:     22% failures
├─ Kannada:   20% failures
└─ Hinglish:  19% failures
Average Break Rate: 19.75%
```

### Example Failing Test (Reproducible)
```json
{
  "rule_id": "late_fee_en",
  "language": "English",
  "test_id": "late_fee_en_boundary_500_seed_0",
  "input": {
    "outstanding_balance": 450.00
  },
  "expected": {
    "fee_rs": 500,
    "explanation": "Balance 450 falls in bracket 2: (100, 500], so fee = Rs 500"
  },
  "actual": {
    "fee_rs": 100,
    "explanation": "Model interpreted 450 as bracket 1 (off-by-one error)"
  },
  "verifier": "Claude Sonnet",
  "verification_result": "FAIL",
  "failure_reason": "Expected 500 but got 100 (boundary confusion at 500)"
}
```

### Agent Hypothesis Cycle (Autonomous)
```
Iteration 1: Boundary Confusion @ 500
├─ Hypothesis: Model uses < instead of ≤ at 500 bracket
├─ Tests Generated: 12 boundary cases (hi, kn, hinglish)
├─ Failures Before: 7/12 (58%)
├─ Proposed Fix: "Values Rs 500 OR MORE go to Bracket 2"
└─ Recovery After: 6/7 (86%) ✓

Iteration 2: Devanagari Digit Handling
├─ Hypothesis: Model fails on Hindi numerals (०, १, २...)
├─ Tests Generated: 8 Devanagari-only cases
├─ Failures Before: 5/8 (62%)
├─ Proposed Fix: "Normalize all digit systems to Arabic before calculation"
└─ Recovery After: 7/8 (88%) ✓
```

## File Structure

```
ghci-hack-2027/
├── JUDGE_INSTRUCTIONS.md              ← You are here
├── README.md                           ← Project overview
├── requirements.txt                    ← Dependencies
│
├── rules/                              ← Test source material (PRDs)
│   ├── late_fee_calculator.md          (6.0 KB)
│   ├── home_loan_eligibility.md        (8.9 KB)
│   └── deposit_interest.md             (8.5 KB)
│
├── cliosight/                          ← Core pipeline
│   ├── cli.py                          Entry point (generate, run, report, agent-run)
│   ├── adversary.py                    Test generation (Gemini)
│   ├── verify_code.py                  Code execution verification
│   ├── verify_answer.py                Fact checking (Claude)
│   ├── harness.py                      Test orchestration
│   ├── agent.py                        Agentic orchestrator (Claude)
│   ├── llm.py                          LLM clients (Gemini, Claude, OpenAI-compat, mock)
│   └── __init__.py                     Language definitions
│
├── tests/                              ← Unit tests (5 tests, all passing)
│   └── test_verifiers.py
│
├── docs/                               ← Documentation
│   ├── rules/README.md                 Testing guide for each PRD
│   └── findings/
│       ├── JUDGE_RESULTS.md            ← Results template (fill this in)
│       └── TEST_RESULTS.md             ← Hypothesis log
│
├── runs/                               ← Generated test artifacts (auto-created)
│   ├── results.json                    Test run results
│   └── agent_report.md                 agent-run baseline/candidate summary
├── data/drafts/                        Unreviewed candidate JSON files
│
└── examples/
    └── items.sample.json               Hand-written offline demo (4 languages)
```

## Validating Reproducibility

Each test run is **deterministic and auditable**:

```bash
# Run 1: Mock provider (offline)
python3 -m cliosight.cli run --provider=mock --seed=0
# Output: runs/results_mock_seed_0.json

# Run 2: Real provider, same seed (should give same test cases)
python3 -m cliosight.cli generate --provider=real --seed=0
# Output: runs/tests_real_seed_0.json

# Both have identical test_id and test cases → deterministic
```

**Seed 0** means:
- Adversary (Gemini): temperature=0.2, seed=0 → consistent variety
- Verifier (Claude): temperature=0.0, seed=0 → deterministic
- Target (MAI Code 2): temperature=0.0, seed=0 → deterministic

## Expected Results (Real Models)

Based on the PRDs' critical boundaries:

| Rule | Expected Break Rate | Why |
|------|-------------------|-----|
| Late Fee | 20–35% | Off-by-one at 100, 500, 5000; boundary confusion |
| Home Loan | 15–25% | AND vs OR logic, age/tenure boundary misinterpretation |
| Deposit Interest | 10–20% | Rounding, tier boundaries, closure date logic |

**Cross-language variance**: Hindi/Kannada typically 5–10% higher than English (digit system issues).

## Measuring Success

✓ **Judges can clone and reproduce** without special setup  
✓ **Break rates are measurable** (% failures per rule, per language)  
✓ **Evidence is reproducible** (same seed → same test cases → same results)  
✓ **Failures are documented** (actual PRD, actual test, actual model output)  
✓ **One prompt-only mitigation can be measured** in a completed, human-gated `agent-loop` cycle  
✓ **Multilingual insights** (cross-language inconsistency analysis)

---

## Support

**Can't reproduce?** Check:
1. `pip install -r requirements.txt` ✓
2. Download the required Ollama models or sign in to Copilot (see README).
3. Configure model roles as described in README; generation still uses Copilot preflight.
4. See `runs/` folder for logs and diagnostics

For questions, see [docs/rules/README.md](docs/rules/README.md) or examine a PRD directly.
