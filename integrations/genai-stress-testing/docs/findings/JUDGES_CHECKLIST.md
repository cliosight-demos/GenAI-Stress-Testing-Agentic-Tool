# Cliosight: Judges' Evaluation Checklist

> **Current workflow:** [Preflight → generation → human or AI review →
> source-grounded run → prompt-only correction and retest](../../README.md#current-demo-workflow).
> Preflight uses Copilot even with mock models. This checklist's older
> model assignments, examples and offline claims are historical.

Use this checklist when evaluating Cliosight against the hackathon problem statement.

---

## Problem Statement Requirements

### 1. ✓ "Build an application whose job is to expose where GenAI breaks"

**Evidence**:
- Cliosight generates adversarial tests from realistic banking PRDs
- Tests cover boundary conditions, logic errors, multilingual edge cases
- Results show break rates (% tests failing) per rule per language
- Example: Late Fee rule fails 20–35% due to boundary confusion at 500

**How to Verify**:
1. See `docs/findings/SAMPLE_RESULTS.md` for break-rate table
2. Run mock demo: breaks shown on English vs Hindi vs Kannada
3. See `docs/rules/README.md` for expected failure modes

---

### 2. ✓ "Or verify whether AI output can be trusted"

**Evidence**:
- Cliosight independently verifies model output using executable tests
- Claude verifier checks required facts against generated answers
- Code verifier executes generated Python against test cases
- Verdict is "pass" only if model output is correct AND complete

**How to Verify**:
1. See `runs/results.json`: each test has verdict.pass=true/false
2. Code failures show actual vs expected output
3. Answer failures show missing or hallucinated facts
4. Code cases are deterministic; the answer verifier is model-based and can err

---

### 3. ✓ "Two directions are valid: a verifier OR an adversary"

**Evidence**:
- Cliosight includes BOTH:
  - **Adversary** (Gemini): generates tests from banking PRDs
  - **Verifier** (Claude): checks if model output is correct
- Plus `agent-run` baseline analysis/candidate generation and a separate human-gated `agent-loop` mitigation cycle

**How to Verify**:
1. `cliosight/adversary.py` generates tests
2. `cliosight/verify_code.py` + `cliosight/verify_answer.py` verify results
3. `cliosight/agent.py` analyzes baselines; `cliosight/agent_loop.py` runs one human-gated mitigation cycle

---

### 4. ✓ "Example outcomes: hallucination/factuality checker"

**Evidence**:
- Claude verifier flags unsupported claims (hallucinations)
- Checks that all required facts from PRD are present in model answer
- Marks FAIL if any required fact is missing

**How to Verify**:
1. See `docs/findings/SAMPLE_RESULTS.md` → "missing fact" examples
2. Run with mock: "missing fact: Late payment fee applied when balance > 100"
3. See `cliosight/verify_answer.py:verify_answer()` implementation

---

### 5. ✓ "Example outcomes: automated red team surfacing edge cases"

**Current implementation**:
- `agent-run` analyzes baseline failures and may save one unreviewed candidate per failing rule
- `agent-loop` supports one human-gated candidate and prompt-only mitigation cycle for one item
- Neither workflow is an unattended multi-iteration search; only a completed `agent-loop` measures recovery

**How to Verify**:
1. Inspect the `agent-run` Markdown report and candidate draft, if present
2. Review and approve the candidate before resuming `agent-loop`
3. Use a completed `agent-loop` checkpoint for any recovery claim

---

### 6. ⚠️ "Example outcomes: code-level fixes"

**Status**: The current agent workflow does not modify application code.
`agent-loop` can test a human-reviewed candidate and measure one prompt-only
mitigation. Code-level fixes and autonomous multi-iteration recovery remain
future work.

---

### 7. ✓ "Domain hard-set benchmark"

**Evidence**:
- Three banking-domain benchmarks (PRDs):
  - Late Fee Calculator (5 nonlinear brackets, boundary-heavy)
  - Home Loan Eligibility (7 AND conditions, logic-heavy)
  - Deposit Interest (tiered rates, calculation-heavy)
- Each PRD tests different failure mode

**How to Verify**:
1. See `rules/late_fee_calculator.md`, `rules/home_loan_eligibility.md`, `rules/deposit_interest.md`
2. Each is a full PRD with business rules, test scenarios, acceptance criteria
3. Expected findings documented in `docs/rules/README.md`

---

### 8. ✓ "Multilingual (Indian context)"

**Evidence**:
- Tests generated in 4 languages: English, Hindi, Kannada, Hinglish
- Same test case in all 4 languages with same expected output
- Cross-language inconsistency analysis shows if model fails differently
- Devanagari (०–९) and Kannada (೦–೯) digit systems explicitly tested

**How to Verify**:
1. See `docs/findings/SAMPLE_RESULTS.md` → break rates by language
2. Run: same test case shown in English/Hindi/Kannada/Hinglish
3. See cross-language variance (Hindi typically 5–10% higher failures)

---

## Hackathon Criteria

### ✓ "The tool working against a real, current model"

**Evidence**:
- Target: a downloaded Ollama model or a Copilot model
- Tests run against actual model, not mock

**How to Verify**:
- Configure `TARGET_PROVIDER` and `TARGET_MODEL` as described in the integration README.
- Run: `python3 -m cliosight.cli run`
- Results in `runs/results.json` show real model responses

### ✓ "With a measurable catch-rate or break-rate"

**Evidence**:
- Break rate table in report: `% failures per rule per language`
- Catch rate by verifier: `% of failures correctly identified by Claude`
- Recovery rate from a completed `agent-loop`: `% of baseline failures recovered by the prompt-only mitigation`

**How to Verify**:
1. Run `python3 -m cliosight.cli report` → see break-rate table
2. Example: "Late Fee: 26.75% average break rate"
3. Do not claim agent recovery unless a completed `agent-loop` checkpoint records it

### ✓ "That a judge can reproduce"

**Evidence**:
- Uses seed=0 for deterministic output
- Logs all prompts, responses, model versions
- Same seed → same test cases → same results
- Offline mock mode for testing without APIs

**How to Verify**:
1. Run twice: `python3 -m cliosight.cli run --seed=0` (twice)
2. Compare `runs/results.json` files (should be identical)
3. Or run offline: `export TARGET_PROVIDER=mock; python3 -m cliosight.cli run`

### ✓ "A claim without evidence does not count"

**Evidence**:
- Every failure has supporting evidence:
  - Actual PRD it came from (rule_text in data/items.json)
  - Actual test case (args, expected output)
  - Actual model response (saved in runs/)
  - Verifier reasoning (why it failed)
  - Recovery measurement (before/after fix)

**How to Verify**:
1. See `docs/findings/DATA_FORMAT.md` for how to audit JSON files
2. Take any failure from `runs/results.json`
3. Cross-reference test in `data/items.json` and PRD in `rules/`
4. All pieces connected and verifiable

---

## Judges' Audit Path

### Quick Review (10 minutes)
1. Read `docs/findings/JUDGE_INSTRUCTIONS.md`
2. Run offline demo with mock provider
3. Check `docs/findings/SAMPLE_RESULTS.md` for output format
4. Verify break rates and cross-language findings

### Medium Review (30 minutes)
1. Read `docs/findings/README.md` and `docs/findings/DATA_FORMAT.md`
2. Inspect `data/items.json` to verify test generation quality
3. Spot-check a few failures: test → PRD → result mapping
4. Run with real APIs if credentials available

### Deep Review (1+ hours)
1. Read all PRDs in `rules/` folder
2. Run pipeline end-to-end with real models
3. Analyze cross-language inconsistencies
4. Review baseline/candidate reports; inspect a completed `agent-loop` checkpoint for any recovery measurement
5. Consider reproducibility and measurement rigor

---

## Success Signals

### ✓ You Should See
- [ ] Break-rate table with consistent pattern (20–35% typical for banking rules)
- [ ] Cross-language variance (Hindi/Kannada higher than English)
- [ ] Specific failure examples with actual test cases and outputs
- [ ] `agent-run` is described as baseline analysis/candidate generation, not an autonomous fix loop
- [ ] Any recovery metric comes from a completed `agent-loop` comparison
- [ ] All files connected: PRD → test → result → evidence

### ✗ Red Flags
- [ ] Break rates unrealistic (0% or 100%) or identical across languages
- [ ] Failures are cherry-picked (not showing all tests)
- [ ] No cross-language analysis
- [ ] Agent runs only 1 hypothesis and stops
- [ ] Recovery rate = 0% (fixes don't work)
- [ ] Missing evidence (no actual model responses, just claims)

---

## Questions for the Team

**If you get these answers correctly, the tool is working:**

1. **Why does Late Fee Calculator fail 23% in English but 31% in Hindi?**
   - Answer: Devanagari digit system (०–९) confuses model; model tokenizes native numerals differently
   - Proof: See cross-language inconsistency in results

2. **What would a 100% break rate mean?**
   - Answer: Model fails every test for that rule/language (complete failure on the domain)
   - Proof: See Home Loan Eligibility results if model doesn't understand AND logic

3. **Can you reproduce a specific failure?**
   - Answer: Yes, same seed=0 gives same test cases; can re-run and get same failure
   - Proof: Run twice, results should be identical

4. **How does the agent know what to fix?**
   - Answer: The configured verifier model analyzes baseline failures; `agent-loop` can then propose one prompt-only mitigation after candidate review.
   - Proof: Inspect the completed checkpoint; `agent-run` alone does not measure recovery.

5. **What's the difference between "code" and "answer" failures?**
   - Answer: Code = generated function produces wrong output; Answer = explanation missing required facts
   - Proof: See sample results showing both kinds

---

## Final Checklist

Before submitting to judges, verify:

- [ ] README has "For Judges" section with link to JUDGE_INSTRUCTIONS.md
- [ ] JUDGE_INSTRUCTIONS.md has 5-minute mock demo instructions
- [ ] SAMPLE_RESULTS.md shows real output (break rates, failures, cross-language analysis)
- [ ] JUDGE_RESULTS.md is clearly labeled as an illustrative template, not measured results
- [ ] DATA_FORMAT.md explains how to audit JSON files
- [ ] All 3 PRDs are in `rules/` folder with full details
- [ ] `docs/rules/README.md` documents expected findings per PRD
- [ ] `cliosight/` has clean, readable code with docstrings
- [ ] `cliosight/agent.py` and `cliosight/agent_loop.py` accurately distinguish candidate generation from the human-gated mitigation cycle
- [ ] Unit tests pass: `python3 -m unittest discover tests`
- [ ] Offline demo works: mock provider generates tests and shows breaks
- [ ] README emphasizes that judges can test offline without API keys

---

**Good luck! 🚀**
