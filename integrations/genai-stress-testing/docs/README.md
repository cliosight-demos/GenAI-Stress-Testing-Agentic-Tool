# Cliosight Documentation

Internal documentation, research, and project management materials. These are **not** committed to the main repository.

For the current preflight, generation, review, evaluation and correction
workflow, see the [project README](../README.md#current-demo-workflow).
The loop can use human review or explicitly opted-in AI review.

## Folders

- **[research/](research/)** — Literature, papers, and research notes on multilingual GenAI testing, banking domain, NLP challenges
- **[test-cases/](test-cases/)** — Test case specifications, verification checklists, correctness validation templates
- **[rules/](rules/)** — Banking rule verification, domain-specific notes, source tracking, multilingual challenges
- **[design/](design/)** — Architecture decisions, module structure, design principles, future enhancements
- **[agent/](agent/)** — Hypothesis log and findings from human-gated agent cycles

## Usage

### Before generating tests

Review and fill in relevant sections in `test-cases/SPECIFICATIONS.md` and `rules/VERIFICATION.md` to:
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
1. Update `research/LITERATURE.md` with new papers/findings
2. Log agent hypotheses and findings in `agent/HYPOTHESIS_LOG.md`
3. Record verification progress in `rules/VERIFICATION.md`
4. Document any design changes in `design/ARCHITECTURE.md`

## Privacy Note

This folder contains internal working notes, research material, and project-specific findings. Keep sensitive banking domain knowledge and unreleased findings here rather than in public docs.
