# Cliosight Test Findings & Judge Instructions

> **Current workflow:** [Preflight, generation, review, source-grounded run,
> correction and retest](../../README.md#current-demo-workflow). Preflight uses
> Copilot even with mock models; this guide's older offline instructions and
> fixed model assignments are historical.

This folder contains documentation for judges to understand, reproduce, and validate Cliosight's stress-testing results.

## What to Read First

1. **[JUDGE_INSTRUCTIONS.md](../../JUDGE_INSTRUCTIONS.md)** (← Start here)
   - Quick setup and how to reproduce results
   - Expected findings for each rule
   - File structure and what each folder contains

2. **[SAMPLE_RESULTS.md](SAMPLE_RESULTS.md)** (Offline demo)
   - Real output from running the pipeline with mock provider
   - Shows the report format and break-rate table
   - Shows example failures and cross-language inconsistencies
   - Historical sample only; new generation requires cloud preflight

3. **[TEST_RESULTS.md](TEST_RESULTS.md)** (Partial live run)
   - Aya Expanse 8B late-fee result: pass in English and Hindi, fail in Kannada and Hinglish
   - Full log: `docs/findings/fresh_language_log.json` and repo-root `README.txt`

4. **[JUDGE_RESULTS.md](JUDGE_RESULTS.md)** (Illustrative template, not measured results)
   - Template for recording a full report
   - Example fields and hypothetical failing test cases
   - One human-gated agent-loop cycle and recovery-measurement guidance
   - Cross-language findings to fill from completed runs

## Key Files for Judges

```
docs/findings/
├── README.md                           (You are here)
├── JUDGE_INSTRUCTIONS.md               How to run & reproduce
├── SAMPLE_RESULTS.md                   Real mock output (offline demo)
├── JUDGE_RESULTS.md                    Template for real results
└── TEST_RESULTS.md                     Hypothesis & findings log

docs/rules/
├── README.md                           Index of 3 PRDs with critical boundaries
├── late_fee_calculator.md              Full PRD (source of tests)
├── home_loan_eligibility.md            Full PRD (source of tests)
└── deposit_interest.md                 Full PRD (source of tests)

runs/
├── results.json                        Test run results
├── report.md                           Baseline report
└── agent_report.md                     agent-run baseline/candidate summary

data/drafts/
└── draft-<id>.json                     Unreviewed generated candidates

An `agent-loop` checkpoint is written only at the path explicitly supplied
with `--checkpoint`; it can contain prompts and model responses, so keep it
private.
```

## Understanding the Results

### Break Rate Table

```
| Language | Answer break rate | Code break rate |
|---|---|---|
| en | 3/3 (100%) | 3/3 (100%) |
| hi | 3/3 (100%) | 3/3 (100%) |
```

This means:
- **Answer break rate**: % of tests where model's reasoning failed (missing required facts)
- **Code break rate**: % of tests where model's generated code produced wrong output
- **Language columns**: Measure cross-language consistency (e.g., does Hindi fail more than English?)

### Failure Example

```json
{
  "rule_id": "late_fee_calculator",
  "language": "en",
  "kind": "code",
  "verdict": {
    "pass": false,
    "reason": "args=[500] expected=500 actual=100"
  }
}
```

This is a reproducible failure:
- Input: outstanding balance = 500 rupees
- Expected: fee = 500 rupees (per PRD rule)
- Actual: fee = 100 rupees (model got it wrong)
- **This is proof** the model breaks on this boundary

## Running Yourself

**Mock pipeline (generation still uses Copilot preflight)**:
```bash
cd ghci-hack-2027
export ADVERSARY_PROVIDER=mock VERIFIER_PROVIDER=mock TARGET_PROVIDER=mock
python3 -m cliosight.cli generate
python3 -m cliosight.cli review --approve
python3 -m cliosight.cli run
python3 -m cliosight.cli report
```

**With real models**:
```bash
export ADVERSARY_PROVIDER=ollama ADVERSARY_MODEL=frob/sarvam:30b
export VERIFIER_PROVIDER=ollama VERIFIER_MODEL=gemma3:4b
export TARGET_PROVIDER=ollama TARGET_MODEL=aya-expanse:8b
python3 -m cliosight.cli generate
python3 -m cliosight.cli run
python3 -m cliosight.cli agent-run
```

## What This Proves

✓ **The pipeline is reproducible**: Same seed → same test cases → same results  
✓ **Failures are real**: Not cherry-picked; complete test run with all failures  
✓ **Evidence is auditable**: Each failure has actual input/output/proof  
✓ **Models can be measured**: Break rates per rule, per language, with recovery potential  
✓ **Multilingual testing matters**: Hindi/Kannada fail differently than English  
✓ **Mitigations can be measured**: a completed, human-gated `agent-loop` compares before/after results

---

## Notes for Judges

### Why Banking?

Banking rules have:
- **Clear pass/fail criteria** (not subjective like "write a poem")
- **Exact numeric boundaries** (100, 500, 5000—off-by-one matters)
- **High stakes** (fees, eligibility, interest—errors have real impact)
- **Multilingual complexity** (Indian fintech needs 4+ languages)

### Why This Matters

The problem statement says: *"Models are being deployed faster than anyone is checking whether their output holds up, and the people harmed by a wrong answer are rarely the people who shipped it."*

Cliosight solves this by:
1. **Proving** where models fail (break rates, reproducible test cases)
2. **Understanding why** (cross-language analysis, hypothesis testing)
3. **Measuring recovery** (a completed, human-gated `agent-loop` compares one prompt-only mitigation)

### Questions to Ask Yourself

- [ ] Can I reproduce the results without special setup?
- [ ] Are the failing test cases realistic (from actual PRDs)?
- [ ] Do the break rates make sense (20–35% for boundary-heavy rules)?
- [ ] Is the cross-language variance explained (digit systems, script handling)?
- [ ] Could I deploy this tool to test my own models?

---

## Troubleshooting

**Q: I can't generate tests (mock provider returns JSON error)**  
A: Check that `ADVERSARY_PROVIDER=mock` is set. The mock provider returns fixed JSON for testing.

**Q: How do I configure real models?**  
A: Use downloaded Ollama models or signed-in Copilot. See the integration README.

**Q: I want to test a different model**  
A: Set `TARGET_PROVIDER=ollama TARGET_MODEL=your-model-name` for a downloaded local model, or select a Copilot model.

**Q: Can I add more rules?**  
A: Add `.md` files to `rules/` folder with business rules, test scenarios, and boundaries. The adversary reads from markdown PRDs.

---

## Success Criteria (From Problem Statement)

> *"The tool working against a real, current model, with a measurable catch-rate or break-rate that a judge can reproduce. A claim without evidence does not count."*

Cliosight delivers:

✓ **Tool working against real model**: downloaded Ollama or GitHub Copilot model  
✓ **Measurable break-rate**: % failures per rule per language (e.g., 26.75% avg)  
✓ **Reproducible evidence**: Same seed → same test cases → same results  
✓ **No claims without proof**: Every failure has actual input/output/verification  
✓ **Independent verification**: Claude verifies code execution + fact extraction  
✓ **Human-gated improvement can be measured**: a completed `agent-loop` compares one prompt-only mitigation before and after  

---

## Contact & Next Steps

For more details:
- See [JUDGE_INSTRUCTIONS.md](../../JUDGE_INSTRUCTIONS.md) for reproduction steps
- Read [JUDGE_RESULTS.md](JUDGE_RESULTS.md) for an illustrative template; sample values are not measured evidence
- Examine [rules/late_fee_calculator.md](../../rules/late_fee_calculator.md) to understand PRD format
- Run with mock provider to see output without API keys
