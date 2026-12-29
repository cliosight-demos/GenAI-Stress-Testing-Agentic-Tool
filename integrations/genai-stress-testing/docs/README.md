# Cliosight testing documentation

Use the [current workflow](../README.md#current-demo-workflow) for preflight,
generation, review, execution and results. Human review or explicitly opted-in
AI review is required.

## Choose an execution path

- **Interactive:** use the GenAI web UI or SDK.
- **Queued automation:** use the
  [manual Easy → Medium → Hard pipeline](../README.md#manual-easy-medium-hard-pipeline).
  It generates fresh cases, pauses for required human approvals and reports
  completed targets through A2A. No daily schedule is created.

## References and evidence

- [rules/](rules/): source-rule verification and multilingual boundaries.
- [agent/](agent/): human-gated hypotheses and findings.
- [findings/](findings/): evidence and judge guides.

Before generation, complete [rules/VERIFICATION.md](rules/VERIFICATION.md).

## Record what actually ran

For `agent-run`, record the baseline, failure analysis and unreviewed candidate;
it does not execute candidates. For a completed `agent-loop`, record tests,
baseline and candidate results, mitigation, recovery and limitations in
`agent/HYPOTHESIS_LOG.md`. Update both records as findings change.

These notes are tracked in Git. Do not put sensitive information in them.
