# Quick Links for Judges 🚀

> **Current workflow:** See [the main README](../../README.md#current-demo-workflow)
> for mandatory cloud preflight, source-grounded baselines, AI or human review,
> correction and retest. Commands and offline claims below are historical.

## ⭐ Entry Points

| Use Case | Link | Time |
|----------|------|------|
| **Just want to see it work** | [JUDGE_INSTRUCTIONS.md](../../JUDGE_INSTRUCTIONS.md#current-reproduction) | Varies |
| **Want sample output** | [SAMPLE_RESULTS.md](SAMPLE_RESULTS.md) | 5 min |
| **Want to audit data** | [DATA_FORMAT.md](DATA_FORMAT.md) | 10 min |
| **Want full context** | [JUDGE_RESULTS.md](JUDGE_RESULTS.md) | 20 min |
| **Want evaluation criteria** | [JUDGES_CHECKLIST.md](JUDGES_CHECKLIST.md) | 15 min |
| **Lost? Read this first** | [INDEX.md](INDEX.md) | 5 min |

## 🎯 By Goal

### "Show me it works in 5 minutes"
```bash
export TARGET_PROVIDER=mock VERIFIER_PROVIDER=mock
python3 -m cliosight.cli generate
python3 -m cliosight.cli review --approve
python3 -m cliosight.cli run
python3 -m cliosight.cli report
```
→ See break rates and failing tests  
→ Requires signed-in Copilot and cloud preflight, even with mock models  
→ Results saved to `runs/report.md`

### "Show me what failure looks like"
→ See [SAMPLE_RESULTS.md](SAMPLE_RESULTS.md)  
→ Real output from pipeline  
→ Shows cross-language inconsistencies

### "Show me you can fix it"
→ See the `agent-loop` section in [README.md](../../README.md)  
→ One human-gated prompt-only mitigation cycle can compare before/after results  
→ `agent-run` does not apply fixes or measure recovery; see [JUDGE_RESULTS.md](JUDGE_RESULTS.md) for a clearly labeled template

### "Show me this is reproducible"
→ Run same command twice with `--seed=0`  
→ See [JUDGE_INSTRUCTIONS.md](../../JUDGE_INSTRUCTIONS.md#validating-reproducibility)  
→ Verify results are identical

### "Show me the evidence"
→ See [DATA_FORMAT.md](DATA_FORMAT.md)  
→ Learn how to audit `data/items.json`, `runs/results.json`, and the `runs/agent_report.md` summary
→ Cross-reference with PRDs in `rules/`

## 📄 All Documents

### Core Judge Documents
- **[JUDGE_INSTRUCTIONS.md](../../JUDGE_INSTRUCTIONS.md)** — How to run & reproduce
- **[SAMPLE_RESULTS.md](SAMPLE_RESULTS.md)** — Real output (offline demo)
- **[JUDGE_RESULTS.md](JUDGE_RESULTS.md)** — Illustrative results template, not measured evidence

### Understanding the Tool
- **[INDEX.md](INDEX.md)** — Navigation guide
- **[README.md](README.md)** — What to read and when
- **[JUDGES_CHECKLIST.md](JUDGES_CHECKLIST.md)** — Evaluation criteria

### Technical Details
- **[DATA_FORMAT.md](DATA_FORMAT.md)** — How to audit the data
- **[../../docs/rules/README.md](../../docs/rules/README.md)** — What the PRDs are testing

## 🏃 Recommended Reading Order

1. This page (Quick Links) — 1 min
2. [JUDGE_INSTRUCTIONS.md](../../JUDGE_INSTRUCTIONS.md) — 5 min
3. Run mock demo — 5 min
4. [SAMPLE_RESULTS.md](SAMPLE_RESULTS.md) — 5 min
5. [JUDGES_CHECKLIST.md](JUDGES_CHECKLIST.md) — 10 min

**Total: 26 minutes** to understand Cliosight fully and see it working.

## ❓ Common Questions

**Q: Can I run this without API keys?**  
A: Generation still requires signed-in Copilot for mandatory cloud preflight.

**Q: What if I want to test with real models?**  
A: Configure downloaded Ollama models or signed-in Copilot; see the integration README.

**Q: How do I know results are real and not cherry-picked?**  
A: See DATA_FORMAT.md to audit the JSON files; run twice with seed=0 to verify reproducibility

**Q: What are the 3 PRDs testing?**  
A: See [docs/rules/README.md](../../docs/rules/README.md) for quick summary, or read the full PRDs in `rules/`

**Q: How does the agent propose mitigations?**  
A: `agent-loop` proposes one prompt-only mitigation after human or AI review; `agent-run` only analyzes baselines and may save an unreviewed candidate.

**Q: Can I test a different model?**  
A: Yes, configure TARGET_PROVIDER and TARGET_MODEL as described in the integration README.

**Q: Where are the actual failures?**  
A: See SAMPLE_RESULTS.md for real mock output, or run offline demo to see your own

## 📊 What You'll See

### Break Rate Table
```
| Language | Answer break rate | Code break rate |
|---|---|---|
| en | 3/3 (100%) | 3/3 (100%) |
| hi | 3/3 (100%) | 3/3 (100%) |
| kn | 3/3 (100%) | 3/3 (100%) |
| hinglish | 3/3 (100%) | 3/3 (100%) |
```

### Failing Test Example
```json
{
  "rule_id": "late_fee_calculator",
  "args": [500],
  "expected": 500,
  "actual": 100,
  "failure_reason": "Boundary off-by-one (model used < instead of ≤)"
}
```

### Agent Finding Example
```
Hypothesis: Boundary confusion @ 500
Tests Generated: 12 boundary cases
Baseline Failures: 7/12 (58%)
Proposed Fix: "Reframe as 'Rs 500 OR MORE'"
Recovery: 6/7 (86%) ✓
```

## ✅ Success Checklist

- [ ] I can run the mock demo (5 min)
- [ ] I can see break rates and cross-language analysis
- [ ] I can see example failing test cases
- [ ] I can inspect an `agent-run` baseline/candidate report or a completed `agent-loop` recovery comparison
- [ ] I can verify results are reproducible (seed=0)
- [ ] I can audit the JSON files to confirm evidence
- [ ] I understand what the 3 PRDs test

If all checked → Cliosight is ready for evaluation.

---

**Next Step**: Go to [JUDGE_INSTRUCTIONS.md](../../JUDGE_INSTRUCTIONS.md) and run the quick start!
