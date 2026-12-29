# Test findings and judge guide

Start with [judge instructions](../../JUDGE_INSTRUCTIONS.md) and the
[current workflow](../../README.md#current-demo-workflow) for setup, execution
and result inspection. Generation requires Copilot preflight even when the
pipeline roles use mock models.

## Historical evidence

- [Sample results](SAMPLE_RESULTS.md) show historical mock output.
- [Test results](TEST_RESULTS.md) describe a partial live run. The detailed
  run is in `fresh_language_log.json`; its cases are in
  `fresh_language_cases.json`. See [the demo log](../../README.txt).
- [Banking rules](../rules/README.md) link the fictional source rules.

## Find current results

Interactive runs write `runs/results.json` and reports such as `runs/report.md`.
Queued pipeline runs keep private per-workflow archives; find their task/run IDs
in Cliosight **Runs → Details** and results under **Reports** or **Stress scoreboard**.
See the [pipeline guide](../../README.md#manual-easy-medium-hard-pipeline).

## Interpret results cautiously

`agent-run` produces an analysis and may save an unreviewed candidate;
it does not execute that candidate. A completed, reviewed `agent-loop`
can compare a candidate and prompt-only mitigation. Drafts, checkpoints,
results and reports may contain rules and responses: keep them private.

Compare results on the same reviewed cases and settings. A passing result or
one recorded failure is not proof of general model reliability.
