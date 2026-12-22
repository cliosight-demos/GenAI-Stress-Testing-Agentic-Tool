# Cliosight Documentation

Documentation and project notes for the testing tool.

For the current preflight, generation, review, evaluation and correction
workflow, see the [project README](../README.md#current-demo-workflow).
The loop can use human review or explicitly opted-in AI review.

## Folders

- **[rules/](rules/)** — Banking rule verification, domain-specific notes, source tracking, multilingual challenges
- **[agent/](agent/)** — Hypothesis log and findings from human-gated agent cycles
- **[findings/](findings/)** — Test results, data formats and guides for judges

## Usage

### Before generating tests

Review and fill in [rules/VERIFICATION.md](rules/VERIFICATION.md) to:
- Document rule sources
- Verify boundaries
- Check translations with native speakers
- Plan test cases

### During and after agent workflows

For `agent-run`, record the baseline, failure analysis, and any unreviewed
candidate path. It does not execute candidates or measure recovery.

For a completed `agent-loop` checkpoint, fill in `agent/HYPOTHESIS_LOG.md` with:
- The hypothesis and focused candidate tests
- Baseline and candidate results by selected language
- The prompt-only mitigation and retest results
- Regressions, recovery measurements, and limitations

### Keeping documentation current

After each hackathon checkpoint or significant finding:
1. Log agent hypotheses and findings in `agent/HYPOTHESIS_LOG.md`
2. Record verification progress in `rules/VERIFICATION.md`

## Privacy Note

These notes are part of the repository. Do not put sensitive banking
information or anything you do not want shared here.
